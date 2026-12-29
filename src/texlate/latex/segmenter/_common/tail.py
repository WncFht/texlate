r"""``latex.segmenter._common.tail``: 非文本尾参正则扫。"""

from __future__ import annotations

import re

from texlate.latex.tables import (
    BOUNDARY_NAMES,
    BOX_TAIL_NAMES,
    CHUNK_ARG_NAMES,
    CITE_NAMES,
    DEF_NAMES,
    FONT_SWITCHES,
    INLINE_LITERAL_CMDS,
    INPUT_CMDS,
    PAIR_BLOCK_ALL,
    PROTECT_BLOCK_NAMES,
    PROTECT_NAMES,
    REF_NAMES,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
)

# TeX 单位扫描为定长匹配，UNIT 后不做词界前瞻（如 10ptReceived → 10pt + Received）
_DIMEN_NUM = r"(?:\d+[.,]\d*|[.,]\d+|\d+|\.)"
_DIMEN_UNIT = (
    r"(?:true[ \t]*)?"
    r"(?:filll|fill|fil|pt|pc|in|bp|cm|mm|dd|cc|sp|em|ex|mu|zw|zh|px|Q|H)"
)
# 原子组避免连续注释横幅下 ReDoS 回溯；不跨空行段界
_WS_NOPAR = r"(?>[^\S\n]|%[^\n]*|\n(?![ \t\n]*\n))"
_OPERAND_SCAN_STOP = frozenset(
    INPUT_CMDS
    | DEF_NAMES
    | BOUNDARY_NAMES
    | PROTECT_NAMES
    | CITE_NAMES
    | REF_NAMES
    | CHUNK_ARG_NAMES
    | PROTECT_BLOCK_NAMES
    | TRANSPARENT_NAMES
    | PAIR_BLOCK_ALL
    | INLINE_LITERAL_CMDS
    | FONT_SWITCHES
    | BOX_TAIL_NAMES
    | set(TRANSPARENT_HEAD_SPEC)
    | {
        "endinput",
        # 赋值运算符头——``=``/``by`` 前件永不作操作数值
        "advance",
        "multiply",
        "divide",
        "setbox",
        "chardef",
        "mathchardef",
        "countdef",
        "dimendef",
        "skipdef",
        "muskipdef",
        "toksdef",
        "let",
        "futurelet",
        "afterassignment",
        "aftergroup",
        "expandafter",
        "noexpand",
        "global",
        "long",
        "outer",
        "protected",
        "newif",
        # 胶/kern/位移命令——尾参自带 dimen 扫，吃进反断链漏单位
        "kern",
        "mkern",
        "mskip",
        "vglue",
        "hglue",
        "hfil",
        "vfil",
        "hss",
        "vss",
        "hfilneg",
        "filneg",
        "moveleft",
        "moveright",
        "raise",
        "lower",
        "unskip",
        "unpenalty",
        "unkern",
        "removelastskip",
        # 罚分/断行命令
        "penalty",
        "break",
        "nobreak",
        "allowbreak",
        "eject",
        "supereject",
        "goodbreak",
        "smallbreak",
        "medbreak",
        "bigbreak",
        "filbreak",
        # 规则/leaders
        "hrule",
        "vrule",
        "leaders",
        "cleaders",
        "xleaders",
        # 对齐
        "halign",
        "valign",
        "ialign",
        "cr",
        "crcr",
        "omit",
        "span",
        "hidewidth",
        "noalign",
        "multispan",
        # 插入/调整/输出
        "insert",
        "vadjust",
        "topinsert",
        "midinsert",
        "pageinsert",
        "endinsert",
        "shipout",
        "dump",
        "bye",
        # I/O 与日志/标记载荷——``{..}``/``=file`` 机器参非排版文
        "openin",
        "openout",
        "closein",
        "closeout",
        "read",
        "readline",
        "write",
        "immediate",
        "message",
        "errmessage",
        "wlog",
        "typeout",
        "special",
        "mark",
        "marks",
        "topmark",
        "firstmark",
        "botmark",
        "splitfirstmark",
        "splitbotmark",
        "show",
        "showthe",
        "showbox",
        "showlists",
        "showgroups",
        "showifs",
        "showtokens",
        "meaning",
        "string",
        "jobname",
        "fontname",
        # pdfTeX/LuaTeX 参数原语（``\pdfoutput``/``\pdfpagewidth`` 等
        # 内部量不在列——仍是合法操作数）
        "pdfliteral",
        "pdfobj",
        "pdfdest",
        "pdfannot",
        "pdfoutline",
        "pdfxform",
        "pdfsavepos",
        "savepos",
        "pdfcolorstack",
        "pdfstartlink",
        "pdfendlink",
        "pdfthread",
        "pdfaction",
        "pdffontattr",
        "pdfform",
        "pdfrefxform",
        "pdfximage",
        "pdfrefximage",
        "pdfincludechars",
        "pdfglyphtounicode",
        "pdfprimitive",
        "pdfextension",
        "pdfnames",
        "pdfcatalog",
        "pdftrailer",
        "pdfinfo",
        "pdfescapestring",
        "pdfmatch",
        "directlua",
        "latelua",
        "luaescapestring",
        # 展开/大小写/串化产生子——产物非数即终止
        "unexpanded",
        "detokenize",
        "scantokens",
        "expanded",
        "uppercase",
        "lowercase",
        "csname",
        "endcsname",
        "magstep",
        "magstephalf",
        # 结构/段落/条件关键子（``\if*`` 全族由前瞻模式盖）
        "par",
        "indent",
        "noindent",
        "leavevmode",
        "end",
        "begin",
        "item",
        "else",
        "or",
        "fi",
        "begingroup",
        "endgroup",
        "bgroup",
        "egroup",
        "discretionary",
        "hyphenation",
        "patterns",
        "noboundary",
        "verb",
        "lstinline",
        # 数学结构子/定界/分式/字母命令
        "eqno",
        "leqno",
        "over",
        "atop",
        "above",
        "overwithdelims",
        "atopwithdelims",
        "abovewithdelims",
        "choose",
        "mathchoice",
        "mathpalette",
        "mathop",
        "mathrel",
        "mathbin",
        "mathord",
        "mathopen",
        "mathclose",
        "mathpunct",
        "mathinner",
        "limits",
        "nolimits",
        "displaylimits",
        "displaystyle",
        "textstyle",
        "scriptstyle",
        "scriptscriptstyle",
        "nonscript",
        "phantom",
        "hphantom",
        "vphantom",
        "smash",
        "sqrt",
        "root",
        "matrix",
        "pmatrix",
        "bordermatrix",
        "cases",
        "eqalign",
        "eqalignno",
        "leqalignno",
        "displaylines",
        "left",
        "right",
        "middle",
        "big",
        "Big",
        "bigg",
        "Bigg",
        "bigl",
        "bigr",
        "Bigl",
        "Bigr",
        "bigm",
        "Bigm",
        "biggl",
        "biggr",
        "Biggl",
        "Biggr",
        "frac",
        "dfrac",
        "tfrac",
        "binom",
        "dbinom",
        "tbinom",
        "cfrac",
        "overline",
        "overbrace",
        "underbrace",
        "overset",
        "underset",
        "stackrel",
        "mathrm",
        "mathbf",
        "mathit",
        "mathsf",
        "mathtt",
        "mathcal",
        "mathbb",
        "mathfrak",
        "mathscr",
        "mathnormal",
        "boldsymbol",
        "bm",
        "pmb",
        "text",
        "intertext",
        "operatorname",
        # 字符/符号与盒命令（盒引用 ``\box``/``\copy``/``\lastbox``/
        # ``\vsplit`` 是 ``\setbox`` 合法 rval 不排）
        "char",
        "mathchar",
        "accent",
        "symbol",
        "unhbox",
        "unvbox",
        "unhcopy",
        "unvcopy",
        "rlap",
        "llap",
        "line",
        "rule",
        # LaTeX 内核声明/NFSS/计数器产生子/杂项命令
        "newlength",
        "newfont",
        "DeclareRobustCommand",
        "DeclareTextCommand",
        "DeclareTextSymbol",
        "DeclareTextAccent",
        "DeclareMathSymbol",
        "DeclareMathDelimiter",
        "DeclareOption",
        "ProcessOptions",
        "LoadClass",
        "PassOptionsToPackage",
        "ProvidesPackage",
        "ProvidesFile",
        "ProvidesClass",
        "NeedsTeXFormat",
        "CheckCommand",
        "IfFileExists",
        "AtBeginDocument",
        "AtEndDocument",
        "AtEndOfPackage",
        "selectfont",
        "fontencoding",
        "fontfamily",
        "fontseries",
        "fontshape",
        "fontsize",
        "usefont",
        "definecolor",
        "color",
        "pagecolor",
        "fcolorbox",
        "epsfig",
        "psfig",
        "multicolumn",
        "multirow",
        "sloppy",
        "fussy",
        "raggedright",
        "raggedleft",
        "raggedbottom",
        "flushbottom",
        "enlargethispage",
        "addpenalty",
        "addvspace",
        "protect",
        "value",
        "arabic",
        "roman",
        "Roman",
        "alph",
        "Alph",
        "fnsymbol",
        "thepage",
        "baselinestretch",
        "arraystretch",
        "textfraction",
        "topfraction",
        "bottomfraction",
        "floatpagefraction",
        "dbltopfraction",
        "dblfloatpagefraction",
    }
)
_OPERAND_CS = (
    r"\\(?!(?:"
    + "|".join(sorted(_OPERAND_SCAN_STOP, key=len, reverse=True))
    + r"|if[a-zA-Z@]*)"
    + r"(?![a-zA-Z@]))[a-zA-Z@]+(?![a-zA-Z@])"
)
_OPERAND_FACTOR = r"(?:" + _OPERAND_CS + "|" + _DIMEN_NUM + r")"
_OPERAND_BASE = (
    _DIMEN_NUM
    + r"[ \t]*"
    + _DIMEN_UNIT
    + r"|'[0-7]+|\"[0-9A-Fa-f]+|"
    + _OPERAND_CS
    + r"|"
    + _DIMEN_NUM
)
_TAIL_OPERAND = (
    r"(?:"
    + _WS_NOPAR
    + r")*[+-]?(?:"
    + _WS_NOPAR
    + r")*(?:"
    + _OPERAND_FACTOR
    + r")*(?:"
    + _OPERAND_BASE
    + r")"
)
_TAIL_RELAX = r"(?:(?:" + _WS_NOPAR + r")*\\relax(?![a-zA-Z@]))?"
_TAIL_RX = {
    "dimen": re.compile(
        r"(?:"
        + _WS_NOPAR
        + r")*=?"
        + _TAIL_OPERAND
        + r"(?:(?:"
        + _WS_NOPAR
        + r")*(?:plus|minus)(?![a-zA-Z])"
        + _TAIL_OPERAND
        + r")*"
        + _TAIL_RELAX
    ),
    "count": re.compile(r"(?:" + _WS_NOPAR + r")*=?" + _TAIL_OPERAND + _TAIL_RELAX),
    "rule": re.compile(
        r"(?:(?:"
        + _WS_NOPAR
        + r")*(?:width|height|depth)(?![a-zA-Z])(?:"
        + _WS_NOPAR
        + r")*=?"
        + _TAIL_OPERAND
        + r")+"
        + _TAIL_RELAX
    ),
    "font": re.compile(
        r"(?:" + _WS_NOPAR + r")*\\[a-zA-Z@]+[ \t]*=?[ \t]*[A-Za-z0-9._/-]+"
        r"(?:[ \t]+at(?![a-zA-Z])[ \t]*"
        + _TAIL_OPERAND
        + r"|[ \t]+scaled(?![a-zA-Z])[ \t]*[+-]?"
        + _DIMEN_NUM
        + r")?"
        + _TAIL_RELAX
    ),
    "assign": re.compile(r"(?:" + _WS_NOPAR + r")*=" + _TAIL_OPERAND + _TAIL_RELAX),
    "arith": re.compile(
        r"(?:"
        + _WS_NOPAR
        + r")*"
        + _TAIL_OPERAND
        + r"(?:(?:"
        + _WS_NOPAR
        + r")*(?:(?:by(?![a-zA-Z])|=)"
        + _TAIL_OPERAND
        + r"(?:(?:"
        + _WS_NOPAR
        + r")*(?:plus|minus)(?![a-zA-Z])"
        + _TAIL_OPERAND
        + r")*|=)"
        + r")?"
        + r"(?:(?:"
        + _WS_NOPAR
        + r")*(?:to|spread)(?![a-zA-Z])"
        + _TAIL_OPERAND
        + r")?"
        + _TAIL_RELAX
    ),
    "boxspec": re.compile(
        r"(?:"
        + _WS_NOPAR
        + r")*(?:to|spread)(?![a-zA-Z])"
        + _TAIL_OPERAND
        + _TAIL_RELAX
    ),
}
_BSBS_OPT_RX = re.compile(
    r"\*?(?:" + _WS_NOPAR + r")*\[" + _TAIL_OPERAND + r"(?:" + _WS_NOPAR + r")*\]"
)
_GRP_BSBS_CONTENT_RX = re.compile(
    r"[ \t]*[+-]?[ \t]*(?:"
    + _OPERAND_FACTOR
    + r")*(?:"
    + _OPERAND_BASE
    + r")(?:[ \t\n]*|%[^\n]*)*"
)
_GRP_TAIL_CAP = 96
_TAIL_CAP = 512
_FOREACH_NAMES: frozenset[str] = frozenset({"foreach", "pgfplotsforeachungrouped"})
