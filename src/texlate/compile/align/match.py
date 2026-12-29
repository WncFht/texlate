r"""Needle 与归一化字符流的三遍匹配（顺序骨架 / 夹逼补缺 / 全流兜底）。"""

from __future__ import annotations

import bisect
import re
from difflib import SequenceMatcher
from itertools import pairwise
from typing import TYPE_CHECKING

from texlate.compile.align.stream import _norm_chars
from texlate.core.text import is_cjk_cp

if TYPE_CHECKING:
    from collections.abc import Mapping

_COV_SHORT = 30
_COV_MID = 80
_GRAM = 6
_GRAM_FREQ = 240
_CAND_CAP = 48
_PASSC_COV = 0.9
# 限制 pass-A 单次前跳，避免误锚拖飞 cursor
_JUMP_CAP = 6000
_SKIP_PROBE_MIN = 300
_MARK_HEAD_LEAD = 12
_MARK_HEAD_N = 16
_MARK_HEAD_BLK = 6
_MARK_HEAD_SKIP = 4
_MARK_HEAD_COV = 0.6
_CITE_GAP = 20
_MATH_GAP = 48
_CJK_SHORT_EFF = 12
_FLOAT_PAGE_WIN = 3
_FLOAT_MIN_LEN = 4
_FLOAT_UNAMBIG_LEN = 6
_FLOAT_SHORT_MAX_CANDS = 2
_FLOAT_EXACT_DEDUP_LEN = 12
_FLOAT_OVERLAP_RATIO = 0.5
_GAP_WORD_RX = re.compile(r"[a-zA-Z]{3,}")
# 与前端阅读序栏判定同口径：col = x >= 0.45 ? 1 : 0
_COL_SPLIT_X = 0.45


def _cjk_count(s: str) -> int:
    """统计字符串中的 CJK 字符数（含扩 A）。"""
    return sum(1 for ch in s if is_cjk_cp(ord(ch)))


def _min_cov(ln: int, cjk_count: int = 0) -> float:
    """SM 覆盖率阈值——低于则判 miss 进补缺遍。

    短 needle 匹配太廉价会锚到无关位、拖死顺序光标；CJK 单字信息密度高，
    按 ``eff_ln = ln + 2 * cjk_count`` 计入有效长度，且 ``eff_ln >= 12``
    的短中文针放宽至 ``0.85``。
    """
    eff_ln = ln + 2 * cjk_count
    if cjk_count > 0 and _CJK_SHORT_EFF <= eff_ln < _COV_SHORT:
        return 0.85
    if eff_ln < _COV_SHORT:
        return 0.92
    if eff_ln < _COV_MID:
        return 0.7
    return 0.55


def _gram_index(stream: str) -> dict[str, list[int]]:
    """构建归一字符流的 6-gram 位置索引（_match_bounded 锚定用）。"""
    gidx: dict[str, list[int]] = {}
    for i in range(len(stream) - _GRAM + 1):
        gidx.setdefault(stream[i : i + _GRAM], []).append(i)
    return gidx


def _sm_cov(stream: str, lo: int, hi: int, needle: str) -> tuple[float, int, int, int]:
    if not needle:
        return 0.0, lo, lo, 0
    sm = SequenceMatcher(None, stream[lo:hi], needle, autojunk=False)
    blocks = sm.get_matching_blocks()
    cov = sum(b.size for b in blocks) / len(needle)
    # 桥接已剥占位符留下的短渲染件缝（引文数字/行内公式）
    cjk_n = _cjk_count(needle)
    cjk_dom = cjk_n > 0 and (
        cjk_n >= max(3, len(needle) // 3)
        or (len(needle) < _COV_SHORT and len(needle) + 2 * cjk_n >= _CJK_SHORT_EFF)
    )
    longest = cur = 0
    prev_a = prev_b = 0
    for b in blocks:
        if not b.size:
            continue
        gap = b.a - prev_a
        bridge = False
        if prev_a and b.b == prev_b and gap > 0:
            gap_txt = stream[lo + prev_a : lo + b.a]
            if (gap <= _CITE_GAP and not _GAP_WORD_RX.search(gap_txt)) or (
                cjk_dom
                and gap <= _MATH_GAP
                and not _GAP_WORD_RX.search(gap_txt)
                and _cjk_count(gap_txt) == 0
            ):
                bridge = True
        if bridge:
            cur += b.size
        else:
            cur = b.size
        longest = max(longest, cur)
        prev_a, prev_b = b.a + b.size, b.b + b.size
    first = blocks[0]
    pos = max(lo, lo + first.a - first.b) if first.size else lo
    real = [b for b in blocks if b.size]
    end = lo + real[-1].a + real[-1].size if real else lo
    return cov, pos, end, longest


def _text_cov(marked: str, needle: str) -> float:
    """标内文本归一化后对 needle 的 SM 覆盖率（mark 校验口径）。"""
    m = _norm_chars(marked)
    if not m or not needle:
        return 0.0
    return _sm_cov(m, 0, len(m), needle)[0]


def _head_ok(text: str, needle: str) -> bool:
    head = needle[:_MARK_HEAD_N]
    if not head:
        return False
    win = text[: _MARK_HEAD_LEAD + len(head) + _CITE_GAP]
    if not win:
        return False
    sm = SequenceMatcher(None, win, head, autojunk=False)
    bl = [b for b in sm.get_matching_blocks() if b.size]
    real = [b for b in bl if b.size >= min(_MARK_HEAD_BLK, len(head))]
    if not real or real[0].b > _MARK_HEAD_SKIP:
        return False
    return sum(b.size for b in bl) / len(head) >= _MARK_HEAD_COV


def _gram_candidates(
    needle: str,
    stream: str,
    gidx: dict[str, list[int]],
    lo: int,
    hi: int,
) -> set[int]:
    """基于 6-gram 倒排索引在 ``[lo, hi]`` 附近收集锚定候选起点（无命中退回 ``str.find``）。"""
    ln = len(needle)
    g = min(_GRAM, ln)
    cand: set[int] = set()
    if g >= _GRAM:
        grams = sorted(
            (len(gidx[needle[i : i + g]]), i)
            for i in range(0, ln - g + 1, 4)
            if 0 < len(gidx.get(needle[i : i + g], [])) <= _GRAM_FREQ
        )
        for _cnt, i in grams[:8]:
            for p in gidx[needle[i : i + g]]:
                s0 = p - i
                if lo - 40 <= s0 <= hi + 40:
                    cand.add(s0)
    if not cand:
        start = max(0, lo)
        while len(cand) < _CAND_CAP:
            j = stream.find(needle, start, hi + ln)
            if j < 0:
                break
            cand.add(j)
            start = j + 1
    return cand


def _match_bounded(  # noqa: C901, PLR0913 -- gram 锚定 + 兜底 + 打分是同一段语义阶梯
    needle: str,
    stream: str,
    gidx: dict[str, list[int]],
    lo: int,
    hi: int,
    *,
    ph_count: int = 0,
) -> tuple[int, float, int]:
    """[lo,hi] 界内 gram 锚定 + SM 打分 → (pos, cov, end)；无候选或低分 → (-1,·)。"""
    ln = len(needle)
    cjk_n = _cjk_count(needle)
    eff_ln = ln + 2 * cjk_n
    allow_cjk_sm = cjk_n > 0 and eff_ln >= _CJK_SHORT_EFF
    ph_pad = max(0, ph_count) * 25
    cand = _gram_candidates(needle, stream, gidx, lo, hi)
    best = (-1, 0.0, 0)
    need_blk = min(ln, max(4 if allow_cjk_sm else 6, 0.3 * ln), 64)
    mcov = _min_cov(ln, cjk_n)
    mid = (lo + hi) / 2
    verb: list[int] = []
    j = stream.find(needle, max(0, lo), hi) if ln else -1
    while j >= 0 and len(verb) < _CAND_CAP:
        verb.append(j)
        j = stream.find(needle, j + 1, hi)
    if verb:
        s0 = min(verb, key=lambda s: abs(s - mid))
        return s0, 1.0, s0 + ln
    for s0 in sorted(cand, key=lambda s: abs(s - mid))[:_CAND_CAP]:
        if best[1] >= 1.0:
            break
        if lo <= s0 and s0 + ln <= hi and stream[s0 : s0 + ln] == needle:
            cov, p, e, blk = 1.0, s0, s0 + ln, ln
        elif ln < _COV_SHORT and not allow_cjk_sm:
            lo2 = max(0, lo, s0 - 8)
            hi2 = min(hi, s0 + ln * 3 + 40 + ph_pad)
            if hi2 <= lo2:
                continue
            sm2 = SequenceMatcher(None, stream[lo2:hi2], needle, autojunk=False)
            bl = [b for b in sm2.get_matching_blocks() if b.size]
            if not bl or not all(
                b.b == a.b + a.size and b.a - (a.a + a.size) <= _CITE_GAP
                for a, b in pairwise(bl)
            ):
                continue
            cov = sum(b.size for b in bl) / ln
            p = max(lo, lo2 + bl[0].a - bl[0].b)
            e = lo2 + bl[-1].a + bl[-1].size
            blk = ln
        else:
            lo2 = max(0, lo, s0 - 8)
            hi2 = min(hi, s0 + ln * 3 + 40 + ph_pad)
            if hi2 <= lo2:
                continue
            cov, p, e, blk = _sm_cov(stream, lo2, hi2, needle)
        if blk >= need_blk and cov >= mcov and cov > best[1]:
            best = (p, cov, e)
    return best


def _match_all(  # noqa: PLR0913 -- gram 锚定+find 兜底+SM 打分为同一阶梯，拆散反失上下文
    needle: str,
    stream: str,
    gidx: dict[str, list[int]],
    *,
    lo: int = 0,
    hi: int | None = None,
    ph_count: int = 0,
) -> list[tuple[int, float, int]]:
    """指定窗口（缺省全流）扫描返回所有 ``(pos,cov,end)`` 达阈候选——pass-C/浮动体消歧用。"""
    ln = len(needle)
    stream_hi = len(stream) if hi is None else min(len(stream), hi)
    stream_lo = max(0, lo)
    cjk_n = _cjk_count(needle)
    eff_ln = ln + 2 * cjk_n
    allow_cjk_sm = cjk_n > 0 and eff_ln >= _CJK_SHORT_EFF
    ph_pad = max(0, ph_count) * 25
    cand = _gram_candidates(needle, stream, gidx, stream_lo, stream_hi)
    need_blk = min(ln, max(4 if allow_cjk_sm else 6, 0.3 * ln), 64)
    mcov = _min_cov(ln, cjk_n)
    out: list[tuple[int, float, int]] = []
    for s0 in sorted(cand)[:_CAND_CAP]:
        if stream_lo <= s0 and s0 + ln <= stream_hi and stream[s0 : s0 + ln] == needle:
            out.append((s0, 1.0, s0 + ln))
            continue
        lo2 = max(stream_lo, s0 - 8)
        hi2 = min(stream_hi, s0 + ln * 3 + 40 + ph_pad)
        if hi2 <= lo2:
            continue
        cov, p, e, blk = _sm_cov(stream, lo2, hi2, needle)
        if blk >= need_blk and cov >= mcov:
            out.append((p, cov, e))
    have = {p for p, _c, _e in out}
    j = stream.find(needle, stream_lo, stream_hi) if ln else -1
    while j >= 0:
        if j not in have:
            out.append((j, 1.0, j + ln))
            have.add(j)
        j = stream.find(needle, j + 1, stream_hi)
    return out


def _page_window_offsets(
    bounds: list[tuple[int, int, float, float, float]],
    est_off: int,
    stream_len: int,
    page_win: int = _FLOAT_PAGE_WIN,
) -> tuple[int, int]:
    """根据估计流偏移定位所在页，返回前后 ``±page_win`` 页对应的流偏移窗口。"""
    if not bounds:
        return 0, stream_len
    bi = bisect.bisect_right([b[0] for b in bounds], est_off) - 1
    bi = max(0, min(len(bounds) - 1, bi))
    pg = bounds[bi][1]
    lo = next((b[0] for b in bounds if b[1] >= pg - page_win), 0)
    hi = next((b[0] for b in bounds if b[1] > pg + page_win), stream_len)
    return lo, max(lo, hi)


def _skips_pending(  # noqa: PLR0913, PLR0917 -- 跳段探测参数
    stream: str,
    needles: list[tuple[int, str]],
    ni: int,
    gidx: dict[str, list[int]],
    prev_end: int,
    p: int,
) -> bool:
    if p - prev_end <= _SKIP_PROBE_MIN:
        return False
    for _s, nxt in needles[ni + 1 : ni + 4]:
        np_, ncv, _ = _match_bounded(nxt, stream, gidx, prev_end, p)
        if np_ >= 0 and ncv >= _min_cov(len(nxt), _cjk_count(nxt)):
            return True
    return False


def _offset_at(
    bounds: list[tuple[int, int, float, float, float]],
    page: int,
    frac: float,
    x: float | None = None,
) -> int:
    # 双栏 bounds 的 (page, frac) 非单调，须按同页同栏过滤再取最近行
    def col(v: float | None) -> int:
        return 1 if v is not None and v >= _COL_SPLIT_X else 0

    cands = [b for b in bounds if b[1] == page]
    if x is not None:
        same = [b for b in cands if col(b[3]) == col(x)]
        if same:
            cands = same
    if not cands:
        cands = bounds
    if not cands:
        return 0
    return min(cands, key=lambda b: (abs(b[1] - page), abs(b[2] - frac)))[0]


def _overlaps_used(p: int, e: int, used: list[tuple[int, int]]) -> bool:
    """判断区间 ``[p, e)`` 是否与任一已占用浮动区间重度交叠。"""
    ln = e - p
    if ln <= 0 or not used:
        return False
    for u0, u1 in used:
        ov = min(e, u1) - max(p, u0)
        if ov > 0 and ov >= _FLOAT_OVERLAP_RATIO * min(ln, u1 - u0):
            return True
    return False


def _exact_positions(stream: str, needle: str, cap: int = _CAND_CAP) -> list[int]:
    """返回 ``needle`` 在全流中的精确出现位置（最多 ``cap`` 个）。"""
    out: list[int] = []
    if not needle:
        return out
    j = stream.find(needle)
    while j >= 0 and len(out) < cap:
        out.append(j)
        j = stream.find(needle, j + 1)
    return out


def _match_side(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- 三遍匹配阶梯
    needles: list[tuple[int, str]],
    stream: str,
    prior: dict[int, int] | None = None,
    lo_known: dict[int, int] | None = None,
    order: dict[int, int] | None = None,
    gidx: dict[str, list[int]] | None = None,
    *,
    ph_counts: Mapping[int, int] | None = None,
    bounds: list[tuple[int, int, float, float, float]] | None = None,
    float_seqs: set[int] | None = None,
) -> dict[int, tuple[int, int]]:
    if order:
        big = 1 << 30

        def key(s: int) -> int:
            return order.get(s, big + s)
    else:

        def key(s: int) -> int:
            return s

    if gidx is None:
        gidx = _gram_index(stream)
    band = max(6000, len(stream) // 5)

    def _end_cap(p: int, ln: int, ph_n: int) -> int:
        return min(len(stream), p + 3 * ln + ph_n * 25)

    hit: dict[int, tuple[int, int]] = {}  # seq → (pos, end)
    float_used: list[tuple[int, int]] = []
    miss: list[tuple[int, str]] = []
    sorted_keys = sorted(order.values()) if order else []

    def _record_hit(seq: int, p: int, e: int, ln: int, ph_n: int) -> None:
        span = (p, min(e, _end_cap(p, ln, ph_n)))
        hit[seq] = span
        if float_seqs is not None and seq in float_seqs:
            float_used.append(span)

    if lo_known:
        miss = list(needles)
    else:
        prev_end = 0
        for ni, (seq, nd) in enumerate(needles):
            ln = len(nd)
            cjk_n = _cjk_count(nd)
            ph_n = ph_counts.get(seq, 0) if ph_counts else 0
            mcov = _min_cov(ln, cjk_n)
            est = prior.get(seq) if prior else None
            if est is not None:
                lo_b, hi_b = est - band, est + band
                p, cov, e = _match_bounded(
                    nd,
                    stream,
                    gidx,
                    max(0, lo_b),
                    min(len(stream), hi_b),
                    ph_count=ph_n,
                )
                if p >= 0 and cov >= mcov:
                    _record_hit(seq, p, e, ln, ph_n)
                    if p >= prev_end and not _skips_pending(
                        stream, needles, ni, gidx, prev_end, p
                    ):
                        prev_end = p + ln
                else:
                    miss.append((seq, nd))
            else:
                p, cov, e = _match_bounded(
                    nd,
                    stream,
                    gidx,
                    max(0, prev_end - 300),
                    min(len(stream), prev_end + ln * 3 + 4000 + ph_n * 25),
                    ph_count=ph_n,
                )
                if (
                    p >= 0
                    and cov >= mcov
                    and p >= prev_end - 300
                    and p - prev_end <= max(_JUMP_CAP, ln * 4 + ph_n * 25)
                ):
                    _record_hit(seq, p, e, ln, ph_n)
                    if p >= prev_end and not _skips_pending(
                        stream, needles, ni, gidx, prev_end, p
                    ):
                        prev_end = p + ln
                else:
                    miss.append((seq, nd))

    for seq, nd in sorted(miss, key=lambda sn: key(sn[0])):
        ln = len(nd)
        cjk_n = _cjk_count(nd)
        ph_n = ph_counts.get(seq, 0) if ph_counts else 0
        mcov = _min_cov(ln, cjk_n)
        est_prior = prior.get(seq) if prior is not None else None
        if est_prior is not None:
            lo, hi = est_prior - band, est_prior + band
        else:
            k = key(seq)
            prevs = [hit[s] for s in hit if key(s) < k]
            nexts = [hit[s] for s in hit if key(s) > k]
            lo = max((e for _, e in prevs), default=0)
            hi = min((p for p, _ in nexts), default=len(stream))
        if lo_known:
            k = key(seq)
            lo = max(lo, max((o for s, o in lo_known.items() if key(s) < k), default=0))
            hi = min(
                hi,
                min(
                    (o for s, o in lo_known.items() if key(s) > k),
                    default=len(stream),
                ),
            )
        if hi <= lo:
            mid = (lo + hi) // 2
            pad = max(4000, ln * 3 + ph_n * 25)
            lo, hi = mid - pad, mid + pad
        lo = max(0, lo)
        hi = min(len(stream), hi)
        p, cov, e = _match_bounded(
            nd, stream, gidx, lo, min(len(stream), max(hi, lo + 200)), ph_count=ph_n
        )
        is_float = float_seqs is not None and seq in float_seqs
        # 模板浮动标题防碰撞：局部命中非精确或与已占用浮动区重叠时，优先全局精确未占用命中
        if (
            is_float
            and ln >= _FLOAT_EXACT_DEDUP_LEN
            and (
                not (p >= 0 and cov >= mcov)
                or cov < 0.999  # noqa: PLR2004 -- 浮点近似精确匹配阈值
                or _overlaps_used(p, min(e, _end_cap(p, ln, ph_n)), float_used)
            )
        ):
            ex_pos = _exact_positions(stream, nd)
            if ex_pos:
                target = est_prior if est_prior is not None else (lo + hi) / 2
                ex_pos.sort(
                    key=lambda op: (
                        1 if _overlaps_used(op, op + ln, float_used) else 0,
                        abs(op - target),
                    )
                )
                if not _overlaps_used(ex_pos[0], ex_pos[0] + ln, float_used):
                    p, cov, e = ex_pos[0], 1.0, ex_pos[0] + ln
        # 浮动短 caption/table_text：跳过 <4 字超短针，4..5 字仅在候选 ≤2 时接受，防误锚正文挖假洞
        if (
            not (p >= 0 and cov >= mcov)
            and est_prior is not None
            and (float_seqs is None or seq in float_seqs)
            and bounds is not None
            and ln >= _FLOAT_MIN_LEN
        ):
            plo, phi = _page_window_offsets(bounds, est_prior, len(stream))
            fcands = _match_all(nd, stream, gidx, lo=plo, hi=phi, ph_count=ph_n)
            if fcands and (
                ln >= _FLOAT_UNAMBIG_LEN or len(fcands) <= _FLOAT_SHORT_MAX_CANDS
            ):
                caption_prior = est_prior
                fcands.sort(
                    key=lambda cpe: (
                        1
                        if is_float
                        and _overlaps_used(
                            cpe[0], min(cpe[2], _end_cap(cpe[0], ln, ph_n)), float_used
                        )
                        else 0,
                        -round(cpe[1], 3),
                        abs(cpe[0] - caption_prior),
                    )
                )
                p, cov, e = fcands[0]
        if not (p >= 0 and cov >= mcov) and order:
            est = int(
                bisect.bisect_left(sorted_keys, key(seq))
                / max(1, len(sorted_keys))
                * len(stream)
            )
            lo2, hi2 = max(0, est - band), min(len(stream), est + band)
            p, cov, e = _match_bounded(
                nd, stream, gidx, lo2, max(hi2, lo2 + 200), ph_count=ph_n
            )
        if p >= 0 and cov >= mcov:
            _record_hit(seq, p, e, ln, ph_n)

    # pass-C 全局回退：段级重排导致全部局部窗口失效时全流扫描
    still = [(seq, nd) for seq, nd in miss if seq not in hit]
    for seq, nd in sorted(still, key=lambda sn: key(sn[0])):
        ln = len(nd)
        cjk_n = _cjk_count(nd)
        ph_n = ph_counts.get(seq, 0) if ph_counts else 0
        is_float = float_seqs is not None and seq in float_seqs
        if ln < _COV_SHORT and not (cjk_n > 0 and ln + 2 * cjk_n >= _CJK_SHORT_EFF):
            cands = [(o, 1.0, o + ln) for o in _exact_positions(stream, nd)]
        else:
            cands = [
                (p, cov, e)
                for p, cov, e in _match_all(nd, stream, gidx, ph_count=ph_n)
                if cov >= _PASSC_COV
            ]
        if not cands:
            continue
        if len(cands) > 1:
            est_prior = prior.get(seq) if prior is not None else None
            if est_prior is not None:
                target = float(est_prior)
            else:
                k = key(seq)
                lo = max((e for s, (_p, e) in hit.items() if key(s) < k), default=0)
                hi = min(
                    (p for s, (p, _e) in hit.items() if key(s) > k),
                    default=len(stream),
                )
                if lo_known:
                    lo = max(
                        lo,
                        max(
                            (o for s, o in lo_known.items() if key(s) < k),
                            default=0,
                        ),
                    )
                    hi = min(
                        hi,
                        min(
                            (o for s, o in lo_known.items() if key(s) > k),
                            default=len(stream),
                        ),
                    )
                target = (lo + hi) / 2
            cands.sort(
                key=lambda cpe: (
                    1
                    if is_float
                    and _overlaps_used(
                        cpe[0], min(cpe[2], _end_cap(cpe[0], ln, ph_n)), float_used
                    )
                    else 0,
                    -round(cpe[1], 3),
                    abs(cpe[0] - target),
                )
            )
        p, _cov, e = cands[0]
        _record_hit(seq, p, e, ln, ph_n)
    return hit
