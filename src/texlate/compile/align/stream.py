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

from texlate.core.nets import PH_RX
from texlate.latex.reconstruct.mark import SEQ_MARK_BASE, SEQ_MARK_TAG

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from typing import Any

log = logging.getLogger(__name__)

#: 行聚类 y 容差（pt，底向上坐标同线合并）
_LINE_TOL = 2.5
# 锚 fraction 取行顶而非基线：tm 的 y 是基线原点，floor 语义下点击行
# 上半会漏回上一条 seq（实字形矩形仿真实证）——行顶=基线+ascender
_ASC = 0.8
#: CJK 全宽下界（_est_w 栏切宽度粗估）
_CJK_MIN = 0x2E7F
#: 双栏检测下限行数 / 中缝最小宽度（pt）
_COL_MIN_LINES = 8
_GUTTER_MIN_W = 10
_GUTTER_MIN_SIDE = 4
#: BDC 操作数个数（tag + properties）
_BDC_ARGC = 2
#: TLXC BDC 标记名（PDF NameObject 字符串化形态）
_SEQ_MARK_NAME = f"/{SEQ_MARK_TAG}"
#: TLXC BDC 原始字节标记（页面 /Contents 与 Form XObject 流预检用）
_SEQ_MARK_BYTES = _SEQ_MARK_NAME.encode("ascii")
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
_BBOX_LEN = 4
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


def _deref(obj: object) -> object:
    """解引用 pypdf ``IndirectObject``（非间接对象原样返回）。"""
    get_obj = getattr(obj, "get_object", None)
    return get_obj() if callable(get_obj) else obj


def _stream_bytes_has_tlxc(obj: object) -> bool:
    """检查单个 pypdf stream 解压字节是否含 ``b"/TLXC"``（异常/非流保守返回 True）。"""
    resolved = _deref(obj)
    get_data = getattr(resolved, "get_data", None)
    if resolved is None or not callable(get_data):
        return True
    data = get_data()
    return not isinstance(data, (bytes, bytearray)) or _SEQ_MARK_BYTES in data


def _pypdf_xobjs_have_tlxc(node: object, visited: set[int | tuple[int, int]]) -> bool:
    """递归检查 ``/Resources/XObject`` 下所有 Form XObject 流（带环防护）。"""
    resolved = _deref(node)
    resources = _deref(resolved.get("/Resources")) if hasattr(resolved, "get") else None
    xobjs = _deref(resources.get("/XObject")) if hasattr(resources, "get") else None
    if not hasattr(xobjs, "values"):
        return False
    for entry in xobjs.values():
        ref = getattr(entry, "indirect_reference", None)
        xobj = _deref(entry)
        key: int | tuple[int, int] = (
            (ref.idnum, ref.generation) if ref is not None else id(xobj)
        )
        if key in visited:
            continue
        visited.add(key)
        if xobj is None or not hasattr(xobj, "get"):
            return True
        if str(_deref(xobj.get("/Subtype"))) != "/Form":
            continue
        if _stream_bytes_has_tlxc(xobj) or _pypdf_xobjs_have_tlxc(xobj, visited):
            return True
    return False


def _fitz_page_has_tlxc(doc: object, page: object, xobj_cache: dict[int, bool]) -> bool:
    """通过已打开的 pymupdf 文档快速预检页面及引用 Form XObject 是否含 ``/TLXC``。

    ``xobj_cache`` 跨页缓存已确认结果的 Form XObject xref，既防重复解压扫描又
    天然免疫循环引用；遇坏 xref / 非 bytes 流 / 任意异常一律保守返回 ``True``，
    绝不误跳过含标记页面。调用方须持有 ``_MUPDF_LOCK``。
    """
    fitz_doc = cast("Any", doc)
    fitz_page = cast("Any", page)
    try:
        raw = fitz_page.read_contents()
        if not isinstance(raw, (bytes, bytearray)):
            return True
        found = _SEQ_MARK_BYTES in raw
        if not found:
            for entry in fitz_page.get_xobjects():
                xref = int(entry[0])
                if xref <= 0:
                    return True
                cached = xobj_cache.get(xref)
                if cached is None:
                    xstream = fitz_doc.xref_stream(xref)
                    if not isinstance(xstream, (bytes, bytearray)):
                        return True
                    cached = _SEQ_MARK_BYTES in xstream
                    xobj_cache[xref] = cached
                if cached:
                    found = True
                    break
    except Exception:  # noqa: BLE001 -- 结构异常/坏流保守回落扫描，永不漏标
        return True
    else:
        return found


def _page_has_tlxc_marker(
    pypdf_page: object,
    fitz_doc: object = None,
    page_idx: int | None = None,
    *,
    _xobj_cache: dict[int, bool] | None = None,
) -> bool:
    """判断页面 ``/Contents`` 或其传递引用的 Form XObject 是否含 ``b"/TLXC"``。

    优先复用已打开的 ``fitz_doc`` 做 C 级快检（调用方须在单线程/锁内使用）；
    否则走 pypdf 原始流递归预检。任何不可读/异常结构均保守返回 ``True``。
    """
    if fitz_doc is not None and page_idx is not None:
        return _fitz_page_has_tlxc(
            fitz_doc,
            cast("Any", fitz_doc)[page_idx],
            _xobj_cache if _xobj_cache is not None else {},
        )
    page_dict = cast("Any", pypdf_page)
    try:
        raw_contents = _deref(page_dict.get("/Contents"))
        if isinstance(raw_contents, list):
            if any(_stream_bytes_has_tlxc(s) for s in raw_contents):
                return True
        elif raw_contents is not None and _stream_bytes_has_tlxc(raw_contents):
            return True
        return _pypdf_xobjs_have_tlxc(pypdf_page, set())
    except Exception:  # noqa: BLE001 -- 结构异常/坏流保守回落扫描，永不漏标
        return True


def _bdc_seq(args: list[object]) -> int:
    """BDC 操作数 → seq（首参非 ``/TLXC`` 或无有效 MCID → ``-1``）。"""
    if len(args) < _BDC_ARGC or str(args[0]) != _SEQ_MARK_NAME:
        return -1
    prop = args[1]
    get_obj = getattr(prop, "get_object", None)
    d = get_obj() if callable(get_obj) else prop
    get_fn = getattr(d, "get", None)
    mcid = get_fn("/MCID") if callable(get_fn) else None
    if not isinstance(mcid, (int, str, float)):
        return -1
    try:
        seq = int(mcid) - SEQ_MARK_BASE
    except (TypeError, ValueError):
        return -1
    return seq if seq >= 0 else -1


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


def _reading_order(  # noqa: C901, PLR0912 -- 中缝扫描/左右归类/跨栏行重排为同一排版启发式阶梯，拆散反失上下文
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

    def cross(x: float) -> int:
        # 逐 part 投票：merged-row（同基线左右栏聚行）左/右 part 各投
        # 自栏幅面——真缝在它们之间零票当选；仅整带横跨的单 part
        # （真通栏标题 run）弃票（对所有 x 等权会顶过阈误杀真缝）。
        # 旧路按行 bbox 弃票把 merged-row 全部弃权 → 缝区零票、
        # best_x 钉在带缘 → MIN_SIDE 假阴性 → 整页栏文交错。
        return sum(
            1
            for ln in lines
            if any(
                px <= x <= px + pw and not (px < lo and px + pw > hi)
                for px, _t, pw, *_ in ln[1]
            )
        )

    best_x, best_c = -1.0, 1 << 30
    x = lo
    while x < hi:
        c = cross(x)
        if c < best_c:
            best_x, best_c = x, c
        x += 3.0
    if best_x < 0 or best_c > thr:
        return lines, None
    gl = gr = best_x
    while gl - 3 > lo and cross(gl - 3) <= thr:
        gl -= 3.0
    while gr + 3 < hi and cross(gr + 3) <= thr:
        gr += 3.0
    # 采样量化修正：探针撞 >thr 停步时缝缘真值落在相邻两样本之间，
    # 各侧外扩半步取中点估计——3pt 采样把 ~12pt 物理缝量成 9pt 会
    # 假阴性丢整页栏序（t_f748 en p13：带内 0 穿线两侧 45+ 实证）；
    # 探针撞 lo/hi 扫描界的方向不外扩（真界未知，保守不加）。
    gw = gr - gl
    if gl - 3 > lo:
        gw += 1.5
    if gr + 3 < hi:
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

    双遍架构（pymupdf 可用时）——文本与字形几何同一次 ``get_text("rawdict")``
    遍历完成，标记面走 pypdf ``visitor_operand_before`` 读 TLXC BDC/EMC 栈；
    pymupdf 缺席或失败时无缝回落 ``_char_stream_pypdf``（``geom=None``）。
    """
    try:
        import pymupdf  # noqa: F401, PLC0415 -- AGPL 可选件探测
    except ImportError:
        pass
    else:
        try:
            stream, bounds, dims, marked_pages, geom = _text_layer_impl(
                path, scan_tlxc=collect_marks
            )
        except Exception as exc:  # noqa: BLE001 -- pymupdf 坏档不拖全链
            log.warning(
                "seqpos: %s pymupdf 文本面失败(%s)——回落 pypdf 单遍",
                path.name,
                exc,
            )
        else:
            if collect_marks and marked_pages is not None and not marked_pages:
                # 整篇 PDF 均无 /TLXC 标记：直接免开 pypdf.PdfReader
                return CharStream(stream, bounds, {}, geom)
            marks = (
                _marks_layer(path, dims, marked_pages=marked_pages)
                if collect_marks
                else {}
            )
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

    reader = PdfReader(str(path))
    chars: list[str] = []
    bounds: list[tuple[int, int, float, float, float]] = []
    marks: dict[int, list[dict[str, Any]]] = {}
    mstack: list[dict[str, Any] | None] = []
    char_off = 0
    for pi, page in enumerate(reader.pages):
        runs: list[tuple[float, float, float, str, float | None, list[RawChar]]] = []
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
            log.debug("seqpos: %s p%d extract_text failed: %s", path.name, pi + 1, exc)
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


def _text_layer_impl(  # noqa: C901, PLR0912, PLR0915 -- 单遍 rawdict 抽取与 chrome 过滤同流
    path: Path, *, scan_tlxc: bool = False
) -> tuple[
    str,
    list[tuple[int, int, float, float, float]],
    list[tuple[float, float]],
    set[int] | None,
    CharStreamGeom,
]:
    """Pymupdf ``rawdict`` 单遍抽取 → (流, 行界, 各页 (w,h), TLXC 页集|None, 几何索引)。

    ``scan_tlxc=True`` 时顺带在同一次已打开的 ``fitz.Document`` 上做页级 +
    Form XObject ``b"/TLXC"`` 预检，全程持 ``_MUPDF_LOCK`` 串行执行。
    """
    import pymupdf  # noqa: PLC0415 -- 与 pypdf 同例懒载

    dims: list[tuple[float, float]] = []
    marked_pages: set[int] | None = set() if scan_tlxc else None
    xobj_cache: dict[int, bool] = {}
    raw_lines: list[
        tuple[int, float, float, float, float, str, str, list[RawChar]]
    ] = []
    with _MUPDF_LOCK, pymupdf.open(str(path)) as doc:
        for pi in range(doc.page_count):
            page = doc[pi]
            width = float(page.rect.width) or 1.0
            height = float(page.rect.height) or 1.0
            inv_w = 1.0 / width
            inv_h = 1.0 / height
            dims.append((width, height))
            if marked_pages is not None and _fitz_page_has_tlxc(doc, page, xobj_cache):
                marked_pages.add(pi)
            runs: list[
                tuple[float, float, float, str, float | None, list[RawChar]]
            ] = []
            try:
                dd = page.get_text("rawdict")
            except Exception as exc:  # noqa: BLE001 -- 单页坏不拖全文档
                log.debug(
                    "seqpos: %s p%d pymupdf rawdict failed: %s", path.name, pi + 1, exc
                )
                continue
            for blk in dd["blocks"]:
                if blk.get("type") != 0:
                    continue
                for ln in blk["lines"]:
                    for sp in ln["spans"]:
                        bb = sp.get("bbox")
                        has_sp_bb = (
                            isinstance(bb, (list, tuple)) and len(bb) >= _BBOX_LEN
                        )
                        sp_raw = sp.get("chars")
                        if sp_raw:
                            t_parts: list[str] = []
                            sp_chars: list[RawChar] = []
                            for ch in sp_raw:
                                if not isinstance(ch, dict):
                                    continue
                                c_val = ch.get("c")
                                if not isinstance(c_val, str) or not c_val:
                                    continue
                                t_parts.append(c_val)
                                if c_val.isspace():
                                    continue
                                cb = ch.get("bbox")
                                if (
                                    not isinstance(cb, (list, tuple))
                                    or len(cb) < _BBOX_LEN
                                ):
                                    cb = bb if has_sp_bb else None
                                if cb is None:
                                    continue
                                sp_chars.append(
                                    RawChar(
                                        c=c_val,
                                        x0=max(0.0, min(1.0, float(cb[0]) * inv_w)),
                                        y0=max(0.0, min(1.0, float(cb[1]) * inv_h)),
                                        x1=max(0.0, min(1.0, float(cb[2]) * inv_w)),
                                        y1=max(0.0, min(1.0, float(cb[3]) * inv_h)),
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
                                    RawChar(c=c_val, x0=sx0, y0=sy0, x1=sx1, y1=sy1)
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
                    if len(p) >= 4 and p[3]:  # noqa: PLR2004
                        line_chars.extend(p[3])
                fr = round(1 - (ln[0] + _ASC * ln[4]) / height, 5)
                x0 = round(ln[2] / width, 5)
                x1 = round(ln[3] / width, 5)
                raw_lines.append(
                    (pi + 1, fr, x0, x1, ln[4], raw_text, norm, line_chars)
                )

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
            emitted: list[str] = []
            for raw_idx, rc in enumerate(line_chars):
                folded = unicodedata.normalize("NFKD", rc.c)
                for fc in folded:
                    if unicodedata.combining(fc):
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
        marked_pages,
        CharStreamGeom(geom_lines, norm_line, norm_idx),
    )


def _marks_layer(  # noqa: C901 -- 双 visitor 闭包 + 栈平铺是标记语义本体
    path: Path,
    dims: list[tuple[float, float]],
    *,
    marked_pages: set[int] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    """Pypdf ``visitor_operand_before`` 只读 BDC/EMC 栈 → seq→occurrence。

    先按 ``marked_pages``（来自 pymupdf 快检）或 ``_page_has_tlxc_marker``
    跳过不含 ``b"/TLXC"`` 的页面（含传递引用 Form XObject），避免在纯正文/
    参考文献/图表/未插桩页上触发昂贵的纯 Python ``extract_text``。

    occurrence: ``{page, fraction, x, chars, runs[(y,x,sz,w)]}``——
    runs 是标内 text run 几何（文本面由 ``_mark_text_geom`` 回填）。
    """
    from pypdf import PdfReader  # noqa: PLC0415 -- 与 align.py 同例懒载

    reader = PdfReader(str(path))
    marks: dict[int, list[dict[str, Any]]] = {}
    mstack: list[dict[str, Any] | None] = []
    for pi, page in enumerate(reader.pages):
        if marked_pages is not None:
            if pi not in marked_pages:
                continue
        elif not _page_has_tlxc_marker(page):
            continue
        width, height = (
            dims[pi]
            if pi < len(dims)
            else (
                float(page.mediabox.width),
                float(page.mediabox.height),
            )
        )
        mstack.clear()

        def vt(
            text: str,
            cm: list[float],
            tm: list[float],
            font: object,  # noqa: ARG001 -- 签名由 pypdf 定死
            size: float,
            _st: list[dict[str, Any] | None] = mstack,
            _h: float = height,
            _w: float = width,
        ) -> None:
            if not text.strip():
                return
            occ = next((e for e in reversed(_st) if e is not None), None)
            if occ is None:
                return
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            t = text.strip()
            sz = float(size or 10.0)
            occ["runs"].append((y, x, sz, _est_w(t, sz)))
            occ["chars"] += len(t)
            if occ["fraction"] is None:
                occ["fraction"] = round(1 - (y + _ASC * sz) / _h, 5)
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
                "runs": [],
                "chars": 0,
            }
            _marks.setdefault(seq, []).append(occ)
            _st.append(occ)

        try:
            page.extract_text(visitor_text=vt, visitor_operand_before=vob)
        except Exception as exc:  # noqa: BLE001 -- 单页坏不拖全文档
            log.debug("seqpos: %s p%d extract_text failed: %s", path.name, pi + 1, exc)
            continue
    return marks


#: mark 几何回填的 frac 带 / x 幅面容差（行界行顶 vs 标基线带的落差）
_MARK_FTOL = 0.008
_MARK_XTOL_PT = 6.0


def _mark_text_geom(
    marks: dict[int, list[dict[str, Any]]],
    stream: str,
    bounds: list[tuple[int, int, float, float, float]],
    dims: list[tuple[float, float]],
) -> None:
    """标内文本几何回填——occurrence run 的 (页，frac 带，x 幅面) 取行界流切片。

    pypdf 侧 zh 标内文本是错码点垃圾——真实 unicode 只能从 pymupdf
    文本面取。标的 y 覆盖带 = run 行顶带 [1-(y+asc·sz)/h 最小，
    1-(y-desc·sz)/h 最大]；x 覆盖带 = [min run x, max run x+ 估宽]。
    行界 frac 落带内且 [x0,x1] 与标 x 带交叠 → 该行流切片计入标内
    文本。错栏防串：标 x 带在左栏时右栏行 x0 超出 xmax 自然排出。
    """
    by_page: dict[int, list[int]] = {}
    for i, b in enumerate(bounds):
        by_page.setdefault(b[1], []).append(i)
    for occs in marks.values():
        for occ in occs:
            runs = occ.pop("runs", None) or []
            text_parts: list[str] = []
            first_off: int | None = None
            last_end: int | None = None
            if runs and occ["fraction"] is not None and occ["page"] <= len(dims):
                w, h = dims[occ["page"] - 1]
                f_lo = min(1 - (y + _ASC * sz) / h for y, _x, sz, _wd in runs)
                f_hi = max(1 - (y - 0.25 * sz) / h for y, _x, sz, _wd in runs)
                x_lo = min(x for _y, x, _sz, _wd in runs)
                x_hi = max(x + wd for _y, x, _sz, wd in runs)
                for bi in by_page.get(occ["page"], []):
                    off, _pg, fr, x0, x1 = bounds[bi]
                    if not (f_lo - _MARK_FTOL <= fr <= f_hi + _MARK_FTOL):
                        continue
                    if x1 * w < x_lo - _MARK_XTOL_PT or x0 * w > x_hi + _MARK_XTOL_PT:
                        continue
                    end = bounds[bi + 1][0] if bi + 1 < len(bounds) else len(stream)
                    if first_off is None:
                        first_off = off
                    last_end = end
                    text_parts.append(stream[off:end])
            occ["text"] = "".join(text_parts)
            if first_off is not None and last_end is not None:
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
