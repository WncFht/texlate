r"""编译错误分类规则表（``compile/log/taxonomy_rules.py``）。

声明式 ``TAXONOMY_HEAD`` / ``TAXONOMY_TAIL`` / ``TAXONOMY_WARN`` 规则表与
``TaxonomyRule`` 数据结构，由 ``compile/log/taxonomy.py`` 消费。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "TAXONOMY_HEAD",
    "TAXONOMY_TAIL",
    "TAXONOMY_WARN",
    "WARN_CATEGORIES",
    "TaxonomyRule",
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
        pattern=_rx(r"did not find the (?:tikz|pgf) library '([^']+)'"),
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
        id="float_unprocessed",
        pattern=_rx(r"Too many unprocessed floats|Float\(s\) lost"),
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
