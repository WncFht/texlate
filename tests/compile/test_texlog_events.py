r"""texlog 单遍事件流钉点。

- ``iter_log_events``：``stack``/``popped``/``inner``/``err`` 投影 ==
  逐行手工重放 oracle（``update_file_stack``+``patch_graphic_top``）。
- ``match_error_line``：三消费面同词素表（``^!``/``file:line:`` 双格式、
  Warning/``==>`` 复述排除、捕获面）。
- 栈口径守恒：logattr/loginfo 含行快照 vs logparse ``file_stack_at`` 排他
  口径——有意分歧逐面钉死。
"""

from __future__ import annotations

from texlate.compile.log.texlog import (
    iter_log_events,
    match_error_line,
    parse_log_text,
    patch_graphic_top,
    update_file_stack,
)


def _oracle(lines: list[str]) -> list[tuple]:
    """逐行手工重放——事件流投影的对照 oracle。"""
    stack: list[str | None] = []
    out = []
    for ln in lines:
        popped: list[str | None] = []
        update_file_stack(ln, stack, popped)
        patch_graphic_top(ln, stack)
        out.append(
            (
                tuple(stack),
                tuple(popped),
                next((s for s in reversed(stack) if s), None),
            )
        )
    return out


# ---------------------------------------------------------------- 事件流投影


def test_iter_events_eq_replay_oracle() -> None:
    lines = [
        "(./main.tex",
        "(./sub/a.tex",
        "Missing character: There is no ) in font nullfont!",
        "y ) (./fig,1.eps",
        "plain tail (nonfile",
        ")",
    ]
    oracle = _oracle(lines)
    for ev, (stack, popped, inner) in zip(iter_log_events(lines), oracle, strict=True):
        assert ev.stack == stack
        assert ev.popped == popped
        assert ev.inner == inner


def test_iter_events_err_field_eq_match_error_line() -> None:
    lines = ["(./a.tex", "! boom", "x.tex:5: LaTeX Warning: w", "./b.tex:7: bad"]
    errs = [ev.err for ev in iter_log_events(lines)]
    assert errs == [match_error_line(ln) for ln in lines]


def test_iter_events_popped_and_inner_on_pop_line() -> None:
    """``)`` 行内弹出进 ``popped``，``inner`` 取弹出后栈顶具名帧。"""
    lines = ["(./main.tex", "(./bad.tex", ")File ended tail", "! e"]
    evs = list(iter_log_events(lines))
    assert evs[2].popped == ("./bad.tex",)
    assert evs[2].inner == "./main.tex"
    assert evs[3].inner == "./main.tex"


def test_match_error_line_table() -> None:
    """双格式命中 + 非错误双腿排除 + 捕获面（与三消费面同词素）。"""
    hit = match_error_line("! Undefined control sequence.")
    assert hit is not None
    assert hit.head == "! Undefined control sequence."
    assert hit.tex_file is None
    assert hit.tex_line is None

    hit = match_error_line("./sub/a.tex:44: Undefined control sequence.")
    assert hit is not None
    assert (hit.tex_file, hit.tex_line) == ("./sub/a.tex", 44)

    # file:line: Warning 行同格式但非错误——n_errors==0 干净门不被击穿
    assert match_error_line("./f.tex:5: LaTeX Warning: w") is None
    assert match_error_line("./f.tex:5: Package foo Warning: w") is None
    # ``==> Fatal error occurred`` 汇总尾行——同一失败的复述
    assert match_error_line("./f.tex:5: ==> Fatal error occurred") is None
    # 普通行/缺空格 file:line: 畸形形
    assert match_error_line("plain line") is None
    assert match_error_line("./f.tex:5:missing space") is None
    assert match_error_line("Makefile:5: not a tex file") is None


# ---------------------------------------------------------------- 消费面口径钉点

_LATE_OPEN_LOG = "(./main.tex\n! err (./late.tex\n"


def test_stack_snapshot_semantics_pinned() -> None:
    """错误行自携 ``(`` 开帧：含行快照（stack_after）vs 排他栈（stack_before）。"""
    v = parse_log_text(_LATE_OPEN_LOG)
    assert v.first_error is not None
    assert v.first_error.stack_after == ("./main.tex", "./late.tex")
    assert v.first_error.stack_before == ("./main.tex",)


def test_logparse_popped_files_runaway() -> None:
    """runaway 排他口径：首错行前 ``)`` 弹出的真肇事件进 popped_before 与 eof_file。"""
    log = "(./main.tex\n(./bad.tex\n) pop\n! File ended while scanning use of \\x.\n"
    v = parse_log_text(log)
    assert v.first_error is not None
    assert v.first_error.stack_before == ("./main.tex",)
    assert v.first_error.popped_before == ("./bad.tex",)
    assert v.first_error.eof_file == "./bad.tex"


def test_parse_text_attr_warns_projection() -> None:
    """归因警告投影并进主遍——系统件源降级 sys_hits。"""
    log = (
        "(/usr/share/texmf-dist/tex/latex/old/pkg.sty\n"
        "Invalid UTF-8 byte sequence\n"
        ")\n"
        "(./main.tex\n"
        "! Undefined control sequence.\n"
    )
    v = parse_log_text(log, project_root=None)
    assert any("invalid_utf8@pkg.sty" in s for s in v.warnings.sys_hits)
