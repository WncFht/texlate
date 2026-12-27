"""seqpos.sent_split — Stage 1 LaTeX 感知分句与 Stage 2 单调 DP 双语句级对位。

职责边界：
- Stage 1（``split_en_source`` / ``split_zh_source``）：在 ``dual.json`` 干净源串上做
  LaTeX 感知分句（保护 ``[[MATH_n]]`` / ``[[CITE_n]]`` / ``[[REF_n]]`` 占位符与行内数学，
  切分段首粗体/斜体/花括号行内小标题，支持 ``([[REF_n]]).[[MACRO_m]]`` 切分）。
- Stage 2（``align_chunk_sentences`` / ``_maybe_subsplit_enum``）：纯函数、零 LLM——
  同句数零强占位符 ID 冲突走 1:1 快路，否则执行单调 DP（长度比 + ``mergePenalty`` +
  精确占位符 ID 锚点 + 数字面奖励），并对长枚举句按严格同序/同数标记做子句后切分。
"""

from __future__ import annotations

import math
import re
from itertools import pairwise
from typing import TYPE_CHECKING

from texlate.compile.align.stream import _tex_strip
from texlate.core.nets import PH_RX
from texlate.core.text import is_cjk_cp

if TYPE_CHECKING:
    from collections.abc import Sequence

#: 长枚举句触发子句后切分的阈值
_ENUM_EN_WORDS = 35
_ENUM_ZH_CHARS = 65

#: 标签类缩写（通常接数字/引用，不切句）
_LABEL_ABBREVS = frozenset(
    {
        "fig",
        "figs",
        "eq",
        "eqs",
        "tab",
        "tabs",
        "sec",
        "secs",
        "app",
        "alg",
        "algs",
        "thm",
        "lem",
        "prop",
        "cor",
        "def",
        "defn",
        "rem",
        "ex",
        "vol",
        "pp",
        "p",
        "ch",
        "ref",
        "refs",
        "lst",
        "st",
        "dr",
        "mr",
        "mrs",
        "ms",
        "prof",
        "jr",
        "sr",
        "vs",
        "cf",
        "approx",
        "resp",
    }
)
#: 仅在后接数字时才视为标签缩写的易歧义普通词
_LABEL_ABBREVS_NUM_ONLY = frozenset({"no", "nos", "line", "lines"})
#: 非编号学术缩写（后续非大写句首时不切句）
_PROSE_ABBREVS = frozenset(
    {
        "e.g",
        "i.e",
        "etc",
        "viz",
        "ca",
        "al",
        "op.cit",
        "loc.cit",
        "w.r.t",
        "s.t",
        "resp",
        "cf",
    }
)

#: 强语义跨语占位符前缀（用于 1:1 冲突检测与 DP 锚点计分）
_ANCHOR_PH_RX = re.compile(
    r"\[\[(?:MATH|DMATH|EQ|CITE|REF|FIG|TAB|ALG|SEC|INLINE)[A-Z0-9_]*_\d+\]\]"
)
_INLINE_MATH_RX = re.compile(r"\$[^$]*\$|\\\([^)]*\\\)|\\\[[^\]]*\\\]")
_NUM_RX = re.compile(r"\d+(?:\.\d+)?")
_WORD_RX = re.compile(r"[A-Za-z]+")

#: 行内小标题（如 \textbf{Title.} / \emph{标题。} / {Title.}）
_EN_RUNIN_RX = re.compile(
    r"(?:\\(?:textbf|emph|textit|textsc|underline)\{[^{}\n]{1,120}[.!?]\}|\{[A-Z][^{}\n]{1,80}[.!?]\})"
)
_ZH_RUNIN_RX = re.compile(
    r"(?:\\(?:textbf|emph|textit|textsc|underline)\{[^{}\n]{1,120}[。！？!?]\}|\{[^{}\n]{1,80}[。！？!?]\})"
)
#: 句末闭合括号与引号
_EN_CLOSERS = frozenset(")]}\"'”’")
_ZH_CLOSERS = frozenset("”’」』》）】)]}\"'")
#: 句末标点后紧接时允许直接切分的占位符前缀或宏（不含 CITE/REF，避免尾注剥离至下句）
_POST_PUNCT_PH_RX = re.compile(r"^\[\[(?:MACRO|CMD|DMATH|MATH)_\d+\]\]")
_POST_PUNCT_CMD_RX = re.compile(r"^\\(?:textbf|emph|textit|textsc|section)")
#: 紧贴句末标点后的尾随引用/交叉引用（归属前句，不切至下句）
_TRAIL_REF_RX = re.compile(
    r"(?:\[\[(?:CITE|REF)_\d+\]\]|\\(?:cite[a-zA-Z*]*|ref|eqref|pageref|autoref|cref|Cref)\{[^{}\n]*\})+"
)
#: 句首引用占位符（空白分隔且其后非闭合括号时作为新句起点）
_SENT_START_REF_RX = re.compile(r"^\[\[(?:CITE|REF)_\d+\]\]")

#: DP 允许的单调合并步长
_DP_MOVES: tuple[tuple[int, int], ...] = (
    (1, 1),
    (1, 2),
    (2, 1),
    (1, 3),
    (3, 1),
    (2, 2),
    (1, 4),
    (4, 1),
)
#: 枚举后切分模式（按优先级顺序）
_ENUM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\((?:ix|iv|viii|vii|vi|v|iii|ii|i|x)\)"),
    re.compile(r"\((?:[1-9]|10)\)"),
    re.compile(r"\([a-h]\)"),
)

# ---------------------------------------------------------------- Stage 1: 分句


def _protected_spans(text: str) -> list[tuple[int, int]]:
    """收集 ``[[...]]`` 占位符与行内/行间数学的保护区间（内部禁止切句）。"""
    spans: list[tuple[int, int]] = []
    for rx in (PH_RX, _INLINE_MATH_RX):
        spans.extend((m.start(), m.end()) for m in rx.finditer(text))
    if not spans:
        return spans
    spans.sort()
    merged: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _build_protected_mask(text: str) -> bytearray:
    mask = bytearray(len(text))
    for s, e in _protected_spans(text):
        mask[s:e] = b"\x01" * (e - s)
    return mask


def _trim_span(text: str, s: int, e: int) -> tuple[int, int] | None:
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    return (s, e) if e > s else None


def _prev_token_before_dot(text: str, dot_pos: int) -> str:
    j = dot_pos - 1
    while j >= 0 and (text[j].isalpha() or text[j] == "."):
        j -= 1
    return text[j + 1 : dot_pos]


def _is_en_abbrev_dot(text: str, dot_pos: int, next_non_ws: str) -> bool:  # noqa: C901, PLR0911 -- 学术缩写/小数/首字母阶梯判定
    """判断英文 ``.`` 是否属于小数、版本号、缩写或首字母缩写。"""
    prev_ch = text[dot_pos - 1] if dot_pos > 0 else ""
    next_ch = text[dot_pos + 1] if dot_pos + 1 < len(text) else ""
    # 小数 / 版本号 / 域名（如 3.14 / v1.2 / github.com）
    if prev_ch.isdigit() and next_ch.isdigit():
        return True
    if prev_ch.isalpha() and next_ch.islower() and dot_pos + 1 < len(text):
        # 例如 github.com 或 e.g. 内部
        if next_ch in ("g", "e") and text[
            max(0, dot_pos - 1) : dot_pos + 3
        ].lower() in (
            "e.g.",
            "i.e.",
        ):
            return True
        if prev_ch.islower() and not text[dot_pos + 1].isspace():
            return True
    tok = _prev_token_before_dot(text, dot_pos).lower()
    if not tok:
        return False
    # 省略号 '...' 不切前半
    if dot_pos + 1 < len(text) and text[dot_pos + 1] == ".":
        return True
    # 已知标签缩写（Fig. / Eq. / Sec. / Tab. 等）；易歧义词仅在后接数字时抑制切句
    if tok in _LABEL_ABBREVS:
        return True
    if tok in _LABEL_ABBREVS_NUM_ONLY:
        return bool(next_non_ws and next_non_ws.isdigit())
    # e.g. / i.e. / etc. / et al. 等学术缩写
    last_part = tok.rsplit(".", 1)[-1]
    if tok in _PROSE_ABBREVS or (
        last_part == "al"
        and text[max(0, dot_pos - 6) : dot_pos].lower().endswith("et al")
    ):
        # etc. / et al. 后接大写句首时放行切句；e.g. / i.e. / w.r.t. / s.t. 保守不切
        if tok in ("e.g", "i.e", "w.r.t", "s.t"):
            return True
        return not (next_non_ws and next_non_ws.isupper())
    # 单大写字母姓名缩写（如 J. Smith）
    return len(tok) == 1 and tok.isupper()


def _starts_sent_cite(tail: str) -> bool:
    """判断空白后的 ``tail`` 是否为句首引用（排除 ``(see e.g. [[CITE_20]]).`` 等闭合尾）。"""
    m = _SENT_START_REF_RX.match(tail)
    if m is None:
        return False
    after = tail[m.end() :].lstrip()
    return bool(after) and after[0] not in ")]}"


def split_en_source(text: str, kind: str = "para") -> list[tuple[int, int]]:  # noqa: C901, PLR0912, PLR0915 -- 英文分句状态机单函数内聚
    """LaTeX 感知英文分句 → ``dual.json`` 源串内的 ``(start, end)`` 字符区间列表。"""
    trimmed = _trim_span(text, 0, len(text))
    if trimmed is None:
        return []
    if kind in ("section_title", "table_text", "bibitem") or "[[BIB_" in text:
        return [trimmed]

    prot = _build_protected_mask(text)
    spans: list[tuple[int, int]] = []
    start = trimmed[0]
    end_limit = trimmed[1]

    # 切分段首 run-in heading（如 \textbf{Title.}）
    rm = _EN_RUNIN_RX.match(text, start, end_limit)
    if rm is not None:
        spans.append((rm.start(), rm.end()))
        start = rm.end()
        while start < end_limit and text[start].isspace():
            start += 1

    i = start
    while i < end_limit:
        ch = text[i]
        if prot[i] or ch not in ".!?":
            i += 1
            continue
        # 吞并连续标点（如 ?! / ...）
        p_end = i + 1
        while p_end < end_limit and not prot[p_end] and text[p_end] in ".!?":
            p_end += 1
        # 吞并句末闭合括号/引号（如 `([[REF_784]]).`）
        c_end = p_end
        while c_end < end_limit and not prot[c_end] and text[c_end] in _EN_CLOSERS:
            c_end += 1
        # 紧贴句末标点的尾随引用（如 `this.[[CITE_1]] Next.`）并入前句后再判切句
        trm = _TRAIL_REF_RX.match(text, c_end, end_limit)
        if trm is not None:
            c_end = trm.end()
            while c_end < end_limit and not prot[c_end] and text[c_end] in _EN_CLOSERS:
                c_end += 1
        # 跳过空白看下一有效字符
        ws_end = c_end
        while ws_end < end_limit and text[ws_end].isspace():
            ws_end += 1
        has_ws = ws_end > c_end
        tail = text[ws_end:end_limit]
        next_ch = tail[0] if tail else ""

        if ch == "." and _is_en_abbrev_dot(text, i, next_ch):
            i = c_end
            continue

        # 决定是否合法切句
        do_split = False
        if not next_ch:
            do_split = True
        elif has_ws:
            if (
                next_ch.isupper()
                or is_cjk_cp(ord(next_ch))
                or next_ch in "\"'“‘("
                or bool(_POST_PUNCT_PH_RX.match(tail))
                or bool(_POST_PUNCT_CMD_RX.match(tail))
                or _starts_sent_cite(tail)
                or bool(_EN_RUNIN_RX.match(text, ws_end, end_limit))
            ):
                do_split = True
        # 紧接无空白：允许 [[MACRO_...]] / [[CMD_...]] / \macro / CJK / 闭括号后大写
        elif (
            bool(_POST_PUNCT_PH_RX.match(tail))
            or bool(_POST_PUNCT_CMD_RX.match(tail))
            or is_cjk_cp(ord(next_ch))
            or (c_end > p_end and next_ch.isupper())
        ):
            do_split = True

        if do_split:
            seg = _trim_span(text, start, c_end)
            if seg is not None:
                spans.append(seg)
            start = ws_end
            # 若新句起点本身又是 run-in heading，则继续切分
            rm2 = _EN_RUNIN_RX.match(text, start, end_limit)
            if rm2 is not None and rm2.end() < end_limit:
                spans.append((rm2.start(), rm2.end()))
                start = rm2.end()
                while start < end_limit and text[start].isspace():
                    start += 1
                i = start
                continue
            i = start
            continue
        i = c_end

    if start < end_limit:
        seg = _trim_span(text, start, end_limit)
        if seg is not None:
            spans.append(seg)
    return spans or [trimmed]


def split_zh_source(text: str, kind: str = "para") -> list[tuple[int, int]]:  # noqa: C901, PLR0912, PLR0915 -- 中文分句状态机单函数内聚
    """LaTeX 感知中文分句 → ``dual.json`` 源串内的 ``(start, end)`` 字符区间列表。"""
    trimmed = _trim_span(text, 0, len(text))
    if trimmed is None:
        return []
    # bibitem / [[BIB_ / section_title / table_text 整块成 1 句
    if kind in ("section_title", "table_text", "bibitem") or "[[BIB_" in text:
        return [trimmed]

    prot = _build_protected_mask(text)
    spans: list[tuple[int, int]] = []
    start = trimmed[0]
    end_limit = trimmed[1]

    rm = _ZH_RUNIN_RX.match(text, start, end_limit)
    if rm is not None:
        spans.append((rm.start(), rm.end()))
        start = rm.end()
        while start < end_limit and text[start].isspace():
            start += 1

    i = start
    while i < end_limit:
        ch = text[i]
        if prot[i]:
            i += 1
            continue
        is_cjk_end = ch in "。！？"
        is_ascii_end = ch in ".!?"
        if not is_cjk_end and not is_ascii_end:
            i += 1
            continue
        p_end = i + 1
        while p_end < end_limit and not prot[p_end] and text[p_end] in "。！？.!?":
            p_end += 1
        c_end = p_end
        while c_end < end_limit and not prot[c_end] and text[c_end] in _ZH_CLOSERS:
            c_end += 1
        # 紧贴句末标点的尾随引用（如 `结果如上。[[CITE_1]]下一句。`）归入前句；
        # 若引用后接空白（如 `。[[CITE_49]] 批判性地…` 的 \citet 句首），保留至下句
        trm = _TRAIL_REF_RX.match(text, c_end, end_limit)
        if trm is not None and (
            trm.end() >= end_limit or not text[trm.end()].isspace()
        ):
            c_end = trm.end()
            while c_end < end_limit and not prot[c_end] and text[c_end] in _ZH_CLOSERS:
                c_end += 1
        ws_end = c_end
        while ws_end < end_limit and text[ws_end].isspace():
            ws_end += 1
        tail = text[ws_end:end_limit]
        next_ch = tail[0] if tail else ""

        if is_ascii_end:
            if ch == "." and _is_en_abbrev_dot(text, i, next_ch):
                i = c_end
                continue
            has_ws = ws_end > c_end
            allow_ascii = (
                not next_ch
                or is_cjk_cp(ord(next_ch))
                or bool(_POST_PUNCT_PH_RX.match(tail))
                or bool(_POST_PUNCT_CMD_RX.match(tail))
                or (has_ws and next_ch.isupper())
                or (c_end > p_end and next_ch.isupper())
            )
            if not allow_ascii:
                i = c_end
                continue

        seg = _trim_span(text, start, c_end)
        if seg is not None:
            spans.append(seg)
        start = ws_end
        rm2 = _ZH_RUNIN_RX.match(text, start, end_limit)
        if rm2 is not None and rm2.end() < end_limit:
            spans.append((rm2.start(), rm2.end()))
            start = rm2.end()
            while start < end_limit and text[start].isspace():
                start += 1
            i = start
            continue
        i = start

    if start < end_limit:
        seg = _trim_span(text, start, end_limit)
        if seg is not None:
            spans.append(seg)
    return spans or [trimmed]


# ---------------------------------------------------------------- Stage 2: 句对位


def _anchor_ph_ids(s: str) -> set[str]:
    return set(_ANCHOR_PH_RX.findall(s))


def _num_tokens(s: str) -> set[str]:
    return set(_NUM_RX.findall(PH_RX.sub(" ", s)))


def _en_eff_len(s: str) -> float:
    plain = _tex_strip(s)
    return max(1.0, float(len(plain.strip())))


def _zh_eff_len(s: str) -> float:
    plain = _tex_strip(s).strip()
    cjk = sum(1 for ch in plain if is_cjk_cp(ord(ch)))
    other = len(plain) - cjk
    # 经验换算：1 个汉字的信息量近似 2.8 个英文字符
    return max(1.0, cjk * 2.8 + other)


def _merge_penalty(de: int, dz: int) -> float:
    if de == 1 and dz == 1:
        return 0.0
    if de == 2 and dz == 2:  # noqa: PLR2004
        return 0.85
    return 0.15 * (de + dz - 2)


def _has_cross_id_conflict(en_sents: Sequence[str], zh_sents: Sequence[str]) -> bool:
    """检查同索引 1:1 序列是否存在跨句强占位符 ID 错位。"""
    n = len(en_sents)
    en_ids = [_anchor_ph_ids(s) for s in en_sents]
    zh_ids = [_anchor_ph_ids(s) for s in zh_sents]
    for i in range(n):
        for pid in en_ids[i]:
            for j in range(n):
                if j != i and pid in zh_ids[j] and pid not in zh_ids[i]:
                    return True
        for pid in zh_ids[i]:
            for j in range(n):
                if j != i and pid in en_ids[j] and pid not in en_ids[i]:
                    return True
    return False


def align_chunk_sentences(  # noqa: C901 -- 1:1 快路与单调 DP 回溯紧密内聚
    en_sents: Sequence[str],
    zh_sents: Sequence[str],
) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """将单块的双语句子序列单调对齐为 ``[((e0, e1), (z0, z1)), ...]``。

    纯函数、零 LLM、可插拔替换：
    - 同句数且零跨句占位符 ID 冲突 → 1:1 快路；
    - 否则执行单调 DP（长度比 + ``mergePenalty`` + 精确占位符 ID 锚点 + 数字奖励）。
    """
    ne, nz = len(en_sents), len(zh_sents)
    if ne == 0 or nz == 0:
        return []
    if ne == nz and not _has_cross_id_conflict(en_sents, zh_sents):
        return [((i, i + 1), (i, i + 1)) for i in range(ne)]

    en_lens = [_en_eff_len(s) for s in en_sents]
    zh_lens = [_zh_eff_len(s) for s in zh_sents]
    en_ids = [_anchor_ph_ids(s) for s in en_sents]
    zh_ids = [_anchor_ph_ids(s) for s in zh_sents]
    en_nums = [_num_tokens(s) for s in en_sents]
    zh_nums = [_num_tokens(s) for s in zh_sents]

    tot_e = sum(en_lens) or 1.0
    tot_z = sum(zh_lens) or 1.0
    ratio_scale = tot_e / tot_z

    inf = 1e18
    dp = [[inf] * (nz + 1) for _ in range(ne + 1)]
    back: list[list[tuple[int, int] | None]] = [
        [None] * (nz + 1) for _ in range(ne + 1)
    ]
    dp[0][0] = 0.0

    for i in range(ne + 1):
        for j in range(nz + 1):
            cur = dp[i][j]
            if cur >= inf * 0.5:
                continue
            for de, dz in _DP_MOVES:
                ni, nj = i + de, j + dz
                if ni > ne or nj > nz:
                    continue
                le = sum(en_lens[i:ni])
                lz = sum(zh_lens[j:nj]) * ratio_scale
                log_r = math.log(max(le, 1.0) / max(lz, 1.0))
                len_cost = min(6.0, log_r * log_r * 1.8)
                e_id = set().union(*en_ids[i:ni])
                z_id = set().union(*zh_ids[j:nj])
                inter = len(e_id & z_id)
                symdiff = len(e_id ^ z_id)
                ph_cost = -3.0 * inter + 2.5 * symdiff
                e_num = set().union(*en_nums[i:ni])
                z_num = set().union(*zh_nums[j:nj])
                num_bonus = -min(1.5, 0.5 * len(e_num & z_num))
                cost = cur + len_cost + _merge_penalty(de, dz) + ph_cost + num_bonus
                if cost < dp[ni][nj]:
                    dp[ni][nj] = cost
                    back[ni][nj] = (de, dz)

    # 若步长集合无法精确抵达终点（极短/极长偏态比），退化为单 bead 整块对齐
    if back[ne][nz] is None:
        return [((0, ne), (0, nz))]

    pairs: list[tuple[tuple[int, int], tuple[int, int]]] = []
    i, j = ne, nz
    while i > 0 or j > 0:
        mv = back[i][j]
        if mv is None:
            return [((0, ne), (0, nz))]
        de, dz = mv
        pairs.append(((i - de, i), (j - dz, j)))
        i -= de
        j -= dz
    pairs.reverse()
    return pairs


def _split_by_positions(
    text: str, base_off: int, cuts: list[int]
) -> list[tuple[int, int]] | None:
    """按相对 ``text`` 的切点列表产出去空白后的绝对区间列表。"""
    pts = [0, *cuts, len(text)]
    out: list[tuple[int, int]] = []
    for a, b in pairwise(pts):
        seg = _trim_span(text, a, b)
        if seg is None:
            return None
        out.append((base_off + seg[0], base_off + seg[1]))
    return out


def _maybe_subsplit_enum(
    en_text: str,
    en_span: tuple[int, int],
    zh_text: str,
    zh_span: tuple[int, int],
) -> list[tuple[tuple[int, int], tuple[int, int]]] | None:
    """仅当双侧为长句且具有严格同序/同数枚举标记时，细分为子句对。"""
    es = en_text[en_span[0] : en_span[1]]
    zs = zh_text[zh_span[0] : zh_span[1]]
    en_words = len(_WORD_RX.findall(PH_RX.sub(" ", es)))
    zh_chars = sum(1 for ch in zs if is_cjk_cp(ord(ch)))
    if en_words <= _ENUM_EN_WORDS and zh_chars <= _ENUM_ZH_CHARS:
        return None

    e_prot = _build_protected_mask(es)
    z_prot = _build_protected_mask(zs)

    # 1) 编号枚举：(i)/(ii)/(iii)、(1)/(2)/(3)、(a)/(b)/(c)
    for rx in _ENUM_PATTERNS:
        em = [m for m in rx.finditer(es) if not e_prot[m.start()]]
        zm = [m for m in rx.finditer(zs) if not z_prot[m.start()]]
        if (
            len(em) >= 2  # noqa: PLR2004
            and [m.group(0) for m in em] == [m.group(0) for m in zm]
        ):
            e_cuts = [m.start() for m in em]
            z_cuts = [m.start() for m in zm]
            # 若第一个标记前无实质前缀，跳过 0 位置避免空首段
            if e_cuts[0] == 0 or z_cuts[0] == 0:
                if e_cuts[0] == 0 and z_cuts[0] == 0:
                    e_cuts = e_cuts[1:]
                    z_cuts = z_cuts[1:]
                else:
                    continue
            e_parts = _split_by_positions(es, en_span[0], e_cuts)
            z_parts = _split_by_positions(zs, zh_span[0], z_cuts)
            if e_parts and z_parts and len(e_parts) == len(z_parts):
                return list(zip(e_parts, z_parts, strict=True))

    # 2) 等数量分号枚举
    e_semi = [i + 1 for i, ch in enumerate(es) if ch == ";" and not e_prot[i]]
    z_semi = [i + 1 for i, ch in enumerate(zs) if ch in "；;" and not z_prot[i]]
    if len(e_semi) >= 2 and len(e_semi) == len(z_semi):  # noqa: PLR2004
        e_parts = _split_by_positions(es, en_span[0], e_semi)
        z_parts = _split_by_positions(zs, zh_span[0], z_semi)
        if e_parts and z_parts and len(e_parts) == len(z_parts):
            return list(zip(e_parts, z_parts, strict=True))
    return None


def sentence_groups(
    en: str, zh: str, kind: str = "para"
) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """返回一个译块内的双语句组，供各排版路径复用。

    两侧都是原始输入串的 Python 字符半开区间。缺失侧记作 (0, 0)。
    枚举细分与句子合并在此完成，页面位置由调用方独立解析。
    """
    english = split_en_source(en, kind)
    chinese = split_zh_source(zh, kind)
    if not english:
        return [((0, 0), span) for span in chinese]
    if not chinese:
        return [(span, (0, 0)) for span in english]

    aligned = align_chunk_sentences(
        [en[a:b] for a, b in english],
        [zh[a:b] for a, b in chinese],
    )
    groups = []
    for (e0, e1), (z0, z1) in aligned:
        e_span = (english[e0][0], english[e1 - 1][1])
        z_span = (chinese[z0][0], chinese[z1 - 1][1])
        subdivisions = _maybe_subsplit_enum(en, e_span, zh, z_span)
        if subdivisions is None:
            groups.append((e_span, z_span))
        else:
            groups.extend(subdivisions)
    return groups


__all__ = [
    "_is_en_abbrev_dot",
    "_maybe_subsplit_enum",
    "align_chunk_sentences",
    "sentence_groups",
    "split_en_source",
    "split_zh_source",
]
