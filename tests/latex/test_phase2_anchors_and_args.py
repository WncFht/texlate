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
    reconstruct_with_spans,
    seq_mark_issues,
    strip_seq_marks,
)
from texlate.latex.reconstruct.mark import _mark_arg_spec, _pending_arg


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


def test_anchors_section_para_noindent_item_title_footnote() -> None:
    r"""综合验证 R2 ``\TlxSB``/``\TlxSE`` 发射与安全模式放置（无 ``\TLXCB``）。"""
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
    out = reconstruct(res, None, mark_seq0=0, en_atomic_tlxs=True)

    assert strip_seq_marks(out) == tex
    assert seq_mark_issues(out) == []
    assert "\\TLXCB" not in out
    assert "\\TLXCE" not in out
    assert "\\TlxSB{" in out
    assert "\\TlxSE{}" in out


def test_tabular_rowcolor_and_multicolumn_anchor_safety() -> None:
    r"""表格内 ``\rowcolor`` 与 ``\multicolumn`` 场景：不破 ``\noalign``/``\omit`` 且无 ``\TLXCB``/``\leavevmode``。"""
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
    assert "\\TLXCB" not in out
    assert "\\leavevmode" not in out
    assert "跨列表头文本" in out
    assert 0 in spans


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
    out_scb = reconstruct(res_scb, None, mark_seq0=0, en_atomic_tlxs=True)
    assert "\\TLXCB{" not in out_scb
    assert "\\TlxSB{" not in out_scb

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
