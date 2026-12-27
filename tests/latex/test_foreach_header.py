r"""PGF/TikZ/PGFPlots ``\foreach`` 循环头保护回归测试。

验证 ``\foreach``/``\pgfplotsforeachungrouped`` 的循环头（变量表、可选
``[options]``、``in`` 关键字与 ``{<list>|\cs}``）整体收为 ``[[CMD_n]]``，
不误落为散文 chunk，同时保留循环体内的 ``\caption``/正文等可译内容。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from conftest import ART, DOC

from texlate.latex import parse_tex, reconstruct, validate_result

if TYPE_CHECKING:
    from texlate.latex.model import ScanResult


def _parse_checked(tex: str) -> ScanResult:
    """解析并校验公共不变式：``reconstruct(res) == tex`` 与 ``validate_result == []``。"""
    res = parse_tex(tex)
    assert validate_result(res) == [], f"validate_result 告警：{validate_result(res)}"
    assert reconstruct(res) == tex
    return res


def _cmd_bodies(res: ScanResult) -> list[str]:
    """提取 ``[[CMD_*]]`` 占位符对应的原文切片。"""
    return [v for k, v in res.ph_map.items() if k.startswith("[[CMD_")]


def test_foreach_figure_loop_header_protected_and_captions_kept() -> None:
    r"""复现 2503.04715v7：循环头不进 chunk，体内 ``\caption`` 完整保留。"""
    body = r"""
\foreach \fA/\iA/\fB/\iB in {
  ND_214663680_4000000000_3D_convex/0/ND_214663680_11400000000_3D_convex/1,
  ND_214663680_20000000000_3D_convex/2/ND_214663680_100000000000_3D_convex/3,
  ND_1073741824_56900000000_3D_convex/16/ND_1073741824_100000000000_3D_convex/17
}{
  \pgfmathparse{int(\iA+1)} \let\iAa=\pgfmathresult
  \pgfmathparse{int(\iB+1)} \let\iBb=\pgfmathresult

  \begin{figure}[h!]
    \centering
    \begin{subfigure}[t]{0.48\textwidth}
      \centering
      \includegraphics[trim=0 0 0 100,clip,width=\linewidth]{convex_plots_3d/\fA.pdf}
      \caption{Model \iAa}
      \label{fig:convex_\iA}
    \end{subfigure}
    \hfill
    \begin{subfigure}[t]{0.48\textwidth}
      \centering
      \includegraphics[trim=0 0 0 100,clip,width=\linewidth]{convex_plots_3d/\fB.pdf}
      \caption{Model \iBb}
      \label{fig:convex_\iB}
    \end{subfigure}
    \caption{Illustration of Hyperparameter Configuration Spaces for Models \iAa\ and \iBb.}
    \label{fig:convex_\iA_\iB}
  \end{figure}
}
"""
    res = _parse_checked(ART % (r"\usepackage{pgffor}" + "\n", body))
    contents = [c.content for c in res.chunks]
    assert not any("\\foreach" in s or "ND_214663680" in s for s in contents), (
        f"foreach 循环头泄漏进 chunk：{contents}"
    )
    assert any(
        b.startswith(r"\foreach \fA/\iA/\fB/\iB in {") and b.endswith("}")
        for b in _cmd_bodies(res)
    )
    assert any("Model \\iAa" in s for s in contents)
    assert any("Model \\iBb" in s for s in contents)
    assert any(
        "Illustration of Hyperparameter Configuration Spaces" in s for s in contents
    )


def test_foreach_options_comments_and_nested_braces() -> None:
    r"""带 ``[options]``、``%`` 注释与嵌套花括号的循环头同样整体保护。"""
    body = r"""
\foreach \x/\y [count=\i, evaluate=\x as \z using {int(\x+1)}] in {
  alpha_item/{one,two}, % comment with } brace
  beta_item/{three,four}
}{
  \begin{figure}
    \includegraphics{figs/\x.pdf}
    \caption{Nested plot for \y.}
  \end{figure}
}
"""
    res = _parse_checked(ART % (r"\usepackage{pgffor}" + "\n", body))
    contents = [c.content for c in res.chunks]
    assert not any("alpha_item" in s or "\\foreach" in s for s in contents)
    assert any("Nested plot for \\y." in s for s in contents)
    assert any(b.startswith(r"\foreach \x/\y [count=") for b in _cmd_bodies(res))


def test_foreach_macro_list_and_pgfplots_variant() -> None:
    r"""宏名列表形 ``\foreach \x in \mylist`` 与 ``\pgfplotsforeachungrouped``。"""
    body = r"""
\foreach \x in \mylist {
  \begin{figure}
    \caption{Macro list item \x.}
  \end{figure}
}

\pgfplotsforeachungrouped \a/\b in {
  run_alpha_long_name/0,
  run_beta_long_name/1
}{
  \begin{figure}
    \caption{PGFPlots item \a.}
  \end{figure}
}
"""
    res = _parse_checked(DOC % body)
    contents = [c.content for c in res.chunks]
    assert not any(
        "\\foreach" in s or "run_alpha_long_name" in s or "\\pgfplotsforeach" in s
        for s in contents
    )
    assert any(b == r"\foreach \x in \mylist" for b in _cmd_bodies(res))
    assert any(
        b.startswith(r"\pgfplotsforeachungrouped \a/\b in {") for b in _cmd_bodies(res)
    )
    assert any("Macro list item \\x." in s for s in contents)
    assert any("PGFPlots item \\a." in s for s in contents)


def test_foreach_body_prose_preserved() -> None:
    r"""循环体内的真实散文段不被吞掉。"""
    body = r"""
\foreach \k in {first_key_name, second_key_name}{
  This is a genuine explanatory paragraph inside the loop body for readers.
}
"""
    res = _parse_checked(DOC % body)
    contents = [c.content for c in res.chunks]
    assert not any("first_key_name" in s or "\\foreach" in s for s in contents)
    assert any(
        "genuine explanatory paragraph inside the loop body" in s for s in contents
    )


def test_foreach_inside_macro_group_protected() -> None:
    r"""宏展开组内（``grpscan`` 路径）的 ``\foreach`` 循环头同样保护。"""
    body = r"""
\newcommand{\plotloop}{\foreach \x/\y in {long_alpha_name/0, long_beta_name/1}{\includegraphics{\x.pdf}} Explanatory text after the loop.}
\plotloop
"""
    res = _parse_checked(DOC % body)
    contents = [c.content for c in res.chunks]
    assert not any("long_alpha_name" in s or "\\foreach" in s for s in contents)
    assert any("Explanatory text after the loop." in s for s in contents)
    assert any(
        b == r"\foreach\x/\y in {long_alpha_name/0, long_beta_name/1}"
        for b in _cmd_bodies(res)
    )


def test_foreach_non_loop_and_unbalanced_fall_back_safely() -> None:
    r"""非循环句式或括号失衡时安全回落，不吞掉后续段落。"""
    body = r"""
\foreach some plain descriptive words without a valid loop header.

\foreach \x in {unclosed_item_name

Following paragraph after unbalanced foreach must still be segmented cleanly.
"""
    res = _parse_checked(DOC % body)
    contents = [c.content for c in res.chunks]
    assert any("Following paragraph after unbalanced foreach" in s for s in contents)


def test_foreach_mixed_bracket_brace_options() -> None:
    r"""``[options]`` 内嵌套 ``{...}`` 含 ``]``（``[a={foo]bar}]``）不提前闭合。"""
    body = r"""
\foreach \x [a={foo]bar}, evaluate=\x as \y using {(\x+1)}] in {
  mixed_alpha_item,
  mixed_beta_item
}{
  \begin{figure}
    \caption{Mixed delimiter caption \x.}
  \end{figure}
}

\newcommand{\mixedloop}{\foreach \x [a={foo]bar}] in {grp_mixed_one, grp_mixed_two}{\includegraphics{\x.pdf}} Text after mixed loop.}
\mixedloop
"""
    res = _parse_checked(ART % (r"\usepackage{pgffor}" + "\n", body))
    contents = [c.content for c in res.chunks]
    assert not any(
        "mixed_alpha_item" in s or "grp_mixed_one" in s or "foo]bar" in s
        for s in contents
    )
    assert any("Mixed delimiter caption \\x." in s for s in contents)
    assert any("Text after mixed loop." in s for s in contents)
    assert any(
        b.startswith(r"\foreach \x [a={foo]bar}") and b.endswith("}")
        for b in _cmd_bodies(res)
    )
    assert any(
        b == r"\foreach\x[a={foo]bar}] in {grp_mixed_one, grp_mixed_two}"
        for b in _cmd_bodies(res)
    )


def test_foreach_unclosed_list_stops_at_paragraph_with_stray_brace() -> None:
    r"""未闭合 ``{`` 后跨空行遇含 ``}`` 的段落时，主路径与组内路径均须中止。"""
    body = r"""
\foreach \x in {unclosed_alpha_item

Paragraph with stray closing brace } must remain translatable prose.

\newcommand{\badloop}{\foreach \x in {grp_unclosed_item

Stray brace } in group paragraph.}
\badloop
"""
    res = _parse_checked(DOC % body)
    contents = [c.content for c in res.chunks]
    assert any(
        "Paragraph with stray closing brace" in s and "translatable prose" in s
        for s in contents
    )
    assert not any(
        "unclosed_alpha_item" in b and "stray closing brace" in b
        for b in _cmd_bodies(res)
    )
    assert not any("grp_unclosed_item" in b for b in _cmd_bodies(res))


def test_foreach_makeatletter_at_prefixed_list_macro() -> None:
    r"""``\makeatletter`` 下 ``\@mylist`` 列表宏在主路径与组内路径均受保护。"""
    body = r"""
\makeatletter
\foreach \x in \@mylist {
  \begin{figure}
    \caption{Main at-macro item \x.}
  \end{figure}
}

\newcommand{\atloop}[1]{\foreach \x in #1{\includegraphics{\x.pdf}} Text after at-macro loop.}
\atloop{\@mylist}
\makeatother
"""
    res = _parse_checked(DOC % body)
    contents = [c.content for c in res.chunks]
    assert not any("\\foreach" in s or "\\@mylist" in s for s in contents)
    assert any("Main at-macro item \\x." in s for s in contents)
    assert any("Text after at-macro loop." in s for s in contents)
    assert any(b == r"\foreach \x in \@mylist" for b in _cmd_bodies(res))
    assert any(b == r"\foreach\x in \@mylist" for b in _cmd_bodies(res))


def test_foreach_backslash_newline_blank_line_aborts() -> None:
    r"""``[options]`` 内单个 ``\`` 紧跟空行时不得跳过段落边界检查。"""
    body = "\\foreach \\x [opt=\\\n\n] in {should_not_swallow}{\n  Prose after broken opt.\n}\n"
    res = _parse_checked(DOC % body)
    assert not any("should_not_swallow" in b for b in _cmd_bodies(res))
    assert any("Prose after broken opt." in c.content for c in res.chunks)
