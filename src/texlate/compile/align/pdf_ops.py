"""compile.align.pdf_ops — PDF 内容流轻量扫描（Form XObject 排除 + ``/TLXC`` 标记几何）。

以正则快扫 + 精确 ``q/Q/cm`` 与 ``BT/ET/Tm/Td/TD/T*/TL/Tz/Tf/Tj/TJ/'/"`` 状态机
替代昂贵的 ``pypdf.PageObject.extract_text()``：
1. ``/TLXC`` 标记面只需要 ``(y, x, sz, est_w)`` 与 ``chars`` 粗计，绝不解析 ToUnicode CMap
   （彻底消除 ``fontTools is required`` 与 ``Odd-length string`` 警告及 10 万级 CMap 解析开销）；
2. 单次打开 ``PdfReader``、单遍扫描 ``xobj_pages | marked_pages`` 同时产出非 ``/TLXC``
   Form XObject 排除包围盒与 ``/TLXC`` 标记 occurrence（含跨页开放 ``seq_stack`` 续接）；
3. 遇到嵌套未转义括号、内联图像 ``BI`` 或异常结构时，单页无缝回落 ``pypdf.ContentStream``。
"""

from __future__ import annotations

import contextlib
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeGuard, cast

from texlate.latex.reconstruct.mark import SEQ_MARK_BASE, SEQ_MARK_TAG

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)

#: 锚 fraction 取行顶而非基线：tm 的 y 是基线原点，floor 语义下点击行
#: 上半会漏回上一条 seq（实字形矩形仿真实证）——行顶=基线+ascender
_ASC = 0.8
#: BDC 操作数个数（tag + properties）
_BDC_ARGC = 2
#: Form XObject 排除面积分位区间（跳过微小装饰图标与整页包裹容器）
_FORM_MIN_AREA = 0.005
_FORM_MAX_AREA = 0.85
#: 递归进入含 /TLXC 的 Form XObject 最大深度与单页最大调用次数防护
_MAX_FORM_DEPTH = 16
_MAX_FORM_VISITS = 5000
_MAT_LEN = 6
_BBOX_LEN = 4
_TD_ARGC = 2
_TF_ARGC = 2
_DQ_ARGC = 3
_DEFAULT_MAT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_DEFAULT_CHAR_EM = 0.55
_OCTAL_DIGITS = b"01234567"
_OCTAL_MAX_LEN = 3
_TWO_BYTE_STEP = 2
_MIN_FONT_W_GROUP = 2
_MIN_FONT_W_RANGE = 3
_MAX_W_RANGE_SPAN = 4096

#: ASCII 字节常量（避免词法切分与转义解码热循环中的魔术数）
_B_LF = 10
_B_CR = 13
_B_PCT = 37
_B_LPAREN = 40
_B_RPAREN = 41
_B_PLUS = 43
_B_MINUS = 45
_B_DOT = 46
_B_SLASH = 47
_B_ZERO = 48
_B_NINE = 57
_B_LT = 60
_B_GT = 62
_B_LBRACK = 91
_B_BACKSLASH = 92
_B_RBRACK = 93
_NUM_START_BYTES = frozenset((_B_MINUS, _B_PLUS, _B_DOT))
_OPERAND_START_BYTES = frozenset(
    (_B_SLASH, _B_LPAREN, _B_LT, _B_MINUS, _B_PLUS, _B_DOT)
)

#: TLXC BDC 标记名（PDF NameObject 字符串化形态）与原始字节预检标记
_SEQ_MARK_NAME = f"/{SEQ_MARK_TAG}"
_SEQ_MARK_BYTES = _SEQ_MARK_NAME.encode("ascii")

Mat6 = tuple[float, float, float, float, float, float]
BBox4 = tuple[float, float, float, float]
ObjKey = int | tuple[int, int]

#: 内容流快速词法正则：
#: - 普通无嵌套 (...) 字面串走 C 级快路径（DOTALL 支持 `\\\n` 续行）；
#: - 末尾 lone `(` / `)` 分支仅在嵌套括号或畸形串时触发，交由单页 ContentStream 回落。
_TOK_RX = re.compile(
    rb"%[^\r\n]*"
    rb"|<<|>>|\[|\]"
    rb"|/[^\s/<>\[\]()%]+"
    rb"|\((?:\\.|[^\\()])*\)"
    rb"|<[0-9A-Fa-f\s]*>"
    rb"|[^\s/<>\[\]()%]+"
    rb"|[()]",
    re.DOTALL,
)

#: 仅关注几何 / 标记 / 字体 / 文本显示 / Form XObject / 内联图像算子，其余绘图算子直接清栈
_INTEREST_OPS = frozenset(
    (
        b"q",
        b"Q",
        b"cm",
        b"BT",
        b"ET",
        b"Tm",
        b"Td",
        b"TD",
        b"T*",
        b"TL",
        b"Tz",
        b"Tf",
        b"Tj",
        b"TJ",
        b"'",
        b'"',
        b"BDC",
        b"BMC",
        b"EMC",
        b"Do",
        b"BI",
    )
)

_ESC_MAP = {
    ord("n"): b"\n",
    ord("r"): b"\r",
    ord("t"): b"\t",
    ord("b"): b"\b",
    ord("f"): b"\f",
    ord("("): b"(",
    ord(")"): b")",
    ord("\\"): b"\\",
}


@dataclass(frozen=True, slots=True)
class _FontMetrics:
    """无 CMap 的轻量字体度量（仅用于 ``chars`` 粗计与 ``est_w`` 宽度推进）。"""

    two_byte: bool = False
    default_w: float = _DEFAULT_CHAR_EM
    widths: dict[int, float] | None = None


_DEFAULT_FONT = _FontMetrics()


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


def _pypdf_xobjs_have_tlxc(node: object, visited: set[ObjKey]) -> bool:
    """递归检查 ``/Resources/XObject`` 下所有 Form XObject 流（带环防护）。"""
    resolved = _deref(node)
    resources = (
        _deref(resolved.get("/Resources")) if isinstance(resolved, Mapping) else None
    )
    xobjs = (
        _deref(resources.get("/XObject")) if isinstance(resources, Mapping) else None
    )
    if not isinstance(xobjs, Mapping):
        return False
    for entry in xobjs.values():
        ref = getattr(entry, "indirect_reference", None)
        xobj = _deref(entry)
        key: ObjKey = (ref.idnum, ref.generation) if ref is not None else id(xobj)
        if key in visited:
            continue
        visited.add(key)
        if not isinstance(xobj, Mapping):
            return True
        if str(_deref(xobj.get("/Subtype"))) != "/Form":
            continue
        if _stream_bytes_has_tlxc(xobj) or _pypdf_xobjs_have_tlxc(xobj, visited):
            return True
    return False


def _xobj_contains_tlxc(xobj: object) -> bool:
    """保守判断 Form XObject 及其子 XObject 是否包含 ``/TLXC`` 标记。"""
    try:
        return _stream_bytes_has_tlxc(xobj) or _pypdf_xobjs_have_tlxc(xobj, set())
    except Exception:  # noqa: BLE001 -- 结构异常保守视为含标记，绝不误排除正文
        return True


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


def _bdc_seq(args: list[object], props_res: object = None) -> int:
    """BDC 操作数 → seq（首参非 ``/TLXC`` 或无有效 MCID → ``-1``）。"""
    if len(args) < _BDC_ARGC:
        return -1
    tag = args[0]
    tag_s = tag.decode("latin1") if isinstance(tag, (bytes, bytearray)) else str(tag)
    if tag_s != _SEQ_MARK_NAME:
        return -1
    prop = args[1]
    if isinstance(props_res, Mapping):
        name = (
            prop.decode("latin1") if isinstance(prop, (bytes, bytearray)) else str(prop)
        )
        if name.startswith("/"):
            prop = props_res.get(name)
    d = _deref(prop)
    get_fn = getattr(d, "get", None)
    mcid = _deref(get_fn("/MCID")) if callable(get_fn) else None
    if not isinstance(mcid, (int, str, float, bytes, bytearray)):
        return -1
    try:
        seq = int(mcid) - SEQ_MARK_BASE
    except (TypeError, ValueError):
        return -1
    return seq if seq >= 0 else -1


def _mul_mat(m1: Mat6, m2: Mat6) -> Mat6:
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


def _to_mat(raw: object) -> Mat6:
    """将 PDF ``/Matrix`` 或 ``cm``/``Tm`` 操作数安全转换为 6 元浮点元组。"""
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


def _transform_form_bbox(  # noqa: PLR0913 -- 投影参数含可选旋转与最小占比阈值
    bbox: object,
    mat: Mat6,
    ctm: Mat6,
    crop: BBox4,
    *,
    rotation: int = 0,
    min_w_frac: float = 0.0,
    min_h_frac: float = 0.0,
) -> BBox4 | None:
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
    a, b, c, d, e, f = _mul_mat(mat, ctm)
    xs = [a * x + c * y + e for x in (bx0, bx1) for y in (by0, by1)]
    ys = [b * x + d * y + f for x in (bx0, bx1) for y in (by0, by1)]
    cx0, cy0, cx1, cy1 = crop
    cw = max(1.0, cx1 - cx0)
    ch = max(1.0, cy1 - cy0)
    if (max(xs) - min(xs)) / cw < min_w_frac or (max(ys) - min(ys)) / ch < min_h_frac:
        return None
    us = [(x - cx0) / cw for x in xs]
    vs = [(y - cy0) / ch for y in ys]
    match rotation % 360:
        case 90:
            nx_vals, ny_vals = vs, us
        case 180:
            nx_vals, ny_vals = [1.0 - u for u in us], vs
        case 270:
            nx_vals, ny_vals = [1.0 - v for v in vs], [1.0 - u for u in us]
        case _:
            nx_vals, ny_vals = us, [1.0 - v for v in vs]
    nx0, nx1 = max(0.0, min(nx_vals)), min(1.0, max(nx_vals))
    ny0, ny1 = max(0.0, min(ny_vals)), min(1.0, max(ny_vals))
    if nx1 <= nx0 or ny1 <= ny0:
        return None
    return (nx0, ny0, nx1, ny1)


def _decode_pdf_literal(raw: bytes) -> bytes:
    """解码外层已剥离括号的 PDF ``(...)`` 字面串字节（处理转义、八进制与续行）。"""
    if b"\\" not in raw:
        return raw
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != _B_BACKSLASH:
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= n:
            break
        nxt = raw[i]
        mapped = _ESC_MAP.get(nxt)
        if mapped is not None:
            out.extend(mapped)
            i += 1
        elif nxt == _B_CR:
            i += 2 if i + 1 < n and raw[i + 1] == _B_LF else 1
        elif nxt == _B_LF:
            i += 1
        elif nxt in _OCTAL_DIGITS:
            end = min(n, i + _OCTAL_MAX_LEN)
            j = i
            while j < end and raw[j] in _OCTAL_DIGITS:
                j += 1
            out.append(int(raw[i:j], 8) & 0xFF)
            i = j
        else:
            out.append(nxt)
            i += 1
    return bytes(out)


def _decode_pdf_hex(raw: bytes) -> bytes:
    """解码外层已剥离尖括号的 PDF ``<...>`` 十六进制串（奇数位按规范补尾 ``0``）。"""
    cleaned = b"".join(raw.split())
    if not cleaned:
        return b""
    if len(cleaned) % 2:
        cleaned += b"0"
    try:
        return bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return b""


def _operand_bytes(val: object) -> bytes | None:
    """从轻量词法 token 或 pypdf ``ByteStringObject``/``TextStringObject`` 提取原始字节。"""
    if type(val) is bytes:
        if len(val) >= _TWO_BYTE_STEP and val[0] == _B_LPAREN and val[-1] == _B_RPAREN:
            return _decode_pdf_literal(val[1:-1])
        if len(val) >= _TWO_BYTE_STEP and val[0] == _B_LT and val[-1] == _B_GT:
            return _decode_pdf_hex(val[1:-1])
        return val
    if isinstance(val, bytes):
        return bytes(val)
    if isinstance(val, str):
        orig = getattr(val, "original_bytes", None)
        return (
            bytes(orig)
            if isinstance(orig, (bytes, bytearray))
            else val.encode("latin1", errors="ignore")
        )
    return None


def _numeric_operand(value: object) -> int | float | str | bytes | bytearray:
    """词法解析器保留数字原文，pypdf 返回 int 或 float 子类。其余对象按坏操作数降级。"""
    if isinstance(value, (int, float, str, bytes, bytearray)):
        return value
    msg = "PDF operand is not numeric"
    raise TypeError(msg)


def _parse_type0_widths(desc_font: object) -> tuple[float, dict[int, float] | None]:
    """解析 CIDFont 的 ``/DW`` 与 ``/W`` 表（无 CMap，仅用于准确字宽推进）。"""
    d = _deref(desc_font)
    if not isinstance(d, Mapping):
        return 1.0, None
    raw_dw = _deref(d.get("/DW"))
    try:
        dw = float(_numeric_operand(raw_dw)) / 1000.0 if raw_dw is not None else 1.0
    except (TypeError, ValueError):
        dw = 1.0
    raw_w = _deref(d.get("/W"))
    if not isinstance(raw_w, list) or not raw_w:
        return dw, None
    widths: dict[int, float] = {}
    i = 0
    n = len(raw_w)
    while i + _MIN_FONT_W_GROUP <= n:
        c_first = int(_numeric_operand(_deref(raw_w[i])))
        second = _deref(raw_w[i + 1])
        if isinstance(second, list):
            for offset, w_item in enumerate(second):
                widths[c_first + offset] = (
                    float(_numeric_operand(_deref(w_item))) / 1000.0
                )
            i += _MIN_FONT_W_GROUP
        elif i + _MIN_FONT_W_RANGE <= n:
            c_last = int(_numeric_operand(second))
            w_val = float(_numeric_operand(_deref(raw_w[i + 2]))) / 1000.0
            for cid in range(c_first, min(c_last, c_first + _MAX_W_RANGE_SPAN) + 1):
                widths[cid] = w_val
            i += _MIN_FONT_W_RANGE
        else:
            break
    return dw, widths or None


def _parse_font_metrics(
    font_obj: object, cache: dict[ObjKey, _FontMetrics]
) -> _FontMetrics:
    """按字体字典提取并缓存轻量度量（零 CMap 解析、零 ``fontTools`` 依赖）。"""
    ref = getattr(font_obj, "indirect_reference", None)
    d = _deref(font_obj)
    if not isinstance(d, Mapping):
        return _DEFAULT_FONT
    key: ObjKey = (ref.idnum, ref.generation) if ref is not None else id(d)
    cached = cache.get(key)
    if cached is not None:
        return cached
    subtype = ""
    try:
        subtype = str(_deref(d.get("/Subtype")))
        if subtype == "/Type0":
            desc = _deref(d.get("/DescendantFonts"))
            if isinstance(desc, list) and desc:
                dw, widths = _parse_type0_widths(desc[0])
                fm = _FontMetrics(two_byte=True, default_w=dw, widths=widths)
            else:
                fm = _FontMetrics(two_byte=True, default_w=1.0)
        elif subtype in {"/Type1", "/TrueType", "/MMType1"}:
            first_char = _deref(d.get("/FirstChar"))
            raw_ws = _deref(d.get("/Widths"))
            widths_1b: dict[int, float] | None = None
            if first_char is not None and isinstance(raw_ws, list) and raw_ws:
                fc = int(_numeric_operand(first_char))
                widths_1b = {
                    fc + idx: float(_numeric_operand(_deref(w))) / 1000.0
                    for idx, w in enumerate(raw_ws)
                }
            fm = _FontMetrics(
                two_byte=False, default_w=_DEFAULT_CHAR_EM, widths=widths_1b
            )
        else:
            fm = _DEFAULT_FONT
    except (TypeError, ValueError):
        fm = (
            _FontMetrics(two_byte=True, default_w=1.0)
            if subtype == "/Type0"
            else _DEFAULT_FONT
        )
    cache[key] = fm
    return fm


def _measure_str_bytes(raw: bytes, font: _FontMetrics) -> tuple[int, float, bool]:
    """返回 ``(chars_count, width_em, has_ink)``。"""
    if not raw:
        return 0, 0.0, False
    widths = font.widths
    dw = font.default_w
    if font.two_byte:
        n = len(raw) // 2
        if n == 0:
            return 0, 0.0, False
        if widths is not None:
            w_em = 0.0
            for i in range(0, n * 2, 2):
                cid = (raw[i] << 8) | raw[i + 1]
                w_em += widths.get(cid, dw)
        else:
            w_em = n * dw
        return n, w_em, True
    stripped = raw.strip()
    w_em = sum(widths.get(b, dw) for b in raw) if widths is not None else len(raw) * dw
    return len(stripped), w_em, bool(stripped)


def _new_mark_occ(page_num: int) -> dict[str, Any]:
    """创建单页 ``/TLXC`` 标记 occurrence 记录。"""
    return {"page": page_num, "fraction": None, "x": None, "runs": [], "chars": 0}


def _close_container(
    containers: list[list[object] | dict[str, object]],
    kinds: list[str],
    dict_keys: list[str | None],
    expected: str,
) -> list[object] | dict[str, object] | None:
    """弹出并校验 ``[``/``<<`` 容器栈顶。"""
    if not containers or kinds[-1] != expected:
        return None
    kinds.pop()
    dict_keys.pop()
    return containers.pop()


def _push_container_item(
    item: object,
    containers: list[list[object] | dict[str, object]],
    kinds: list[str],
    dict_keys: list[str | None],
) -> None:
    """向当前嵌套数组或字典容器压入元素/键值对。"""
    cur = containers[-1]
    if kinds[-1] == "arr":
        cast("list[object]", cur).append(item)
        return
    d_cur = cast("dict[str, object]", cur)
    key = dict_keys[-1]
    if key is None:
        dict_keys[-1] = item.decode("latin1") if isinstance(item, bytes) else str(item)
    else:
        d_cur[key] = item
        dict_keys[-1] = None


def _tokenize_content_stream(  # noqa: C901, PLR0912 -- 热路径单函数切词避免函数调用开销
    raw: bytes,
) -> list[tuple[bytes, list[object]]] | None:
    """将 PDF 内容流快速切分为 ``[(op, operands), ...]``。

    使用 ``findall`` 在 C 级完成切词并仅保留 ``_INTEREST_OPS`` 操作数；
    遇到嵌套未转义括号或内联图像 ``BI`` 返回 ``None``，交由单页 ``pypdf.ContentStream`` 回落。
    """
    ops: list[tuple[bytes, list[object]]] = []
    stack: list[object] = []
    containers: list[list[object] | dict[str, object]] = []
    kinds: list[str] = []
    dict_keys: list[str | None] = []
    interest = _INTEREST_OPS
    op_starts = _OPERAND_START_BYTES

    for tok in _TOK_RX.findall(raw):
        b0 = tok[0]
        if b0 == _B_PCT:
            continue
        if tok in (b"(", b")"):
            return None
        if b0 == _B_LBRACK:
            containers.append([])
            kinds.append("arr")
            dict_keys.append(None)
            continue
        if b0 == _B_RBRACK:
            closed = _close_container(containers, kinds, dict_keys, "arr")
            if closed is None:
                return None
            if containers:
                _push_container_item(closed, containers, kinds, dict_keys)
            else:
                stack.append(closed)
            continue
        if tok == b"<<":
            containers.append({})
            kinds.append("dict")
            dict_keys.append(None)
            continue
        if tok == b">>":
            closed = _close_container(containers, kinds, dict_keys, "dict")
            if closed is None:
                return None
            if containers:
                _push_container_item(closed, containers, kinds, dict_keys)
            else:
                stack.append(closed)
            continue
        if b0 in op_starts or _B_ZERO <= b0 <= _B_NINE or containers:
            if containers:
                _push_container_item(tok, containers, kinds, dict_keys)
            else:
                stack.append(tok)
            continue
        if tok == b"BI":
            return None
        if tok in interest:
            ops.append((tok, stack))
            stack = []
        else:
            stack.clear()
    return None if containers else ops


def _extract_stream_ops(
    content_obj: object,
    reader: Any,  # noqa: ANN401 -- pypdf PdfReader 懒载
) -> list[tuple[bytes, list[object]]]:
    """优先使用轻量正则切词，遇嵌套括号/内联图像回落 ``pypdf.ContentStream``。"""
    resolved = _deref(content_obj)
    get_data = getattr(resolved, "get_data", None)
    if callable(get_data):
        raw = get_data()
        if isinstance(raw, (bytes, bytearray)):
            fast = _tokenize_content_stream(bytes(raw))
            if fast is not None:
                return fast
    from pypdf.generic import ContentStream  # noqa: PLC0415

    return [
        (op, list(operands))
        for operands, op in ContentStream(content_obj, reader).operations
    ]


@dataclass(slots=True)
class _TextState:
    """当前文本/图形状态快照（随 ``q/Q`` 与 ``BT/ET`` 演进）。"""

    ctm: Mat6 = _DEFAULT_MAT
    tm: Mat6 = _DEFAULT_MAT
    tlm: Mat6 = _DEFAULT_MAT
    leading: float = 0.0
    font_size: float = 10.0
    h_scale: float = 1.0
    font: _FontMetrics = _DEFAULT_FONT


@dataclass(slots=True)
class _WalkCtx:
    """单页内容流递归遍历共享状态（含跨页 ``seq_stack`` 与 Form 防环保护）。"""

    reader: Any
    page_num: int
    width: float
    height: float
    crop: BBox4
    rotated: bool
    need_excl: bool
    collect_marks: bool
    seq_stack: list[int | None]
    occ_stack: list[dict[str, Any] | None]
    marks: dict[int, list[dict[str, Any]]]
    excl: list[BBox4]
    font_cache: dict[ObjKey, _FontMetrics]
    tlxc_cache: dict[ObjKey, bool]
    fitz_xobj_tlxc: dict[int, bool] | None
    xobj_may_have_tlxc: bool
    visited_forms: set[ObjKey]
    open_tlxc: int = 0
    active_idx: int = -1
    form_visits: int = 0

    def sync_active(self) -> None:
        """在 ``BDC`` / ``EMC`` 后 O(栈深) 更新当前最内层有效 ``/TLXC`` 槽位索引。"""
        idx = -1
        for i in range(len(self.seq_stack) - 1, -1, -1):
            if self.seq_stack[i] is not None:
                idx = i
                break
        self.active_idx = idx

    def active_occ(self) -> dict[str, Any] | None:
        """返回栈顶开放 ``/TLXC`` 标记对应的本页 occ（跨页续接时惰性创建）。"""
        idx = self.active_idx
        if idx < 0:
            return None
        occ = self.occ_stack[idx]
        if occ is None:
            seq = self.seq_stack[idx]
            if seq is None:
                return None
            occ = _new_mark_occ(self.page_num)
            self.marks.setdefault(seq, []).append(occ)
            self.occ_stack[idx] = occ
        return occ


def _is_tj_number(item: object) -> TypeGuard[int | float | bytes]:
    """判断 ``TJ`` 数组元素是否为 kerning 数值（兼容词法 token 与 ``pypdf`` 对象）。"""
    if isinstance(item, (int, float)):
        return True
    return (
        type(item) is bytes
        and bool(item)
        and (_B_ZERO <= item[0] <= _B_NINE or item[0] in _NUM_START_BYTES)
    )


def _measure_tj_array(
    arr: list[object], font: _FontMetrics, font_size: float, h_scale: float
) -> tuple[int, float, bool]:
    """统计 ``TJ`` 数组的 ``(chars, dx, has_ink)``。"""
    nchars = 0
    total_w_em = 0.0
    kern_dx = 0.0
    has_ink = False
    for item in arr:
        if _is_tj_number(item):
            with contextlib.suppress(TypeError, ValueError):
                kern_dx += -float(item) / 1000.0 * font_size * h_scale
            continue
        raw = _operand_bytes(item)
        if raw is not None:
            nc, w_em, ink = _measure_str_bytes(raw, font)
            nchars += nc
            total_w_em += w_em
            if ink:
                has_ink = True
    return nchars, total_w_em * font_size * h_scale + kern_dx, has_ink


def _record_text_show(
    ctx: _WalkCtx, op: bytes, args: list[object], st: _TextState
) -> float:
    """记录 ``Tj`` / ``TJ`` / ``'`` / ``"`` 运行几何并返回文本空间水平推进量 ``dx``。"""
    if not args:
        return 0.0
    occ = ctx.active_occ()
    if occ is None:
        return 0.0
    if op == b"TJ":
        arr = args[0]
        if not isinstance(arr, list):
            return 0.0
        nchars, dx, has_ink = _measure_tj_array(arr, st.font, st.font_size, st.h_scale)
    else:
        idx = 2 if op == b'"' and len(args) >= _DQ_ARGC else 0
        raw = _operand_bytes(args[idx])
        if raw is None:
            return 0.0
        nchars, total_w_em, has_ink = _measure_str_bytes(raw, st.font)
        dx = total_w_em * st.font_size * st.h_scale
    if not has_ink:
        return dx
    m = _mul_mat(st.tm, st.ctm)
    x = m[4]
    y = m[5]
    y_scale = math.hypot(m[2], m[3]) or 1.0
    eff_sz = abs(st.font_size * y_scale) or 10.0
    end_x = x + dx * m[0]
    est_w = abs(end_x - x)
    run_x = min(x, end_x)
    occ["runs"].append((y, run_x, eff_sz, est_w))
    occ["chars"] += nchars
    if occ["fraction"] is None:
        occ["fraction"] = round(1.0 - (y + _ASC * eff_sz) / ctx.height, 5)
        occ["x"] = round(run_x / ctx.width, 5)
    return dx


def _check_form_tlxc(ctx: _WalkCtx, xobj: object, ref: object, xkey: ObjKey) -> bool:
    """检查 Form XObject 是否含 ``/TLXC``（整页无标记 XObject 时直接 O(1) 短路）。

    绝不误信父流直检的 ``False``：子 XObject 仍可能携带 ``/TLXC``。
    """
    if not ctx.xobj_may_have_tlxc:
        ctx.tlxc_cache[xkey] = False
        return False
    if (
        ref is not None
        and ctx.fitz_xobj_tlxc is not None
        and ctx.fitz_xobj_tlxc.get(getattr(ref, "idnum", -1)) is True
    ):
        ctx.tlxc_cache[xkey] = True
        return True
    cached = ctx.tlxc_cache.get(xkey)
    if cached is not None:
        return cached
    has_tlxc = _xobj_contains_tlxc(xobj)
    ctx.tlxc_cache[xkey] = has_tlxc
    return has_tlxc


def _handle_do_op(  # noqa: PLR0913, PLR0917 -- 状态参数已收敛
    ctx: _WalkCtx,
    args: list[object],
    xobjs_res: object,
    resources: object,
    ctm: Mat6,
    local_tlxc_cache: dict[str, bool],
    depth: int,
) -> None:
    """处理 ``Do`` 算子：含 ``/TLXC`` 的 Form 递归进入，其余按面积条件记录排除盒。"""
    if not args or not isinstance(xobjs_res, Mapping):
        return
    nm_raw = args[0]
    nm = nm_raw.decode("latin1") if isinstance(nm_raw, bytes) else str(nm_raw)
    entry = xobjs_res.get(nm)
    xobj = _deref(entry)
    if not isinstance(xobj, Mapping) or str(_deref(xobj.get("/Subtype"))) != "/Form":
        return
    ref = getattr(entry, "indirect_reference", None)
    xkey: ObjKey = (ref.idnum, ref.generation) if ref is not None else id(xobj)
    has_tlxc = local_tlxc_cache.get(nm)
    if has_tlxc is None:
        has_tlxc = _check_form_tlxc(ctx, xobj, ref, xkey)
        local_tlxc_cache[nm] = has_tlxc
    if has_tlxc:
        if (
            ctx.collect_marks
            and depth < _MAX_FORM_DEPTH
            and ctx.form_visits < _MAX_FORM_VISITS
            and xkey not in ctx.visited_forms
        ):
            ctx.form_visits += 1
            ctx.visited_forms.add(xkey)
            saved_seq = list(ctx.seq_stack)
            saved_occ = list(ctx.occ_stack)
            saved_open = ctx.open_tlxc
            saved_active = ctx.active_idx
            try:
                form_mat = _to_mat(_deref(xobj.get("/Matrix")))
                form_res = xobj.get("/Resources") or resources
                _walk_stream(
                    ctx, xobj, form_res, _mul_mat(form_mat, ctm), depth=depth + 1
                )
            finally:
                ctx.seq_stack[:] = saved_seq
                ctx.occ_stack[:] = saved_occ
                ctx.open_tlxc = saved_open
                ctx.active_idx = saved_active
                ctx.visited_forms.discard(xkey)
        return
    if ctx.need_excl and not ctx.rotated and ctx.open_tlxc == 0:
        norm_bb = _transform_form_bbox(
            _deref(xobj.get("/BBox")),
            _to_mat(_deref(xobj.get("/Matrix"))),
            ctm,
            ctx.crop,
        )
        if norm_bb is None:
            return
        area = (norm_bb[2] - norm_bb[0]) * (norm_bb[3] - norm_bb[1])
        if _FORM_MIN_AREA <= area < _FORM_MAX_AREA:
            ctx.excl.append(norm_bb)


def _walk_stream(  # noqa: C901, PLR0912, PLR0915 -- 单遍 PDF 算子状态机内聚，避免热循环拆碎
    ctx: _WalkCtx,
    content_obj: object,
    resources: object,
    init_ctm: Mat6,
    *,
    depth: int = 0,
) -> None:
    """递归遍历页面或含 ``/TLXC`` 的 Form XObject 内容流。"""
    res_d = _deref(resources)
    fonts_res = _deref(res_d.get("/Font")) if isinstance(res_d, Mapping) else None
    xobjs_res = _deref(res_d.get("/XObject")) if isinstance(res_d, Mapping) else None
    props_res = _deref(res_d.get("/Properties")) if isinstance(res_d, Mapping) else None
    ops = _extract_stream_ops(content_obj, ctx.reader)

    st = _TextState(ctm=init_ctm)
    gs_stack: list[tuple[Mat6, _FontMetrics, float, float, float]] = []
    local_tlxc_cache: dict[str, bool] = {}
    local_font_cache: dict[str, _FontMetrics] = {}

    for op, args in ops:
        if op == b"q":
            gs_stack.append((st.ctm, st.font, st.font_size, st.leading, st.h_scale))
        elif op == b"Q":
            if gs_stack:
                st.ctm, st.font, st.font_size, st.leading, st.h_scale = gs_stack.pop()
            else:
                st.ctm = init_ctm
        elif op == b"cm" and len(args) >= _MAT_LEN:
            st.ctm = _mul_mat(_to_mat(args), st.ctm)
        elif op in (b"BT", b"ET"):
            st.tm = _DEFAULT_MAT
            st.tlm = _DEFAULT_MAT
        elif op == b"Tm" and len(args) >= _MAT_LEN:
            st.tm = _to_mat(args)
            st.tlm = st.tm
        elif op in (b"Td", b"TD") and len(args) >= _TD_ARGC:
            with contextlib.suppress(TypeError, ValueError):
                tx, ty = (
                    float(_numeric_operand(args[0])),
                    float(_numeric_operand(args[1])),
                )
                if op == b"TD":
                    st.leading = -ty
                st.tlm = _mul_mat((1.0, 0.0, 0.0, 1.0, tx, ty), st.tlm)
                st.tm = st.tlm
        elif op == b"T*":
            st.tlm = _mul_mat((1.0, 0.0, 0.0, 1.0, 0.0, -st.leading), st.tlm)
            st.tm = st.tlm
        elif op == b"TL" and args:
            with contextlib.suppress(TypeError, ValueError):
                st.leading = float(_numeric_operand(args[0]))
        elif op == b"Tz" and args:
            with contextlib.suppress(TypeError, ValueError):
                st.h_scale = float(_numeric_operand(args[0])) / 100.0
        elif op == b"Tf" and len(args) >= _TF_ARGC:
            fname_raw = args[0]
            fname = (
                fname_raw.decode("latin1")
                if isinstance(fname_raw, bytes)
                else str(fname_raw)
            )
            with contextlib.suppress(TypeError, ValueError):
                st.font_size = float(_numeric_operand(args[1]))
            cached_fm = local_font_cache.get(fname)
            if cached_fm is None:
                fobj = fonts_res.get(fname) if isinstance(fonts_res, Mapping) else None
                cached_fm = (
                    _parse_font_metrics(fobj, ctx.font_cache)
                    if fobj is not None
                    else _DEFAULT_FONT
                )
                local_font_cache[fname] = cached_fm
            st.font = cached_fm
        elif op in (b"Tj", b"TJ", b"'", b'"'):
            if op in (b"'", b'"'):
                st.tlm = _mul_mat((1.0, 0.0, 0.0, 1.0, 0.0, -st.leading), st.tlm)
                st.tm = st.tlm
            if ctx.collect_marks and ctx.open_tlxc > 0:
                dx = _record_text_show(ctx, op, args, st)
                if dx:
                    st.tm = _mul_mat((1.0, 0.0, 0.0, 1.0, dx, 0.0), st.tm)
        elif op == b"BDC":
            seq = _bdc_seq(args, props_res) if ctx.collect_marks else -1
            if seq < 0:
                ctx.seq_stack.append(None)
                ctx.occ_stack.append(None)
            else:
                occ = _new_mark_occ(ctx.page_num)
                ctx.marks.setdefault(seq, []).append(occ)
                ctx.seq_stack.append(seq)
                ctx.occ_stack.append(occ)
                ctx.open_tlxc += 1
                ctx.active_idx = len(ctx.seq_stack) - 1
        elif op == b"BMC":
            ctx.seq_stack.append(None)
            ctx.occ_stack.append(None)
        elif op == b"EMC":
            if ctx.seq_stack:
                popped = ctx.seq_stack.pop()
                ctx.occ_stack.pop()
                if popped is not None:
                    ctx.open_tlxc -= 1
                    ctx.sync_active()
        elif op == b"Do":
            _handle_do_op(
                ctx, args, xobjs_res, resources, st.ctm, local_tlxc_cache, depth
            )


@dataclass(slots=True)
class _ScanState:
    """跨页共享的 ``PdfReader`` 扫描状态。"""

    reader: Any
    collect_marks: bool
    seq_stack: list[int | None]
    marks: dict[int, list[dict[str, Any]]]
    font_cache: dict[ObjKey, _FontMetrics]
    tlxc_cache: dict[ObjKey, bool]
    fitz_xobj_tlxc: dict[int, bool] | None
    xobj_tlxc_pages: set[int] | None


def _walk_page_stream(  # noqa: PLR0913 -- 保留测试 spy 直观签名
    state: _ScanState,
    page: Any,  # noqa: ANN401 -- pypdf PageObject 懒载
    page_num: int,
    width: float,
    height: float,
    *,
    need_excl: bool,
) -> list[BBox4]:
    """扫描单页内容流，同步更新 ``marks`` / ``seq_stack`` 并返回 Form XObject 排除盒。"""
    contents = page.get_contents()
    if contents is None:
        return []
    box = page.cropbox if page.cropbox is not None else page.mediabox
    crop = (float(box.left), float(box.bottom), float(box.right), float(box.top))
    rotated = int(page.get("/Rotate", 0) or 0) % 360 != 0
    occ_stack: list[dict[str, Any] | None] = [None] * len(state.seq_stack)
    excl: list[BBox4] = []
    may_have_tlxc = (
        True
        if state.xobj_tlxc_pages is None
        else (page_num - 1) in state.xobj_tlxc_pages
    )
    ctx = _WalkCtx(
        reader=state.reader,
        page_num=page_num,
        width=width,
        height=height,
        crop=crop,
        rotated=rotated,
        need_excl=need_excl,
        collect_marks=state.collect_marks,
        seq_stack=state.seq_stack,
        occ_stack=occ_stack,
        marks=state.marks,
        excl=excl,
        font_cache=state.font_cache,
        tlxc_cache=state.tlxc_cache,
        fitz_xobj_tlxc=state.fitz_xobj_tlxc,
        xobj_may_have_tlxc=may_have_tlxc,
        visited_forms=set(),
        open_tlxc=sum(1 for s in state.seq_stack if s is not None),
    )
    ctx.sync_active()
    _walk_stream(ctx, contents, page.get("/Resources"), _DEFAULT_MAT)
    return excl


def scan_pdf_ops(  # noqa: PLR0913 -- 可选关键词参数对齐上游预检数据
    path: Path,
    dims: list[tuple[float, float]],
    *,
    xobj_pages: set[int] | None = None,
    marked_pages: set[int] | None = None,
    collect_marks: bool = False,
    fitz_xobj_tlxc: dict[int, bool] | None = None,
    xobj_tlxc_pages: set[int] | None = None,
) -> tuple[dict[int, list[BBox4]], dict[int, list[dict[str, Any]]]]:
    """单次打开 ``PdfReader``、单遍扫描内容流，同时返回 ``(excl_by_page, marks)``。

    - 仅扫描 ``xobj_pages`` 与 ``marked_pages``（及跨页开放 ``seq_stack`` 续页）；
    - 当 ``xobj_pages`` 为空且 ``(not collect_marks or marked_pages == set())`` 时，
      直接返回 ``({}, {})``，完全不打开 ``pypdf.PdfReader``；
    - 可选传入 ``fitz_xobj_tlxc`` / ``xobj_tlxc_pages`` 以 O(1) 跳过整页均不含
      ``/TLXC`` 的 Form XObject（同时绝不误跳过嵌套子 XObject 含标记的页面）。
    """
    x_pages = xobj_pages or set()
    if not x_pages and (
        not collect_marks or (marked_pages is not None and not marked_pages)
    ):
        return {}, {}
    from pypdf import PdfReader  # noqa: PLC0415 -- 与 align.py 同例懒载

    with contextlib.closing(PdfReader(str(path))) as reader:
        excl_by_page: dict[int, list[BBox4]] = {}
        state = _ScanState(
            reader=reader,
            collect_marks=collect_marks,
            seq_stack=[],
            marks={},
            font_cache={},
            tlxc_cache={},
            fitz_xobj_tlxc=fitz_xobj_tlxc,
            xobj_tlxc_pages=xobj_tlxc_pages,
        )

        for pi, page in enumerate(reader.pages):
            need_excl = pi in x_pages
            has_open_tlxc = any(s is not None for s in state.seq_stack)
            need_marks = collect_marks and (
                has_open_tlxc
                or (
                    pi in marked_pages
                    if marked_pages is not None
                    else _page_has_tlxc_marker(page)
                )
            )
            if not need_excl and not need_marks:
                continue
            width, height = (
                dims[pi]
                if pi < len(dims)
                else (float(page.mediabox.width), float(page.mediabox.height))
            )
            saved_stack = list(state.seq_stack)
            try:
                excl = _walk_page_stream(
                    state,
                    page,
                    pi + 1,
                    width,
                    height,
                    need_excl=need_excl,
                )
            except Exception as exc:  # noqa: BLE001 -- 单页异常不拖全文档
                state.seq_stack[:] = saved_stack
                log.debug(
                    "seqpos: %s p%d pdf_ops scan failed: %s", path.name, pi + 1, exc
                )
                continue
            if excl:
                excl_by_page[pi] = excl
        return excl_by_page, state.marks
