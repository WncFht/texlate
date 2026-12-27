"""seqpos.sentmap — 零 LLM 三阶段句级双语对位与连续密铺几何生成。

架构三阶段：
- Stage 1（``split_en_source`` / ``split_zh_source``）：在 ``dual.json`` 干净源串上做
  LaTeX 感知分句（保留 ``[[MATH_n]]``/``[[CITE_n]]``/``[[REF_n]]`` 占位符，切分
  段首粗体/斜体/花括号行内小标题，支持 ``([[REF_n]]).[[MACRO_m]]`` 切分）。
- Stage 2（``align_chunk_sentences``）：纯可插拔句级对位——同句数零占位符 ID 冲突
  走 1:1 快路，否则走单调 DP（长度比 + ``mergePenalty`` + 精确占位符 ID 锚点 +
  数字面奖励），并对长枚举句按严格一致的 ``(i)/(ii)/(iii)`` / ``(1)/(2)/(3)`` /
  ``(a)/(b)/(c)`` 或同数分号做子句后切分。
- Stage 3（``build_sentmap``）：在精修的 ``[chunk_lo, chunk_hi)`` 内扣除跨页浮动体
  空洞（Exclusion Holes），守卫 ``[[DMATH_n]]`` 巨型独立公式块，按 ``LineGeom``
  连续密铺并钳位纵高至 ``prose_y0 ± 0.25*prose_h``，输出 ``0..10000`` 整数矩形。
"""

from __future__ import annotations

import math
import re
from difflib import SequenceMatcher
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from texlate.compile.align.stream import (
    CharStreamGeom,
    LineGeom,
    _norm_chars,
    _tex_strip,
)
from texlate.core.nets import PH_RX
from texlate.core.text import is_cjk_cp

if TYPE_CHECKING:
    from collections.abc import Sequence

#: 输出 JSON 契约版本
SENTMAP_VERSION = 1

#: 矩形整数缩放因子（0..10000 对应 0%..100%）
_SCALE = 10000
#: 单行纵高相对正文包络的允许溢出比例
_PROSE_PAD = 0.25
#: 首句前吸开引号/括号数上限；末句后吸标点数上限
_LEAD_OPEN_MAX = 2
_TRAIL_PUNCT_MAX = 4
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
_DMATH_RX = re.compile(r"\[\[DMATH_\d+\]\]")
_DMATH_START_RX = re.compile(r"^\[\[DMATH_\d+\]\]")
_DMATH_END_RX = re.compile(r"\[\[DMATH_\d+\]\][\s.,;:!?。，；：！？]*$")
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
#: 首/末句吸附符号集合
_OPEN_QUOTES = frozenset("“‘「『《（「([\"'")
_TRAIL_PUNCT = frozenset(".,;:!?。，；：！？…”’」』》）)]}")
#: 句末标点后紧接时允许直接切分的占位符前缀或宏（不含 CITE/REF，避免尾注剥离至下句）
_POST_PUNCT_PH_RX = re.compile(r"^\[\[(?:MACRO|CMD|DMATH|MATH)_\d+\]\]")
_POST_PUNCT_CMD_RX = re.compile(r"^\\(?:textbf|emph|textit|textsc|section)")
#: 紧贴句末标点后的尾随引用/交叉引用（归属前句，不切至下句）
_TRAIL_REF_RX = re.compile(
    r"(?:\[\[(?:CITE|REF)_\d+\]\]|\\(?:cite[a-zA-Z*]*|ref|eqref|pageref|autoref|cref|Cref)\{[^{}\n]*\})+"
)
#: 句首引用占位符（空白分隔且其后非闭合括号时作为新句起点）
_SENT_START_REF_RX = re.compile(r"^\[\[(?:CITE|REF)_\d+\]\]")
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


# ---------------------------------------------------------------- Stage 3: 连续密铺


def _fuzzy_anchor_pos(
    stream: str, nd: str, lo: int, hi: int, *, from_end: bool
) -> tuple[int, int] | None:
    """在有界窗口内用 ``SequenceMatcher`` 定位模糊锚（``from_end=True`` 从尾端扫）。"""
    win_len = max(len(nd) * 3 + 64, 512)
    win_lo = max(lo, hi - win_len) if from_end else lo
    win_hi = hi if from_end else min(hi, lo + win_len)
    if win_hi <= win_lo:
        return None
    sm = SequenceMatcher(None, stream[win_lo:win_hi], nd, autojunk=False)
    bl = [b for b in sm.get_matching_blocks() if b.size >= min(4, len(nd))]
    if bl and sum(b.size for b in bl) / len(nd) >= 0.55:  # noqa: PLR2004
        s0 = max(lo, win_lo + bl[0].a - bl[0].b)
        e0 = min(hi, win_lo + bl[-1].a + bl[-1].size)
        if e0 > s0:
            return s0, e0
    return None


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
                return j2, min(hi, j2 + len(nd))
    return _fuzzy_anchor_pos(stream, nd, lo, hi, from_end=from_end)


def _refine_chunk_span(  # noqa: PLR0913, PLR0917 -- 显式流区间与边界约束参数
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

    # 吸收最多 4 个句末/闭合标点
    taken = 0
    while (
        end_k + 1 < lim
        and taken < _TRAIL_PUNCT_MAX
        and e_lg.chars[end_k + 1].c in _TRAIL_PUNCT
    ):
        end_k += 1
        taken += 1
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


def _gap_split_bead_span(stream: str, nd: str, a: int, b: int) -> list[tuple[int, int]]:
    """当单句跨距远大于其规范化长度时，按前后缀锚切开中间未挖空杂区。"""
    if len(nd) < 8 or b - a <= max(2 * len(nd) + 64, 160):  # noqa: PLR2004
        return [(a, b)]
    probe = min(24, len(nd) // 2)
    pre_nd = nd[:probe]
    suf_nd = nd[-probe:]
    pre_hi = min(b, a + max(len(pre_nd) * 2 + 48, 96))
    suf_lo = max(a, b - max(len(suf_nd) * 2 + 48, 96))
    pre_hit = _find_anchor_pos(stream, pre_nd, a, pre_hi)
    suf_hit = _find_anchor_pos(stream, suf_nd, suf_lo, b, from_end=True)
    if (
        pre_hit is not None
        and suf_hit is not None
        and suf_hit[0] - pre_hit[1] > max(len(nd), 40)
    ):
        left_lo = a if pre_hit[0] - a <= 24 else pre_hit[0]  # noqa: PLR2004
        right_hi = b if b - suf_hit[1] <= 24 else suf_hit[1]  # noqa: PLR2004
        return [(left_lo, pre_hit[1]), (suf_hit[0], right_hi)]
    return [(a, b)]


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
            _find_anchor_pos(stream, nds[k - 1], base_lo, chunk_hi)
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
            hit = _find_anchor_pos(stream, nds[k], search_lo, chunk_hi)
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


def _refine_and_holes(  # noqa: C901, PLR0913 -- 显式可选 trusted_seqs 与 exact_ivs 参数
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
    for idx, seq in enumerate(ordered_seqs):
        ivs = ex_ivs.get(seq)
        if ivs:
            # 编译器 /TLXC 精确给出的跨页连续区间：首尾直取，区间缝隙（如脚注/浮动体）直作排除洞
            refined[seq] = (ivs[0][0], ivs[-1][1])
            gaps = [
                (ivs[i][1], ivs[i + 1][0])
                for i in range(len(ivs) - 1)
                if ivs[i + 1][0] > ivs[i][1]
            ]
            if gaps:
                holes_by_seq[seq] = gaps
            continue
        rlo, rhi = raw_spans[seq]
        # 既防止尾锚缺失吞入后续正文块，又保留跨页正文块越过浮动体续接的能力
        max_bound = _next_non_float_bound(
            ordered_seqs, idx, raw_spans, f_seqs, len(stream)
        )
        chunk = chunks_by_seq.get(seq) or {}
        txt = str(chunk.get(side) or "")
        kind = str(chunk.get("kind") or "para")
        nd_full = _norm_chars(_tex_strip(txt))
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
        if seq in ex_ivs:
            continue
        clen = chi - clo
        inner: list[tuple[int, int]] = []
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
