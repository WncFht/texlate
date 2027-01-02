r"""译文侧预处理与单遍 ``TexMask`` + ``SpanLedger`` 后处理修复链。

仅在有译文时启用；identity 路径保持逐字节不变。
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right, insort
from typing import TYPE_CHECKING, Final

from texlate.core.texscan import TexMask, needs_seam_space
from texlate.core.text import CJK_RANGES, apply_edits, apply_edits_mapped, is_cjk_cp
from texlate.latex.chars import match_brace, match_bracket, ws_skip
from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import REGISTRY, CmdFlags

if TYPE_CHECKING:
    from collections.abc import Mapping

    from texlate.latex.model import ScanResult, Span

#: 展示数学邻接段后前导标点匹配与折入映射（供 ``core.py`` 与 ``emit.py`` 共享）。
POST_DMATH_LEAD_RX: Final = re.compile(r"([ \t]*(?:\n[ \t]*)?)([，。；：、,.;:]+)")
DMATH_PUNCT_MAP: Final[dict[str, str]] = {
    "。": ".",
    "，": ",",
    "；": ";",
    ".": ".",
    ",": ",",
    ";": ";",
}

_CJK_RX = re.compile(
    r"(\\[a-zA-Z@]+\*?)(?=["
    + "".join(f"{chr(lo)}-{chr(hi)}" if lo != hi else chr(lo) for lo, hi in CJK_RANGES)
    + "])"
)
_CJK_PUNCT_RIGHT = "，。、；：？！’”）】》〉」』〕〗"
# 断 xeCJK CheckFullRight 前瞻，防展开伪环境 \end<env> 报错；排除 \n\n 段界
_CJK_PUNCT_CLOSE_RX = re.compile(
    r"[" + _CJK_PUNCT_RIGHT + r"](?=[ \t]*(?:\n[ \t]*)?\\(?:end\{|\)|\]))"
)
_DBL_BRACE_ARG_RX = re.compile(
    r"\\(?:citealp|citep|citet|autoref|eqref|pageref|nameref|footref"
    r"|footnote|label|cref|Cref|cite|ref)\*?[ \t]*(?P<open>\{\s*)\{[^{}]*\}(?P<close>\s*\})"
)
_CJK_MACRO_RX = re.compile(
    r"\\(?:cite[a-z*]*|mbox|(?:cref|Cref|ref|eqref)\*?)(?![a-zA-Z@])"
)
_CJK_MIXED_PAREN_RX = re.compile(
    r"\(([A-Za-z0-9][A-Za-z0-9.,\-\u2013\u2014~ ]{0,15})）"
    r"|（([A-Za-z0-9][A-Za-z0-9.,\-\u2013\u2014~ ]{0,15})\)"
)
# \relax 防 TeX 继续向前扫描 plus/minus
_CJK_PUNCT_BREAK_GLUE = r"\hskip 0pt\relax"
_CJK_PUNCT_MACRO_BREAK_RX = re.compile(
    r"[、；，。：](?=\\(?:texttt|textbf|textit|emph|url|nolinkurl|path|code|textsf|textsc)(?![a-zA-Z@]))"
    r"|、(?=[A-Za-z0-9])"
)

_NO_BREAK_REF_CMDS: Final[frozenset[str]] = frozenset(
    {
        "url",
        "nolinkurl",
        "path",
        "label",
        "includegraphics",
        "ref",
        "eqref",
        "cref",
        "Cref",
        "autoref",
        "pageref",
        "nameref",
        "crefrange",
        "Crefrange",
        "labelcref",
        "labelpageref",
        "refeq",
    }
)
# 书签/PDF 字符串及 URL/标签/引用/图片参数区跳过零宽胶水注入（\href 仅遮首参 URL 组）
_PDFSTRING_MACRO_BRACES: dict[str, int] = {
    "shorttitle": 1,
    "titlerunning": 1,
    "authorrunning": 1,
    **{
        n: max(1, sum(1 for p in e.spec if p.kind.value in ("m", "v")))
        for n in (
            REGISTRY.cmds_with(CmdFlags.MOVING_CTX)
            | {
                "paragraph",
                "subparagraph",
                "hypersetup",
                "texorpdfstring",
                "pdfbookmark",
            }
        )
        if (e := REGISTRY.lookup_cmd(n)) is not None
        and n
        not in (
            "caption",
            "subcaption",
            "subcaptionbox",
            "captionof",
            "tablecaption",
            "thanks",
        )
    },
    **{
        n: max(1, sum(1 for p in e.spec if p.kind.value in ("m", "v")))
        for n, e in REGISTRY.commands.items()
        if n in _NO_BREAK_REF_CMDS or (e.policy == "key" and "cite" in n.lower())
    },
    "href": 1,
}
_PDFSTRING_MACRO_RX = re.compile(
    r"\\(?P<name>"
    + "|".join(sorted(_PDFSTRING_MACRO_BRACES, key=len, reverse=True))
    + r"|pdfstringdef)\*?(?![a-zA-Z@])"
)


def _scan_macro_end(masked: str, start: int) -> int | None:
    i, n = start, len(masked)
    while i < n and masked[i] == "[":
        nxt = match_bracket(masked, i, verbatim=True)
        if nxt is None:
            return None
        i = nxt
    if i >= n or masked[i] != "{":
        return None
    return match_brace(masked, i, verbatim=True)


def _space_run_before(s: str, masked: str, pos: int) -> tuple[int, int] | None:
    start = pos
    while start > 0 and masked[start - 1] == s[start - 1] and s[start - 1] in " \t~":
        start -= 1
    if (
        start < pos
        and start > 0
        and masked[start - 1] == s[start - 1]
        and is_cjk_cp(ord(s[start - 1]))
    ):
        return (start, pos)
    return None


def _space_run_after(s: str, masked: str, pos: int) -> tuple[int, int] | None:
    end, n = pos, len(masked)
    while end < n and masked[end] == s[end] and s[end] in " \t~":
        end += 1
    if end > pos and end < n and masked[end] == s[end] and is_cjk_cp(ord(s[end])):
        return (pos, end)
    return None


def _skip_delimited_seq(masked: str, pos: int, open_ch: str, count: int | None) -> int:
    n = len(masked)
    done = 0
    while pos < n and masked[pos] == open_ch and (count is None or done < count):
        nxt = (
            match_bracket(masked, pos, verbatim=True)
            if open_ch == "["
            else match_brace(masked, pos, verbatim=True)
        )
        if nxt is None:
            return n
        pos = ws_skip(masked, nxt)
        done += 1
    return pos


def _scan_pdfstring_args_end(masked: str, name: str, start: int) -> int | None:
    n = len(masked)
    pos = ws_skip(masked, start)
    if name == "pdfstringdef" and pos < n and masked[pos] == "\\":
        pos += 1
        while pos < n and (masked[pos].isalpha() or masked[pos] == "@"):
            pos += 1
        pos = ws_skip(masked, pos)
    n_braces = 1 if name == "pdfstringdef" else _PDFSTRING_MACRO_BRACES[name]
    arg_start = pos
    pos = _skip_delimited_seq(masked, pos, "[", None)
    pos = _skip_delimited_seq(masked, pos, "{", n_braces)
    return min(pos, n) if pos > arg_start else None


def _mask_pdfstring_args(masked: str, s: str) -> str:
    out: list[str] | None = None
    for m in _PDFSTRING_MACRO_RX.finditer(masked):
        if masked[m.start() : m.end()] != s[m.start() : m.end()]:
            continue
        end = _scan_pdfstring_args_end(masked, m.group("name"), m.end())
        if end is None:
            continue
        if out is None:
            out = list(masked)
        out[m.end() : end] = ["\x00"] * (end - m.end())
    return "".join(out) if out is not None else masked


# ---------------------------------------------------------------- 编辑收集（共享单次 TexMask）


def _edits_dblbrace(tm: TexMask) -> list[tuple[int, int, str]]:
    if "{" not in tm.raw:
        return []
    edits: list[tuple[int, int, str]] = []
    for m in _DBL_BRACE_ARG_RX.finditer(tm.masked):
        lo_o, hi_o = m.span("open")
        if tm.raw[lo_o:hi_o] == tm.masked[lo_o:hi_o]:
            edits.append((lo_o, hi_o, ""))
        else:
            edits.append((lo_o, lo_o + 1, ""))
        lo_c, hi_c = m.span("close")
        if tm.raw[lo_c:hi_c] == tm.masked[lo_c:hi_c]:
            edits.append((lo_c, hi_c, ""))
        else:
            edits.append((hi_c - 1, hi_c, ""))
    return edits


def _edits_cjk_macro_space(tm: TexMask) -> list[tuple[int, int, str]]:
    s = tm.raw
    if "\\" not in s or (" " not in s and "\t" not in s and "~" not in s):
        return []
    masked = tm.math_masked
    edits: list[tuple[int, int, str]] = []
    for m in _CJK_MACRO_RX.finditer(masked):
        if (before := _space_run_before(s, masked, m.start())) is not None:
            edits.append((*before, ""))
        arg_end = _scan_macro_end(masked, m.end())
        if (
            arg_end is not None
            and (after := _space_run_after(s, masked, arg_end)) is not None
        ):
            edits.append((*after, ""))
    return edits


def _edits_cjk_punct_close(tm: TexMask) -> list[tuple[int, int, str]]:
    if "\\" not in tm.raw:
        return []
    return [(m.end(), m.end(), "{}") for m in _CJK_PUNCT_CLOSE_RX.finditer(tm.masked)]


def _edits_cjk_punct_break(tm: TexMask) -> list[tuple[int, int, str]]:
    s = tm.raw
    if not any(ch in s for ch in "、；，。："):
        return []
    masked = _mask_pdfstring_args(tm.math_masked, s)
    edits: list[tuple[int, int, str]] = []
    for m in _CJK_PUNCT_MACRO_BREAK_RX.finditer(masked):
        if masked[m.start()] != s[m.start()] or masked[m.end()] != s[m.end()]:
            continue
        glue = (
            f"{_CJK_PUNCT_BREAK_GLUE} "
            if needs_seam_space(_CJK_PUNCT_BREAK_GLUE, s[m.end() :])
            else _CJK_PUNCT_BREAK_GLUE
        )
        edits.append((m.end(), m.end(), glue))
    return edits


def _edits_cjk_glue(tm: TexMask) -> list[tuple[int, int, str]]:
    if "\\" not in tm.raw:
        return []
    return [(m.end(), m.end(), " ") for m in _CJK_RX.finditer(tm.masked)]


def _edits_cjk_mixed_paren(tm: TexMask) -> list[tuple[int, int, str]]:
    s = tm.raw
    if "（" not in s and "）" not in s:
        return []
    masked = tm.math_masked
    edits: list[tuple[int, int, str]] = []
    for m in _CJK_MIXED_PAREN_RX.finditer(masked):
        start, end = m.start(), m.end()
        if masked[start:end] != s[start:end]:
            continue
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        edits.append((start, end, f"({inner})"))
    return edits


# 显式优先级（数值越小越优先）：结构修复 → 宏间空白 → 标点断链/防吞 → 控制字粘连 → 混配括号
_PRIORITIZED_RULES = (
    (0, _edits_dblbrace),
    (1, _edits_cjk_macro_space),
    (2, _edits_cjk_punct_close),
    (2, _edits_cjk_punct_break),
    (3, _edits_cjk_glue),
    (4, _edits_cjk_mixed_paren),
)


def _collect_post_fix_edits(s: str) -> list[tuple[int, int, str]]:
    tm = TexMask.build(s)
    candidates: list[tuple[int, int, int, str]] = []
    for prio, collector in _PRIORITIZED_RULES:
        for st, en, repl in collector(tm):
            candidates.append((prio, st, en, repl))
    if not candidates:
        return []
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    accepted: list[tuple[int, int, str]] = []
    occupied_pts: set[int] = set()
    pts: list[int] = []
    starts: list[int] = []
    ends: list[int] = []
    for _prio, st, en, repl in candidates:
        if st == en:
            if st in occupied_pts:
                continue
            i = bisect_left(starts, st) - 1
            if i >= 0 and st < ends[i]:
                continue
            occupied_pts.add(st)
            insort(pts, st)
        else:
            if bisect_right(pts, st) < bisect_left(pts, en):
                continue
            i = bisect_right(ends, st)
            if i < len(starts) and starts[i] < en:
                continue
            starts.insert(i, st)
            ends.insert(i, en)
        accepted.append((st, en, repl))
    return accepted


def apply_post_fixes_mapped(
    text: str, spans: Mapping[int, tuple[int, int]]
) -> tuple[str, dict[int, tuple[int, int]]]:
    """单次 ``TexMask`` 收集全部有效后处理编辑，经 ``apply_edits_mapped`` 精确投影区间。"""
    edits = _collect_post_fix_edits(text)
    if not edits:
        return text, dict(spans)
    return apply_edits_mapped(text, edits, spans)


def apply_post_fixes(text: str) -> str:
    """按单次 ``TexMask`` 与显式优先级执行全部译文后处理修复。"""
    edits = _collect_post_fix_edits(text)
    return apply_edits(text, edits) if edits else text


def cjk_glue_fix(s: str) -> str:
    r"""在控制字紧接 CJK 字符时插入空格。"""
    return apply_edits(s, _edits_cjk_glue(TexMask.build(s)))


def cjk_punct_close_guard(s: str) -> str:
    r"""在 CJK 右标点紧贴 ``\end{``/``\)``/``\]`` 前插入 ``{}`` 断前瞻链。"""
    return apply_edits(s, _edits_cjk_punct_close(TexMask.build(s)))


def dblbrace_arg_fix(s: str) -> str:
    r"""折叠引用/标签族命令的双层花括号 ``\ref{{key}}`` → ``\ref{key}``。"""
    return apply_edits(s, _edits_dblbrace(TexMask.build(s)))


def cjk_mixed_paren_fix(s: str) -> str:
    r"""统一短 ASCII 标签的半全角混配括号。"""
    return apply_edits(s, _edits_cjk_mixed_paren(TexMask.build(s)))


def cjk_macro_space_fix(s: str) -> str:
    r"""清除 CJK 汉字与常见引用/``\mbox`` 宏间的多余 ``[ \t~]+``。"""
    return apply_edits(s, _edits_cjk_macro_space(TexMask.build(s)))


def cjk_punct_macro_break_fix(s: str) -> str:
    r"""在 CJK 标点与紧随内联文本宏间插入零宽可断胶水 ``\hskip 0pt\relax``。"""
    return apply_edits(s, _edits_cjk_punct_break(TexMask.build(s)))


LATIN_ITEM_RX = re.compile(r"\\item(?=[A-Z])")
_LINESTART_CS_RX = re.compile(r"(?m)^[ \t]*\\([a-zA-Z@]+)")


def _restore_linestarts(vtex: str, span: Span, zh: str) -> str:
    names = {m.group(1) for m in _LINESTART_CS_RX.finditer(vtex, span.start, span.end)}
    if not names:
        return zh
    rx = re.compile(
        r"(?m)(?<=\S)[ \t]+(\\(?:"
        + "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
        + r")(?![a-zA-Z@]))"
    )
    return rx.sub(r"\n\g<1>", zh)


def seg_join(segs: list[str]) -> str:
    r"""拼接展开段，在 ``\cs`` 尾与字母头接缝处补空格。"""
    out: list[str] = []
    for seg in segs:
        if not seg:
            continue
        if out and needs_seam_space(out[-1], seg):
            out.append(" ")
        out.append(seg)
    return "".join(out)


# fmt: off
_TEXT_TO_MATH: dict[str, str] = {
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "ε": r"\epsilon", "ϵ": r"\varepsilon", "ζ": r"\zeta", "η": r"\eta",
    "θ": r"\theta", "ϑ": r"\vartheta", "ι": r"\iota", "κ": r"\kappa",
    "ϰ": r"\varkappa", "λ": r"\lambda", "μ": r"\mu", "µ": r"\mu",
    "ν": r"\nu", "ξ": r"\xi", "ο": r"\mathrm{o}", "π": r"\pi",
    "ϖ": r"\varpi", "ρ": r"\rho", "ϱ": r"\varrho", "σ": r"\sigma",
    "ς": r"\varsigma", "τ": r"\tau", "υ": r"\upsilon", "φ": r"\phi",
    "ϕ": r"\varphi", "χ": r"\chi", "ψ": r"\psi", "ω": r"\omega",
    "Γ": r"\Gamma", "Δ": r"\Delta", "Θ": r"\Theta", "Λ": r"\Lambda",
    "Ξ": r"\Xi", "Π": r"\Pi", "Σ": r"\Sigma", "Υ": r"\Upsilon",
    "Φ": r"\Phi", "Χ": r"\Chi", "Ψ": r"\Psi", "Ω": r"\Omega",
    "Α": r"\mathrm{A}", "Β": r"\mathrm{B}", "Ε": r"\mathrm{E}",
    "Ζ": r"\mathrm{Z}", "Η": r"\mathrm{H}", "Ι": r"\mathrm{I}",
    "Κ": r"\mathrm{K}", "Μ": r"\mathrm{M}", "Ν": r"\mathrm{N}",
    "Ο": r"\mathrm{O}", "Ρ": r"\mathrm{P}", "Τ": r"\mathrm{T}",
    "Ϝ": r"\digamma", "ϝ": r"\digamma",
    "−": "-", "′": "'", "″": "''", "‴": "'''", "⁗": "''''",
    "∂": r"\partial", "∇": r"\nabla", "∈": r"\in", "∉": r"\notin",
    "∋": r"\ni", "∏": r"\prod", "∐": r"\coprod", "∑": r"\sum",
    "√": r"\surd", "∞": r"\infty", "∫": r"\int", "∬": r"\iint",
    "∭": r"\iiint", "∮": r"\oint", "∧": r"\wedge", "∨": r"\vee",
    "∩": r"\cap", "∪": r"\cup", "⊂": r"\subset", "⊃": r"\supset",
    "⊆": r"\subseteq", "⊇": r"\supseteq", "⊄": r"\nsubseteq",
    "⊈": r"\nsubseteq", "⊊": r"\subsetneq", "⊋": r"\supsetneq",
    "∀": r"\forall", "∃": r"\exists", "∄": r"\nexists", "∅": r"\emptyset",
    "∝": r"\propto", "∼": r"\sim", "≃": r"\simeq", "≅": r"\cong",
    "≡": r"\equiv", "≈": r"\approx", "≤": r"\leq", "≥": r"\geq",
    "≠": r"\neq", "≪": r"\ll", "≫": r"\gg", "⊗": r"\otimes",
    "⊕": r"\oplus", "⊖": r"\ominus", "⊙": r"\odot", "⊘": r"\oslash",
    "∘": r"\circ", "∗": r"\ast", "⋅": r"\cdot", "⋆": r"\star",
    "→": r"\to", "←": r"\leftarrow", "↑": r"\uparrow", "↓": r"\downarrow",
    "↔": r"\leftrightarrow", "↕": r"\updownarrow", "⇐": r"\Leftarrow",
    "⇒": r"\Rightarrow", "⇑": r"\Uparrow", "⇓": r"\Downarrow",
    "⇔": r"\Leftrightarrow", "↦": r"\mapsto", "⟨": r"\langle",
    "⟩": r"\rangle", "⌈": r"\lceil", "⌉": r"\rceil", "⌊": r"\lfloor",
    "⌋": r"\rfloor", "∥": r"\parallel", "∤": r"\nmid", "ℏ": r"\hbar",
    "ℓ": r"\ell", "ℜ": r"\Re", "ℑ": r"\Im", "ℵ": r"\aleph",
    "⊥": r"\perp", "≺": r"\prec", "≻": r"\succ", "⪯": r"\preceq",
    "⪰": r"\succeq", "⊢": r"\vdash", "⊣": r"\dashv", "⊨": r"\models",
    "◦": r"\circ",
}
# fmt: on

_UNICODE_MATH_RX = re.compile("[" + "".join(re.escape(c) for c in _TEXT_TO_MATH) + "]")
PAR_RUN_RX = re.compile(r"\n(?:[ \t\r]*\n)+")
_TRANS_PH_RX = re.compile(rf"((?:{PH_RX.pattern})|(?:\[\[[A-Z][A-Z_]*\]\]))")


def unicode_math_fix(zh: str) -> str:
    r"""将译文非占位符段内的游离 Unicode 数学字符包为 ``$...$``。"""
    parts = _TRANS_PH_RX.split(zh)
    out: list[str] = []
    for i, seg in enumerate(parts):
        if i % 2:
            out.append(seg)
        else:
            out.append(
                _UNICODE_MATH_RX.sub(lambda m: f"${_TEXT_TO_MATH[m.group(0)]}$", seg)
            )
    return "".join(out)


def transform_zh_chunk(vtex: str, span: Span, zh: str) -> str:
    r"""执行单条译文预处理链。"""
    return LATIN_ITEM_RX.sub(
        r"\\item ",
        unicode_math_fix(_restore_linestarts(vtex, span, zh)),
    )


def translation_tokens(
    res: ScanResult, translations: Mapping[int, str] | None
) -> dict[str, str]:
    r"""构造 ``{"[[CHUNK_k]]": 预处理后译文}`` 映射。"""
    if translations is None:
        return {}
    return {
        f"[[CHUNK_{k}]]": (
            transform_zh_chunk(res.vtex, res.chunks[k].span, v)
            if isinstance(k, int) and 0 <= k < len(res.chunks)
            else LATIN_ITEM_RX.sub(r"\\item ", unicode_math_fix(v))
        )
        for k, v in translations.items()
    }
