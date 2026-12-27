"""seqpos.sentmap — 零 LLM 三阶段句级双语对位与连续密铺编排器。

架构三阶段（各阶段实现拆分至独立内聚叶模块）：
- Stage 1 / Stage 2（``sent_split.py``）：``split_en_source`` / ``split_zh_source``
  LaTeX 感知分句 + ``align_chunk_sentences`` 单调 DP 句级对位与枚举子句后切分；
- Stage 3（``bead_snap.py``）：锚点定位、浮动表/图/算法空洞切分与 ``LineGeom``
  连续密铺吸附（``_tile_chunk_beads``）；
- 本模块负责块级区间精修（``_refine_chunk_span`` / ``_refine_and_holes``）与总装配
  入口（``build_sentmap``），并对外稳定导出公共 API。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from texlate.compile.align.bead_snap import (
    _TRAIL_PH_RX,
    _find_anchor_pos,
    _merge_intervals,
    _tile_chunk_beads,
)
from texlate.compile.align.sent_split import (
    _maybe_subsplit_enum,
    align_chunk_sentences,
    split_en_source,
    split_zh_source,
)
from texlate.compile.align.stream import _norm_chars, _tex_strip
from texlate.core.nets import PH_RX

if TYPE_CHECKING:
    from texlate.compile.align.stream import CharStreamGeom

#: 输出 JSON 契约版本
SENTMAP_VERSION = 1

#: exact_ivs 合理性包络：欠覆盖/过覆盖回退精修阈值
_IV_MIN_COV_RATIO = 0.72
_IV_MIN_ND_LEN = 20
_IV_OVER_MULT = 1.6
_IV_OVER_PAD = 80
_IV_OVER_MIN = 160


def _refine_chunk_span(  # noqa: C901, PLR0912, PLR0913, PLR0917 -- 显式流区间与边界约束参数
    stream: str,
    nd_full: str,
    raw_lo: int,
    raw_hi: int,
    min_bound: int,
    max_bound: int,
    *,
    kind: str = "para",
    raw_src: str = "",
    trusted_mark: bool = False,
) -> tuple[int, int]:
    """用首尾锚精修单块在归一流中的 ``[chunk_lo, chunk_hi)``，不越过邻块边界。"""
    s_lo = max(0, min_bound, raw_lo)
    s_hi = min(len(stream), max_bound, max(raw_hi, s_lo))
    if not nd_full or s_hi <= s_lo:
        return s_lo, s_hi

    ph_pad = len(PH_RX.findall(raw_src)) * 16 if raw_src else 0
    is_short_block = kind in ("caption", "section_title")
    cap_len = max(2 * len(nd_full) + ph_pad + 64, 120) if is_short_block else 0
    if is_short_block:
        max_bound = min(max_bound, s_lo + cap_len)
        s_hi = min(s_hi, max_bound)

    exact = stream.find(nd_full, s_lo, s_hi)
    if exact >= 0:
        new_lo, new_hi = exact, exact + len(nd_full)
    else:
        head = nd_full[: min(24, len(nd_full))]
        tail = nd_full[-min(24, len(nd_full)) :]
        h_hit = _find_anchor_pos(
            stream, head, s_lo, min(s_hi, s_lo + len(nd_full) * 2 + 120)
        )
        new_lo = h_hit[0] if h_hit is not None else s_lo
        t_hit: tuple[int, int] | None = None
        # 当区间远大于源长（如失控的 /TLXC 吞入参考文献/表格），优先在期望尾区前向搜真尾锚
        if s_hi - new_lo > len(nd_full) * 2 + ph_pad + 120:
            fwd_lo = min(s_hi, new_lo + max(0, len(nd_full) - len(tail) - 120))
            fwd_hi = min(s_hi, new_lo + len(nd_full) * 2 + ph_pad + 512)
            if fwd_hi > fwd_lo:
                t_hit = _find_anchor_pos(stream, tail, fwd_lo, fwd_hi)
            if t_hit is None and fwd_lo > new_lo:
                t_hit = _find_anchor_pos(stream, tail, new_lo, min(s_hi, fwd_hi))
        if t_hit is None:
            t_lo = max(new_lo, s_hi - len(nd_full) * 2 - 120)
            t_hit = _find_anchor_pos(stream, tail, t_lo, s_hi, from_end=True)
        # 跨页/截断 BDC 标记可能止步于首页底，原区间内找不到尾锚时向后适度扩搜
        if t_hit is None and max_bound > s_hi:
            ext_hi = min(len(stream), max_bound, new_lo + len(nd_full) * 3 + 512)
            if ext_hi > s_hi:
                ext_lo = max(new_lo, s_hi - len(tail))
                t_hit = _find_anchor_pos(stream, tail, ext_lo, ext_hi)
        new_hi = t_hit[1] if t_hit is not None else s_hi

    # 若来源含尾随占位符或为洁净不重叠的可信 /TLXC 标记，勿因剥离尾数学/引用而回缩截断
    has_trail_ph = bool(_TRAIL_PH_RX.search(raw_src)) if raw_src else False
    if raw_hi <= max_bound and new_hi < raw_hi:
        gap = raw_hi - new_hi
        if (trusted_mark and (has_trail_ph or gap <= max(ph_pad + 48, 64))) or (
            has_trail_ph and gap <= max(ph_pad + 32, 48)
        ):
            new_hi = raw_hi

    if is_short_block and new_hi - new_lo > cap_len:
        new_hi = new_lo + cap_len
    if new_hi <= new_lo:
        return s_lo, s_hi
    return new_lo, new_hi


def _next_non_float_bound(
    ordered_seqs: list[int],
    idx: int,
    raw_spans: dict[int, tuple[int, int]],
    float_seqs: set[int],
    default_hi: int,
) -> int:
    """取 ``ordered_seqs[idx]`` 之后首个非浮动邻块的 ``raw_lo`` 作扩搜上界。"""
    rlo, rhi = raw_spans[ordered_seqs[idx]]
    for next_seq in ordered_seqs[idx + 1 :]:
        if next_seq in float_seqs:
            continue
        nlo, _nhi = raw_spans[next_seq]
        if nlo > rlo and nlo >= rhi:
            return nlo
    return default_hi


def _refine_and_holes(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 显式可选 trusted_seqs 与 exact_ivs 参数
    side: str,
    chunks_by_seq: dict[int, dict[str, Any]],
    raw_spans: dict[int, tuple[int, int]],
    stream: str,
    float_seqs: set[int] | None = None,
    *,
    trusted_seqs: set[int] | None = None,
    exact_ivs: dict[int, list[tuple[int, int]]] | None = None,
) -> tuple[dict[int, tuple[int, int]], dict[int, list[tuple[int, int]]]]:
    """精修单侧全部已匹配块区间，并计算各块内嵌或交叠的浮动体/脚注空洞。"""
    if not raw_spans:
        return {}, {}
    f_seqs = float_seqs or set()
    t_seqs = trusted_seqs or set()
    ex_ivs = exact_ivs or {}
    ordered_seqs = sorted(raw_spans, key=lambda s: (raw_spans[s][0], raw_spans[s][1]))
    refined: dict[int, tuple[int, int]] = {}
    holes_by_seq: dict[int, list[tuple[int, int]]] = {}
    trusted_exact_seqs: set[int] = set()
    for idx, seq in enumerate(ordered_seqs):
        chunk = chunks_by_seq.get(seq) or {}
        txt = str(chunk.get(side) or "")
        kind = str(chunk.get("kind") or "para")
        nd_full = _norm_chars(_tex_strip(txt))
        ivs = ex_ivs.get(seq)
        if ivs:
            iv_lo, iv_hi = ivs[0][0], ivs[-1][1]
            iv_total = sum(b - a for a, b in ivs)
            ph_pad = len(PH_RX.findall(txt)) * 16 if txt else 0
            under = (
                len(nd_full) >= _IV_MIN_ND_LEN
                and iv_total < len(nd_full) * _IV_MIN_COV_RATIO
            )
            over = iv_total > max(
                len(nd_full) * _IV_OVER_MULT + ph_pad + _IV_OVER_PAD, _IV_OVER_MIN
            )
            if not under and not over:
                # 合理包络内的 /TLXC 精确区间：首尾直取，缝隙直作排除洞
                refined[seq] = (iv_lo, iv_hi)
                trusted_exact_seqs.add(seq)
                gaps = [
                    (ivs[i][1], ivs[i + 1][0])
                    for i in range(len(ivs) - 1)
                    if ivs[i + 1][0] > ivs[i][1]
                ]
                if gaps:
                    holes_by_seq[seq] = gaps
                continue
            if under:
                # 欠覆盖（如邻块错误 /TLXC 抢占行）：在前后适度扩窗并用首尾锚精修
                exp_lo = max(0, iv_hi - len(nd_full) * 2 - ph_pad - 160)
                exp_hi = min(len(stream), iv_lo + len(nd_full) * 2 + ph_pad + 160)
                fb_lo, fb_hi = _refine_chunk_span(
                    stream,
                    nd_full,
                    exp_lo,
                    exp_hi,
                    exp_lo,
                    exp_hi,
                    kind=kind,
                    raw_src=txt,
                    trusted_mark=False,
                )
                if fb_hi - fb_lo > iv_total and fb_hi - fb_lo <= max(
                    len(nd_full) * 2 + ph_pad + 200, 260
                ):
                    refined[seq] = (fb_lo, fb_hi)
                else:
                    refined[seq] = (iv_lo, iv_hi)
                continue
            # 过覆盖（如跨页未闭合 /TLXC 吞入表格/图表/参考文献）：在 [iv_lo, iv_hi] 内收紧真首尾
            new_lo, new_hi = _refine_chunk_span(
                stream,
                nd_full,
                iv_lo,
                iv_hi,
                iv_lo,
                iv_hi,
                kind=kind,
                raw_src=txt,
                trusted_mark=False,
            )
            refined[seq] = (new_lo, new_hi)
            in_gaps = [
                (max(new_lo, ivs[i][1]), min(new_hi, ivs[i + 1][0]))
                for i in range(len(ivs) - 1)
                if ivs[i + 1][0] > ivs[i][1]
                and ivs[i + 1][0] > new_lo
                and ivs[i][1] < new_hi
            ]
            if in_gaps:
                holes_by_seq[seq] = in_gaps
            continue
        rlo, rhi = raw_spans[seq]
        # 既防止尾锚缺失吞入后续正文块，又保留跨页正文块越过浮动体续接的能力
        max_bound = _next_non_float_bound(
            ordered_seqs, idx, raw_spans, f_seqs, len(stream)
        )
        refined[seq] = _refine_chunk_span(
            stream,
            nd_full,
            rlo,
            rhi,
            0,
            max_bound,
            kind=kind,
            raw_src=txt,
            trusted_mark=(seq in t_seqs),
        )

    # 排除洞：扣除浮动体块的任意交叠区间（含平齐/部分重叠），以及其他更短且严格内嵌的块
    all_items = list(refined.items())
    for seq, (clo, chi) in all_items:
        if seq in trusted_exact_seqs:
            continue
        clen = chi - clo
        inner: list[tuple[int, int]] = list(holes_by_seq.get(seq, []))
        for o_seq, (olo, ohi) in all_items:
            if o_seq == seq or ohi <= olo or ohi <= clo or olo >= chi:
                continue
            olen = ohi - olo
            is_float_hole = o_seq in f_seqs and (seq not in f_seqs or olen < clen)
            is_enclosed_shorter = clo < olo and ohi < chi and olen < clen
            if is_float_hole or is_enclosed_shorter:
                inner.append((max(clo, olo), min(chi, ohi)))
        if inner:
            holes_by_seq[seq] = _merge_intervals(inner)
    return refined, holes_by_seq


def _next_chunk_starts(
    refined: dict[int, tuple[int, int]], float_seqs: set[int]
) -> dict[int, int]:
    """为每个已精修块计算后续首个非浮动邻块的起点（用于末句引用吸附上界）。"""
    ordered = sorted(refined, key=lambda s: (refined[s][0], refined[s][1]))
    out: dict[int, int] = {}
    for idx, seq in enumerate(ordered):
        clo = refined[seq][0]
        for nseq in ordered[idx + 1 :]:
            if nseq in float_seqs:
                continue
            nlo = refined[nseq][0]
            if nlo > clo:
                out[seq] = nlo
                break
    return out


def build_sentmap(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- 双侧流与区间显式传入保持纯函数
    chunks: list[dict[str, Any]],
    en_stream: str,
    en_geom: CharStreamGeom | None,
    en_spans: dict[int, tuple[int, int]],
    zh_stream: str,
    zh_geom: CharStreamGeom | None,
    zh_spans: dict[int, tuple[int, int]],
    *,
    en_trusted_seqs: set[int] | None = None,
    zh_trusted_seqs: set[int] | None = None,
    en_exact_ivs: dict[int, list[tuple[int, int]]] | None = None,
    zh_exact_ivs: dict[int, list[tuple[int, int]]] | None = None,
) -> dict[str, Any] | None:
    """生成紧凑 ``sentmap.json`` 载荷；空 ``chunks``（如 BabelDOC）或无几何返回 ``None``。"""
    if not chunks or (en_geom is None and zh_geom is None):
        return None

    chunks_by_seq = {c["seq"]: c for c in chunks if isinstance(c.get("seq"), int)}
    float_seqs = {
        seq
        for seq, c in chunks_by_seq.items()
        if str(c.get("kind") or "") in ("caption", "table_text")
    }
    en_ref, en_holes = (
        _refine_and_holes(
            "en",
            chunks_by_seq,
            en_spans,
            en_stream,
            float_seqs,
            trusted_seqs=en_trusted_seqs,
            exact_ivs=en_exact_ivs,
        )
        if en_geom is not None
        else ({}, {})
    )
    zh_ref, zh_holes = (
        _refine_and_holes(
            "zh",
            chunks_by_seq,
            zh_spans,
            zh_stream,
            float_seqs,
            trusted_seqs=zh_trusted_seqs,
            exact_ivs=zh_exact_ivs,
        )
        if zh_geom is not None
        else ({}, {})
    )
    en_next_lo = _next_chunk_starts(en_ref, float_seqs)
    zh_next_lo = _next_chunk_starts(zh_ref, float_seqs)

    beads: list[dict[str, Any]] = []
    for c in sorted(
        chunks, key=lambda x: int(x["seq"]) if isinstance(x.get("seq"), int) else -1
    ):
        seq = c.get("seq")
        if not isinstance(seq, int):
            continue
        kind = str(c.get("kind") or "para")
        en_txt = str(c.get("en") or "")
        zh_txt = str(c.get("zh") or "")
        if not en_txt and not zh_txt:
            continue

        e_sents = split_en_source(en_txt, kind) if en_txt else []
        z_sents = split_zh_source(zh_txt, kind) if zh_txt else []
        if e_sents and z_sents:
            aligned_idx = align_chunk_sentences(
                [en_txt[a:b] for a, b in e_sents],
                [zh_txt[a:b] for a, b in z_sents],
            )
            raw_beads: list[tuple[tuple[int, int], tuple[int, int]]] = []
            for (ei0, ei1), (zi0, zi1) in aligned_idx:
                e_sp = (e_sents[ei0][0], e_sents[ei1 - 1][1])
                z_sp = (z_sents[zi0][0], z_sents[zi1 - 1][1])
                sub = _maybe_subsplit_enum(en_txt, e_sp, zh_txt, z_sp)
                if sub is not None:
                    raw_beads.extend(sub)
                else:
                    raw_beads.append((e_sp, z_sp))
        elif e_sents:
            raw_beads = [(sp, (0, 0)) for sp in e_sents]
        elif z_sents:
            raw_beads = [((0, 0), sp) for sp in z_sents]
        else:
            continue

        e_spans = [b[0] for b in raw_beads]
        z_spans = [b[1] for b in raw_beads]

        if en_geom is not None and seq in en_ref and e_sents:
            elo, ehi = en_ref[seq]
            e_rects = _tile_chunk_beads(
                en_txt,
                e_spans,
                en_stream,
                en_geom,
                elo,
                ehi,
                en_holes.get(seq, []),
                next_chunk_lo=en_next_lo.get(seq),
            )
        else:
            e_rects = [[] for _ in raw_beads]

        if zh_geom is not None and seq in zh_ref and z_sents:
            zlo, zhi = zh_ref[seq]
            z_rects = _tile_chunk_beads(
                zh_txt,
                z_spans,
                zh_stream,
                zh_geom,
                zlo,
                zhi,
                zh_holes.get(seq, []),
                next_chunk_lo=zh_next_lo.get(seq),
            )
        else:
            z_rects = [[] for _ in raw_beads]

        for k in range(len(raw_beads)):
            er = e_rects[k]
            zr = z_rects[k]
            if not er and not zr:
                continue
            row: dict[str, Any] = {"s": seq, "e": er, "z": zr}
            if e_spans[k][1] > e_spans[k][0]:
                row["eo"] = [e_spans[k][0], e_spans[k][1]]
            if z_spans[k][1] > z_spans[k][0]:
                row["zo"] = [z_spans[k][0], z_spans[k][1]]
            beads.append(row)

    return {"v": SENTMAP_VERSION, "beads": beads}


__all__ = [
    "SENTMAP_VERSION",
    "align_chunk_sentences",
    "build_sentmap",
    "split_en_source",
    "split_zh_source",
]
