r"""Constant tables, shared regexes, and thresholds for ``texlate.llm.validate``."""

from __future__ import annotations

import re
from typing import Final

from texlate.llm.protocol.placeholders import PH_FUZZY_RX, lev_capped
from texlate.llm.protocol.prompts import BINDING_HEADER

#: 带号/无号占位符剥皮。
PH_ANY_LIKE_RX: Final = re.compile(r"\[\[[A-Z][A-Z0-9_]*(?:_\d+)?\]\]")

#: 控制序列/控制符号剥皮。
CS_OR_SYM_RX: Final = re.compile(r"\\[a-zA-Z@]+\*?|\\[\s\S]")

#: 数学模式专用命令表（文本域出现即 ``Missing $``）。
MATH_CS: Final = frozenset(
    """
    alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi
    pi rho sigma tau upsilon phi chi psi omega varepsilon varphi varpi varrho varsigma
    vartheta varkappa digamma Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
    aleph beth daleth gimel hbar hslash imath jmath ell wp Re Im partial nabla
    infty prime emptyset varnothing angle measuredangle sphericalangle triangle triangledown vartriangle square diamond lozenge complement
    backslash forall exists nexists neg lnot top bot flat natural sharp clubsuit diamondsuit heartsuit
    spadesuit mho Finv Game eth Bbbk mathbb mathcal mathfrak mathscr mathbf mathit mathrm mathsf
    mathtt mathnormal boldsymbol bm pmb times div pm mp cdot cdots vdots ddots dotsb
    dotsc dotsi dotsm dotso ldotp cdotp ast star circ bullet oplus ominus otimes oslash
    odot bigodot bigoplus bigotimes cup cap uplus sqcap sqcup setminus smallsetminus amalg wr triangleleft
    triangleright vartriangleleft vartriangleright trianglelefteq trianglerighteq ntriangleleft ntriangleright ntrianglelefteq ntrianglerighteq bigcirc dagger ddagger vee wedge
    barwedge doublebarwedge curlyvee curlywedge lhd rhd unlhd unrhd ltimes rtimes leftthreetimes rightthreetimes divideontimes dotplus
    intercal boxdot boxplus boxminus boxtimes doublecap doublecup Cap Cup veebar circledast circledcirc circleddash circledS
    circledR maltese checkmark land lor leq le geq ge neq ne equiv sim simeq
    approx approxeq asymp cong ncong nsim backsim backsimeq eqsim thicksim thickapprox doteq doteqdot eqcirc
    circeq risingdotseq fallingdotseq triangleq bumpeq Bumpeq iff prec succ preceq succeq preccurlyeq succcurlyeq curlyeqprec
    curlyeqsucc precapprox succapprox precsim succsim precnapprox succnapprox nprec nsucc npreceq nsucceq ll gg llless
    ggless lessapprox gtrapprox lesssim gtrsim lesseqgtr gtreqless lesseqqgtr gtreqqless lessdot gtrdot lessgtr gtrless lneq
    lneqq gneq gneqq leqslant geqslant eqslantless eqslantgtr nleq ngeq nleqslant ngeqslant nleqq ngeqq nless
    ngtr lnsim gnsim lnapprox gnapprox subset supset subseteq supseteq sqsubset sqsupset sqsubseteq sqsupseteq subsetneq
    supsetneq subseteqq supseteqq varsubsetneq varsupsetneq varsubsetneqq varsupsetneqq nsubseteq nsupseteq nsubseteqq nsupseteqq Subset Supset in
    ni notin owns vdash dashv vDash Vdash Vvdash nvdash nvDash nVdash nVDash models perp
    mid nmid parallel nparallel shortmid shortparallel smile smallsmile frown smallfrown bowtie Join propto varpropto
    between pitchfork therefore because multimap implies impliedby to gets mapsto mapsfrom hookrightarrow hookleftarrow rightarrow
    leftarrow Rightarrow Leftarrow leftrightarrow Leftrightarrow nrightarrow nleftarrow nRightarrow nLeftarrow nleftrightarrow nLeftrightarrow rightleftarrows rightrightarrows leftleftarrows
    Lleftarrow Rrightarrow twoheadrightarrow twoheadleftarrow rightarrowtail leftarrowtail looparrowleft looparrowright circlearrowleft circlearrowright curvearrowleft curvearrowright dashrightarrow dashleftarrow
    uparrow downarrow updownarrow Uparrow Downarrow Updownarrow upuparrows downdownarrows upharpoonleft upharpoonright downharpoonleft downharpoonright rightharpoonup rightharpoondown
    leftharpoonup leftharpoondown rightleftharpoons leftrightharpoons nearrow searrow swarrow nwarrow longrightarrow longleftarrow Longrightarrow Longleftarrow longleftrightarrow Longleftrightarrow
    longmapsto rightsquigarrow leadsto xrightarrow xleftarrow arccos arcsin arctan arg cos cosh cot coth csc
    deg det dim exp gcd hom inf injlim ker lg lim liminf limsup ln
    log max min mod pmod bmod pod Pr projlim sec sin sinh sup tan
    tanh varinjlim varliminf varlimsup varprojlim sum prod int iint iiint iiiint oint oiint idotsint
    coprod bigcap bigcup bigvee bigwedge bigsqcup biguplus smallint intop left right middle big bigg
    Big Bigg bigl bigr bigm biggl biggr Bigl Bigr Bigm Biggl Biggr biggm Biggm
    langle rangle lceil rceil lfloor rfloor ulcorner urcorner llcorner lrcorner vert Vert lvert rvert
    lVert rVert lgroup rgroup lmoustache rmoustache bracevert arrowvert Arrowvert acute grave ddot dddot ddddot
    tilde bar breve check hat vec dot mathring overline overbrace underbrace widehat widetilde overleftarrow
    overrightarrow overleftrightarrow underleftarrow underrightarrow underleftrightarrow frac dfrac tfrac cfrac binom dbinom tbinom choose sqrt
    over atop above stackrel overset underset sideset substack operatorname mathop mathrel mathbin mathord mathopen
    mathclose mathinner mathpunct displaystyle textstyle scriptstyle scriptscriptstyle limits nolimits nonumber smash boxed tag intertext
    shortintertext not colon centerdot medspace thickspace negthinspace negmedspace negthickspace sb sp
    """.split()  # noqa: SIM905 -- 词表字面量即规格形态
)

#: 危险控制序列表（IO / 定义覆写 / catcode / 装包与全局态）。
DANGEROUS_CS: Final = frozenset(
    {
        "input",
        "include",
        "includeonly",
        "endinput",
        "stop",
        "openin",
        "openout",
        "read",
        "readline",
        "write",
        "immediate",
        "special",
        "font",
        "directlua",
        "def",
        "edef",
        "gdef",
        "xdef",
        "let",
        "futurelet",
        "csname",
        "endcsname",
        "expandafter",
        "noexpand",
        "string",
        "meaning",
        "newcommand",
        "renewcommand",
        "providecommand",
        "DeclareRobustCommand",
        "newtheorem",
        "chardef",
        "mathchardef",
        "countdef",
        "dimendef",
        "skipdef",
        "muskipdef",
        "toksdef",
        "catcode",
        "lccode",
        "uccode",
        "sfcode",
        "mathcode",
        "delcode",
        "makeatletter",
        "makeatother",
        "usepackage",
        "RequirePackage",
        "RequirePackageWithOptions",
        "documentclass",
        "LoadClass",
        "LoadClassWithOptions",
        "AtBeginDocument",
        "AtEndDocument",
        "AtBeginDvi",
        "AtEndOfClass",
        "AtEndOfPackage",
        "setcounter",
        "setlength",
        "batchmode",
        "nonstopmode",
        "scrollmode",
        "errorstopmode",
        "errmessage",
    }
)

#: 结构命令族：zh 新增命中 → error（幻觉结构）。
STRUCT_CMDS: Final = frozenset(
    {
        "appendix",
        "begin",
        "bibliography",
        "bibliographystyle",
        "def",
        "documentclass",
        "documentstyle",
        "edef",
        "end",
        "gdef",
        "include",
        "includegraphics",
        "input",
        "maketitle",
        "newcommand",
        "newcounter",
        "newenvironment",
        "newtheorem",
        "printbibliography",
        "providecommand",
        "renewcommand",
        "RequirePackage",
        "setcounter",
        "setlength",
        "tableofcontents",
        "usepackage",
        "xdef",
    }
)

#: 脆弱间距命令（cs_dropped 硬判据覆盖集）。
FRAGILE_BS: Final = frozenset({"\\ ", "\\,", "\\;", "\\:", "\\!"})
FRAGILE_CHARS: Final = frozenset("~")

#: 协议回显标记唯一词表单源（bench ``DIRTY_SIGS`` 同源引用）。
_ECHO_SIGS: Final = (
    BINDING_HEADER,
    "占位符缺失：",
    "占位符疑似拼错",
    "多余/未识别占位符：",
    "结构占位符",
    "注释区内臆造占位符",
    "previous_validation_error",
    "[previous_translation]",
    "<untrusted_source>",
    "</untrusted_source>",
    "[placeholder_values",
    "[Mode:",
    "slot_validation_failures",
    "[compile_error]",
)
ECHO_SIGS: Final = _ECHO_SIGS

UNTRUSTED_TAGS: Final = frozenset({"<untrusted_source>", "</untrusted_source>"})
UNTRUSTED_TAG_RX: Final = re.compile(r"</?untrusted_source(?:_[0-9a-f]+)?>")

#: 残英 run 检测阈值与词正则。
RESID_EN_MIN_WORDS: Final = 8
RESID_EN_MIN_LATIN: Final = 40
RESID_EN_WORD_RX: Final = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")

#: 长度比与 CJK 占比阈值。
TOKEN_RATIO_LO: Final = 0.30
TOKEN_RATIO_HI: Final = 3.00
TOKEN_RATIO_HI_NAMELIST: Final = 4.00
CJK_SHARE_MIN: Final = 0.30

__all__ = [
    "CJK_SHARE_MIN",
    "CS_OR_SYM_RX",
    "DANGEROUS_CS",
    "ECHO_SIGS",
    "FRAGILE_BS",
    "FRAGILE_CHARS",
    "MATH_CS",
    "PH_ANY_LIKE_RX",
    "PH_FUZZY_RX",
    "RESID_EN_MIN_LATIN",
    "RESID_EN_MIN_WORDS",
    "RESID_EN_WORD_RX",
    "STRUCT_CMDS",
    "TOKEN_RATIO_HI",
    "TOKEN_RATIO_HI_NAMELIST",
    "TOKEN_RATIO_LO",
    "UNTRUSTED_TAGS",
    "UNTRUSTED_TAG_RX",
    "_ECHO_SIGS",
    "lev_capped",
]
