r"""翻译校验域 net 检测器簇与共享口径件（``xlat/validate/_nets.py``）。

从 ``core/nets.py`` 迁入的翻译校验专属模块；跨层底层原语（``PH_RX`` / ``PhIssuer`` /
``JSON_FENCE_RX`` / ``TECH_CHAR_RX`` / ``technical_payload`` / ``cs_events_spans`` /
``needs_seam_space``）仍宿于 ``texlate.core.nets``。
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from typing import Final

from texlate.core.nets import TECH_CHAR_RX, cs_events_spans, technical_payload
from texlate.core.texscan import mask_comments
from texlate.core.text import CJK_RX
from texlate.xlat.placeholders import PH_FUZZY_RX, lev_capped

__all__ = [
    "CS_OR_SYM_RX",
    "DANGEROUS_CS",
    "MATH_CS",
    "PH_ANY_LIKE_RX",
    "PH_FUZZY_RX",
    "RESID_EN_MIN_LATIN",
    "RESID_EN_MIN_WORDS",
    "RESID_EN_WORD_RX",
    "bare_cs_net",
    "dangerous_cs_net",
    "est_tokens",
    "ident_list_run",
    "keep_verbatim_run",
    "lev_capped",
    "name_list_prose",
    "ph_in_cs_net",
    "prose_text",
    "residual_en_net",
]

#: 带号/无号占位符剥皮。
PH_ANY_LIKE_RX: Final = re.compile(r"\[\[[A-Z][A-Z0-9_]*(?:_\d+)?\]\]")

#: 控制序列/控制符号剥皮。
CS_OR_SYM_RX: Final = re.compile(r"\\[a-zA-Z@]+\*?|\\[\s\S]")

_PH_IN_CS_RX: Final = re.compile(r"\\[a-zA-Z@]+\[\[[^\[\]\n]{1,48}?\]\][a-zA-Z@]")


def ph_in_cs_net(src: str, zh: str) -> Counter[str]:
    r"""``\cs名[[..]]字母`` 双侧夹持标记净差（zh 侧多出，Counter 多重集）。"""
    return Counter(_PH_IN_CS_RX.findall(mask_comments(zh))) - Counter(
        _PH_IN_CS_RX.findall(mask_comments(src))
    )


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

_MIN_FUSED_PREFIX: Final = 3


def _cs_out_of_math(
    evs: list[tuple[str, int]], spans: list[tuple[int, int]]
) -> Counter[str]:
    starts = [a for a, _ in spans]
    return Counter(
        n
        for n, p in evs
        if not ((i := bisect_right(starts, p) - 1) >= 0 and p < spans[i][1])
    )


def bare_cs_net(src: str, zh: str) -> Counter[str]:
    r"""译文侧裸 cs 注入净差（数学域外数学 cs + 粘合 cs，Counter 多重集）。"""
    snc, znc = mask_comments(src), mask_comments(zh)
    s_ev, s_sp = cs_events_spans(snc)
    z_ev, z_sp = cs_events_spans(znc)
    sn = Counter(n for n, _ in s_ev)
    zn = Counter(n for n, _ in z_ev)
    new = zn - sn
    if not new:
        return Counter()
    out: Counter[str] = Counter()
    for nme, n in (_cs_out_of_math(z_ev, z_sp) - _cs_out_of_math(s_ev, s_sp)).items():
        if nme in MATH_CS:
            out[nme] = n
    for nme, n in new.items():
        if nme in MATH_CS or nme in out:
            continue
        pre = max(
            (s for s in sn if len(s) >= _MIN_FUSED_PREFIX and nme.startswith(s)),
            key=len,
            default=None,
        )
        if pre is not None and any(c.isupper() for c in nme[len(pre) :]):
            out[nme] = n
    return out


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


def dangerous_cs_net(src: str, zh: str) -> Counter[str]:
    r"""译文侧危险 cs 注入净差（Counter 多重集，数学域不豁免）。"""
    s_ev, _ = cs_events_spans(mask_comments(src))
    z_ev, _ = cs_events_spans(mask_comments(zh))
    diff = Counter(n for n, _ in z_ev) - Counter(n for n, _ in s_ev)
    return Counter({n: c for n, c in diff.items() if n in DANGEROUS_CS})


def prose_text(s: str) -> str:
    """剥占位符 + 控制序列 + 空白折叠后的散文本体。"""
    t = PH_ANY_LIKE_RX.sub(" ", s)
    t = CS_OR_SYM_RX.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def est_tokens(s: str) -> float:
    """Token 代理估计：CJK 1 字≈1 token，其余可见字符≈4/token。"""
    cjk = len(CJK_RX.findall(s))
    nonws = sum(1 for c in s if not c.isspace())
    return cjk + (nonws - cjk) / 4


_RESID_EN_MIN_EST: Final = 10
RESID_EN_MIN_WORDS: Final = 8
RESID_EN_MIN_LATIN: Final = 40
_RESID_EN_NAME_MIN_TOKENS: Final = 3
_RESID_EN_NAME_CAP_SHARE: Final = 0.70
RESID_EN_WORD_RX: Final = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")
_RESID_EN_ADDR_RX: Final = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?:https?://|www\.)[\w./?=&%#+:-]+"
)
_RESID_EN_LINKERS: Final = frozenset(
    {
        "al",
        "d",
        "da",
        "das",
        "de",
        "del",
        "den",
        "der",
        "des",
        "di",
        "dos",
        "du",
        "e",
        "el",
        "het",
        "i",
        "l",
        "la",
        "le",
        "ten",
        "ter",
        "van",
        "von",
        "y",
    }
)
_RESID_EN_ELISION_RX: Final = re.compile(r"[a-z]+'[A-Z]")
_RESID_EN_EDGE_RX: Final = re.compile(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$")


def keep_verbatim_run(run: str) -> bool:
    """Run 是否人名/专名/地址列标记（≥70% 大写词、连接词或地址 span）。"""
    wms = list(RESID_EN_WORD_RX.finditer(run))
    if len(wms) < _RESID_EN_NAME_MIN_TOKENS:
        return False
    spans = [m.span() for m in _RESID_EN_ADDR_RX.finditer(run)]
    covered = sum(
        1
        for m in wms
        if m.group(0)[:1].isupper()
        or m.group(0).lower() in _RESID_EN_LINKERS
        or _RESID_EN_ELISION_RX.match(m.group(0))
        or any(s <= m.start() < e for s, e in spans)
    )
    return covered / len(wms) >= _RESID_EN_NAME_CAP_SHARE


_RESID_EN_IDENT_RX: Final = re.compile(r"[a-z_][a-z0-9_]*,?")
_RESID_EN_IDENT_MIN_TOKENS: Final = 6
_RESID_EN_IDENT_SHARE: Final = 0.6
_RESID_EN_IDENT_COMMA_SHARE: Final = 0.5


def ident_list_run(core: str) -> bool:
    """Run 是否逗号分隔全小写标识符清单（verbatim 照抄豁免）。"""
    toks = core.split()
    if len(toks) < _RESID_EN_IDENT_MIN_TOKENS:
        return False
    ident = sum(1 for t in toks if _RESID_EN_IDENT_RX.fullmatch(t))
    comma = sum(1 for t in toks if t.endswith(","))
    return (
        ident / len(toks) >= _RESID_EN_IDENT_SHARE
        and comma / len(toks) >= _RESID_EN_IDENT_COMMA_SHARE
    )


def name_list_prose(s: str) -> bool:
    """整段 prose 是否人名/专名/地址列标记。"""
    return keep_verbatim_run(s)


_TTFAMILY_CS_RX: Final = re.compile(r"\\ttfamily(?![a-zA-Z@])")
_CODE_DECL_RX: Final = re.compile(
    r"\bfrom\s+[A-Za-z_][\w.]*\s+import\s+[A-Za-z_*]"
    r"|\bdef\s+[A-Za-z_]\w*\s*\("
    r"|\bclass\s+[A-Za-z_]\w*\s*[:(]"
    r"|\bfunction\s+[A-Za-z_$]\w*\s*\("
    r"|\b(?:const|let|var)\s+[A-Za-z_$]\w*\s*="
)
_CODE_HINT_RX: Final = re.compile(
    r"\b(?:import|return|yield|def|class|async|await|lambda|elif|except|finally)\b"
)
_CODE_MIN_HINTS: Final = 2


def _is_ttfamily_block(src_nc: str) -> bool:
    m = _TTFAMILY_CS_RX.search(src_nc)
    if m is None:
        return False
    return not prose_text(src_nc[: m.start()]).strip(" {}[]")


def _code_stmt_run(core: str) -> bool:
    if not _CODE_DECL_RX.search(core):
        return False
    if TECH_CHAR_RX.search(core) is not None:
        return True
    return len(set(_CODE_HINT_RX.findall(core))) >= _CODE_MIN_HINTS


def residual_en_net(src: str, zh: str) -> list[str]:
    r"""译文段内残留英文 run 检测（Tier-A 回显 / Tier-B 混血，豁免技术负载与专名）。"""
    if "[[BIB_" in src:
        return []
    src_nc = mask_comments(src)
    is_ttfamily = _is_ttfamily_block(src_nc)
    ss = prose_text(src_nc)
    sz = prose_text(mask_comments(zh))
    if not CJK_RX.search(sz):
        return []
    hits: list[str] = []
    for seg in CJK_RX.split(sz):
        run = seg.strip()
        core = _RESID_EN_EDGE_RX.sub("", run)
        if not core:
            continue
        words = RESID_EN_WORD_RX.findall(run)
        if technical_payload(core) or keep_verbatim_run(run):
            continue
        if core in ss and (is_ttfamily or ident_list_run(core) or _code_stmt_run(core)):
            continue
        if est_tokens(core) >= _RESID_EN_MIN_EST and core in ss:
            hits.append(run)
            continue
        lat = sum(1 for c in core if c.isascii() and c.isalpha())
        if (
            core not in ss
            and len(words) >= RESID_EN_MIN_WORDS
            and lat >= RESID_EN_MIN_LATIN
        ):
            hits.append(run)
    return hits
