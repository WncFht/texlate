"""seqpos.stream — 归一字母表 + PDF → 归一字符流抽取 (seqpos 子包叶)。

两侧归一原语：``_tex_strip``（LaTeX 源 → 渲染态近似，与前端
``copylatex.ts texStrip`` 同形——needle 侧）与 ``_norm_chars``
（纯 alnum 小写流——流/针/标内文本三侧共用）。两侧同形则字体丢
空格、断行连字符、标点渲染差全部免疫。

``_char_stream`` 双遍架构（pymupdf 可用时）——文本面与标记面各取最强
解码器；缺席/失败回落 ``_char_stream_pypdf`` 单遍老路。行界记
``(char_off,page,frac,x,x1)``——x/x1 是段左右缘页宽分位，栏判定/
阅读序键 ``(page,col,frac)`` 的原料 + 宽行 snap 幅面。
``_font_cache_ctx`` 按字体间接引用跨页缓存 pypdf Font（CMap 重解析
是抽取绝对大头），供调用方 ``compute_seqpos`` 包界。
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import re
import threading
import unicodedata
from array import array
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from texlate.compile.align.pdf_ops import (
    _ASC,
    _BBOX_LEN,
    _SEQ_MARK_BYTES,
    _bdc_seq,
    _fitz_page_has_tlxc,
    _page_has_tlxc_marker,  # noqa: F401 -- 供测试直接经 stream 模块访问
    scan_pdf_ops,
)
from texlate.core.nets import PH_RX

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from typing import Any

log = logging.getLogger(__name__)

#: 行聚类 y 容差（pt，底向上坐标同线合并）
_LINE_TOL = 2.5
#: CJK 全宽下界（_est_w 栏切宽度粗估）
_CJK_MIN = 0x2E7F
#: 双栏检测下限行数 / 中缝最小宽度（pt）
_COL_MIN_LINES = 8
_GUTTER_MIN_W = 10
_GUTTER_MIN_SIDE = 4
#: ASCII 与常用 CJK 统一表意文字区间（NFKD 恒等快路径）
_ASCII_MAX = 128
_CJK_IDEO_LO = 0x4E00
_CJK_IDEO_HI = 0x9FFF
#: MuPDF 1.28.2 非线程安全——串行化本模块全部 pymupdf 文档访问
_MUPDF_LOCK = threading.Lock()
#: 页眉/页脚/页码（chrome）过滤带与纯页码正则（顶带避开 A4 1 英寸页边距 72/842≈0.0855）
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
#: 编号图表/定理/章节前缀：重复判定键保留数字，避免误杀跨页 Table 1/2/3 等独立标题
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
    """归一流字符偏移 → ``(LineGeom 索引, 行内 RawChar 索引)`` 的紧凑反查表。

    ``norm_line`` 与 ``norm_idx`` 均为 ``array('I')``，且恒满足
    ``len(norm_line) == len(norm_idx) == len(norm_stream)``（NFKD 1→N 展开同步追加）。
    """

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


#: 与前端 ``copylatex.ts texStrip`` 同形——LaTeX 源 → 渲染态近似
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
    """归一到纯字母数字小写流。

    空格/标点全剥，两侧同形则字体丢空格、断行连字符、标点渲染差
    全部免疫（NFKD 顺带折叠连字/兼容形）。
    """
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return "".join(c for c in s if c.isalnum())


# ---------------------------------------------------------------- 字符流抽取


def _est_w(text: str, size: float) -> float:
    """Run 宽度粗估（仅栏切分用）——CJK 全宽、其余 ~0.55em。"""
    return sum(1.0 if ord(c) > _CJK_MIN else 0.55 for c in text) * size


def _cluster_lines(
    runs: list[tuple[float, float, float, str, float | None, list[RawChar]]],
) -> list[Any]:
    """(y,x,size,text,实测宽|None,sp_chars) → [y, parts[(x,text,w,sp_chars)], x0, x1, max_sz]。

    pymupdf 路喂真实 span 宽与字形列表——_est_w 估宽过冲会把同基线左右栏聚行
    的虚幅面推过中缝，跨缝拆分闸失效、bound x1 胀到 0.89 抢对栏点击。
    ``None`` 走 ``_est_w`` 兜底（pypdf 路）。
    """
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


def _reading_order(  # noqa: C901, PLR0912, PLR0915 -- 中缝扫描/左右归类/跨栏行重排为同一排版启发式阶梯，拆散反失上下文
    lines: list[Any], width: float
) -> tuple[list[Any], tuple[float, float] | None]:
    """双栏检测 → (重排行，中缝带 (gl,gr) | None)。

    页宽中段 28%~72% 扫最少穿线的竖带作中缝——穿线按 part 覆盖计：
    同基线左右栏被聚成一行时其 bbox 横贯整带，按行 bbox 计数会把所有
    候选 x 顶过阈值误杀真缝（merged-row 双栏页实证）。整带跨越行
    （标题/跨栏图题）对所有候选 x 等权计数，穿越计数一律排除（IEEE
    首页实证）。跨缝多 part 行先在缝带拆成两条独立行再分类——左右栏
    文字永不 join 进同一 run；part 自身跨缝（通栏标题 run）不拆，留
    给 span 判为区界。区内先左栏顶到底、再右栏。无可靠中缝 → 单栏原序。
    """
    if len(lines) < _COL_MIN_LINES:
        return lines, None
    lo, hi = width * 0.28, width * 0.72
    thr = max(2, int(len(lines) * 0.10))

    # 预计算 3pt 步进桶上的逐 part 穿线计数（每行每桶最多计 1 票，与原 cross(x) 严格等价）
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
    # 采样量化修正：探针撞 >thr 停步时缝缘真值落在相邻两样本之间，
    # 各侧外扩半步取中点估计——3pt 采样把 ~12pt 物理缝量成 9pt 会
    # 假阴性丢整页栏序（带内 0 穿线两侧 45+ 实证）；
    # 探针撞 lo/hi 扫描界的方向不外扩（真界未知，保守不加）。
    gw = gr - gl
    if li > 0:
        gw += 1.5
    if ri + 1 < n_bins:
        gw += 1.5
    if gw < _GUTTER_MIN_W:
        return lines, None
    g = (gl + gr) / 2
    # 跨缝多 part 行（同基线左右栏合并行）拆成左/右两条独立行——
    # 拆分后各行自带 x0，发射侧自然落成两个带各自 bounds 的流段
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
    # 臆造中缝闸：单栏 ragged 页的右浮动行（落款/右对齐块）会把留白
    # 撑成假缝，少数浮动行被划进右栏沉底重排——拆分后双侧行数任一
    # 侧过少即非真双栏（对抗复核探针实证 y=365 行被排到页尾）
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
    """PDF → :class:`CharStream`（归一流、行界、标记、可选 ``rawdict`` 字形几何）。

    双遍架构（pymupdf 可用时）——文本与字形几何走关闭 ``TEXT_PRESERVE_IMAGES`` 的
    ``get_text("rawdict")``，Form XObject 排除盒与 ``/TLXC`` 标记面由 ``pdf_ops.scan_pdf_ops``
    单次打开 ``PdfReader``、单遍扫描产出；pymupdf 缺席或失败时回落 ``_char_stream_pypdf``。
    """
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


def _char_stream_pypdf(  # noqa: C901 -- 页循环 + 双 visitor 平铺是抽取语义本体
    path: Path, *, collect_marks: bool = False
) -> CharStream:
    """Pypdf 单遍老路（pymupdf 缺席兜底）——文本/行界/标记同一遍抽取（``geom=None``）。

    ``visitor_text`` 的 tm 是局部矩阵——绝对位须复合 cm：
    ``x=tm4*cm0+tm5*cm2+cm4, y=tm4*cm1+tm5*cm3+cm5``（底向上）。
    无 ToUnicode 的 CJK 字体出乱码码点——zh 文本匹配死路，下游
    ``zh_dead`` 判据兜底。标记 occurrence 的 ``text`` 直接收 vt
    run 文本（en 正常、zh 乱码由 dead 判定豁免 cov 校验）。
    """
    from pypdf import PdfReader  # noqa: PLC0415 -- 与 align.py 同例懒载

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
                    _st.append(None)  # 外来/无 MCID BDC 占位——配对 EMC 不吃里层 mark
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
    """根据行内非空白字形计算稳定的正文纵高包络 ``(prose_y0, prose_y1)``。

    排除极端偏离中位字高的上/下标或大号根号/积分符号，避免高亮框异常拉高或压扁。
    """
    if not chars:
        return 0.0, 0.0
    heights = sorted(max(1e-5, c.y1 - c.y0) for c in chars)
    med_h = heights[len(heights) // 2]
    lo_h, hi_h = med_h * 0.6, med_h * 1.45
    core = [c for c in chars if lo_h <= (c.y1 - c.y0) <= hi_h] or chars
    y0s = sorted(c.y0 for c in core)
    y1s = sorted(c.y1 for c in core)
    # 取核心字形的温和上下包络，兼顾基线对齐与 ascender/descender 覆盖
    q_lo = max(0, len(y0s) // 10)
    q_hi = min(len(y1s) - 1, len(y1s) - 1 - len(y1s) // 10)
    py0 = max(0.0, min(1.0, y0s[q_lo]))
    py1 = max(py0, min(1.0, y1s[q_hi]))
    return py0, py1


def _chrome_replay_key(norm: str) -> str:
    """生成页眉页脚重复判定键；图表/定理/章节标签前缀保留数字以免误杀独立编号项。"""
    if _CHROME_LABEL_PREFIX_RX.match(norm):
        return norm
    return re.sub(r"\d+", "", norm)


def _is_folio_line(pg: int, x0: float, x1: float, raw: str) -> bool:
    """判断边带纯数字行是否属于页码（满足居中/外侧页边位置或数值接近页号）。"""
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
    """过滤页眉/页脚/纯页码（chrome），防止跨页段落连续密铺吞入页码或运行头。

    判定条件（仅作用于顶带 ``< 0.072`` 或底带 ``> 0.91``）：
    1. 纯页码位于极边带 ``< 0.058`` 或 ``> 0.93``，且满足页码水平位置（居中或外侧页边）或数值接近当前页号；
    2. 重复判定键在同 ``round(frac, 2)`` 上跨 ``>= 3`` 页重复出现（标签前缀保留数字）。
    """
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


def _text_layer_impl(  # noqa: C901, PLR0912, PLR0915 -- 单遍 rawdict 抽取与 chrome/Form 过滤同流
    path: Path, *, scan_tlxc: bool = False
) -> tuple[
    str,
    list[tuple[int, int, float, float, float]],
    list[tuple[float, float]],
    dict[int, list[dict[str, Any]]],
    CharStreamGeom,
]:
    """Pymupdf ``rawdict`` + 单遍 ``pdf_ops.scan_pdf_ops`` → (流, 行界, 页尺寸, 标记, 几何)。

    关闭 ``TEXT_PRESERVE_IMAGES`` 避免 ``rawdict`` 对内嵌栅格图像做无谓解码（对图文混排
    PDF 可提速 7–18x 且字符输出完全一致）；``scan_pdf_ops`` 在 ``_MUPDF_LOCK`` 外
    单次打开 ``PdfReader`` 同时提取 Form XObject 排除盒与 ``/TLXC`` 标记几何。
    """
    import pymupdf  # noqa: PLC0415 -- 与 pypdf 同例懒载

    rawdict_flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    dims: list[tuple[float, float]] = []
    marked_pages: set[int] | None = set() if scan_tlxc else None
    xobj_cache: dict[int, bool] = {}
    xobj_pages: set[int] = set()
    xobj_tlxc_pages: set[int] = set()
    raw_lines: list[
        tuple[int, float, float, float, float, str, str, list[RawChar]]
    ] = []
    page_raws: list[dict[str, Any] | None] = []
    # 损坏的 PDF 可在 MuPDF 构造文档时抛错，文件句柄会阻止 Windows 封存整个版本目录。
    with _MUPDF_LOCK, pymupdf.open(stream=path.read_bytes(), filetype="pdf") as doc:
        # 轻量预扫：单次持有 _MUPDF_LOCK 抽取 rawdict、/TLXC 页预检与 Form XObject 候选页
        for pi in range(doc.page_count):
            page = doc[pi]
            width = float(page.rect.width) or 1.0
            height = float(page.rect.height) or 1.0
            dims.append((width, height))
            if marked_pages is not None and _fitz_page_has_tlxc(doc, page, xobj_cache):
                marked_pages.add(pi)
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
                log.debug(
                    "seqpos: %s p%d xobject scan failed: %s", path.name, pi + 1, exc
                )
            try:
                page_raws.append(page.get_text("rawdict", flags=rawdict_flags))
            except Exception as exc:  # noqa: BLE001 -- 单页坏不拖全文档
                log.debug(
                    "seqpos: %s p%d pymupdf rawdict failed: %s", path.name, pi + 1, exc
                )
                page_raws.append(None)

    # 在 _MUPDF_LOCK 外单遍扫描 Form XObject 排除盒 + /TLXC 标记（无需求时免开 PdfReader）
    excl_by_page, marks = scan_pdf_ops(
        path,
        dims,
        xobj_pages=xobj_pages,
        marked_pages=marked_pages,
        collect_marks=scan_tlxc,
        fitz_xobj_tlxc=xobj_cache,
        xobj_tlxc_pages=xobj_tlxc_pages,
    )

    raw_char_cls = RawChar
    for pi, dd in enumerate(page_raws):
        if dd is None:
            continue
        width, height = dims[pi]
        inv_w = 1.0 / width
        inv_h = 1.0 / height
        excl_bboxes = excl_by_page.get(pi)
        runs: list[tuple[float, float, float, str, float | None, list[RawChar]]] = []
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
                        # 混合行中无 chars 的 span 以 span bbox 合成 RawChar，防止 norm_stream 丢文本
                        if has_sp_bb:
                            sx0 = max(0.0, min(1.0, float(bb[0]) * inv_w))
                            sy0 = max(0.0, min(1.0, float(bb[1]) * inv_h))
                            sx1 = max(0.0, min(1.0, float(bb[2]) * inv_w))
                            sy1 = max(0.0, min(1.0, float(bb[3]) * inv_h))
                            sp_chars = [
                                raw_char_cls(c=c_val, x0=sx0, y0=sy0, x1=sx1, y1=sy1)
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
                    else:  # 防御：origin 缺席退 bbox 左下角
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
            raw_lines.append((pi + 1, fr, x0, x1, ln[4], raw_text, norm, line_chars))

    kept_lines = _filter_chrome_lines(raw_lines)
    chars_out: list[str] = []
    bounds: list[tuple[int, int, float, float, float]] = []
    geom_lines: list[LineGeom] = []
    norm_line: array[int] = array("I")
    norm_idx: array[int] = array("I")
    char_off = 0
    normalize = unicodedata.normalize
    combining = unicodedata.combining
    for pg, fr, x0, x1, _sz, _raw, norm, line_chars in kept_lines:
        if line_chars:
            line_id = len(geom_lines)
            py0, py1 = _prose_band(line_chars)
            geom_lines.append(LineGeom(pg, py0, py1, line_chars))
            emitted: list[str] = []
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
            nc = "".join(emitted)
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
        dims,
        marks,
        CharStreamGeom(geom_lines, norm_line, norm_idx),
    )


def _marks_layer(
    path: Path,
    dims: list[tuple[float, float]],
    *,
    marked_pages: set[int] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    """轻量内容流 ``/TLXC`` 标记面抽取入口（委派 ``pdf_ops.scan_pdf_ops``）。"""
    _excl, marks = scan_pdf_ops(
        path,
        dims,
        xobj_pages=set(),
        marked_pages=marked_pages,
        collect_marks=True,
    )
    return marks


#: mark 几何回填的行顶对齐容差 / 竞争消歧容差 / x 幅面容差
_MARK_TOP_TOL = 0.004
_MARK_TIE_TOL = 0.002
_MARK_XTOL_PT = 6.0


def _pick_mark_owner(cands: list[tuple[int, int, float, float]], fr: float) -> int:
    """在竞争同一 ``bounds`` 行的多个 ``/TLXC`` 标记中选出唯一归属 ``cur_id``。"""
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
    """将严格递增行号列表转为连续字节区间列表 ``[(off, end), ...]``。"""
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
    """返回严格递增行号列表中最长的连续区间 ``(start_bi, end_bi)``。"""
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


def _mark_text_geom(  # noqa: C901 -- 行顶匹配与唯一归属分配单函数内聚
    marks: dict[int, list[dict[str, Any]]],
    stream: str,
    bounds: list[tuple[int, int, float, float, float]],
    dims: list[tuple[float, float]],
) -> None:
    """标内文本几何回填——按行顶对齐并将竞争行唯一分配给最近 ``/TLXC`` 标记。

    pypdf 侧 zh 标内文本是错码点垃圾——真实 unicode 只能从 pymupdf 文本面取。
    将每个 marked run 的行顶 ``1-(y+asc·sz)/h`` 与 ``bounds.fr``（同为行顶）
    按紧容差 ``±_MARK_TOP_TOL`` 配对（彻底消除旧 descender+0.008 导致的下泄）；
    当同页相邻两个标记竞争同一行时，唯一归属给最近者（并列且
    ``fr >= next_mark.min_top - _MARK_TIE_TOL`` 时偏向后起标记）。
    """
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
        # 记录全部连续行区间供跨页 sentmap 精确切砖；stream_span 仍取最长连续段防凸包串栏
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
    """进程级一次性安装 pypdf Font 缓存分发器（幂等、线程安全）。"""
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
    """缓存 pypdf Font——extract 每页重建页内全部 Font。

    CJK ToUnicode CMap 10 万级逐项重解析是 ``_char_stream`` 的绝对大头
    （profile 实证 19s/29s）。通过进程级一次性安装的分发器 +
    ``ContextVar`` 承载每次调用独占的缓存字典：并发 ``asyncio.to_thread``
    互不覆盖 ``Font.from_font_resource`` 类属性，退出即释放缓存无泄漏。
    """
    _install_font_cache_hook()
    token = _FONT_CACHE_VAR.set({})
    try:
        yield
    finally:
        _FONT_CACHE_VAR.reset(token)
