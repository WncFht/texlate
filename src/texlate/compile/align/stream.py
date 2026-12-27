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
#: Form XObject 排除面积分位区间（跳过微小装饰图标与整页包裹容器）
_FORM_MIN_AREA = 0.005
_FORM_MAX_AREA = 0.85
_MAT_LEN = 6
_DEFAULT_MAT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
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


def _mul_mat(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    """PDF 行向量仿射矩阵乘法 ``[x, y, 1] * m1 * m2``。"""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _to_mat(raw: object) -> tuple[float, float, float, float, float, float]:
    """将 PDF ``/Matrix`` 或 ``cm`` 操作数安全转换为 6 元浮点元组。"""
    if isinstance(raw, (list, tuple)) and len(raw) >= _MAT_LEN:
        try:
            return (
                float(raw[0]),
                float(raw[1]),
                float(raw[2]),
                float(raw[3]),
                float(raw[4]),
                float(raw[5]),
            )
        except (TypeError, ValueError):
            return _DEFAULT_MAT
    return _DEFAULT_MAT


def _transform_form_bbox(
    bbox: object,
    mat: tuple[float, float, float, float, float, float],
    ctm: tuple[float, float, float, float, float, float],
    crop: tuple[float, float, float, float],
) -> tuple[float, float, float, float] | None:
    """将 Form XObject 的 ``/BBox`` 经 ``/Matrix @ CTM`` 投影为顶向下 ``[0..1]`` 页坐标。"""
    if not isinstance(bbox, (list, tuple)) or len(bbox) < _BBOX_LEN:
        return None
    try:
        bx0, by0, bx1, by1 = (
            float(bbox[0]),
            float(bbox[1]),
            float(bbox[2]),
            float(bbox[3]),
        )
    except (TypeError, ValueError):
        return None
    m = _mul_mat(mat, ctm)
    a, b, c, d, e, f = m
    xs = [a * x + c * y + e for x in (bx0, bx1) for y in (by0, by1)]
    ys = [b * x + d * y + f for x in (bx0, bx1) for y in (by0, by1)]
    cx0, cy0, cx1, cy1 = crop
    cw = max(1.0, cx1 - cx0)
    ch = max(1.0, cy1 - cy0)
    nx0 = max(0.0, min(1.0, (min(xs) - cx0) / cw))
    nx1 = max(0.0, min(1.0, (max(xs) - cx0) / cw))
    ny0 = max(0.0, min(1.0, 1.0 - (max(ys) - cy0) / ch))
    ny1 = max(0.0, min(1.0, 1.0 - (min(ys) - cy0) / ch))
    if nx1 <= nx0 or ny1 <= ny0:
        return None
    return (nx0, ny0, nx1, ny1)


def _xobj_contains_tlxc(xobj: object) -> bool:
    """保守判断 Form XObject 及其子 XObject 是否包含 ``/TLXC`` 标记。"""
    try:
        return _stream_bytes_has_tlxc(xobj) or _pypdf_xobjs_have_tlxc(xobj, set())
    except Exception:  # noqa: BLE001 -- 结构异常保守视为含标记，绝不误排除正文
        return True


def _scan_page_form_excl(  # noqa: C901, PLR0912 -- 单页内容流状态机与安全过滤内聚
    page: Any,  # noqa: ANN401 -- pypdf PageObject 懒载避免模块顶层依赖
    reader: Any,  # noqa: ANN401
) -> list[tuple[float, float, float, float]]:
    """解析单页内容流，返回非 ``/TLXC`` 语境下调用的绘图 Form XObject 归一包围盒。"""
    from pypdf.generic import ContentStream  # noqa: PLC0415

    if int(page.get("/Rotate", 0) or 0) % 360 != 0:
        return []
    resources = _deref(page.get("/Resources"))
    xobjs = _deref(resources.get("/XObject")) if hasattr(resources, "get") else None
    if not hasattr(xobjs, "get"):
        return []
    contents = page.get_contents()
    if contents is None:
        return []
    box = page.cropbox if page.cropbox is not None else page.mediabox
    crop = (float(box.left), float(box.bottom), float(box.right), float(box.top))
    ctm = _DEFAULT_MAT
    ctm_stack: list[tuple[float, float, float, float, float, float]] = []
    tlxc_stack: list[bool] = []
    tlxc_cache: dict[str, bool] = {}
    excl: list[tuple[float, float, float, float]] = []
    for operands, op in ContentStream(contents, reader).operations:
        if op == b"q":
            ctm_stack.append(ctm)
        elif op == b"Q":
            ctm = ctm_stack.pop() if ctm_stack else _DEFAULT_MAT
        elif op == b"cm" and len(operands) >= _MAT_LEN:
            ctm = _mul_mat(_to_mat(operands), ctm)
        elif op == b"BDC":
            tlxc_stack.append(_bdc_seq(list(operands)) >= 0)
        elif op == b"BMC":
            tlxc_stack.append(False)
        elif op == b"EMC":
            if tlxc_stack:
                tlxc_stack.pop()
        elif op == b"Do" and operands and not any(tlxc_stack):
            nm = str(operands[0])
            xobj = _deref(xobjs.get(nm))
            if (
                xobj is None
                or not hasattr(xobj, "get")
                or str(_deref(xobj.get("/Subtype"))) != "/Form"
            ):
                continue
            has_tlxc = tlxc_cache.get(nm)
            if has_tlxc is None:
                has_tlxc = _xobj_contains_tlxc(xobj)
                tlxc_cache[nm] = has_tlxc
            if has_tlxc:
                continue
            norm_bb = _transform_form_bbox(
                _deref(xobj.get("/BBox")),
                _to_mat(_deref(xobj.get("/Matrix"))),
                ctm,
                crop,
            )
            if norm_bb is None:
                continue
            area = (norm_bb[2] - norm_bb[0]) * (norm_bb[3] - norm_bb[1])
            if _FORM_MIN_AREA <= area < _FORM_MAX_AREA:
                excl.append(norm_bb)
    return excl


def _collect_form_excl_bboxes(
    path: Path,
    candidate_pages: set[int],
) -> dict[int, list[tuple[float, float, float, float]]]:
    """收集非 ``/TLXC`` 语境下调用的绘图/图表 Form XObject 页空间包围盒。

    仅扫描 ``candidate_pages``（已由 pymupdf 预检含顶层无 ``/TLXC`` Form XObject），
    跳过整页包裹容器（面积 ``>= 0.85``）、微小图标（``< 0.005``）、含 ``/TLXC`` 的
    Form XObject 以及旋转页。异常时保守返回空结果，绝不误删正文。
    """
    if not candidate_pages:
        return {}
    from pypdf import PdfReader  # noqa: PLC0415 -- 与 _marks_layer 同例懒载

    out: dict[int, list[tuple[float, float, float, float]]] = {}
    try:
        reader = PdfReader(str(path))
        for pi in sorted(candidate_pages):
            if pi < len(reader.pages):
                excl = _scan_page_form_excl(reader.pages[pi], reader)
                if excl:
                    out[pi] = excl
    except Exception as exc:  # noqa: BLE001 -- 异常保守放弃排除，绝不漏正文
        log.debug("seqpos: %s form xobject bbox scan failed: %s", path.name, exc)
        return {}
    return out


def _text_layer_impl(  # noqa: C901, PLR0912, PLR0915 -- 单遍 rawdict 抽取与 chrome/Form 过滤同流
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
    Form XObject ``b"/TLXC"`` 预检，全程持 ``_MUPDF_LOCK`` 串行执行；
    同时在 ``rawdict`` 聚类前剔除落入非 ``/TLXC`` Form XObject 绘图区的 span。
    """
    import pymupdf  # noqa: PLC0415 -- 与 pypdf 同例懒载

    dims: list[tuple[float, float]] = []
    marked_pages: set[int] | None = set() if scan_tlxc else None
    xobj_cache: dict[int, bool] = {}
    xobj_pages: set[int] = set()
    raw_lines: list[
        tuple[int, float, float, float, float, str, str, list[RawChar]]
    ] = []
    page_raws: list[dict[str, Any] | None] = []
    with _MUPDF_LOCK, pymupdf.open(str(path)) as doc:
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
                    if int(entry[2]) != 0:
                        continue
                    xref = int(entry[0])
                    if xref <= 0:
                        continue
                    cached = xobj_cache.get(xref)
                    if cached is None:
                        xstream = doc.xref_stream(xref)
                        if isinstance(xstream, (bytes, bytearray)):
                            cached = _SEQ_MARK_BYTES in xstream
                            xobj_cache[xref] = cached
                        else:
                            cached = True
                    if not cached:
                        xobj_pages.add(pi)
                        break
            except Exception as exc:  # noqa: BLE001 -- 单页异常跳过 Form 排除，保守保正文
                log.debug(
                    "seqpos: %s p%d xobject scan failed: %s", path.name, pi + 1, exc
                )
            try:
                page_raws.append(page.get_text("rawdict"))
            except Exception as exc:  # noqa: BLE001 -- 单页坏不拖全文档
                log.debug(
                    "seqpos: %s p%d pymupdf rawdict failed: %s", path.name, pi + 1, exc
                )
                page_raws.append(None)

    # 在 _MUPDF_LOCK 外解析 pypdf ContentStream，避免阻塞并发 PyMuPDF 调用
    excl_by_page = _collect_form_excl_bboxes(path, xobj_pages)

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
                    has_sp_bb = isinstance(bb, (list, tuple)) and len(bb) >= _BBOX_LEN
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
                            if not isinstance(cb, (list, tuple)) or len(cb) < _BBOX_LEN:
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
            raw_lines.append((pi + 1, fr, x0, x1, ln[4], raw_text, norm, line_chars))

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


def _new_mark_occ(page_num: int) -> dict[str, Any]:
    """创建单页 ``/TLXC`` 标记 occurrence 记录。"""
    return {"page": page_num, "fraction": None, "x": None, "runs": [], "chars": 0}


def _marks_layer(  # noqa: C901, PLR0915 -- 双 visitor 闭包 + 跨页栈续接是标记语义本体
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
    # 跨页保持打开的 /TLXC 栈：LaTeX 跨页换页/脚注嵌套时，续页行直接续接原 seq
    seq_stack: list[int | None] = []
    for pi, page in enumerate(reader.pages):
        has_open_tlxc = any(s is not None for s in seq_stack)
        if not has_open_tlxc:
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
        # 每页按当前开放 seq_stack 惰性创建本页 occ，避免纯浮动页产生空记录
        occ_stack: list[dict[str, Any] | None] = [None] * len(seq_stack)

        def vt(
            text: str,
            cm: list[float],
            tm: list[float],
            font: object,  # noqa: ARG001 -- 签名由 pypdf 定死
            size: float,
            _seq_st: list[int | None] = seq_stack,
            _occ_st: list[dict[str, Any] | None] = occ_stack,
            _marks: dict[int, list[dict[str, Any]]] = marks,
            _pi: int = pi,
            _h: float = height,
            _w: float = width,
        ) -> None:
            if not text.strip():
                return
            idx = next(
                (i for i in range(len(_seq_st) - 1, -1, -1) if _seq_st[i] is not None),
                -1,
            )
            if idx < 0:
                return
            occ = _occ_st[idx]
            if occ is None:
                seq = _seq_st[idx]
                if seq is None:
                    return
                occ = _new_mark_occ(_pi + 1)
                _marks.setdefault(seq, []).append(occ)
                _occ_st[idx] = occ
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
            _seq_st: list[int | None] = seq_stack,
            _occ_st: list[dict[str, Any] | None] = occ_stack,
            _marks: dict[int, list[dict[str, Any]]] = marks,
        ) -> None:
            if op == b"EMC":
                if _seq_st:
                    _seq_st.pop()
                    _occ_st.pop()
                return
            if op != b"BDC":
                return
            seq = _bdc_seq(args)
            if seq < 0:
                _seq_st.append(None)  # 外来/无 MCID BDC 占位——配对 EMC 不吃里层 mark
                _occ_st.append(None)
                return
            occ = _new_mark_occ(_pi + 1)
            _marks.setdefault(seq, []).append(occ)
            _seq_st.append(seq)
            _occ_st.append(occ)

        try:
            page.extract_text(visitor_text=vt, visitor_operand_before=vob)
        except Exception as exc:  # noqa: BLE001 -- 单页坏不拖全文档
            log.debug("seqpos: %s p%d extract_text failed: %s", path.name, pi + 1, exc)
            continue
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
