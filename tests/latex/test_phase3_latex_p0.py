r"""Phase 3 Track 1（LaTeX 侧）P0 回归与高 ROI arXiv 保真单测。

覆盖：
- P0 #1：``emit.py`` 译文侧确定性后处理对称归一（消除 ``emit_trans_dropped`` 误报）、
  ``fix.py`` ``\*?`` 正则修正、``core.py`` 重建单源去重与 ``mark.py`` ``_pending_slot`` 合并；
- P0 #3：4 处 ``[...]`` 扫描器跟踪嵌套 ``{...}``（``g_depth``）+ ``_args_tok`` ``d/D/r/R``
  ``eol_par`` runaway 熔断；
- arXiv 高 ROI 增强：``tcolorbox``/``mdframed``/``longtblr``/``talltblr``/``subfloat``。
"""

from __future__ import annotations

from texlate.latex.api import parse_tex
from texlate.latex.model import ArgSpec
from texlate.latex.mouth import Mouth, Tok
from texlate.latex.reconstruct import (
    cjk_glue_fix,
    cjk_macro_space_fix,
    cjk_punct_macro_break_fix,
    reconstruct,
    reconstruct_with_spans,
    splice_emit_issues,
)
from texlate.latex.reconstruct.mark import _pending_arg, _pending_opt_arg
from texlate.latex.segmenter import Segmenter
from texlate.latex.segmenter._common import _ListSource
from texlate.latex.tables import PROTECTED_ENVS, argspec_lookup, argspec_lookup_env

# ---------------------------------------------------------------- P0 #1: emit / fix / core / mark


def test_emit_trans_dropped_immune_to_deterministic_postfixes() -> None:
    """``unicode_math_fix`` / ``cjk_punct_close_guard`` / ``dblbrace_arg_fix`` 不触发误报。"""
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        "The parameter alpha satisfies a bound and is cited in a formula.\n"
        "\\end{document}\n"
    )
    scan = parse_tex(src)
    assert len(scan.chunks) == 1
    cid = scan.chunks[0].id
    # 译文同时触发 unicode_math_fix（α, ≤, →）、dblbrace_arg_fix（\ref{{eq:1}}）与 cjk_punct_close_guard（。\end{sl}）
    trans = {
        cid: (
            "参数 α ≤ β 且映射满足 x → y，详细推导参见公式 \\ref{{eq:1}}。"
            "\\begin{sl}补充说明。\\end{sl}"
        )
    }
    zh_tex = reconstruct(scan, trans, mark_seq0=0)
    assert "$\\alpha$" in zh_tex
    assert "\\ref{eq:1}" in zh_tex
    assert "。{}\\end{sl}" in zh_tex

    issues = splice_emit_issues(src, zh_tex, trans, "main.tex")
    assert not any(i.startswith("emit_trans_dropped") for i in issues), issues


def test_emit_trans_dropped_still_catches_real_truncation() -> None:
    """译文被真实截断丢弃时，``emit_trans_dropped`` 仍须准确报警。"""
    src = "Hello world from an English paragraph with enough words.\n"
    trans = {0: "这是一段完整交付的中文译文，但在落盘产物中却意外丢失了绝大多数内容。"}
    issues = splice_emit_issues(src, "仅有残片。\n", trans, "main.tex")
    assert any(i.startswith("emit_trans_dropped:main.tex:") for i in issues)


def test_cjk_glue_fix_handles_starred_commands_not_literal_backslash() -> None:
    r"""``_CJK_RX`` 修正 ``\\*?`` → ``\*?``：星号命令后贴中文补空格，不误吃 ``\\`` 换行。"""
    assert cjk_glue_fix("\\section*引言") == "\\section* 引言"
    assert cjk_glue_fix("\\textbf中文") == "\\textbf 中文"
    # 字面双反斜杠后接中文不应把反斜杠视作星号修饰符
    assert cjk_glue_fix("\\foo\\\\中文") == "\\foo\\\\中文"


def test_reconstruct_and_reconstruct_with_spans_match_byte_for_byte() -> None:
    """``reconstruct`` 与 ``reconstruct_with_spans`` 共享单源实现，输出逐字节一致。"""
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\section{Introduction}\n"
        "This is a test paragraph with $x + y = z$ and some words.\n"
        "\\end{document}\n"
    )
    scan = parse_tex(src)
    trans = {
        c.id: (
            "引言"
            if c.context == "section"
            else "这是一个带公式 $x + y = z$ 的测试段落。"
        )
        for c in scan.chunks
    }
    plain = reconstruct(scan, trans, mark_seq0=10)
    tracked, spans = reconstruct_with_spans(scan, trans, mark_seq0=10)
    assert plain == tracked
    assert len(spans) == len(scan.chunks)
    for s, e in spans.values():
        assert 0 <= s < e <= len(tracked)
        assert tracked[s:e]


def test_pending_slot_preserves_arg_and_opt_arg_semantics() -> None:
    """合并后的 ``_pending_arg`` 与 ``_pending_opt_arg`` 对各宏保持原判据。"""
    assert _pending_opt_arg("\\item ") is True
    assert _pending_opt_arg("plain text ") is False
    hit_text = _pending_arg("\\textbf")
    assert hit_text is not None
    assert hit_text[0] == "text"
    hit_ref = _pending_arg("\\ref")
    assert hit_ref is not None
    assert hit_ref[0] == "nontext"


# ---------------------------------------------------------------- P0 #3: 嵌套 {...} 于 [...] 扫描


def test_nested_braces_in_optional_brackets_section_and_theorem() -> None:
    r"""``[...]`` 内嵌套 ``{...}``（含未配对 ``[``/``]``）不提前截断可选参数。"""
    src1 = r"\section[Interval {$[0,1)$}]{Main Section Title}"
    r1 = parse_tex(src1)
    assert [(c.context, c.content) for c in r1.chunks] == [
        ("section", "Main Section Title")
    ]
    assert reconstruct(r1) == src1

    src2 = r"\section[See {foo] bar}]{Second Section Title}"
    r2 = parse_tex(src2)
    assert [(c.context, c.content) for c in r2.chunks] == [
        ("section", "Second Section Title")
    ]
    assert reconstruct(r2) == src2

    # 定理可选标题含区间数学：不截断正文且完整可译
    src3 = (
        r"\begin{theorem}[$x \in [0, 1)$] "
        r"Every continuous function on the closed interval is bounded."
        r"\end{theorem}"
    )
    r3 = parse_tex(src3)
    assert any("Every continuous function" in c.content for c in r3.chunks)
    assert reconstruct(r3) == src3

    src4 = (
        r"\begin{theorem}[{$x \in [0, 1)$}] "
        r"Every continuous function on the closed interval is bounded."
        r"\end{theorem}"
    )
    r4 = parse_tex(src4)
    assert any("Every continuous function" in c.content for c in r4.chunks)
    assert reconstruct(r4) == src4


def _lex(s: str, fid: int = 0) -> list[Tok]:
    return list(Mouth(s, file_id=fid))


def test_grp_bal_and_open_tail_track_nested_braces_in_brackets() -> None:
    """``_grp_bal`` / ``_grp_open_tail`` / ``_absorb_grp_tail`` 同步跟踪 ``g_depth``。"""
    toks = _lex("[a {b] c} d] tail", fid=0)
    end = Segmenter._grp_bal(toks, 0, brace=False)  # noqa: SLF001
    assert end is not None
    # 应匹配到外层闭合 ``]`` 而非 ``{b]`` 内的 ``]``
    assert toks[end - 1].text == "]"
    assert "".join(t.text for t in toks[:end]) == "[a {b] c} d]"

    # 跨界场景：前半截留在 ``{`` 内部（g_depth=1），后半截含 ``] } ]``
    head_toks = _lex("[a {b", fid=0)
    tail_state = Segmenter._grp_open_tail(head_toks, 0, brace=False)  # noqa: SLF001
    assert tail_state == ("grp", False, 1, 1)

    rest_toks = _lex("] c} d] after", fid=0)
    src = _ListSource(rest_toks)
    got = Segmenter._absorb_grp_tail(  # noqa: SLF001
        src, 0, brace=tail_state[1], depth=tail_state[2], g_depth=tail_state[3]
    )
    assert got is not None
    assert "".join(t.text for t in got) == "] c} d]"
    nxt = src.read()
    assert nxt is not None


def test_args_tok_delimited_d_r_stops_at_eol_par() -> None:
    """``_args_tok`` ``d/D/r/R`` 遇 ``eol_par`` 立即熔断回吐，不跨段 runaway。"""
    seg = Segmenter.__new__(Segmenter)
    toks = [
        Tok("other", "(", (0, 0, 1)),
        Tok("letter", "a", (0, 1, 2)),
        Tok("eol_par", "\n\n", (0, 2, 4)),
        Tok("other", ")", (0, 4, 5)),
    ]
    src = _ListSource(toks)
    args, end = seg._args_tok(src, 0, [ArgSpec("r", "()")], 0)  # noqa: SLF001
    assert args == []
    assert end == 0
    # 全部 token 应按原序退回流中
    replayed = []
    while (t := src.read()) is not None:
        replayed.append(t)
    assert [t.text for t in replayed] == ["(", "a", "\n\n", ")"]


# ---------------------------------------------------------------- 高 ROI arXiv 环境与命令


def test_tcolorbox_mdframed_longtblr_talltblr_subfloat() -> None:
    """新增 ``tcolorbox``/``mdframed``/``longtblr``/``talltblr``/``subfloat`` 解析保真。"""
    assert "longtblr" in PROTECTED_ENVS
    assert "talltblr" in PROTECTED_ENVS
    assert argspec_lookup_env("tcolorbox", set()) is not None
    assert argspec_lookup_env("mdframed", set()) is not None
    sf = argspec_lookup("subfloat", set())
    assert sf is not None
    assert sf.signature == "o o m"
    assert sf.arg_roles == ("opt-text", "opt-text", "skip")
    assert sf.policy == "chunk-arg"

    tcb_src = (
        "\\begin{tcolorbox}[breakable, colback=white, title={Box [1]}]\n"
        "This is a translatable theorem summary inside a tcolorbox.\n"
        "\\end{tcolorbox}\n"
    )
    r_tcb = parse_tex(tcb_src)
    assert len(r_tcb.chunks) == 1
    assert "breakable" not in r_tcb.chunks[0].content
    assert "translatable theorem summary" in r_tcb.chunks[0].content
    assert reconstruct(r_tcb) == tcb_src

    mdf_src = (
        "\\begin{mdframed}[linewidth=1pt]\n"
        "This is a translatable explanation inside an mdframed box.\n"
        "\\end{mdframed}\n"
    )
    r_mdf = parse_tex(mdf_src)
    assert len(r_mdf.chunks) == 1
    assert "linewidth" not in r_mdf.chunks[0].content
    assert "translatable explanation" in r_mdf.chunks[0].content

    ltblr_src = (
        "\\begin{longtblr}[caption={Long table caption.}]{colspec={|X|X|}}\n"
        "A & B \\\\\n"
        "\\end{longtblr}\n"
    )
    r_lt = parse_tex(ltblr_src)
    assert any(k.startswith("[[ENV_") for k in r_lt.ph_map)
    assert reconstruct(r_lt) == ltblr_src

    subf_src = (
        "\\begin{figure}\n"
        "\\subfloat[First subfigure caption text]{\\includegraphics{a.pdf}}\n"
        "\\subfloat[List entry][Detailed sub-caption text]{\\includegraphics{b.pdf}}\n"
        "\\end{figure}\n"
    )
    r_sf = parse_tex(subf_src)
    assert any("First subfigure caption text" in c.content for c in r_sf.chunks)
    assert any("Detailed sub-caption text" in c.content for c in r_sf.chunks)
    assert not any("includegraphics" in c.content for c in r_sf.chunks)
    assert reconstruct(r_sf) == subf_src


# ---------------------------------------------------------------- Bug C: CJK macro spacing


def test_cjk_macro_space_fix_cases_and_safety() -> None:
    """Bug C：清除 CJK 与引用/\\mbox 宏之间多余 ``[ \\t~]+``，绝不损伤西文/注释/数学/换行。"""
    # 典型真实论文案例
    assert (
        cjk_macro_space_fix("传统图景~\\citep{wen2025understanding}相反")
        == "传统图景\\citep{wen2025understanding}相反"
    )
    assert (
        cjk_macro_space_fix("超越 \\mbox{大步长一阶方法} 的二阶优化器")
        == "超越\\mbox{大步长一阶方法}的二阶优化器"
    )
    assert (
        cjk_macro_space_fix("在 \\cref{sec:a} 的 \\mbox{\\cref{fig:b}} 中")
        == "在\\cref{sec:a}的\\mbox{\\cref{fig:b}}中"
    )
    # 更深花括嵌套、可选参数与星号变体
    assert (
        cjk_macro_space_fix("参见 \\mbox{\\textbf{\\cref{fig:b}}} 中")
        == "参见\\mbox{\\textbf{\\cref{fig:b}}}中"
    )
    assert (
        cjk_macro_space_fix("文献 \\citep[见][第 1 节]{a} 表明")
        == "文献\\citep[见][第 1 节]{a}表明"
    )
    assert cjk_macro_space_fix("如 \\cite*{k} 所述") == "如\\cite*{k}所述"
    assert (
        cjk_macro_space_fix("见 \\Cref{s} 和 \\ref{r} 与 \\eqref{e} 等")
        == "见\\Cref{s}和\\ref{r}与\\eqref{e}等"
    )
    assert (
        cjk_macro_space_fix("见 \\ref*{r} 和 \\cref*{s} 与 \\eqref*{e} 等")
        == "见\\ref*{r}和\\cref*{s}与\\eqref*{e}等"
    )
    # 纯西文逐字节不变
    for en in (
        "Section~\\ref{a}",
        "Figure \\ref{b}",
        "word \\cite{a} word",
        "As shown in \\mbox{\\cref{fig:b}} above.",
    ):
        assert cjk_macro_space_fix(en) == en
    # 注释、verbatim、数学定界与换行不受影响
    assert cjk_macro_space_fix("中文 % \\cite{a} 中文") == "中文 % \\cite{a} 中文"
    assert (
        cjk_macro_space_fix("\\begin{verbatim}中文 \\cite{a} 中文\\end{verbatim}")
        == "\\begin{verbatim}中文 \\cite{a} 中文\\end{verbatim}"
    )
    assert cjk_macro_space_fix("$中文 \\ref{b} 中文$") == "$中文 \\ref{b} 中文$"
    assert cjk_macro_space_fix("\\(中文 \\ref{b} 中文\\)") == "\\(中文 \\ref{b} 中文\\)"
    assert cjk_macro_space_fix("中文\n\\cite{a}\n中文") == "中文\n\\cite{a}\n中文"
    # 回归：CJK 与 \cite/\cref 之间夹着行内数学公式或 verbatim 时，绝不能跨越遮盖区误删公式！
    for math_case in (
        "在正定二次目标上，只要 \\(\\eta\\lambda_{\\max}(H)>2\\)~\\citep{cohen2021edge}，梯度下降就会发散。",
        "模型合并达到的渐近速率为 $T^{-1}$~\\cite{a}，严格快于其他调度。",
        "学习率与沿梯度方向的曲率之积 \\(\\eta\\lambda_{\\mathrm{dir}}(\\theta_t)\\)~\\cite{a,b}则持续振荡。",
        "参见\\cite{a} $x=1$ 相反，以及中文 \\verb|foo| \\cref{sec:1}。",
    ):
        assert cjk_macro_space_fix(math_case) == math_case
    # 幂等性
    mixed = "传统图景~\\citep{wen2025understanding}相反，见 \\mbox{\\cref{fig:b}} 中。"
    once = cjk_macro_space_fix(mixed)
    assert cjk_macro_space_fix(once) == once


def test_cjk_macro_space_fix_emit_symmetric_no_false_drop() -> None:
    """``reconstruct`` 与 ``splice_emit_issues`` 双侧对称应用 ``cjk_macro_space_fix``。"""
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        "Contrary to the conventional picture~\\citep{wen2025understanding}, "
        "see \\cref{sec:a} and \\mbox{\\cref{fig:b}}.\n"
        "\\end{document}\n"
    )
    scan = parse_tex(src)
    assert len(scan.chunks) == 1
    cid = scan.chunks[0].id
    trans = {
        cid: "与传统图景~\\citep{wen2025understanding}相反，参见 \\cref{sec:a} 的 \\mbox{\\cref{fig:b}} 中。"
    }
    zh_tex = reconstruct(scan, trans, mark_seq0=0)
    assert "传统图景\\citep{wen2025understanding}相反" in zh_tex
    assert "参见\\cref{sec:a}的\\mbox{\\cref{fig:b}}中" in zh_tex
    assert splice_emit_issues(src, zh_tex, trans, "main.tex") == []


def test_emit_trans_dropped_strips_tie_tilde() -> None:
    """``emit.py`` 剥离 ``~`` 后比对，避免 ``\\cite{a} ~[[PH_1]]`` 类接缝误报。"""
    src = "Background text with a citation \\cite{a} and value $x$.\n"
    trans = {0: "这是一段包含引用\\cite{a} ~[[PH_1]]的长译文。"}
    zh = "这是一段包含引用\\cite{a}~[[PH_1]]的长译文。\n"
    issues = splice_emit_issues(src, zh, trans, "main.tex")
    assert not any(i.startswith("emit_trans_dropped") for i in issues), issues


# ---------------------------------------------------------------- CJK punct + macro break


def test_cjk_punct_macro_break_fix_cases_and_safety() -> None:
    """``cjk_punct_macro_break_fix``：CJK 标点后紧接内联文本宏插 ``\\hskip 0pt\\relax``。"""
    # 真实论文 2612.11484v1 p50 链
    chain = (
        r"\texttt{grafana}（Go/TypeScript）；\texttt{roundcubemail}（PHP）；"
        r"\texttt{django}（Python）；\texttt{rails}（Ruby）；"
    )
    want = (
        r"\texttt{grafana}（Go/TypeScript）；\hskip 0pt\relax\texttt{roundcubemail}（PHP）；"
        r"\hskip 0pt\relax\texttt{django}（Python）；\hskip 0pt\relax\texttt{rails}（Ruby）；"
    )
    got = cjk_punct_macro_break_fix(chain)
    assert got == want
    # 严格幂等
    assert cjk_punct_macro_break_fix(got) == got

    # 覆盖全部 5 个标点与目标宏族
    for punc in "、；，。：":
        for macro in (
            r"\texttt{a}",
            r"\textbf{b}",
            r"\textit{c}",
            r"\emph{d}",
            r"\url{https://example.com}",
            r"\nolinkurl{x/y}",
            r"\path{a/b}",
            r"\code{z}",
            r"\textsf{s}",
            r"\textsc{k}",
        ):
            src = f"甲{punc}{macro}乙"
            assert (
                cjk_punct_macro_break_fix(src) == f"甲{punc}\\hskip 0pt\\relax{macro}乙"
            )

    # 已有胶水/断行宏、非目标宏、前缀撞名均不动
    for keep in (
        r"甲；\hskip 0pt\relax\texttt{a}",
        r"甲；\hspace{0pt}\texttt{a}",
        r"甲；\allowbreak\texttt{a}",
        r"甲；\ref{a}",
        r"甲；\cite{a}",
        r"甲；\textttfoo{a}",
        r"甲； \texttt{a}",
    ):
        assert cjk_punct_macro_break_fix(keep) == keep

    # 注释、verbatim、数学、标题/书签/PDF 字符串参数均不动
    for skip in (
        r"甲 % ；\texttt{a}",
        r"\begin{verbatim}甲；\texttt{a}\end{verbatim}",
        r"$甲；\texttt{a}$",
        r"\(甲；\texttt{a}\)",
        r"\[甲；\texttt{a}\]",
        r"\begin{equation}甲；\texttt{a}\end{equation}",
        r"\section{测试；\texttt{foo} 标题}",
        r"\subsection*{测试；\textbf{bar}}",
        r"\section[短；\texttt{s}]{长；\texttt{l}}",
        r"\title{题目：\emph{x}}",
        r"\pdfbookmark[1]{书签；\texttt{b}}{bm:1}",
        r"\texorpdfstring{甲；\texttt{a}}{甲；a}",
        r"\pdfstringdef\foo{甲；\texttt{a}}",
    ):
        assert cjk_punct_macro_break_fix(skip) == skip


def test_cjk_punct_break_before_latin_names() -> None:
    src = "SWE-sweep、ProgramBench、GameDevBench、中文。"
    got = cjk_punct_macro_break_fix(src)
    assert (
        got
        == r"SWE-sweep、\hskip 0pt\relax ProgramBench、\hskip 0pt\relax GameDevBench、中文。"
    )
    assert cjk_punct_macro_break_fix(got) == got
    protected = r"\section{A、B} $A、B$ % A、B"
    assert cjk_punct_macro_break_fix(protected) == protected


def test_cjk_punct_macro_break_fix_emit_symmetric() -> None:
    """``reconstruct`` 与 ``splice_emit_issues`` 对正文及章节标题均无 ``emit_trans_dropped`` 误报。"""
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\section{Case \\texttt{foo}}\n"
        "We test \\texttt{grafana}, \\texttt{roundcubemail}, \\texttt{django}, and \\texttt{rails}.\n"
        "\\end{document}\n"
    )
    scan = parse_tex(src)
    trans = {}
    for c in scan.chunks:
        if "Case" in c.content:
            trans[c.id] = r"案例；\texttt{foo} 实验"
        else:
            trans[c.id] = (
                r"我们测试：\texttt{grafana}（Go/TypeScript）；\texttt{roundcubemail}（PHP）；"
                r"\texttt{django}（Python）；\texttt{rails}（Ruby）。"
            )
    zh_tex = reconstruct(scan, trans, mark_seq0=0)
    # 正文注入零宽胶水，章节标题保持干净不注入
    assert r"；\hskip 0pt\relax\texttt{roundcubemail}" in zh_tex
    assert r"\section{案例；\texttt{foo} 实验}" in zh_tex
    assert splice_emit_issues(src, zh_tex, trans, "main.tex") == []
