r"""纯 Python 编译错误分类学（Clean-Slate ``compile/taxonomy.py``，0 YAML）。

替代原 ``rules/10-taxonomy.yaml`` 与 ``compile/logparse.py:Taxonomy``，直接消费
``core.texlog.ParsedLog``，供 ``compile/judge.py``、``compile/fixloop.py`` 与
``repair/attr.py``（经 ``logfix_bucket_rx``）三端单源共享。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Final, Literal

from texlate.compile.filemap import FILEMAP_OVERRIDES
from texlate.core.texlog import L_NUM_ROW_SRC, ParsedLog, is_runaway_output

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "FILEMAP_OVERRIDES",
    "TAXONOMY_HEAD",
    "TAXONOMY_TAIL",
    "TAXONOMY_WARN",
    "WARN_CATEGORIES",
    "TaxonomyRule",
    "classify_error",
    "classify_head",
    "classify_parsed_log",
    "err_candidates",
    "is_runaway_output",
    "logfix_bucket_rx",
]


@dataclass(frozen=True, slots=True)
class TaxonomyRule:
    """编译日志分类规则（纯 Python 静态编译表元素）。"""

    id: str
    pattern: re.Pattern[str]
    scope: Literal["head", "tail", "warnings"] = "head"
    payload_group: int | None = None
    no_payload: bool = False
    payload_scan: Literal["capacity", "undefined_cs"] | None = None
    use_pre: bool = False
    use_post: bool = False
    guard: re.Pattern[str] | None = None
    preempts: frozenset[str] = frozenset()
    subclassify: tuple[re.Pattern[str], str, int | None] | None = None
    warn_id: str | None = None


def _rx(pat: str) -> re.Pattern[str]:
    return re.compile(pat, re.IGNORECASE)


# ================================================================ payload_scan 提取器
_LN_ROW_RE: Final = re.compile(r"(?m)^" + L_NUM_ROW_SRC + r"[^\n]*")
_CS_NAME_RE: Final = re.compile(r"\\([a-zA-Z@]+)")
_CTX_HEAD_RE: Final = re.compile(r"^[ \t]*<[a-zA-Z ]+>")

_CAP_BRACKET_RX: Final = re.compile(
    r"TeX capacity exceeded[^\[\]]{0,40}?\[\s*([a-zA-Z][a-zA-Z ]{0,40}?)\s*=\s*\d+\s*\]"
)
_CAP_BRACKET_TAG: Final[dict[str, str]] = {
    "input stack size": "input_stack",
    "main memory size": "main_memory",
    "save size": "save_size",
    "pool size": "pool_size",
    "parameter stack size": "parameter_stack",
    "semantic nest size": "semantic_nest",
    "buffer size": "buffer_size",
    "hash size": "hash_size",
    "hash extra": "hash_extra",
    "text input levels": "text_input_levels",
    "grouping levels": "grouping_levels",
    "pattern memory": "pattern_memory",
    "pattern memory ops": "pattern_memory_ops",
    "number of strings": "strings",
    "string vacancies": "string_vacancies",
    "exception dictionary": "exception_dict",
    "font info": "font_info",
    "font mem size": "font_mem",
    "pdf memory size": "pdf_mem",
}
_CAP_CS_RX: Final = re.compile(r"\\([a-zA-Z@_:]{1,64}|[^\s\\{}])")
_CAP_MACRO_RX: Final = re.compile(r"^\\([a-zA-Z@_:]{1,64}|[^\s\\{}])")
_CAP_HEAD_RX: Final = re.compile(r"^<[a-zA-Z ]+>")
_CAP_LN_ROW_RX: Final = re.compile(r"^l\.\d+")
_CAP_UPSTREAM_RECURSION_CS: Final[frozenset[str]] = frozenset(
    {
        "@nomath",
        "q_recursion_tail",
        "__quark_if_recursion_tail:w",
        "__quark_if_recursion_tail_break:nN",
        "__quark_if_recursion_tail_stop:n",
        "__quark_if_recursion_tail_stop_do:nn",
    }
)

_UNDEF_MARK: Final = "Undefined control sequence"
_UNDEF_ANY_CS_RX: Final = re.compile(r"\\([a-zA-Z@]+|[^\s\\{}])")
_UNDEF_KERNEL_CS: Final[frozenset[str]] = frozenset(
    {
        "GenericError",
        "PackageError",
        "ClassError",
        "latexerr",
        "latex@error",
        "errmessage",
        "errhelp",
        "err@",
        "MessageBreak",
        "@err@",
        "@empty",
        "@ehc",
        "@ehd",
    }
)


def _ctx_tail_css(ctx: str | None) -> set[str]:
    out: set[str] = set()
    if not ctx:
        return out
    lines = ctx.splitlines()
    ln_i = next((i for i, ln in enumerate(lines) if _LN_ROW_RE.match(ln)), len(lines))
    for ln in lines[1:ln_i]:
        if _CTX_HEAD_RE.match(ln) and (hits := _CS_NAME_RE.findall(ln)):
            out.add(hits[-1])
    if hits := _CS_NAME_RE.findall("\n".join(lines[1:ln_i])):
        out.add(hits[-1])
    if ln_i < len(lines) and (hits := _CS_NAME_RE.findall(lines[ln_i])):
        out.add(hits[-1])
    return out


def _cap_bracket_tag(raw: str) -> str:
    name = " ".join(raw.split()).lower()
    if name in _CAP_BRACKET_TAG:
        return _CAP_BRACKET_TAG[name]
    return re.sub(r"[^a-z0-9]+", "_", name).strip("_")


def _capacity_pending(lines: list[str]) -> str | None:
    grab_next = False
    for ln in lines:
        hits = _CAP_CS_RX.findall(ln)
        if grab_next:
            if hits:
                return hits[0]
            grab_next = False
        if (m := _CAP_MACRO_RX.match(ln)) is not None:
            return m.group(1)
        if _CAP_HEAD_RX.match(ln) or _CAP_LN_ROW_RX.match(ln):
            if hits:
                return hits[-1]
            grab_next = True
    return None


def _capacity_payload(first: str | None, ctx: str | None) -> str | None:
    blob = (first or "") + ("\n" + ctx if ctx else "")
    m = _CAP_BRACKET_RX.search(blob)
    tag = _cap_bracket_tag(m.group(1)) if m else None
    lines = ctx.splitlines() if ctx else []
    if lines and first and lines[0].strip() == first:
        lines = lines[1:]
    tok = _capacity_pending(lines)
    if tag is None:
        return f"?|{tok}" if tok else None
    return f"{tag}|{tok}" if tok else tag


def _cap_verdict_cat(entry_id: str, pay: str | None) -> str:
    if entry_id == "capacity" and pay is not None:
        tag, _, cs = pay.partition("|")
        if tag == "input_stack" and cs in _CAP_UPSTREAM_RECURSION_CS:
            return "input_stack"
    return entry_id


def _undefined_cs_payload(first: str | None, ctx: str | None) -> str | None:
    lines = (ctx or "").splitlines()
    i = next((k for k, ln in enumerate(lines) if _UNDEF_MARK in ln), -1)
    if i < 0:
        lines = (first or "").splitlines()
        i = next((k for k, ln in enumerate(lines) if _UNDEF_MARK in ln), 0)
    rest = lines[i + 1 :]
    if not rest:
        return None
    hits = _UNDEF_ANY_CS_RX.findall(rest[0])
    if hits and hits[-1] not in _UNDEF_KERNEL_CS:
        return hits[-1]
    ln_i = next((k for k, ln in enumerate(rest) if _LN_ROW_RE.match(ln)), len(rest))
    if ln_i < len(rest):
        for cs in reversed(_CS_NAME_RE.findall(rest[ln_i])):
            if cs not in _UNDEF_KERNEL_CS:
                return cs
    for ln in rest[1:ln_i]:
        hits = _UNDEF_ANY_CS_RX.findall(ln)
        if hits and hits[-1] not in _UNDEF_KERNEL_CS:
            return hits[-1]
    return None


_PAYLOAD_SCANS: Final[dict[str, Callable[[str | None, str | None], str | None]]] = {
    "capacity": _capacity_payload,
    "undefined_cs": _undefined_cs_payload,
}


# ================================================================ 静态分类表（序即语义）
TAXONOMY_HEAD: Final[tuple[TaxonomyRule, ...]] = (
    # —— 文件缺失类 ——
    TaxonomyRule(
        id="missing_file",
        pattern=_rx(r"File `([^']+\.[a-zA-Z0-9_]+)' not found"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_file",
        pattern=_rx(r"I can't find file `([^']+)'"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_file",
        pattern=_rx(r"Cannot find the file\s+([\w@.+-]+\.[a-zA-Z0-9_]+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_file",
        pattern=_rx(
            r"(?m)^No file ([\w@.+-]+\.fd)\.[ \t]*\n[\s\S]{0,600}?NFSS system isn't set up properly"
        ),
        payload_group=1,
        use_pre=True,
    ),
    TaxonomyRule(
        id="missing_file",
        pattern=_rx(r"did not find the tikz library '([^']+)'"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_file",
        pattern=_rx(r"breviation language(?: file)? `([^']+\.ldf)' (?:was )?not found"),
        payload_group=1,
    ),
    # —— TU fontspec 字体缺失（须排在 missing_tfm 之前）——
    TaxonomyRule(
        id="fontspec_missing",
        pattern=_rx(
            r"Font TU/([^\s/(]+?)(?:\.(?:otf|ttf|ttc))?(?:\(\d+\))?/[^\n]*?not loadable"
        ),
        payload_group=1,
    ),
    # —— TFM 字体缺失 ——
    TaxonomyRule(
        id="missing_tfm",
        pattern=_rx(
            r"Font \\?\S*?=?\s*([\w-]+) (?:at [0-9.]+pt|scaled -?[0-9]+) not loadable"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_tfm",
        pattern=_rx(r"Font \\?\S*?=?\s*([\w-]+) not loadable"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_tfm",
        pattern=_rx(r"Metric \(TFM\) file[^\n]*?([\w-]+)\.(tfm)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_tfm",
        pattern=_rx(r'Unable to find TFM file\s*\\?"([\w.-]+)'),
        payload_group=1,
    ),
    # —— fontspec / 物理字体 / PS 硬墙 ——
    TaxonomyRule(
        id="xetexglyph_tfm",
        pattern=_rx(r"Cannot use XeTeXglyph with (\S+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_pfb",
        pattern=_rx(r"Cannot proceed without \.vf|physical font"),
    ),
    TaxonomyRule(
        id="ps_image",
        pattern=_rx(
            r'image inclusion failed for "([^"]+\.(?:eps|ps|EPS|PS))"|PostScript images are not supported'
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="ps_image",
        pattern=_rx(
            r"image inclusion failed for \"([^\"]+\.[0-9]+)\"|Unable to load picture or PDF file '([^']+\.[0-9]+)'"
        ),
    ),
    TaxonomyRule(
        id="fontspec_missing",
        pattern=_rx(
            r'font [“"]([^”"]+)[”"](?:\s*\([\w@*+-]+\))?\s*cannot(?:\s*\([\w@*+-]+\))?\s*be(?:\s*\([\w@*+-]+\))?\s*found'
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="fontspec_missing",
        pattern=_rx(r"Package fontspec Error"),
        no_payload=True,
    ),
    # —— 源码级 ——
    TaxonomyRule(id="illegal_unit", pattern=_rx(r"Illegal unit of measure")),
    TaxonomyRule(
        id="option_clash",
        pattern=_rx(r"Option clash for package ([\w-]+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="already_def",
        pattern=_rx(r"Command [`']?\\?([\w@]+)'? already defined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="already_def",
        pattern=_rx(r"Theorem style ([\w@]+) already defined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="soul_err",
        pattern=_rx(r"Package soul Error|Reconstruction failed"),
    ),
    TaxonomyRule(id="hyphenation", pattern=_rx(r"Not a letter")),
    TaxonomyRule(
        id="minted_froz",
        pattern=_rx(
            r"frozencache|Cannot highlight code|Missing definition for highlighting style|Cannot find Pygments style"
        ),
    ),
    TaxonomyRule(
        id="inputenc_unicode",
        pattern=_rx(r"inputenc is not designed for"),
    ),
    TaxonomyRule(
        id="latex209",
        pattern=_rx(
            r"(?m)\\documentstyle\b|LaTeX 2\.09 COMPATIBILITY MODE|LaTeX2e command[^\n]*\bin LaTeX 2\.09|LaTeX Version 2\.09|^[ \t]*Compatibility mode"
        ),
    ),
    TaxonomyRule(
        id="undefined_cs",
        pattern=_rx(
            r"Undefined control sequence[^\n]*\n[^\n]*\\([a-zA-Z@]+|[^\s\\{}])[^\\\n]*(?:\n|$)"
        ),
        payload_group=1,
        payload_scan="undefined_cs",
        subclassify=(re.compile(r"\\(pdf[a-zA-Z@]+)"), "pdftex_prim", 1),
    ),
    TaxonomyRule(id="undefined_cs", pattern=_rx(r"Undefined control sequence")),
    TaxonomyRule(
        id="undefined_cs",
        pattern=_rx(r"Command [`']?\\([\w@]+)'? undefined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="capacity",
        pattern=_rx(r"TeX capacity exceeded"),
        payload_scan="capacity",
    ),
    TaxonomyRule(
        id="aux_scan_eof",
        pattern=_rx(
            r"File ended while scanning use of \\?@?(newl@?bel|writefile|contentsline)"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="runaway_scan",
        pattern=_rx(r"File ended while scanning use of (\\[A-Za-z@_:]+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="emergency",
        pattern=_rx(r"Emergency stop|cannot \\read|Fatal error|job aborted"),
    ),
    TaxonomyRule(
        id="env_mismatch",
        pattern=_rx(r"begin\{[^}]*\}.*ended by|Extra \\end"),
    ),
    TaxonomyRule(
        id="env_undefined",
        pattern=_rx(r"Environment ([A-Za-z@*]+) undefined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="pkg_obsolete",
        pattern=_rx(r"Package [`']([\w-]+)' is obsolete"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="pkg_obsolete",
        pattern=_rx(r"obsolete package option [`']([^']+)' has been removed"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_graphic",
        pattern=_rx(
            r"Unable to load picture or PDF file '([^']+)'|image inclusion failed for \"([^\"]+\.(?:pdf|png|jpe?g))\""
        ),
    ),
    TaxonomyRule(
        id="missing_graphic",
        pattern=_rx(
            r"File `([^'\n]+)' not found(?:(?!File `|Error:|! |:[0-9]+: )[\s\S]){0,1500}?(?:I could not locate the file with any of these extensions|\\includegraphics|\\includepdf|\\epsfig|\\pgfimage)"
        ),
        payload_group=1,
        use_post=True,
    ),
    TaxonomyRule(
        id="missing_graphic",
        pattern=_rx(r"Cannot determine size of graphic in ([^\s(]+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_graphic",
        pattern=_rx(r"Could not open file ([^\s,]+), ignoring"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_graphic",
        pattern=_rx(r"Package svg Error: File `([^']+\.svg)' is missing"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="missing_file",
        pattern=_rx(r"File `([^']+)' not found"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="babel_opt",
        pattern=_rx(r"Package babel Error: Unknown (?:option|language) [`']([^`']+)'"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="babel_undef",
        pattern=_rx(r"You haven't defined the language [`']([^`']+)'"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="hyperref_driver",
        pattern=_rx(
            r"Wrong (?:hyperref driver|(?:DVI mode )?driver option) [`']([^`']+)'"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="float_opt",
        pattern=_rx(r"Unknown float option [`']([^`']+)'"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="pkg_order",
        pattern=_rx(r"Package (\w+) Error: \w+ must be loaded (?:before|after)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="undefined_color",
        pattern=_rx(
            r"(?:Package (?:x)?color|LaTeX) Error: Undefined color (?:model )?[`']([^']+)'"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="key_unknown",
        pattern=_rx(
            r"The key '([\w@./-]+)' is unknown and is being ignored|I do not know the key '([^']+)'|Package xkeyval Error: [`']([^`']+)' undefined"
        ),
    ),
    TaxonomyRule(
        id="cannot_patch_macro",
        pattern=_rx(r"Cannot patch (?:bibliography|citation) macro ([\w@:+-]+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="toolchain_skew",
        pattern=_rx(r"biblatex control file version [\d.]+, expected version [\d.]+"),
    ),
    TaxonomyRule(
        id="invalid_char",
        pattern=_rx(r"Text line contains an invalid character"),
    ),
    TaxonomyRule(
        id="invalid_char",
        pattern=_rx(r"Package CJK Error: Invalid character code"),
    ),
    TaxonomyRule(
        id="expl3_backend",
        pattern=_rx(r"Backend request inconsistent with engine"),
    ),
    TaxonomyRule(
        id="pkg_version_skew",
        pattern=_rx(
            r"([^()\s:/]+\.[A-Za-z0-9_-]{1,10}):\d+: (?:Critical )?(?:Package|Class) [\w@*+-]+ Error[\s\S]{0,600}?too old"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="pkg_version_skew",
        pattern=_rx(
            r"Package (\w+) Error[\s\S]{0,400}?(?:need at least version|version[^\n]*too old|requires[^\n]*version)"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="invalid_in_math",
        pattern=_rx(
            r"LaTeX Error: Command \\([a-zA-Z@]+)(?:\{[^}]*\})? invalid in math mode"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="pream_token",
        pattern=_rx(r"Illegal pream-token \(\\([\w@]+)\)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="nfss_enc",
        pattern=_rx(r"LaTeX Error: Command \\([\w@]+) unavailable in encoding"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="nfss_enc",
        pattern=_rx(r"LaTeX Error: Encoding scheme `([\w]+)' unknown"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="nfss_enc",
        pattern=_rx(r"LaTeX Error: Font family `([\w]+\+[\w]+)' unknown"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="bib_compat",
        pattern=_rx(
            r"Bibliography not compatible with (author-year|numbers) citations"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="unknown_option",
        pattern=_rx(r"Unknown option [`']\s*([^`']+?)' for package [`']?([\w+-]+)'?"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="pkg_requires",
        pattern=_rx(r"Package (\w+) Error: The \w+ depends on (\w+) package"),
        payload_group=2,
    ),
    TaxonomyRule(
        id="pkg_engine",
        pattern=_rx(
            r"Package (\w+) Error: (?:The engine in use is not supported|You need pdfTeX)|Fatal fontspec error|XeTeX is required"
        ),
        payload_group=1,
    ),
    TaxonomyRule(
        id="graphics_div",
        pattern=_rx(r"Package graphics Error: Division by (\d+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="cls_redefine_guard",
        pattern=_rx(r"Class \w+ Error: An attempt to redefine (\\[A-Za-z@]+)"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="cls_unsupported",
        pattern=_rx(r"Class (\S+) Error: (\\[A-Za-z@]+) is not supported"),
        payload_group=2,
    ),
    TaxonomyRule(
        id="cls_affil",
        pattern=_rx(r"Class acmart Error: No country present"),
    ),
    TaxonomyRule(
        id="oldfont_cmd",
        pattern=_rx(r"Class \w+ Error: undefined old font command [`'](\\[A-Za-z@]+)'"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="calc_err",
        pattern=_rx(r"Package calc Error: `([^']+)' invalid at this point"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="keyval_undef",
        pattern=_rx(r"Package keyval Error: ([^'\s.]+) undefined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="etoolbox_toggle",
        pattern=_rx(r"Package etoolbox Error: Toggle '([^']+)' undefined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="pgf_shape",
        pattern=_rx(r"Package pgf Error: No shape named [`']([^']+)'"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="newunicodechar_arg",
        pattern=_rx(r"Package newunicodechar Error: Invalid argument"),
    ),
    TaxonomyRule(
        id="standalone_shell",
        pattern=_rx(r"Package standalone Error: Shell escape needed"),
    ),
    TaxonomyRule(
        id="patch_fail",
        pattern=_rx(
            r"(\\[A-Za-z@]+) could not be patched|Patching (\\[A-Za-z@]+) failed|patch failed"
        ),
    ),
    TaxonomyRule(id="microtype_pdftex", pattern=_rx(r"Package microtype Error")),
    TaxonomyRule(id="siunitx_err", pattern=_rx(r"Package siunitx Error")),
    TaxonomyRule(id="acro_err", pattern=_rx(r"Package acro Error")),
    TaxonomyRule(id="pgfplots_err", pattern=_rx(r"Package pgfplots Error")),
    TaxonomyRule(id="amsmath_err", pattern=_rx(r"Package amsmath Error")),
    TaxonomyRule(id="latex_hooks", pattern=_rx(r"LaTeX hooks Error")),
    TaxonomyRule(
        id="counter_undef",
        pattern=_rx(r"No counter '([^']+)' defined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="fontsize_undef",
        pattern=_rx(r"The font size command (\\[A-Za-z@]+) is not defined"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="symbol_font",
        pattern=_rx(
            r"Too many symbol fonts declared|Symbol font [`']([\w@]+)' (?:is )?not defined"
        ),
    ),
    TaxonomyRule(id="nfss_setup", pattern=_rx(r"NFSS system isn't set up properly")),
    TaxonomyRule(id="nfss_corrupt", pattern=_rx(r"Corrupted NFSS tables")),
    TaxonomyRule(
        id="grouped_load", pattern=_rx(r"Loading a class or package in a group")
    ),
    TaxonomyRule(id="preamble_only", pattern=_rx(r"Can be used only in preamble")),
    TaxonomyRule(
        id="options_section",
        pattern=_rx(
            r"(?:\\RequirePackage|\\LoadClass|\\usepackage) (?:or|and) \\[A-Za-z@]+ in Options Section"
        ),
    ),
    TaxonomyRule(
        id="pkg_before_docclass",
        pattern=_rx(r"(?:\\usepackage|\\RequirePackage) before \\documentclass"),
    ),
    TaxonomyRule(id="nested_depth", pattern=_rx(r"Too deeply nested")),
    TaxonomyRule(
        id="cs_eol",
        pattern=_rx(r"(\\[A-Za-z@]+) ended by end of line"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="cs_mismatch",
        pattern=_rx(r"Use of (\\[A-Za-z@]+|\\\S|\\ ) doesn't match its definition"),
        payload_group=1,
    ),
    TaxonomyRule(
        id="vmode_prim",
        pattern=_rx(
            r"You can't use [`'](\\[A-Za-z@]+)' in (?:vertical|horizontal|math|LR|internal) mode"
        ),
        payload_group=1,
    ),
    TaxonomyRule(id="lr_mode", pattern=_rx(r"Not allowed in LR mode")),
    TaxonomyRule(
        id="incomplete_if",
        pattern=_rx(r"Incomplete (\\if\w*); all text was ignored"),
        payload_group=1,
    ),
    TaxonomyRule(id="extra_brace", pattern=_rx(r"Too many \}'s")),
    TaxonomyRule(
        id="display_math_close", pattern=_rx(r"Display math should end with \$\$")
    ),
    TaxonomyRule(id="dim_overflow", pattern=_rx(r"Dimension too large")),
    TaxonomyRule(id="arith_overflow", pattern=_rx(r"Arithmetic overflow")),
    TaxonomyRule(
        id="output_loop",
        pattern=_rx(r"Output loop---\d+ consecutive dead cycles"),
    ),
    TaxonomyRule(id="mathchar_ext", pattern=_rx(r"Extended mathchar used as mathchar")),
    TaxonomyRule(
        id="xypic_err",
        pattern=_rx(r"Xy-pic error|A <box> was supposed to be here"),
    ),
    TaxonomyRule(
        id="syntax",
        pattern=_rx(
            r"Missing|Runaway|Paragraph ended|Misplaced|Double subscript|Illegal|There's no line|Lonely|Bad math|Something's wrong|not in outer par|allowed only in math|improper|Extra \}|Forgotten \\endgroup|Extra \\(?:endgroup|right|middle|else|fi|or)\b"
        ),
    ),
    TaxonomyRule(id="other", pattern=_rx(r"^.")),
)

_WEAK_PREEMPT: Final[frozenset[str]] = frozenset(
    {"undefined_cs", "pdftex_prim", "other", "emergency"}
)

TAXONOMY_TAIL: Final[tuple[TaxonomyRule, ...]] = (
    TaxonomyRule(
        id="missing_file",
        scope="tail",
        pattern=_rx(r"File `([^']+\.[a-zA-Z0-9_]+)' not found"),
        payload_group=1,
        guard=re.compile(r"Enter file name|Emergency"),
        preempts=_WEAK_PREEMPT,
    ),
    TaxonomyRule(
        id="missing_file",
        scope="tail",
        pattern=_rx(r"Enter file name"),
        no_payload=True,
        preempts=_WEAK_PREEMPT,
    ),
    TaxonomyRule(
        id="latex209",
        scope="tail",
        pattern=_rx(
            r"(?m)\\documentstyle\b|LaTeX 2\.09 COMPATIBILITY MODE|LaTeX2e command[^\n]*\bin LaTeX 2\.09|LaTeX Version 2\.09|^[ \t]*Compatibility mode"
        ),
        preempts=frozenset({"other"}),
    ),
    TaxonomyRule(
        id="missing_file",
        scope="tail",
        pattern=_rx(
            r"(?:include|download|install|get|need)\s+(\S+\.(?:cls|sty|clo|tex|def|fd|map|cfg))"
        ),
        payload_group=1,
        guard=re.compile(r"No pages of output"),
        preempts=_WEAK_PREEMPT,
    ),
    TaxonomyRule(
        id="early_eof",
        scope="tail",
        pattern=_rx(
            r"\\end occurred (?:when (\\?\w+)[^\n]*?incomplete|inside a group)"
        ),
        payload_group=1,
        guard=re.compile(r"No pages of output"),
    ),
    TaxonomyRule(
        id="early_eof",
        scope="tail",
        pattern=_rx(r"No pages of output"),
        no_payload=True,
    ),
)

_DUMMY_RX: Final = re.compile(r"$^")

TAXONOMY_WARN: Final[tuple[TaxonomyRule, ...]] = (
    TaxonomyRule(
        id="warn_utf8", pattern=_DUMMY_RX, scope="warnings", warn_id="invalid_utf8"
    ),
    TaxonomyRule(
        id="warn_missing_char",
        pattern=_DUMMY_RX,
        scope="warnings",
        warn_id="missing_char",
    ),
    TaxonomyRule(
        id="warn_overfull",
        pattern=_DUMMY_RX,
        scope="warnings",
        warn_id="overfull_hbox",
    ),
    TaxonomyRule(
        id="warn_float_big",
        pattern=_DUMMY_RX,
        scope="warnings",
        warn_id="float_too_large",
    ),
    TaxonomyRule(
        id="warn_bbl_version",
        pattern=_DUMMY_RX,
        scope="warnings",
        warn_id="bbl_version",
    ),
    TaxonomyRule(
        id="warn_undef_ref",
        pattern=_DUMMY_RX,
        scope="warnings",
        warn_id="undef_ref_warn",
    ),
    TaxonomyRule(
        id="warn_overfull",
        pattern=_DUMMY_RX,
        scope="warnings",
        warn_id="overfull_vbox",
    ),
)

WARN_CATEGORIES: Final[frozenset[str]] = frozenset(r.id for r in TAXONOMY_WARN)


# ================================================================ 分类函数
def _extract_payload(rule: TaxonomyRule, m: re.Match[str]) -> str | None:
    if rule.no_payload or not m.re.groups:
        return None
    if rule.payload_group is not None:
        return (
            m.group(rule.payload_group)
            if rule.payload_group <= len(m.groups())
            else None
        )
    return next((g for g in m.groups() if g), None)


def classify_head(
    first: str | None,
    ctx: str | None,
    *,
    pre: str = "",
    post: str = "",
) -> tuple[str | None, str | None] | None:
    """单条错误（错误行 + 上下文窗）的 head-scope 分类 → ``(cat, payload)``。"""
    if not first:
        return None
    head = first + ("\n" + ctx if ctx else "")
    for rule in TAXONOMY_HEAD:
        blob = head
        if pre and rule.use_pre:
            blob = pre + "\n" + blob
        if post and rule.use_post:
            blob = blob + "\n" + post
        m = rule.pattern.search(blob)
        if not m:
            continue
        scan = _PAYLOAD_SCANS.get(rule.payload_scan or "")
        pay = scan(first, ctx) if scan is not None else _extract_payload(rule, m)
        if rule.subclassify is not None:
            sub_rx, into_id, grp = rule.subclassify
            allowed = {pay} if pay else set()
            allowed.update(_ctx_tail_css(ctx))
            for sm in sub_rx.finditer(head):
                spay = (
                    sm.group(grp)
                    if grp is not None
                    else next((g for g in sm.groups() if g), None)
                )
                if spay is not None and spay in allowed:
                    return into_id, spay
        return _cap_verdict_cat(rule.id, pay), pay
    return None


def _tail_preempt(
    head_hit: tuple[str | None, str | None], tail_text: str
) -> tuple[str | None, str | None]:
    for rule in TAXONOMY_TAIL:
        if not rule.preempts or head_hit[0] not in rule.preempts:
            continue
        tm = rule.pattern.search(tail_text)
        if tm and (rule.guard is None or rule.guard.search(tail_text)):
            return rule.id, _extract_payload(rule, tm)
    return head_hit


def classify_parsed_log(
    pl: ParsedLog, *, timed_out: bool = False
) -> tuple[str | None, str | None]:
    """``ParsedLog`` → ``(category, payload)`` 单源分类入口。"""
    if timed_out:
        if is_runaway_output(pl.raw_text or pl.tail_text):
            return "runaway_output", None
        return "timeout", None
    fe = pl.first_error
    if fe is not None:
        head_hit = classify_head(
            fe.head,
            fe.ctx_text,
            pre="\n".join(fe.pre),
            post="\n".join(fe.post),
        )
        if head_hit is not None:
            return _tail_preempt(head_hit, pl.tail_text)
    tail_text = pl.tail_text
    for rule in TAXONOMY_TAIL:
        m = rule.pattern.search(tail_text)
        if m and (rule.guard is None or rule.guard.search(tail_text)):
            return rule.id, _extract_payload(rule, m)
    rules_hits = set(pl.warnings.rules_hits)
    for rule in TAXONOMY_WARN:
        if rule.warn_id and rule.warn_id in rules_hits:
            return rule.id, None
    return ("other" if fe is not None else "clean"), None


def classify_error(
    first: str | None,
    ctx: str | None,
    tail: str,
    *,
    timed_out: bool = False,
) -> tuple[str | None, str | None]:
    """轻量直调分类（兼容按首错/上下文/尾部三字符串查询）。"""
    if timed_out:
        if is_runaway_output(tail):
            return "runaway_output", None
        return "timeout", None
    if first:
        head_hit = classify_head(first, ctx)
        if head_hit is not None:
            return _tail_preempt(head_hit, tail)
    for rule in TAXONOMY_TAIL:
        m = rule.pattern.search(tail)
        if m and (rule.guard is None or rule.guard.search(tail)):
            return rule.id, _extract_payload(rule, m)
    return ("other" if first else "clean"), None


def err_candidates(
    pl: ParsedLog,
) -> list[tuple[str | None, str | None, str, str]]:
    """``ParsedLog.errors`` 逐条 head 分类 → 去重保序的 ``(cat, pay, head, ctx)``。"""
    out: list[tuple[str | None, str | None, str, str]] = []
    seen: set[tuple[str | None, str | None]] = set()
    for rec in pl.errors:
        cat, pay = classify_head(rec.head, rec.ctx_text) or ("other", None)
        if (cat, pay) in seen:
            continue
        seen.add((cat, pay))
        out.append((cat, pay, rec.head, rec.ctx_text))
    return out


# ================================================================ logfix 归因桶单源
_INFRA_CATS: Final[frozenset[str]] = frozenset(
    {
        "missing_file",
        "fontspec_missing",
        "missing_tfm",
        "missing_pfb",
        "xetexglyph_tfm",
        "ps_image",
        "missing_graphic",
        "inputenc_unicode",
        "latex209",
        "pkg_obsolete",
        "option_clash",
        "babel_opt",
        "babel_undef",
        "hyperref_driver",
        "float_opt",
        "pkg_order",
        "key_unknown",
        "cannot_patch_macro",
        "hyphenation",
        "illegal_unit",
        "pream_token",
        "invalid_in_math",
        "minted_froz",
        "toolchain_skew",
        "pkg_version_skew",
        "expl3_backend",
        "aux_scan_eof",
        "emergency",
    }
)
_STRUCT_CATS: Final[frozenset[str]] = frozenset(
    {"env_undefined", "env_mismatch", "already_def"}
)
_FILELEVEL_CATS: Final[frozenset[str]] = frozenset({"undefined_cs", "capacity"})

_INFRA_EXTRA: Final = (
    r"Enter\s+file\s+name"
    r"|please\s+update\s+your\s+system"
    r"|(?:download|install|get|need)\s+\S+\.(?:cls|sty|clo|tex|def|fd|map|cfg)"
    r"|File\s+`[^']+\.[a-zA-Z0-9_]+'\s+not\s+found"
    r"|(?:Package|Class)\s+[\w@*+-]+\s+Error[\s\S]{0,600}?too\s+old"
    r"|Illegal\s+pream-token"
    r"|Undefined\s+control\s+sequence[^\n]*\n[^\n]*\\pdf[a-zA-Z@]+"
)
_STRUCT_EXTRA: Final = (
    r"Environment\s+[A-Za-z@*]+\s+undefined"
    r"|begin\{[^}]*\}[^\n]*ended\s+by|Extra\s+\\end"
    r"|Command\s+[`']?\\?[\w@]+'?\s+already\s+defined"
    r"|Theorem\s+style\s+[\w@]+\s+already\s+defined"
)
_FILELEVEL_EXTRA: Final = (
    r"Undefined\s+control\s+sequence"
    r"|Command\s+[`']?\\[\w@]+'?\s+undefined"
    r"|TeX\s+capacity\s+exceeded"
    r"|Runaway\s+argument|Paragraph\s+ended\s+before"
    r"|Forbidden\s+control\s+sequence"
)

_BUCKETS: Final[dict[str, tuple[frozenset[str], str]]] = {
    "infra": (_INFRA_CATS, _INFRA_EXTRA),
    "struct": (_STRUCT_CATS, _STRUCT_EXTRA),
    "filelevel": (_FILELEVEL_CATS, _FILELEVEL_EXTRA),
}
_ARM_FLAG_RX: Final = re.compile(r"^\(\?([aiLmsux]+)\)")


@lru_cache(maxsize=8)
def logfix_bucket_rx(
    bucket: Literal["infra", "struct", "filelevel"],
) -> re.Pattern[str]:
    """基于 ``TAXONOMY_HEAD`` 单源构建并缓存 logfix 归因桶正则（0 YAML）。"""
    cats, extra = _BUCKETS[bucket]
    known = {r.id for r in TAXONOMY_HEAD}
    missing = cats - known
    if missing:
        msg = f"logfix bucket {bucket!r} references unknown taxonomy ids: {sorted(missing)}"
        raise ValueError(msg)
    scoped = [
        f"(?{m.group(1)}:{p[m.end() :]})" if (m := _ARM_FLAG_RX.match(p)) else p
        for rule in TAXONOMY_HEAD
        if rule.id in cats
        for p in (rule.pattern.pattern,)
    ]
    return re.compile("|".join(scoped) + f"|{extra}", re.IGNORECASE)
