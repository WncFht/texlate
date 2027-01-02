r"""兜底引擎 ``XelatexEngine`` 与最小 ``ctex``/``xeCJK`` 注入（单遍 ``TexMask``）。"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Final, Literal

from texlate.compile.contracts import TEX_SOURCE_SUFFIXES, group_end
from texlate.compile.engine.base import EngineFamily, _TeXLiveBase
from texlate.compile.project.graph import ProjectGraph
from texlate.compile.project.preamble import (
    Anchor,
    PreamblePatcher,
    _before_docclass_pos,
    find_docclass_ends,
    sentinel_wrap,
    splice_after_seams,
    splice_before_document,
)
from texlate.compile.project.prepare import (
    _DRIVER_PACKAGES,
    iter_project_files,
    read_tex_safe,
    rewrite_driver_options,
)
from texlate.core.fs import cache_root
from texlate.core.sandbox import _texmfdist, find_tool
from texlate.core.texscan import BEGIN_DOC_RX, SUBDOC_CHILD_RX, TexMask, iter_depth0
from texlate.core.text import apply_edits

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

# 只为本程序注入的 Fandol 字族补缺字，保留原有字形及度量。
CJK_FONT_FALLBACK: Final[str] = r"""
\IfFontExistsTF{Noto Sans CJK SC}{%
  \xeCJKsetup{AutoFallBack=true}%
  \setCJKfallbackfamilyfont{\CJKrmdefault}{Noto Sans CJK SC}%
  \setCJKfallbackfamilyfont{\CJKsfdefault}{Noto Sans CJK SC}%
  \setCJKfallbackfamilyfont{\CJKttdefault}{Noto Sans CJK SC}%
}{}
"""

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
    r"""不可注入形态（如无法升级的 ``\documentstyle``）。"""

    def __init__(self, reason: str = "latex209") -> None:
        """记录不可注入原因。"""
        self.reason = reason
        super().__init__("inject_reject:" + reason)


# ================================================================ 单遍 TexMask XeTeX 适配
_PDFTEX_OUTPUT_RX: Final = re.compile(
    r"(?:\\global\s*)?\\(?P<control>pdf(?:compresslevel|objcompresslevel|"
    r"minorversion|majorversion|optionpdfminorversion|gentounicode))\s*=?\s*\d+\b"
    r"|\\input\s*(?:\{glyphtounicode(?:\.tex)?\}|glyphtounicode(?:\.tex)?\b)"
)
_USEPACKAGE_NAMES_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*(?:\[[^]]*\])?\s*\{([^}]+)\}"
)
_MICROTYPE_UNSUPPORTED: Final[frozenset[str]] = frozenset(
    {"expansion", "spacing", "kerning"}
)
_MICROTYPE_PATTERNS: Final[tuple[str, ...]] = (
    r"\\(?:usepackage|RequirePackage)\s*\[([^]]*)\]\s*\{[^}]*\bmicrotype\b[^}]*\}",
    r"\\PassOptionsToPackage\s*\{([^{}]*)\}\s*\{[^}]*\bmicrotype\b[^}]*\}",
    r"\\microtypesetup\s*\{([^{}]*)\}",
)
_LEGACY_CJK_ENV_RX: Final = re.compile(
    r"\\begin\s*\{CJK\*?\}\s*\{[^{}]*\}\s*\{[^{}]*\}|\\end\s*\{CJK\*?\}"
)
_PDF_OUTPUT_ONE_RX: Final = re.compile(r"\\pdfoutput\s*=?\s*1\b")
_PDFINFO_RX: Final = re.compile(r"\\pdfinfo\s*\{")
_PX_DIM_RX: Final = re.compile(r"(?<![A-Za-z\\])([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*px\b")


_DROP_PKG_NAMES: Final[frozenset[str]] = frozenset(
    {"inputenc", "fontenc", "CJK", "CJKutf8"}
)
_LEGACY_CJK_PKGS: Final[frozenset[str]] = frozenset({"CJK", "CJKutf8"})


def _filter_usepackage_names(
    visible: str, *, native_xecjk: str
) -> list[tuple[int, int, str]]:
    """单遍剥离 ``inputenc``/``fontenc``/``CJK``/``CJKutf8``，与 ``[opts]`` 编辑数学严格不相交。"""
    edits: list[tuple[int, int, str]] = []
    for match in _USEPACKAGE_NAMES_RX.finditer(visible):
        names = [v.strip() for v in match[1].split(",")]
        kept = [v for v in names if v not in _DROP_PKG_NAMES]
        if kept == names:
            continue
        had_cjk = any(v in _LEGACY_CJK_PKGS for v in names)
        if kept:
            edits.append((match.start(1), match.end(1), ",".join(kept)))
            if had_cjk:
                edits.append((match.end(), match.end(), native_xecjk))
        else:
            edits.append((match.start(), match.end(), native_xecjk if had_cjk else " "))
    return edits


def _pdftex_output_edits(
    text: str, visible: str, *, doc_source: bool
) -> list[tuple[int, int, str]]:
    edits: list[tuple[int, int, str]] = []
    if doc_source:
        edits.extend(
            (m.start(), m.end(), "") for m in _PDFTEX_OUTPUT_RX.finditer(visible)
        )
        edits.extend(
            (m.start(), group_end(visible, m.end() - 1), "")
            for m in re.finditer(r"\\DisableLigatures\s*(?:\[[^]]*\]\s*)?\{", visible)
        )
    for pattern in _MICROTYPE_PATTERNS:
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
                if option[1] in _MICROTYPE_UNSUPPORTED
                and (option[2] or "").strip() != "false"
            )
    return edits


def _pixel_dim_edits(visible: str) -> list[tuple[int, int, str]]:
    if "px" not in visible:
        return []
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
        for match in _PX_DIM_RX.finditer(visible[start:end]):
            edits[(start + match.start(), start + match.end())] = match[1] + suffix
    return [(s, e, v) for (s, e), v in edits.items()]


def _drop_contained_edits(
    edits: list[tuple[int, int, str]],
) -> list[tuple[int, int, str]]:
    """保留外层编辑并丢弃被其包含/重叠的子区间，确保编辑集合不相交。"""
    kept: list[tuple[int, int, str]] = []
    for edit in sorted(edits, key=lambda e: (e[0], -(e[1] - e[0]))):
        if kept and edit[0] < kept[-1][1]:
            continue
        kept.append(edit)
    return kept


def _prepend_after_header(text: str, prefix: str) -> str:
    pos = _before_docclass_pos(text)
    if pos > 0 and text[pos - 1] not in "\ufeff\n":
        prefix = "\n" + prefix
    return text[:pos] + prefix + text[pos:]


def _adapt_xetex_text(text: str, *, doc_source: bool = True) -> str:
    """单遍 ``TexMask`` 融合 pdfTeX 剥离、像素维度适配、inputenc/fontenc 去除与旧 CJK 转换。"""
    visible = TexMask.build(text).masked
    has_bd = BEGIN_DOC_RX.search(visible) is not None
    edits: list[tuple[int, int, str]] = []
    edits.extend(_pdftex_output_edits(text, visible, doc_source=doc_source))
    px_edits = _pixel_dim_edits(visible) if doc_source else []
    edits.extend(px_edits)
    loader = "usepackage" if has_bd else "RequirePackage"
    native_xecjk = XECJK_BLOCK.replace("\\usepackage{xeCJK}", f"\\{loader}{{xeCJK}}", 1)
    edits.extend(_filter_usepackage_names(visible, native_xecjk=native_xecjk))
    if doc_source:
        edits.extend(
            (m.start(), group_end(visible, m.end() - 1), "\n")
            for m in _PDFINFO_RX.finditer(visible)
        )
        edits.extend(
            (m.start(), m.end(), " ") for m in _PDF_OUTPUT_ONE_RX.finditer(visible)
        )
    edits.extend(
        (match.start(), match.end(), "{" if match[0].startswith(r"\begin") else "}")
        for match in _LEGACY_CJK_ENV_RX.finditer(visible)
    )
    if edits:
        text = apply_edits(text, _drop_contained_edits(edits), preserve_lines=True)
        visible = TexMask.build(text).masked
    if "pdftex" in visible:
        text, drv_n = rewrite_driver_options(
            text,
            replace_fn=lambda tok: "xetex" if tok == "pdftex" else tok,
            packages=_DRIVER_PACKAGES,
            vis=visible,
        )
        if drv_n > 0:
            visible = TexMask.build(text).masked
    preamble_ok = has_bd and not any(iter_depth0(SUBDOC_CHILD_RX, visible))
    prefix = ""
    if (px_edits or r"\pdfpxdimen" in visible) and PIXEL_COMPATIBILITY not in text:
        prefix += PIXEL_COMPATIBILITY
    if preamble_ok and r"\PassOptionsToPackage{no-math}{fontspec}" not in visible:
        prefix += "\\PassOptionsToPackage{no-math}{fontspec}\n"
    if prefix:
        text = _prepend_after_header(text, prefix)
        visible = TexMask.build(text).masked
    if (
        doc_source
        and XETEX_EARLY_DEFS not in text
        and not any(iter_depth0(SUBDOC_CHILD_RX, visible))
    ):
        seams = [
            hit
            for hit in find_docclass_ends(text, vis=visible)
            if hit[2] == "documentclass"
        ]
        if seams:
            text = splice_after_seams(text, seams, XETEX_EARLY_DEFS, vis=visible)
    return text


# ================================================================ 精简 XeTeX CJK 注入
def _inject_cjk_text(
    tex: str,
    *,
    mode: Literal["ctex", "xecjk"] = "ctex",
    defer_math_fallback: bool = False,
) -> tuple[str, dict[str, object]]:
    vis = TexMask.build(tex).masked
    if CJK_PRESENT_RE.search(vis):
        return tex, {"status": "already"}
    hits = find_docclass_ends(tex, vis=vis)
    if not hits:
        return tex, {"status": "no-docline"}
    if all(cmd == "documentstyle" for _p, _l, cmd in hits):
        raise InjectRejectError(reason="latex209")
    _pos, lineno, _cmd = hits[0]
    block = (
        CTEX_LINE + "  % [texlate injected]" + ACM_BASELINESTRETCH_GUARD
        if mode == "ctex"
        else XECJK_BLOCK
    )
    block += CJK_FONT_FALLBACK + CJK_FIRST_USE_WARMUP + TIE_ACCENT_FIX
    bd_in_main = any(m.start() > hits[0][0] for m in iter_depth0(BEGIN_DOC_RX, vis))
    if not bd_in_main and not defer_math_fallback:
        block += CJK_MATH_FALLBACK
    if len(hits) > 1:
        block = sentinel_wrap(block, "TeXlateCJKloaded", what="CJK support")
    out = splice_after_seams(tex, hits, block, vis=vis)
    if bd_in_main and not defer_math_fallback:
        out = splice_before_document(out, CJK_MATH_FALLBACK, after=hits[0][0])
    info: dict[str, object] = {"status": "injected", "mode": mode, "line": lineno}
    if len(hits) > 1:
        info["seams"] = len(hits)
    return out, info


def _try_inject_cjk_hop(
    graph: ProjectGraph,
    root: Path,
    main_path: Path,
    *,
    mode: Literal["ctex", "xecjk"],
) -> dict[str, object] | None:
    patcher = PreamblePatcher(graph)
    hops = patcher.find_preamble_hops(main_path)
    resolved_root = root.resolve()
    for tgt, _ipos in hops:
        if CJK_PRESENT_RE.search(graph.visible(tgt)):
            return {
                "status": "already",
                "input_hop": tgt.relative_to(resolved_root).as_posix(),
            }
    main_vis = graph.visible(main_path)
    first_bd = next((m.start() for m in iter_depth0(BEGIN_DOC_RX, main_vis)), None)
    for tgt, ipos in hops:
        sub = graph.read(tgt)
        if sub is None:
            continue
        defer = first_bd is not None
        new_sub, sinfo = _inject_cjk_text(sub, mode=mode, defer_math_fallback=defer)
        if sinfo.get("status") == "no-docline":
            continue
        sinfo["input_hop"] = tgt.relative_to(resolved_root).as_posix()
        if sinfo.get("status") != "injected":
            return sinfo
        tgt.write_text(new_sub, encoding="utf-8", newline="")
        graph.put_text(tgt, new_sub)
        if defer:
            pr = patcher.inject_preamble(
                CJK_MATH_FALLBACK,
                anchor=Anchor.BEFORE_DOCUMENT,
                sentinel="TeXlateMathFB",
                allow_subfile_fallback=False,
                after=ipos,
            )
            if pr.applied:
                sinfo["math_fallback"] = "main-bd"
        return sinfo
    return None


def inject_xetex_cjk(
    root: Path,
    main: str | Path,
    *,
    mode: Literal["ctex", "xecjk"] = "ctex",
) -> dict[str, object]:
    r"""向主文件（或一跳 ``\input`` preamble）注入精简 ``ctex`` / ``xeCJK`` 支持。"""
    main_path = root / main if isinstance(main, str) else main
    graph = ProjectGraph(root, main_path)
    text = graph.read(main_path)
    if text is None:
        return {"status": "unreadable"}
    new_text, info = _inject_cjk_text(text, mode=mode)
    if info.get("status") == "no-docline":
        hop_info = _try_inject_cjk_hop(graph, root, main_path, mode=mode)
        if hop_info is not None:
            return hop_info
    if new_text != text:
        main_path.write_text(new_text, encoding="utf-8", newline="")
    return info


# ================================================================ XelatexEngine
class XelatexEngine(_TeXLiveBase):
    """轻量兜底引擎：承接 ``fontspec``/``unicode-math``/``xeCJK`` 与 ``hjfy`` 快速回退。"""

    name = "xelatex"
    family: EngineFamily = "xetex"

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
        """精简 XeTeX 编译前准备：单遍 ``TexMask`` 适配 + 按需 ``ctex``/``xeCJK`` 注入。"""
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
