"""LaTeX 渲染态归一与 PDF 字符流抽取（PyMuPDF 双遍优先，pypdf 单遍兜底）。"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import re
import threading
import traceback
import unicodedata
from array import array
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from texlate.compile.align.pdf_ops import (
    _ASC,
    _BBOX_LEN,
    _SEQ_MARK_BYTES,
    _bdc_seq,
    _page_has_tlxc_marker,  # noqa: F401 -- 供测试直接经 stream 模块访问
    scan_pdf_ops,
)
from texlate.core.models import PH_RX

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from typing import Any

    _ScanResult = tuple[
        dict[int, list[tuple[float, float, float, float]]],
        dict[int, list[dict[str, Any]]],
    ]

log = logging.getLogger(__name__)

_LINE_TOL = 2.5
_CJK_MIN = 0x2E7F
_COL_MIN_LINES = 8
_GUTTER_MIN_W = 10
_GUTTER_MIN_SIDE = 4
_ASCII_MAX = 128
_CJK_IDEO_LO = 0x4E00
_CJK_IDEO_HI = 0x9FFF
# MuPDF 非线程安全，串行化本模块全部 pymupdf 访问
_MUPDF_LOCK = threading.Lock()
# 顶带避开 A4 1 英寸页边距（72/842 ≈ 0.0855）
_CHROME_BAND_TOP = 0.072
_CHROME_BAND_BOT = 0.91
_CHROME_FOLIO_TOP = 0.058
_CHROME_FOLIO_BOT = 0.93
_CHROME_REPLAY_PAGES = 3
_FOLIO_CENTER_LO = 0.35
_FOLIO_CENTER_HI = 0.65
_FOLIO_OUTER_LO = 0.16
_FOLIO_OUTER_HI = 0.84
_FOLIO_RX = re.compile(r"^[\s\-–—·|()\[\]]*(\d{1,5})[\s\-–—·|()\[\]]*$")
# 重复键保留图表/定理/章节编号，避免误杀跨页独立标题
_CHROME_LABEL_PREFIX_RX = re.compile(
    r"^(?:table|tab|figure|fig|algorithm|alg|theorem|thm|lemma|lem|proposition|prop|"
    r"corollary|cor|definition|def|remark|rem|section|sec|appendix|app|listing|lst|"
    r"表|图|算法|定理|引理|命题|推论|定义|注|附录|第[一二三四五六七八九十百千万\d]+节)"
)


@dataclass(slots=True)
class RawChar:
    """单个非空白字形的归一化几何（顶向下页宽/页高 0..1 比例）。"""

    c: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(slots=True)
class LineGeom:
    """单条逻辑阅读行的字形列表及正文纵高包络（0..1 顶向下比例）。"""

    page: int
    prose_y0: float
    prose_y1: float
    chars: list[RawChar]


@dataclass(slots=True)
class CharStreamGeom:
    """归一流偏移到 ``(line_id, char_idx)`` 的等长反查表。"""

    lines: list[LineGeom]
    norm_line: array[int]
    norm_idx: array[int]


@dataclass(slots=True)
class CharStream:
    """PDF 字符流抽取结果：归一流文本、行界表、TLXC 标记表与可选字形几何。"""

    text: str
    bounds: list[tuple[int, int, float, float, float]]
    marks: dict[int, list[dict[str, Any]]]
    geom: CharStreamGeom | None = None


if TYPE_CHECKING:
    _RawLine = tuple[int, float, float, float, float, str, str, list[RawChar]]


@dataclass(slots=True)
class _MupdfPrescan:
    """MuPDF 轻量预扫结果（不滞留全书 ``rawdict`` 字典）。"""

    path: Path
    page_count: int
    dims: list[tuple[float, float]]
    marked_pages: set[int] | None
    xobj_cache: dict[int, bool]
    xobj_pages: set[int]
    xobj_tlxc_pages: set[int]

    def needs_scan(self, *, scan_tlxc: bool) -> bool:
        """与 ``scan_pdf_ops`` 早退条件一致，避免空跑线程池。"""
        return bool(self.xobj_pages) or (
            scan_tlxc and (self.marked_pages is None or bool(self.marked_pages))
        )


# 与前端 copylatex.ts texStrip 同形
_TEX_STRIP = (
    (PH_RX, " "),
    (re.compile(r"\$[^$]*\$|\\\([^)]*\\\)|\\\[[^\]]*\\\]"), " "),
    (re.compile(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?"), " "),
    (re.compile(r"[{}]"), " "),
    (re.compile(r"~"), " "),
    (re.compile(r"\\([%&#_])"), r"\1"),
    (re.compile(r"\\+"), " "),
)


def _tex_strip(s: str) -> str:
    for rx, rep in _TEX_STRIP:
        s = rx.sub(rep, s)
    return s


def _norm_chars(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return "".join(c for c in s if c.isalnum())


def _est_w(text: str, size: float) -> float:
    return sum(1.0 if ord(c) > _CJK_MIN else 0.55 for c in text) * size


def _cluster_lines(
    runs: list[tuple[float, float, float, str, float | None, list[RawChar]]],
) -> list[Any]:
    runs.sort(key=lambda r: (-r[0], r[1]))
    lines: list[Any] = []
    for y, x, sz, t, rw, sp_chars in runs:
        w = rw if rw is not None else _est_w(t, sz)
        if lines and abs(lines[-1][0] - y) <= _LINE_TOL:
            ln = lines[-1]
            ln[1].append((x, t, w, sp_chars))
            ln[2] = min(ln[2], x)
            ln[3] = max(ln[3], x + w)
            ln[4] = max(ln[4], sz)
        else:
            lines.append([y, [(x, t, w, sp_chars)], x, x + w, sz])
    for ln in lines:
        # 显式按 x 排序，避免 x 并列时元组比较触碰 list[RawChar]
        ln[1].sort(key=lambda p: p[0])
    return lines


def _reading_order(  # noqa: C901, PLR0912, PLR0915 -- 双栏中缝启发式阶梯
    lines: list[Any], width: float
) -> tuple[list[Any], tuple[float, float] | None]:
    if len(lines) < _COL_MIN_LINES:
        return lines, None
    lo, hi = width * 0.28, width * 0.72
    thr = max(2, int(len(lines) * 0.10))

    # 3pt 步进桶逐 part 计穿线，避开同基线合并行的虚 bbox 误杀真缝
    xs: list[float] = []
    x = lo
    while x < hi:
        xs.append(x)
        x += 3.0
    if not xs:
        return lines, None
    n_bins = len(xs)
    counts = [0] * n_bins
    inv_step = 1.0 / 3.0
    for ln in lines:
        last_b = -1
        for px, _t, pw, *_ in ln[1]:
            pe = px + pw
            if px < lo and pe > hi:
                continue
            if pe < lo or px >= hi:
                continue
            b0 = max(int((px - lo) * inv_step), 0)
            while b0 < n_bins and xs[b0] < px:
                b0 += 1
            if b0 <= last_b:
                b0 = last_b + 1
            if b0 >= n_bins:
                continue
            b1 = int((pe - lo) * inv_step)
            if b1 >= n_bins:
                b1 = n_bins - 1
            while b1 + 1 < n_bins and xs[b1 + 1] <= pe:
                b1 += 1
            while b1 >= b0 and xs[b1] > pe:
                b1 -= 1
            for b in range(b0, b1 + 1):
                counts[b] += 1
            last_b = max(last_b, b1)

    best_i = 0
    best_c = counts[0]
    for i in range(1, n_bins):
        if counts[i] < best_c:
            best_i, best_c = i, counts[i]
    if best_c > thr:
        return lines, None
    li = ri = best_i
    while li > 0 and counts[li - 1] <= thr:
        li -= 1
    while ri + 1 < n_bins and counts[ri + 1] <= thr:
        ri += 1
    gl = xs[li]
    gr = xs[ri]
    # 非扫描边界侧各外扩半步补偿 3pt 采样量化
    gw = gr - gl
    if li > 0:
        gw += 1.5
    if ri + 1 < n_bins:
        gw += 1.5
    if gw < _GUTTER_MIN_W:
        return lines, None
    g = (gl + gr) / 2
    split: list[Any] = []
    for ln in lines:
        if (
            len(ln[1]) > 1
            and ln[2] < gl
            and ln[3] > gr
            and not any(px < gl and px + pw > gr for px, _t, pw, *_ in ln[1])
        ):
            left = [p for p in ln[1] if p[0] + p[2] / 2 < g]
            right = [p for p in ln[1] if p[0] + p[2] / 2 >= g]
            if left and right:
                split.append(
                    [
                        ln[0],
                        left,
                        min(p[0] for p in left),
                        max(p[0] + p[2] for p in left),
                        ln[4],
                    ]
                )
                split.append(
                    [
                        ln[0],
                        right,
                        min(p[0] for p in right),
                        max(p[0] + p[2] for p in right),
                        ln[4],
                    ]
                )
                continue
        split.append(ln)
    # 拒绝单栏 ragged 页的假中缝
    if (
        sum(1 for ln in split if ln[3] <= gl) < _GUTTER_MIN_SIDE
        or sum(1 for ln in split if ln[2] >= gr) < _GUTTER_MIN_SIDE
    ):
        return lines, None
    lines = split
    spans = sorted(
        (ln for ln in lines if ln[2] < gl and ln[3] > gr), key=lambda ln: -ln[0]
    )
    col = [ln for ln in lines if not (ln[2] < gl and ln[3] > gr)]

    def cols(prev_y: float, next_y: float) -> list[Any]:
        reg = [ln for ln in col if next_y < ln[0] < prev_y]
        left = sorted(
            (ln for ln in reg if (ln[2] + ln[3]) / 2 < g), key=lambda ln: -ln[0]
        )
        right = sorted(
            (ln for ln in reg if (ln[2] + ln[3]) / 2 >= g), key=lambda ln: -ln[0]
        )
        return left + right

    out: list[Any] = []
    prev = float("inf")
    for s in spans:
        out.extend(cols(prev, s[0]))
        out.append(s)
        prev = s[0]
    out.extend(cols(prev, float("-inf")))
    return out, (gl, gr)


def _char_stream(path: Path, *, collect_marks: bool = False) -> CharStream:
    try:
        import pymupdf  # noqa: F401, PLC0415 -- AGPL 可选件探测
    except ImportError:
        pass
    else:
        try:
            stream, bounds, dims, marks, geom = _text_layer_impl(
                path, scan_tlxc=collect_marks
            )
        except Exception as exc:  # noqa: BLE001 -- pymupdf 坏档不拖全链
            log.warning(
                "seqpos: %s pymupdf 文本面失败(%s)——回落 pypdf 单遍",
                path.name,
                exc,
            )
        else:
            if marks:
                _mark_text_geom(marks, stream, bounds, dims)
            return CharStream(stream, bounds, marks, geom)
    return _char_stream_pypdf(path, collect_marks=collect_marks)


def _scan_one_side(
    pre: _MupdfPrescan, side: Path, *, collect_marks: bool
) -> _ScanResult | None:
    try:
        return _run_scan_pdf_ops(pre, scan_tlxc=collect_marks)
    except Exception as exc:  # noqa: BLE001 -- 单侧扫描异常仅降级该侧
        log.warning(
            "seqpos: %s pymupdf 文本面失败(%s)——回落 pypdf 单遍",
            side.name,
            exc,
        )
        return None


def _scan_pair_sides(
    prescans: list[_MupdfPrescan | None],
    sides: tuple[Path, Path],
    *,
    collect_marks: bool,
) -> list[_ScanResult | None]:
    pre0, pre1 = prescans
    need0 = pre0 is not None and pre0.needs_scan(scan_tlxc=collect_marks)
    need1 = pre1 is not None and pre1.needs_scan(scan_tlxc=collect_marks)
    if pre0 is not None and pre1 is not None and need0 and need1:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f0 = pool.submit(_run_scan_pdf_ops, pre0, scan_tlxc=collect_marks)
            f1 = pool.submit(_run_scan_pdf_ops, pre1, scan_tlxc=collect_marks)
            out: list[_ScanResult | None] = []
            for side, fut in zip(sides, (f0, f1), strict=True):
                try:
                    out.append(fut.result())
                except Exception as exc:  # noqa: BLE001 -- 单侧扫描异常仅降级该侧
                    log.warning(
                        "seqpos: %s pymupdf 文本面失败(%s)——回落 pypdf 单遍",
                        side.name,
                        exc,
                    )
                    out.append(None)
            return out
    scans: list[_ScanResult | None] = [
        ({}, {}) if pre is not None else None for pre in prescans
    ]
    for i, need in enumerate((need0, need1)):
        pre = prescans[i]
        if need and pre is not None:
            scans[i] = _scan_one_side(pre, sides[i], collect_marks=collect_marks)
    return scans


def _char_stream_pair(
    en_pdf: Path, zh_pdf: Path, *, collect_marks: bool = False
) -> tuple[CharStream, CharStream]:
    """抽取双侧字符流；两侧均需 ``scan_pdf_ops`` 时并发执行 pypdf 扫描。"""
    try:
        import pymupdf  # noqa: F401, PLC0415 -- AGPL 可选件探测
    except ImportError:
        return (
            _char_stream_pypdf(en_pdf, collect_marks=collect_marks),
            _char_stream_pypdf(zh_pdf, collect_marks=collect_marks),
        )

    sides = (en_pdf, zh_pdf)
    prescans: list[_MupdfPrescan | None] = [None, None]
    for i, path in enumerate(sides):
        try:
            prescans[i] = _prescan_mupdf(path, scan_tlxc=collect_marks)
        except Exception as exc:  # noqa: BLE001 -- 单侧坏档仅降级该侧
            log.warning(
                "seqpos: %s pymupdf 文本面失败(%s)——回落 pypdf 单遍",
                path.name,
                exc,
            )

    scans = _scan_pair_sides(prescans, sides, collect_marks=collect_marks)
    results: list[CharStream] = []
    for i, path in enumerate(sides):
        pre = prescans[i]
        scan = scans[i]
        if pre is not None and scan is not None:
            try:
                raw_lines = _extract_raw_lines_mupdf(pre, scan[0])
                stream, bounds, dims, marks, geom = _assemble_text_layer(
                    pre, raw_lines, scan[1]
                )
                if marks:
                    _mark_text_geom(marks, stream, bounds, dims)
                results.append(CharStream(stream, bounds, marks, geom))
                continue
            except Exception as exc:  # noqa: BLE001 -- pymupdf 坏档不拖全链
                log.warning(
                    "seqpos: %s pymupdf 文本面失败(%s)——回落 pypdf 单遍",
                    path.name,
                    exc,
                )
        results.append(_char_stream_pypdf(path, collect_marks=collect_marks))
    return results[0], results[1]


def _char_stream_pypdf(  # noqa: C901 -- 页循环 + 双 visitor 平铺
    path: Path, *, collect_marks: bool = False
) -> CharStream:
    from pypdf import PdfReader  # noqa: PLC0415 -- 懒载重依赖

    chars: list[str] = []
    bounds: list[tuple[int, int, float, float, float]] = []
    marks: dict[int, list[dict[str, Any]]] = {}
    mstack: list[dict[str, Any] | None] = []
    char_off = 0
    with contextlib.closing(PdfReader(str(path))) as reader:
        for pi, page in enumerate(reader.pages):
            runs: list[
                tuple[float, float, float, str, float | None, list[RawChar]]
            ] = []
            height = float(page.mediabox.height)
            width = float(page.mediabox.width)
            mstack.clear()

            def vt(
                text: str,
                cm: list[float],
                tm: list[float],
                font: object,  # noqa: ARG001 -- 签名由 pypdf 定死
                size: float,
                _runs: list[
                    tuple[float, float, float, str, float | None, list[RawChar]]
                ] = runs,
                _st: list[dict[str, Any] | None] = mstack,
                _h: float = height,
                _w: float = width,
            ) -> None:
                if not text.strip():
                    return
                y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
                x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
                _runs.append((y, x, float(size or 10.0), text, None, []))
                occ = next((e for e in reversed(_st) if e is not None), None)
                if occ is not None:
                    t = text.strip()
                    occ["text"].append(t)
                    occ["chars"] += len(t)
                    if occ["fraction"] is None:
                        occ["fraction"] = round(
                            1 - (y + _ASC * float(size or 10.0)) / _h, 5
                        )
                        occ["x"] = round(x / _w, 5)

            def vob(
                op: bytes,
                args: list[object],
                cm: list[float],  # noqa: ARG001 -- 签名由 pypdf 定死
                tm: list[float],  # noqa: ARG001 -- 同上；锚位改由 vt 首 run 记
                _pi: int = pi,
                _st: list[dict[str, Any] | None] = mstack,
                _marks: dict[int, list[dict[str, Any]]] = marks,
            ) -> None:
                if op == b"EMC":
                    if _st:
                        _st.pop()
                    return
                if op != b"BDC":
                    return
                seq = _bdc_seq(args)
                if seq < 0:
                    _st.append(None)  # 外来 BDC 占位，防配对 EMC 误弹里层 mark
                    return
                occ: dict[str, Any] = {
                    "page": _pi + 1,
                    "fraction": None,
                    "x": None,
                    "text": [],
                    "chars": 0,
                }
                _marks.setdefault(seq, []).append(occ)
                _st.append(occ)

            try:
                page.extract_text(
                    visitor_text=vt,
                    visitor_operand_before=vob if collect_marks else None,
                )
            except Exception as exc:  # noqa: BLE001 -- 单页坏不拖全文档
                log.debug(
                    "seqpos: %s p%d extract_text failed: %s", path.name, pi + 1, exc
                )
                continue
            ordered, _gut = _reading_order(_cluster_lines(runs), width)
            for ln in ordered:
                nc = _norm_chars("".join(p[1] for p in ln[1]))
                if not nc:
                    continue
                bounds.append(
                    (
                        char_off,
                        pi + 1,
                        round(1 - (ln[0] + _ASC * ln[4]) / height, 5),
                        round(ln[2] / width, 5),
                        round(ln[3] / width, 5),
                    )
                )
                chars.append(nc)
                char_off += len(nc)
    for occs in marks.values():
        for occ in occs:
            occ["text"] = "".join(occ["text"])
    return CharStream("".join(chars), bounds, marks, geom=None)


def _prose_band(chars: list[RawChar]) -> tuple[float, float]:
    if not chars:
        return 0.0, 0.0
    heights = sorted(max(1e-5, c.y1 - c.y0) for c in chars)
    med_h = heights[len(heights) // 2]
    lo_h, hi_h = med_h * 0.6, med_h * 1.45
    core = [c for c in chars if lo_h <= (c.y1 - c.y0) <= hi_h] or chars
    y0s = sorted(c.y0 for c in core)
    y1s = sorted(c.y1 for c in core)
    q_lo = max(0, len(y0s) // 10)
    q_hi = min(len(y1s) - 1, len(y1s) - 1 - len(y1s) // 10)
    py0 = max(0.0, min(1.0, y0s[q_lo]))
    py1 = max(py0, min(1.0, y1s[q_hi]))
    return py0, py1


def _chrome_replay_key(norm: str) -> str:
    if _CHROME_LABEL_PREFIX_RX.match(norm):
        return norm
    return re.sub(r"\d+", "", norm)


def _is_folio_line(pg: int, x0: float, x1: float, raw: str) -> bool:
    fm = _FOLIO_RX.match(raw)
    if fm is None:
        return False
    cx = (x0 + x1) * 0.5
    folio_pos = (
        (_FOLIO_CENTER_LO <= cx <= _FOLIO_CENTER_HI)
        or cx < _FOLIO_OUTER_LO
        or cx > _FOLIO_OUTER_HI
    )
    return folio_pos or abs(int(fm.group(1)) - pg) <= 1


def _filter_chrome_lines(
    page_rows: list[tuple[int, float, float, float, float, str, str, list[RawChar]]],
) -> list[tuple[int, float, float, float, float, str, str, list[RawChar]]]:
    if not page_rows:
        return page_rows
    replay_pages: dict[tuple[str, float], set[int]] = {}
    for pg, fr, _x0, _x1, _sz, _raw, norm, _chars in page_rows:
        if fr < _CHROME_BAND_TOP or fr > _CHROME_BAND_BOT:
            key = _chrome_replay_key(norm)
            if key:
                replay_pages.setdefault((key, round(fr, 2)), set()).add(pg)
    replay_keys = {
        k for k, pgs in replay_pages.items() if len(pgs) >= _CHROME_REPLAY_PAGES
    }
    kept: list[tuple[int, float, float, float, float, str, str, list[RawChar]]] = []
    for row in page_rows:
        pg, fr, x0, x1, _sz, raw, norm, _chars = row
        if fr < _CHROME_BAND_TOP or fr > _CHROME_BAND_BOT:
            if (fr < _CHROME_FOLIO_TOP or fr > _CHROME_FOLIO_BOT) and _is_folio_line(
                pg, x0, x1, raw
            ):
                continue
            key = _chrome_replay_key(norm)
            if key and (key, round(fr, 2)) in replay_keys:
                continue
        kept.append(row)
    return kept


def _clear_exc_frames(exc: BaseException) -> None:
    """清理异常回溯帧局部引用，防止损坏 PDF 打开失败时滞留 MuPDF 文件句柄。"""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        cur = pending.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if cur.__traceback__ is not None:
            traceback.clear_frames(cur.__traceback__)
        if cur.__cause__ is not None:
            pending.append(cur.__cause__)
        if cur.__context__ is not None:
            pending.append(cur.__context__)


def _open_mupdf(pymupdf_mod: Any, path: Path) -> Any:  # noqa: ANN401 -- 可选依赖懒载
    """从磁盘路径打开 PDF（避免整档 ``read_bytes`` 缓冲），失败时立即释放回溯句柄。"""
    try:
        return pymupdf_mod.open(str(path))
    except Exception as exc:
        _clear_exc_frames(exc)
        raise


def _prescan_page_xobjects(  # noqa: PLR0913 -- 状态参数显式传入避免闭包
    doc: Any,  # noqa: ANN401 -- 可选依赖懒载
    page: Any,  # noqa: ANN401 -- 可选依赖懒载
    pi: int,
    name: str,
    *,
    xobj_cache: dict[int, bool],
    xobj_pages: set[int],
    xobj_tlxc_pages: set[int],
) -> None:
    try:
        for entry in page.get_xobjects():
            xref = int(entry[0])
            if xref <= 0:
                xobj_tlxc_pages.add(pi)
                continue
            cached = xobj_cache.get(xref)
            if cached is None:
                xstream = doc.xref_stream(xref)
                if isinstance(xstream, (bytes, bytearray)):
                    cached = _SEQ_MARK_BYTES in xstream
                    xobj_cache[xref] = cached
                else:
                    cached = True
            if cached:
                xobj_tlxc_pages.add(pi)
            elif int(entry[2]) == 0:
                xobj_pages.add(pi)
    except Exception as exc:  # noqa: BLE001 -- 单页异常保守标记含 /TLXC 且跳过排除
        xobj_tlxc_pages.add(pi)
        log.debug("seqpos: %s p%d xobject scan failed: %s", name, pi + 1, exc)


def _page_needs_tlxc_scan(page: Any) -> bool:  # noqa: ANN401 -- 可选依赖懒载
    try:
        raw = page.read_contents()
        return not isinstance(raw, (bytes, bytearray)) or _SEQ_MARK_BYTES in raw
    except Exception:  # noqa: BLE001 -- 结构异常/坏流保守回落扫描，永不漏标
        return True


def _prescan_mupdf(path: Path, *, scan_tlxc: bool) -> _MupdfPrescan:
    import pymupdf  # noqa: PLC0415 -- 懒载重依赖

    dims: list[tuple[float, float]] = []
    marked_pages: set[int] | None = set() if scan_tlxc else None
    xobj_cache: dict[int, bool] = {}
    xobj_pages: set[int] = set()
    xobj_tlxc_pages: set[int] = set()
    with _MUPDF_LOCK, _open_mupdf(pymupdf, path) as doc:
        page_count = doc.page_count
        for pi in range(page_count):
            page = doc[pi]
            width = float(page.rect.width) or 1.0
            height = float(page.rect.height) or 1.0
            dims.append((width, height))
            _prescan_page_xobjects(
                doc,
                page,
                pi,
                path.name,
                xobj_cache=xobj_cache,
                xobj_pages=xobj_pages,
                xobj_tlxc_pages=xobj_tlxc_pages,
            )
            if marked_pages is not None and (
                pi in xobj_tlxc_pages or _page_needs_tlxc_scan(page)
            ):
                marked_pages.add(pi)
    return _MupdfPrescan(
        path=path,
        page_count=page_count,
        dims=dims,
        marked_pages=marked_pages,
        xobj_cache=xobj_cache,
        xobj_pages=xobj_pages,
        xobj_tlxc_pages=xobj_tlxc_pages,
    )


def _run_scan_pdf_ops(pre: _MupdfPrescan, *, scan_tlxc: bool) -> _ScanResult:
    return scan_pdf_ops(
        pre.path,
        pre.dims,
        xobj_pages=pre.xobj_pages,
        marked_pages=pre.marked_pages,
        collect_marks=scan_tlxc,
        fitz_xobj_tlxc=pre.xobj_cache,
        xobj_tlxc_pages=pre.xobj_tlxc_pages,
    )


def _extract_raw_lines_mupdf(  # noqa: C901, PLR0912, PLR0915 -- 逐页 rawdict 流式抽取与过滤
    pre: _MupdfPrescan,
    excl_by_page: dict[int, list[tuple[float, float, float, float]]],
) -> list[_RawLine]:
    raw_lines: list[_RawLine] = []
    if pre.page_count == 0:
        return raw_lines
    import pymupdf  # noqa: PLC0415 -- 懒载重依赖

    # 关闭 TEXT_PRESERVE_IMAGES 避免无谓解码内嵌图像
    rawdict_flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    raw_char_cls = RawChar
    with _MUPDF_LOCK, _open_mupdf(pymupdf, pre.path) as doc:
        for pi, (width, height) in enumerate(pre.dims):
            try:
                dd = doc[pi].get_text("rawdict", flags=rawdict_flags)
            except Exception as exc:  # noqa: BLE001 -- 单页坏不拖全文档
                log.debug(
                    "seqpos: %s p%d pymupdf rawdict failed: %s",
                    pre.path.name,
                    pi + 1,
                    exc,
                )
                continue
            if dd is None:
                continue
            inv_w = 1.0 / width
            inv_h = 1.0 / height
            excl_bboxes = excl_by_page.get(pi)
            runs: list[
                tuple[float, float, float, str, float | None, list[RawChar]]
            ] = []
            for blk in dd["blocks"]:
                if blk.get("type") != 0:
                    continue
                for ln in blk["lines"]:
                    for sp in ln["spans"]:
                        bb = sp.get("bbox")
                        has_sp_bb = bb is not None and len(bb) >= _BBOX_LEN
                        if has_sp_bb and excl_bboxes:
                            cx = (float(bb[0]) + float(bb[2])) * 0.5 * inv_w
                            cy = (float(bb[1]) + float(bb[3])) * 0.5 * inv_h
                            if any(
                                ex0 <= cx <= ex1 and ey0 <= cy <= ey1
                                for ex0, ey0, ex1, ey1 in excl_bboxes
                            ):
                                continue
                        sp_raw = sp.get("chars")
                        if sp_raw:
                            t_parts: list[str] = []
                            sp_chars: list[RawChar] = []
                            fallback_cb = bb if has_sp_bb else None
                            for ch in sp_raw:
                                c_val = ch.get("c")
                                if not c_val:
                                    continue
                                t_parts.append(c_val)
                                if c_val.isspace():
                                    continue
                                cb = ch.get("bbox")
                                if cb is None or len(cb) < _BBOX_LEN:
                                    cb = fallback_cb
                                    if cb is None:
                                        continue
                                x0f = cb[0] * inv_w
                                y0f = cb[1] * inv_h
                                x1f = cb[2] * inv_w
                                y1f = cb[3] * inv_h
                                sp_chars.append(
                                    raw_char_cls(
                                        c=c_val,
                                        x0=0.0 if x0f < 0.0 else min(x0f, 1.0),
                                        y0=0.0 if y0f < 0.0 else min(y0f, 1.0),
                                        x1=0.0 if x1f < 0.0 else min(x1f, 1.0),
                                        y1=0.0 if y1f < 0.0 else min(y1f, 1.0),
                                    )
                                )
                            t = "".join(t_parts)
                            if not t.strip():
                                continue
                        else:
                            t = sp.get("text", "")
                            if not isinstance(t, str) or not t.strip():
                                continue
                            if has_sp_bb:
                                sx0 = max(0.0, min(1.0, float(bb[0]) * inv_w))
                                sy0 = max(0.0, min(1.0, float(bb[1]) * inv_h))
                                sx1 = max(0.0, min(1.0, float(bb[2]) * inv_w))
                                sy1 = max(0.0, min(1.0, float(bb[3]) * inv_h))
                                sp_chars = [
                                    raw_char_cls(
                                        c=c_val, x0=sx0, y0=sy0, x1=sx1, y1=sy1
                                    )
                                    for c_val in t
                                    if not c_val.isspace()
                                ]
                            else:
                                sp_chars = []
                        if not has_sp_bb:
                            continue
                        org = sp.get("origin")
                        if org is not None:
                            y_bu = height - float(org[1])
                            x = float(org[0])
                        else:
                            y_bu = height - float(bb[3])
                            x = float(bb[0])
                        real_w = float(bb[2]) - float(bb[0])
                        runs.append(
                            (
                                y_bu,
                                x,
                                float(sp.get("size") or 10.0),
                                t,
                                real_w,
                                sp_chars,
                            )
                        )
            ordered, _gut = _reading_order(_cluster_lines(runs), width)
            for ln in ordered:
                raw_text = "".join(p[1] for p in ln[1]).strip()
                if not raw_text:
                    continue
                norm = _norm_chars(raw_text)
                if not norm:
                    continue
                line_chars: list[RawChar] = []
                for p in ln[1]:
                    if p[3]:
                        line_chars.extend(p[3])
                fr = round(1 - (ln[0] + _ASC * ln[4]) / height, 5)
                x0 = round(ln[2] / width, 5)
                x1 = round(ln[3] / width, 5)
                raw_lines.append(
                    (pi + 1, fr, x0, x1, ln[4], raw_text, norm, line_chars)
                )
    return raw_lines


def _normalize_line_chars(
    line_chars: list[RawChar],
    line_id: int,
    norm_line: array[int],
    norm_idx: array[int],
) -> str:
    emitted: list[str] = []
    normalize = unicodedata.normalize
    combining = unicodedata.combining
    for raw_idx, rc in enumerate(line_chars):
        ch_s = rc.c
        if len(ch_s) == 1:
            cp = ord(ch_s)
            if cp < _ASCII_MAX:
                lc = ch_s.lower()
                if lc.isalnum():
                    emitted.append(lc)
                    norm_line.append(line_id)
                    norm_idx.append(raw_idx)
                continue
            if _CJK_IDEO_LO <= cp <= _CJK_IDEO_HI:
                emitted.append(ch_s)
                norm_line.append(line_id)
                norm_idx.append(raw_idx)
                continue
        for fc in normalize("NFKD", ch_s):
            if combining(fc):
                continue
            lc = fc.lower()
            if lc.isalnum():
                emitted.append(lc)
                norm_line.append(line_id)
                norm_idx.append(raw_idx)
    return "".join(emitted)


def _assemble_text_layer(
    pre: _MupdfPrescan,
    raw_lines: list[_RawLine],
    marks: dict[int, list[dict[str, Any]]],
) -> tuple[
    str,
    list[tuple[int, int, float, float, float]],
    list[tuple[float, float]],
    dict[int, list[dict[str, Any]]],
    CharStreamGeom,
]:
    kept_lines = _filter_chrome_lines(raw_lines)
    chars_out: list[str] = []
    bounds: list[tuple[int, int, float, float, float]] = []
    geom_lines: list[LineGeom] = []
    norm_line: array[int] = array("I")
    norm_idx: array[int] = array("I")
    char_off = 0
    for pg, fr, x0, x1, _sz, _raw, norm, line_chars in kept_lines:
        if line_chars:
            line_id = len(geom_lines)
            py0, py1 = _prose_band(line_chars)
            geom_lines.append(LineGeom(pg, py0, py1, line_chars))
            nc = _normalize_line_chars(line_chars, line_id, norm_line, norm_idx)
        else:
            nc = norm
            if nc:
                line_id = len(geom_lines)
                geom_lines.append(LineGeom(pg, max(0.0, fr), min(1.0, fr + 0.015), []))
                norm_line.extend([line_id] * len(nc))
                norm_idx.extend([0] * len(nc))
        if not nc:
            continue
        bounds.append((char_off, pg, fr, x0, x1))
        chars_out.append(nc)
        char_off += len(nc)
    return (
        "".join(chars_out),
        bounds,
        pre.dims,
        marks,
        CharStreamGeom(geom_lines, norm_line, norm_idx),
    )


def _text_layer_impl(
    path: Path, *, scan_tlxc: bool = False
) -> tuple[
    str,
    list[tuple[int, int, float, float, float]],
    list[tuple[float, float]],
    dict[int, list[dict[str, Any]]],
    CharStreamGeom,
]:
    pre = _prescan_mupdf(path, scan_tlxc=scan_tlxc)
    excl_by_page, marks = (
        _run_scan_pdf_ops(pre, scan_tlxc=scan_tlxc)
        if pre.needs_scan(scan_tlxc=scan_tlxc)
        else ({}, {})
    )
    raw_lines = _extract_raw_lines_mupdf(pre, excl_by_page)
    return _assemble_text_layer(pre, raw_lines, marks)


def _marks_layer(
    path: Path,
    dims: list[tuple[float, float]],
    *,
    marked_pages: set[int] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    _excl, marks = scan_pdf_ops(
        path,
        dims,
        xobj_pages=set(),
        marked_pages=marked_pages,
        collect_marks=True,
    )
    return marks


_MARK_TOP_TOL = 0.004
_MARK_TIE_TOL = 0.002
_MARK_XTOL_PT = 6.0


def _pick_mark_owner(cands: list[tuple[int, int, float, float]], fr: float) -> int:
    if len(cands) == 1:
        return cands[0][0]

    def _owner_key(
        c: tuple[int, int, float, float],
    ) -> tuple[int, int, float, float, int, int]:
        cid, cseq, cmin, cmax = c
        dy = max(cmin - fr, fr - cmax, 0.0)
        after_start = 0 if fr >= cmin - _MARK_TIE_TOL else 1
        if dy <= _MARK_TIE_TOL:
            return (0, after_start, -cmin, round(dy, 5), -cseq, -cid)
        return (1, after_start, round(dy, 5), -cmin, -cseq, -cid)

    return min(cands, key=_owner_key)[0]


def _contiguous_runs(
    bis: list[int],
    bounds: list[tuple[int, int, float, float, float]],
    stream_len: int,
) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    cur_s = cur_e = bis[0]
    for bi in bis[1:]:
        if bi == cur_e + 1:
            cur_e = bi
        else:
            out.append(
                (
                    bounds[cur_s][0],
                    bounds[cur_e + 1][0] if cur_e + 1 < len(bounds) else stream_len,
                )
            )
            cur_s = cur_e = bi
    out.append(
        (
            bounds[cur_s][0],
            bounds[cur_e + 1][0] if cur_e + 1 < len(bounds) else stream_len,
        )
    )
    return out


def _longest_contiguous_run(bis: list[int]) -> tuple[int, int]:
    best_s = best_e = cur_s = cur_e = bis[0]
    for bi in bis[1:]:
        if bi == cur_e + 1:
            cur_e = bi
        else:
            if cur_e - cur_s > best_e - best_s:
                best_s, best_e = cur_s, cur_e
            cur_s = cur_e = bi
    if cur_e - cur_s > best_e - best_s:
        best_s, best_e = cur_s, cur_e
    return best_s, best_e


def _mark_text_geom(  # noqa: C901 -- 行顶匹配与唯一归属分配同流
    marks: dict[int, list[dict[str, Any]]],
    stream: str,
    bounds: list[tuple[int, int, float, float, float]],
    dims: list[tuple[float, float]],
) -> None:
    by_page: dict[int, list[int]] = {}
    for i, b in enumerate(bounds):
        by_page.setdefault(b[1], []).append(i)

    cands_by_line: dict[int, list[tuple[int, int, float, float]]] = {}
    all_occs: list[tuple[int, dict[str, Any]]] = []
    occ_id = 0
    for seq, occs in marks.items():
        for occ in occs:
            runs = occ.pop("runs", None) or []
            cur_id = occ_id
            occ_id += 1
            all_occs.append((cur_id, occ))
            if not (runs and occ["fraction"] is not None and occ["page"] <= len(dims)):
                continue
            w, h = dims[occ["page"] - 1]
            min_top = min(1 - (y + _ASC * sz) / h for y, _x, sz, _wd in runs)
            max_top = max(1 - (y + _ASC * sz) / h for y, _x, sz, _wd in runs)
            x_lo = min(x for _y, x, _sz, _wd in runs)
            x_hi = max(x + wd for _y, x, _sz, wd in runs)
            for bi in by_page.get(occ["page"], []):
                _off, _pg, fr, x0, x1 = bounds[bi]
                if not (min_top - _MARK_TOP_TOL <= fr <= max_top + _MARK_TOP_TOL):
                    continue
                if x1 * w < x_lo - _MARK_XTOL_PT or x0 * w > x_hi + _MARK_XTOL_PT:
                    continue
                cands_by_line.setdefault(bi, []).append((cur_id, seq, min_top, max_top))

    owned_by_occ: dict[int, list[int]] = {}
    for bi in sorted(cands_by_line):
        owner = _pick_mark_owner(cands_by_line[bi], bounds[bi][2])
        owned_by_occ.setdefault(owner, []).append(bi)

    for cur_id, occ in all_occs:
        bis = owned_by_occ.get(cur_id)
        if not bis:
            occ["text"] = ""
            continue
        text_parts: list[str] = []
        for bi in bis:
            off = bounds[bi][0]
            end = bounds[bi + 1][0] if bi + 1 < len(bounds) else len(stream)
            text_parts.append(stream[off:end])
        occ["text"] = "".join(text_parts)
        # stream_span 取最长连续段防跨页凸包串栏
        occ["stream_spans"] = _contiguous_runs(bis, bounds, len(stream))
        s_bi, e_bi = _longest_contiguous_run(bis)
        first_off = bounds[s_bi][0]
        last_end = bounds[e_bi + 1][0] if e_bi + 1 < len(bounds) else len(stream)
        occ["stream_span"] = (first_off, last_end)


_FONT_CACHE_VAR: contextvars.ContextVar[dict[tuple[int, int, int], Any] | None] = (
    contextvars.ContextVar("texlate_pypdf_font_cache", default=None)
)
_FONT_HOOK_LOCK = threading.Lock()
_FONT_HOOK_INSTALLED = False


def _install_font_cache_hook() -> None:
    global _FONT_HOOK_INSTALLED  # noqa: PLW0603 -- 进程级一次性安装哨兵
    if _FONT_HOOK_INSTALLED:
        return
    with _FONT_HOOK_LOCK:
        if _FONT_HOOK_INSTALLED:
            return
        from pypdf._font import Font  # noqa: PLC0415 -- 与 PdfReader 同例懒载

        orig = Font.__dict__["from_font_resource"]
        call = orig.__func__

        def _ffr(cls: Any, d: Any) -> Any:  # noqa: ANN401 -- pypdf 内部型不在仓内契约
            fcache = _FONT_CACHE_VAR.get()
            if fcache is None:
                return call(cls, d)
            ref = getattr(d, "indirect_reference", None)
            if ref is None:
                return call(cls, d)
            key = (id(ref.pdf), ref.idnum, ref.generation)
            if key not in fcache:
                fcache[key] = call(cls, d)
            return fcache[key]

        cast("Any", Font).from_font_resource = classmethod(_ffr)
        _FONT_HOOK_INSTALLED = True


@contextlib.contextmanager
def _font_cache_ctx() -> Iterator[None]:
    # 用 ContextVar 隔离并发请求的 pypdf Font 缓存
    _install_font_cache_hook()
    token = _FONT_CACHE_VAR.set({})
    try:
        yield
    finally:
        _FONT_CACHE_VAR.reset(token)
