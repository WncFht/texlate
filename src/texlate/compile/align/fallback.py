"""缺锚空洞单调插值兜底（实测锚点原样直出，仅对缺锚空洞插值或 LNDS 骨架回退）。"""

from __future__ import annotations

import bisect
import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["interpolate_seqpos"]

_MAX_FRAC = 0.99999
_SPAN_EPS = 1e-12


def _pos_scalar(
    pos: Mapping[str, Any], max_pages: int
) -> tuple[int, float, float] | None:
    """``{"page", "fraction"}`` → ``(page, frac, scalar)``；非法/非有限/越界返回 ``None``。"""
    raw_page = pos.get("page")
    raw_frac = pos.get("fraction", 0.0)
    if isinstance(raw_page, bool) or not isinstance(raw_page, (int, float)):
        return None
    if isinstance(raw_frac, bool) or not isinstance(raw_frac, (int, float)):
        return None
    if not (math.isfinite(raw_page) and math.isfinite(raw_frac)):
        return None
    page = int(raw_page)
    if page < 1 or (max_pages > 0 and page > max_pages):
        return None
    frac = min(_MAX_FRAC, max(0.0, float(raw_frac)))
    return page, frac, (page - 1) + frac


def _scalar_to_pos(val: float, n_pages: int) -> dict[str, Any]:
    """连续页坐标 → ``{"page": 1-based, "fraction": 0..0.99999}``。"""
    clamped = min(max(1, n_pages) - 1e-5, max(0.0, val))
    page = int(clamped)
    return {
        "page": page + 1,
        "fraction": round(min(_MAX_FRAC, max(0.0, clamped - page)), 5),
    }


def _clean_anchors(
    raw: Mapping[int, Mapping[str, Any]] | None,
    valid_seqs: set[int],
    n_pages: int,
) -> tuple[dict[int, tuple[dict[str, Any], float]], int]:
    """按 ``valid_seqs`` 与有限性清洗实测锚点，保留原始 ``page``/``fraction``/``x``。"""
    out: dict[int, tuple[dict[str, Any], float]] = {}
    eff_pages = max(n_pages, 0)
    if not raw:
        return out, eff_pages
    for seq, anc in raw.items():
        if isinstance(seq, bool) or not isinstance(seq, int) or seq not in valid_seqs:
            continue
        if not isinstance(anc, Mapping):
            continue
        parsed = _pos_scalar(anc, n_pages)
        if parsed is None:
            continue
        page, frac, sc = parsed
        eff_pages = max(eff_pages, page)
        pos: dict[str, Any] = {"page": page, "fraction": round(frac, 5)}
        rx = anc.get("x")
        if (
            not isinstance(rx, bool)
            and isinstance(rx, (int, float))
            and math.isfinite(rx)
        ):
            pos["x"] = rx
        out[seq] = (pos, sc)
    return out, eff_pages


def _lnds_knots(
    pts: Sequence[tuple[float, float]], x_hi: float, y_hi: float
) -> list[tuple[float, float]]:
    """对按 x 排序的真实节点取最长非降子序列（LNDS），再按需补齐两端点。"""
    if not pts:
        return [(0.0, 0.0), (x_hi, y_hi)] if x_hi > 0.0 else []
    ordered = sorted(pts)
    tails: list[float] = []
    tail_idx: list[int] = []
    prev = [-1] * len(ordered)
    for i, (_x, y) in enumerate(ordered):
        k = bisect.bisect_right(tails, y)
        if k == len(tails):
            tails.append(y)
            tail_idx.append(i)
        else:
            tails[k] = y
            tail_idx[k] = i
        if k > 0:
            prev[i] = tail_idx[k - 1]
    sub: list[tuple[float, float]] = []
    cur = tail_idx[-1]
    while cur >= 0:
        pt = ordered[cur]
        if sub and pt[0] == sub[-1][0]:
            sub[-1] = pt if pt[1] >= sub[-1][1] else sub[-1]
        else:
            sub.append(pt)
        cur = prev[cur]
    sub.reverse()
    knots: list[tuple[float, float]] = []
    if sub[0][0] > 0.0:
        knots.append((0.0, 0.0))
    knots.extend(sub)
    if knots[-1][0] < x_hi:
        knots.append((x_hi, max(knots[-1][1], y_hi)))
    return knots


def _pwl_eval(knots: Sequence[tuple[float, float]], x: float) -> float:
    if x <= knots[0][0]:
        return knots[0][1]
    if x >= knots[-1][0]:
        return knots[-1][1]
    idx = bisect.bisect_right(knots, (x, math.inf)) - 1
    x0, y0 = knots[idx]
    x1, y1 = knots[idx + 1]
    span = x1 - x0
    return y1 if span <= _SPAN_EPS else y0 + (y1 - y0) * (x - x0) / span


def _landmark_knots(
    pairs: Sequence[Mapping[str, Any]],
    src_side: str,
    dst_side: str,
    src_pages: int,
    dst_pages: int,
) -> list[tuple[float, float]]:
    """从 ``alignment.pairs`` 构建单调跨侧地标节点（保留页顶 ``(0, y)`` 且至少含 1 个真实点）。"""
    if src_pages <= 0 or dst_pages <= 0:
        return []
    pts: list[tuple[float, float]] = []
    for p in pairs:
        if not isinstance(p, Mapping):
            continue
        a, b = p.get(src_side), p.get(dst_side)
        if not isinstance(a, Mapping) or not isinstance(b, Mapping):
            continue
        pa = _pos_scalar(a, src_pages)
        pb = _pos_scalar(b, dst_pages)
        if pa is not None and pb is not None:
            pts.append((pa[2], pb[2]))
    if not pts:
        return []
    return _lnds_knots(pts, max(1, src_pages) - 1e-5, max(1, dst_pages) - 1e-5)


def _cum_fracs(
    items: Sequence[tuple[int, Mapping[str, Any]]], side: str, alt: str
) -> list[float]:
    weights = [
        len(s)
        if isinstance(s := c.get(side), str) and s
        else (len(a) if isinstance(a := c.get(alt), str) and a else 1)
        for _seq, c in items
    ]
    total = sum(weights)
    out: list[float] = []
    acc = 0
    for w in weights:
        out.append(acc / total)
        acc += w
    return out


def _fill_side(  # noqa: PLR0913 -- 双侧直出/空洞插值/地标投影显式参数
    seqs: Sequence[int],
    fracs: Sequence[float],
    anchors: dict[int, tuple[dict[str, Any], float]],
    eff_pages: int,
    *,
    other_scalars: Sequence[float] | None = None,
    lm_knots: Sequence[tuple[float, float]] = (),
) -> tuple[list[dict[str, Any]], list[float]] | None:
    if eff_pages <= 0:
        return None
    if not anchors and other_scalars is not None and lm_knots:
        scalars = [_pwl_eval(lm_knots, osc) for osc in other_scalars]
        return [_scalar_to_pos(y, eff_pages) for y in scalars], scalars
    if len(anchors) == len(seqs):
        return [anchors[s][0] for s in seqs], [anchors[s][1] for s in seqs]

    raw_pts = [
        (f, anchors[s][1]) for f, s in zip(fracs, seqs, strict=True) if s in anchors
    ]
    skeleton = _lnds_knots(raw_pts, 1.0, max(1, eff_pages) - 1e-5)

    out_pos: list[dict[str, Any]] = []
    out_sc: list[float] = []
    for f, s in zip(fracs, seqs, strict=True):
        if s in anchors:
            pos, sc = anchors[s]
            out_pos.append(pos)
            out_sc.append(sc)
        else:
            sc = _pwl_eval(skeleton, f)
            out_pos.append(_scalar_to_pos(sc, eff_pages))
            out_sc.append(sc)
    return out_pos, out_sc


def interpolate_seqpos(  # noqa: PLR0913 -- 双侧页数、局部锚点与地标对显式传入
    chunks: Sequence[Mapping[str, Any]],
    *,
    en_pages: int,
    zh_pages: int,
    partial_en: Mapping[int, Mapping[str, Any]] | None = None,
    partial_zh: Mapping[int, Mapping[str, Any]] | None = None,
    landmark_pairs: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """实测有效锚点原样直出，缺锚空洞按累积字符权重插值或 LNDS 骨架回退（对称支持任侧地标投影）。"""
    items = sorted(
        (
            (seq, c)
            for c in chunks
            if not isinstance(seq := c.get("seq"), bool)
            and isinstance(seq, int)
            and (c.get("en") or c.get("zh"))
        ),
        key=lambda it: it[0],
    )
    if not items:
        return {}
    seqs = [seq for seq, _ in items]
    valid_seqs = set(seqs)
    en_anc, en_eff = _clean_anchors(partial_en, valid_seqs, en_pages)
    zh_anc, zh_eff = _clean_anchors(partial_zh, valid_seqs, zh_pages)
    en_fracs = _cum_fracs(items, "en", "zh")
    zh_fracs = _cum_fracs(items, "zh", "en")

    if zh_anc and not en_anc:
        zh_res = _fill_side(seqs, zh_fracs, zh_anc, zh_eff)
        lm = _landmark_knots(landmark_pairs, "translated", "original", zh_eff, en_eff)
        en_res = _fill_side(
            seqs,
            en_fracs,
            en_anc,
            en_eff,
            other_scalars=zh_res[1] if zh_res is not None else None,
            lm_knots=lm,
        )
    else:
        en_res = _fill_side(seqs, en_fracs, en_anc, en_eff)
        lm = (
            _landmark_knots(landmark_pairs, "original", "translated", en_eff, zh_eff)
            if en_res is not None and not zh_anc
            else []
        )
        zh_res = _fill_side(
            seqs,
            zh_fracs,
            zh_anc,
            zh_eff,
            other_scalars=en_res[1] if en_res is not None else None,
            lm_knots=lm,
        )

    out: dict[str, Any] = {}
    for i, seq in enumerate(seqs):
        entry: dict[str, Any] = {}
        if en_res is not None:
            entry["o"] = en_res[0][i]
        if zh_res is not None:
            entry["t"] = zh_res[0][i]
        if entry:
            out[str(seq)] = entry
    return out
