r"""Phase 2 Track A 综合回归测试（Reviewer Matrix R1 & R2）。

覆盖范围：
- R1-1：必选槽位严格拒吞 ``[``（``read.py`` / ``pending.py`` / ``group.py`` 三路）；
- R1-2：``multirow`` / ``hyperref`` / ``pdfbookmark`` / ``fcolorbox`` / ``colorbox`` /
  ``href`` / ``subfigure`` 与常见表格/盒子宏在顶层、宏展开组内及跨界待绑参三路的表现；
- R1-3：导言区命令态 ``\abstract{... \mbox{...}}`` 与 ``\abst{...}`` 建 ``abstract`` 块；
- R1-4：块可译性门控拦截纯符号、纯数字与纯占位符，直出 ``PieceKind.LITERAL`` 且零死占位；
- R2-1：引擎无关 ``\TLXCB{mcid}`` / ``\TLXCE`` 发射、自动推导 ``_mark_arg_spec``、
  平衡括号扫描器（嵌套花括号）；
- R2-2：安全水平模式 ``\leavevmode`` / ``\noindent`` 推进、尾空白前闭合、对齐表行规/配色
  避让、移动参数默认免注及嵌套 ``\footnote`` 锚点配对。
"""

from __future__ import annotations

from conftest import ART, check_invariants, chunk_text

from texlate.latex import parse_tex, reconstruct
from texlate.latex.model import PieceKind, ScanResult
from texlate.latex.reconstruct import (
    _mark_arg_spec,
    _pending_arg,
    _wrap_seq_mark,
    emit_anchor,
    reconstruct_with_spans,
    seq_mark_issues,
    strip_seq_marks,
)


def _scan(
    body: str,
    preamble: str = "",
    *,
    front_matter: frozenset[str] = frozenset(),
) -> ScanResult:
    tex = ART % (preamble, body)
    res = parse_tex(tex, front_matter=front_matter)
    check_invariants(res, tex)
    return res


# ---------------------------------------------------------------- R1: multirow 与表格宏


def test_multirow_full_optional_and_starred_forms() -> None:
    r"""``\multirow[c]{3}[2]{*}[1.07pt]{cell}`` 与 ``\multirow*{2}{*}{cell}`` 仅译末参，零 ``*`` 块。"""
    body = (
        "\\begin{tabular}{ll}\n"
        "\\multirow[c]{3}[2]{*}[1.07pt]{Merged cell text} & value one \\\\\n"
        "\\multirow*{2}{*}{Starred cell text} & value two \\\\\n"
        "\\multirow[c]{3}{*}[1.07pt]{Compact cell text} & value three \\\\\n"
        "\\end{tabular}\n"
    )
    res = _scan(body, "\\usepackage{multirow}\n")
    contents = [c.content for c in res.chunks]
    assert contents == ["Merged cell text", "Starred cell text", "Compact cell text"]
    assert all(c.context == "multirow" for c in res.chunks)
    assert "*" not in contents


def test_table_and_box_macros_extracted_cleanly() -> None:
    r"""常见表格/盒子/着色宏：结构参保护，正文参可译且不泄漏颜色/尺寸/选项。"""
    body = (
        "Intro text before macros so the paragraph stays above threshold nicely.\n\n"
        "\\begin{tabular}{ll}\n"
        "\\rowcolor[gray]{0.9} \\thead[l]{Column header} & \\makecell[c][t]{Cell line} \\\\\n"
        "\\cellcolor{blue!10} \\rothead{Rotated title} & \\multirowcell{2}[1pt]{Span body} \\\\\n"
        "\\diagbox[width=3cm]{Row axis}{Col axis} & \\slashbox{Bottom label}{Top label} \\\\\n"
        "\\end{tabular}\n\n"
        "\\adjustbox{max width=\\textwidth}{Adjusted prose content here.}\n\n"
        "\\subcaptionbox{Subfigure caption text}[0.4\\linewidth]{\\includegraphics{fig.pdf}}\n"
    )
    res = _scan(body)
    contents = [c.content for c in res.chunks]
    joined = chunk_text(res)
    for expected in (
        "Column header",
        "Cell line",
        "Rotated title",
        "Span body",
        "Row axis",
        "Col axis",
        "Bottom label",
        "Top label",
        "Adjusted prose content here.",
        "Subfigure caption text",
    ):
        assert expected in contents
    for forbidden in ("gray", "0.9", "blue!10", "width=3cm", "max width", "fig.pdf"):
        assert forbidden not in joined


# ---------------------------------------------------------------- R1: 三路签名与括号修复


def test_fixed_signatures_top_level() -> None:
    r"""顶层（``read.py``/``env.py``/``handlers.py``）：hyperref / pdfbookmark / fcolorbox / href / subfigure。"""
    body = (
        "See \\hyperref[sec:x]{Bracket ref text} and "
        "\\hyperref{https://example.org}{cat}{anchor}{Four arg link text}.\n\n"
        "\\pdfbookmark[1]{Introduction Section}{sec.intro}\n\n"
        "Color box \\fcolorbox[RGB]{0,0,0}{255,255,255}{Framed colored text} in a longer sentence here.\n\n"
        "External \\href[pdfnewwindow=true]{https://a.b}{Clickable link text} in a longer sentence here.\n\n"
        "\\begin{subfigure}[t][3cm][c]{0.4\\linewidth}\n"
        "Subfigure body prose long enough to segment into its own paragraph chunk.\n"
        "\\end{subfigure}\n"
    )
    res = _scan(body, "\\usepackage{hyperref,xcolor,subcaption}\n")
    joined = chunk_text(res)

    assert any(
        c.context == "hyperref" and c.content == "Bracket ref text" for c in res.chunks
    )
    assert any(
        c.context == "hyperref" and c.content == "Four arg link text"
        for c in res.chunks
    )
    assert any(
        c.context == "pdfbookmark" and c.content == "Introduction Section"
        for c in res.chunks
    )
    assert "sec.intro" not in joined
    assert "Framed colored text" in joined
    assert "255,255,255" not in joined
    assert "RGB" not in joined
    assert "Clickable link text" in joined
    assert "pdfnewwindow" not in joined
    assert "https://a.b" not in joined
    assert "Subfigure body prose" in joined
    assert "3cm" not in joined
    assert "0.4\\linewidth" not in joined


def test_fixed_signatures_macro_expanded_group() -> None:
    r"""宏展开组内（``group.py``/``grpscan.py``）：多可选参结构不泄漏，正文保留于 surface。"""
    preamble = (
        "\\usepackage{hyperref,xcolor,subcaption}\n"
        "\\newcommand{\\wrapall}{"
        "\\hyperref[sec:x]{Group bracket ref} "
        "\\hyperref{https://a.b}{cat}{id}{Group four arg} "
        "\\fcolorbox[RGB]{0,0,0}{255,255,255}{Group framed text} "
        "\\href[pdfnewwindow=true]{https://a.b}{Group href text}"
        "}\n"
        "\\newcommand{\\wrapsub}{"
        "\\begin{subfigure}[t][3cm][c]{0.4\\linewidth}"
        "Inside expanded subfigure body text here."
        "\\end{subfigure}"
        "}\n"
    )
    body = "Lead prose words here \\wrapall and \\wrapsub tail prose words here.\n"
    res = _scan(body, preamble)
    joined = chunk_text(res)

    for expected in (
        "Group bracket ref",
        "Group four arg",
        "Group framed text",
        "Group href text",
        "Inside expanded subfigure body text here.",
    ):
        assert expected in joined
    for forbidden in (
        "sec:x",
        "https://a.b",
        "255,255,255",
        "pdfnewwindow",
        "3cm",
        "0.4\\linewidth",
    ):
        assert forbidden not in joined


def test_fixed_signatures_pending_boundary() -> None:
    r"""跨展开组边界（``pending.py``）：待绑参正确吸纳 ``fcolorbox``/``href`` 头参且必选参不吞 ``[``。"""
    preamble = (
        "\\newcommand{\\myfc}{prefix \\fcolorbox}\n"
        "\\newcommand{\\myhr}{prefix \\href}\n"
    )
    body = (
        "Long enough paragraph before \\myfc[RGB]{0,0,0}{255,255,255}{Pending box text} "
        "and \\myhr[pdfnewwindow=true]{https://a.b}{Pending link text} afterwards.\n"
    )
    res = _scan(body, preamble)
    joined = chunk_text(res)

    assert "Pending box text" in joined
    assert "Pending link text" in joined
    assert "255,255,255" not in joined
    assert "pdfnewwindow" not in joined
    assert "https://a.b" not in joined


# ---------------------------------------------------------------- R1: 导言区 \abstract{...}


def test_preamble_command_abstract_with_mbox() -> None:
    r"""导言区命令态 ``\abstract{... \mbox{...}}`` 与 ``\abst{...}`` 建 ``abstract`` 块。"""
    tex = (
        "\\documentclass{article}\n"
        "\\title{Fast Optimization Methods}\n"
        "\\abstract{We analyze \\mbox{large-step first-order methods} for smooth objectives.}\n"
        "\\begin{document}\n"
        "\\maketitle\n"
        "Main body paragraph text that is long enough to become a paragraph chunk.\n"
        "\\end{document}\n"
    )
    res = parse_tex(tex, front_matter=frozenset({"abstract", "title"}))
    check_invariants(res, tex)
    abs_chunks = [c for c in res.chunks if c.context == "abstract"]
    assert len(abs_chunks) == 1
    assert (
        abs_chunks[0].content
        == "We analyze \\mbox{large-step first-order methods} for smooth objectives."
    )
    # 翻译后 \mbox 内短语随摘要自然译出
    zh = reconstruct(
        res,
        {
            abs_chunks[0].id: "我们分析面向光滑目标函数的\\mbox{大步长一阶方法}。",
        },
    )
    assert "\\abstract{我们分析面向光滑目标函数的\\mbox{大步长一阶方法}。}" in zh

    # \abst{...} 在 front_matter={"abstract"} 下同样产出 context="abstract"
    tex_abst = tex.replace("\\abstract{", "\\abst{")
    res_abst = parse_tex(tex_abst, front_matter=frozenset({"abstract"}))
    check_invariants(res_abst, tex_abst)
    assert [c.context for c in res_abst.chunks if "large-step" in c.content] == [
        "abstract"
    ]


# ---------------------------------------------------------------- R1: 块可译性门控


def test_chunk_translatability_gate_drops_non_lexical_args() -> None:
    r"""纯符号/数字/纯占位符参数直出 ``LITERAL``，不入 ``chunks`` 且零死占位。"""
    body = (
        "\\begin{tabular}{ll}\n"
        "\\multirow{2}{*}{*} & \\multicolumn{2}{c}{--} \\\\\n"
        "\\multicolumn{1}{c}{10,000} & \\multicolumn{1}{c}{$\\eta=0.1$} \\\\\n"
        "\\multicolumn{1}{c}{\\url{https://example.com}} & \\multicolumn{1}{c}{Valid header} \\\\\n"
        "\\end{tabular}\n"
        "\\footnote{$x^2 + y^2 = 1$}\n"
        "\\footnote{\\url{https://example.org}}\n"
        "\\footnote{Real footnote text}\n"
    )
    res = _scan(body, "\\usepackage{multirow,hyperref}\n")
    assert [c.content for c in res.chunks] == ["Valid header", "Real footnote text"]
    # 非可译参数落 LITERAL，不携带 CHUNK_REF
    chunk_refs = [p for p in res.pieces if p.kind is PieceKind.CHUNK_REF]
    assert (
        len(chunk_refs) == 1
    )  # footnote 顶层 CHUNK_REF（tabular 内 chunk 在 ENV ph 内）
    assert reconstruct(res) == ART % ("\\usepackage{multirow,hyperref}\n", body)


# ---------------------------------------------------------------- R2: 引擎无关锚点与模式安全


def test_mark_arg_spec_auto_derivation_and_nested_braces() -> None:
    r"""``_mark_arg_spec`` 自动推导与平衡括号扫描器（处理 ``>{\centering}p{3cm}`` 嵌套花括号）。"""
    assert _mark_arg_spec("multirow") == (
        "opt",
        "nontext",
        "opt",
        "nontext",
        "opt",
        "text",
    )
    assert _mark_arg_spec("multicolumn") == ("nontext", "nontext", "text")
    assert _mark_arg_spec("href") == ("opt", "nontext", "text")
    assert _mark_arg_spec("hyperref") == ("opt", "text")
    assert _mark_arg_spec("fcolorbox") == ("opt", "nontext", "nontext", "text")
    assert _mark_arg_spec("begin") == ("nontext",)
    assert _mark_arg_spec("'") == ("nontext",)

    # 嵌套花括号：_pending_arg 必须识别 \multicolumn 尚未填第 3 个 text 参
    nested = r"\multicolumn{2}{>{\centering}p{3cm}}"
    pend = _pending_arg(nested)
    assert pend is not None
    assert pend[0] == "text"

    wrapped = _wrap_seq_mark("{Nested col text}", 5, nested, arg_zone=False)
    o5, c5 = emit_anchor(5)
    assert wrapped == f"{{{o5}Nested col text}}{c5}"


def test_anchors_section_para_noindent_display_math_item_title_footnote() -> None:
    r"""综合验证 R2 全场景的 ``\TLXCB``/``\TLXCE`` 发射与安全模式放置。"""
    tex = (
        "\\documentclass{article}\n"
        "\\title{A Study on Safe TeX Anchors}\n"
        "\\begin{document}\n"
        "\\section{Introduction}\n\n"
        "First paragraph text that is long enough to be translated here.\n\n"
        "\\noindent Second paragraph starting with noindent to test hmode placement.\n\n"
        "\\begin{itemize}\n"
        "\\item First item text in the list.\n"
        "\\end{itemize}\n\n"
        "Paragraph with a nested footnote\\footnote{Nested footnote explanation text.} inside.\n"
        "\\end{document}\n"
    )
    res = parse_tex(tex, front_matter=frozenset({"title"}))
    out = reconstruct(res, None, mark_seq0=0)

    # 1. 剥锚后逐字节还原
    assert strip_seq_marks(out) == tex
    assert seq_mark_issues(out) == []

    # 2. \title 与 \section 属移动参数，mark_moving=False 时默认不注锚
    title_c = next(c for c in res.chunks if c.context == "title")
    sec_c = next(c for c in res.chunks if c.context == "section")
    assert emit_anchor(title_c.id)[0] not in out
    assert emit_anchor(sec_c.id)[0] not in out

    # 3. 普通段首：发射 \leavevmode\TLXCB{mcid}
    p1 = next(c for c in res.chunks if c.content.startswith("First paragraph"))
    o_p1, c_p1 = emit_anchor(p1.id)
    assert f"\\leavevmode{o_p1}First paragraph" in out
    assert f"here.{c_p1}\n\n" in out

    # 4. \noindent 段首：开锚推至 \noindent 之后且不加 \leavevmode
    p2 = next(c for c in res.chunks if c.content.startswith("\\noindent"))
    o_p2, c_p2 = emit_anchor(p2.id)
    assert f"\\noindent {o_p2}Second paragraph" in out
    assert f"\\leavevmode{o_p2}" not in out
    assert f"placement.{c_p2}" in out

    # 5. \item 后首项：安全正文首字符前发射 \leavevmode\TLXCB{mcid}
    it_c = next(c for c in res.chunks if c.context == "item")
    o_it, _ = emit_anchor(it_c.id)
    assert f"\\item \\leavevmode{o_it}First item" in out

    # 6. 嵌套 \footnote：外段与脚注均合法成对注锚
    fn_c = next(c for c in res.chunks if c.context == "footnote")
    o_fn, c_fn = emit_anchor(fn_c.id)
    assert (
        f"\\footnote{{\\leavevmode{o_fn}Nested footnote explanation text.{c_fn}}}"
        in out
    )


def test_anchors_never_leavevmode_before_display_math_or_vmode_or_tabular() -> None:
    r"""``\[``、``$$``、``\vspace`` 及对齐表单元格内绝不发射 ``\leavevmode``，行规/配色位免注。"""
    o0, c0 = emit_anchor(0)

    # display math / vmode 命令首：只发普通 \TLXCB，不发 \leavevmode
    for dangerous in (
        r"\[ x = 1 \]",
        "$$ x = 1 $$",
        r"\vspace{1em} text",
        r"\begin{itemize}\item a\end{itemize}",
        r"\multicolumn{2}{c}{x}",
        r"\rowcolor{gray!10}",
    ):
        wrapped = _wrap_seq_mark(dangerous, 0, "", arg_zone=False, in_align=False)
        assert wrapped == f"{o0}{dangerous}{c0}"
        assert "\\leavevmode" not in wrapped

    # 对齐环境内（in_align=True）：即使是字母起头也绝不发射 \leavevmode
    aligned_cell = _wrap_seq_mark(
        "Cell prose", 0, "a & ", arg_zone=False, in_align=True
    )
    assert aligned_cell == f"{o0}Cell prose{c0}"
    assert "\\leavevmode" not in aligned_cell

    # 尾部 \n\n 或 \par：闭锚 \TLXCE 必须落于其前（保持在 hmode 内闭合）
    trail_par = _wrap_seq_mark("Para body.\n\n", 0, "", arg_zone=False)
    assert trail_par == f"\\leavevmode{o0}Para body.{c0}\n\n"
    trail_cmd = _wrap_seq_mark("Para body.\\par\n", 0, "", arg_zone=False)
    assert trail_cmd == f"\\leavevmode{o0}Para body.{c0}\\par\n"


def test_tabular_rowcolor_and_multicolumn_anchor_safety() -> None:
    r"""表格内 ``\rowcolor`` 与 ``\multicolumn`` 场景：不破 ``\noalign``/``\omit`` 且无 ``\leavevmode``。"""
    tex = (
        "\\documentclass{article}\n"
        "\\usepackage{colortbl}\n"
        "\\begin{document}\n"
        "\\begin{tabular}{ll}\n"
        "\\rowcolor{gray!10}\n"
        "\\multicolumn{2}{>{\\centering}p{3cm}}{Table spanning header} \\\\\n"
        "\\end{tabular}\n"
        "\\end{document}\n"
    )
    res = parse_tex(tex)
    out, spans = reconstruct_with_spans(res, {0: "跨列表头文本"}, mark_seq0=0)
    assert seq_mark_issues(out) == []
    assert "\\leavevmode" not in out
    assert "跨列表头文本" in out
    assert 0 in spans


def test_r1_b1_b2_b3_anchor_regressions() -> None:
    r"""R1-B1/B2/B3 回归：State M 空格保真、尾注释不吞 ``\TLXCE{}``、``\item[label]`` 不被开锚劈开。"""
    # R1-B1: referring to \hyperref[sec:1]{the first section}
    tex_hr = (
        "\\documentclass{article}\n"
        "\\usepackage{hyperref}\n"
        "\\begin{document}\n"
        "This paragraph is referring to \\hyperref[sec:1]{the first section} in detail.\n"
        "\\end{document}\n"
    )
    res_hr = parse_tex(tex_hr)
    out_hr = reconstruct(res_hr, None, mark_seq0=0)
    assert (
        "\\TLXCE{} \\hyperref[sec:1]" in out_hr
        or "referring to \\hyperref[sec:1]" in strip_seq_marks(out_hr)
    )
    assert "\\TLXCE{}" in out_hr
    assert strip_seq_marks(out_hr) == tex_hr
    assert seq_mark_issues(out_hr) == []

    # R1-B2: \footnote{Some note % comment\n} 中 \TLXCE{} 必须落于 % 之前
    wrapped_comment = _wrap_seq_mark(
        "Some note % trailing comment\n", 0, "", arg_zone=False
    )
    o0, c0 = emit_anchor(0)
    assert wrapped_comment.index(c0) < wrapped_comment.index("% trailing comment")
    assert seq_mark_issues(wrapped_comment) == []
    # 转义 \% 不是注释，\TLXCE{} 正常放于末尾
    wrapped_esc = _wrap_seq_mark("Accuracy 99\\% achieved", 1, "", arg_zone=False)
    assert wrapped_esc.endswith(emit_anchor(1)[1])
    # seq_mark_issues 经 mask_tex 屏蔽注释，必须检出被 % 吞掉的 \TLXCE{}
    assert seq_mark_issues(f"{o0}Note % {c0}\n") == ["bdc=1 emc=0"]

    # R1-B3: \item[First Method] 中 [First Method] 必须严格在 \TLXCB 之前
    tex_desc = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\begin{description}\n"
        "\\item[First Method] This is a description item long enough to segment.\n"
        "\\item[Only Label]\n"
        "\\end{description}\n"
        "\\end{document}\n"
    )
    res_desc = parse_tex(tex_desc)
    out_desc = reconstruct(res_desc, None, mark_seq0=0)
    assert strip_seq_marks(out_desc) == tex_desc
    assert seq_mark_issues(out_desc) == []
    assert (
        "\\item[First Method] \\leavevmode\\TLXCB{50000}This is a description"
        in out_desc
    )
    assert "\\item\\TLXCB" not in out_desc
    assert "\\item[Only Label]\n" in out_desc


def test_r1_minor_fixes_subcaptionbox_hyperref3_and_multilingual_gate() -> None:
    r"""R1-m2/m3/m4 回归：``subcaptionbox`` 移动参数免注、3 参 ``\hyperref`` 回退 2 参、多语种可译性门控。"""
    # R1-m2: subcaptionbox 属移动参数，mark_moving=False 默认免注
    tex_scb = (
        "\\documentclass{article}\n"
        "\\usepackage{subcaption}\n"
        "\\begin{document}\n"
        "\\subcaptionbox{Subfigure caption text}[0.4\\linewidth]{\\includegraphics{fig.pdf}}\n"
        "\\end{document}\n"
    )
    res_scb = parse_tex(tex_scb)
    out_scb = reconstruct(res_scb, None, mark_seq0=0)
    assert "\\TLXCB{" not in out_scb

    # R1-m3: 3 参 \hyperref{key}{text}{extra} 回退为 2 参 (key, text) 且第 3 组吐回主流
    body_hr3 = "Intro text before \\hyperref{sec:k}{Second arg link text}{Third unrelated group} tail words here.\n"
    res_hr3 = _scan(body_hr3, "\\usepackage{hyperref}\n")
    assert any(
        c.context == "hyperref" and c.content == "Second arg link text"
        for c in res_hr3.chunks
    )
    assert "Third unrelated group" in chunk_text(res_hr3)
    assert "sec:k" not in chunk_text(res_hr3)

    # 宏展开组内 3 参 \hyperref 同样只保护首参
    res_hr3_grp = _scan(
        "Lead words \\myhr3 tail words here.\n",
        "\\usepackage{hyperref}\n"
        "\\newcommand{\\myhr3}{\\hyperref{sec:k}{Second group text}{Third group text}}\n",
    )
    joined_grp = chunk_text(res_hr3_grp)
    assert "Second group text" in joined_grp
    assert "Third group text" in joined_grp
    assert "sec:k" not in joined_grp

    # R1-m4: 带重音拉丁/希腊/西里尔/日韩字符均通过块可译性门控
    body_i18n = (
        "\\footnote{Überblick}\n"
        "\\footnote{Москва}\n"
        "\\footnote{テスト}\n"
        "\\footnote{한국어}\n"
    )
    res_i18n = _scan(body_i18n)
    assert [c.content for c in res_i18n.chunks] == [
        "Überblick",
        "Москва",
        "テスト",
        "한국어",
    ]
