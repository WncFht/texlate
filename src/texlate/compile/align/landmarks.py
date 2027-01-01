"""产出 ``dual.json["alignment"]``：en/zh PDF 命名目标单调链与 figure XObject 区间。

页内 ``fraction`` 自顶向下 0..1（翻转 PDF 底向上 ``/Top``）；无公共锚退回 ``kind="pages"``。
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from io import BytesIO
from typing import TYPE_CHECKING, Any, cast

from texlate.compile.align.references import pair_labels

Mat6 = tuple[float, float, float, float, float, float]
BBox4 = tuple[float, float, float, float]
_BBOX_LEN = 4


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


if TYPE_CHECKING:
    from pathlib import Path

    from pypdf import PdfReader
    from pypdf._page import PageObject
    from pypdf.generic import Destination, DictionaryObject

__all__ = ["build_alignment", "extract_landmarks"]

log = logging.getLogger(__name__)

_PAGE_ANCHOR_RX = re.compile(r"^page\.\d+$")

_WEIGHT = {
    "section": 12,
    "figtable": 10,
    "equation": 4,
    "cite": 2,
    "footnote": 1,
    "other": 1,
}


def _category(name: str) -> str:
    n = name.lower()
    if n.startswith(
        ("section", "subsection", "subsubsection", "chapter", "part", "paragraph")
    ):
        return "section"
    if n.startswith(("figure", "fig", "table", "tab")):
        return "figtable"
    if n.startswith(("equation", "eq")):
        return "equation"
    if n.startswith("cite"):
        return "cite"
    if n.startswith(("footnote", "hfootnote")):
        return "footnote"
    return "other"


def _dest_page(r: PdfReader, dest: Destination) -> int | None:
    """Dest → 0-based 页号；坏 dest 当缺锚（None），不让整篇作废。"""
    try:
        return r.get_destination_page_number(dest)
    except Exception as e:  # noqa: BLE001 -- pypdf 内部异常类型发散
        log.debug("named dest 页号解析失败，按缺锚丢弃: %s", e)
        return None


def extract_landmarks(path: Path) -> dict[str, Any]:
    """抽一份 PDF 的锚点视图（``_reader_landmarks`` 的路径入口）。"""
    from pypdf import PdfReader  # noqa: PLC0415 -- 重依赖惰性加载

    r = PdfReader(str(path))
    try:
        return _reader_landmarks(r)
    finally:
        try:
            r.close()
        except Exception as e:  # noqa: BLE001 -- close 失败不掩已抽取锚点
            log.debug("PdfReader close failed for %s: %s", path, e)


def _page_height(p: PageObject) -> float:
    """单页 mediabox 高度：畸形/nan/非正值回退 792——只丢该页精度不丢页序。"""
    try:
        h = float(p.mediabox.height)
    except Exception:  # noqa: BLE001 -- 单页 box 坏不该作废整侧锚点
        return 792.0
    return h if math.isfinite(h) and h > 0 else 792.0


def _dest_yfrac(
    dest: Destination, height: float, mb_bottom: float = 0.0
) -> float | None:
    """``/Top`` → 底向上 0..1；缺省/畸形 → None（按页顶锚处理，``_pos`` 出 0.0）。"""
    try:
        top = dest.get("/Top")
        y = (
            (float(top) - mb_bottom) / height
            if top is not None and height > 0
            else None
        )
    except Exception as e:  # noqa: BLE001 -- float(巨型 NumberObject) OverflowError 等畸形 dest 当缺锚，不作废整侧
        log.debug("named dest /Top 解析失败，按页顶锚处理: %s", e)
        return None
    if y is None or not math.isfinite(y):
        return None
    return min(1.0, max(0.0, y))


def _valid_point(dest: Destination, page: PageObject) -> bool:
    """原生对象须有页内纵坐标。旋转页和裁切页不能直接沿用媒介框的高度。"""
    try:
        box = page.cropbox
        top = float(cast("Any", dest["/Top"]))
        left = float(cast("Any", dest["/Left"])) if "/Left" in dest else None
        return (
            not page.rotation
            and box == page.mediabox
            and float(box.bottom) == 0
            and 0 <= top <= float(box.top)
            and (left is None or float(box.left) <= left <= float(box.right))
            and (left, top) != (0, 0)
        )
    except Exception:  # noqa: BLE001 -- 单个损坏目标不影响其他锚点
        return False


def _reader_landmarks(r: PdfReader, *, strict: bool = False) -> dict[str, Any]:
    raw_heights = [_page_height(p) for p in r.pages]
    h0 = raw_heights[0] if raw_heights else 1.0
    heights = [h / h0 for h in raw_heights]
    dests: dict[str, dict[str, Any]] = {}
    try:
        named = r.named_destinations
    except Exception as e:  # noqa: BLE001 -- /Names 树损坏只丢锚段，保留 heights
        log.debug("named_destinations 读取失败，锚段置空: %s", e)
        named = {}
    for name, dest in named.items():
        if _PAGE_ANCHOR_RX.match(name):
            continue
        page = _dest_page(r, dest)
        if page is None or page < 0 or page >= len(raw_heights):
            continue
        if strict and not _valid_point(dest, r.pages[page]):
            continue
        dests[name] = {
            "page": page + 1,  # 对外 1-based（web Pos.page 语义）
            "yfrac": _dest_yfrac(dest, raw_heights[page]),
            "fit": str(dest.get("/Type", "?")),
        }
    return {"dests": dests, "heights": heights, "npages": len(raw_heights)}


def _order_key(d: dict[str, Any]) -> tuple[int, float]:
    return (d["page"], -(d["yfrac"] if d["yfrac"] is not None else 1.0))


def _monotonic_chain(commons: list[tuple[str, dict, dict]]) -> list[str]:
    """按 original 序排序，取 translated 侧 key 非降的最大权子序列（O(n²) DP）。"""
    items = sorted(commons, key=lambda t: _order_key(t[1]))
    bkeys = [_order_key(it[2]) for it in items]
    wts = [_WEIGHT[_category(it[0])] for it in items]
    n = len(items)
    dp = wts[:]
    par = [-1] * n
    for i in range(n):
        for j in range(i):
            if bkeys[j] <= bkeys[i] and dp[j] + wts[i] > dp[i]:
                dp[i] = dp[j] + wts[i]
                par[i] = j
    if n == 0:
        return []
    i = max(range(n), key=lambda k: dp[k])
    chain: list[str] = []
    while i >= 0:
        chain.append(items[i][0])
        i = par[i]
    chain.reverse()
    return chain


def _pos(d: dict[str, Any]) -> dict[str, Any]:
    """Dest 视图 → Pos（见 ``docs/spec/reader-alignment.md``）：fraction 翻转为自顶向下 0..1。"""
    y = d["yfrac"]
    return {"page": d["page"], "fraction": round(1.0 - y, 5) if y is not None else 0.0}


_REGION_PREFIX = ("figure.", "subfigure.")
_CAPTION_TOLERANCE = 0.065
_CAPTION_PAD = 0.025
_MIN_ART_W = 0.10
_MIN_ART_H = 0.04


def _direct_metadata(value: Any) -> Any:  # noqa: ANN401 -- pypdf 对象图递归天然 Any
    """元数据字典规范化：剥掉 indirect 引用——对象号只在单 PDF 内有意义，跨文档标记必须解引用后比对。"""
    from pypdf.generic import (  # noqa: PLC0415 -- 重依赖惰性加载
        ArrayObject,
        DictionaryObject,
        IndirectObject,
        StreamObject,
    )

    if isinstance(value, (IndirectObject, StreamObject)):
        raise NotImplementedError
    if isinstance(value, DictionaryObject):
        return DictionaryObject(
            {key: _direct_metadata(item) for key, item in sorted(value.items())}
        )
    if isinstance(value, ArrayObject):
        return ArrayObject(_direct_metadata(item) for item in value)
    return value


def _graphic_signature(obj: DictionaryObject) -> str:
    from pypdf.generic import (  # noqa: PLC0415 -- 重依赖惰性加载
        DictionaryObject,
        StreamObject,
    )

    if obj.get("/Subtype") == "/Form":
        return hashlib.sha256(cast("StreamObject", obj).get_data()).hexdigest()
    metadata = DictionaryObject(
        {
            key: _direct_metadata(value)
            for key, value in sorted(obj.items())
            if key != "/Length"
        }
    )
    stream = BytesIO()
    metadata.write_to_stream(stream)
    signature = hashlib.sha256(stream.getbuffer())
    signature.update(StreamObject.get_data(cast("StreamObject", obj)))
    return signature.hexdigest()


def _graphic_regions(  # noqa: C901, PLR0912 -- content-stream 算子分派
    page: PageObject,
) -> list[dict[str, Any]]:
    from pypdf.generic import DictionaryObject  # noqa: PLC0415 -- 重依赖惰性加载

    # /Resources 是可继承页属性，须用 get_inherited
    res = page.get_inherited("/Resources", DictionaryObject()).get_object()
    if not isinstance(res, DictionaryObject):
        res = DictionaryObject()
    resources = (res.get("/XObject") or DictionaryObject()).get_object()
    if not isinstance(resources, DictionaryObject):
        return []
    stream = page.get_contents()
    if stream is None:
        return []
    box = page.cropbox
    crop = (float(box.left), float(box.bottom), float(box.right), float(box.top))
    if crop[2] <= crop[0] or crop[3] <= crop[1]:
        return []
    rotation = int(page.rotation) % 360
    matrix: Mat6 = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    stack: list[Mat6] = []
    result: list[dict[str, Any]] = []
    for args, op in stream.operations:
        if op == b"q":
            stack.append(matrix)
        elif op == b"Q":
            matrix = stack.pop() if stack else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        elif op == b"cm" and len(args) == 6:  # noqa: PLR2004 -- cm 算子六参
            try:
                matrix = _mul_mat(cast("Mat6", tuple(float(n) for n in args)), matrix)
            except (TypeError, ValueError) as e:  # 畸形 cm 只丢该变换，不拖整页
                log.debug("cm 算子参数畸形，跳过: %s", e)
        elif op == b"Do" and args:
            try:
                if args[0] not in resources:  # 非名 operand 的 in 也会炸——进 try
                    continue
                obj = cast("DictionaryObject", resources[args[0]].get_object())
                if obj.get("/Subtype") not in ("/Form", "/Image"):
                    continue
                raw_mat = tuple(
                    float(n) for n in obj.get("/Matrix", (1, 0, 0, 1, 0, 0))
                )
                if len(raw_mat) != 6:  # noqa: PLR2004 -- PDF /Matrix 为六元仿射矩阵
                    continue
                norm_bb = _transform_form_bbox(
                    obj.get("/BBox", (0, 0, 1, 1)),
                    cast("Mat6", raw_mat),
                    matrix,
                    crop,
                    rotation=rotation,
                    min_w_frac=_MIN_ART_W,
                    min_h_frac=_MIN_ART_H,
                )
                if norm_bb is None:
                    continue
                top, bottom = norm_bb[1], norm_bb[3]
                signature = _graphic_signature(obj)
            except Exception as e:  # noqa: BLE001 -- 单块 artwork 畸形/签不了名只丢该图形，不拖整页
                log.debug("artwork %s 落点/签名失败，丢弃该图形: %s", args[0], e)
                continue
            result.append({"signature": signature, "start": top, "end": bottom})
    return result


def _match_figure_regions(
    readers: dict[str, PdfReader], commons: list[tuple[str, dict, dict]]
) -> list[dict[str, Any]]:
    cache: dict[tuple[str, int], list[dict[str, Any]]] = {}
    regions: list[dict[str, Any]] = []
    for name, da, db in commons:
        if not name.startswith(_REGION_PREFIX):
            continue
        if da["yfrac"] is None or db["yfrac"] is None:
            continue
        sides: dict[str, list[dict[str, Any]]] = {}
        for side, d in (("original", da), ("translated", db)):
            key = (side, d["page"])
            if key not in cache:
                try:
                    cache[key] = _graphic_regions(readers[side].pages[d["page"] - 1])
                except Exception as e:  # noqa: BLE001 -- 单页 content stream 解析崩只丢该页 regions
                    log.debug("graphic regions 扫描失败 %s p%s: %s", side, d["page"], e)
                    cache[key] = []
            caption = min(1.0, max(0.0, 1.0 - d["yfrac"]))
            sides[side] = [
                region
                for region in cache[key]
                if min(abs(region["start"] - caption), abs(region["end"] - caption))
                < _CAPTION_TOLERANCE
            ]
        matches = [
            (left, right)
            for left in sides["original"]
            for right in sides["translated"]
            if left["signature"] == right["signature"]
        ]
        if len(matches) != 1:
            continue
        region_pair: dict[str, Any] = {"id": name}
        for side, d, region in (
            ("original", da, matches[0][0]),
            ("translated", db, matches[0][1]),
        ):
            caption = min(1.0, max(0.0, 1.0 - d["yfrac"]))
            region_pair[side] = {
                "page": d["page"],
                "start": round(min(region["start"], caption), 5),
                "end": round(min(1.0, max(region["end"], caption + _CAPTION_PAD)), 5),
            }
        regions.append(region_pair)
    regions.sort(key=lambda r: (r["original"]["page"], r["original"]["start"]))
    return regions


def _index_links(reader: PdfReader, targets: dict[str, dict[str, Any]]) -> None:
    """收录本侧指向已配对目标的内部注释，保留 PDF 原始矩形和重复引用。"""
    for number, page in enumerate(reader.pages, 1):
        try:
            annotations = page.annotations or []
        except Exception:
            log.debug("unreadable annotations on page %d", number, exc_info=True)
            continue
        for entry in annotations:
            try:
                link = entry.get_object()
                if link.get("/Subtype") != "/Link":
                    continue
                if "/A" in link:
                    action = link["/A"]
                    if action.get("/S") != "/GoTo":
                        continue
                    name = action["/D"]
                else:
                    name = link.get("/Dest")
                if not isinstance(name, str) or name not in targets:
                    continue
                rect = [float(n) for n in link["/Rect"]]
                if len(rect) == 4 and all(map(math.isfinite, rect)):  # noqa: PLR2004 -- PDF /Rect 为四元坐标 [x0,y0,x1,y1]
                    targets[name].setdefault("links", []).append(
                        {"page": number, "rect": rect}
                    )
            except Exception:
                log.debug("unreadable link on page %d", number, exc_info=True)


def build_alignment(
    en_pdf: Path,
    zh_pdf: Path,
    *,
    labels: tuple[dict[str, str], dict[str, str]] | None = None,
) -> dict[str, Any]:
    """产出 ``dual.json["alignment"]``；无公共锚或坏档时退回 ``kind="pages"``。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415 -- 重依赖惰性加载
    except Exception:  # noqa: BLE001 -- pypdf 缺席 → 连 heights 也抽不出
        return {"kind": "pages"}
    readers: dict[str, PdfReader] = {}
    marks: dict[str, dict[str, Any]] = {}
    try:
        for side, pdf in (("original", en_pdf), ("translated", zh_pdf)):
            try:
                r = PdfReader(str(pdf))
                readers[side] = r  # 先登记再抽——抽取抛错时 fd 仍由 finally 收
                marks[side] = _reader_landmarks(r, strict=labels is not None)
            except Exception as e:  # noqa: BLE001 -- 截断/加密 PDF 只丢该侧同步精度
                log.debug("landmark extraction failed for %s: %s", pdf, e)
        ea, eb = marks.get("original"), marks.get("translated")
        if ea is None or eb is None:
            return {
                "kind": "pages",
                "heights": {s: m["heights"] for s, m in marks.items()},
            }
        heights = {"original": ea["heights"], "translated": eb["heights"]}
        peers = (
            pair_labels(*labels) if labels is not None else {n: n for n in ea["dests"]}
        )
        commons = [
            (n, ea["dests"][n], eb["dests"][peer])
            for n, peer in sorted(peers.items())
            if n in ea["dests"] and peer in eb["dests"]
        ]
        chain = _monotonic_chain(commons)
        if not chain:
            return {"kind": "pages", "heights": heights}
        lut = {n: (a, b) for n, a, b in commons}
        pairs = [
            {
                "id": n,
                "original": _pos(lut[n][0]),
                "translated": _pos(lut[n][1]),
            }
            for n in chain
        ]
        regions = _match_figure_regions(readers, commons)
        alignment: dict[str, Any] = {
            "kind": "landmarks",
            "heights": heights,
            "pairs": pairs,
            "regions": regions,
        }
        if labels is not None:
            references: list[dict[str, Any]] = [
                {
                    "key": labels[0][name],
                    "kind": name.partition(".")[0],
                    "original": {"dest": name, **_pos(a)},
                    "translated": {"dest": peers[name], **_pos(b)},
                }
                for name, a, b in commons
            ]
            for side, reader in readers.items():
                _index_links(
                    reader,
                    {row[side]["dest"]: row[side] for row in references},
                )
            alignment["references"] = references
        return alignment
    finally:
        for r in readers.values():
            try:
                r.close()
            except Exception as e:  # noqa: BLE001 -- close 失败不掩已产出结果
                log.debug("PdfReader close failed: %s", e)
