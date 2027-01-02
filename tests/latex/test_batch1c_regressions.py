r"""批次 1C 回归测试：prose_mine、tabular 四连修、dispatch/scanners 与跨段 dmath 标点。"""

from __future__ import annotations

from texlate.latex import parse_tex, reconstruct
from texlate.latex.model import Chunk, Piece, PieceKind, ScanResult, SiteFlags, Span
from texlate.latex.reconstruct import reconstruct_with_spans, validate_result
from texlate.latex.reconstruct.core import _push_with_dmath
from texlate.latex.segmenter.surface import build_dmath_meta
from texlate.latex.tables import CHUNK_MAX
from texlate.pipeline.config import chunk_db_id


def _doc(body: str, preamble: str = "") -> str:
    return (
        f"\\documentclass{{article}}\n{preamble}\\begin{{document}}\n"
        f"{body}\n\\end{{document}}\n"
    )


def test_oversized_chunk_arg_disjoint_spans_and_unique_ids() -> None:
    """超长 ``\\abstract``/``\\caption``/``\\footnote`` 切分后各子块拥有互不相交 Span。"""
    para = "This is a realistic sentence describing empirical evaluation results. " * 70
    assert len(para) > CHUNK_MAX

    # 纯文本超长 \abstract（单 LITERAL piece > CHUNK_MAX）
    min_parts = 2
    src_abs = _doc(f"\\abstract{{{para}}}")
    res_abs = parse_tex(src_abs)
    assert len(res_abs.chunks) >= min_parts
    assert len({(c.span.start, c.span.end) for c in res_abs.chunks}) == len(
        res_abs.chunks
    )
    assert len(
        {chunk_db_id("main.tex", c.span.start, c.span.end) for c in res_abs.chunks}
    ) == len(res_abs.chunks)
    for a, b in zip(res_abs.chunks, res_abs.chunks[1:], strict=False):
        assert a.span.end <= b.span.start
    assert reconstruct(res_abs) == src_abs

    # 含数学占位符的超长 \caption 与 \footnote（多 piece 混合）
    mixed = "Evaluating neural model quality with $x_i > 0$ on benchmark suites. " * 70
    for cmd in ("caption", "footnote"):
        src = _doc(f"\\{cmd}{{{mixed}}}")
        res = parse_tex(src)
        assert len(res.chunks) >= min_parts
        ids = {chunk_db_id("main.tex", c.span.start, c.span.end) for c in res.chunks}
        assert len(ids) == len(res.chunks)
        for a, b in zip(res.chunks, res.chunks[1:], strict=False):
            assert a.span.end <= b.span.start
        trans = {
            c.id: f"译文块{i} " + " ".join(c.placeholders)
            for i, c in enumerate(res.chunks)
        }
        out = reconstruct(res, trans)
        for i in range(len(res.chunks)):
            assert f"译文块{i}" in out
        assert reconstruct(res) == src


def test_tabular_after_math_cite_and_rule_row_flush() -> None:
    """``$x$``/``\\cite{k}``/``\\[2pt]`` 后表格单元格不因偏移丢失；行规则前尾格被切出。"""
    c_mid = "Following math cell text long enough to translate"
    c_cite = "Following cite cell text long enough to translate"
    c_bs = "Last cell before vertical spacing command here"
    c_rule = "Cell directly before midrule without double backslash"
    c_bot = "Cell directly before bottomrule without newline break"
    src = _doc(
        "\\begin{tabular}{ll}\n"
        "\\toprule\n"
        f"$x$ & {c_mid} \\\\[2pt]\n"
        f"\\cite{{ref1}} & {c_cite} \\\\\n"
        f"A & {c_bs} \\\\[2pt]\n"
        f"B & {c_rule}\n"
        "\\midrule\n"
        f"C & {c_bot}\n"
        "\\bottomrule\n"
        "\\end{tabular}\n"
    )
    res = parse_tex(src)
    contents = [c.content for c in res.chunks]
    for want in (c_mid, c_cite, c_bs, c_rule, c_bot):
        assert want in contents
    assert validate_result(res) == []
    assert reconstruct(res) == src


def test_tabular_reindex_rebinds_nested_ph_map_and_skips_reserved() -> None:
    """嵌套 ``tabular`` 位于后行、前有普通文本格时重排同步重绑 ``ph_map`` 且跳过保留槽。"""
    outer_cell = "First row plain prose cell before nested tabular environment"
    inner_cell = "Nested tabular inner cell prose long enough to extract"
    src = _doc(
        "[[CHUNK_1]]\n\n"
        "\\begin{tabular}{ll}\n"
        f"{outer_cell} & 1 \\\\\n"
        "\\begin{tabular}{l}\n"
        f"{inner_cell} \\\\\n"
        "\\end{tabular} & 2 \\\\\n"
        "\\end{tabular}\n"
    )
    res = parse_tex(src)
    warns = [
        w
        for w in validate_result(res)
        if w.code in ("orphan_chunk", "dangling_chunk_ref")
    ]
    assert warns == []
    assert reconstruct(res) == src
    # 译文替换必须分别落到对应单元格且无重复展开
    by_text = {c.content: c.id for c in res.chunks if c.context == "table_text"}
    assert outer_cell in by_text
    assert inner_cell in by_text
    zh = reconstruct(
        res, {by_text[outer_cell]: "外格译文", by_text[inner_cell]: "内格译文"}
    )
    assert zh.count("外格译文") == 1
    assert zh.count("内格译文") == 1
    # 保留槽位保持自身占位字面
    assert res.chunks[1].content == "[[CHUNK_1]]"


def test_tabular_inline_and_trailing_comments() -> None:
    """格内跨行注释不截断成半句；无换行尾部注释不丢弃 ``%`` 前文本。"""
    src_inline = _doc(
        "\\begin{tabular}{ll}\n"
        "Model accuracy % note\n"
        " on ImageNet dataset & 92.5 \\\\\n"
        "\\end{tabular}\n"
    )
    res_inline = parse_tex(src_inline)
    assert all("on ImageNet" not in c.content for c in res_inline.chunks)
    assert reconstruct(res_inline) == src_inline

    src_eof = _doc("\\begin{tabular}{l}\nTrailing cell prose before eof comment % note")
    res_eof = parse_tex(src_eof)
    assert any(
        c.content == "Trailing cell prose before eof comment" for c in res_eof.chunks
    )
    assert reconstruct(res_eof) == src_eof


def test_dispatch_resets_pending_flags_across_math_and_par() -> None:
    """``_pending_cs_flag``/``_in_env_args`` 不得跨 ``$x$`` 或空行泄漏到后续 ``{...}``。"""
    src = _doc(
        "\\section $x$ {Plain group after math shift must stay unmarked.}\n\n"
        "\\section\n\n"
        "{Plain group after paragraph break must stay unmarked.}\n\n"
        "\\begin{frame}\n\n"
        "{Frame body group after par break must not carry env args.}\n"
        "\\end{frame}\n"
    )
    res = parse_tex(src)
    c_math = next(c for c in res.chunks if "after math shift" in c.content)
    c_par = next(c for c in res.chunks if "after paragraph break" in c.content)
    c_frame = next(c for c in res.chunks if "Frame body group" in c.content)
    assert not (c_math.flags & SiteFlags.IN_MOVING_CTX)
    assert not (c_par.flags & SiteFlags.IN_MOVING_CTX)
    assert not (c_frame.flags & SiteFlags.IN_ENV_ARGS)


def test_expand_order_unclosed_quote_and_in_arg_mand() -> None:
    """展开组 ``assign`` 不抢跑 ``IfSetter``/``PAIR_BLOCK``、未闭引号回滚；``in_arg`` 下 ``\\endinput``/``\\input`` 不误吞 3 组。"""
    preamble = (
        "\\newif\\ifdraft\n"
        "\\newcommand{\\wrapset}{\\drafttrue=1 trailing prose words stay visible}\n"
        '\\newcommand{\\wrapq}{\\input"unclosed trailing prose words stay visible}\n'
    )
    src = _doc("\\wrapset \\wrapq and enough surrounding prose words.", preamble)
    res = parse_tex(src)
    joined = "\n".join(c.content for c in res.chunks)
    assert "trailing prose words stay visible" in joined
    assert not any("=1 trailing prose" in v for v in res.ph_map.values())
    assert reconstruct(res) == src

    # in_arg 下 \endinput (mand=0) 与 \input (mand=1) 不吞后续花括号组
    src_end = _doc(
        "\\caption{\\endinput {Alpha} {Beta} {Gamma} visible caption text here.}"
    )
    res_end = parse_tex(src_end)
    cap_end = next(c for c in res_end.chunks if c.context == "caption")
    assert "{Alpha}" in cap_end.content
    assert "{Beta}" in cap_end.content
    assert "{Gamma}" in cap_end.content

    src_inp = _doc(
        "\\caption{\\input{sec} {KeepOne} {KeepTwo} visible caption text here.}"
    )
    res_inp = parse_tex(src_inp)
    cap_inp = next(c for c in res_inp.chunks if c.context == "caption")
    assert "{KeepOne}" in cap_inp.content
    assert "{KeepTwo}" in cap_inp.content

    # 展开组内未闭合 \url| 回滚，不吞掉后续正文
    src_url = _doc(
        "\\uw and enough surrounding prose words.",
        "\\newcommand{\\uw}{\\url|unclosed trailing prose remains visible here}\n",
    )
    res_url = parse_tex(src_url)
    assert "unclosed trailing prose remains visible here" in "\n".join(
        c.content for c in res_url.chunks
    )
    assert reconstruct(res_url) == src_url


def test_expand_chunk_arg_spec_get_fallback() -> None:
    """展开组遇 ``CHUNK_ARG_SPEC`` 缺失但属 ``CHUNK_ARG_NAMES`` 的命令时不抛 ``KeyError``。"""
    import texlate.latex.segmenter.dispatch as dsp  # noqa: PLC0415

    saved = dsp.CHUNK_ARG_SPEC.pop("footnote")
    try:
        src = _doc(
            "\\fw and tail prose words.",
            "\\newcommand{\\fw}{\\footnote{Note text here}}\n",
        )
        res = parse_tex(src)
        assert "Note text here" in "\n".join(c.content for c in res.chunks)
    finally:
        dsp.CHUNK_ARG_SPEC["footnote"] = saved


def test_pending_dmath_passthrough_single_ws_and_stop_on_par() -> None:
    """跨单空格/单换行透传 ``pending_dmath`` 折标点并清中间水平空白，遇 ``\\n\\n`` 停止。"""
    from texlate.latex.gullet import ScopeMacroTable  # noqa: PLC0415

    dbody = r"\[ x = 1 \]"
    meta = build_dmath_meta(dbody)

    # 单空格透传并清理中间水平空白
    segs: list[str] = []
    sps: list[dict[int, tuple[int, int]]] = []
    pend, pidx = _push_with_dmath(
        segs, sps, None, -1, dbody, {}, (meta, len(dbody) - meta.punct_insert_pos)
    )
    pend, pidx = _push_with_dmath(segs, sps, pend, pidx, "   ", {}, None)
    _push_with_dmath(segs, sps, pend, pidx, "，其中 $x$ 为正。", {}, None)
    assert "".join(segs) == r"\[ x = 1, \]其中 $x$ 为正。"

    # 累计两个换行（跨段）停止透传
    segs2: list[str] = []
    sps2: list[dict[int, tuple[int, int]]] = []
    pend2, pidx2 = _push_with_dmath(
        segs2, sps2, None, -1, dbody, {}, (meta, len(dbody) - meta.punct_insert_pos)
    )
    pend2, pidx2 = _push_with_dmath(segs2, sps2, pend2, pidx2, "\n", {}, None)
    pend2, pidx2 = _push_with_dmath(segs2, sps2, pend2, pidx2, "\n", {}, None)
    assert pend2 is None
    _push_with_dmath(segs2, sps2, pend2, pidx2, "，新段落。", {}, None)
    assert "".join(segs2) == dbody + "\n\n，新段落。"

    # 端到端 Piece 级：CHUNK_REF + LITERAL("\n") + CHUNK_REF
    res = ScanResult(
        protected_tex="[[CHUNK_0]]\n[[CHUNK_1]]",
        vtex=f"Intro {dbody}\nNext words.",
        pieces=[
            Piece(PieceKind.CHUNK_REF, Span(0, 10), "[[CHUNK_0]]"),
            Piece(PieceKind.LITERAL, Span(10, 11), "\n"),
            Piece(PieceKind.CHUNK_REF, Span(11, 22), "[[CHUNK_1]]"),
        ],
        chunks=[
            Chunk(
                0,
                "Intro [[DMATH_1]]",
                "para",
                Span(0, 10),
                placeholders=["[[DMATH_1]]"],
            ),
            Chunk(1, "Next words.", "para", Span(11, 22)),
        ],
        ph_map={"[[DMATH_1]]": dbody},
        macros=ScopeMacroTable(),
        ph_meta={"[[DMATH_1]]": meta},
    )
    zh, spans = reconstruct_with_spans(res, {0: "考虑 [[DMATH_1]]", 1: "，其中 $x$。"})
    assert zh == r"考虑 \[ x = 1, \]" + "\n其中 $x$。"
    assert zh[spans[1][0] : spans[1][1]] == "其中 $x$。"
