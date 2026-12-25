r"""精简兜底引擎 ``XelatexEngine``（Clean-Slate ``compile/engine/xelatex.py``）。

承接 ``fontspec``/``unicode-math``/``xeCJK`` 原生 Unicode 稿与 ``hjfy-pdflatex``
缺字/崩溃快速回退。彻底剥离旧 20k XeTeX 补丁海（无 ``cjkmap``/``latin.py``/
``shadow.py``/``TEXT_8BIT_FALLBACK``），只保留最小 pdfTeX 剥离与精简
``ctex``/``xeCJK`` 注入。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Final, Literal

from texlate.compile._docseams import (
    _sentinel_wrap,
    _splice_after_seams,
    _splice_before_document,
    find_docclass_ends,
)
from texlate.compile.engine.base import AnchorStyle, EngineFamily, _TeXLiveBase
from texlate.compile.latex209 import upgrade_209
from texlate.compile.mainfile import _resolve_input
from texlate.compile.mask import (
    TEX_SOURCE_SUFFIXES,
    apply_edits,
    group_end,
    visible_tex,
)
from texlate.compile.prepare import iter_project_files, read_tex_bytes, read_tex_safe
from texlate.core.encoding import decode_tex
from texlate.core.fs import _tar_disguised, cache_root, safe_resolve
from texlate.core.sandbox import _texmfdist, find_tool
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    INPUT_BARE_RX,
    INPUT_BRACED_RX,
    SUBDOC_CHILD_RX,
    clean_decl_name,
    iter_depth0,
)

log = logging.getLogger(__name__)

__all__ = [
    "ACM_BASELINESTRETCH_GUARD",
    "CJK_FIRST_USE_WARMUP",
    "CJK_MATH_FALLBACK",
    "CJK_PRESENT_RE",
    "CTEX_LINE",
    "PIXEL_COMPATIBILITY",
    "TIE_ACCENT_FIX",
    "XECJK_BLOCK",
    "XETEX_EARLY_DEFS",
    "InjectRejectError",
    "XelatexEngine",
    "inject_xetex_cjk",
]

_DOC_SOURCE_SUFFIXES: Final = frozenset({".tex", ".ltx"})
_INPUT_HOP_CAP: Final = 64

PIXEL_COMPATIBILITY: Final[str] = r"""% texlate: pdfTeX pixel dimensions for XeTeX
\ifdefined\pdfpxdimen\else\newdimen\pdfpxdimen\pdfpxdimen=65782sp\fi
"""

XETEX_EARLY_DEFS: Final[
    str
] = r"""% texlate: emulation defs consumed by user preamble code
\providecommand{\DeclareUnicodeCharacter}[2]{%
\begingroup\lccode`\~="#1\relax
\lowercase{\endgroup\catcode`~\active\protected\def~}{#2}}
"""

CTEX_LINE: Final[str] = r"\usepackage[fontset=fandol,UTF8,zihao=false]{ctex}"

ACM_BASELINESTRETCH_GUARD: Final[str] = (
    "\n% texlate: acmart \\baselinestretch guard (ctex scheme=chinese \\linespread{1.3})\n"
    r"\ifcsname ACM@origbaselinestretch\endcsname"
    r"\expandafter\let\expandafter\baselinestretch"
    r"\csname ACM@origbaselinestretch\endcsname\fi"
)

XECJK_BLOCK: Final[str] = r"""
% texlate: CJK via xeCJK fallback path
\usepackage{xeCJK}
\setCJKmainfont{FandolSong-Regular.otf}[BoldFont=FandolSong-Bold.otf,ItalicFont=FandolKai-Regular.otf]
\setCJKsansfont{FandolHei-Regular.otf}[BoldFont=FandolHei-Bold.otf]
\setCJKmonofont{FandolFang-Regular.otf}
"""

CJK_PRESENT_RE: Final = re.compile(
    r"\\(?:usepackage|RequirePackage|LoadClass|documentclass)"
    r"[^\n%{]*\{[^}\n%]*\b(?:ctex\w*|xeCJK\w*|CJK\w*|luatexja\w*)\b"
    r"|\\setCJK\w*font\b"
    r"|\\newCJKfontfamily\b"
    r"|\\xeCJKsetup\b"
    r"|\\begin\s*\{CJK\*?\}"
)

CJK_FIRST_USE_WARMUP: Final[str] = r"""
% texlate: xeCJK first-use warmup (frontmatter \vbox poison)
\ifdefined\XeTeXversion
\AtBeginDocument{\setbox0=\hbox{字}}%
\fi
"""

TIE_ACCENT_FIX: Final[str] = r"""
% texlate: \t absent from tuenc.def -> TS1 \accent bypasses xeCJK
\ifdefined\UnicodeEncodingName
\DeclareUnicodeAccent{\t}{865}
\fi
"""

#: 精简版数学模式 CJK 兜底（仅 FandolSong 符号字体，移除 Libertinus/CMU 8-bit 补丁海）。
CJK_MATH_FALLBACK: Final[str] = r"""
% texlate: math CJK fallback via FandolSong symbol font
\ifdefined\Umathcode
\makeatletter
\chardef\TeXlate@dqcat=\the\catcode`\"\catcode`\"=12
\DeclareFontFamily{TU}{texlatecjk}{\hyphenchar\font\m@ne}
\DeclareFontShape{TU}{texlatecjk}{m}{n}{<->"[FandolSong-Regular.otf]"}{}
\DeclareFontShape{TU}{texlatecjk}{b}{n}{<->"[FandolSong-Bold.otf]"}{}
\DeclareFontShape{TU}{texlatecjk}{bx}{n}{<->ssub*texlatecjk/b/n}{}
\DeclareFontShape{TU}{texlatecjk}{m}{it}{<->ssub*texlatecjk/m/n}{}
\DeclareFontShape{TU}{texlatecjk}{m}{sl}{<->ssub*texlatecjk/m/n}{}
\DeclareFontShape{TU}{texlatecjk}{b}{it}{<->ssub*texlatecjk/b/n}{}
\DeclareFontShape{TU}{texlatecjk}{bx}{it}{<->ssub*texlatecjk/b/n}{}
\DeclareFontShape{TU}{texlatecjk}{bx}{sl}{<->ssub*texlatecjk/b/n}{}
\def\TeXlate@mathmap#1#2-#3;{\count@="#2\relax
  \@whilenum\count@<"#3 \do{\Umathcode\count@="0 #1 \count@\advance\count@\@ne}}
\ifnum\count18<15\relax
\DeclareSymbolFont{texlatecjk}{TU}{texlatecjk}{m}{n}
\SetSymbolFont{texlatecjk}{bold}{TU}{texlatecjk}{b}{n}
\TeXlate@mathmap\symtexlatecjk 4E00-9FFF;
\TeXlate@mathmap\symtexlatecjk 3400-4DBF;
\TeXlate@mathmap\symtexlatecjk 3000-303F;
\TeXlate@mathmap\symtexlatecjk FF00-FFEF;
\TeXlate@mathmap\symtexlatecjk 3040-30FF;
\TeXlate@mathmap\symtexlatecjk F900-FAFF;
\TeXlate@mathmap\symtexlatecjk 2E80-2FDF;
\fi
\catcode`\"=\TeXlate@dqcat
\makeatother
\fi
"""


class InjectRejectError(ValueError):
    r"""不可注入形态（如无法升级的 ``\documentstyle`` 或 tar 伪装主文件）。"""

    def __init__(self, reason: str = "latex209") -> None:
        """记录不可注入原因。"""
        self.reason = reason
        super().__init__("inject_reject:" + reason)


# ================================================================ 5 个精简 XeTeX 剥离纯函数
_PDFTEX_OUTPUT_RX: Final = re.compile(
    r"(?:\\global\s*)?\\(?P<control>pdf(?:compresslevel|objcompresslevel|"
    r"minorversion|majorversion|optionpdfminorversion|gentounicode))\s*=?\s*\d+\b"
    r"|\\input\s*(?:\{glyphtounicode(?:\.tex)?\}|glyphtounicode(?:\.tex)?\b)"
)
_USEPACKAGE_NAMES_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*(?:\[[^]]*\])?\s*\{([^}]+)\}"
)
_PDFTEX_DRIVER_RX: Final = re.compile(r"(?:^|,)\s*(pdftex)\s*(?=,|$)")
_DRIVER_SCOPE_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*\[([^]]+)\]"
    r"\s*\{(?=[^}]*\b(?:hyperref|graphicx|graphics|color|xcolor)\b)[^}]*\}"
    r"|\\documentclass\s*\[([^]]+)\]"
    r"|\\PassOptionsTo(?:Package|Class)\s*\{([^}]+)\}"
)


def _filter_usepackage_names(
    text: str, visible: str, drop: set[str], *, empty: str, suffix: str = ""
) -> list[tuple[int, int, str]]:
    edits: list[tuple[int, int, str]] = []
    for match in _USEPACKAGE_NAMES_RX.finditer(visible):
        names = [v.strip() for v in match[1].split(",")]
        kept = [v for v in names if v not in drop]
        if kept != names:
            value = (
                text[match.start() : match.start(1)] + ",".join(kept) + "}"
                if kept
                else empty
            )
            edits.append((match.start(), match.end(), value + suffix))
    return edits


def _strip_pdftex_outputs(text: str, *, doc_source: bool = True) -> str:
    visible = visible_tex(text)
    edits: list[tuple[int, int, str]] = []
    if doc_source:
        edits = [(m.start(), m.end(), "") for m in _PDFTEX_OUTPUT_RX.finditer(visible)]
        edits.extend(
            (m.start(), group_end(visible, m.end() - 1), "")
            for m in re.finditer(r"\\DisableLigatures\s*(?:\[[^]]*\]\s*)?\{", visible)
        )
    unsupported = {"expansion", "spacing", "kerning"}
    for pattern in (
        r"\\(?:usepackage|RequirePackage)\s*\[([^]]*)\]\s*\{[^}]*\bmicrotype\b[^}]*\}",
        r"\\PassOptionsToPackage\s*\{([^{}]*)\}\s*\{[^}]*\bmicrotype\b[^}]*\}",
        r"\\microtypesetup\s*\{([^{}]*)\}",
    ):
        for match in re.finditer(pattern, visible):
            options = text[match.start(1) : match.end(1)]
            edits.extend(
                (
                    match.start(1) + option.start(1),
                    match.start(1) + option.end(),
                    option[1] + "=false",
                )
                for option in re.finditer(
                    r"(?:^|,)\s*([A-Za-z]+)(?:\s*=\s*([^,]*))?", options
                )
                if option[1] in unsupported and (option[2] or "").strip() != "false"
            )
    return apply_edits(text, edits)


def _convert_pixel_dims(text: str) -> str:
    visible = visible_tex(text)
    ranges: list[tuple[int, int, str]] = []
    for match in re.finditer(r"\\includegraphics\*?\s*\[([^]]*)\]", visible):
        ranges.extend(
            (
                match.start(1) + option.start(1),
                match.start(1) + option.end(1),
                r"\pdfpxdimen",
            )
            for option in re.finditer(
                r"(?<![a-zA-Z])(?:width|height|totalheight|bbllx|bblly|bburx|"
                r"bbury|natwidth|natheight)\s*=\s*([^,]+)",
                match[1],
            )
        )
        ranges.extend(
            (match.start(1) + option.start(1), match.start(1) + option.end(1), "bp")
            for option in re.finditer(
                r"(?<![a-zA-Z])(?:trim|viewport|bb)\s*=\s*([^,]+)", match[1]
            )
        )
    for pattern in (
        r"\\(?:setlength|addtolength)\s*\{[^{}]+\}\s*\{([^{}]+)\}",
        r"\\(?:hspace|vspace)\*?\s*\{([^{}]+)\}",
        r"\\rule\s*(?:\[([^]]*)\])?\s*\{([^{}]+)\}\s*\{([^{}]+)\}",
        (
            r"\\(?:hskip|vskip|kern|hsize|vsize|textwidth|textheight|linewidth|"
            r"columnwidth|parindent|parskip)\s*=?\s*"
            r"([+-]?\s*(?:\d+(?:\.\d*)?|\.\d+)\s*px)\b"
        ),
    ):
        for match in re.finditer(pattern, visible):
            ranges.extend(
                (*match.span(index), r"\pdfpxdimen")
                for index in range(1, len(match.groups()) + 1)
                if match[index] is not None
            )
    edits: dict[tuple[int, int], str] = {}
    for start, end, suffix in ranges:
        for match in re.finditer(
            r"(?<![A-Za-z\\])([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*px\b",
            visible[start:end],
        ):
            edits[(start + match.start(), start + match.end())] = match[1] + suffix
    return apply_edits(text, [(s, e, v) for (s, e), v in edits.items()])


def _strip_inputenc_fontenc(text: str) -> str:
    return apply_edits(
        text,
        _filter_usepackage_names(
            text, visible_tex(text), {"inputenc", "fontenc"}, empty=" "
        ),
    )


def _rewrite_pdf_primitives_xetex(text: str, *, doc_source: bool = True) -> str:
    visible = visible_tex(text)
    edits: list[tuple[int, int, str]] = []
    if doc_source:
        edits = [
            (m.start(), group_end(visible, m.end() - 1), "\n")
            for m in re.finditer(r"\\pdfinfo\s*\{", visible)
        ]
        edits.extend(
            (m.start(), m.end(), " ")
            for m in re.finditer(r"\\pdfoutput\s*=?\s*1\b", visible)
        )
    text = apply_edits(text, edits)

    visible = visible_tex(text)
    for match in reversed(list(_DRIVER_SCOPE_RX.finditer(visible))):
        group = next(
            i for i in range(1, len(match.groups()) + 1) if match[i] is not None
        )
        for option in reversed(list(_PDFTEX_DRIVER_RX.finditer(match[group]))):
            start = match.start(group) + option.start(1)
            end = match.start(group) + option.end(1)
            text = text[:start] + "xetex" + text[end:]
    return text


def _adapt_legacy_cjk_xetex(text: str) -> str:
    visible = visible_tex(text)
    loader = "usepackage" if BEGIN_DOC_RX.search(visible) else "RequirePackage"
    native = (
        "\n% texlate: adapted legacy CJK\n\\"
        + loader
        + "{xeCJK}\n"
        + "\\setCJKmainfont{FandolSong-Regular.otf}"
        + "[BoldFont=FandolSong-Bold.otf,ItalicFont=FandolKai-Regular.otf]\n"
        + "\\setCJKsansfont{FandolHei-Regular.otf}[BoldFont=FandolHei-Bold.otf]\n"
        + "\\setCJKmonofont{FandolFang-Regular.otf}\n"
    )
    changes = _filter_usepackage_names(
        text, visible, {"CJK", "CJKutf8"}, empty="", suffix=native
    )
    changes.extend(
        (match.start(), match.end(), "{" if match[0].startswith(r"\begin") else "}")
        for match in re.finditer(
            r"\\begin\s*\{CJK\*?\}\s*\{[^{}]*\}\s*\{[^{}]*\}|\\end\s*\{CJK\*?\}",
            visible,
        )
    )
    return apply_edits(text, changes)


def _splice_early_defs(text: str) -> str:
    if XETEX_EARLY_DEFS in text:
        return text
    if any(iter_depth0(SUBDOC_CHILD_RX, visible_tex(text))):
        return text
    seams = [hit for hit in find_docclass_ends(text) if hit[2] == "documentclass"]
    return _splice_after_seams(text, seams, XETEX_EARLY_DEFS) if seams else text


def _adapt_xetex_text(text: str, *, doc_source: bool = True) -> str:
    text = _strip_pdftex_outputs(text, doc_source=doc_source)
    if doc_source:
        text = _convert_pixel_dims(text)
    visible = visible_tex(text)
    if r"\pdfpxdimen" in visible and PIXEL_COMPATIBILITY not in text:
        text = PIXEL_COMPATIBILITY + text
        visible = visible_tex(text)
    preamble_ok = bool(BEGIN_DOC_RX.search(visible)) and not any(
        iter_depth0(SUBDOC_CHILD_RX, visible)
    )
    if preamble_ok and r"\PassOptionsToPackage{no-math}{fontspec}" not in visible:
        text = "\\PassOptionsToPackage{no-math}{fontspec}\n" + text
    if doc_source:
        text = _splice_early_defs(text)
    text = _strip_inputenc_fontenc(text)
    text = _rewrite_pdf_primitives_xetex(text, doc_source=doc_source)
    return _adapt_legacy_cjk_xetex(text)


# ================================================================ 精简 XeTeX CJK 注入
def _inject_cjk_text(  # noqa: C901 -- ctex/xecjk 双模锚点注入
    tex: str,
    *,
    mode: Literal["ctex", "xecjk"] = "ctex",
    root: Path | None = None,
    defer_math_fallback: bool = False,
) -> tuple[str, dict[str, object]]:
    if CJK_PRESENT_RE.search(visible_tex(tex)):
        return tex, {"status": "already"}
    hits = find_docclass_ends(tex)
    if not hits:
        return tex, {"status": "no-docline"}
    _pos, lineno, cmd = hits[0]
    conv: dict[str, object] | None = None
    if cmd == "documentstyle":
        tex, conv = upgrade_209(tex, root=root)
        if conv.get("status") != "converted":
            raise InjectRejectError(str(conv.get("reason") or "latex209"))
        hits = find_docclass_ends(tex)
        if not hits:
            raise InjectRejectError
        lineno = hits[0][1]
    block = (
        CTEX_LINE + "  % [texlate injected]" + ACM_BASELINESTRETCH_GUARD
        if mode == "ctex"
        else XECJK_BLOCK
    )
    block += CJK_FIRST_USE_WARMUP + TIE_ACCENT_FIX
    bd_in_main = any(
        m.start() > hits[0][0] for m in iter_depth0(BEGIN_DOC_RX, visible_tex(tex))
    )
    if not bd_in_main and not defer_math_fallback:
        block += CJK_MATH_FALLBACK
    if len(hits) > 1:
        block = _sentinel_wrap(block, "TeXlateCJKloaded", what="CJK support")
    out = _splice_after_seams(tex, hits, block)
    if bd_in_main and not defer_math_fallback:
        out = _splice_before_document(out, CJK_MATH_FALLBACK, after=hits[0][0])
    info: dict[str, object] = {"status": "injected", "mode": mode, "line": lineno}
    if conv is not None:
        info["upgrade209"] = conv
    if len(hits) > 1:
        info["seams"] = len(hits)
    return out, info


def _collect_input_hops(
    rroot: Path, parent_dir: Path, main_vis: str, first_bd: int | None
) -> list[tuple[Path, str, int]]:
    hops: list[tuple[Path, str, int]] = []
    for m in sorted(
        (*INPUT_BRACED_RX.finditer(main_vis), *INPUT_BARE_RX.finditer(main_vis)),
        key=lambda x: x.start(),
    ):
        if (m.groupdict().get("verb") or "input") != "input":
            continue
        if first_bd is not None and m.start() > first_bd:
            break
        name = clean_decl_name(m["arg"])
        tgt = _resolve_input(rroot, parent_dir, name) if name is not None else None
        blob = read_tex_bytes(tgt) if tgt is not None else None
        if tgt is not None and blob is not None:
            hops.append((tgt, decode_tex(blob), m.start()))
            if len(hops) >= _INPUT_HOP_CAP:
                break
    return hops


def _input_hop_inject(
    root: Path,
    main_path: Path,
    main_text: str,
    *,
    mode: Literal["ctex", "xecjk"],
) -> tuple[str, dict[str, object]] | None:
    rroot = safe_resolve(root)
    mpath = safe_resolve(main_path)
    if rroot is None or mpath is None:
        return None
    main_vis = visible_tex(main_text)
    bd_positions = [m.start() for m in iter_depth0(BEGIN_DOC_RX, main_vis)]
    first_bd = min(bd_positions) if bd_positions else None
    hops = _collect_input_hops(rroot, mpath.parent, main_vis, first_bd)
    if not hops:
        return None
    for tgt, sub, _ipos in hops:
        if CJK_PRESENT_RE.search(visible_tex(sub)):
            return main_text, {
                "status": "already",
                "input_hop": tgt.relative_to(rroot).as_posix(),
            }
    for tgt, sub, ipos in hops:
        defer = first_bd is not None
        new_sub, sinfo = _inject_cjk_text(
            sub, mode=mode, root=rroot, defer_math_fallback=defer
        )
        if sinfo.get("status") == "no-docline":
            continue
        sinfo["input_hop"] = tgt.relative_to(rroot).as_posix()
        if sinfo.get("status") != "injected":
            return main_text, sinfo
        tgt.write_text(new_sub, encoding="utf-8", newline="")
        if defer:
            main_text = _splice_before_document(
                main_text, CJK_MATH_FALLBACK, after=ipos
            )
            sinfo["math_fallback"] = "main-bd"
        return main_text, sinfo
    return None


def inject_xetex_cjk(
    root: Path,
    main: str | Path,
    *,
    mode: Literal["ctex", "xecjk"] = "ctex",
) -> dict[str, object]:
    r"""向主文件（或一跳 ``\input`` preamble）注入精简 ``ctex`` / ``xeCJK`` 支持。"""
    main_path = root / main if isinstance(main, str) else main
    blob = main_path.read_bytes()
    if _tar_disguised(blob):
        raise InjectRejectError(reason="nontex")
    text = decode_tex(blob)
    new_text, info = _inject_cjk_text(text, mode=mode, root=root)
    if info.get("status") == "no-docline":
        hop = _input_hop_inject(root, main_path, text, mode=mode)
        if hop is not None:
            new_text, info = hop
    if new_text != text:
        main_path.write_text(new_text, encoding="utf-8", newline="")
    return info


# ================================================================ XelatexEngine
class XelatexEngine(_TeXLiveBase):
    """轻量兜底引擎：承接 ``fontspec``/``unicode-math``/``xeCJK`` 与 ``hjfy`` 快速回退。"""

    name = "xelatex"
    family: EngineFamily = "xetex"
    mark_style: AnchorStyle = "xdvipdfmx"

    def __init__(
        self,
        binary: str | None = None,
        *,
        cjk_mode: Literal["ctex", "xecjk"] = "ctex",
        halt_on_error: bool = True,
        texmfhome: Path | None = None,
        repository: str | None = None,
    ) -> None:
        """初始化精简 ``xelatex`` 兜底引擎。"""
        super().__init__(
            binary=binary,
            halt_on_error=halt_on_error,
            texmfhome=texmfhome,
            repository=repository,
        )
        self.cjk_mode: Literal["ctex", "xecjk"] = cjk_mode
        self._fontconfig_memo: tuple[Path | None, str] | None = None

    def detect(self) -> str | None:
        """定位 ``xelatex`` 二进制。"""
        return self.binary or find_tool("xelatex")

    def _fontconfig_conf(self) -> str | None:
        if (
            self._fontconfig_memo is not None
            and self._fontconfig_memo[0] == self.texmfhome
            and Path(self._fontconfig_memo[1]).is_file()
        ):
            return self._fontconfig_memo[1]
        dist = _texmfdist()
        dirs: list[str] = []
        if dist:
            dirs.append(str(Path(dist) / "fonts" / "opentype"))
            dirs.append(str(Path(dist) / "fonts" / "truetype"))
        home_ot = (
            self.texmfhome / "home" / "fonts" / "opentype"
            if self.texmfhome
            else Path.home() / "texmf" / "fonts" / "opentype"
        )
        dirs.append(str(home_ot))
        try:
            cdir = (
                self.texmfhome / "home" / "fontconfig"
                if self.texmfhome
                else cache_root() / "fontconfig"
            )
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "cache").mkdir(parents=True, exist_ok=True)
            conf = cdir / "fonts.conf"
            body = [
                "<?xml version='1.0'?>",
                "<!DOCTYPE fontconfig SYSTEM 'fonts.dtd'>",
                "<fontconfig>",
                '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>',
                *(f"  <dir>{d}</dir>" for d in dirs),
                f"  <cachedir>{cdir / 'cache'}</cachedir>",
                "</fontconfig>",
            ]
            conf.write_text("\n".join(body) + "\n", encoding="utf-8", newline="")
        except OSError:
            return None
        self._fontconfig_memo = (self.texmfhome, str(conf))
        return str(conf)

    def _extra_env(self) -> dict[str, str]:
        fc = self._fontconfig_conf()
        return {"FONTCONFIG_FILE": fc} if fc else {}

    def prepare(
        self,
        root: Path,
        main: str,
        *,
        expect_cjk: bool = True,
    ) -> dict[str, object]:
        """精简 XeTeX 编译前准备：最小 pdfTeX 剥离 + 按需 ``ctex``/``xeCJK`` 注入。"""
        rewritten = 0
        for path in iter_project_files(root, TEX_SOURCE_SUFFIXES):
            text = read_tex_safe(path)
            if text is None:
                continue
            doc_source = path.suffix.lower() in _DOC_SOURCE_SUFFIXES
            new_text = _adapt_xetex_text(text, doc_source=doc_source)
            if new_text != text:
                try:
                    path.write_text(new_text, encoding="utf-8", newline="")
                except OSError:
                    continue
                rewritten += 1
        info: dict[str, object] = {"xetex_adapted_files": rewritten}
        if expect_cjk:
            info["cjk"] = inject_xetex_cjk(root, main, mode=self.cjk_mode)
        else:
            info["cjk"] = {"status": "skipped"}
        return info
