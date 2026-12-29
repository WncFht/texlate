r"""编译期 ``\pdfsavepos`` 位置旁车解析与 ``geomap v2``（``sentmap.json`` ``v=2``）装配。"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from texlate.core.fs import atomic_json
from texlate.core.sent_split import TLXS_SEQ_STRIDE

if TYPE_CHECKING:
    from collections.abc import Sequence
    from collections.abc import Set as AbstractSet
    from pathlib import Path

log = logging.getLogger(__name__)

GEOMAP_VERSION: Final = 2
POS_SCALE: Final = 10000
SP_PER_BP: Final = 65536.0 * 72.27 / 72.0

_VALID_KINDS: Final = frozenset({"MB", "ME", "SB", "SE"})
_DEFAULT_PAGE_DIM: Final = (612.0, 792.0)
_DEFAULT_BASELINESKIP_BP: Final = 12.0
_ASCENT_RATIO: Final = 0.75
_DESCENT_RATIO: Final = 0.25
_TWO_COL_MAX_RATIO: Final = 0.75
_MID_X: Final = 5000
_MIN_FIELDS: Final = 5
_FULL_FIELDS: Final = 9
_SG_TUPLE_LEN: Final = 4
_DEFAULT_SINGLE_MARGIN: Final = (1000, 9000)
_DEFAULT_COL_GAP: Final = 200
_GEOMAP_META_NAME: Final = "geomap.meta.json"


@dataclass(frozen=True, slots=True)
class PosSample:
    """单条 ``texlate-geomap.pos`` 记录（TeX ``sp`` 单位，左下角原点）。"""

    kind: str
    item_id: int
    page: int
    x_sp: int
    y_sp: int
    baselineskip_sp: int = 0
    colwidth_sp: int = 0
    pdfpageheight_sp: int = 0
    paperheight_sp: int = 0


@dataclass(frozen=True, slots=True)
class _NormPt:
    page: int
    x: int
    y: int
    asc: int
    desc: int
    line_tol: int


@dataclass(frozen=True, slots=True)
class _LayoutBounds:
    two_col: bool
    left_col: tuple[int, int]
    right_col: tuple[int, int]
    single_col: tuple[int, int]
    body_top: int
    body_bot: int


def _clamp(val: int, lo: int = 0, hi: int = POS_SCALE) -> int:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def _add_rect(out: list[list[int]], page: int, rect: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = rect
    cx0, cy0, cx1, cy1 = _clamp(x0), _clamp(y0), _clamp(x1), _clamp(y1)
    if cx1 > cx0 and cy1 > cy0:
        out.append([page, cx0, cy0, cx1, cy1])


def parse_pos_sidecar(source: Path | str) -> list[PosSample]:
    """解析 5 字段或 9 字段 ``texlate-geomap.pos`` 旁车文本；跳过空行与畸形行。"""
    if not isinstance(source, str):
        try:
            text = source.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
    else:
        text = source
    out: list[PosSample] = []
    for raw_line in text.splitlines():
        parts = raw_line.split()
        if len(parts) < _MIN_FIELDS:
            continue
        kind = parts[0]
        if kind not in _VALID_KINDS:
            continue
        try:
            item_id = int(parts[1])
            page = int(parts[2])
            x_sp = int(parts[3])
            y_sp = int(parts[4])
            if len(parts) >= _FULL_FIELDS:
                bl = int(parts[5])
                cw = int(parts[6])
                pph = int(parts[7])
                ph = int(parts[8])
            else:
                bl = cw = pph = ph = 0
        except ValueError:
            continue
        if item_id < 0 or page < 1:
            continue
        out.append(
            PosSample(
                kind=kind,
                item_id=item_id,
                page=page,
                x_sp=x_sp,
                y_sp=y_sp,
                baselineskip_sp=max(0, bl),
                colwidth_sp=max(0, cw),
                pdfpageheight_sp=max(0, pph),
                paperheight_sp=max(0, ph),
            )
        )
    return out


def load_pdf_page_dims(pdf_path: Path | None) -> dict[int, tuple[float, float]]:
    """读取 PDF 每页 mediabox ``{page_1based: (width_bp, height_bp)}``。"""
    if pdf_path is None or not pdf_path.is_file():
        return {}
    try:
        from pypdf import PdfReader  # noqa: PLC0415 -- 重依赖惰性加载

        reader = PdfReader(str(pdf_path))
    except Exception:  # noqa: BLE001 -- 读页框失败回退默认 Letter 尺寸
        return {}
    dims: dict[int, tuple[float, float]] = {}
    try:
        for idx, page in enumerate(reader.pages, start=1):
            try:
                w = float(page.mediabox.width)
                h = float(page.mediabox.height)
            except Exception as exc:  # noqa: BLE001 -- 单页 mediabox 损坏跳过该页
                log.debug(
                    "mediabox unreadable on page %d of %s: %s", idx, pdf_path, exc
                )
                continue
            if math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0:
                dims[idx] = (w, h)
    finally:
        try:
            reader.close()
        except Exception as exc:  # noqa: BLE001 -- close 失败不掩已读页框
            log.debug("PdfReader close failed for %s: %s", pdf_path, exc)
    return dims


def _norm_sample(s: PosSample, page_dims: Mapping[int, tuple[float, float]]) -> _NormPt:
    w_bp, h_bp = page_dims.get(s.page, _DEFAULT_PAGE_DIM)
    w_sp = w_bp * SP_PER_BP
    h_sp = h_bp * SP_PER_BP
    # pdfpageheight>0 时 pdfTeX/XeTeX 均以真实 PDF 页面为原点；否则退回 paperheight
    ref_h_sp = (
        h_sp
        if s.pdfpageheight_sp > 0
        else (float(s.paperheight_sp) if s.paperheight_sp > 0 else h_sp)
    )
    bl_sp = (
        float(s.baselineskip_sp)
        if s.baselineskip_sp > 0
        else _DEFAULT_BASELINESKIP_BP * SP_PER_BP
    )
    x = _clamp(round(s.x_sp / w_sp * POS_SCALE))
    y = _clamp(round((1.0 - s.y_sp / ref_h_sp) * POS_SCALE))
    asc = max(1, round(_ASCENT_RATIO * bl_sp / ref_h_sp * POS_SCALE))
    desc = max(1, round(_DESCENT_RATIO * bl_sp / ref_h_sp * POS_SCALE))
    line_tol = max(40, round(0.5 * bl_sp / ref_h_sp * POS_SCALE))
    return _NormPt(page=s.page, x=x, y=y, asc=asc, desc=desc, line_tol=line_tol)


def _infer_layout(
    samples: Sequence[PosSample],
    pts: Sequence[_NormPt],
    page_dims: Mapping[int, tuple[float, float]],
) -> _LayoutBounds:
    if not pts:
        return _LayoutBounds(
            two_col=False,
            left_col=_DEFAULT_SINGLE_MARGIN,
            right_col=_DEFAULT_SINGLE_MARGIN,
            single_col=_DEFAULT_SINGLE_MARGIN,
            body_top=0,
            body_bot=POS_SCALE,
        )
    col_ratios = [
        s.colwidth_sp / (page_dims.get(s.page, _DEFAULT_PAGE_DIM)[0] * SP_PER_BP)
        for s in samples
        if s.colwidth_sp > 0
    ]
    cw_ratio = sorted(col_ratios)[len(col_ratios) // 2] if col_ratios else 0.0
    cw_norm = round(cw_ratio * POS_SCALE) if cw_ratio > 0 else 0
    two_col = 0 < cw_ratio < _TWO_COL_MAX_RATIO

    xs = [p.x for p in pts]
    body_top = _clamp(min(p.y - p.asc for p in pts))
    body_bot = _clamp(max(p.y + p.desc for p in pts))

    if two_col:
        lxs = [x for x in xs if x < _MID_X]
        rxs = [x for x in xs if x >= _MID_X]
        left_l = min(lxs) if lxs else _clamp(_MID_X - cw_norm - _DEFAULT_COL_GAP)
        left_r = min(_MID_X, left_l + cw_norm)
        right_l = (
            min(rxs)
            if rxs
            else _clamp(_MID_X + _DEFAULT_COL_GAP, 0, POS_SCALE - cw_norm)
        )
        right_r = min(POS_SCALE, right_l + cw_norm)
        return _LayoutBounds(
            two_col=True,
            left_col=(left_l, max(left_l + 1, left_r)),
            right_col=(right_l, max(right_l + 1, right_r)),
            single_col=(left_l, right_r),
            body_top=body_top,
            body_bot=body_bot,
        )

    if cw_norm > 0:
        col_l = min(xs)
        col_r = min(POS_SCALE, col_l + cw_norm)
    else:
        col_l = min(_DEFAULT_SINGLE_MARGIN[0], *xs)
        col_r = max(_DEFAULT_SINGLE_MARGIN[1], *xs)
    single = (col_l, max(col_l + 1, col_r))
    return _LayoutBounds(
        two_col=False,
        left_col=single,
        right_col=single,
        single_col=single,
        body_top=body_top,
        body_bot=body_bot,
    )


def _col_of(pt: _NormPt, layout: _LayoutBounds) -> tuple[int, int, int]:
    if not layout.two_col:
        return 0, layout.single_col[0], layout.single_col[1]
    if pt.x < _MID_X:
        return 0, layout.left_col[0], layout.left_col[1]
    return 1, layout.right_col[0], layout.right_col[1]


def _display_rects(b: _NormPt, e: _NormPt, layout: _LayoutBounds) -> list[list[int]]:
    out: list[list[int]] = []
    b_col, b_l, b_r = _col_of(b, layout)
    e_col, e_l, e_r = _col_of(e, layout)
    if b.page == e.page:
        if layout.two_col and b_col != e_col:
            _add_rect(
                out, b.page, (b_l, b.y, b_r, max(b.y + b.asc + b.desc, layout.body_bot))
            )
            _add_rect(out, e.page, (e_l, min(layout.body_top, e.y), e_r, e.y))
            return out
        y0 = min(b.y, e.y)
        y1 = max(b.y, e.y)
        if y1 - y0 < b.asc + b.desc:
            y0, y1 = min(y0, b.y - b.asc), max(y1, e.y + e.desc)
        _add_rect(out, b.page, (b_l, y0, max(b_r, e_r), y1))
        return out
    if e.page > b.page:
        _add_rect(out, b.page, (b_l, b.y, b_r, max(b.y + b.desc, layout.body_bot)))
        if layout.two_col and b_col == 0:
            _add_rect(
                out,
                b.page,
                (
                    layout.right_col[0],
                    layout.body_top,
                    layout.right_col[1],
                    layout.body_bot,
                ),
            )
        for pg in range(b.page + 1, e.page):
            _add_rect(
                out,
                pg,
                (
                    layout.single_col[0],
                    layout.body_top,
                    layout.single_col[1],
                    layout.body_bot,
                ),
            )
        if layout.two_col and e_col == 1:
            _add_rect(
                out,
                e.page,
                (
                    layout.left_col[0],
                    layout.body_top,
                    layout.left_col[1],
                    layout.body_bot,
                ),
            )
        _add_rect(
            out,
            e.page,
            (
                e_l,
                min(layout.body_top, e.y - e.asc),
                e_r,
                max(e.y, layout.body_top + 1),
            ),
        )
    return out


def _append_col_head(
    out: list[list[int]], page: int, col: tuple[int, int], top: int, pt: _NormPt
) -> None:
    col_l, col_r = col
    e_top, e_bot = pt.y - pt.asc, pt.y + pt.desc
    if e_top > top:
        _add_rect(out, page, (col_l, top, col_r, e_top))
    _add_rect(out, page, (col_l, e_top, pt.x, e_bot))


def _append_col_tail(
    out: list[list[int]], page: int, col: tuple[int, int], pt: _NormPt, bot: int
) -> None:
    col_l, col_r = col
    b_top, b_bot = pt.y - pt.asc, pt.y + pt.desc
    _add_rect(out, page, (pt.x, b_top, col_r, b_bot))
    if bot > b_bot:
        _add_rect(out, page, (col_l, b_bot, col_r, bot))


def _inline_rects(b: _NormPt, e: _NormPt, layout: _LayoutBounds) -> list[list[int]]:
    out: list[list[int]] = []
    b_col, b_l, b_r = _col_of(b, layout)
    e_col, e_l, e_r = _col_of(e, layout)

    if b.page == e.page:
        if layout.two_col and b_col == 0 and e_col == 1:
            _append_col_tail(out, b.page, (b_l, b_r), b, layout.body_bot)
            _append_col_head(out, e.page, (e_l, e_r), layout.body_top, e)
            return out
        if abs(e.y - b.y) <= max(b.line_tol, e.line_tol) and e.x >= b.x:
            _add_rect(
                out,
                b.page,
                (
                    b.x,
                    min(b.y - b.asc, e.y - e.asc),
                    e.x,
                    max(b.y + b.desc, e.y + e.desc),
                ),
            )
            return out
        if e.y > b.y:
            b_top, b_bot = b.y - b.asc, b.y + b.desc
            e_top, e_bot = e.y - e.asc, e.y + e.desc
            _add_rect(
                out,
                b.page,
                (b.x, b_top, b_r, min(b_bot, e_top) if b_bot > e_top else b_bot),
            )
            if e_top > b_bot:
                _add_rect(out, b.page, (b_l, b_bot, b_r, e_top))
            _add_rect(
                out,
                e.page,
                (e_l, max(e_top, b_bot) if e_top < b_bot else e_top, e.x, e_bot),
            )
            return out
        _add_rect(
            out, b.page, (min(b.x, e.x), b.y - b.asc, max(b.x, e.x), b.y + b.desc)
        )
        return out

    if e.page > b.page:
        _append_col_tail(out, b.page, (b_l, b_r), b, layout.body_bot)
        if layout.two_col and b_col == 0:
            _add_rect(
                out,
                b.page,
                (
                    layout.right_col[0],
                    layout.body_top,
                    layout.right_col[1],
                    layout.body_bot,
                ),
            )
        for pg in range(b.page + 1, e.page):
            _add_rect(
                out,
                pg,
                (
                    layout.single_col[0],
                    layout.body_top,
                    layout.single_col[1],
                    layout.body_bot,
                ),
            )
        if layout.two_col and e_col == 1:
            _add_rect(
                out,
                e.page,
                (
                    layout.left_col[0],
                    layout.body_top,
                    layout.left_col[1],
                    layout.body_bot,
                ),
            )
        _append_col_head(out, e.page, (e_l, e_r), layout.body_top, e)
    return out


def _pair_events(
    samples: Sequence[PosSample],
    pts: Sequence[_NormPt],
    begin_kind: str,
    end_kind: str,
) -> dict[int, tuple[_NormPt, _NormPt]]:
    begins: dict[int, _NormPt] = {}
    pairs: dict[int, tuple[_NormPt, _NormPt]] = {}
    for s, pt in zip(samples, pts, strict=True):
        if s.kind == begin_kind:
            if s.item_id not in pairs and s.item_id not in begins:
                begins[s.item_id] = pt
        elif s.kind == end_kind:
            b = begins.pop(s.item_id, None)
            if b is not None and s.item_id not in pairs:
                pairs[s.item_id] = (b, pt)
    return pairs


def pair_pos_rects(
    samples: Sequence[PosSample],
    *,
    page_dims: Mapping[int, tuple[float, float]] | None = None,
    display_ids: AbstractSet[int] = frozenset(),
) -> tuple[dict[int, list[list[int]]], dict[int, list[list[int]]]]:
    """将旁车采样配对为归一化 ``[page, x0, y0, x1, y1]``（``0..10000`` 顶向下）框表。"""
    if not samples:
        return {}, {}
    dims = page_dims or {}
    pts = [_norm_sample(s, dims) for s in samples]
    layout = _infer_layout(samples, pts, dims)

    math_pairs = _pair_events(samples, pts, "MB", "ME")
    sent_pairs = _pair_events(samples, pts, "SB", "SE")

    math_rects = {
        mid: (
            _display_rects(b, e, layout)
            if mid in display_ids
            else _inline_rects(b, e, layout)
        )
        for mid, (b, e) in math_pairs.items()
    }
    sent_rects = {
        sid: _inline_rects(b, e, layout) for sid, (b, e) in sent_pairs.items()
    }
    return (
        {k: v for k, v in math_rects.items() if v},
        {k: v for k, v in sent_rects.items() if v},
    )


def save_geomap_meta(
    meta_path: Path,
    math_entries: Sequence[tuple[int, int, str, int]],
    sent_groups_by_seq: Mapping[int, Sequence[Sequence[int]]] | None,
) -> None:
    """持久化公式编号表与句组偏移，供删除 ``sentmap.json`` 后懒算复原 ``v=2``。"""
    payload: dict[str, Any] = {
        "maths": [list(row) for row in math_entries],
    }
    if sent_groups_by_seq:
        payload["sg"] = {
            str(seq): [list(g) for g in groups]
            for seq, groups in sent_groups_by_seq.items()
            if groups
        }
    try:
        atomic_json(meta_path, payload, compact=True)
    except OSError as exc:
        log.debug("geomap meta write failed for %s: %s", meta_path, exc)


def load_geomap_meta(
    meta_path: Path,
) -> tuple[list[tuple[int, int, str, int]], dict[int, list[list[int]]]]:
    """读取 ``geomap.meta.json``；缺失或损坏时返回空表。"""
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], {}
    if not isinstance(raw, dict):
        return [], {}
    maths: list[tuple[int, int, str, int]] = []
    raw_maths = raw.get("maths")
    if isinstance(raw_maths, list):
        maths.extend(
            (row[0], row[1], row[2], row[3])
            for row in raw_maths
            if isinstance(row, list)
            and len(row) == _SG_TUPLE_LEN
            and isinstance(row[0], int)
            and isinstance(row[1], int)
            and isinstance(row[2], str)
            and isinstance(row[3], int)
        )
    sg: dict[int, list[list[int]]] = {}
    raw_sg = raw.get("sg")
    if isinstance(raw_sg, dict):
        for k, groups in raw_sg.items():
            if not (isinstance(k, str) and k.isdigit() and isinstance(groups, list)):
                continue
            valid = [
                [int(x) for x in g]
                for g in groups
                if isinstance(g, list)
                and len(g) == _SG_TUPLE_LEN
                and all(isinstance(x, int) and not isinstance(x, bool) for x in g)
            ]
            if valid:
                sg[int(k)] = valid
    return maths, sg


def _index_base_beads(
    base_sentmap: Mapping[str, Any] | None,
) -> dict[int, list[dict[str, Any]]]:
    by_seq: dict[int, list[dict[str, Any]]] = {}
    raw = base_sentmap.get("beads") if isinstance(base_sentmap, Mapping) else None
    if not isinstance(raw, list):
        return by_seq
    for row in raw:
        if isinstance(row, dict) and isinstance(row.get("s"), int):
            by_seq.setdefault(row["s"], []).append(row)
    return by_seq


def _attach_offsets(
    row: dict[str, Any],
    sg_seq: Sequence[Sequence[int]] | None,
    gidx: int,
    fallback: Mapping[str, Any] | None,
) -> None:
    if sg_seq is not None and 0 <= gidx < len(sg_seq):
        g = sg_seq[gidx]
        if len(g) == _SG_TUPLE_LEN:
            if g[1] > g[0]:
                row["eo"] = [g[0], g[1]]
            if g[3] > g[2]:
                row["zo"] = [g[2], g[3]]
            return
    if fallback is not None:
        if isinstance(fallback.get("eo"), list):
            row["eo"] = list(fallback["eo"])
        if isinstance(fallback.get("zo"), list):
            row["zo"] = list(fallback["zo"])


def _merge_sents(
    en_sents: Mapping[int, list[list[int]]],
    zh_sents: Mapping[int, list[list[int]]],
    base_sentmap: Mapping[str, Any] | None,
    sent_groups_by_seq: Mapping[int, Sequence[Sequence[int]]] | None,
) -> list[dict[str, Any]]:
    base_by_seq = _index_base_beads(base_sentmap)
    sg_map = sent_groups_by_seq or {}
    pos_sids = sorted(en_sents.keys() | zh_sents.keys())
    pos_seqs: set[int] = set()
    pos_rows: list[dict[str, Any]] = []

    for sid in pos_sids:
        seq = sid // TLXS_SEQ_STRIDE
        gidx = (sid % TLXS_SEQ_STRIDE) - 1
        pos_seqs.add(seq)
        base_list = base_by_seq.get(seq, [])
        fb = base_list[gidx] if 0 <= gidx < len(base_list) else None
        er = en_sents.get(sid) or (
            list(fb["e"]) if fb and isinstance(fb.get("e"), list) else []
        )
        zr = zh_sents.get(sid) or (
            list(fb["z"]) if fb and isinstance(fb.get("z"), list) else []
        )
        if not er and not zr:
            continue
        row: dict[str, Any] = {"s": seq, "e": er, "z": zr}
        _attach_offsets(row, sg_map.get(seq), gidx, fb)
        pos_rows.append(row)

    merged: list[dict[str, Any]] = list(pos_rows)
    for seq, rows in base_by_seq.items():
        if seq in pos_seqs:
            continue
        sg_seq = sg_map.get(seq)
        for gidx, b in enumerate(rows):
            row = {
                "s": seq,
                "e": list(b.get("e") or []),
                "z": list(b.get("z") or []),
            }
            _attach_offsets(row, sg_seq, gidx, b)
            merged.append(row)

    merged.sort(
        key=lambda r: (
            int(r["s"]),
            int(r["eo"][0]) if isinstance(r.get("eo"), list) and r["eo"] else 0,
            int(r["zo"][0]) if isinstance(r.get("zo"), list) and r["zo"] else 0,
        )
    )
    return merged


def build_geomap_v2(  # noqa: PLR0913 -- 双侧旁车、PDF 摘要与元数据显式传入
    *,
    en_samples: Sequence[PosSample] = (),
    zh_samples: Sequence[PosSample] = (),
    en_page_dims: Mapping[int, tuple[float, float]] | None = None,
    zh_page_dims: Mapping[int, tuple[float, float]] | None = None,
    en_sha: str = "",
    zh_sha: str = "",
    dual_sha: str = "",
    math_entries: Sequence[tuple[int, int, str, int]] = (),
    base_sentmap: Mapping[str, Any] | None = None,
    sent_groups_by_seq: Mapping[int, Sequence[Sequence[int]]] | None = None,
) -> dict[str, Any]:
    """装配 ``sentmap.json`` ``v=2`` 载荷（含 ``pdf_sha``、``dual_sha``、``sents``、``maths``）。"""
    display_ids = {mid for mid, _seq, _tok, d in math_entries if d}
    en_maths, en_sents = pair_pos_rects(
        en_samples, page_dims=en_page_dims, display_ids=display_ids
    )
    zh_maths, zh_sents = pair_pos_rects(
        zh_samples, page_dims=zh_page_dims, display_ids=display_ids
    )
    sents = _merge_sents(en_sents, zh_sents, base_sentmap, sent_groups_by_seq)

    maths: list[dict[str, Any]] = []
    for mid, seq, tok, d in math_entries:
        er = en_maths.get(mid, [])
        zr = zh_maths.get(mid, [])
        if not er and not zr:
            continue
        maths.append({"id": mid, "s": seq, "tok": tok, "d": d, "e": er, "z": zr})

    pdf_sha: dict[str, str] = {}
    if en_sha:
        pdf_sha["en"] = en_sha
    if zh_sha:
        pdf_sha["zh"] = zh_sha
    return {
        "v": GEOMAP_VERSION,
        "pdf_sha": pdf_sha,
        "dual_sha": dual_sha,
        "sents": sents,
        "maths": maths,
    }


def geomap_meta_name() -> str:
    """返回 ``geomap.meta.json`` 旁车文件名。"""
    return _GEOMAP_META_NAME


__all__ = [
    "GEOMAP_VERSION",
    "POS_SCALE",
    "SP_PER_BP",
    "PosSample",
    "build_geomap_v2",
    "geomap_meta_name",
    "load_geomap_meta",
    "load_pdf_page_dims",
    "pair_pos_rects",
    "parse_pos_sidecar",
    "save_geomap_meta",
]
