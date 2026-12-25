"""L0 ``core/texlog.py`` 四合一单遍 ``ParsedLog`` 全量契约测试（5+1 项不变量）。"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from texlate.core.texlog import (
    CTX_LINES,
    DOS_EPS_MAGIC,
    EOF_POP_WINDOW,
    MAX_ATTR_ERRORS,
    MAX_STORED_ERRORS,
    MAX_WARN_SAMPLES,
    POST_LINES,
    ParsedLog,
    is_runaway_output,
    parse_comp_log,
    parse_log_file,
    parse_log_text,
)

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------- 不变量 1: 排他栈 vs 含行栈
def test_invariant1_stack_before_vs_after_on_error_line() -> None:
    """首错行自身含 ``(``/``)`` 时：``stack_before``/``popped_before`` 排他，``stack_after``/``popped_after`` 含行。"""
    log = (
        "This is XeTeX, Version 3.141592653\n"
        "(./main.tex (./pre.tex) (./chap1.tex\n"
        "! Undefined control sequence. (./err_inline.tex) )\n"
        "l.12 \\bogus"
    )
    pl = parse_log_text(log)
    assert not pl.ok
    assert pl.engine_banner == "XeTeX"
    assert pl.n_errors == 1
    fe = pl.first_error
    assert fe is not None
    # 排他口径：错误行本身的 (./err_inline.tex) ) 不计入
    assert fe.stack_before == ("./main.tex", "./chap1.tex")
    assert fe.popped_before == ("./pre.tex",)
    # 含行口径：错误行自身打开并弹出 ./err_inline.tex，同时弹出 ./chap1.tex
    assert fe.stack_after == ("./main.tex",)
    assert fe.popped_after == ("./pre.tex", "./err_inline.tex", "./chap1.tex")
    # site_frames 双口径
    assert list(pl.site_frames(inclusive=False)) == [
        "./chap1.tex",
        "./main.tex",
        "./pre.tex",
    ]
    assert list(pl.site_frames(inclusive=True)) == [
        "./main.tex",
        "./chap1.tex",
        "./err_inline.tex",
        "./pre.tex",
    ]


# ---------------------------------------------------------------- 不变量 2: 多上下文窗口
def test_invariant2_context_windows_and_neighbor_truncation() -> None:
    """验证 ``ctx_after`` 截断于邻错、``ctx_block`` 8 行、``pre`` 4 行、``post`` 6 行、``ctx9_text`` 9 行。"""
    lines = [
        "pre0",
        "pre1",
        "pre2",
        "pre3",
        "No file T1cmr.fd.",
        "! LaTeX Error: File `fig1' not found.",
        "follow1",
        "follow2",
        "follow3",
        "follow4",
        "follow5",
        "follow6",
        "follow7",
        "I could not locate the file with any of these extensions:",
        ".png,.pdf,.jpg",
        "post2",
        "post3",
        "post4",
        "post5",
        "post6",
    ]
    pl = parse_log_text("\n".join(lines))
    fe = pl.first_error
    assert fe is not None
    expected_log_line = 6
    expected_ctx9 = CTX_LINES + 1
    assert fe.log_line == expected_log_line
    assert fe.pre == ("pre1", "pre2", "pre3", "No file T1cmr.fd.")
    assert len(fe.ctx_block) == CTX_LINES
    assert fe.ctx_block[0] == "! LaTeX Error: File `fig1' not found."
    assert len(fe.post) == POST_LINES
    assert fe.post[0].startswith("I could not locate")
    # ctx9_text 含错误行 + 8 后续行，恰够到 +8 行 graphicx errhelp
    ctx9_lines = fe.ctx9_text.splitlines()
    assert len(ctx9_lines) == expected_ctx9
    assert ctx9_lines[-1].startswith("I could not locate")
    assert len(fe.ctx_text.splitlines()) == CTX_LINES
    # ctx_after 不含错误行
    assert fe.ctx_after[0] == "follow1"
    assert len(fe.ctx_after) == CTX_LINES


def test_invariant2_ctx_after_truncates_at_next_error_line() -> None:
    """``ctx_after`` 在下一错误行处截断，防首错借用邻错 ``l.N``。"""
    log = (
        "! Emergency stop.\n"
        "some detail without line number\n"
        "! Undefined control sequence.\n"
        "l.99 \\neighbor"
    )
    pl = parse_log_text(log)
    expected_errs = 2
    expected_line = 99
    assert pl.n_errors == expected_errs
    first, second = pl.errors
    assert first.ctx_after == ("some detail without line number",)
    assert first.tex_line is None  # 未借用邻错 l.99
    assert second.tex_line == expected_line
    # 仅首错填充 pre/post/popped_*
    assert second.pre == ()
    assert second.post == ()
    assert second.popped_before == ()
    assert second.popped_after == ()


# ---------------------------------------------------------------- 不变量 3: 16 行 EOF runaway 窗
def test_invariant3_eof_pop_window() -> None:
    """``File ended while scanning`` 在 16 行内回溯最近弹栈文件；超窗或非 EOF 错不填。"""
    within = [
        "(./main.tex (./broken.tex",
        ")",
        *["filler"] * (EOF_POP_WINDOW - 1),
        "! File ended while scanning use of \\emph.",
    ]
    pl_in = parse_log_text("\n".join(within))
    assert pl_in.first_error is not None
    assert pl_in.first_error.eof_file == "./broken.tex"

    outside = [
        "(./main.tex (./broken.tex",
        ")",
        *["filler"] * EOF_POP_WINDOW,
        "! File ended while scanning use of \\emph.",
    ]
    pl_out = parse_log_text("\n".join(outside))
    assert pl_out.first_error is not None
    assert pl_out.first_error.eof_file is None

    non_eof = "(./main.tex (./ok.tex)\n! Undefined control sequence."
    pl_non = parse_log_text(non_eof)
    assert pl_non.first_error is not None
    assert pl_non.first_error.eof_file is None


# ---------------------------------------------------------------- 不变量 4: 9 类警告 + 归因 + 豁免
def test_invariant4_warning_classes_and_cjk_fffd_nullfont() -> None:
    """覆盖 9 类警告 + CJK/FFFD 码点细分 + 79 列折行 nullfont 豁免 + samples<=5 截断。"""
    n_overfull = 8
    n_cjk = 2
    n_misschar_gate = 4
    lines = [
        "(./main.tex",
        "Missing character: There is no 这 (U+8FD9) in font cmr10!",
        'Missing character: There is no 中 ("4E2D) in font cmr10!',
        "Missing character: There is no \ufffd (U+FFFD) in font cmr10!",
        "Missing character: There is no X (U+0058) in font cmr10!",
        # 79 列折行 nullfont（应归 missing_glyph_nullfont，不入红线/gate）
        "Missing character: There is no Y (U+0059)",
        "    in font nullfont!",
        "LaTeX Warning: Citation `foo' on page 1 undefined on input line 10.",
        "LaTeX Warning: Reference `sec:1' on page 1 undefined on input line 11.",
        "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.",
        "LaTeX Font Warning: Font shape `OT1/cmr/bx/sc' undefined",
        "LaTeX Warning: File `missing.png' not found on input line 20.",
        *[
            f"Overfull \\hbox ({i}.0pt too wide) in paragraph"
            for i in range(n_overfull)
        ],
        "Package foo Warning: something generic.",
        # 错误行本身不应落入 warning 分类器
        "! LaTeX Error: File `bad.sty' not found.",
    ]
    pl = parse_log_text("\n".join(lines))
    ws = pl.warnings
    assert ws.cjk_missing == n_cjk
    assert ws.by_class["missing_glyph_cjk"] == n_cjk
    assert ws.by_class["fffd_glyph"] == 1
    assert ws.by_class["missing_glyph"] == 1
    assert ws.by_class["missing_glyph_nullfont"] == 1
    assert ws.by_class["citation"] == 1
    assert ws.by_class["reference"] == 1
    assert ws.by_class["rerun"] == 1
    assert ws.by_class["font_subst"] == 1
    assert ws.by_class["file_not_found"] == 1
    assert ws.by_class["overfull"] == n_overfull
    assert ws.by_class["generic"] == 1
    assert len(ws.samples["overfull"]) == MAX_WARN_SAMPLES
    assert len(ws.hits["overfull"]) == MAX_WARN_SAMPLES
    assert ws.misschar_nullfont == 1
    assert ws.misschar_gate == n_misschar_gate
    assert not any("nullfont" in r for r in ws.redlines)
    assert any(r.startswith("missing_glyph_cjk:") for r in ws.redlines)
    assert any(r.startswith("fffd_glyph:") for r in ws.redlines)
    assert "missing_chars" in ws.engine_hits
    assert "fffd_glyph" in ws.engine_hits
    assert "missing_graphic" in ws.engine_hits
    assert "invalid_utf8" in ws.rules_hits
    assert "missing_char" in ws.rules_hits
    assert "overfull_hbox" in ws.rules_hits


def test_invariant4_invalid_utf8_producer_attribution(tmp_path: Path) -> None:
    """invalid_utf8 按产生者归因：系统 texmf 与 DOS-EPS 降 ``sys_hits``，工程源进红线。"""
    dos_eps = tmp_path / "legacy.eps"
    dos_eps.write_bytes(DOS_EPS_MAGIC + b"\x00" * 32)
    (tmp_path / "main.tex").write_text("x\n")

    sys_only = (
        "(/usr/share/texmf-dist/tex/latex/oldpkg/old.sty\n"
        "Invalid UTF-8 byte sequence detected\n"
        ")\n"
        "(./legacy.eps\n"
        "Invalid UTF-8 byte sequence detected\n"
        ")"
    )
    pl_sys = parse_log_text(sys_only, project_root=tmp_path)
    assert "invalid_utf8" not in pl_sys.warnings.engine_hits
    assert "invalid_utf8" not in pl_sys.warnings.rules_hits
    assert pl_sys.warnings.redlines == []
    assert "invalid_utf8@old.sty" in pl_sys.warnings.sys_hits
    assert "invalid_utf8@legacy.eps(dos-eps)" in pl_sys.warnings.sys_hits

    proj_log = "(./main.tex\nInvalid UTF-8 byte sequence detected\n)"
    pl_proj = parse_log_text(proj_log, project_root=tmp_path)
    assert "invalid_utf8" in pl_proj.warnings.engine_hits
    assert "invalid_utf8" in pl_proj.warnings.rules_hits
    assert any(r.startswith("invalid_utf8:") for r in pl_proj.warnings.redlines)


def test_invariant4_c0_sweep_exemption() -> None:
    """C0 测量扫掠（>=25 条严格升序 C0 缺字）豁免 ``misschar_gate`` 与 ``missing_chars``。"""
    sweep_count = 30
    sweep_lines = [
        f'Missing character: There is no ^^@ ("{cp:02X}) in font cmr10!'
        for cp in range(sweep_count)
    ]
    pl = parse_log_text("\n".join(sweep_lines))
    assert pl.warnings.misschar_sweep == sweep_count
    assert pl.warnings.misschar_gate == 0
    assert "missing_chars" not in pl.warnings.engine_hits
    assert "missing_char" not in pl.warnings.rules_hits


# ---------------------------------------------------------------- 不变量 5: 缺失 .log 防御
def test_invariant5_missing_and_non_regular_log_file(tmp_path: Path) -> None:
    """缺失/None/目录/NUL/FIFO 路径均显式返 ``log_missing=True`` 且不阻塞不抛错。"""
    assert parse_log_file(None).log_missing is True
    assert parse_log_file(tmp_path / "nope.log").log_missing is True
    assert parse_log_file(tmp_path).log_missing is True
    assert parse_log_file(str(tmp_path / "bad\x00.log")).log_missing is True

    if sys.platform != "win32":
        fifo = tmp_path / "pipe.log"
        os.mkfifo(fifo)
        pl_fifo = parse_log_file(fifo)
        assert pl_fifo.log_missing is True

    real_log = tmp_path / "ok.log"
    real_log.write_text("This is pdfTeX, Version 3.14\nOutput written on a.pdf.\n")
    pl_ok = parse_log_file(real_log)
    assert pl_ok.log_missing is False
    assert pl_ok.ok is True
    assert pl_ok.engine_banner == "pdfTeX"


# ---------------------------------------------------------------- 不变量 6: 截断上限与辅助 API
def test_invariant6_error_truncation_and_attribution_dict() -> None:
    """250 条错误：``n_errors=250``，``errors`` 截 200，``attribution_dict`` 错截 50。"""
    total_errs = 250
    log = "\n".join(
        f"./m.tex:{i + 1}: Undefined control sequence." for i in range(total_errs)
    )
    pl = parse_log_text(log)
    assert pl.n_errors == total_errs
    assert len(pl.errors) == MAX_STORED_ERRORS
    attr = pl.attribution_dict()
    assert attr["n_errors"] == total_errs
    err_hits = [h for h in attr["hits"] if h["kind"] == "error"]  # type: ignore[union-attr]
    assert len(err_hits) == MAX_ATTR_ERRORS


def test_append_driver_fatal_and_parse_comp_log() -> None:
    """``append_driver_fatal`` 同步更新 ``n_errors``/``errors``；``parse_comp_log`` 复用缓存。"""
    pl = parse_log_text("This is XeTeX, Version 3.14\n")
    assert pl.ok
    pl.append_driver_fatal(["xdvipdfmx:fatal: pdf_ref_obj(): passed invalid object."])
    assert not pl.ok
    assert pl.n_errors == 1
    assert pl.first_error is not None
    assert "xdvipdfmx:fatal:" in pl.first_error.head

    @dataclass
    class _FakeRes:
        log_text: str = ""
        log_path: Path | None = None
        stdout_tail: str = ""
        parsed_log: ParsedLog | None = None

    cached = _FakeRes(parsed_log=pl)
    assert parse_comp_log(cached) is pl

    uncached = _FakeRes(stdout_tail="! Boom\n")
    parsed = parse_comp_log(uncached)
    assert parsed.n_errors == 1
    assert parsed.first_error is not None
    assert parsed.first_error.head == "! Boom"


def test_is_runaway_output_both_arms() -> None:
    """``is_runaway_output`` 覆盖单调页洪闸与 vbox 密度闸。"""
    benign = "\n".join(
        f"Overfull \\vbox (10pt too high) detected while \\output is active\n[{i}]"
        for i in range(1, 41)
    )
    assert is_runaway_output(benign) is False

    vbox_flood = "\n".join(
        "Overfull \\vbox (10pt too high) detected while \\output is active"
        for _ in range(35)
    )
    assert is_runaway_output(vbox_flood) is True

    page_flood = " ".join(f"[{i}]" for i in range(1, 10_005))
    assert is_runaway_output(page_flood) is True
