r"""Wave 4.6 对抗审查回归钉版（``B1..B12``）。"""

from __future__ import annotations

from texlate.latex import parse_tex, reconstruct
from texlate.latex.dmath import build_dmath_meta
from texlate.latex.gullet import ScopeMacroTable
from texlate.latex.model import Chunk, Piece, PieceKind, ScanResult, SiteFlags, Span
from texlate.latex.reconstruct import make_snippet_expander, reconstruct_with_spans
from texlate.latex.reconstruct.fix import apply_post_fixes, dblbrace_arg_fix
from texlate.latex.reconstruct.mark import _brace_events, _open_cs


def test_b1_b5_cross_chunk_dmath_fold_and_tlxse_offset() -> None:
    """B1/B5：跨 Chunk 剥标点同步左移 span，且末尾 ``\\TlxSE{}`` 计入 ``tail_off`` 不撕裂 ``\\end{equation}``。"""
    from texlate.latex.reconstruct.core import (  # noqa: PLC0415
        _Expander,
        _push_with_dmath,
    )

    dbody = r"\begin{equation}x = 1\end{equation}"
    res = ScanResult(
        protected_tex="[[CHUNK_0]][[CHUNK_1]]",
        vtex=f"Intro {dbody}Next words.",
        pieces=[
            Piece(PieceKind.CHUNK_REF, Span(0, 10), "[[CHUNK_0]]"),
            Piece(PieceKind.CHUNK_REF, Span(10, 20), "[[CHUNK_1]]"),
        ],
        chunks=[
            Chunk(
                0,
                "Intro [[DMATH_1]]",
                "para",
                Span(0, 10),
                placeholders=["[[DMATH_1]]"],
            ),
            Chunk(1, "Next words.", "para", Span(10, 20)),
        ],
        ph_map={"[[DMATH_1]]": dbody},
        macros=ScopeMacroTable(),
        ph_meta={"[[DMATH_1]]": build_dmath_meta(dbody)},
    )
    zh, spans = reconstruct_with_spans(
        res,
        {0: "考虑 [[DMATH_1]]", 1: "。接着推导。"},
        mark_seq0=1,
    )
    assert zh == r"考虑 \begin{equation}x = 1.\end{equation}接着推导。"
    assert zh[spans[1][0] : spans[1][1]] == "接着推导。"

    # B5：expand_body_tracked 末尾含 \TlxSE{} 时，_last_dmath 的 tail_off 须累加 \TlxSE{} 长度
    ex = _Expander(res, {}, glue_latin=True, post_fix=True)
    seg0, sp0 = ex.expand_body_tracked(r"[[DMATH_1]]\TlxSE{}")
    segs: list[str] = []
    sps: list[dict[int, tuple[int, int]]] = []
    pend, pidx = _push_with_dmath(segs, sps, None, -1, seg0, sp0, ex._last_dmath)  # noqa: SLF001
    _push_with_dmath(segs, sps, pend, pidx, "。后续。", {}, None)
    assert "".join(segs) == r"\begin{equation}x = 1.\end{equation}\TlxSE{}后续。"


def test_b2_dblbrace_strict_interior_and_comment_preserved() -> None:
    r"""B2：仅删外层花括号且零宽严格内点，``\footnote{{\em中文}}`` 保留 ``cjk_glue_fix`` 且保注释。"""
    assert apply_post_fixes(r"\footnote{{\em中文}}") == r"\footnote{\em 中文}"
    assert dblbrace_arg_fix("\\ref{ % keep\n{eq:1}}") == "\\ref % keep\n{eq:1}"


def test_b3_b10_tabular_source_order_rules_and_piece_flags() -> None:
    r"""B3/B10：表格内 ``\hline``/``\\[2pt]`` 后首格切出、chunk 按 ``span.start`` 排序且继承 ``p.flags``。"""
    cell_a = "This first cell contains a complete sentence to translate"
    cell_b = "Second cell inside multicolumn caption text here"
    src = (
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{tabular}{ll}\n"
        "\\hline\n"
        f"{cell_a} & $x$ \\\\[2pt]\n"
        f"\\multicolumn{{2}}{{c}}{{{cell_b}}} \\\\\n"
        "\\end{tabular}\n"
        "\\end{document}\n"
    )
    res = parse_tex(src)
    starts = [c.span.start for c in res.chunks]
    assert starts == sorted(starts)
    assert [c.context for c in res.chunks] == ["table_text", "multicolumn"]
    assert res.chunks[0].content == cell_a
    assert res.chunks[0].flags == SiteFlags.NONE
    assert reconstruct(res) == src

    # \hl 跨行包裹表格单元格时保留 IN_SOUL_CS，不被清零
    hl_src = (
        "\\documentclass{article}\\begin{document}\n"
        "\\hl{Lead prose before table.\n\n"
        "\\begin{tabular}{ll}\n"
        f"{cell_a} & $x$ \\\\\n"
        "\\end{tabular}}\n"
        "\\end{document}\n"
    )
    hl_res = parse_tex(hl_src)
    tt = next(c for c in hl_res.chunks if c.context == "table_text")
    assert tt.flags & SiteFlags.IN_SOUL_CS


def test_b4_literal_fence_closer_does_not_swallow_following_para() -> None:
    """B4：单独 ````` 落入 LITERAL 分支时仍闭合围栏，不得吞没后续段落。"""
    src = (
        "```c\nstatic unsigned long count = 12345;\n\n"
        "```\n\n"
        "This real prose paragraph after the fence must stay translatable.\n"
    )
    res = parse_tex(src)
    assert res.chunks[0].placeholders == ["[[VERB_1]]"]
    assert "real prose paragraph" in res.chunks[-1].content
    assert reconstruct(res) == src


def test_b6_frame_header_args_keep_in_env_args_flag() -> None:
    r"""B6：``\begin{frame}[fragile]{Slide Title $x=1$}`` 头参置位 ``IN_ENV_ARGS``，不注 ``\TlxMB``。"""
    src = (
        "\\documentclass{beamer}\\begin{document}\n"
        "\\begin{frame}[fragile]{Slide Title $x=1$}\n\n"
        "Body text paragraph long enough to be translated.\n"
        "\\end{frame}\n\\end{document}\n"
    )
    res = parse_tex(src)
    hdr = next(c for c in res.chunks if "Slide Title" in c.content)
    assert hdr.flags & SiteFlags.IN_ENV_ARGS
    marked = reconstruct(res, None, mark_seq0=0, math_id_start=1, en_atomic_tlxs=True)
    assert "{Slide Title $x=1$}" in marked
    assert r"\TlxMB{" not in marked
    assert r"\TlxSB{" in marked


def test_b7_pending_cs_flag_not_leaked_and_survives_opt_star() -> None:
    r"""B7：``\section`` 不向后续 ``{group}`` 泄漏 ``IN_MOVING_CTX``；``\hl[opt]{...}`` 跨段保持 ``IN_SOUL_CS``。"""
    src = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Title Text Here}{Plain paragraph words long enough to keep.}\n\n"
        "\\hl[yellow]{First highlighted paragraph long enough here.\n\n"
        "Second highlighted paragraph with $x=1$ inside.}\n"
        "\\end{document}\n"
    )
    res = parse_tex(src)
    plain = next(c for c in res.chunks if "Plain paragraph" in c.content)
    assert not (plain.flags & SiteFlags.IN_MOVING_CTX)
    second_hl = next(c for c in res.chunks if "Second highlighted" in c.content)
    assert second_hl.flags & SiteFlags.IN_SOUL_CS
    marked = reconstruct(res, None, mark_seq0=0, math_id_start=1, en_atomic_tlxs=True)
    assert r"\TlxMB{" not in marked


def test_b8_chunk_flags_propagate_to_math_mark() -> None:
    """B8：``chunk.flags`` 并入 ``ctx_entry`` 与 ``_math_chunk_unsafe``。"""
    res = ScanResult(
        protected_tex="[[CHUNK_0]]",
        vtex="\\hl{See $x$.}",
        pieces=[Piece(PieceKind.CHUNK_REF, Span(0, 13), "[[CHUNK_0]]")],
        chunks=[
            Chunk(
                0,
                "See [[MATH_1]].",
                "para",
                Span(0, 13),
                placeholders=["[[MATH_1]]"],
                flags=SiteFlags.IN_SOUL_CS,
            )
        ],
        ph_map={"[[MATH_1]]": "$x$"},
        macros=ScopeMacroTable(),
    )
    out = reconstruct(res, {0: "见 [[MATH_1]]。"}, mark_seq0=0, math_id_start=1)
    assert r"\TlxMB{" not in out


def test_b9_escaped_rbrace_ignored_in_brace_events() -> None:
    r"""B9：``\}`` 被跳过，不误弹栈导致 ``_open_cs`` 丢失外层 ``\hl``。"""
    assert list(_brace_events(r"\hl{foo\}bar")) == [("open", "hl")]
    assert _open_cs(r"\hl{foo\}bar") == frozenset({"hl"})


def test_b11_full_fence_allows_inner_single_backticks() -> None:
    """B11：``_FULL_FENCE`` 在同块内保护包含单反引号的完整代码围栏。"""
    src = (
        "Lead paragraph before fence block:\n"
        "```sh\n"
        "echo `date`\n"
        "```\n"
        "Tail prose paragraph here.\n"
    )
    res = parse_tex(src)
    (c,) = res.chunks
    assert c.placeholders == ["[[VERB_1]]"]
    assert res.ph_map["[[VERB_1]]"] == "```sh\necho `date`\n```"
    assert reconstruct(res) == src


def test_b12_make_snippet_expander_reuses_closure() -> None:
    """B12：``make_snippet_expander`` 构建单次展开器并可重复展开片段。"""
    res = parse_tex(r"Alpha paragraph with $x=1$ and more text here.")
    ph = res.chunks[0].placeholders[0]
    exp_en = make_snippet_expander(res)
    assert exp_en(f"A {ph}") == "A $x=1$"
    assert exp_en(f"B {ph}") == "B $x=1$"
