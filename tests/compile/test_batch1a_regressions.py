"""Batch 1A regression tests for core/ and compile/ bug fixes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from texlate.compile.engine.hjfy import HjfyPdflatexEngine
from texlate.compile.engine.route import prepare_build, route_project
from texlate.compile.engine.xelatex import InjectRejectError, _adapt_xetex_text
from texlate.compile.fix import ops_layout, ops_pkg, shims, slotrev
from texlate.compile.fix.types import FixContext
from texlate.compile.log.taxonomy import err_candidates
from texlate.compile.log.texlog import LogErrorRecord, ParsedLog
from texlate.compile.project.graph import ProjectGraph, deps_diff
from texlate.compile.project.layout import _wrap_args
from texlate.compile.project.preamble import _balance_or_fallback, _def_body_spans
from texlate.compile.project.transcode import _sanitize_ps_comments
from texlate.core.texscan import BEGIN_DOC_RX, TexMask, iter_depth, iter_depth0

if TYPE_CHECKING:
    from pathlib import Path


class _NoopEngine:
    """Minimal Engine stub for unit-testing fix operators."""

    name = "hjfy-pdflatex"
    family = "pdftex"

    def probe_file(self, _name: str) -> str | None:
        return None

    def install_file(self, _name: str, *, font_related: bool = False) -> bool:
        _ = font_related
        return False


def _ctx(
    wdir: Path, *, err_head: str = "", err_ctx: str = "", err_cat: str | None = None
) -> FixContext:
    return FixContext(
        wdir=wdir,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
        err_head=err_head,
        err_ctx=err_ctx,
        err_cat=err_cat,
    )


def test_ops_pkg_option_clash_merge_single_pkg_and_newlines(tmp_path: Path) -> None:
    """Multi-package loads stay untouched; commented loads flatten newlines and break same-line code."""
    eng = _NoopEngine()

    multi = tmp_path / "multi"
    multi.mkdir()
    orig_multi = (
        "\\documentclass{article}\n"
        "\\usepackage[opts]{graphicx,xcolor,amsmath}\n"
        "\\usepackage[table]{xcolor}\n"
        "\\begin{document}x\\end{document}\n"
    )
    (multi / "main.tex").write_text(orig_multi, encoding="utf-8")
    assert not ops_pkg.option_clash_merge(_ctx(multi), eng, "xcolor").applied  # type: ignore[arg-type]
    assert (multi / "main.tex").read_text(encoding="utf-8") == orig_multi

    single = tmp_path / "single"
    single.mkdir()
    (single / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage[dvipsnames]{xcolor}\n"
        "\\usepackage[\n  table\n]{xcolor}\\usepackage{hyperref}\n"
        "\\begin{document}x\\end{document}\n",
        encoding="utf-8",
    )
    res = ops_pkg.option_clash_merge(_ctx(single), eng, "xcolor")  # type: ignore[arg-type]
    assert res.applied
    out = (single / "main.tex").read_text(encoding="utf-8")
    assert "\\usepackage[dvipsnames,table]{xcolor}" in out
    assert (
        "% texlate: merged into earlier load: \\usepackage[   table ]{xcolor}\n\\usepackage{hyperref}"
        in out
    )


def test_ops_pkg_minted_frozencache_and_cite_retire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``frozencache=true`` strips cleanly; ``cite`` retirement keeps same-line code and flattens newlines."""
    eng = _NoopEngine()
    monkeypatch.setattr(ops_pkg, "find_tool", lambda _name: "/usr/bin/pygmentize")

    m_dir = tmp_path / "minted"
    m_dir.mkdir()
    (m_dir / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage[frozencache=true]{minted}\n"
        "\\usepackage[frozencache = true , outputdir=out]{minted}\n"
        "\\begin{document}x\\end{document}\n",
        encoding="utf-8",
    )
    assert ops_pkg.minted_frozencache(_ctx(m_dir), eng, None).applied  # type: ignore[arg-type]
    mout = (m_dir / "main.tex").read_text(encoding="utf-8")
    assert "[=true]" not in mout
    assert "\\usepackage[]{minted}" in mout
    assert "\\usepackage[outputdir=out]{minted}" in mout

    c_dir = tmp_path / "cite"
    c_dir.mkdir()
    (c_dir / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage{natbib}\n"
        "\\usepackage[\n  sort\n]{cite}\\usepackage{hyperref}\n"
        "\\begin{document}x\\end{document}\n",
        encoding="utf-8",
    )
    ctx = _ctx(c_dir, err_head="Command \\@citex already defined")
    assert ops_pkg.cite_natbib_clash_retire(ctx, eng, None).applied  # type: ignore[arg-type]
    cout = (c_dir / "main.tex").read_text(encoding="utf-8")
    assert (
        "% texlate: retired (natbib clash) \\usepackage[   sort ]{cite}\n\\usepackage{hyperref}"
        in cout
    )


def test_ops_layout_float_h_demote_and_tabular_stack(tmp_path: Path) -> None:
    """``float_big_h_demote`` preserves kv options; ``tabular_overfull_fit`` pairs nested/spaced tabulars."""
    eng = _NoopEngine()

    h_dir = tmp_path / "hfloat"
    h_dir.mkdir()
    (h_dir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{listing}[caption=Hello]\nx\n\\end{listing}\n"
        "\\begin{figure}[H]a\\end{figure}\n"
        "\\begin{algocf}[ !H ]b\\end{algocf}\n"
        "\\begin{algorithm*}[H]c\\end{algorithm*}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    assert ops_layout.float_big_h_demote(_ctx(h_dir), eng, None).applied  # type: ignore[arg-type]
    hout = (h_dir / "main.tex").read_text(encoding="utf-8")
    assert "\\begin{listing}[caption=Hello]" in hout
    assert "\\begin{figure}[htbp]a\\end{figure}" in hout
    assert "\\begin{algocf}[htbp]b\\end{algocf}" in hout
    assert "\\begin{algorithm*}[htbp]c\\end{algorithm*}" in hout

    t_dir = tmp_path / "tab"
    t_dir.mkdir()
    (t_dir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{table}\n"
        "\\resizebox{1cm}{!}{x}\n"
        "\\begin {tabular}{c}\n"
        "\\begin{tabular}{c}inner\\end{tabular}\n"
        "\\end {tabular}\n"
        "\\resizebox{\\linewidth}{!}{\\begin{tabular}{c}skip\\end{tabular}}\n"
        "\\begin{tabular}{c}second\\end{tabular}\n"
        "\\end{table}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    res = ops_layout.tabular_overfull_fit(_ctx(t_dir), eng, None)  # type: ignore[arg-type]
    assert res.applied
    assert res.detail == "fitted 2 tabulars"
    tout = (t_dir / "main.tex").read_text(encoding="utf-8")
    assert tout.count("\\resizebox{\\ifdim\\width>\\linewidth") == 2  # noqa: PLR2004
    assert "\\resizebox{\\linewidth}{!}{\\begin{tabular}{c}skip\\end{tabular}}" in tout
    assert "\\begin{tabular}{c}inner\\end{tabular}\n\\end {tabular}}" in tout


def test_iter_depth_unmatched_close_and_escaped_backslash() -> None:
    """Unmatched ``}`` clamps at 0; ``\\\\begin{document}`` is skipped while following real ones stay."""
    vis = "} \\\\begin{document} \\\\\\begin{document} \\begin{document}"
    hits = [(m.start(), d) for m, d in iter_depth(BEGIN_DOC_RX, vis)]
    assert len(hits) == 2  # noqa: PLR2004
    assert all(d == 0 for _, d in hits)
    assert vis[hits[0][0] - 2 : hits[0][0]] == "\\\\"
    assert len(list(iter_depth0(BEGIN_DOC_RX, vis))) == 2  # noqa: PLR2004


def test_sanitize_ps_comments_cr_only_eps_preserves_binary() -> None:
    """Classic Mac CR-only EPS transcodes Latin-1 comments without corrupting ``%%BeginBinary``."""
    raw = (
        b"%!PS-Adobe-3.0 EPSF-3.0\r"
        b"%%Title: caf\xe9\r"
        b"%%BeginBinary: 6\r"
        b"%\xff\xfe\x80\x0c!\r"
        b"%%EndBinary\r"
        b"showpage\r"
    )
    out = _sanitize_ps_comments(raw)
    assert b"%%Title: caf\xc3\xa9\r" in out
    assert b"%%BeginBinary: 6\r%\xff\xfe\x80\x0c!\r%%EndBinary\r" in out
    assert b"\n" not in out


def test_xelatex_adapt_preserves_bom_magic_and_drops_overlapping_edits() -> None:
    """Prefixes land after BOM/magic comments; contained pixel edits inside ``\\pdfinfo`` do not collide."""
    src = (
        "\ufeff% !TEX program = xelatex\n"
        "\\documentclass{article}\n"
        "% pdftex only in comment\n"
        "\\pdfinfo{/Title (10px)}\n"
        "\\begin{document}\n"
        "hi\n"
        "\\end{document}\n"
    )
    out = _adapt_xetex_text(src)
    assert out.startswith(
        "\ufeff% !TEX program = xelatex\n\\PassOptionsToPackage{no-math}{fontspec}\n"
    )
    assert "\\pdfinfo" not in out


def test_slotrev_skips_unregistered_env_and_newline_args() -> None:
    """Unregistered custom env args and next-line groups are not reverted back to English."""
    src = (
        "\\begin{mybox}{Introduction}\nText.\n\\end{mybox}\n"
        "\\begin{figure}[htbp]\n{Caption}\n\\end{figure}\n"
        "\\begin{thebibliography}{99}Body\\end{thebibliography}\n"
    )
    zh = (
        "\\begin{mybox}{引言}\n正文。\n\\end{mybox}\n"
        "\\begin{figure}[htbp]\n{标题}\n\\end{figure}\n"
        "\\begin{thebibliography}{九九}正文\\end{thebibliography}\n"
    )
    out, n = slotrev.revert_file_slots(src, zh)
    assert n == 1
    assert "\\begin{mybox}{引言}" in out
    assert "{标题}" in out
    assert "\\begin{thebibliography}{99}" in out


def test_graph_dep_match_and_dfs_order(tmp_path: Path) -> None:
    """``_dep_match`` enforces directory prefixes; DFS emits children in source order."""
    diff = deps_diff(["chap1/fig.pdf", "chap2/fig.pdf", "fig.pdf"], ["a/chap1/fig.pdf"])
    assert diff.saw("chap1/fig.pdf") is True
    assert diff.saw("chap2/fig.pdf") is False
    assert diff.saw("fig.pdf") is True
    assert diff.saw("other_chap1/fig.pdf") is False

    (tmp_path / "main.tex").write_text(
        "\\input{chap1}\n\\input{chap2}\n\\input{chap3}\n", encoding="utf-8"
    )
    (tmp_path / "chap1.tex").write_text("\\input{sec1a}\n", encoding="utf-8")
    for name in ("sec1a.tex", "chap2.tex", "chap3.tex"):
        (tmp_path / name).write_text("x\n", encoding="utf-8")

    graph = ProjectGraph(tmp_path, tmp_path / "main.tex")
    order = [p.name for p in graph.iter_closure(order="dfs")]
    assert order == ["main.tex", "chap1.tex", "sec1a.tex", "chap2.tex", "chap3.tex"]


def test_route_disabled_hjfy_and_prepare_build_1hop_docstyle(tmp_path: Path) -> None:
    """``prefer='hjfy-pdflatex'`` honors ``hjfy_enabled=False``; 1-hop ``\\documentstyle`` rejects early."""
    (tmp_path / "preamble.tex").write_text(
        "\\documentstyle{article}\n", encoding="utf-8"
    )
    (tmp_path / "main.tex").write_text(
        "\\input{preamble}\n\\begin{document}x\\end{document}\n", encoding="utf-8"
    )
    dec = route_project(tmp_path, prefer="hjfy-pdflatex", hjfy_enabled=False)
    assert dec.engines == ("xelatex",)

    for eng_name, expect_cjk in (("hjfy-pdflatex", True), ("xelatex", False)):
        with pytest.raises(InjectRejectError, match="latex209"):
            prepare_build(tmp_path, "main.tex", eng_name, expect_cjk=expect_cjk)


def test_batch1a_small_fixes(tmp_path: Path) -> None:
    """Cover preamble, taxonomy, hjfy, shims, and wrapfloat* fixes."""
    macro = "\\newcommand{\\foo}[1][\\textbf{bar}]{\\documentclass{article}}\n"
    spans = _def_body_spans(TexMask.build(macro).masked)
    assert len(spans) == 1
    assert macro[spans[0][2] : spans[0][3]] == "{\\documentclass{article}}"

    fb = _balance_or_fallback(
        "\\documentclass{article}\n",
        "\\documentclass{article}\n",
        "\\iftrue\n",
        "\\usepackage{x}\\usepackagefoo{y}",
        1,
    )
    assert "\\RequirePackage{x}\\usepackagefoo{y}" in fb

    pl = ParsedLog(
        errors=(
            LogErrorRecord(
                log_line=1,
                head="LaTeX Error: This NFSS system isn't set up properly.",
                ctx_block=("LaTeX Error: This NFSS system isn't set up properly.",),
                pre=("No file foo.fd.",),
                post=(),
            ),
        )
    )
    cands = err_candidates(pl)
    assert cands[0][:2] == ("missing_file", "foo.fd")

    h_dir = tmp_path / "hjfy"
    h_dir.mkdir()
    (h_dir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}x\\end{document}\n",
        encoding="utf-8",
    )
    eng = HjfyPdflatexEngine(cjk_lang="TC", target_lang="zh-CN")
    eng.prepare(h_dir, "main.tex", expect_cjk=True)
    assert "摘要" in (h_dir / "main.tex").read_text(encoding="utf-8")
    assert "目錄" in (h_dir / "main.tex").read_text(encoding="utf-8")

    s_dir = tmp_path / "shim"
    s_dir.mkdir()
    (s_dir / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    ctx = _ctx(s_dir, err_cat="missing_file")
    dest = s_dir / "elsart.cls"
    assert ctx.graph.read(dest) is None
    assert shims.legacy_journal_shim(ctx, _NoopEngine(), "elsart.cls").applied  # type: ignore[arg-type]
    assert ctx.graph.read(dest) is not None

    # ``wrapfloat*`` is not yet listed in latex/tables/builtins.py WRAP_FLOAT,
    # so verify ``_wrap_args`` directly for ``kind.rstrip("*") == "wrapfloat"``.
    wf_src = "{figure}{r}{0.5\\textwidth}"
    assert _wrap_args(wf_src, 0, "wrapfloat*") == (
        len(wf_src),
        "figure",
        "0.5\\textwidth",
    )
