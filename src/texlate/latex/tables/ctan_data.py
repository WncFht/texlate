r"""去阴影紧凑 CTAN 补充数据（无冗余 ``policy``/``package`` 列）。"""
# ruff: noqa: SIM905

from __future__ import annotations

# fmt: off
CTAN_LITERALS: dict[str, frozenset[str]] = {
    "latex-literal": frozenset((
        "And H SS abovecaptionskip abstractname acronymname algorithmcfname algorithmicname allowbreak and "
        "appendixname arrayrulewidth arraystretch articleno b baselinestretch belowcaptionskip bibhang bibindent "
        "bibname bottomfraction breakpoint c ccname cdashline chaptername checkmark circledR circledS citenumfont "
        "clearemptydoublepage columnseprule contentsname cr crcr currenttime d dblfloatpagefraction dbltopfraction "
        "depth dimexpr displayindent displaywidth doublerulesep eject empty enclname eqname extrarowheight fboxrule "
        "fboxsep figurename filbreak firsthline firstpage floatpagefraction flushbottom flushcolumns fontname "
        "footertitle footins footnotemargin footnotesep frenchspacing fussy glossaryname glueexpr goodbreak "
        "guillemotleft guillemotright guilsinglleft guilsinglright hdashline headername headtoname height hfil "
        "hfilneg hhline hss ifoddpage imag indexname issue itemindent jobname journalname journalvolume journalyear "
        "k lasthline lastpage leftmargin leftmargini leftmarginii listfigurename listparindent listtablename llap "
        "lstlistingname lstlistlistingname maltese marginparpush mathindent maxdepth meaning muexpr multispan "
        "nobreak nobreakspace nomname nonfrenchspacing normalbaselineskip normalcolor normalmarginpar notationname "
        "null number numexpr ogonek omit overfullrule pagename pagerange papernumber partname polishl "
        "predisplaysize prefacename proofname quotedblbase quotesinglbase r raggedbottom raggedcolumns raggedleft "
        "raggedright real refname reversemarginpar rightmargin rlap slash sloppy smash space span splittopskip "
        "string strut t tabbingsep tablename textacutedbl textalpha textasciiacute textasciibreve textasciicaron "
        "textasciidieresis textasciigrave textasciimacron textbaht textbar textbeta textbigcircle textblank "
        "textbraceleft textbraceright textbrokenbar textbullet textcelsius textcent textcircledP textcolonmonetary "
        "textcopyleft textcopyright textcurrency textdagger textdaggerdbl textdelta textdied textdiscount textdiv "
        "textdivorced textdong textdoublehyphen textellipsis textemdash textendash textepsilon textestimated "
        "texteuro textexclamdown textflorin textfraction textfractionsolidus textgamma textgravedbl textgreater "
        "textguarani textinterrobang textlangle textless textlira textlnot textmarried textmu textmusicalnote "
        "textnaira textnumero textohm textonehalf textonequarter textopenbullet textordfeminine textordmasculine "
        "textparagraph textperiodcentered textpertenthousand textperthousand textpeso textpm textquestiondown "
        "textquotedbl textquotedblleft textquotedblright textquoteleft textquotesingle textrangle textrecipe "
        "textreferencemark textregistered textsection textservicemark textsterling textthreequarters texttildelow "
        "texttimes texttrademark textunderscore textvisiblespace textwon textyen the thealgorithm thechapter "
        "thecorollary theday thedefinition theenumi theenumii theenumiii theenumiv theequation theexample "
        "theexercise thefigure thefootnote thehour theissue thelemma theline thelisting theminute themonth "
        "thempfootnote thenumber thepage theparagraph thepart theproposition theremark thesection theslide "
        "thesubfigure thesubparagraph thesubsection thesubsubsection thesubtable thetable thetheorem thevolume "
        "theyear topfraction totalheight u unitlength v vfil vfilneg volume vss width xspace yen z"
    ).split()),
    "math-literal": frozenset((
        "Arrowvert Bbbk Big Bigg Biggl Biggm Biggr Bigl Bigm Bigr Box Bumpeq Cap Cup Delta Downarrow Finv Game "
        "Gamma Im Join Lambda Leftarrow Leftrightarrow Lip Lleftarrow Longleftarrow Longleftrightarrow "
        "Longrightarrow Lsh Omega Phi Pi Pr Psi Re Rightarrow Rrightarrow Rsh Sigma Sub Theta Uparrow Updownarrow "
        "Upsilon Vdash Vert Vvdash Xi abs acute aleph allowdisplaybreaks alpha amalg angle approx approxeq arccos "
        "arccosh arcsin arcsinh arctan arctanh area arg arrowvert ast asymp awint backepsilon backsim backsimeq "
        "backslash bar barwedge bcancel because beta beth between big bigcap bigcirc bigcup bigg biggl biggm biggr "
        "bigl bigm bigodot bigoplus bigotimes bigr bigsqcup bigstar bigtriangledown bigtriangleup biguplus bigvee "
        "bigwedge blacklozenge blacksquare blacktriangle blacktriangledown blacktriangleleft blacktriangleright "
        "bmod boldsymbol bot bowtie boxdot boxed boxminus boxplus boxtimes bracevert breve bullet bumpeq cancel cap "
        "card cdot cdots ceil centerdot cfrac check chi circ circeq circlearrowleft circlearrowright circledast "
        "circledcirc circleddash cirfnint clubsuit colon coloneqq complement cone cong conv coprod cos cosh cot "
        "coth csc cup curl curlyeqprec curlyeqsucc curlyvee curlywedge curvearrowleft curvearrowright daleth "
        "dashleftarrow dashrightarrow dashv ddddot dddot ddot ddots deg degree delta det diag diam diamond "
        "diamondsuit digamma dim displaybreak displaylimits displaylines displaystyle dist div divg divideontimes "
        "dom dot doteq doteqdot dotplus dotsi dotso doublebarwedge doublecap doublecup downarrow downdownarrows "
        "downharpoonleft downharpoonright dual ell emptyset epi epsilon eqalign eqalignno eqqcolon eqsim eqslantgtr "
        "eqslantless equiv esssup eta eth exists exp fallingdotseq fint flat floor forall frown gamma gcd ge geq "
        "gets gg gimel given gnapprox gneq gneqq grad grave gtrapprox gtreqless gtreqqless gtrless gtrsim gvertneqq "
        "hat hbar heartsuit hom hookleftarrow hookrightarrow hslash hypo id idotsint iff iiiint iiint iint imath "
        "impliedby implies in inf infty inj injlim int intBar intbar intcap intcup intercal intlarhk intop intx "
        "iota jmath kappa ker lBrack lVert lambda land langle lbrace lceil le leadsto left leftarrow leftarrowtail "
        "leftharpoondown leftharpoonup leftleftarrows leftrightarrow leftrightarrows leftrightharpoons "
        "leftrightsquigarrow leftslice leftthreetimes leq leqalignno lessapprox lesseqgtr lesseqqgtr lessgtr "
        "lesssim lev lfloor lg lgroup lhd lim liminf limits limsup ll llbracket llcorner lmoustache ln lnapprox "
        "lneq lneqq lnot log longleftarrow longleftrightarrow longmapsto longrightarrow looparrowleft "
        "looparrowright lor lowint lozenge lrcorner ltimes lvert lvertneqq mapsto mapstochar mathbbit mathbfcal "
        "mathbin mathchoice mathclose mathdefault mathellipsis mathinner mathopen mathord mathparagraph mathpunct "
        "mathrel mathring mathsection mathstrut max measuredangle medspace merge mho mid min mod models moo mp "
        "mspace mu multimap nLeftarrow nLeftrightarrow nRightarrow nVDash nVdash nabla napprox natural ncong ne "
        "nearrow neg negmedspace negthickspace neq nexists ngeq ngeqq ngtr ni nleftarrow nleftrightarrow nleq nleqq "
        "nless nmid nolimits nonumber norm not notag notin nplus npolint nrightarrow nshortmid nshortparallel nsim "
        "nsubseteq nsupseteq ntriangleleft ntrianglelefteq ntriangleright ntrianglerighteq nu nvDash nvdash nwarrow "
        "odot oiiint oiint oint ointop omega ominus oplus order oslash otimes ovee overleftarrow overleftrightarrow "
        "overline overrightarrow owedge parallel partial perp phi pi pitchfork pm pmb pmod pointint powerset prec "
        "precapprox preceq precsim prime prod projlim propto psi rBrack rVert range rangle rank rbrace rceil "
        "restriction rfloor rgroup rhd rho right rightarrow rightarrowtail rightharpoondown rightharpoonup "
        "rightleftarrows rightleftharpoons rightrightarrows rightslice rightsquigarrow rightthreetimes risingdotseq "
        "rmoustache rppolint rrbracket rtimes rvert scpolint scriptscriptstyle scriptstyle searrow sec semicolon "
        "set setminus sgn sharp shortmid shortparallel sideset sigma sign sim simeq sin sinh skew smallfrown "
        "smallint smallsetminus smallsmile smile spadesuit sphericalangle sqcap sqcup sqint sqsubset sqsubseteq "
        "sqsupset sqsupseteq square star subset subseteq subsetneqq succ succapprox succeq succsim suchthat sum sup "
        "supp supset supseteq supsetneqq surd swarrow tag tan tanh tau textstyle therefore theta thickapprox "
        "thicksim thickspace tilde times to top tr triangle triangledown triangleleft trianglelefteq triangleq "
        "triangleright trianglerighteq twoheadleftarrow twoheadrightarrow ulcorner underleftarrow "
        "underleftrightarrow underrightarrow unlhd unrhd uparrow updownarrow upharpoonleft upharpoonright upint "
        "uplus upsilon upuparrows urcorner vDash varepsilon varinjlim varkappa varliminf varlimsup varnothing "
        "varphi varpi varprojlim varpropto varrho varsigma varsubsetneqq varsupsetneqq vartheta vartriangleleft "
        "vartriangleright vdash vdots vec vee veebar vert vol wedge widehat widetilde wp wr xcancel xi xtofrom "
        "xtwoheadleftarrow xtwoheadrightarrow zeta"
    ).split()),
    "single-char": frozenset("\t\n !\"#$%&'*+,-./:;<=>?@`{|}~"),
}

CTAN_ZERO_PROTECT: frozenset[str] = frozenset((
    "beamertemplatenavigationsymbolsempty bigbreak doublespacing medbreak nopagecolor partpage printbibliography "
    "sectionpage singlespacing smallbreak subsectionpage titlepage"
).split())

# 字符串=全 skip 签名；二元组=(sig, roles)
CTAN_MACROS: dict[str, str | tuple[str, tuple[str, ...]]] = {
    "ArrowBetweenLines": "s o", "AtBeginLecture": "m", "AtBeginPart": "m", "Bdd": "m",
    "CorrectChoice": ("o", ("opt-text",)), "CorrectChoiceEmphasis": "m", "Cpageref": "s m",
    "DeclareDocumentEnvironment": ("m m m m", ("key", "key", "skip", "skip")),
    "DeclareExpandableDocumentCommand": "m m m", "DeclareMathSizes": "m m m m", "DeclareOption": "m m",
    "DeclarePairedDelimiter": "m m m", "DeclarePairedDelimiterX": "m o m m m",
    "DeclarePairedDelimiterXPP": "m o m m m m m", "DefineNamedColor": "m m m m",
    "NewDocumentEnvironment": ("m m m m", ("key", "key", "skip", "skip")), "NewExpandableDocumentCommand": "m m m",
    "NiceMatrixOptions": "m", "ProvideDocumentEnvironment": "m m m m", "ProvideExpandableDocumentCommand": "m m m",
    "RenewDocumentEnvironment": ("m m m m", ("key", "key", "skip", "skip")),
    "RenewExpandableDocumentCommand": "m m m", "SolutionEmphasis": "m", "\\": "!s !o", "^": "m", "_": "m",
    "action": "d<> m", "adjustbox": ("m m", ("skip", "text")),
    "againframe": ("d<> o o m", ("skip", "key", "key", "key")), "alert": ("m", ("text",)), "alsoname": "m",
    "alt": "d<> m m d<>", "animate": "r<>", "animatevalue": "r<> m m m", "answerline": ("o", ("opt-text",)),
    "autopageref": ("s m", ("skip", "key")), "beamerdefaultoverlayspecification": "m", "belowpdfbookmark": "m m",
    "blendcolors": "s m", "bold": "m", "bonuspointformat": "m", "bonuspointpoints": "m m", "boxframe": "o m",
    "checkboxchar": "m", "checkedchar": "m", "choice": ("o", ("opt-text",)), "clap": "m", "column": "d<> o m",
    "contentsline": "m m m", "convertcolorspec": "m m m m", "cramped": "o m", "crampedclap": "o m",
    "crampedllap": "o m", "crampedrlap": "o m", "crampedsubstack": "o m", "crefalias": "m m",
    "crefdefaultlabelformat": "m", "crefname": "m m m", "crefrangeconjunction": "m", "curraddr": "o m",
    "currentpdfbookmark": "m m", "definecolors": "m", "definecolorseries": "m m m o m o m",
    "definecolorset": "o m m m", "diagbox": ("o m m", ("skip", "text", "text")), "discretionary": "m m m",
    "enlargethispage": "s", "extractcolorspec": "m m", "extractcolorspecs": "m m m", "extrawidth": "m",
    "fillin": ("o o", ("opt-text", "opt-text")), "fillwidthdottedlines": "m", "fillwidthgrid": "m",
    "fillwidthlines": "m", "frak": "m", "frame": "m", "framesubtitle": ("d<> m", ("skip", "text")),
    "frametitle": ("d<> o m", ("skip", "opt-text", "text")), "framezoom": "r<> r<> o r() r()", "fullwidth": "m",
    "genfrac": "m m m m m m", "hphantom": "m", "hyperbaseurl": ("m", ("verbatim",)), "hypercalcbp": "m",
    "hyperdef": ("m m m", ("key", "key", "skip")), "hyperimage": ("m m", ("key", "skip")),
    "hyperlink": ("m m", ("key", "text")), "hyperlinkmute": "m", "hyperlinksound": "o m m",
    "hypertarget": ("m m", ("key", "text")), "includeonlyframes": ("m", ("key",)), "insertauthor": "o",
    "insertnavigation": "m", "insertsectionnavigation": "m", "insertsectionnavigationhorizontal": "m m m",
    "insertshortauthor": "o", "insertshortdate": "o", "insertshortinstitute": "o", "insertshortpart": "o",
    "insertshorttitle": "o", "insertsubsectionnavigation": "m", "insertsubsectionnavigationhorizontal": "m m m",
    "insertverticalnavigation": "m", "invisible": "d<> m", "joref": "m m m m m", "label@beamer": ("m", ("key",)),
    "labelcpageref": "m", "lcnamecref": "m", "lcnamecrefs": "m", "lecture": "o m m", "logo": "m",
    "lstDeleteShortInline": "m", "lstMakeShortInline": "o m", "lstalias": "o m o m", "lstdefineformat": "m m",
    "lstdefinestyle": ("m m", ("key", "key")), "lstinline": "", "lstloadlanguages": "m",
    "lstnewenvironment": ("m o o m m", ("key", "skip", "skip", "key", "skip")),
    "makecell": ("o o m", ("skip", "skip", "text")), "makeemptybox": "m", "marginpar": "o m",
    "marginpointname": "m", "maskcolors": "o m", "mathclap": "o m", "mathllap": "o m", "mathmakebox": "o o m",
    "mathmbox": "m", "mathnormal": "m", "mathrlap": "o m", "mathtoolsset": "m", "mode": "s d<> d{}",
    "multirow": ("s o m o m o m", ("skip", "skip", "skip", "skip", "skip", "skip", "text")),
    "multirowcell": ("m o m", ("skip", "skip", "text")), "nameCref": "m", "nameCrefs": "m", "namecref": "m",
    "namecrefs": "m", "newfont": "m m", "newgathered": "m m m m", "newlength": ("m", ("key",)),
    "newminted": ("o m m", ("skip", "key", "key")), "newmintedfile": "o m m", "newsavebox": "m",
    "newtagform": "m o m m", "newtheoremstyle": "m m m m m m m m m", "nolinebreak": "o", "only": "d<> m d<>",
    "onslide": "t+ t* d<> d{}", "overbracket": "o o m", "pause": "o", "pdfstringdef": "m m", "pgfplotsset": "m",
    "phantom": "m", "pointformat": "m", "pointname": "m", "pointpoints": "m m", "preparecolorset": "o m m m m",
    "prescript": "m m m", "providecolors": "m", "providecolorset": "o m m m m", "qformat": "m",
    "question": ("o", ("opt-text",)), "reflectbox": ("m", ("text",)), "renewgathered": "m m m m",
    "renewtagform": "m o m m", "resetcolorseries": "o m", "resetcounteronoverlays": "m",
    "resetcountonoverlays": "m", "rothead": ("o o m", ("skip", "skip", "text")), "rowcolors": "s o m m m",
    "rule": ("o m m", ("key", "skip", "skip")), "see": "m m", "seealso": "m m", "seename": "m",
    "selectcolormodel": "m", "setbeamercolor": ("m m", ("key", "skip")), "setbeamerfont": ("m m", ("key", "skip")),
    "setbeamersize": "m o o", "setbeamertemplate": ("m o o d{}", ("key", "skip", "skip", "skip")),
    "setminted": ("o m", ("skip", "key")), "setmintedinline": "o m", "shortdotswithin": "s m", "shoveleft": "o m",
    "shoveright": "o m", "slashbox": ("o m m", ("skip", "text", "text")), "smashoperator": "o m", "sound": "o m m",
    "splitdfrac": "m m", "splitfrac": "m m", "stretch": "m", "structure": ("m", ("text",)),
    "subfloat": ("o o m", ("opt-text", "opt-text", "skip")), "subject": "m", "subpart": ("o", ("opt-text",)),
    "subpdfbookmark": "m m", "substitutecolormodel": "m m", "sysaddeqsign": "m", "sysalign": "m", "sysautonum": "m",
    "syscodeextracol": "m", "sysdelim": "m m", "syseqivsign": "m", "syseqsep": "m", "syseqspace": "m",
    "sysextracolonsign": "m", "syslineskipcoeff": "m", "sysremoveeqsign": "m", "syssignspace": "m",
    "syssubstitute": "m", "systeme": "s o o m", "temporal": "r<> m m m", "testcolor": "o m",
    "texorpdfstring": ("m m", ("text", "skip")), "text": ("m", ("text",)), "textbf@beamer": ("m", ("text",)),
    "textenv": ("m", ("text",)), "thead": ("o o m", ("skip", "skip", "text")), "thispdfpagelabel": "m",
    "tikz": "o o m", "tikzoption": "m", "tikzstyle": "m", "titledquestion": "m o", "titlegraphic": "m",
    "totalformat": "m", "uncover": "d<> m", "underbracket": "o o m", "uplevel": "m", "urladdr": "o m",
    "usebeamercolor": "s m", "usebeamertemplate": "s m", "usemintedstyle": "m", "usepgfmodule": "m",
    "usetagform": "m", "vdotswithin": "m", "verb": ("m", ("verbatim",)), "verb*": ("m", ("verbatim",)),
    "visible": "d<> m", "vphantom": "m", "xLeftarrow": "o m", "xLeftrightarrow": "o m", "xRightarrow": "o m",
    "xhookleftarrow": "o m", "xhookrightarrow": "o m", "xleftrightarrow": "o m", "xmathstrut": "o m",
}

CTAN_EMPTY_ENVS: dict[str, frozenset[str]] = {
    "math": frozenset(("Bsmallmatrix Vmatrix Vsmallmatrix bsmallmatrix mathpar mathparpagebreakable psmallmatrix vsmallmatrix").split()),
    "protect": frozenset(("bprooftree prooftree subtable tikzcd").split()),
    "text": frozenset(("Proposition altenumerate caseindent citedsource color cor corollaire defn displaytext examples exercise footnotesize iexample lem lemmarep lemme paragr pf preuve prop property propn question rem remarks remarque slogan small solution spacing theoreme thm thmx warning").split()),
    "verbatim": frozenset(("Code code verbatimcode").split()),
}

# 字符串=(sig, text, 全skip)；二元组=(sig, body_role)；三元组=(sig, roles, body_role)
CTAN_ENVS: dict[str, str | tuple[str, str] | tuple[str, tuple[str, ...], str]] = {
    "BNiceMatrix": "!o", "Bsmallmatrix*": ("o", "math"), "Mizar": ("m", ("key",), "verbatim"),
    "NiceArrayWithDelims": "m m o m !o", "NiceMatrix": "!o", "NiceMatrixBlock": "!o", "VNiceMatrix": "!o",
    "Vmatrix*": ("o", "math"), "Vsmallmatrix*": ("o", "math"), "actionenv": "!d<>", "addmargin": "o m",
    "addmargin*": "o m", "adjustwidth": "m m", "adjustwidth*": "m m",
    "alertblock": ("!d<> !d{} !d<>", ("skip", "text", "skip"), "text"), "altenv": "!d<> m m m m !d<>", "axis": "o",
    "bNiceMatrix": "!o", "behindforegroundpath": "m", "block": ("!d<> !d{} !d<>", ("skip", "text", "skip"), "text"),
    "boxedminipage": "m", "bsmallmatrix*": ("o", "math"), "changemargin": "m m",
    "chapthebibliography": ("m", "protect"), "checkboxes": "o", "choices": "o", "chronology": "o m m m m",
    "colormixin": "m", "column": "d<> o m", "columns": "d<> o", "corollary": "o", "crampedsubarray": ("m", "math"),
    "definition": "o", "dingautolist": "m", "example": "!o",
    "exampleblock": ("!d<> !d{} !d<>", ("skip", "text", "skip"), "text"), "floatingfigure": "o m",
    "floatingtable": "o m",
    "frame": ("!d<> !o !o !d{} !d{}", ("skip", "opt-text", "opt-text", "text", "text"), "text"), "hangparas": "m m",
    "lemma": "o", "lgathered": ("o", "math"), "lrbox": "m", "lyxlist": "m", "mdframed": ("o", ("key",), "text"),
    "multicols": "m o o", "multicols*": "m o o", "multilined": ("o o", "math"), "numcases": "m",
    "oneparcheckboxes": "o", "oneparchoices": "o", "onlyenv": "!d<>", "overlayarea": "m m", "overprint": "o",
    "pNiceMatrix": "!o", "parts": "o", "pgflowlevelscope": "m", "pgfmetadecoration": "m", "pgfonlayer": "m",
    "pgftransparencygroup": "o", "pgfviewboxscope": "m m m m m", "proof": "o", "proposition": "o",
    "psmallmatrix*": ("o", "math"), "questions": "o", "remark": "!o", "rgathered": ("o", "math"), "rotate": "m",
    "scope": "o", "spreadlines": ("m", "math"), "subnumcases": "m", "subparts": "o", "subsubparts": "o",
    "testcolors": "o", "textblock": "m r()", "textblock*": "m r()", "theorem": "o",
    "translatedabstract": ("m", ("key",), "text"), "turn": "m", "vNiceMatrix": "!o", "varwidth": "o m",
    "vsmallmatrix*": ("o", "math"), "widercases": "m",
}
# fmt: on
