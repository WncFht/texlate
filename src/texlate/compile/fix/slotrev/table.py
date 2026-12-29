r"""扩展机位表 ``_SLOTREV_EXTRA_RXS``（src/zh 双侧命中数不等时整 kind 跳过）。"""

from __future__ import annotations

import re

from texlate.compile.fix.slotrev.lex import (
    _ARG,
    _ARGB,
    _ARGNL,
    _BGM,
    _COLSPEC_ENVS,
    _GAP,
    _OPT,
    _OPTB,
    _OPTC,
)
from texlate.core.texscan import CMD_BOUNDARY

__all__ = [
    "CMD_BOUNDARY",
    "_SLOTREV_EXTRA_RXS",
]

_SLOTREV_EXTRA_RXS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # \begin{env}[opt]{mand}×≤4，参内允许单换行
    (
        "envarg",
        re.compile(
            r"\\begin\s*\{[^{}\n]*\}"
            + _GAP
            + r"(?:(?:"
            + _OPTC
            + _GAP
            + r")?"
            + _ARGNL
            + r"(?:"
            + _GAP
            + _ARGNL
            + r")?"
            + r"(?:"
            + _GAP
            + _ARGNL
            + r")?"
            + r"(?:"
            + _GAP
            + _ARGNL
            + r")?"
            + r"|"
            + _OPTC
            + r")"
        ),
    ),
    (
        "color",
        re.compile(
            r"\\(?:color|textcolor|pagecolor|rowcolor)"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "colorbox",
        re.compile(r"\\colorbox" + CMD_BOUNDARY + r"\s*(?:" + _OPT + r"\s*)?" + _ARG),
    ),
    (
        "fcolorbox",
        re.compile(
            r"\\fcolorbox"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "defcolor",
        re.compile(
            r"\\(?:definecolor|providecolor|xdefinecolor|preparecolor)"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
            + r"\s*"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "colorlet",
        re.compile(
            r"\\colorlet"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "counter",
        re.compile(
            r"\\(?:setcounter|addtocounter|refstepcounter|stepcounter|value|"
            r"arabic|roman|Roman|alph|Alph|fnsymbol|usecounter)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "newcounter",
        re.compile(
            r"\\newcounter" + CMD_BOUNDARY + r"\s*" + _ARG + r"(?:\s*" + _OPTC + r")?"
        ),
    ),
    (
        "counterw",
        re.compile(
            r"\\(?:counterwithin|counterwithout|numberwithin|numberwithout)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "toggle",
        re.compile(
            r"\\(?:newtoggle|providetoggle|toggletrue|togglefalse)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "iftoggle",
        re.compile(r"\\iftoggle" + CMD_BOUNDARY + r"\s*" + _ARG),
    ),
    (
        "setkeys",
        re.compile(
            r"\\(?:setkeys|kvsetkeys)"
            + CMD_BOUNDARY
            + r"\*?\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "kv",
        re.compile(
            r"\\(?:hypersetup|pgfkeys|pgfqkeys|psset|tikzset|forestset|"
            r"tcbset|lstset|sisetup|ctexset|xeCJKsetup|setlist|"
            r"captionsetup|subcaptionsetup|geometry|newgeometry|"
            r"ExecuteOptions|ProcessOptions|ProcessOptionsX|"
            r"ExecuteBibliographyOptions|DeclareKeys|SetKeys)"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPTC
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "expl3kv",
        re.compile(
            r"\\(?:keys_set:nn|keys_define:nn|keys_precompile:nnN?)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    # 独立于 kv 表：premise/conclusion 含多层花括号与换行
    (
        "inferkv",
        re.compile(r"\\infer(?:rule)?" + CMD_BOUNDARY + r"\*?\s*" + _OPTC),
    ),
    (
        "footopt",
        re.compile(
            r"\\(?:footnote|footnotemark|footnotetext)" + CMD_BOUNDARY + r"\s*" + _OPTC
        ),
    ),
    (
        "pkg",
        re.compile(
            r"\\(?:usepackage|RequirePackage|RequirePackageWithOptions|"
            r"documentclass|documentstyle|LoadClass|LoadClassWithOptions)"
            + CMD_BOUNDARY
            + r"\*?\s*(?:"
            + _OPTC
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "passopt",
        re.compile(
            r"\\PassOptionsTo(?:Package|Class)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "envdecl",
        re.compile(
            r"\\(?:newenvironment|renewenvironment|provideenvironment|"
            r"newtheorem|newcolumntype|NewEnviron|RenewEnviron|"
            r"DeclareFloatingEnvironment)" + CMD_BOUNDARY + r"\*?\s*" + _ARG
        ),
    ),
    (
        "decl",
        re.compile(
            r"\\(?:newglossaryentry|newacronym|lstdefinelanguage)"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "lang",
        re.compile(
            r"\\(?:selectlanguage|setdefaultlanguage|setmainlanguage|"
            r"setotherlanguage|setotherlanguages|foreignlanguage)"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPTC
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "font",
        re.compile(
            r"\\(?:setmainfont|setsansfont|setmonofont|setmathrm|"
            r"setmathsf|setmathtt|setboldmathrm|setoperatorfont|"
            r"setCJKmainfont|setCJKsansfont|setCJKmonofont|fontspec|"
            r"newfontfamily|newfontface|defaultfontfeatures|"
            r"addfontfeatures|addfontfeature)"
            + CMD_BOUNDARY
            + r"\s*(?:\\[a-zA-Z@]+\s*)?(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "bibstyle",
        re.compile(r"\\bibliographystyle" + CMD_BOUNDARY + r"\s*" + _ARG),
    ),
    (
        "libs",
        re.compile(
            r"\\use(?:tikzlibrary|pgflibrary|pgfganttlibrary|pgfplotslibrary)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "name",
        re.compile(
            r"\\(?:pagenumbering|pagestyle|thispagestyle|theoremstyle|"
            r"mathversion|citestyle|usetheme|usecolortheme|usefonttheme|"
            r"useoutertheme|useinnertheme)"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "filearg",
        re.compile(
            r"\\(?:InputIfFileExists|IfFileExists|ProvidesFile|"
            r"ProvidesPackage|ProvidesClass|ProvidesExplPackage|"
            r"lstinputlisting|verbatiminput|VerbatimInput|includeverbatim|"
            r"includepdf|includesvg|includeonly|includestandalone|"
            r"externaldocument|tikzsetnextfilename|nobibliography)"
            + CMD_BOUNDARY
            + r"\*?\s*"
            + _ARG
        ),
    ),
    (
        "import",
        re.compile(
            r"\\(?:import|subimport|includefrom|subincludefrom|inputminted)"
            + CMD_BOUNDARY
            + r"\*?\s*"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "tocline",
        re.compile(
            r"\\(?:addcontentsline|addtocontents)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "url",
        re.compile(
            r"\\(?:url|href|nolinkurl|email|doi|orcidlink)"
            + CMD_BOUNDARY
            + r"\s*"
            + _ARG
        ),
    ),
    (
        "hyperref",
        re.compile(r"\\hyperref" + CMD_BOUNDARY + r"\s*" + _OPTC),
    ),
    (
        "refx",
        re.compile(
            r"\\(?:cref|Cref|crefrange|Crefrange|cpageref|vref|vpageref|"
            r"nameref|refeq|subref|itemref|footref|thmref)"
            + CMD_BOUNDARY
            + r"\*?\s*(?:"
            + _OPT
            + r"\s*)*"
            + _ARG
        ),
    ),
    (
        "gls",
        re.compile(
            r"\\(?:ac|acs|acf|acl|acp|acrfull|acrshort|acrlong|acrshortpl|"
            r"acrlongpl|acrfullpl|gls|glspl|Gls|Glspl|glslink|glsdisp|"
            r"glssee|glsadd|glsdesc|glsxtrshort|glsxtrlong|glsxtrfull)"
            + CMD_BOUNDARY
            + r"\*?\s*(?:"
            + _OPT
            + r"\s*)*"
            + _ARG
        ),
    ),
    (
        "mint",
        re.compile(
            r"\\(?:mintinline|mint|newmintinline|newmint)"
            + CMD_BOUNDARY
            + r"\*?\s*(?:"
            + _OPT
            + r"\s*)?"
            + _ARG
        ),
    ),
    (
        "newfloat",
        re.compile(
            r"\\newfloat" + CMD_BOUNDARY + r"\s*" + _ARG + r"\s*" + _ARG + r"\s*" + _ARG
        ),
    ),
    # 不含 NiceMatrix（无显式列 spec 必选参）
    (
        "colspec",
        re.compile(
            r"\\begin\s*\{(?:"
            + "|".join(_COLSPEC_ENVS)
            + r")\*?\}"
            + _GAP
            + r"(?:"
            + _OPT
            + _GAP
            + r")?"
            + _ARGB
        ),
    ),
    (
        "colspec",
        re.compile(
            r"\\begin\s*\{(?:tabularx|tabulary|xltabular|tabular\*|array\*|"
            r"NiceTabularX|NiceTabular\*)\}"
            + _GAP
            + r"(?:"
            + _OPT
            + _GAP
            + r")?"
            + _ARG
            + _GAP
            + r"(?:"
            + _OPT
            + _GAP
            + r")?"
            + _ARGB
        ),
    ),
    (
        "colspec_mc",
        re.compile(r"\\multicolumn\*?" + CMD_BOUNDARY + r"\s*" + _ARG + r"\s*" + _ARGB),
    ),
    (
        "colspec_nt",
        re.compile(
            r"\\newcolumntype\*?"
            + CMD_BOUNDARY
            + r"\s*"
            + r"\{[^{}\n]*\}\s*(?:\[[^\]\n]*\]\s*)?"
            + _ARGB
        ),
    ),
    # 原语 cs 与 '{' 之间的 keyword/dimen 机位（如 \hbox to .55em{）
    (
        "primgap",
        re.compile(
            r"\\(?:hbox|vbox|vtop|vadjust|insert|noalign|leaders|cleaders|"
            r"xleaders|marks|mark|uppercase|lowercase|message|errmessage|"
            r"write|special|output|everypar|everymath|everydisplay|"
            r"everyhbox|everyvbox|everyjob|everycr|everyeof|toks)"
            + CMD_BOUNDARY
            + r"\s*([^{}\n]*?)\{"
        ),
    ),
    (
        "tcbopt",
        re.compile(
            r"\\begin\s*\{(?:tcolorbox|tcblisting|tcbox|tcbposter|tcbraster|"
            r"tcboxedraster|tcbitemize|tcbverbatimwrite|tcboxed)\*?\}"
            + _GAP
            + r"(?:"
            + _ARGB
            + r"|"
            + _OPTB
            + r")"
        ),
    ),
    (
        "tcbopt",
        re.compile(
            r"\\(?:(?:new|renew|provide)(?:tcblisting|tcolorbox|tcbox)|"
            r"(?:New|Renew|Provide|Declare)(?:TCBListing|TColorBox|TCBox))"
            + CMD_BOUNDARY
            + r"\s*(?:\[[^\]\n]*\]\s*)?"
            + r"\{[^{}\n]*\}"
            + r"(?:\s*(?:\[[^\]\n]*\]|"
            + _BGM
            + r"))*"
            + r"\s*"
            + _ARGB
        ),
    ),
    (
        "pgtable",
        re.compile(
            r"\\(?:pgfplotstableread|pgfplotstablecreate|"
            r"pgfplotstabletypeset|pgfplotstablecopy|"
            r"pgfplotstabletranspose|pgfplotstablevertcat|"
            r"pgfplotstablesave|pgfplotstableset|"
            r"pgfplotsinvokeforeach)"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPTB
            + r"\s*)?"
            + _ARGB
        ),
    ),
    (
        "pgtable",
        re.compile(
            r"\\addplot3?\+?"
            + CMD_BOUNDARY
            + r"\s*(?:"
            + _OPTB
            + r"\s*)?"
            + r"(?:(?:table|file|coordinates|expression|function|"
            r"gnuplot|shell|graphics)\s*(?:" + _OPTB + r"\s*)?)?" + _ARGB
        ),
    ),
)
