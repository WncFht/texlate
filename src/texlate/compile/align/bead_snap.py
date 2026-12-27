"""seqpos.bead_snap — Stage 3 锚点查找、空洞切分与 ``LineGeom`` 连续密铺吸附。

职责边界：
- 锚点定位：``_find_anchor_pos``（精确 → 首尾双锚 → 模糊 ``SequenceMatcher``，
  首块未对齐时反向锚回句首词，避免退入前句尾端引文/交叉引用）；
- 空洞与膨胀切分：``_subtract_holes``、``_dmath_prose_segments`` 与
  ``_gap_split_bead_span``（在 ``b - a`` 显著膨胀时以 ``SequenceMatcher`` 块间隙
  剔除嵌在跨页段内的浮动表/图/算法）；
- 几何吸附与密铺：``_snap_cuts_to_geom``、``_snap_bead_bounds``、
  ``_segments_to_rects`` 与 ``_tile_chunk_beads``。
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from itertools import pairwise

from texlate.compile.align.sent_split import _is_en_abbrev_dot
from texlate.compile.align.stream import (
    CharStreamGeom,
    LineGeom,
    _norm_chars,
    _tex_strip,
)
from texlate.core.nets import PH_RX
from texlate.core.text import is_cjk_cp

#: 矩形整数缩放因子（0..10000 对应 0%..100%）
_SCALE = 10000
#: 单行纵高相对正文包络的允许溢出比例
_PROSE_PAD = 0.25
#: 首句前吸开引号/括号数上限；末句后吸标点数上限
_LEAD_OPEN_MAX = 2
_TRAIL_PUNCT_MAX = 6

_DMATH_RX = re.compile(r"\[\[DMATH_\d+\]\]")
_DMATH_START_RX = re.compile(r"^\[\[DMATH_\d+\]\]")
_DMATH_END_RX = re.compile(r"\[\[DMATH_\d+\]\][\s.,;:!?。，；：！？]*$")

#: 首/末句吸附符号集合
_OPEN_QUOTES = frozenset("“‘「『《（「([\"'")
_TRAIL_PUNCT = frozenset(".,;:!?。，；：！？…”’」』》）)]}%‰°′″％")
#: 句末标点几何对齐扫描上限（原始 PDF 字符）
_SNAP_BACK_MAX = 96
_SNAP_FWD_BASE = 48
_SNAP_FWD_CAP = 160
_SNAP_END_SCAN_MAX = 16
_SNAP_END_SCAN_CAP = 96
#: 膨胀 bead 内浮动表/图/算法间隙切分阈值
_FLOAT_GAP_MIN = 120
_FLOAT_GAP_MULT = 5
_FLOAT_GAP_PAD = 64
_FLOAT_SM_MAX_SPAN = 6000
_SM_MAX_ND = 1500
_SM_MAX_PROD = 4_000_000

#: 句子终结标点正则（剥除尾随空白/闭合符/尾引用后判定）
_ZH_SENT_END_RX = re.compile(
    r"[。！？](?:[\s”’」』》）】)\]}\"']|\[\[(?:CITE|REF)_\d+\]\])*$"
)
_EN_SENT_END_RX = re.compile(r"[.!?](?:[\s)\]}>\"'”’]|\[\[(?:CITE|REF)_\d+\]\])*$")
#: 源码首尾引用/占位符特征正则（用于精修尾部保留与括号吸附）
_TRAIL_PH_RX = re.compile(
    r"\[\[[A-Z0-9_]+_\d+\]\]\s*[\s.,;:!?。，；：！？…”’」』》）)]}]*$"
)
_SRC_END_CITE_RX = re.compile(
    r"\[\[(?:CITE|REF)_\d+\]\]\s*[\s.,;:!?。，；：！？…”’」』》）)]}]*$"
)
_SRC_START_CITE_RX = re.compile(r"^\s*\[\[(?:CITE|REF)_\d+\]\]")
_CITE_BRACKET_RX = re.compile(r"^\s*\[[\d,\s\-–—;a-zA-Z.]+\]")
_NUM_CITE_BRACKET_RX = re.compile(r"^\s*\[\d+(?:\s*[,\-–—]\s*\d+)*\]")
_CITE_PAREN_RX = re.compile(r"^\s*\([^()\[\]]*\d{4}[^()\[\]]*\)")
#: 句尾引用括号平衡/吸附的最大前瞻字符数
_LINE_TAIL_SCAN_MAX = 48
_LINE_LEAD_SCAN_MAX = 32


# ---------------------------------------------------------------- 锚点定位


def _fuzzy_anchor_pos(
    stream: str, nd: str, lo: int, hi: int, *, from_end: bool
) -> tuple[int, int] | None:
    """在有界窗口内用 ``SequenceMatcher`` 定位模糊锚（``from_end=True`` 从尾端扫）。"""
    win_len = max(len(nd) * 3 + 64, 512)
    win_lo = max(lo, hi - win_len) if from_end else lo
    win_hi = hi if from_end else min(hi, lo + win_len)
    span = win_hi - win_lo
    if span <= 0 or len(nd) > _SM_MAX_ND or len(nd) * span > _SM_MAX_PROD:
        return None
    sm = SequenceMatcher(None, stream[win_lo:win_hi], nd, autojunk=False)
    bl = [b for b in sm.get_matching_blocks() if b.size >= min(4, len(nd))]
    if not bl or sum(b.size for b in bl) / len(nd) < 0.55:  # noqa: PLR2004
        return None
    b0 = bl[0]
    first_a = win_lo + b0.a
    if b0.b > 0:
        # 句首紧跟被剥占位符（如 `最后[[CITE_54]]为…`、`因此[[REF_92]]…`）时，
        # 盲减 b0.b 会切入前句引文/交叉引用；改在局部左窗内精确反搜引导前缀
        srch_lo = max(lo, first_a - max(b0.b * 4, 24) - 96)
        lead = nd[: b0.b]
        j_lead = stream.rfind(lead, srch_lo, first_a)
        if j_lead < 0 and len(lead) > 2:  # noqa: PLR2004
            tok_len = 2 if not lead[0].isascii() else min(4, len(lead))
            j_lead = stream.rfind(lead[:tok_len], srch_lo, first_a)
        s0 = j_lead if j_lead >= 0 else first_a
    else:
        s0 = max(lo, first_a)
    e0 = min(hi, win_lo + bl[-1].a + bl[-1].size)
    return (s0, e0) if e0 > s0 else None


def _find_anchor_pos(
    stream: str, nd: str, lo: int, hi: int, *, from_end: bool = False
) -> tuple[int, int] | None:
    """在 ``[lo, hi)`` 内定位规范化子串 ``nd``，返回 ``(start, end)``。"""
    if not nd or hi <= lo:
        return None
    j = stream.rfind(nd, lo, hi) if from_end else stream.find(nd, lo, hi)
    if j >= 0:
        return j, j + len(nd)
    # 前缀/后缀精确锚兜底（应对单处公式/标点差异）
    probe_len = min(len(nd), 18)
    if probe_len >= 4:  # noqa: PLR2004
        if from_end:
            suf = nd[-probe_len:]
            j2 = stream.rfind(suf, lo, hi)
            if j2 >= 0:
                return max(lo, j2 + probe_len - len(nd)), j2 + probe_len
        else:
            pre = nd[:probe_len]
            j2 = stream.find(pre, lo, hi)
            if j2 >= 0:
                # 同步用尾锚精修终点，避免句中剥除占位符导致 `j2 + len(nd)` 系统性偏短
                if len(nd) > probe_len:
                    suf = nd[-probe_len:]
                    end_hi = min(hi, j2 + len(nd) * 2 + 160)
                    j_end = stream.find(suf, min(end_hi, j2 + probe_len), end_hi)
                    if j_end >= 0:
                        return j2, j_end + probe_len
                return j2, min(hi, j2 + len(nd))
    return _fuzzy_anchor_pos(stream, nd, lo, hi, from_end=from_end)


# ---------------------------------------------------------------- 区间与空洞


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    ivs = sorted(intervals)
    out = [ivs[0]]
    for a, b in ivs[1:]:
        pa, pb = out[-1]
        if a <= pb:
            out[-1] = (pa, max(pb, b))
        else:
            out.append((a, b))
    return out


def _subtract_holes(
    lo: int, hi: int, holes: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """从区间 ``[lo, hi)`` 中扣除全部跨页浮动体空洞，返回剩余连续段。"""
    if hi <= lo:
        return []
    if not holes:
        return [(lo, hi)]
    cur = lo
    out: list[tuple[int, int]] = []
    for h_lo, h_hi in holes:
        if h_hi <= cur:
            continue
        if h_lo >= hi:
            break
        if h_lo > cur:
            out.append((cur, h_lo))
        cur = max(cur, h_hi)
    if cur < hi:
        out.append((cur, hi))
    return out


def _skip_holes(pos: int, holes: list[tuple[int, int]]) -> int:
    """若偏移 ``pos`` 落入任一排除空洞 ``[h_lo, h_hi)``，推进至洞尾。"""
    for h_lo, h_hi in holes:
        if h_hi <= pos:
            continue
        if h_lo <= pos < h_hi:
            pos = h_hi
        else:
            break
    return pos


def _hole_bounds_for_cut(
    cut_off: int, lo_lim: int, hi_lim: int, holes: list[tuple[int, int]]
) -> tuple[int, int]:
    """返回不跨越排除空洞的 ``[safe_lo, safe_hi]`` 切点移动边界。"""
    safe_lo, safe_hi = lo_lim, hi_lim
    for h_lo, h_hi in holes:
        if h_hi <= cut_off:
            safe_lo = max(safe_lo, h_hi)
        elif h_lo >= cut_off:
            safe_hi = min(safe_hi, h_lo)
            break
    return safe_lo, max(safe_lo, safe_hi)


# ---------------------------------------------------------------- 几何步进与矩形


def _line_rect(lg: LineGeom, idx_lo: int, idx_hi: int) -> list[int]:
    """将单行字形索引区间 ``[idx_lo, idx_hi]`` 合并钳位为 ``[page, x0, y0, x1, y1]``。"""
    chars = lg.chars
    i0 = max(0, min(len(chars) - 1, idx_lo))
    i1 = max(i0, min(len(chars) - 1, idx_hi))
    x0 = min(chars[i].x0 for i in range(i0, i1 + 1))
    x1 = max(chars[i].x1 for i in range(i0, i1 + 1))
    raw_y0 = min(chars[i].y0 for i in range(i0, i1 + 1))
    raw_y1 = max(chars[i].y1 for i in range(i0, i1 + 1))
    prose_h = max(1e-5, lg.prose_y1 - lg.prose_y0)
    clamp_lo = max(0.0, lg.prose_y0 - _PROSE_PAD * prose_h)
    clamp_hi = min(1.0, lg.prose_y1 + _PROSE_PAD * prose_h)
    y0 = max(clamp_lo, min(raw_y0, lg.prose_y0))
    y1 = min(clamp_hi, max(raw_y1, lg.prose_y1))
    if y1 < y0:
        y0, y1 = clamp_lo, clamp_hi
    return [
        lg.page,
        max(0, min(_SCALE, round(x0 * _SCALE))),
        max(0, min(_SCALE, round(y0 * _SCALE))),
        max(0, min(_SCALE, round(x1 * _SCALE))),
        max(0, min(_SCALE, round(y1 * _SCALE))),
    ]


def _find_norm_pos(geom: CharStreamGeom, norm_off: int) -> tuple[int, int] | None:
    """将归一流偏移映射到 ``(line_id, char_idx)``；越界返回 ``None``。"""
    if 0 <= norm_off < len(geom.norm_line):
        return (int(geom.norm_line[norm_off]), int(geom.norm_idx[norm_off]))
    return None


def _raw_sent_end_kind(raw: str) -> str | None:
    """判定源码片段是否以句末标点结束，返回 ``'zh'``、``'en'`` 或 ``None``。"""
    s = raw.strip()
    if not s:
        return None
    if _ZH_SENT_END_RX.search(s):
        return "zh"
    if _EN_SENT_END_RX.search(s):
        return "en"
    return None


def _geom_step_fwd(
    geom: CharStreamGeom, pos: tuple[int, int]
) -> tuple[int, int] | None:
    lid, idx = pos
    lg = geom.lines[lid]
    if idx + 1 < len(lg.chars):
        return (lid, idx + 1)
    nlid = lid + 1
    while nlid < len(geom.lines):
        if geom.lines[nlid].page != lg.page:
            return None
        if geom.lines[nlid].chars:
            return (nlid, 0)
        nlid += 1
    return None


def _geom_step_back(
    geom: CharStreamGeom, pos: tuple[int, int]
) -> tuple[int, int] | None:
    lid, idx = pos
    if idx > 0:
        return (lid, idx - 1)
    pg = geom.lines[lid].page
    plid = lid - 1
    while plid >= 0:
        if geom.lines[plid].page != pg:
            return None
        if geom.lines[plid].chars:
            return (plid, len(geom.lines[plid].chars) - 1)
        plid -= 1
    return None


def _is_geom_sent_end(geom: CharStreamGeom, lid: int, idx: int, kind: str) -> bool:
    """判定 ``LineGeom`` 中 ``(lid, idx)`` 是否为真实句末标点（排除小数/缩写）。"""
    chars = geom.lines[lid].chars
    ch = chars[idx].c
    if (kind == "zh" and ch in "。！？") or ch in "!?":
        return True
    if ch != ".":
        return False
    prev_ch = chars[idx - 1].c if idx > 0 else ""
    next_ch = chars[idx + 1].c if idx + 1 < len(chars) else ""
    if (prev_ch.isdigit() and next_ch.isdigit()) or prev_ch == "." or next_ch == ".":
        return False
    # 复用 Stage 1 缩写判定（构造局部上下文窗口）
    lo = max(0, idx - 12)
    hi = min(len(chars), idx + 4)
    local = "".join(c.c for c in chars[lo:hi])
    nxt_pos = _geom_step_fwd(geom, (lid, idx))
    while nxt_pos is not None and geom.lines[nxt_pos[0]].chars[nxt_pos[1]].c.isspace():
        nxt_pos = _geom_step_fwd(geom, nxt_pos)
    next_non_ws = (
        geom.lines[nxt_pos[0]].chars[nxt_pos[1]].c if nxt_pos is not None else ""
    )
    if _is_en_abbrev_dot(local, idx - lo, next_non_ws):
        return False
    return kind != "zh" or (
        not next_non_ws
        or is_cjk_cp(ord(next_non_ws))
        or next_non_ws.isupper()
        or next_non_ws in "\"'“‘「『（(["
    )


def _norm_at_or_after(
    geom: CharStreamGeom, pos: tuple[int, int], lo: int, hi: int
) -> int | None:
    """二分查找 ``[lo, hi)`` 内首个满足 ``(line, idx) >= pos`` 的归一偏移。"""
    nl, ni = geom.norm_line, geom.norm_idx
    a = max(0, lo)
    b = min(len(nl), hi)
    while a < b:
        m = (a + b) // 2
        if (nl[m], ni[m]) < pos:
            a = m + 1
        else:
            b = m
    return a if a < min(len(nl), hi) else None


def _skip_geom_closers_cites(
    geom: CharStreamGeom, pos: tuple[int, int], limit_pos: tuple[int, int] | None
) -> tuple[int, int]:
    """从句末标点后跳过闭合括号/引号及紧邻的数字引用 ``[24,32]``，返回末被吞位置。"""
    cur = pos
    left = _TRAIL_PUNCT_MAX
    while left > 0:
        nxt = _geom_step_fwd(geom, cur)
        if nxt is None or (limit_pos is not None and nxt >= limit_pos):
            break
        if geom.lines[nxt[0]].chars[nxt[1]].c not in _TRAIL_PUNCT:
            break
        cur = nxt
        left -= 1
    # 吸收紧邻的纯数字引用括号
    nxt = _geom_step_fwd(geom, cur)
    if nxt is not None and geom.lines[nxt[0]].chars[nxt[1]].c == "[":
        probe: list[tuple[int, int]] = [nxt]
        txt_parts = ["["]
        p_cur = nxt
        while len(probe) <= _LINE_TAIL_SCAN_MAX:
            p_nxt = _geom_step_fwd(geom, p_cur)
            if p_nxt is None or (limit_pos is not None and p_nxt >= limit_pos):
                break
            ch = geom.lines[p_nxt[0]].chars[p_nxt[1]].c
            probe.append(p_nxt)
            txt_parts.append(ch)
            if ch == "]":
                if _NUM_CITE_BRACKET_RX.match("".join(txt_parts)):
                    cur = p_nxt
                break
            p_cur = p_nxt
    return cur


# ---------------------------------------------------------------- 边界吸附与空洞切分


def _snap_bead_bounds(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 首尾括号/引用/标点吸附同流内聚
    line_spans: list[tuple[int, int, int]],
    geom: CharStreamGeom,
    *,
    raw_src: str = "",
    next_raw_src: str = "",
    min_start_geom: tuple[int, int] | None = None,
    max_end_geom: tuple[int, int] | None = None,
) -> None:
    """对单个 bead（含中间句与末句）原地执行括号平衡、引用与标点边界吸附。"""
    if not line_spans:
        return

    # 1) 起点：若以 [[CITE/REF]] 开头且落入 [24, 32, 43] 内部，回吸至 '['
    s_lid, s_i0, s_i1 = line_spans[0]
    s_lg = geom.lines[s_lid]
    min_i0 = (
        min_start_geom[1]
        if min_start_geom is not None and min_start_geom[0] == s_lid
        else 0
    )
    min_i0 = max(0, min(s_i0, min_i0))
    if s_lg.chars and _SRC_START_CITE_RX.match(raw_src):
        back_lo = max(min_i0, s_i0 - _LINE_LEAD_SCAN_MAX)
        prefix = "".join(c.c for c in s_lg.chars[back_lo:s_i0])
        lb = prefix.rfind("[")
        if lb >= 0 and "]" not in prefix[lb:]:
            s_i0 = back_lo + lb
    # 前吸最多 2 个开引号/括号
    k = s_i0
    taken = 0
    while (
        k > min_i0
        and taken < _LEAD_OPEN_MAX
        and s_lg.chars
        and s_lg.chars[k - 1].c in _OPEN_QUOTES
    ):
        k -= 1
        taken += 1
    line_spans[0] = (s_lid, k, s_i1)

    # 2) 终点：括号平衡 + 尾随引用吸附 + 内部分裂回退 + 尾标点吸附
    e_lid, e_i0, e_i1 = line_spans[-1]
    e_lg = geom.lines[e_lid]
    if not e_lg.chars:
        return

    def _max_idx_on(lid: int) -> int:
        lg_len = len(geom.lines[lid].chars)
        if max_end_geom is not None and lid == max_end_geom[0]:
            return min(lg_len, max_end_geom[1])
        if max_end_geom is not None and lid > max_end_geom[0]:
            return 0
        return lg_len

    # 计算当前 bead 内的方括号未闭合计数
    open_sq = 0
    for lid, a0, a1 in line_spans:
        lg_c = geom.lines[lid].chars
        for ci in range(a0, min(len(lg_c), a1 + 1)):
            ch = lg_c[ci].c
            if ch == "[":
                open_sq += 1
            elif ch == "]":
                open_sq = max(0, open_sq - 1)

    end_k = e_i1
    lim = _max_idx_on(e_lid)
    next_starts_cite = bool(_SRC_START_CITE_RX.match(next_raw_src))
    src_ends_cite = bool(_SRC_END_CITE_RX.search(raw_src))

    if open_sq > 0:
        # 若中间切分落在 [24, 32, 43] 内部且下句以 [[CITE/REF]] 开头，回退至 '[' 前
        if next_starts_cite:
            back_lo = max(e_i0, end_k - _LINE_LEAD_SCAN_MAX)
            tail_seg = "".join(c.c for c in e_lg.chars[back_lo : end_k + 1])
            lb = tail_seg.rfind("[")
            if lb >= 0 and "]" not in tail_seg[lb:]:
                cut_i = back_lo + lb - 1
                while cut_i > e_i0 and e_lg.chars[cut_i].c.isspace():
                    cut_i -= 1
                if cut_i >= e_i0:
                    line_spans[-1] = (e_lid, e_i0, cut_i)
                    return
        # 否则向右扫描补齐未闭合 ']'（仅在确实闭合时提交，避免 [a, b) 半开区间吞尾字符）
        budget = _LINE_TAIL_SCAN_MAX
        scan = end_k + 1
        scan_end = end_k
        while scan < lim and budget > 0 and open_sq > 0:
            ch = e_lg.chars[scan].c
            if ch == "[":
                open_sq += 1
            elif ch == "]":
                open_sq -= 1
            scan_end = scan
            scan += 1
            budget -= 1
        if open_sq == 0:
            end_k = scan_end
        elif budget > 0 and e_lid + 1 < len(geom.lines):
            nxt_lg = geom.lines[e_lid + 1]
            nxt_lim = _max_idx_on(e_lid + 1)
            if nxt_lg.page == e_lg.page and nxt_lg.chars and nxt_lim > 0:
                n_scan = 0
                found_close = False
                while n_scan < nxt_lim and budget > 0 and open_sq > 0:
                    ch = nxt_lg.chars[n_scan].c
                    if ch == "[":
                        open_sq += 1
                    elif ch == "]":
                        open_sq -= 1
                        if open_sq == 0:
                            found_close = True
                    n_scan += 1
                    budget -= 1
                if found_close and n_scan > 0:
                    line_spans[-1] = (e_lid, e_i0, scan_end)
                    line_spans.append((e_lid + 1, 0, n_scan - 1))
                    e_lid += 1
                    e_lg = nxt_lg
                    e_i0 = 0
                    end_k = n_scan - 1
                    lim = nxt_lim

    # 吸附紧随其后的数字或作者-年份引用（非 cite 结尾时仅吸收纯数字方括号引用）
    if src_ends_cite or not next_starts_cite:
        avail_end = min(lim, end_k + 1 + _LINE_TAIL_SCAN_MAX)
        if avail_end > end_k + 1:
            tail_str = "".join(c.c for c in e_lg.chars[end_k + 1 : avail_end])
            cm = (
                _CITE_BRACKET_RX.match(tail_str)
                if src_ends_cite
                else _NUM_CITE_BRACKET_RX.match(tail_str)
            )
            if cm is None and src_ends_cite:
                cm = _CITE_PAREN_RX.match(tail_str)
            if cm is not None:
                end_k = min(lim - 1, end_k + cm.end())

    # 吸收最多 _TRAIL_PUNCT_MAX 个句末/闭合/单位标点（含 % ‰ °）
    taken = 0
    while (
        end_k + 1 < lim
        and taken < _TRAIL_PUNCT_MAX
        and e_lg.chars[end_k + 1].c in _TRAIL_PUNCT
    ):
        end_k += 1
        taken += 1

    # 若源码以句末标点结尾但当前仍停在尾数学/交叉引用占位符前（如 `versus ∅).` /
    # `follows from [[MATH_110]] ([[REF_111]]).`），按尾占位符数放宽短窗口前吸至真实终结符
    end_kind = _raw_sent_end_kind(raw_src)
    if end_kind is not None:
        term_set = "。！？.!?" if end_kind == "zh" else ".!?"
        if e_lg.chars[end_k].c not in term_set and not (
            end_k > e_i0
            and e_lg.chars[end_k].c in _TRAIL_PUNCT
            and any(
                e_lg.chars[j].c in term_set for j in range(max(e_i0, end_k - 4), end_k)
            )
        ):
            ph_tail_n = len(PH_RX.findall(raw_src[-120:]))
            budget = (
                min(_SNAP_END_SCAN_CAP, max(_SNAP_END_SCAN_MAX, ph_tail_n * 28 + 16))
                if ph_tail_n > 0
                else _SNAP_END_SCAN_MAX
            )
            cur_lid, cur_k = e_lid, end_k
            found_pos: tuple[int, int] | None = None
            while budget > 0:
                nxt_pos = _geom_step_fwd(geom, (cur_lid, cur_k))
                if nxt_pos is None:
                    break
                nlid, nk = nxt_pos
                if geom.lines[nlid].page != e_lg.page:
                    break
                if max_end_geom is not None and nxt_pos >= max_end_geom:
                    break
                ch = geom.lines[nlid].chars[nk].c
                if ch in term_set and _is_geom_sent_end(geom, nlid, nk, end_kind):
                    found_pos = nxt_pos
                    break
                cur_lid, cur_k = nlid, nk
                budget -= 1
            if found_pos is not None:
                flid, fk = found_pos
                # 吸收紧随终结符后的闭合符/引号/百分号（严格 < max_end_geom）
                closers_left = _TRAIL_PUNCT_MAX
                while closers_left > 0:
                    nxt_pos = _geom_step_fwd(geom, (flid, fk))
                    if nxt_pos is None:
                        break
                    nlid, nk = nxt_pos
                    if nlid != flid:
                        break
                    if max_end_geom is not None and nxt_pos >= max_end_geom:
                        break
                    if geom.lines[nlid].chars[nk].c not in _TRAIL_PUNCT:
                        break
                    flid, fk = nlid, nk
                    closers_left -= 1
                if flid == e_lid:
                    end_k = fk
                else:
                    line_spans[-1] = (e_lid, e_i0, len(e_lg.chars) - 1)
                    line_spans.extend(
                        (mid_lid, 0, len(geom.lines[mid_lid].chars) - 1)
                        for mid_lid in range(e_lid + 1, flid)
                        if geom.lines[mid_lid].chars
                    )
                    line_spans.append((flid, 0, fk))
                    return
    line_spans[-1] = (e_lid, e_i0, end_k)


def _segments_to_rects(  # noqa: PLR0913 -- 边界吸附参数显式传入
    segments: list[tuple[int, int]],
    geom: CharStreamGeom,
    *,
    raw_src: str = "",
    next_raw_src: str = "",
    min_start_geom: tuple[int, int] | None = None,
    max_end_geom: tuple[int, int] | None = None,
) -> list[list[int]]:
    """将归一字符区间列表映射为按 ``LineGeom`` 合并的 ``0..10000`` 整数矩形。"""
    n_map = len(geom.norm_line)
    # 按 line_id 收集 [idx_lo, idx_hi]（保持出现顺序并合并同行段）
    line_spans: list[tuple[int, int, int]] = []
    for seg_lo, seg_hi in segments:
        lo = max(0, min(n_map, seg_lo))
        hi = max(lo, min(n_map, seg_hi))
        if hi <= lo:
            continue
        for off in range(lo, hi):
            lid = geom.norm_line[off]
            idx = geom.norm_idx[off]
            if line_spans and line_spans[-1][0] == lid:
                pl, p0, p1 = line_spans[-1]
                line_spans[-1] = (pl, min(p0, idx), max(p1, idx))
            else:
                line_spans.append((lid, idx, idx))
    if not line_spans:
        return []

    _snap_bead_bounds(
        line_spans,
        geom,
        raw_src=raw_src,
        next_raw_src=next_raw_src,
        min_start_geom=min_start_geom,
        max_end_geom=max_end_geom,
    )

    rects: list[list[int]] = []
    for lid, i0, i1 in line_spans:
        lg = geom.lines[lid]
        if not lg.chars:
            continue
        rects.append(_line_rect(lg, i0, i1))
    return rects


def _dmath_prose_segments(
    stream: str,
    raw_text: str,
    lo: int,
    hi: int,
) -> list[tuple[int, int]]:
    """当 bead 含 ``[[DMATH_n]]`` 时，仅提取其非占位符正文子段的流区间。"""
    parts = _DMATH_RX.split(raw_text)
    segs: list[tuple[int, int]] = []
    cur = lo
    for part in parts:
        nd = _norm_chars(_tex_strip(part))
        if not nd:
            continue
        hit = _find_anchor_pos(stream, nd, cur, hi)
        if hit is not None:
            segs.append(hit)
            cur = hit[1]
    return segs


def _is_float_gap(stream_gap: int, nd_gap: int) -> bool:
    """判定流侧间隙是否远超源文缺失长度（典型跨页浮动表/图/算法插入）。"""
    return stream_gap >= _FLOAT_GAP_MIN and stream_gap > max(
        nd_gap * _FLOAT_GAP_MULT + _FLOAT_GAP_PAD, _FLOAT_GAP_MIN
    )


def _sm_excise_float_gaps(
    stream: str, nd: str, a: int, b: int
) -> list[tuple[int, int]] | None:
    """用 ``SequenceMatcher`` 块间隙剔除嵌在 ``[a, b)`` 首/中/尾的跨页浮动表/图/算法。"""
    span = b - a
    if span <= 0 or not nd or len(nd) > _SM_MAX_ND or len(nd) * span > _SM_MAX_PROD:
        return None
    sm = SequenceMatcher(None, stream[a:b], nd, autojunk=False)
    min_blk = min(4, len(nd))
    bl = [m for m in sm.get_matching_blocks() if m.size >= min_blk]
    if not bl or sum(m.size for m in bl) / len(nd) < 0.45:  # noqa: PLR2004
        return None
    groups = [[bl[0]]]
    for prev_b, cur_b in pairwise(bl):
        s_gap = cur_b.a - (prev_b.a + prev_b.size)
        n_gap = max(0, cur_b.b - (prev_b.b + prev_b.size))
        if _is_float_gap(s_gap, n_gap):
            groups.append([cur_b])
        else:
            groups[-1].append(cur_b)
    first_b, last_b = bl[0], bl[-1]
    trim_lead = _is_float_gap(first_b.a, first_b.b)
    trim_trail = _is_float_gap(
        (b - a) - (last_b.a + last_b.size),
        max(0, len(nd) - (last_b.b + last_b.size)),
    )
    if len(groups) == 1 and not trim_lead and not trim_trail:
        return None
    segs: list[tuple[int, int]] = []
    for gi, grp in enumerate(groups):
        g0, g1 = grp[0], grp[-1]
        seg_lo = a + g0.a if gi > 0 or trim_lead else max(a, a + g0.a - g0.b)
        seg_hi = (
            a + g1.a + g1.size
            if gi < len(groups) - 1 or trim_trail
            else min(b, a + g1.a + g1.size + (len(nd) - g1.b - g1.size))
        )
        if seg_hi > seg_lo:
            segs.append((seg_lo, seg_hi))
    return segs or None


def _gap_split_bead_span(stream: str, nd: str, a: int, b: int) -> list[tuple[int, int]]:
    """当单句跨距远大于其规范化长度时，收紧至真句区间并切开中间/首尾浮动杂区。"""
    if len(nd) < 8 or b - a <= max(2 * len(nd) + 64, 160):  # noqa: PLR2004
        return [(a, b)]
    # 1) 若完整规范句在 [a, b) 内精确出现（如前/后被表格或章节头污染），直接收紧至精确匹配
    exact = stream.find(nd, a, b)
    if exact >= 0:
        return [(exact, exact + len(nd))]
    # 2) 用 SequenceMatcher 块间隙精准剥离首/中/尾的跨页浮动表/图/算法
    if (
        b - a <= _FLOAT_SM_MAX_SPAN
        and len(nd) <= _SM_MAX_ND
        and len(nd) * (b - a) <= _SM_MAX_PROD
    ):
        excised = _sm_excise_float_gaps(stream, nd, a, b)
        if excised is not None:
            return excised
    # 3) 超长跨距兜底：首尾锚探测
    probe = min(24, len(nd) // 2)
    pre_hit = _find_anchor_pos(stream, nd[:probe], a, b)
    suf_hit = _find_anchor_pos(stream, nd[-probe:], a, b, from_end=True)
    if pre_hit is not None and suf_hit is not None and suf_hit[1] > pre_hit[0]:
        if suf_hit[1] - pre_hit[0] <= max(2 * len(nd) + 64, 160):
            return [(pre_hit[0], suf_hit[1])]
        if suf_hit[0] - pre_hit[1] > max(len(nd), 40):
            left_lo = a if pre_hit[0] - a <= 24 else pre_hit[0]  # noqa: PLR2004
            right_hi = b if b - suf_hit[1] <= 24 else suf_hit[1]  # noqa: PLR2004
            return [(left_lo, pre_hit[1]), (suf_hit[0], right_hi)]
    return [(a, b)]


# ---------------------------------------------------------------- 连续密铺与切点对齐


def _snap_cuts_to_geom(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- 几何回缩/前推/防断词单一紧密流程
    raws: list[str],
    nds: list[str],
    cuts: list[int],
    stream: str,
    geom: CharStreamGeom,
    holes: list[tuple[int, int]],
) -> None:
    """利用 ``LineGeom`` 原生标点对 ``cuts[1:-1]`` 执行统一的回缩、前推与英文防断词。"""
    b_count = len(raws)
    for k in range(1, b_count):
        if _DMATH_END_RX.search(raws[k - 1]):
            continue
        end_kind = _raw_sent_end_kind(raws[k - 1])
        safe_lo, safe_hi = _hole_bounds_for_cut(
            cuts[k], cuts[k - 1] + 1, cuts[k + 1], holes
        )
        if safe_hi < safe_lo or cuts[k] <= cuts[k - 1]:
            continue
        prev_pos = _find_norm_pos(geom, cuts[k] - 1)
        cur_pos = _find_norm_pos(geom, cuts[k])
        if prev_pos is None or cur_pos is None:
            continue
        nxt_nd = nds[k]
        nxt_raw_l = raws[k].lstrip()
        nxt_starts_ph = bool(PH_RX.match(nxt_raw_l))
        # 提取下句首个占位符之前的字面引导前缀（处理 `In [[REF_1]]` / `因此，[[REF_92]]` / `最后，[[CITE_54]]` 等）
        nxt_lead_raw = PH_RX.split(nxt_raw_l, 1)[0]
        nxt_lead_nd = _norm_chars(_tex_strip(nxt_lead_raw)) if nxt_lead_raw else ""
        nxt_lead_ok = bool(nxt_lead_nd) and (
            len(nxt_lead_nd) >= 2  # noqa: PLR2004
            or is_cjk_cp(ord(nxt_lead_nd[0]))
        )
        nxt_head_phs = len(PH_RX.findall(nxt_raw_l[:80]))
        lead_leak_cap = (
            min(_SNAP_BACK_MAX, max(16, nxt_head_phs * 48 + 16))
            if nxt_head_phs > 0
            else 16
        )
        term_set = "。！？.!?" if end_kind == "zh" else ".!?"

        # A) 回缩过冲（即使 cuts[k] == cuts[k+1] 塌缩时也允许左缩恢复单调切点）
        trimmed = False
        if end_kind is not None:
            lo_pos = _find_norm_pos(geom, safe_lo)
            scan = prev_pos
            steps = 0
            while steps < _SNAP_BACK_MAX:
                if lo_pos is not None and scan <= lo_pos:
                    break
                ch = geom.lines[scan[0]].chars[scan[1]].c
                if ch in term_set and _is_geom_sent_end(
                    geom, scan[0], scan[1], end_kind
                ):
                    after_term = _skip_geom_closers_cites(geom, scan, cur_pos)
                    nxt_after = _geom_step_fwd(geom, after_term)
                    if nxt_after is not None:
                        cand_off = _norm_at_or_after(geom, nxt_after, safe_lo, cuts[k])
                        if cand_off is not None and cand_off < cuts[k]:
                            leaked = stream[cand_off : cuts[k]]
                            if leaked and (
                                (
                                    nxt_nd
                                    and (
                                        nxt_nd.startswith(leaked)
                                        or leaked.startswith(
                                            nxt_nd[: min(len(nxt_nd), 6)]
                                        )
                                    )
                                )
                                or (
                                    nxt_lead_ok
                                    and leaked.startswith(nxt_lead_nd)
                                    and len(leaked) <= lead_leak_cap
                                )
                                or (
                                    nxt_starts_ph and len(leaked) <= 8  # noqa: PLR2004
                                )
                            ):
                                cuts[k] = cand_off
                                trimmed = True
                    break
                bk = _geom_step_back(geom, scan)
                if bk is None:
                    break
                scan = bk
                steps += 1

        if trimmed or safe_hi <= safe_lo or cuts[k] >= cuts[k + 1]:
            continue

        # B) 前推欠切（如 `dataset sizi` / `的函数。` / `0.992 on Qwen3-4B, and`）
        if end_kind is not None:
            prev_pos = _find_norm_pos(geom, cuts[k] - 1)
            cur_pos = _find_norm_pos(geom, cuts[k])
            if prev_pos is not None and cur_pos is not None:
                # 若 prev_pos 与 cur_pos 之间已包含终结符（如标准对齐切点），无需前推
                between_has_end = False
                sc = _geom_step_fwd(geom, prev_pos)
                guard = 0
                while sc is not None and sc < cur_pos and guard < _LINE_TAIL_SCAN_MAX:
                    cch = geom.lines[sc[0]].chars[sc[1]].c
                    if cch in term_set and _is_geom_sent_end(
                        geom, sc[0], sc[1], end_kind
                    ):
                        between_has_end = True
                        break
                    sc = _geom_step_fwd(geom, sc)
                    guard += 1
                if not between_has_end:
                    ph_n = len(PH_RX.findall(raws[k - 1]))
                    fwd_budget = min(_SNAP_FWD_CAP, max(_SNAP_FWD_BASE, ph_n * 28 + 32))
                    hi_pos = _find_norm_pos(geom, safe_hi)
                    sc = prev_pos
                    steps = 0
                    while steps < fwd_budget:
                        sc = _geom_step_fwd(geom, sc)
                        if sc is None or (hi_pos is not None and sc >= hi_pos):
                            break
                        cch = geom.lines[sc[0]].chars[sc[1]].c
                        if cch in term_set and _is_geom_sent_end(
                            geom, sc[0], sc[1], end_kind
                        ):
                            after_term = _skip_geom_closers_cites(geom, sc, hi_pos)
                            nxt_after = _geom_step_fwd(geom, after_term)
                            cand_off = (
                                _norm_at_or_after(geom, nxt_after, cuts[k], safe_hi + 1)
                                if nxt_after is not None
                                else safe_hi
                            )
                            if cand_off is None:
                                cand_off = safe_hi
                            if cand_off > cuts[k] and cand_off <= safe_hi:
                                # 非占位符开头时核验终结符后文本与下句前缀一致（或前句含占位符且短步内命中）
                                probe_len = min(len(nxt_nd), 3)
                                post_ok = (
                                    not nxt_nd
                                    or nxt_starts_ph
                                    or stream[cand_off : cand_off + probe_len]
                                    == nxt_nd[:probe_len]
                                    or (
                                        nxt_lead_ok
                                        and stream[
                                            cand_off : cand_off + len(nxt_lead_nd)
                                        ]
                                        == nxt_lead_nd
                                    )
                                    or (
                                        bool(_TRAIL_PH_RX.search(raws[k - 1]))
                                        and steps <= 48  # noqa: PLR2004
                                    )
                                )
                                if post_ok:
                                    cuts[k] = cand_off
                                    break
                        steps += 1

        # C) 英文防词中截断（仅针对小写→小写真实断词，避免误伤驼峰/DMATH 边界或掏空邻句）
        if _DMATH_RX.search(raws[k - 1]) or _DMATH_RX.search(raws[k]):
            continue
        prev_pos = _find_norm_pos(geom, cuts[k] - 1)
        cur_pos = _find_norm_pos(geom, cuts[k])
        if (
            prev_pos is not None
            and cur_pos is not None
            and prev_pos[0] == cur_pos[0]
            and cur_pos[1] == prev_pos[1] + 1
        ):
            line_chars = geom.lines[prev_pos[0]].chars
            c_prev = line_chars[prev_pos[1]].c
            c_cur = line_chars[cur_pos[1]].c
            if (
                c_prev.isascii()
                and c_prev.islower()
                and c_cur.isascii()
                and c_cur.islower()
            ):
                # 计算当前被切断单词在 norm 流中的 [w_lo, w_hi)
                w_lo = cuts[k] - 1
                while w_lo > safe_lo:
                    wp = _find_norm_pos(geom, w_lo - 1)
                    if (
                        wp is None
                        or wp[0] != cur_pos[0]
                        or not geom.lines[wp[0]].chars[wp[1]].c.isascii()
                        or not geom.lines[wp[0]].chars[wp[1]].c.isalpha()
                    ):
                        break
                    w_lo -= 1
                w_hi = cuts[k] + 1
                while w_hi < safe_hi:
                    wp = _find_norm_pos(geom, w_hi)
                    if (
                        wp is None
                        or wp[0] != cur_pos[0]
                        or not geom.lines[wp[0]].chars[wp[1]].c.isascii()
                        or not geom.lines[wp[0]].chars[wp[1]].c.isalpha()
                    ):
                        break
                    w_hi += 1
                word = stream[w_lo:w_hi]
                if nxt_nd and nxt_nd.startswith(word) and w_lo > cuts[k - 1]:
                    cuts[k] = w_lo
                elif w_hi < cuts[k + 1]:
                    cuts[k] = w_hi


def _sentence_anchor(
    stream: str, nd: str, lo: int, hi: int, holes: list[tuple[int, int]]
) -> tuple[int, int] | None:
    """正文和浮动图注有相同文字时，图注内的命中不能决定句界。"""
    hit = _find_anchor_pos(stream, nd, lo, hi)
    if hit is None or not holes:
        return hit
    for start, end in holes:
        if start <= hit[0] < end or start < hit[1] <= end:
            # 起点不在空洞中也可能向前搜到图注。只在可见正文中重找精确命中。
            for left, right in _subtract_holes(lo, hi, holes):
                index = stream.find(nd, left, right)
                if index >= 0:
                    return index, index + len(nd)
            return None
    return hit


def _tile_chunk_beads(  # noqa: C901, PLR0912, PLR0913, PLR0917 -- 连续密铺与边界特判为单一紧密算法
    raw_text: str,
    bead_spans: list[tuple[int, int]],
    stream: str,
    geom: CharStreamGeom,
    chunk_lo: int,
    chunk_hi: int,
    holes: list[tuple[int, int]],
    *,
    next_chunk_lo: int | None = None,
) -> list[list[list[int]]]:
    """在 ``[chunk_lo, chunk_hi)`` 内连续密铺单侧全部 bead，返回逐 bead 矩形列表。"""
    b_count = len(bead_spans)
    if b_count == 0 or chunk_hi <= chunk_lo:
        return [[] for _ in range(b_count)]

    nds = [_norm_chars(_tex_strip(raw_text[a:b])) for a, b in bead_spans]
    raws = [raw_text[a:b] for a, b in bead_spans]

    cuts = [chunk_lo] * (b_count + 1)
    cuts[b_count] = chunk_hi
    for k in range(1, b_count):
        prev_cut = cuts[k - 1]
        base_lo = _skip_holes(prev_cut, holes)
        raw_k = raws[k].lstrip()
        starts_with_ph = bool(PH_RX.match(raw_k))
        prev_ends_dmath = bool(_DMATH_END_RX.search(raws[k - 1]))
        starts_with_dmath = bool(_DMATH_START_RX.match(raw_k))
        prev_hit = (
            _sentence_anchor(stream, nds[k - 1], base_lo, chunk_hi, holes)
            if nds[k - 1]
            else None
        )
        if (
            starts_with_ph
            and prev_hit is not None
            and not (prev_ends_dmath and not starts_with_dmath)
        ):
            # 前导占位符特判：改锚上一句尾端，避免切点落到公式/引用之后；
            # 若上句以 [[DMATH_n]] 结尾而本句以非 DMATH 占位符开头，跳过以免吸入独立公式
            cuts[k] = prev_hit[1]
            continue
        if nds[k]:
            # 先推进至上句尾端并跳过排除空洞，防止重复前缀匹配回落到上一句内
            search_lo = (
                _skip_holes(prev_hit[1], holes)
                if prev_hit is not None and prev_hit[1] < chunk_hi
                else base_lo
            )
            hit = _sentence_anchor(stream, nds[k], search_lo, chunk_hi, holes)
            if hit is not None:
                cuts[k] = hit[0]
                continue
        cuts[k] = prev_hit[1] if prev_hit is not None else prev_cut

    # 单调性兜底
    for k in range(1, b_count):
        if cuts[k] < cuts[k - 1]:
            cuts[k] = cuts[k - 1]
        elif cuts[k] > chunk_hi:
            cuts[k] = chunk_hi

    # 统一几何标点对齐（回缩过冲 / 前推欠切 / 英文防断词）
    _snap_cuts_to_geom(raws, nds, cuts, stream, geom, holes)

    out: list[list[list[int]]] = []
    for k in range(b_count):
        a, b = cuts[k], cuts[k + 1]
        if b <= a:
            out.append([])
            continue
        if _DMATH_RX.search(raws[k]):
            prose_segs = _dmath_prose_segments(stream, raws[k], a, b)
            segs: list[tuple[int, int]] = []
            for ps, pe in prose_segs:
                segs.extend(_subtract_holes(ps, pe, holes))
        else:
            segs = []
            for sa, sb in _gap_split_bead_span(stream, nds[k], a, b):
                segs.extend(_subtract_holes(sa, sb, holes))
        min_start_geom: tuple[int, int] | None = None
        if k > 0 and cuts[k] > 0:
            prev_gp = _find_norm_pos(geom, cuts[k] - 1)
            if prev_gp is not None:
                min_start_geom = (prev_gp[0], prev_gp[1] + 1)
        end_bound_off = (
            cuts[k + 1]
            if k < b_count - 1
            else (next_chunk_lo if next_chunk_lo is not None else len(stream))
        )
        max_end_geom = _find_norm_pos(geom, end_bound_off)
        rects = _segments_to_rects(
            segs,
            geom,
            raw_src=raws[k],
            next_raw_src=raws[k + 1] if k + 1 < b_count else "",
            min_start_geom=min_start_geom,
            max_end_geom=max_end_geom,
        )
        out.append(rects)
    return out


__all__ = [
    "_TRAIL_PH_RX",
    "_find_anchor_pos",
    "_gap_split_bead_span",
    "_merge_intervals",
    "_snap_cuts_to_geom",
    "_tile_chunk_beads",
]
