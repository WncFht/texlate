r"""LaTeX 2.09 兼容垫片常量。"""

from __future__ import annotations

COMPAT_SHIM = r"""% texlate: LaTeX 2.09 compatibility shim
\usepackage{latexsym}
\providecommand{\vruleheight}{\vrule height}
\providecommand{\tightenlines}{}
\newif\ifoldfss
\makeatletter
\newif\if@floats
\makeatother
\ifx\footheight\undefined\newlength{\footheight}\fi
% 209 revtex d 列 (decimal) → 兜底为居中列; \newcolumntype 撞已注册列型
% 会报错, 须以 array 内部注册点 \NC@find@<char> 的 \@ifundefined 守护。
% d→c 而非 dcolumn D 列: 胞元含裸 $ 对时 D 列数学包壳翻转出 math 报错。
\makeatletter
\@ifundefined{NC@find@d}{\RequirePackage{array}\newcolumntype{d}{c}}{}
\@ifundefined{ifnfssone}{\newif\ifnfssone}{}
\@ifundefined{ifnfsstwo}{\newif\ifnfsstwo}{}
\@ifundefined{ifCUPmtlplainloaded}{\newif\ifCUPmtlplainloaded}{}
\@ifundefined{rm}{\DeclareOldFontCommand{\rm}{\normalfont\rmfamily}{\mathrm}}{}
\@ifundefined{sf}{\DeclareOldFontCommand{\sf}{\normalfont\sffamily}{\mathsf}}{}
\@ifundefined{tt}{\DeclareOldFontCommand{\tt}{\normalfont\ttfamily}{\mathtt}}{}
\@ifundefined{bf}{\DeclareOldFontCommand{\bf}{\normalfont\bfseries}{\mathbf}}{}
\@ifundefined{it}{\DeclareOldFontCommand{\it}{\normalfont\itshape}{\mathit}}{}
\@ifundefined{sl}{\DeclareOldFontCommand{\sl}{\normalfont\slshape}{\@nomath\sl}}{}
\@ifundefined{sc}{\DeclareOldFontCommand{\sc}{\normalfont\scshape}{\@nomath\sc}}{}
\@ifundefined{cal}{\DeclareSymbolFontAlphabet{\cal}{symbols}}{}
\@ifundefined{tenrm}{\font\tenrm=cmr10}{}
\@ifundefined{fivmi}{\font\fivmi=cmmi5}{}
\@ifundefined{sixmi}{\font\sixmi=cmmi6}{}
\@ifundefined{sevmi}{\font\sevmi=cmmi7}{}
\@ifundefined{egtmi}{\font\egtmi=cmmi8}{}
\@ifundefined{ninmi}{\font\ninmi=cmmi9}{}
\@ifundefined{tenmi}{\font\tenmi=cmmi10}{}
\@ifundefined{elvmi}{\font\elvmi=cmmi10 scaled\magstephalf}{}
\@ifundefined{twlmi}{\font\twlmi=cmmi10 scaled\magstep1}{}
\@ifundefined{frtnmi}{\font\frtnmi=cmmi10 scaled\magstep2}{}
\@ifundefined{svtnmi}{\font\svtnmi=cmmi10 scaled\magstep3}{}
\@ifundefined{twtymi}{\font\twtymi=cmmi10 scaled\magstep4}{}
\@ifundefined{theorembodyfont}{\def\theorembodyfont#1{\@ifundefined{thm@bodyfont}{}{\thm@bodyfont{#1}}}}{}
\@ifundefined{address}{\providecommand{\address}[1]{#1}}{}
\@ifundefined{collab}{\providecommand{\collab}[1]{#1}}{}
\@ifundefined{abstracts}{\providecommand{\abstracts}[1]{#1}}{}
% plain-TeX 移植残留家族——209 稿常整段搬 plain 宏（hep-th/9703214
% \supereject/\hang/\textindent/\centerline×12/\ninepoint/\sevenrm/
% \sevenbf/\tenbf/\pageno/\advancepageno/\makefootline/\leftline/
% \pagebody/\almostshipout 全调用实证；\<x>fam 是 plain \newfam 数学族
% 寄存器，tcilatex/AMS-\text 机 \csname<x>fam\endcsname 动态消费，
% quant-ph/9703040 \bffam/\slfam 50 击实证——随族须给 \textfont 赋值
% 否则 \the\textfont 读空族照样炸）
\@ifundefined{supereject}{\def\supereject{\par\penalty-\@MM}}{}
\@ifundefined{leftline}{\long\def\leftline#1{\hbox to\hsize{#1\hss}}}{}
\@ifundefined{centerline}{\long\def\centerline#1{\hbox to\hsize{\hss#1\hss}}}{}
\@ifundefined{hang}{\def\hang{\hangindent\parindent\hangafter\@ne}}{}
\@ifundefined{textindent}{\def\textindent#1{\indent\llap{#1\enspace}\ignorespaces}}{}
\@ifundefined{footline}{\newtoks\footline}{}
\@ifundefined{makefootline}{\def\makefootline{\baselineskip24pt\hbox to\hsize{\the\footline}}}{}
\@ifundefined{pagebody}{\def\pagebody{\vbox to\vsize{\unvbox\@cclv}}}{}
\@ifundefined{almostshipout}{\def\almostshipout#1{\shipout\vbox{#1}}}{}
\@ifundefined{pageno}{\countdef\pageno=\z@}{}
\@ifundefined{advancepageno}{\def\advancepageno{\ifnum\pageno<\z@\global\advance\pageno\m@ne\else\global\advance\pageno\@ne\fi}}{}
\@ifundefined{ninepoint}{\def\ninepoint{\fontsize{9}{11}\selectfont}}{}
\@ifundefined{fivebf}{\font\fivebf=cmbx5}{}
\@ifundefined{sevenrm}{\font\sevenrm=cmr7}{}
\@ifundefined{sevenbf}{\font\sevenbf=cmbx7}{}
\@ifundefined{tenbf}{\font\tenbf=cmbx10}{}
\@ifundefined{tenit}{\font\tenit=cmti10}{}
\@ifundefined{tensl}{\font\tensl=cmsl10}{}
\@ifundefined{bffam}{\newfam\bffam\textfont\bffam=\tenbf\scriptfont\bffam=\sevenbf\scriptscriptfont\bffam=\fivebf}{}
\@ifundefined{itfam}{\newfam\itfam\textfont\itfam=\tenit}{}
\@ifundefined{slfam}{\newfam\slfam\textfont\slfam=\tensl}{}
% multicol 机寄存器——文稿可自携 ``multicols`` 定义不走剥包路
% （revpre:262-273 自携体裸消费 ``\col@number``，cond-mat/9910148 实证；
% ltxgrid ``\ifnum\col@number>\@ne`` 亦读），故分配件放通用块而非
% ``_MULTICOLS_SHIM`` 的环境闸内。``\multicolsep`` 同理（正文裸赋值，
% rnbc8.tex:314）。
\@ifundefined{col@number}{\newcount\col@number}{}
\@ifundefined{multicolsep}{\newlength{\multicolsep}}{}
\@ifundefined{@kludgeins}{\newinsert\@kludgeins}{}
% 209 类环境代供的草稿寄存器——随源 .sty 裸消费不自分配：prx.sty:49-61
% ``\@makethincaption`` 体 ``\setbox\@testboxa``/``\outertabfalse``/
% ``\@testboxb`` + ``\ifdim\wd\@testboxa``（cond-mat/9910148，每 fcaption
% 6 起 undefined + ``\wd`` 缺数级联实证）；``\outertab`` 是 ``\newif`` 旗。
\@ifundefined{@testboxa}{\newbox\@testboxa}{}
\@ifundefined{@testboxb}{\newbox\@testboxb}{}
\@ifundefined{ifoutertab}{\newif\ifoutertab}{}
\makeatother"""


# 须在 \documentclass 之前执行
_PRE_CLASS_SHIM = r"""% texlate: LaTeX 2.09 kernel registers (pre-class)
\makeatletter
\@ifundefined{@maxsep}{\newdimen\@maxsep}{}
\@ifundefined{@dblmaxsep}{\newdimen\@dblmaxsep}{}
\makeatother"""


_MULTICOLS_SHIM = r"""% texlate: multicol incompatible with target class — env passthrough
\makeatletter
\ifx\multicols\@undefined
\newenvironment{multicols}[1]{}{}
\newenvironment{multicols*}[1]{}{}
\fi
\makeatother"""


REVTEX209_CORE = (
    "\\providecommand{\\twocolumn}[1][]{#1}\n"
    "\\@ifundefined{@makecol}"
    "{\\def\\@makecol{\\setbox\\@outputbox\\vbox{\\unvbox\\@cclv}}}{}\n"
    "\\AtBeginDocument{\\long\\def\\pacs#1{\\par\\noindent\\textbf{PACS:} #1\\par}}\n"
)


_REVTEX209_SHIM = (
    "% texlate: revtex 2.09 surface polyfill (revtex4-2 deletes the 209 surface)\n"
    "\\makeatletter\n"
    "\\@ifundefined{frontmatter@init}{}{\\frontmatter@init\\let\\frontmatter@init\\relax}\n"
    + REVTEX209_CORE
    + "\\providecommand{\\wideabs}[1]{#1}\n"
    "\\@ifundefined{abstract}{\\def\\abstract{\\par}}{}\n"
    "\\@ifundefined{endabstract}{\\def\\endabstract{\\par}}{}\n"
    "\\@ifundefined{frontmatter@maketitle}{}{\\appdef\\frontmatter@maketitle{\\@ifundefined{abstract}{\\gdef\\abstract{\\par}}{}\\@ifundefined{endabstract}{\\gdef\\endabstract{\\par}}{}}}\n"
    "\\@ifundefined{maketitle}{}{\\appdef\\maketitle{\\@ifundefined{abstract}{\\gdef\\abstract{\\par}}{}\\@ifundefined{endabstract}{\\gdef\\endabstract{\\par}}{}}}\n"
    "\\makeatother"
)
