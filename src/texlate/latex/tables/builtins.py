r"""内建命令与环境紧凑表驱动声明（零阴影、冲突 ``spec`` 必报错）。"""

from __future__ import annotations

from texlate.core.texscan import DEAD_ENVS, VERBATIM_ENVS
from texlate.core.texscan import MATH_ENVS as _CORE_MATH_ENVS
from texlate.latex.argspec import (
    EMPTY_SPEC,
    ArgRole,
    ArgSpecIR,
    SlotIdentKind,
    compile_xparse,
)
from texlate.latex.tables.registry import CmdEntry, CmdFlags, EnvEntry, EnvFlags

__all__ = [
    "ACCENT_CHARS",
    "BUILTIN_CMDS",
    "BUILTIN_ENVS",
    "COND_RX_PAT",
    "FILENAME_CHARS",
    "IMPORT2_CMDS",
]

ACCENT_CHARS: frozenset[str] = frozenset("'`^\"~=.uvHrtcdbkz")
IMPORT2_CMDS: tuple[str, ...] = ("import", "subimport")
FILENAME_CHARS: frozenset[str] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-"
)
COND_RX_PAT = r"^(if[a-zA-Z@]*|else|fi|or)$"

_F, _E = CmdFlags, EnvFlags
_K, _C, _T, _OT, _S, _V = (
    ArgRole.KEY,
    ArgRole.COLSPEC,
    ArgRole.TEXT,
    ArgRole.OPT_TEXT,
    ArgRole.SKIP,
    ArgRole.VERBATIM,
)
_ST, _LO, _SP, _KV = (
    SlotIdentKind.STRICT,
    SlotIdentKind.LOOSE,
    SlotIdentKind.SPEC,
    SlotIdentKind.KVNL,
)


def _sp(
    sig: str,
    roles: tuple[ArgRole, ...] = (),
    idents: dict[int, SlotIdentKind] | None = None,
) -> ArgSpecIR:
    return compile_xparse(sig, roles=roles, ident_kinds=idents)


def _conflict_fail(kind: str, name: str) -> None:
    msg = f"conflicting {kind} spec for {name!r}"
    raise ValueError(msg)


def _merge_cmd(  # noqa: PLR0913 -- 表驱动命令合并参数
    out: dict[str, CmdEntry],
    names: str | tuple[str, ...] | frozenset[str],
    flags: CmdFlags,
    spec: ArgSpecIR = EMPTY_SPEC,
    *,
    slot: str = "",
    cidx: int | None = None,
    pair: str = "",
    tail: str = "",
) -> None:
    seq = names.split() if isinstance(names, str) else names
    for n in seq:
        p = out.get(n)
        if p is None:
            out[n] = CmdEntry(n, flags, spec, slot, cidx, pair, tail)
            continue
        if spec and p.spec and spec != p.spec:
            _conflict_fail("cmd", n)
        out[n] = CmdEntry(
            n,
            p.flags | flags,
            spec or p.spec,
            slot or p.slot_kind,
            cidx if cidx is not None else p.chunk_arg_idx,
            pair or p.pair_end,
            tail or p.tail_kind,
        )


def _merge_env(
    out: dict[str, EnvEntry],
    names: str | tuple[str, ...] | frozenset[str],
    flags: EnvFlags,
    spec: ArgSpecIR = EMPTY_SPEC,
    *,
    slot: str = "",
) -> None:
    seq = names.split() if isinstance(names, str) else names
    for n in seq:
        p = out.get(n)
        if p is None:
            out[n] = EnvEntry(n, flags, spec, slot)
            continue
        if spec and p.spec and spec != p.spec:
            _conflict_fail("env", n)
        out[n] = EnvEntry(n, p.flags | flags, spec or p.spec, slot or p.slot_kind)


# fmt: off
_OM_T = _sp("om", (_S, _T))
_SOOM_K = _sp("soom", (_S, _S, _S, _K), {3: _ST})
_SM_K = _sp("sm", (_S, _K), {1: _ST})
_M_K = _sp("m", (_K,), {0: _ST})
_OM_K = _sp("om", (_S, _K), {1: _ST})
_SOM_K = _sp("som", (_S, _S, _K), {2: _ST})
_SMM_K = _sp("smm", (_S, _K, _K), {1: _ST, 2: _ST})
_MM_K = _sp("mm", (_K, _K), {0: _ST, 1: _ST})
_M_S = _sp("m")
_O_S = _sp("o")
_MM_S = _sp("mm")
_OM_S = _sp("om")
_NM_S = _sp("nm")
_N_S = _sp("n")

_CMD_ROWS: tuple[tuple[str, CmdFlags, ArgSpecIR, str, int | None, str], ...] = (
    # chunk args
    ("section subsection subsubsection paragraph subparagraph chapter part sect subsect caption subcaption tablecaption", _F.CHUNK_ARG | _F.MOVING_CTX, _OM_T, "", 1, ""),
    ("captionof", _F.CHUNK_ARG | _F.MOVING_CTX, _sp("mom", (_S, _S, _T)), "", 2, ""),
    ("title subtitle thanks", _F.CHUNK_ARG | _F.MOVING_CTX, _OM_T, "", 1, ""),
    ("footnote footnotetext", _F.CHUNK_ARG, _sp("om", (_K, _T), {0: _ST}), "footopt", 1, ""),
    ("abstract abst keywords", _F.CHUNK_ARG, _OM_T, "", 1, ""),
    ("tablenotetext", _F.CHUNK_ARG, _sp("mm", (_S, _T)), "", 1, ""),
    ("pinlabel tablecomments", _F.CHUNK_ARG, _sp("m", (_T,)), "", 0, ""),
    # protect blocks
    ("author", _F.PROTECT_BLOCK | _F.MOVING_CTX, _OM_T, "", None, ""),
    ("date", _F.PROTECT_BLOCK, _OM_T, "", None, ""),
    ("address", _F.PROTECT_BLOCK, _OM_S, "", None, ""),
    ("inst affiliation preprintnumber recdate publishedin institute orcid", _F.PROTECT_BLOCK, _M_S, "", None, ""),
    ("markboth", _F.PROTECT_BLOCK | _F.MOVING_CTX, _MM_S, "", None, ""),
    ("markright", _F.PROTECT_BLOCK | _F.MOVING_CTX, _M_S, "", None, ""),
    ("email", _F.PROTECT_BLOCK | _F.NONTEXT_MARK, _OM_K, "url", None, ""),
    # cite / ref / protect
    ("cite citep citet citealp citealt citeauthor citeyear citeyearpar citetext citeonline parencite textcite footcite smartcite supercite autocite fullcite shortcite citeN citeasnoun citenum nocite upcite citeyearnp", _F.CITE | _F.NONTEXT_MARK | _F.SLOT_AUDIT | _F.SLOT_KEYLIST, _SOOM_K, "cite", None, ""),
    ("ref eqref autoref pageref", _F.REF | _F.NONTEXT_MARK | _F.SLOT_AUDIT, _SM_K, "ref", None, ""),
    ("cref Cref cpageref vref vpageref nameref subref", _F.REF | _F.NONTEXT_MARK, _SOOM_K, "refx", None, ""),
    ("crefrange Crefrange", _F.REF | _F.NONTEXT_MARK, _SMM_K, "refx", None, ""),
    ("fref Fref labelcref labelpageref", _F.REF | _F.NONTEXT_MARK, _sp("soom", (_S, _S, _S, _K)), "", None, ""),
    ("refeq itemref footref thmref", _F.NONE, _SOOM_K, "refx", None, ""),
    ("label", _F.PROTECT | _F.NONTEXT_MARK | _F.SLOT_AUDIT, _OM_K, "ref", None, ""),
    ("url path", _F.PROTECT | _F.NONTEXT_MARK | _F.VERBATIM, _sp("m", (_V,), {0: _ST}), "url", None, ""),
    ("includegraphics", _F.PROTECT | _F.NONTEXT_MARK | _F.SLOT_AUDIT, _SOOM_K, "path", None, ""),
    ("bibliography", _F.PROTECT | _F.NONTEXT_MARK | _F.SLOT_AUDIT | _F.SLOT_KEYLIST, _M_K, "bib", None, ""),
    ("bibliographystyle", _F.PROTECT | _F.NONTEXT_MARK, _M_K, "bibstyle", None, ""),
    ("bibitem", _F.PROTECT | _F.NONTEXT_MARK, _sp("om", (_K, _K)), "", None, ""),
    ("index", _F.PROTECT | _F.NONTEXT_MARK | _F.SKIP_MARK_CTX, _sp("m", (_K,)), "", None, ""),
    ("gls Gls", _F.PROTECT | _F.NONTEXT_MARK, _SOOM_K, "gls", None, ""),
    ("doi", _F.PROTECT | _F.NONTEXT_MARK, _M_K, "url", None, ""),
    ("includepdf", _F.PROTECT | _F.NONTEXT_MARK, _SOM_K, "filearg", None, ""),
    ("inputminted", _F.PROTECT | _F.NONTEXT_MARK, _sp("somm", (_S, _S, _K, _K), {2: _ST, 3: _ST}), "import", None, ""),
    ("lstinputlisting", _F.PROTECT | _F.NONTEXT_MARK, _OM_K, "filearg", None, ""),
    ("verbatiminput", _F.PROTECT | _F.NONTEXT_MARK, _M_K, "filearg", None, ""),
    # transparent & head-spec (NO_TEXT_HEAD replaced by absence of TRANSPARENT)
    ("emph textbf textit textsc textsl textsf texttt textrm textmd textup textnormal underline mbox fbox enquote mkbibquote", _F.TRANSPARENT, EMPTY_SPEC, "", None, ""),
    ("hl sout xout uline uwave dashuline dotuline", _F.TRANSPARENT | _F.SOUL, EMPTY_SPEC, "", None, ""),
    ("ul st caps so letterspace markoverwith", _F.SOUL, EMPTY_SPEC, "", None, ""),
    ("noindent textcircled textquote textsubscript textsuperscript", _F.TRANSPARENT | _F.NO_SPEC_TRANS, EMPTY_SPEC, "", None, ""),
    ("textcolor", _F.TRANSPARENT | _F.HEAD_SPEC, _OM_K, "color", None, ""),
    ("colorbox", _F.TRANSPARENT | _F.HEAD_SPEC, _OM_K, "colorbox", None, ""),
    ("fcolorbox", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("omm", (_S, _K, _K), {1: _ST, 2: _ST}), "fcolorbox", None, ""),
    ("foreignquote", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("sm"), "", None, ""),
    ("resizebox", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("smm"), "", None, ""),
    ("scalebox", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("mo"), "", None, ""),
    ("rotatebox", _F.TRANSPARENT | _F.HEAD_SPEC, _OM_S, "", None, ""),
    ("raisebox", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("moo"), "", None, ""),
    ("makebox framebox", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("oo"), "", None, ""),
    ("parbox", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("ooom"), "", None, ""),
    ("savebox", _F.TRANSPARENT | _F.HEAD_SPEC, _sp("moo"), "", None, ""),
    ("sbox", _F.TRANSPARENT | _F.HEAD_SPEC, _M_S, "", None, ""),
    ("footnotemark", _F.HEAD_SPEC, _sp("o", (_K,), {0: _ST}), "footopt", None, ""),
    ("usebox titlelabel", _F.HEAD_SPEC, _M_S, "", None, ""),
    ("titleformat", _F.HEAD_SPEC, _sp("smommmmo"), "", None, ""),
    ("titlespacing", _F.HEAD_SPEC, _sp("smmmmo"), "", None, ""),
    ("titleclass", _F.HEAD_SPEC, _sp("momo"), "", None, ""),
    ("titlecontents", _F.HEAD_SPEC, _sp("smommmmoo"), "", None, ""),
    # boundary
    ("maketitle centering centerline hline newpage clearpage cleardoublepage listoffigures listoftables appendix vfill hfill smallskip medskip bigskip indent newline columnbreak balance onecolumn makeatletter makeatother frontmatter mainmatter backmatter", _F.BOUNDARY, EMPTY_SPEC, "", None, ""),
    ("par", _F.BOUNDARY | _F.PRIMITIVE | _F.EAGER_PRIM, EMPTY_SPEC, "", None, ""),
    ("item toprule midrule bottomrule twocolumn", _F.BOUNDARY, _O_S, "", None, ""),
    ("cline setstretch", _F.BOUNDARY, _M_S, "", None, ""),
    ("cmidrule", _F.BOUNDARY, _sp("od()m"), "", None, ""),
    ("pagebreak linebreak nopagebreak tableofcontents", _F.BOUNDARY | _F.NONTEXT_MARK, _O_S, "", None, ""),
    ("vspace hspace", _F.BOUNDARY | _F.NONTEXT_MARK | _F.MATH, _sp("sm"), "", None, ""),
    ("newcounter", _F.BOUNDARY | _F.NONTEXT_MARK, _sp("mo", (_K, _K), {0: _ST, 1: _ST}), "newcounter", None, ""),
    ("setcounter addtocounter", _F.BOUNDARY | _F.NONTEXT_MARK, _sp("mm", (_K, _S), {0: _ST}), "counter", None, ""),
    ("setlength addtolength", _F.BOUNDARY | _F.NONTEXT_MARK, _NM_S, "", None, ""),
    ("settowidth settoheight settodepth", _F.BOUNDARY, _NM_S, "", None, ""),
    ("newskip newdimen newcount newbox newtoks newmuskip newinsert newlanguage newfam newhelp newread newwrite", _F.BOUNDARY, _N_S, "", None, ""),
    ("pagestyle thispagestyle pagenumbering", _F.BOUNDARY | _F.NONTEXT_MARK, _M_K, "name", None, ""),
    ("documentclass documentstyle usepackage RequirePackage", _F.BOUNDARY | _F.NONTEXT_MARK, _SOM_K, "pkg", None, ""),
    ("newtheorem", _F.BOUNDARY | _F.PRIMITIVE, _sp("smomo", (_S, _K, _S, _S, _S), {1: _ST}), "envdecl", None, ""),
    # inline literals & font switches
    ("LaTeX TeX LaTeXe today textasciitilde textasciicircum textbackslash textdegree dag ddag S P copyright pounds aa AA ae AE oe OE o O l L ss i j negthinspace enskip relax textquoteright active arraybackslash selectfont sfdefault", _F.INLINE_LITERAL, EMPTY_SPEC, "", None, ""),
    ("quad qquad ldots dots dotsb dotsc dotsm dagger ddagger enspace thinspace", _F.INLINE_LITERAL | _F.MATH, EMPTY_SPEC, "", None, ""),
    ("rm bf it sl sf tt sc em cal mit tiny scriptsize footnotesize small normalsize large Large LARGE huge Huge HUGE normalfont bfseries mdseries itshape slshape scshape upshape ttfamily sffamily rmfamily", _F.FONT_SWITCH, EMPTY_SPEC, "", None, ""),
    # def / input / pair / primitives
    ("newcommand renewcommand providecommand def gdef edef xdef NewDocumentCommand RenewDocumentCommand ProvideDocumentCommand DeclareDocumentCommand DeclareMathOperator", _F.DEF | _F.PRIMITIVE, EMPTY_SPEC, "", None, ""),
    ("newenvironment renewenvironment", _F.DEF | _F.PRIMITIVE, _sp("smoomm", (_S, _K, _S, _S, _S, _S), {1: _ST}), "envdecl", None, ""),
    ("input", _F.INPUT | _F.INPUT_SCAN | _F.PRIMITIVE | _F.NONTEXT_MARK | _F.SLOT_AUDIT, _M_K, "input", None, ""),
    ("@input subfile", _F.INPUT | _F.INPUT_SCAN | _F.PRIMITIVE, EMPTY_SPEC, "", None, ""),
    ("include", _F.INPUT | _F.INPUT_SCAN | _F.PRIMITIVE | _F.NONTEXT_MARK | _F.SLOT_AUDIT, _OM_K, "path", None, ""),
    ("InputIfFileExists", _F.INPUT | _F.INPUT_SCAN | _F.PRIMITIVE, _M_K, "filearg", None, ""),
    ("includestandalone", _F.INPUT | _F.INPUT_SCAN | _F.PRIMITIVE, _SOM_K, "filearg", None, ""),
    ("import subimport", _F.INPUT | _F.INPUT_SCAN | _F.PRIMITIVE, _SMM_K, "import", None, ""),
    ("CatchFileBetweenTags", _F.INPUT | _F.PRIMITIVE, EMPTY_SPEC, "", None, ""),
    ("labellist", _F.PAIR_BLOCK, EMPTY_SPEC, "", None, "endlabellist"),
    ("long outer global protected DeclareRobustCommand let newif catcode begingroup endgroup bgroup egroup endinput else or fi iftrue iffalse ifmmode ifnum ifodd ifdim ifcase ifdefined if ifcat ifx ifcsname ifeof ifvoid ifhbox ifvbox ifinner ifhmode ifvmode iffontchar ifincsname ifprimitive ifpdfprimitive ifabsnum ifabsdim ifpdfabsnum ifpdfabsdim lccode makeatletter makeatother endcsname", _F.PRIMITIVE, EMPTY_SPEC, "", None, ""),
    ("expandafter csname noexpand ifundefined @ifundefined @ifxundefined romannumeral", _F.PRIMITIVE | _F.EAGER_PRIM, EMPTY_SPEC, "", None, ""),
    ("uppercase lowercase", _F.PRIMITIVE | _F.EAGER_PRIM | _F.SLOT_PRIM_GAP | _F.SLOT_BROADCAST, EMPTY_SPEC, "primgap", None, ""),
    ("begin end", _F.NONTEXT_MARK, _M_S, "", None, ""),
    ("( ) [ ]", _F.MATH | _F.LITERAL, EMPTY_SPEC, "", None, ""),
    # math commands
    ("ensuremath mathbb mathbf mathcal mathfrak mathit mathop mathrm mathscr mathsf mathtt overbrace underbrace substack bm mathbbm mathbbmtt mathbbmss", _F.MATH, _M_S, "", None, ""),
    ("frac stackrel dfrac tfrac binom dbinom tbinom overset underset", _F.MATH, _MM_S, "", None, ""),
    ("operatorname", _F.MATH, _sp("sm"), "", None, ""),
    ("sqrt xmapsto xleftarrow xrightarrow", _F.MATH, _OM_S, "", None, ""),
    ("argmax argmin softmax softplus", _F.MATH | _F.LITERAL, EMPTY_SPEC, "", None, ""),
    # mark.py extras
    ("glossary", _F.NONTEXT_MARK | _F.SKIP_MARK_CTX, _M_S, "", None, ""),
    ("addvspace hyphenation", _F.NONTEXT_MARK, _M_S, "", None, ""),
    ("intertext shortintertext", _F.SKIP_MARK_CTX, _sp("m", (_T,)), "", None, ""),
    ("pdfbookmark", _F.SKIP_MARK_CTX, _sp("omm", (_S, _T, _K)), "", None, ""),
    ("nolinkurl", _F.NONTEXT_MARK | _F.VERBATIM, _sp("m", (_V,), {0: _ST}), "url", None, ""),
    ("subcaptionbox", _F.MOVING_CTX, _sp("somoom", (_S, _OT, _T, _S, _S, _S)), "", None, ""),
    # slotrev-only & unified slot commands
    ("color pagecolor", _F.NONE, _OM_K, "color", None, ""),
    ("rowcolor cellcolor columncolor", _F.NONE, _sp("omoo", (_S, _K, _S, _S), {1: _ST}), "color", None, ""),
    ("definecolor providecolor xdefinecolor preparecolor", _F.NONE, _sp("ommm", (_S, _K, _K, _K), {1: _ST, 2: _ST, 3: _ST}), "defcolor", None, ""),
    ("colorlet", _F.NONE, _sp("omom", (_S, _K, _S, _K), {1: _ST, 3: _ST}), "colorlet", None, ""),
    ("refstepcounter stepcounter value arabic roman Roman alph Alph fnsymbol usecounter", _F.NONE, _M_K, "counter", None, ""),
    ("counterwithin counterwithout numberwithin numberwithout", _F.NONE, _SMM_K, "counterw", None, ""),
    ("newtoggle providetoggle toggletrue togglefalse", _F.NONE, _M_K, "toggle", None, ""),
    ("iftoggle", _F.NONE, _M_K, "iftoggle", None, ""),
    ("setkeys kvsetkeys", _F.NONE, _SOM_K, "setkeys", None, ""),
    ("hypersetup pgfkeys pgfqkeys psset tikzset forestset tcbset lstset sisetup ctexset xeCJKsetup setlist captionsetup subcaptionsetup geometry newgeometry ExecuteOptions ProcessOptions ProcessOptionsX ExecuteBibliographyOptions DeclareKeys SetKeys", _F.NONE, _OM_K, "kv", None, ""),
    ("keys_set:nn keys_define:nn keys_precompile:nn keys_precompile:nnN", _F.NONE, _MM_K, "expl3kv", None, ""),
    ("infer inferrule", _F.NONE, _sp("so", (_S, _K), {1: _SP}), "inferkv", None, ""),
    ("RequirePackageWithOptions LoadClass LoadClassWithOptions", _F.NONE, _SOM_K, "pkg", None, ""),
    ("PassOptionsToPackage PassOptionsToClass", _F.NONE, _MM_K, "passopt", None, ""),
    ("provideenvironment NewEnviron RenewEnviron DeclareFloatingEnvironment", _F.NONE, _SM_K, "envdecl", None, ""),
    ("newcolumntype", _F.NONE, _sp("moom", (_K, _S, _S, _C), {0: _ST, 3: _SP}), "colspec_nt", None, ""),
    ("newglossaryentry newacronym", _F.NONE, _OM_K, "decl", None, ""),
    ("lstdefinelanguage", _F.NONE, _sp("omomo", (_S, _K, _S, _S, _S), {1: _ST}), "decl", None, ""),
    ("selectlanguage setdefaultlanguage setmainlanguage setotherlanguage setotherlanguages foreignlanguage", _F.NONE, _OM_K, "lang", None, ""),
    ("setmainfont setsansfont setmonofont setmathrm setmathsf setmathtt setboldmathrm setoperatorfont setCJKmainfont setCJKsansfont setCJKmonofont fontspec defaultfontfeatures addfontfeatures addfontfeature", _F.NONE, _sp("om", (_S, _K), {1: _LO}), "font", None, ""),
    ("newfontfamily newfontface", _F.NONE, _sp("nom", (_S, _S, _K), {2: _LO}), "font", None, ""),
    ("usetikzlibrary usepgflibrary usepgfganttlibrary usepgfplotslibrary", _F.NONE, _M_K, "libs", None, ""),
    ("theoremstyle mathversion citestyle usetheme usecolortheme usefonttheme useoutertheme useinnertheme", _F.NONE, _OM_K, "name", None, ""),
    ("IfFileExists ProvidesFile ProvidesPackage ProvidesClass ProvidesExplPackage VerbatimInput includeverbatim includesvg externaldocument tikzsetnextfilename nobibliography", _F.NONE, _SOM_K, "filearg", None, ""),
    ("includeonly", _F.NONTEXT_MARK, _SOM_K, "filearg", None, ""),
    ("includefrom subincludefrom", _F.NONE, _SMM_K, "import", None, ""),
    ("addcontentsline", _F.MOVING_CTX, _sp("mmm", (_K, _K, _T), {0: _ST, 1: _ST}), "tocline", None, ""),
    ("addtocontents", _F.NONE, _sp("mm", (_K, _T), {0: _ST}), "tocline", None, ""),
    ("addbibresource", _F.SLOT_AUDIT | _F.SLOT_KEYLIST, _OM_K, "bib", None, ""),
    ("href", _F.NONE, _sp("omm", (_S, _V, _T), {1: _ST}), "url", None, ""),
    ("orcidlink", _F.NONE, _M_K, "url", None, ""),
    ("hyperref", _F.NONE, _sp("om", (_K, _T), {0: _ST}), "hyperref", None, ""),
    ("ac acs acf acl acp acrfull acrshort acrlong acrshortpl acrlongpl acrfullpl glspl Glspl glslink glsdisp glssee glsadd glsdesc glsxtrshort glsxtrlong glsxtrfull", _F.NONE, _SOOM_K, "gls", None, ""),
    ("mintinline mint", _F.NONE, _SOM_K, "mint", None, ""),
    ("newmintinline newmint", _F.NONE, _sp("omm", (_S, _K, _K), {1: _ST, 2: _ST}), "mint", None, ""),
    ("newfloat", _F.NONE, _sp("mmm", (_K, _K, _K), {0: _ST, 1: _ST, 2: _ST}), "newfloat", None, ""),
    ("multicolumn", _F.NONE, _sp("mmm", (_S, _C, _T), {1: _SP}), "colspec_mc", None, ""),
    ("vbox vtop vadjust insert noalign leaders cleaders xleaders marks mark message errmessage write special output everypar everymath everydisplay everyhbox everyvbox everyjob everycr everyeof toks", _F.SLOT_PRIM_GAP | _F.SLOT_BROADCAST, EMPTY_SPEC, "primgap", None, ""),
    ("hbox", _F.TRANSPARENT | _F.BOX_TAIL | _F.SLOT_PRIM_GAP | _F.SLOT_BROADCAST, EMPTY_SPEC, "primgap", None, ""),
    ("vbox vtop vcenter", _F.BOX_TAIL, EMPTY_SPEC, "", None, ""),
    ("newtcblisting renewtcblisting providetcblisting newtcolorbox renewtcolorbox providetcolorbox newtcbox renewtcbox providetcbox NewTCBListing RenewTCBListing ProvideTCBListing DeclareTCBListing NewTColorBox RenewTColorBox ProvideTColorBox DeclareTColorBox NewTCBox RenewTCBox ProvideTCBox DeclareTCBox", _F.SLOT_TCB_DEF, EMPTY_SPEC, "tcbopt", None, ""),
    ("pgfplotstableread pgfplotstablecreate pgfplotstabletypeset pgfplotstablecopy pgfplotstabletranspose pgfplotstablevertcat pgfplotstablesave pgfplotstableset pgfplotsinvokeforeach", _F.NONE, _sp("om", (_S, _K), {1: _SP}), "pgtable", None, ""),
    ("addplot", _F.SLOT_ADDPLOT, EMPTY_SPEC, "pgtable", None, ""),
    # exp4 top genuine unknown commands (no BOUNDARY so unknown-cs fallback preserves args)
    ("SetMathAlphabet", _F.NONE, _sp("mmmmmm"), "", None, ""),
    ("AddToHook", _F.NONE, _sp("mom"), "", None, ""),
    ("DeclareUnicodeCharacter fontsize", _F.NONE, _MM_S, "", None, ""),
    ("DeclareMicrotypeSet", _F.NONE, _sp("omm"), "", None, ""),
    ("UseMicrotypeSet", _F.NONE, _OM_S, "", None, ""),
    ("typeout", _F.NONE, _M_S, "", None, ""),
)

_TAIL_GROUPS: tuple[tuple[str, str], ...] = (
    ("vskip hskip", "dimen"),
    ("mskip vglue hglue spaceskip xspaceskip leftskip rightskip topskip lineskip lineskiplimit baselineskip parskip parfillskip smallskipamount medskipamount bigskipamount jot abovedisplayskip belowdisplayskip abovedisplayshortskip belowdisplayshortskip itemsep labelsep labelwidth labelindent tabcolsep arraycolsep textfloatsep floatsep intextsep dblfloatsep dbltextfloatsep topsep partopsep parsep columnsep kern mkern parindent hangindent hsize vsize textwidth textheight linewidth columnwidth mathsurround emergencystretch moveleft moveright raise lower oddsidemargin evensidemargin topmargin headheight headsep footskip marginparwidth marginparsep paperwidth paperheight prevdepth pagegoal hoffset voffset", "dimen"),
    ("hangafter looseness tolerance pretolerance hbadness vbadness badness mag spacefactor interdisplaylinepenalty interlinepenalty interlinepenalties widowpenalty widowpenalties clubpenalty clubpenalties displaywidowpenalty displaywidowpenalties predisplaypenalty postdisplaypenalty interfootnotelinepenalty brokenpenalty hyphenpenalty exhyphenpenalty binoppenalty relpenalty linepenalty adjdemerits doublehyphendemerits finalhyphendemerits floatingpenalty outputpenalty insertpenalties maxdeadcycles day month year time tracingmacros tracingonline tracingoutput tracingstats tracingcommands tracinglostchars tracingparagraphs tracingpages showboxbreadth showboxdepth errorcontextlines pausing holdinginserts globaldefs escapechar endlinechar newlinechar uchyph lefthyphenmin righthyphenmin delimiterfactor defaulthyphenchar defaultskewchar", "count"),
    ("advance multiply divide setbox count dimen skip muskip toks chardef mathchardef countdef dimendef skipdef muskipdef toksdef skewchar hyphenchar fontdimen", "arith"),
    ("hrule vrule", "rule"),
    ("font", "font"),
)

_DISP_BASES = (
    "equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray",
    "subequations", "IEEEeqnarray", "dmath", "empheq", "displaymath", "equationarray", "xxalignat",
)
_INNER_BASES = ("equation", "displaymath", "align", "gather", "flalign", "alignat", "multline", "eqnarray")
_COLSPEC_OM = (
    "tabular", "array", "smalldeluxetable", "sidewaysdeluxetable", "supertabular", "mpsupertabular",
    "longtable", "tabu", "longtabu", "tblr", "longtblr", "talltblr", "booktabs", "longtabs",
    "talltabs", "NiceTabular", "NiceArray", "pNiceArray", "bNiceArray", "BNiceArray", "vNiceArray", "VNiceArray",
)
_COLSPEC_MOM = ("tabular*", "tabularx", "tabulary", "xltabular", "array*", "NiceTabularX", "NiceTabular*")
_TCB_BASES = (
    "tcolorbox", "tcblisting", "tcbox", "tcbposter", "tcbraster",
    "tcboxedraster", "tcbitemize", "tcbverbatimwrite", "tcboxed",
)
# fmt: on


def _build_builtin_cmds() -> dict[str, CmdEntry]:
    out: dict[str, CmdEntry] = {}
    for names, flags, spec, slot, cidx, pair in _CMD_ROWS:
        _merge_cmd(out, names, flags, spec, slot=slot, cidx=cidx, pair=pair)
    _merge_cmd(out, "vskip hskip", _F.BOUNDARY, tail="dimen")
    for names, kind in _TAIL_GROUPS:
        _merge_cmd(out, names, _F.NONE, tail=kind)
    return out


def _build_builtin_envs() -> dict[str, EnvEntry]:  # noqa: PLR0915 -- 集中声明式环境表
    out: dict[str, EnvEntry] = {}
    disp = {n for b in _DISP_BASES for n in (b, b + "*")}
    inner = {
        n for b in _INNER_BASES for n in ((b,) if b == "displaymath" else (b, b + "*"))
    }
    _merge_env(out, _CORE_MATH_ENVS, _E.MATH)
    _merge_env(out, disp, _E.MATH | _E.DISPLAY_MATH)
    _merge_env(out, inner, _E.INNER_DMATH_MARK)
    _merge_env(out, VERBATIM_ENVS | DEAD_ENVS, _E.OPAQUE_BODY | _E.VERB_BODY)
    _merge_env(
        out,
        "figure figure* table table* tabular tabular* tabularx tabulary longtable longtblr talltblr sidewaystable wraptable wrapfigure algorithm algorithm2e algorithmic algorithmicx tikzpicture pgfpicture picture pspicture epic eepic labellist forest",
        _E.PROTECTED,
    )
    _merge_env(
        out,
        "minipage parbox tabular tabularx tabulary array list thebibliography subfigure wrapfigure wraptable",
        _E.MANDATORY_ARG,
    )
    arg_tr = (
        "itemize",
        "enumerate",
        "description",
        "center",
        "flushleft",
        "flushright",
        "quote",
        "quotation",
        "verse",
        "abstract",
        "minipage",
        "list",
        "trivlist",
        "sloppypar",
        "document",
    )
    _merge_env(
        out,
        {n for b in arg_tr for n in (b, b + "*")},
        _E.ARG_TRANSPARENT | _E.TEXT_BODY,
    )
    _merge_env(
        out,
        "tabular tabular* tabularx tabulary tabu longtabu tblr longtblr talltblr longtable xltabular deluxetable planotable tabbing supertabular xtabular ltablex NiceTabular NiceTabularX NiceArray sidewaystable ctable array array* matrix matrix* pmatrix pmatrix* bmatrix bmatrix* vmatrix vmatrix* smallmatrix smallmatrix* cases cases* dcases dcases* rcases rcases* drcases drcases* blockarray aligned aligned* alignedat alignedat* gathered gathered* split split* flalign flalign* alignat alignat* IEEEeqnarray IEEEeqnarray* dmath dmath*",
        _E.ALIGN,
    )
    _merge_env(
        out,
        "figure figure* table table* algorithm algocf listing sidewaysfigure sidewaystable",
        _E.FLOAT_P,
    )
    _merge_env(
        out, "wrapfigure wrapfigure* wraptable wraptable* wrapfloat", _E.WRAP_FLOAT
    )
    # colspec & colspec_holder (exact CTAN signatures preserved)
    om_cs = _sp("om", (_S, _C), {1: _SP})
    om_o_cs = _sp("om!o", (_S, _C, _S), {1: _SP})
    mom_cs = _sp("mom", (_S, _S, _C), {2: _SP})
    nice_set = {
        "NiceTabular",
        "NiceArray",
        "pNiceArray",
        "bNiceArray",
        "BNiceArray",
        "vNiceArray",
        "VNiceArray",
    }
    mom_set = set(_COLSPEC_MOM)
    for base in _COLSPEC_OM:
        sp = om_o_cs if base in nice_set else om_cs
        for name in (base, base + "*"):
            if name in mom_set:
                continue
            if name == "supertabular*":
                _merge_env(
                    out,
                    name,
                    _E.COLSPEC | _E.COLSPEC_HOLDER,
                    _sp("mm", (_S, _C), {1: _SP}),
                    slot="colspec",
                )
            elif name == "mpsupertabular*":
                _merge_env(
                    out,
                    name,
                    _E.COLSPEC | _E.COLSPEC_HOLDER,
                    _sp("omm", (_S, _S, _C), {2: _SP}),
                    slot="colspec",
                )
            else:
                _merge_env(
                    out, name, _E.COLSPEC | _E.COLSPEC_HOLDER, sp, slot="colspec"
                )
    _merge_env(
        out,
        "xtabular",
        _E.COLSPEC | _E.COLSPEC_HOLDER,
        _sp("mm", (_S, _C), {1: _SP}),
        slot="colspec",
    )
    for name in ("deluxetable", "deluxetable*"):
        _merge_env(
            out,
            name,
            _E.COLSPEC | _E.COLSPEC_HOLDER,
            _sp("mo", (_C, _S), {0: _SP}),
            slot="colspec",
        )
    for name in _COLSPEC_MOM:
        _merge_env(out, name, _E.COLSPEC | _E.COLSPEC_HOLDER, mom_cs, slot="colspec")
    # tcolorbox & restatable
    _merge_env(
        out,
        {n for b in _TCB_BASES for n in (b, b + "*")},
        _E.TCB_OPT | _E.TEXT_BODY,
        _sp("o", (_K,), {0: _KV}),
        slot="tcbopt",
    )
    _merge_env(
        out,
        "restatable restatable*",
        _E.SLOT_AUDIT | _E.TEXT_BODY,
        _sp("omm", (_K, _K, _K), {1: _ST, 2: _ST}),
        slot="restatable",
    )
    # exact specs for builtin envs
    _merge_env(
        out,
        "figure figure* table table* itemize enumerate description trivlist lstlisting tikzpicture",
        _E.NONE,
        _O_S,
    )
    _merge_env(out, "listing", _E.NONE, _OM_S)
    _merge_env(out, "filecontents filecontents*", _E.NONE, _OM_S)
    _merge_env(out, "minipage subfigure", _E.NONE, _sp("ooom"))
    _merge_env(out, "list ltablex", _E.NONE, _MM_S)
    _merge_env(out, "thebibliography planotable", _E.NONE, _M_S)
    _merge_env(out, "picture", _E.NONE, _sp("r()d()"))
    _merge_env(out, "minted", _E.NONE, _sp("om", (_S, _K)))
    _merge_env(
        out, "Bmatrix* bmatrix* matrix* pmatrix* smallmatrix* vmatrix*", _E.MATH, _O_S
    )
    _merge_env(out, "dcases drcases rcases dcases* drcases* rcases*", _E.MATH)
    _merge_env(
        out,
        "NiceArray NiceArray* pNiceArray pNiceArray* bNiceArray bNiceArray* BNiceArray BNiceArray* vNiceArray vNiceArray* VNiceArray VNiceArray*",
        _E.MATH,
    )
    _merge_env(out, "NiceTabular NiceTabular*", _E.TEXT_BODY)
    _merge_env(out, "tabbing", _E.TEXT_BODY)
    # exp4 top genuine unknown envs
    _merge_env(out, "assumption observation fact tablenotes", _E.TEXT_BODY, _O_S)
    _merge_env(out, "adjustbox", _E.TEXT_BODY, _M_S)
    _merge_env(out, "CJK CJK*", _E.TEXT_BODY, _MM_S)
    _merge_env(
        out,
        "IEEEkeywords appendices samepage acknowledgements ack appendix widetext strip",
        _E.TEXT_BODY,
    )
    _merge_env(out, "threeparttable", _E.NONE)
    _merge_env(out, "CCSXML", _E.OPAQUE_BODY | _E.VERB_BODY)
    _merge_env(out, "multlined", _E.MATH, _O_S)
    return out


BUILTIN_CMDS: dict[str, CmdEntry] = _build_builtin_cmds()
BUILTIN_ENVS: dict[str, EnvEntry] = _build_builtin_envs()
