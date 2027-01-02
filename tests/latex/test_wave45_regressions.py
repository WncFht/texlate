r"""Wave 4.5 对抗审查回归钉版（``B1..B10`` + ``_KEY_TOKEN_RX`` ASCII 守卫）。"""

from __future__ import annotations

from texlate.latex.api import parse_tex
from texlate.latex.argspec import compile_xparse
from texlate.latex.cursor import SliceCursor, read_args
from texlate.latex.mouth import Mouth
from texlate.latex.segmenter.tail_scan import (
    scan_tex_tail,
    scan_tikz_tail,
    scan_tikz_tail_cursor,
)


def _doc(body: str, preamble: str = "") -> str:
    return (
        f"\\documentclass{{article}}\n{preamble}\\begin{{document}}\n"
        f"{body}\n\\end{{document}}\n"
    )


def test_b1_b2_bridge_close_reexpands_and_preserves_siblings() -> None:
    r"""B1/B2：未尾吸的 ``\bar``/``\iftrue`` 须经 ``next_expanded`` 重展开；非尾吸不误吞。"""
    r1 = parse_tex(
        _doc(
            "Prefix prose before \\foo{x}\\bar and trailing prose words here.",
            "\\newcommand{\\foo}[1]{#1}\n\\newcommand{\\bar}{EXPANDEDBAR}\n",
        )
    )
    assert "EXPANDEDBAR" in "\n".join(c.content for c in r1.chunks)

    r2 = parse_tex(
        _doc(
            "Lead prose \\a\\def\\c{1}{world visible words stay here} tail prose.",
            "\\newcommand{\\a}{\\unknownx}\n",
        )
    )
    assert "world visible words stay here" in r2.vtex
    assert "world visible words stay here" in "\n".join(c.content for c in r2.chunks)


def test_b3_env_scan_skip_missing_input_preserves_mark_stack() -> None:
    r"""B3：未闭合环境内含 ``\input{missing}`` 不清空外层回滚栈，后续正文不蒸发。"""
    r = parse_tex(
        _doc(
            "\\begin{equation}\n\\input{missing_file_xyz}\nx = 1\n"
            "Following paragraph prose must remain completely visible here."
        )
    )
    assert "Following paragraph prose" in "\n".join(c.content for c in r.chunks)


def test_b4_tail_scan_num_unit_and_count_constraints() -> None:
    r"""B4：``_scan_num`` 需数字、``_scan_unit`` 边界防越界/小写词缀、``count`` 不吞单位。"""
    assert scan_tex_tail(". foo", 0, "dimen") is None
    assert scan_tex_tail("1. foo", 0, "dimen") == 1
    assert scan_tex_tail("10 true insight", 0, "dimen") == len("10")
    assert scan_tex_tail("1filll", 0, "dimen") == len("1filll")
    assert scan_tex_tail("=-1 Questionable", 0, "count") == len("=-1")
    # 兼容既有实证：10ptReceived 仍收 10pt 留 Received
    assert scan_tex_tail("=10ptReceived", 0, "dimen") == len("=10pt")


def test_b5_tikz_opt_before_brace_and_cursor_unification() -> None:
    r"""B5：``\tikz[opt]{...}`` 不误判为裸路径；游标版统一复用 ``scan_tikz_tail``。"""
    assert scan_tikz_tail("[node distance=1cm]{\\node{hi};}", 0) is None
    toks = list(Mouth("[node distance=1cm]{\\node{hi};}", 0))
    cur = SliceCursor(toks, ["[node distance=1cm]{\\node{hi};}"])
    assert scan_tikz_tail_cursor(cur, 0, 0) is None


def test_b6_boundary_and_cond_macro_in_arg_no_overeat() -> None:
    r"""B6：``in_arg`` 下 ``\centering`` 与 0 参条件宏不默认吞 3 组花括号。"""
    r1 = parse_tex(
        _doc(
            "\\begin{figure}\\caption{\\centering {\\bf Main result.} "
            "Detailed explanation text here.}\\end{figure}"
        )
    )
    assert "Main result." in "\n".join(c.content for c in r1.chunks)

    r2 = parse_tex(
        _doc(
            "\\newcommand{\\mycond}{\\relax}\n"
            "\\caption{\\mycond {Visible caption prose stays outside macro.}}"
        )
    )
    assert "Visible caption prose" in "\n".join(c.content for c in r2.chunks)


def test_b7_mand_and_embel_stop_on_rbrace_and_mathshift() -> None:
    r"""B7：``read_args(strict=False)`` 不把 ``}`` 或 ``$`` 当单 token 实参；``e{^_}`` 回滚触发符。"""
    cur_m = SliceCursor(list(Mouth("} rest", 0)), ["} rest"])
    res_m = read_args(cur_m, compile_xparse("m"), strict=False)
    assert res_m.matched is False
    assert cur_m.pos == 0

    cur_d = SliceCursor(list(Mouth("$x$", 0)), ["$x$"])
    res_d = read_args(cur_d, compile_xparse("m"), strict=False)
    assert res_d.matched is False
    assert cur_d.pos == 0

    cur_e = SliceCursor(list(Mouth("^\\top tail", 0)), ["^\\top tail"])
    res_e = read_args(cur_e, compile_xparse("e{^_}"), strict=False)
    assert res_e.args[0].present is False
    assert cur_e.pos == 0


def test_b8_expand_opaque_carve_preserves_tail_tokens() -> None:
    r"""B8：展开组内 opaque 宏 carve 散文参后保留后续 key/keyval 尾 token。"""
    preamble = "\\makeatletter\n\\def\\pairkv#1{\\@store{#1}}\n\\makeatother\n"
    body = (
        "\\newcommand{\\wrap}{\\pairkv{This is a sufficiently long prose sentence.}"
        "{k=v}}\n\\wrap Tail prose words follow here."
    )
    r = parse_tex(_doc(body, preamble))
    assert any("k=v" in v for v in r.ph_map.values())
    assert "k=v" not in "\n".join(c.content for c in r.chunks)


def test_b9_expand_fallback_verbatim_and_chunk_arg() -> None:
    r"""B9：展开组内 ``verbatim`` 保真定界；非 ``CHUNK_ARG_NAMES`` 的 ``chunk-arg`` 留出可译参。"""
    preamble = (
        "\\newcommand{\\vwrap}{\\nolinkurl|a+b=c| trailing prose words}\n"
        "\\newcommand{\\mwrap}{\\multicolumn{2}{c}{Header cell prose text}}\n"
    )
    r = parse_tex(_doc("\\vwrap and \\mwrap and enough surrounding words.", preamble))
    assert any("\\nolinkurl|a+b=c|" in v for v in r.ph_map.values())
    joined = "\n".join(c.content for c in r.chunks)
    assert "Header cell prose text" in joined


def test_b10_expand_order_box_ifsetter_and_nested_math_textarg() -> None:
    r"""B10：``\% = 0.95`` 不被 ``assign`` 吞、``\hbox to``/``IfSetter`` 正确分派、``\text{$...$}`` 不劈断。"""
    preamble = (
        "\\newif\\ifdraft\n"
        "\\newcommand{\\pctwrap}{95\\% = 0.95 and enough trailing words here}\n"
        "\\newcommand{\\boxwrap}{\\hbox to 2cm{Hello box text inside}}\n"
        "\\newcommand{\\setwrap}{\\drafttrue {Hello world after setter}}\n"
        "\\newcommand{\\mathwrap}{$x \\text{ for $y>0$}$ after math words}\n"
    )
    r = parse_tex(
        _doc(
            "\\pctwrap \\boxwrap \\setwrap \\mathwrap and tail prose words.",
            preamble,
        )
    )
    joined = "\n".join(c.content for c in r.chunks)
    assert "95\\% = 0.95" in joined
    assert "Hello box text inside" in joined
    assert "Hello world after setter" in joined
    assert "after math words" in joined
    assert any(
        "x \\text{ for $y>0$}$" in v or "x \\text" in v for v in r.ph_map.values()
    )


def test_key_token_rx_ascii_guard() -> None:
    r"""``_KEY_TOKEN_RX`` 限定 ASCII，不误吞 ``{中文}``/``[附录]``。"""
    from texlate.latex.segmenter.prose_mine import _kv_list_shaped  # noqa: PLC0415

    assert not _kv_list_shaped("中文", 0, 2)
    assert not _kv_list_shaped("附录", 0, 2)
    assert _kv_list_shaped("key=val", 0, 7)
