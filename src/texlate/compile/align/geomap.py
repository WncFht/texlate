r"""编译期 ``\pdfsavepos`` 位置旁车解析与 ``geomap v2``（``sentmap.json`` ``v=2``）装配。"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from texlate.core.fs import atomic_json
from texlate.core.sent_split import TLXS_SEQ_STRIDE

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from collections.abc import Set as AbstractSet
    from pathlib import Path

log = logging.getLogger(__name__)

GEOMAP_VERSION: Final = 2
POS_SCALE: Final = 10000
SP_PER_BP: Final = 65536.0 * 72.27 / 72.0

_POS_FIELDS: Final = 10
_VALID_KINDS: Final = frozenset({"MB", "ME", "DM", "SB", "SE"})
_DEFAULT_PAGE_DIM: Final = (612.0, 792.0)
_DEFAULT_BASELINESKIP_BP: Final = 12.0
_ASCENT_RATIO: Final = 0.75
_DESCENT_RATIO: Final = 0.25
_TWO_COL_HSIZE_RATIO: Final = 0.6
_MATH_ENTRY_LEN: Final = 5
_SG_TUPLE_LEN: Final = 4
_GEOMAP_META_NAME: Final = "geomap.meta.json"
_SINGLE_DISPLAY_RX: Final = re.compile(
    r"^\s*(?:\\\[|\$\$|\\begin\s*\{(?:equation\*?|displaymath)\})"
)

MathEntry = tuple[int, int, str, int, str]


@dataclass(frozen=True, slots=True)
class PosSample:
    """单条 10 字段 ``texlate-geomap.pos`` 记录（TeX ``sp`` 单位，左下角原点）。"""

    kind: str
    item_id: int
    page: int
    x_sp: int
    y_sp: int
    baselineskip_sp: int
    hsize_sp: int
    textwidth_sp: int
    leftmargin_sp: int
    hmode: int


@dataclass(frozen=True, slots=True)
class _NormPt:
    page: int
    x: int
    y: int
    asc: int
    desc: int
    line_tol: int
    hs: int
    tw: int
    lm: int
    hmode: int


@dataclass(frozen=True, slots=True)
class _PageMetrics:
    tw: int
    lm: int
    body_top: int
    body_bot: int
    two_col: bool
    left_col: tuple[int, int]
    right_col: tuple[int, int]
    single_col: tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Col:
    idx: int
    left: int
    right: int
    two_col: bool


@dataclass(frozen=True, slots=True)
class _Layouts:
    by_page: dict[int, _PageMetrics]
    fallback: _PageMetrics

    def metrics_for(self, page: int) -> _PageMetrics:
        return self.by_page.get(page, self.fallback)


def _clamp(val: int, lo: int = 0, hi: int = POS_SCALE) -> int:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def _median(vals: Sequence[int]) -> int:
    s = sorted(vals)
    return s[len(s) // 2]


def _add_rect(out: list[list[int]], page: int, rect: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = rect
    cx0, cy0, cx1, cy1 = _clamp(x0), _clamp(y0), _clamp(x1), _clamp(y1)
    if cx1 > cx0 and cy1 > cy0:
        out.append([page, cx0, cy0, cx1, cy1])


def _is_single_display(tex: str) -> bool:
    return _SINGLE_DISPLAY_RX.match(tex) is not None


def parse_pos_sidecar(source: Path | str) -> list[PosSample]:
    """解析固定 10 字段 ``texlate-geomap.pos`` 旁车文本；跳过空行与畸形行。"""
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
        if len(parts) != _POS_FIELDS:
            continue
        kind = parts[0]
        if kind not in _VALID_KINDS:
            continue
        try:
            item_id = int(parts[1])
            page = int(parts[2])
            x_sp = int(parts[3])
            y_sp = int(parts[4])
            bl_sp = int(parts[5])
            hs_sp = int(parts[6])
            tw_sp = int(parts[7])
            lm_sp = int(parts[8])
            hmode = int(parts[9])
        except ValueError:
            continue
        if item_id < 0 or page < 1 or hmode not in (0, 1):
            continue
        out.append(
            PosSample(
                kind=kind,
                item_id=item_id,
                page=page,
                x_sp=x_sp,
                y_sp=y_sp,
                baselineskip_sp=max(0, bl_sp),
                hsize_sp=max(0, hs_sp),
                textwidth_sp=max(0, tw_sp),
                leftmargin_sp=lm_sp,
                hmode=hmode,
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
    bl_sp = (
        float(s.baselineskip_sp)
        if s.baselineskip_sp > 0
        else _DEFAULT_BASELINESKIP_BP * SP_PER_BP
    )
    x = _clamp(round(s.x_sp / w_sp * POS_SCALE))
    y = _clamp(round((1.0 - s.y_sp / h_sp) * POS_SCALE))
    asc = max(1, round(_ASCENT_RATIO * bl_sp / h_sp * POS_SCALE))
    desc = max(1, round(_DESCENT_RATIO * bl_sp / h_sp * POS_SCALE))
    line_tol = max(40, round(0.5 * bl_sp / h_sp * POS_SCALE))
    hs = max(0, round(s.hsize_sp / w_sp * POS_SCALE))
    tw = max(0, round(s.textwidth_sp / w_sp * POS_SCALE))
    lm = _clamp(round(s.leftmargin_sp / w_sp * POS_SCALE))
    return _NormPt(
        page=s.page,
        x=x,
        y=y,
        asc=asc,
        desc=desc,
        line_tol=line_tol,
        hs=hs,
        tw=tw,
        lm=lm,
        hmode=s.hmode,
    )


def _build_page_metrics(
    ppts: Sequence[_NormPt],
    *,
    fallback_tw: int,
    fallback_lm: int,
    fallback_top: int,
    fallback_bot: int,
) -> _PageMetrics:
    tw_vals = [p.tw for p in ppts if p.tw > 0]
    tw = _median(tw_vals) if tw_vals else fallback_tw
    if tw <= 0:
        tw = max((p.hs for p in ppts if p.hs > 0), default=POS_SCALE)
    lm = _median([p.lm for p in ppts]) if ppts else fallback_lm
    if ppts:
        xs = sorted(p.x for p in ppts)
        tol = max(100, round(0.02 * tw))
        p05 = xs[int(0.05 * (len(xs) - 1))]
        p95 = xs[int(0.95 * (len(xs) - 1))]
        if p05 < lm - tol or p95 > lm + tw + tol:
            lm = _clamp(p05, 0, max(0, POS_SCALE - tw))
    body_top = _clamp(min(p.y - p.asc for p in ppts)) if ppts else fallback_top
    body_bot = _clamp(max(p.y + p.desc for p in ppts)) if ppts else fallback_bot
    narrow = [p.hs for p in ppts if 0 < p.hs <= _TWO_COL_HSIZE_RATIO * tw]
    two_col = bool(ppts) and len(narrow) * 2 >= len(ppts)
    col_w = _median(narrow) if narrow else max(1, round(0.47 * tw))
    single_r = min(POS_SCALE, max(lm + 1, lm + tw))
    left_r = min(POS_SCALE, max(lm + 1, lm + col_w))
    right_l = _clamp(lm + tw - col_w)
    right_r = min(POS_SCALE, max(right_l + 1, lm + tw))
    return _PageMetrics(
        tw=tw,
        lm=lm,
        body_top=body_top,
        body_bot=body_bot,
        two_col=two_col,
        left_col=(lm, left_r),
        right_col=(right_l, right_r),
        single_col=(lm, single_r),
    )


def _infer_layouts(pts: Sequence[_NormPt]) -> _Layouts:
    if not pts:
        default = _PageMetrics(
            tw=POS_SCALE,
            lm=0,
            body_top=0,
            body_bot=POS_SCALE,
            two_col=False,
            left_col=(0, POS_SCALE),
            right_col=(0, POS_SCALE),
            single_col=(0, POS_SCALE),
        )
        return _Layouts(by_page={}, fallback=default)
    tw_all = [p.tw for p in pts if p.tw > 0]
    g_tw = (
        _median(tw_all)
        if tw_all
        else max((p.hs for p in pts if p.hs > 0), default=POS_SCALE)
    )
    g_lm = _median([p.lm for p in pts])
    g_top = _clamp(min(p.y - p.asc for p in pts))
    g_bot = _clamp(max(p.y + p.desc for p in pts))
    fallback = _build_page_metrics(
        pts,
        fallback_tw=g_tw,
        fallback_lm=g_lm,
        fallback_top=g_top,
        fallback_bot=g_bot,
    )
    grouped: dict[int, list[_NormPt]] = {}
    for p in pts:
        grouped.setdefault(p.page, []).append(p)
    by_page = {
        pg: _build_page_metrics(
            ppts,
            fallback_tw=g_tw,
            fallback_lm=g_lm,
            fallback_top=g_top,
            fallback_bot=g_bot,
        )
        for pg, ppts in grouped.items()
    }
    return _Layouts(by_page=by_page, fallback=fallback)


def _col_of(pt: _NormPt, pm: _PageMetrics) -> _Col:
    if 0 < pt.hs <= _TWO_COL_HSIZE_RATIO * pm.tw:
        if pt.x < pm.lm + pm.tw // 2:
            return _Col(
                idx=0,
                left=pm.lm,
                right=min(POS_SCALE, max(pm.lm + 1, pm.lm + pt.hs)),
                two_col=True,
            )
        rl = _clamp(pm.lm + pm.tw - pt.hs)
        return _Col(
            idx=1,
            left=rl,
            right=min(POS_SCALE, max(rl + 1, pm.lm + pm.tw)),
            two_col=True,
        )
    return _Col(
        idx=0,
        left=pm.lm,
        right=min(POS_SCALE, max(pm.lm + 1, pm.lm + pm.tw)),
        two_col=False,
    )


def _iter_col_slots(
    start_page: int,
    start_col: _Col,
    end_page: int,
    end_col: _Col,
    layouts: _Layouts,
) -> Iterator[tuple[int, int, int, int, int]]:
    if (end_page, end_col.idx) < (start_page, start_col.idx):
        return
    for pg in range(start_page, end_page + 1):
        pm = layouts.metrics_for(pg)
        if pg == start_page == end_page:
            yield (pg, start_col.left, start_col.right, pm.body_top, pm.body_bot)
            if start_col.idx != end_col.idx:
                yield (pg, end_col.left, end_col.right, pm.body_top, pm.body_bot)
        elif pg == start_page:
            yield (pg, start_col.left, start_col.right, pm.body_top, pm.body_bot)
            if start_col.two_col and start_col.idx == 0:
                yield (pg, pm.right_col[0], pm.right_col[1], pm.body_top, pm.body_bot)
        elif pg == end_page:
            if end_col.two_col and end_col.idx == 1:
                yield (pg, pm.left_col[0], pm.left_col[1], pm.body_top, pm.body_bot)
            yield (pg, end_col.left, end_col.right, pm.body_top, pm.body_bot)
        elif pm.two_col:
            yield (pg, pm.left_col[0], pm.left_col[1], pm.body_top, pm.body_bot)
            yield (pg, pm.right_col[0], pm.right_col[1], pm.body_top, pm.body_bot)
        else:
            yield (pg, pm.single_col[0], pm.single_col[1], pm.body_top, pm.body_bot)


def _emit_display_slots(
    slots: Sequence[tuple[int, int, int, int, int]],
    y_bounds: tuple[int, int],
    pts: tuple[_NormPt, _NormPt],
    inner: tuple[_NormPt, tuple[int, int]] | None,
) -> list[list[int]]:
    y_start, y_end = y_bounds
    start_pt, end_pt = pts
    out: list[list[int]] = []
    if len(slots) == 1:
        pg, col_l, col_r, _top, _bot = slots[0]
        y0, y1 = min(y_start, y_end), max(y_start, y_end)
        if inner is not None and inner[1][0] == pg:
            m = inner[0]
            y0 = min(y0, m.y - m.asc)
            y1 = max(y1, m.y + m.desc)
        min_h = max(start_pt.asc + start_pt.desc, end_pt.asc + end_pt.desc)
        if y1 - y0 < min_h:
            mid = (y0 + y1) // 2
            y0 = mid - min_h // 2
            y1 = y0 + min_h
        _add_rect(out, pg, (col_l, y0, col_r, y1))
        return out
    last = len(slots) - 1
    for i, (pg, col_l, col_r, col_top, col_bot) in enumerate(slots):
        if i == 0:
            if col_bot - y_start > start_pt.line_tol:
                _add_rect(out, pg, (col_l, y_start, col_r, col_bot))
        elif i == last:
            if y_end - col_top > end_pt.line_tol:
                _add_rect(out, pg, (col_l, col_top, col_r, y_end))
        else:
            _add_rect(out, pg, (col_l, col_top, col_r, col_bot))
    return out


def _display_rects(
    b: _NormPt,
    e: _NormPt,
    m: _NormPt | None,
    layouts: _Layouts,
    *,
    is_single: bool = False,
) -> list[list[int]]:
    pad_b = max(15, round(0.1 * b.asc))
    pad_e = max(15, round(0.1 * e.asc))
    b_col = _col_of(b, layouts.metrics_for(b.page))
    e_col = _col_of(e, layouts.metrics_for(e.page))

    start_pt, start_col = b, b_col
    y_start = (b.y + b.desc if b.hmode else b.y) + pad_b
    end_pt, end_col = e, e_col
    y_end = (e.y - e.asc if e.hmode else e.y) - pad_e

    inner: tuple[_NormPt, tuple[int, int]] | None = None
    if m is not None:
        m_pm = layouts.metrics_for(m.page)
        m_col = _col_of(m, m_pm)
        m_slot = (m.page, m_col.idx)
        pad_m = max(15, round(0.1 * m.asc))
        if (b.page, b_col.idx) < m_slot:
            start_pt, start_col = m, m_col
            y_start = max(m_pm.body_top, m.y - m.asc - pad_m)
        if is_single and (e.page, e_col.idx) > m_slot:
            end_pt, end_col = m, m_col
            y_end = min(m_pm.body_bot, m.y + m.desc + pad_m)
        if (start_pt.page, start_col.idx) == m_slot == (end_pt.page, end_col.idx):
            inner = (m, m_slot)

    slots = list(
        _iter_col_slots(start_pt.page, start_col, end_pt.page, end_col, layouts)
    )
    if not slots:
        return []
    return _emit_display_slots(slots, (y_start, y_end), (start_pt, end_pt), inner)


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


def _inline_rects(b: _NormPt, e: _NormPt, layouts: _Layouts) -> list[list[int]]:
    out: list[list[int]] = []
    b_col = _col_of(b, layouts.metrics_for(b.page))
    e_col = _col_of(e, layouts.metrics_for(e.page))

    if (b.page, b_col.idx) == (e.page, e_col.idx):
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
                (
                    b.x,
                    b_top,
                    b_col.right,
                    min(b_bot, e_top) if b_bot > e_top else b_bot,
                ),
            )
            if e_top > b_bot:
                _add_rect(out, b.page, (b_col.left, b_bot, b_col.right, e_top))
            _add_rect(
                out,
                e.page,
                (e_col.left, max(e_top, b_bot) if e_top < b_bot else e_top, e.x, e_bot),
            )
            return out
        _add_rect(
            out, b.page, (min(b.x, e.x), b.y - b.asc, max(b.x, e.x), b.y + b.desc)
        )
        return out

    slots = list(_iter_col_slots(b.page, b_col, e.page, e_col, layouts))
    last = len(slots) - 1
    for i, (pg, col_l, col_r, col_top, col_bot) in enumerate(slots):
        if i == 0:
            _append_col_tail(out, pg, (col_l, col_r), b, col_bot)
        elif i == last:
            _append_col_head(out, pg, (col_l, col_r), col_top, e)
        else:
            _add_rect(out, pg, (col_l, col_top, col_r, col_bot))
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
    single_display_ids: AbstractSet[int] = frozenset(),
) -> tuple[dict[int, list[list[int]]], dict[int, list[list[int]]]]:
    """将旁车采样配对为归一化 ``[page, x0, y0, x1, y1]``（``0..10000`` 顶向下）框表。"""
    if not samples:
        return {}, {}
    dims = page_dims or {}
    pts = [_norm_sample(s, dims) for s in samples]
    layouts = _infer_layouts(pts)

    math_pairs = _pair_events(samples, pts, "MB", "ME")
    sent_pairs = _pair_events(samples, pts, "SB", "SE")
    dm_by_id: dict[int, _NormPt] = {}
    for s, pt in zip(samples, pts, strict=True):
        if s.kind == "DM" and s.item_id not in dm_by_id:
            dm_by_id[s.item_id] = pt

    math_rects = {
        mid: (
            _display_rects(
                b,
                e,
                dm_by_id.get(mid),
                layouts,
                is_single=mid in single_display_ids,
            )
            if mid in display_ids
            else _inline_rects(b, e, layouts)
        )
        for mid, (b, e) in math_pairs.items()
    }
    sent_rects = {
        sid: _inline_rects(b, e, layouts) for sid, (b, e) in sent_pairs.items()
    }
    return (
        {k: v for k, v in math_rects.items() if v},
        {k: v for k, v in sent_rects.items() if v},
    )


def save_geomap_meta(
    meta_path: Path,
    math_entries: Sequence[MathEntry],
    sent_groups_by_seq: Mapping[int, Sequence[Sequence[int]]] | None,
) -> None:
    """持久化五元组公式表与句组偏移，供删除 ``sentmap.json`` 后懒算复原 ``v=2``。"""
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
) -> tuple[list[MathEntry], dict[int, list[list[int]]]]:
    """读取五元组 ``geomap.meta.json``；缺失或损坏时返回空表。"""
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], {}
    if not isinstance(raw, dict):
        return [], {}
    maths: list[MathEntry] = []
    raw_maths = raw.get("maths")
    if isinstance(raw_maths, list):
        maths.extend(
            (row[0], row[1], row[2], row[3], row[4])
            for row in raw_maths
            if isinstance(row, list)
            and len(row) == _MATH_ENTRY_LEN
            and isinstance(row[0], int)
            and isinstance(row[1], int)
            and isinstance(row[2], str)
            and isinstance(row[3], int)
            and isinstance(row[4], str)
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
    math_entries: Sequence[MathEntry] = (),
    base_sentmap: Mapping[str, Any] | None = None,
    sent_groups_by_seq: Mapping[int, Sequence[Sequence[int]]] | None = None,
) -> dict[str, Any]:
    """装配 ``sentmap.json`` ``v=2`` 载荷（含 ``pdf_sha``、``dual_sha``、``sents``、``maths``）。"""
    display_ids = {mid for mid, _seq, _tok, d, _tex in math_entries if d}
    single_display_ids = {
        mid for mid, _seq, _tok, d, tex in math_entries if d and _is_single_display(tex)
    }
    en_maths, en_sents = pair_pos_rects(
        en_samples,
        page_dims=en_page_dims,
        display_ids=display_ids,
        single_display_ids=single_display_ids,
    )
    zh_maths, zh_sents = pair_pos_rects(
        zh_samples,
        page_dims=zh_page_dims,
        display_ids=display_ids,
        single_display_ids=single_display_ids,
    )
    sents = _merge_sents(en_sents, zh_sents, base_sentmap, sent_groups_by_seq)

    maths: list[dict[str, Any]] = []
    for mid, seq, tok, d, tex in math_entries:
        er = en_maths.get(mid, [])
        zr = zh_maths.get(mid, [])
        if not er and not zr:
            continue
        maths.append(
            {"id": mid, "s": seq, "tok": tok, "d": d, "t": tex, "e": er, "z": zr}
        )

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
    "MathEntry",
    "PosSample",
    "build_geomap_v2",
    "geomap_meta_name",
    "load_geomap_meta",
    "load_pdf_page_dims",
    "pair_pos_rects",
    "parse_pos_sidecar",
    "save_geomap_meta",
]
