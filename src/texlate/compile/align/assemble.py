"""双侧位置合成与句级几何缓存装配。"""

from __future__ import annotations

import bisect
import contextlib
import hashlib
import importlib.util
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.compile.align.docorder import _doc_order
from texlate.compile.align.geomap import (
    GEOMAP_VERSION,
    PairedPos,
    assemble_geomap_v2,
    geomap_meta_name,
    load_paired_pos,
    pos_covers_chunks,
    seqpos_from_pos,
)
from texlate.compile.align.match import (
    _CITE_GAP,
    _COL_SPLIT_X,
    _MARK_HEAD_LEAD,
    _MARK_HEAD_N,
    _gram_index,
    _head_ok,
    _match_bounded,
    _match_side,
    _offset_at,
    _sm_cov,
    _text_cov,
)
from texlate.compile.align.native import (
    _has_native_tlxs,  # noqa: F401 -- 兼容旧路径导出（tests/compile/test_native_tlxs.py）
    _native_tlxs_covered,
    _read_pdf_tlxs,
    _seqpos_from_tlxs,
    pdf_has_native_tlxs,  # noqa: F401 -- 兼容旧路径导出（pipeline/tests）
)
from texlate.compile.align.sentmap import build_sentmap
from texlate.compile.align.stream import (
    _char_stream,
    _char_stream_pair,
    _font_cache_ctx,
    _norm_chars,
    _tex_strip,
)
from texlate.core.fs import atomic_json, sha256_file
from texlate.core.models import PH_RX
from texlate.core.text import is_cjk_cp, merge_intervals

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path
    from typing import Any

log = logging.getLogger(__name__)
_DEFAULT_CHAR_STREAM = _char_stream

_CACHE = "seqpos.json"
_SENTMAP = "sentmap.json"
SEQPOS_CACHE_VERSION: Final = 9


@dataclass(slots=True)
class BuildAlignResult:
    """``align_for_build`` 单次对位产物：``seqpos`` + 可选 ``sentmap.json`` 路径与哈希。"""

    seqpos: dict[str, Any]
    sentmap_sha256: str | None = None
    sentmap_path: Path | None = None


_ORPHAN_CHARS = 4
_ORPHAN_MIN_ND = 8
_ORPHAN_PAGES = 5
_MARK_COV = 0.35
_MARK_FALLBACK_CHARS = 48
_MARK_FB_COV = 0.10
_MARK_FB_CHARS_LO = 8
_MARK_FB_MAXFRAC = 0.92
# 同 fraction 跨 ≥3 页视作页眉页脚模板重打
_MARK_REPLAY_PAGES = 3


def _needles(chunks: list[dict[str, Any]], side: str) -> list[tuple[int, str]]:
    min_len = 2 if side == "zh" else 4
    out: list[tuple[int, str]] = []
    for c in chunks:
        seq = c.get("seq")
        if not isinstance(seq, int):
            continue
        txt = c.get(side) or ""
        if not txt:
            continue
        nd = _norm_chars(_tex_strip(txt))
        if len(nd) >= min_len:
            out.append((seq, nd))
    return out


def _nd_unmatchable(nd: str, *, starved: bool) -> bool:
    """CJK 重针在错码点饥荒流上必死——剔出免拖垮夹逼界（半译混合档）。"""
    if not starved:
        return False
    return sum(1 for ch in nd if is_cjk_cp(ord(ch))) > max(4, len(nd) // 2)


def _pos_at(
    bounds: list[tuple[int, int, float, float, float]],
    off: int,
) -> dict[str, Any] | None:
    """流 offset → 所在行界 Pos（针首字位 x + 行右缘 x1）。offset 落行内——上取该行。"""
    i = bisect.bisect_right([b[0] for b in bounds], off) - 1
    if i < 0:
        return None
    b = bounds[i]
    x = b[3]
    if i + 1 < len(bounds):
        ln = bounds[i + 1][0] - b[0]
        if ln > 0 and b[4] > b[3]:
            # col0 行内插不得越过中缝，避免通栏行针误记为 col1
            xi = x + (off - b[0]) / ln * (b[4] - b[3])
            x = min(xi, _COL_SPLIT_X - 0.001) if b[3] < _COL_SPLIT_X else xi
    return {"page": b[1], "fraction": b[2], "x": x, "x1": b[4]}


_ROW_EPS = 0.012  # 同视觉行判定：锚=行顶 frac、点击/标位=字形带中 → ~半行高容差
_ROW_EPSX = 0.03  # 行幅面 x 容差（est_w 估宽噪声 + 标首字形未必贴左缘）


def _row_extent(
    bounds: list[tuple[int, int, float, float, float]],
    page: int,
    frac: float,
    x: float | None,
) -> tuple[float, float] | None:
    cands = [b for b in bounds if b[1] == page]
    if not cands:
        return None
    near = [b for b in cands if abs(b[2] - frac) <= _ROW_EPS]
    if not near:
        return None
    if x is not None:
        b = min(near, key=lambda b: max(b[3] - x, x - b[4], 0.0))
        if max(b[3] - x, x - b[4], 0.0) > _ROW_EPSX:
            return None
    else:
        b = min(near, key=lambda b: abs(b[2] - frac))
    return b[3], b[4]


def _interp_t(
    pairs: list[dict[str, Any]] | None, o_pos: dict[str, Any]
) -> dict[str, Any] | None:
    pts: list[tuple[float, float]] = []
    for p in pairs or []:
        o, t = p.get("original"), p.get("translated")
        if not isinstance(o, dict) or not isinstance(t, dict):
            continue
        try:
            pts.append(
                (
                    float(o["page"]) + float(o["fraction"]),
                    float(t["page"]) + float(t["fraction"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    if not pts:
        return None
    pts.sort()
    x = float(o_pos["page"]) + float(o_pos["fraction"])
    if x > pts[-1][0]:
        return None
    if x <= pts[0][0]:
        y = pts[0][1]
    elif x >= pts[-1][0]:
        y = pts[-1][1]
    else:
        i = bisect.bisect_right(pts, (x, 1e9)) - 1
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        y = y0 + (y1 - y0) * (x - x0) / max(1e-9, x1 - x0)
    page = int(y)
    frac = y - page
    if frac < 0:
        page, frac = page - 1, frac + 1
    t_pos: dict[str, Any] = {
        "page": max(1, page),
        "fraction": round(min(0.999, max(0.0, frac)), 5),
    }
    # zh_dead 无字形可锚——沿用 o_pos 的 x 近似栏位（同模板栏结构）
    if o_pos.get("x") is not None:
        t_pos["x"] = o_pos["x"]
    return t_pos


def _mark_trusted(  # noqa: C901, PLR0912, PLR0913 -- 双侧共用校验与 snap 链
    marks: dict[int, list[dict[str, Any]]],
    nd_map: dict[int, str],
    stream: str,
    bounds: list[tuple[int, int, float, float, float]],
    *,
    dead: bool = False,
    n_needles: int = 0,
    out_pools: dict[int, list[dict[str, Any]]] | None = None,
) -> tuple[dict[int, dict[str, Any]], dict[str, list[int]] | None]:
    trusted: dict[int, dict[str, Any]] = {}
    pools: dict[int, list[dict[str, Any]]] = {}
    for seq, occs in marks.items():
        anchored = [o for o in occs if o["fraction"] is not None]
        if not anchored:
            continue
        per: dict[float, set[int]] = {}
        for o in anchored:
            per.setdefault(round(o["fraction"], 2), set()).add(o["page"])
        replay = {f for f, pgs in per.items() if len(pgs) >= _MARK_REPLAY_PAGES}
        pool = [o for o in anchored if round(o["fraction"], 2) not in replay]
        pools[seq] = pool
        nd = nd_map.get(seq) or ""
        if len(pool) == 1 and (pool[0].get("chars") or 0) >= _ORPHAN_CHARS:
            # 唯一非 replay 且非孤儿的 TeX BDC 锚点直接可信（数学密集块免受文本覆盖稀释误杀）
            good = pool
        elif nd and not dead:
            good = []
            for o in pool:
                m = _norm_chars(o["text"])
                cov, start, _e, _b = _sm_cov(m, 0, len(m), nd)
                if cov >= _MARK_COV and start <= _MARK_HEAD_LEAD and _head_ok(m, nd):
                    good.append(o)
        else:
            good = pool
        if good:
            trusted[seq] = good[-1]

    suspects = [
        seq
        for seq in marks
        if seq not in trusted or trusted[seq]["chars"] < _ORPHAN_CHARS
    ]
    gidx = (
        _gram_index(stream)
        if not dead and (suspects or n_needles > len(trusted))
        else None
    )
    if gidx is not None:
        for seq in suspects:
            nd = nd_map.get(seq) or ""
            if len(nd) >= _ORPHAN_MIN_ND:
                occ = trusted.get(seq) or (pools.get(seq) or marks[seq])[-1]
                lo = next(
                    (b[0] for b in bounds if b[1] >= occ["page"] - _ORPHAN_PAGES),
                    0,
                )
                hi = next(
                    (b[0] for b in bounds if b[1] > occ["page"] + _ORPHAN_PAGES),
                    len(stream),
                )
                p, _cov, _e = _match_bounded(nd, stream, gidx, lo, hi)
                if p >= 0 and _head_ok(
                    stream[p : p + _MARK_HEAD_LEAD + _MARK_HEAD_N + _CITE_GAP],
                    nd,
                ):
                    pos = _pos_at(bounds, p)
                    if pos is not None:
                        trusted[seq] = {
                            "page": pos["page"],
                            "fraction": pos["fraction"],
                            "x": pos["x"],
                            "chars": occ["chars"],
                            "text": occ.get("text", ""),
                        }
                        continue
            # 实标兜底：snap 失败且末锚定标裹足量字形时按位兜底
            if seq not in trusted:
                anch = pools.get(seq, [])
                if anch:
                    last = anch[-1]
                    n_ch = last.get("chars") or 0
                    if (
                        n_ch >= _MARK_FALLBACK_CHARS
                        and (
                            not nd
                            or _text_cov(last.get("text") or "", nd) >= _MARK_FB_COV
                        )
                    ) or (
                        n_ch >= _MARK_FB_CHARS_LO
                        and last["fraction"] < _MARK_FB_MAXFRAC
                    ):
                        trusted[seq] = {
                            "page": last["page"],
                            "fraction": last["fraction"],
                            "x": last.get("x"),
                            "chars": last["chars"],
                            "text": last.get("text", ""),
                        }
    if out_pools is not None:
        out_pools.update(pools)
    return trusted, gidx


def _ph_counts(chunks: list[dict[str, Any]], side: str) -> dict[int, int]:
    """统计每个分块对应侧源码中的占位符数量（用于数学密集块窗口放宽）。"""
    out: dict[int, int] = {}
    for c in chunks:
        seq = c.get("seq")
        if not isinstance(seq, int):
            continue
        txt = c.get(side) or ""
        if txt:
            out[seq] = len(PH_RX.findall(txt))
    return out


def _float_seqs(chunks: list[dict[str, Any]]) -> set[int]:
    """识别浮动体/短块（``caption``/``table_text``），供 ±3 页搜索与消歧。"""
    return {
        c["seq"]
        for c in chunks
        if isinstance(c.get("seq"), int)
        and str(c.get("kind") or "") in ("caption", "table_text")
    }


def _trusted_span(
    occ: dict[str, Any],
    bounds: list[tuple[int, int, float, float, float]],
) -> tuple[int, int]:
    """提取可信标记在归一流中的 ``(lo, hi)`` 区间，优先使用几何回填 ``stream_span``。"""
    sp = occ.get("stream_span")
    if (
        isinstance(sp, tuple)
        and len(sp) == 2  # noqa: PLR2004 -- stream_span 为 (lo, hi) 二元组
        and isinstance(sp[0], int)
        and isinstance(sp[1], int)
        and sp[1] >= sp[0]
    ):
        return sp[0], sp[1]
    o0 = _offset_at(bounds, occ["page"], occ["fraction"], occ.get("x"))
    txt = occ.get("text")
    ln = (
        len(_norm_chars(txt))
        if isinstance(txt, str) and txt
        else int(occ.get("chars") or 0)
    )
    return o0, o0 + max(0, ln)


def _compute_alignment(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 单遍抽取→marks→匹配→seqpos+sentmap
    en_pdf: Path,
    zh_pdf: Path,
    chunks: list[dict[str, Any]],
    task_dir: Path | None = None,
    pairs: list[dict[str, Any]] | None = None,
    *,
    source_root: Path | None = None,
    with_sentmap: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """单次 PDF 遍历同时计算 ``(seqpos, sentmap)``。"""
    with _font_cache_ctx():
        if _char_stream is _DEFAULT_CHAR_STREAM:
            en_cs, zh_cs = _char_stream_pair(en_pdf, zh_pdf, collect_marks=True)
        else:
            en_cs = _char_stream(en_pdf, collect_marks=True)
            zh_cs = _char_stream(zh_pdf, collect_marks=True)

    en_stream, en_bounds, en_marks, en_geom = (
        en_cs.text,
        en_cs.bounds,
        en_cs.marks,
        en_cs.geom,
    )
    zh_stream, zh_bounds, zh_marks, zh_geom = (
        zh_cs.text,
        zh_cs.bounds,
        zh_cs.marks,
        zh_cs.geom,
    )

    en_marks = {
        s: occs for s, occs in en_marks.items() if any(o.get("chars") for o in occs)
    }
    zh_marks = {
        s: occs for s, occs in zh_marks.items() if any(o.get("chars") for o in occs)
    }

    doc_root = source_root if source_root is not None else task_dir
    order = _doc_order(doc_root, chunks) if doc_root is not None else {}
    en_needles = _needles(chunks, "en")
    zh_needles = _needles(chunks, "zh")
    if order:
        big = 1 << 30
        en_needles.sort(key=lambda sn: order.get(sn[0], big + sn[0]))
        zh_needles.sort(key=lambda sn: order.get(sn[0], big + sn[0]))

    zh_nd = dict(zh_needles)
    en_nd = dict(en_needles)
    en_ph = _ph_counts(chunks, "en")
    zh_ph = _ph_counts(chunks, "zh")
    fl_seqs = _float_seqs(chunks)

    zh_cjk = sum(1 for ch in zh_stream if is_cjk_cp(ord(ch)))
    zh_starved = zh_cjk < max(100, len(zh_stream) // 20)
    zh_nd_len = sum(len(nd) for _s, nd in zh_needles)
    zh_nd_cjk = sum(1 for _s, nd in zh_needles for ch in nd if is_cjk_cp(ord(ch)))
    zh_dead = zh_starved and zh_nd_cjk > max(100, zh_nd_len // 4)

    zh_pools: dict[int, list[dict[str, Any]]] = {}
    trusted, zh_gidx = _mark_trusted(
        zh_marks,
        zh_nd,
        zh_stream,
        zh_bounds,
        dead=zh_dead,
        n_needles=len(zh_needles),
        out_pools=zh_pools,
    )
    en_pools: dict[int, list[dict[str, Any]]] = {}
    en_trusted, en_gidx = _mark_trusted(
        en_marks,
        en_nd,
        en_stream,
        en_bounds,
        n_needles=len(en_needles),
        out_pools=en_pools,
    )

    if en_marks or zh_marks:
        dead_seqs = {
            s for s, _nd in en_needles if s not in en_marks and s not in zh_marks
        }
    else:
        dead_seqs = set()

    chunks_by_seq = {c.get("seq"): c for c in chunks if isinstance(c.get("seq"), int)}
    zh_off_known = {
        seq: _offset_at(zh_bounds, occ["page"], occ["fraction"], occ["x"])
        for seq, occ in trusted.items()
    }
    zh_unmarked = [
        (seq, nd)
        for seq, nd in zh_needles
        if seq not in trusted and not _nd_unmatchable(nd, starved=zh_starved)
    ]
    zh_matched = (
        _match_side(
            zh_unmarked,
            zh_stream,
            lo_known=zh_off_known,
            order=order,
            gidx=zh_gidx,
            ph_counts=zh_ph,
            bounds=zh_bounds,
            float_seqs=fl_seqs,
        )
        if zh_unmarked and not zh_dead
        else {}
    )

    en_off_known = {
        seq: _offset_at(en_bounds, occ["page"], occ["fraction"], occ["x"])
        for seq, occ in en_trusted.items()
    }
    scale = len(en_stream) / max(1, len(zh_stream))
    en_prior = {seq: int(off * scale) for seq, off in zh_off_known.items()}
    for seq, (off, _end) in zh_matched.items():
        en_prior[seq] = int(off * scale)
    en_unmarked = [(seq, nd) for seq, nd in en_needles if seq not in en_trusted]
    en_matched = (
        _match_side(
            en_unmarked,
            en_stream,
            en_prior,
            lo_known=en_off_known or None,
            order=order,
            gidx=en_gidx,
            ph_counts=en_ph,
            bounds=en_bounds,
            float_seqs=fl_seqs,
        )
        if en_unmarked
        else {}
    )

    if dead_seqs:
        zh_spans = [(s, *_trusted_span(occ, zh_bounds)) for s, occ in trusted.items()]
        en_spans = [
            (s, *_trusted_span(occ, en_bounds)) for s, occ in en_trusted.items()
        ]
        zh_matched = {
            s: se
            for s, se in zh_matched.items()
            if s not in dead_seqs
            or not any(s2 != s and a <= se[0] < b for s2, a, b in zh_spans)
        }
        en_matched = {
            s: se
            for s, se in en_matched.items()
            if s not in dead_seqs
            or not any(s2 != s and a <= se[0] < b for s2, a, b in en_spans)
        }

    out: dict[str, Any] = {}
    for seq in sorted(
        set(en_matched) | set(en_trusted) | set(trusted) | set(zh_matched)
    ):
        c = chunks_by_seq.get(seq) or {}
        if not c.get("en") and not c.get("zh"):
            continue
        if seq in en_trusted:
            m = en_trusted[seq]
            o_pos = {"page": m["page"], "fraction": m["fraction"]}
            if m.get("x") is not None:
                o_pos["x"] = m["x"]
            ext = _row_extent(en_bounds, m["page"], m["fraction"], m.get("x"))
            if ext is not None:
                o_pos["x1"] = ext[1]
        elif seq in en_matched:
            o_pos = _pos_at(en_bounds, en_matched[seq][0])
        else:
            o_pos = None
        if seq in trusted:
            m = trusted[seq]
            t_pos = {"page": m["page"], "fraction": m["fraction"]}
            if m.get("x") is not None:
                t_pos["x"] = m["x"]
            ext = _row_extent(zh_bounds, m["page"], m["fraction"], m.get("x"))
            if ext is not None:
                t_pos["x1"] = ext[1]
        elif seq in zh_matched:
            t_pos = _pos_at(zh_bounds, zh_matched[seq][0])
        elif zh_dead and o_pos:
            t_pos = _interp_t(pairs, o_pos)
        else:
            t_pos = None
        entry: dict[str, Any] = {}
        if o_pos is not None:
            entry["o"] = o_pos
        if t_pos is not None:
            entry["t"] = t_pos
        if entry:
            out[str(seq)] = entry

    def _keep_near_anchor_occs(
        pool: list[dict[str, Any]], t_page: int
    ) -> list[dict[str, Any]]:
        """保留与 ``t_page`` 邻近的跨页簇（断层 > 2 页视作 TOC/LOF 前序重放）。"""
        ordered = sorted(pool, key=lambda o: int(o.get("page") or 0))
        if t_page <= 0:
            return ordered
        kept: list[dict[str, Any]] = []
        anchor_hi = t_page
        for occ in reversed(ordered):
            op = int(occ.get("page") or 0)
            if op <= t_page and anchor_hi - op > 2:  # noqa: PLR2004 -- 断层超过 2 页视作 TOC/LOF 前序重放
                break
            kept.append(occ)
            anchor_hi = min(anchor_hi, op)
        return kept

    def _collect_exact_ivs(
        trusted_map: dict[int, dict[str, Any]],
        pools_map: dict[int, list[dict[str, Any]]],
    ) -> dict[int, list[tuple[int, int]]]:
        """汇总可信 ``seq`` 经 replay/TOC 剔除后的连续 ``/TLXC`` 流区间。"""
        out_ivs: dict[int, list[tuple[int, int]]] = {}
        for s, t_occ in trusted_map.items():
            pool = pools_map.get(s, [])
            if not pool:
                continue
            kept = _keep_near_anchor_occs(pool, int(t_occ.get("page") or 0))
            raw: list[tuple[int, int]] = []
            for occ in kept:
                sps = occ.get("stream_spans")
                if isinstance(sps, list):
                    raw.extend((a, b) for a, b in sps if b > a)
                elif isinstance(occ.get("stream_span"), tuple):
                    a, b = occ["stream_span"]
                    if b > a:
                        raw.append((a, b))
            if not raw:
                continue
            out_ivs[s] = merge_intervals(raw)
        return out_ivs

    sentmap: dict[str, Any] | None = None
    if with_sentmap and (en_geom is not None or zh_geom is not None):
        en_exact_ivs = _collect_exact_ivs(en_trusted, en_pools)
        zh_exact_ivs = _collect_exact_ivs(trusted, zh_pools)
        # 仅纳入有真实连续 /TLXC 流区间的可信标记，避免空文本回退坐标在表格头聚簇重叠
        en_all_spans = {
            **{s: (ivs[0][0], ivs[-1][1]) for s, ivs in en_exact_ivs.items()},
            **en_matched,
        }
        zh_all_spans = {
            **{s: (ivs[0][0], ivs[-1][1]) for s, ivs in zh_exact_ivs.items()},
            **zh_matched,
        }
        sentmap = build_sentmap(
            chunks,
            en_stream,
            en_geom,
            en_all_spans,
            zh_stream,
            zh_geom,
            zh_all_spans,
            en_trusted_seqs=set(en_exact_ivs),
            zh_trusted_seqs=set(zh_exact_ivs),
            en_exact_ivs=en_exact_ivs,
            zh_exact_ivs=zh_exact_ivs,
        )
    return out, sentmap


def compute_seqpos(  # noqa: PLR0913 -- 对外保持简洁签名
    en_pdf: Path,
    zh_pdf: Path,
    chunks: list[dict[str, Any]],
    task_dir: Path | None = None,
    pairs: list[dict[str, Any]] | None = None,
    *,
    source_root: Path | None = None,
) -> dict[str, Any]:
    """两侧位置合成 → ``{"seq": {"o"?: Pos, "t"?: Pos}}``（seq 字符串键）。"""
    seqpos, _sentmap = _compute_alignment(
        en_pdf,
        zh_pdf,
        chunks,
        task_dir=task_dir,
        pairs=pairs,
        source_root=source_root,
        with_sentmap=False,
    )
    return seqpos


def _sha256_file(path: Path) -> str:
    """流式计算文件 sha256 十六进制摘要；不可读返回空串。"""
    try:
        return sha256_file(path)
    except OSError:
        return ""


def _load_dual_dict(
    dual_path: Path, dual: dict[str, Any] | None
) -> dict[str, Any] | None:
    if dual is not None:
        return dual
    try:
        loaded = json.loads(dual_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def read_sentmap_state(path: Path) -> tuple[str | None, bool]:
    """单次读字节计算 ``sentmap.json`` 的 ``(sha256, is_v2)``，消除重复读盘与 TOCTOU。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return None, False
    sha = hashlib.sha256(raw).hexdigest()
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return sha, False
    return sha, isinstance(doc, dict) and doc.get("v") == GEOMAP_VERSION


def _read_align_cache(
    cache_path: Path,
    sentmap_path: Path,
    fingerprint: dict[str, Any],
    *,
    verify_sentmap_sha: bool = True,
) -> BuildAlignResult | None:
    try:
        if not cache_path.is_file():
            return None
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(cached, dict)
        or cached.get("fingerprint") != fingerprint
        or not isinstance(cached.get("seqpos"), dict)
    ):
        return None
    sm_sha = cached.get("sentmap_sha256")
    if not (isinstance(sm_sha, str) and sm_sha):
        return BuildAlignResult(seqpos=cached["seqpos"])
    # 校验 sentmap.json 实体文件存在；热路径跳过全量摘要重算，/sentmap 与懒算路径保持单次读校验
    if verify_sentmap_sha:
        cur_sha, is_v2 = read_sentmap_state(sentmap_path)
        valid = cur_sha == sm_sha and is_v2
    else:
        valid = sentmap_path.is_file()
    if not valid:
        return None
    return BuildAlignResult(
        seqpos=cached["seqpos"],
        sentmap_sha256=sm_sha,
        sentmap_path=sentmap_path,
    )


def read_align_cache_fast(  # noqa: PLR0913 -- 与 align_for_build 保持一致的显式路径与指纹参数
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    dual: dict[str, Any] | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> BuildAlignResult | None:
    """仅校验指纹与 ``sentmap.json`` 存在性，跳过对位计算与全量 ``sentmap`` 摘要流式校验。"""
    if not (cache_path.is_file() and en_pdf.is_file() and zh_pdf.is_file()):
        return None
    loaded_dual = _load_dual_dict(dual_path, dual)
    chunks = loaded_dual.get("chunks") if loaded_dual is not None else None
    if loaded_dual is None or not isinstance(chunks, list) or not chunks:
        return None
    fingerprint = _build_fingerprint(
        en_pdf, zh_pdf, dual_path, loaded_dual=loaded_dual, known_shas=known_shas
    )
    if not (
        fingerprint["en_sha256"]
        and fingerprint["zh_sha256"]
        and fingerprint["dual_sha256"]
    ):
        return None
    return _read_align_cache(
        cache_path,
        cache_path.with_name(_SENTMAP),
        fingerprint,
        verify_sentmap_sha=False,
    )


def _build_fingerprint(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    *,
    loaded_dual: dict[str, Any] | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> dict[str, Any]:
    """构造 ``seqpos.json`` 缓存指纹；``known_shas`` 非空时跳过重复磁盘哈希。"""
    k_en, k_zh, k_dual = known_shas if known_shas is not None else (None, None, None)
    en_sha = k_en if isinstance(k_en, str) and k_en else _sha256_file(en_pdf)
    zh_sha = k_zh if isinstance(k_zh, str) and k_zh else _sha256_file(zh_pdf)
    if isinstance(k_dual, str) and k_dual:
        dual_sha = k_dual
    elif dual_path.is_file():
        dual_sha = _sha256_file(dual_path)
    elif loaded_dual is not None:
        dual_sha = hashlib.sha256(
            json.dumps(loaded_dual, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
    else:
        dual_sha = ""
    return {
        "v": SEQPOS_CACHE_VERSION,
        "en_sha256": en_sha,
        "zh_sha256": zh_sha,
        "dual_sha256": dual_sha,
        # 安装 pymupdf 后必须重算以补齐句级坐标
        "geometry": importlib.util.find_spec("pymupdf") is not None,
    }


def sentmap_absent_in_fresh_cache(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> bool:
    """``seqpos.json`` 指纹匹配且明确无 ``sentmap_sha256``（如原生 ``tlxs.*`` 构建）时返回 ``True``。"""
    try:
        if not cache_path.is_file():
            return False
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(cached, dict) or not isinstance(cached.get("seqpos"), dict):
        return False
    if cached.get("sentmap_sha256") or cached.get("sentmap_skipped") != "native_tlxs":
        return False
    fp = _build_fingerprint(en_pdf, zh_pdf, dual_path, known_shas=known_shas)
    if not (fp["en_sha256"] and fp["zh_sha256"] and fp["dual_sha256"]):
        return False
    return cached.get("fingerprint") == fp


def _write_align_cache(  # noqa: PLR0913 -- 双产物落盘参数显式传入
    cache_path: Path,
    sentmap_path: Path,
    fingerprint: dict[str, Any],
    seqpos: dict[str, Any],
    sentmap: dict[str, Any] | None,
    *,
    native_skipped: bool,
) -> BuildAlignResult:
    sentmap_sha: str | None = None
    out_sm_path: Path | None = None
    if sentmap is not None:
        try:
            atomic_json(sentmap_path, sentmap, compact=True)
            sha = _sha256_file(sentmap_path)
            if sha:
                sentmap_sha = sha
                out_sm_path = sentmap_path
        except OSError as exc:
            log.debug("sentmap: cache write failed: %s", exc)
    else:
        with contextlib.suppress(OSError):
            sentmap_path.unlink(missing_ok=True)

    cache_payload: dict[str, Any] = {
        "v": SEQPOS_CACHE_VERSION,
        "fingerprint": fingerprint,
        "seqpos": seqpos,
    }
    if sentmap_sha:
        cache_payload["sentmap_sha256"] = sentmap_sha
    elif native_skipped:
        cache_payload["sentmap_skipped"] = "native_tlxs"
    try:
        atomic_json(cache_path, cache_payload, compact=True)
    except OSError as exc:
        log.debug("seqpos: cache write failed: %s", exc)
    return BuildAlignResult(
        seqpos=seqpos,
        sentmap_sha256=sentmap_sha,
        sentmap_path=out_sm_path,
    )


def _promote_sentmap_v2(
    sentmap: dict[str, Any] | None, fingerprint: dict[str, Any]
) -> dict[str, Any] | None:
    if sentmap is None or sentmap.get("v") == GEOMAP_VERSION:
        return sentmap
    beads = sentmap.get("beads") if isinstance(sentmap.get("beads"), list) else []
    return {
        "v": GEOMAP_VERSION,
        "pdf_sha": {
            "en": str(fingerprint["en_sha256"]),
            "zh": str(fingerprint["zh_sha256"]),
        },
        "dual_sha": str(fingerprint["dual_sha256"]),
        "sents": beads,
        "maths": [],
    }


def align_for_build(  # noqa: PLR0913 -- 指纹校验与双产物落盘参数显式传入
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    dual: dict[str, Any] | None = None,
    source_root: Path | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
    math_entries: Sequence[tuple[int, int, str, int, str]] | None = None,
    sent_groups_by_seq: Mapping[int, Sequence[Sequence[int]]] | None = None,
    en_atoms_override: Mapping[int, Sequence[tuple[int, int, int]]] | None = None,
) -> BuildAlignResult | None:
    """懒算并缓存 ``seqpos.json`` 与 ``sentmap.json`` ``v=2``（``.pos`` 覆盖率优先门控）。"""
    loaded_dual = _load_dual_dict(dual_path, dual)
    chunks = loaded_dual.get("chunks") if loaded_dual is not None else None
    if (
        loaded_dual is None
        or not isinstance(chunks, list)
        or not chunks
        or not en_pdf.is_file()
        or not zh_pdf.is_file()
    ):
        return None
    fingerprint = _build_fingerprint(
        en_pdf, zh_pdf, dual_path, loaded_dual=loaded_dual, known_shas=known_shas
    )
    sentmap_path = cache_path.with_name(_SENTMAP)
    if (hit := _read_align_cache(cache_path, sentmap_path, fingerprint)) is not None:
        return hit
    al = loaded_dual.get("alignment")
    pairs = al.get("pairs") if isinstance(al, dict) else None
    en_pos = en_pdf.with_suffix(".pos")
    zh_pos = zh_pdf.with_suffix(".pos")
    native_skipped = False
    try:
        paired = (
            load_paired_pos(
                en_pdf,
                zh_pdf,
                en_pos,
                zh_pos,
                cache_path.with_name(geomap_meta_name()),
                math_entries=math_entries,
                sent_groups_by_seq=sent_groups_by_seq,
                en_atoms_override=en_atoms_override,
            )
            if en_pos.is_file() or zh_pos.is_file()
            else PairedPos()
        )
        if pos_covers_chunks(paired.en_sents, paired.zh_sents, chunks):
            seqpos = seqpos_from_pos(paired.en_sents, paired.zh_sents, chunks)
            sentmap: dict[str, Any] | None = assemble_geomap_v2(
                paired,
                en_sha=str(fingerprint["en_sha256"]),
                zh_sha=str(fingerprint["zh_sha256"]),
                dual_sha=str(fingerprint["dual_sha256"]),
                chunks=chunks,
            )
        else:
            en_dests = _read_pdf_tlxs(en_pdf)
            zh_dests = _read_pdf_tlxs(zh_pdf) if en_dests else {}
            if _native_tlxs_covered(en_dests, zh_dests, chunks):
                seqpos = _seqpos_from_tlxs(en_dests, zh_dests, chunks)
                sentmap = None
                native_skipped = not paired.has_samples
            else:
                seqpos, sentmap = _compute_alignment(
                    en_pdf,
                    zh_pdf,
                    chunks,
                    source_root=source_root,
                    pairs=pairs,
                    with_sentmap=True,
                )
            if paired.has_samples:
                sentmap = assemble_geomap_v2(
                    paired,
                    en_sha=str(fingerprint["en_sha256"]),
                    zh_sha=str(fingerprint["zh_sha256"]),
                    dual_sha=str(fingerprint["dual_sha256"]),
                    base_sentmap=sentmap,
                    chunks=chunks,
                )
        sentmap = _promote_sentmap_v2(sentmap, fingerprint)
    except Exception as exc:  # noqa: BLE001 -- 对位失败降级不炸 reader
        log.warning("seqpos: compute failed for %s: %s", cache_path.parent.name, exc)
        return None
    return _write_align_cache(
        cache_path,
        sentmap_path,
        fingerprint,
        seqpos,
        sentmap,
        native_skipped=native_skipped,
    )
