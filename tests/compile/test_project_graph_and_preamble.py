r"""Wave 4.3 专项与 P0/P1 回归单测（``ProjectGraph``、``PreamblePatcher``、``route``、``xelatex``、``base``、``probe``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from texlate.compile.ctan import TlpdbIndex
from texlate.compile.engine.route import route_project
from texlate.compile.engine.xelatex import (
    InjectRejectError,
    XelatexEngine,
    _adapt_xetex_text,
    inject_xetex_cjk,
)
from texlate.compile.fix.gates import hjfy_unicode_pkg_fallback
from texlate.compile.fix.ops_pkg import option_clash_passopts
from texlate.compile.fix.types import FixContext
from texlate.compile.log.texlog import parse_log_text
from texlate.compile.project.graph import ProjectGraph
from texlate.compile.project.layout import GEOMAP_POS_FILE, inject_anchor_preamble
from texlate.compile.project.preamble import Anchor, PreamblePatcher, sentinel_wrap
from texlate.compile.project.prepare import sanitize_tex_hygiene
from texlate.compile.project.probe import target_probe
from texlate.latex.inputs import resolve_tex_input

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------- inputs & ProjectGraph


def test_resolve_tex_input_extensions_escape_and_fail_closed(tmp_path: Path) -> None:
    """支持 ``.tex/.ltx/.TEX`` 与数字点号词干；空名与显式空/无效 ``roots`` fail-closed。"""
    root = tmp_path / "proj"
    sub = root / "sec"
    sub.mkdir(parents=True)
    secret = tmp_path / "secret.tex"
    secret.write_text("SECRET", encoding="utf-8")
    (sub / "a.ltx").write_text("LTX", encoding="utf-8")
    (root / "2.1_stem.tex").write_text("STEM", encoding="utf-8")
    (root / "UPPER.TEX").write_text("UP", encoding="utf-8")
    (root / "link.tex").symlink_to(secret)

    assert resolve_tex_input("a", (sub,), roots=(root,)) == (sub / "a.ltx").resolve()
    assert (
        resolve_tex_input("2.1_stem", (root,), roots=(root,))
        == (root / "2.1_stem.tex").resolve()
    )
    assert (
        resolve_tex_input("UPPER", (root,), roots=(root,))
        == (root / "UPPER.TEX").resolve()
    )
    assert resolve_tex_input("../secret", (root,), roots=(root,)) is None
    assert resolve_tex_input("link", (root,), roots=(root,)) is None
    assert resolve_tex_input("", (root,), allow_bare=True, require_file=False) is None
    assert (
        resolve_tex_input("   ", (root,), allow_bare=True, require_file=False) is None
    )
    assert resolve_tex_input("UPPER", (root,), roots=()) is None
    assert resolve_tex_input("UPPER", (root,), roots=("",)) is None


def test_project_graph_disk_beats_filecontents_cycles_and_preamble_depth0(
    tmp_path: Path,
) -> None:
    """磁盘真件优先于同名 ``filecontents``；循环断环；导言宏体内 ``\\begin{document}`` 不截断 ``preamble_only``。"""
    outside = tmp_path / "outside.tex"
    outside.write_text("\\begin{document}NO\\end{document}\n", encoding="utf-8")
    root = tmp_path / "work"
    root.mkdir()
    (root / "real.tex").write_text("DISK-TRUTH\n", encoding="utf-8")
    (root / "a.tex").write_text(
        "\\input{b}\n\\input{../outside}\n\\input{virt}\n", encoding="utf-8"
    )
    (root / "b.tex").write_text("\\input{a}\n\\input{main}\n", encoding="utf-8")
    (root / "preamble.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    main = root / "main.tex"
    main.write_text(
        "\\begin{filecontents}{real.tex}\nSHADOW\n\\end{filecontents}\n"
        "\\begin{filecontents}{virt.tex}\nVIRTUAL\n\\end{filecontents}\n"
        "\\newcommand{\\fake}{\\begin{document}}\n"
        "\\input{preamble}\n"
        "\\input{a}\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )

    graph = ProjectGraph(root, main)
    graph.load_filecontents([main])

    assert graph.read(root / "real.tex") == "DISK-TRUTH\n"
    assert graph.read(root / "virt.tex") == "\nVIRTUAL\n"

    closure = [
        p.relative_to(graph.resolved_root).as_posix()
        for p in graph.iter_closure(order="bfs")
    ]
    assert closure == ["main.tex", "preamble.tex", "a.tex", "b.tex", "virt.tex"]

    hops = [
        edge.raw_name
        for edge in graph.iter_refs(main, preamble_only=True, include_virtual=False)
    ]
    assert "preamble" in hops
    assert "a" in hops

    graph.put_text(
        main, "\\documentclass{article}\n\\begin{document}X\\end{document}\n"
    )
    assert "fake" not in graph.visible(main)


# ---------------------------------------------------------------- PreamblePatcher & layout


def test_sentinel_wrap_colon_and_empty() -> None:
    """``sentinel_wrap`` 空串直返 ``block``，含 ``:`` 哨兵名改用 e-TeX ``\\ifcsname``。"""
    blk = "\\def\\x{1}\n"
    assert sentinel_wrap(blk, "", what="empty") == blk
    wrapped = sentinel_wrap(blk, "TeXlateShimCS:ha", what="shim")
    assert r"\ifcsname TeXlateShimCS:ha\endcsname\else" in wrapped
    assert r"\expandafter\def\csname TeXlateShimCS:ha\endcsname{1}%" in wrapped
    assert "\\ifdefined\\" not in wrapped


def test_preamble_patcher_magic_eof_offset0_multibd_and_hop(tmp_path: Path) -> None:
    """覆盖大小写魔法注释/EOF 无换行、offset 0 ``\\begin{document}``、多缝 ``TeXlateShimCS`` 与 1-hop 回退。"""
    # 1) 大小写 % !TeX + EOF 无换行 + 内存 BOM
    mem_dir = tmp_path / "mem_bom"
    mem_dir.mkdir()
    mmain = mem_dir / "main.tex"
    mg = ProjectGraph(mem_dir, mmain)
    mg.put_text(mmain, "\ufeff% !TeX program = xelatex")
    mr = PreamblePatcher(mg).inject_preamble(
        "\\PassOptionsToPackage{no-math}{fontspec}\n",
        anchor=Anchor.BEFORE_DOCCLASS,
        sentinel="",
        allow_subfile_fallback=False,
    )
    assert mr.applied is True
    assert mmain.read_text(encoding="utf-8") == (
        "\ufeff% !TeX program = xelatex\n\\PassOptionsToPackage{no-math}{fontspec}\n"
    )

    # 2) offset 0 \begin{document}
    zdir = tmp_path / "zero_bd"
    zdir.mkdir()
    zmain = zdir / "main.tex"
    zmain.write_text("\\begin{document}\nHi\n\\end{document}\n", encoding="utf-8")
    zr = PreamblePatcher(ProjectGraph(zdir, zmain)).inject_preamble(
        "\\def\\z{1}\n",
        anchor=Anchor.BEFORE_DOCUMENT,
        sentinel="TeXlateZero",
        allow_subfile_fallback=False,
        tag_sentinel=True,
    )
    assert zr.applied is True
    zout = zmain.read_text(encoding="utf-8")
    assert zout.index("% TeXlateZero") < zout.index("\\begin{document}")

    # 3) 多 \begin{document} 注入含冒号哨兵 TeXlateShimCS:ha / hb
    mdir = tmp_path / "multi_bd"
    mdir.mkdir()
    mfile = mdir / "main.tex"
    mfile.write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\nA\n\\end{document}\n"
        "\\begin{document}\nB\n\\end{document}\n",
        encoding="utf-8",
    )
    mp = PreamblePatcher(ProjectGraph(mdir, mfile))
    for key in ("ha", "hb"):
        res = mp.inject_preamble(
            f"\\providecommand{{\\{key}}}{{X}}\n",
            anchor=Anchor.BEFORE_DOCUMENT,
            sentinel=f"TeXlateShimCS:{key}",
            allow_subfile_fallback=False,
            tag_sentinel=True,
        )
        assert res.applied is True
    mout = mfile.read_text(encoding="utf-8")
    assert r"\ifcsname TeXlateShimCS:ha\endcsname\else" in mout
    assert r"\ifcsname TeXlateShimCS:hb\endcsname\else" in mout
    assert "\\ifdefined\\" not in mout

    # 4) 默认 allow_subfile_fallback=True 下的 BEFORE_DOCUMENT 1-hop 导言子件回退
    hop_dir = tmp_path / "hop"
    hop_dir.mkdir()
    (hop_dir / "preamble.tex").write_text(
        "\\documentclass{article}\n", encoding="utf-8"
    )
    hmain = hop_dir / "main.tex"
    hmain.write_text("\\input{preamble}\nHi\n", encoding="utf-8")
    hr = PreamblePatcher(ProjectGraph(hop_dir, hmain)).inject_preamble(
        "% TeXlateHop\n\\def\\foo{1}\n",
        anchor=Anchor.BEFORE_DOCUMENT,
        sentinel="TeXlateHop",
    )
    assert hr.applied is True
    assert hr.input_hop == "preamble.tex"
    assert "TeXlateHop" in (hop_dir / "preamble.tex").read_text(encoding="utf-8")


def test_preamble_conditional_docclass_seams_and_anchor_injection(
    tmp_path: Path,
) -> None:
    r"""双分支 ``\ifpdf\documentclass...\else\documentclass...\fi`` 缝后注入保持结构平衡；实调 ``inject_anchor_preamble``。"""
    main = tmp_path / "main.tex"
    main.write_text(
        "\\documentclass{article}\n"
        "\\ifpdf\n\\else\n\\fi\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    r1 = inject_anchor_preamble(tmp_path, "main.tex")
    assert r1["status"] == "injected"
    body = main.read_text(encoding="utf-8")
    for macro in (r"\TlxSB", r"\TlxSE", r"\TlxMB", r"\TlxME", r"\TlxDE", r"\TlxDM"):
        assert macro in body
    assert GEOMAP_POS_FILE in body
    assert inject_anchor_preamble(tmp_path, "main.tex")["status"] == "already"

    # 条件双 \documentclass 缝
    cond_dir = tmp_path / "cond"
    cond_dir.mkdir()
    cmain = cond_dir / "main.tex"
    cmain.write_text(
        "\\ifpdf\n\\documentclass{article}\n\\else\n\\documentclass{report}\n\\fi\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    cr = PreamblePatcher(ProjectGraph(cond_dir, cmain)).inject_preamble(
        "\\usepackage{foo}\n",
        anchor=Anchor.AFTER_DOCCLASS,
        sentinel="TeXlateCond",
    )
    assert cr.applied is True
    cout = cmain.read_text(encoding="utf-8")
    assert cout.count(r"\ifcsname TeXlateCond\endcsname\else") == 2  # noqa: PLR2004
    assert cout.count(r"\fi") == 3  # noqa: PLR2004


# ---------------------------------------------------------------- xelatex & prepare P0-2 / P1-8


def test_xelatex_adapt_overlapping_usepackage_and_hygiene() -> None:
    """合并单遍 ``_filter_usepackage_names`` 不丢失同条 ``\\usepackage`` 上的重叠编辑。"""
    src = (
        "\\documentclass{article}\n"
        "\\PassOptionsToPackage{pdftex,expansion=true}{microtype}\n"
        "\\usepackage{inputenc,CJKutf8}\n"
        "\\usepackage[pdftex]{graphicx,fontenc}\n"
        "\\usepackage[expansion=true]{microtype,fontenc}\n"
        "\\usepackage[pdftex,expansion=true]{graphicx,microtype}\n"
        "\\begin{document}\n\\begin{CJK}{UTF8}{gbsn}中文\\end{CJK}\n\\end{document}\n"
    )
    out = _adapt_xetex_text(src)
    assert "inputenc" not in out
    assert "CJKutf8" not in out
    assert "fontenc" not in out
    assert "\\usepackage{xeCJK}" in out
    assert "\\PassOptionsToPackage{xetex,expansion=false}{microtype}" in out
    assert "[xetex]{graphicx}" in out
    assert "[xetex,expansion=false]{graphicx,microtype}" in out
    assert "expansion=true" not in out
    assert "\\begin{CJK}" not in out

    # sanitize_tex_hygiene 互斥顺序执行
    hyg = (
        "\\documentclass{article}\n"
        "\\usepackage[latin1]{inputenc}\n"
        "\\usepackage[dvips]{graphicx}\n"
        "\\begin{document}\n"
        "\\begin{figure}[htx]sphe\\-ri\\-cal\\end{figure}\n"
        "\\end{document}\n"
    )
    hout = sanitize_tex_hygiene(hyg)
    assert "[utf8]{inputenc}" in hout
    assert "[dvips]" not in hout
    assert "[ht]" in hout
    assert "spherical" in hout


def test_inject_xetex_cjk_rejects_documentstyle_direct_and_1hop(tmp_path: Path) -> None:
    """直调 ``inject_xetex_cjk`` 及 1-hop ``\\input{preamble}`` 含 ``\\documentstyle`` 均抛 ``InjectRejectError``。"""
    d1 = tmp_path / "direct"
    d1.mkdir()
    (d1 / "main.tex").write_text("\\documentstyle{article}\nx\n", encoding="utf-8")
    with pytest.raises(InjectRejectError, match="latex209"):
        inject_xetex_cjk(d1, "main.tex")

    d2 = tmp_path / "hop209"
    d2.mkdir()
    (d2 / "preamble.tex").write_text("\\documentstyle{article}\n", encoding="utf-8")
    (d2 / "main.tex").write_text(
        "\\input{preamble}\n\\begin{document}\nx\n\\end{document}\n", encoding="utf-8"
    )
    with pytest.raises(InjectRejectError, match="latex209"):
        inject_xetex_cjk(d2, "main.tex")


# ---------------------------------------------------------------- route P1-5, ops_pkg P1-6, base P1-7, probe P1-3


def test_route_positive_conditional_guard_escape_and_gate_g2(tmp_path: Path) -> None:
    """顶层无条件 ``fontspec`` 直达 ``xelatex``；条件守卫与 ``acmart.cls`` 走双引擎；越界 ``main_rel`` 安全拦截。"""
    # 正分支
    pos = tmp_path / "pos"
    pos.mkdir()
    (pos / "main.tex").write_text(
        "\\documentclass{article}\n\\usepackage{fontspec}\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    dec_pos = route_project(pos, main_rel="main.tex")
    assert dec_pos.engines == ("xelatex",)
    assert dec_pos.requires_xetex is True

    # 顶层双引擎条件守卫（含 Pandoc \ifPDFTeX ... \else \usepackage{unicode-math} \fi）
    for snippet in (
        "\\ifxetex\\usepackage{fontspec}\\fi\n",
        "\\ifPDFTeX\\usepackage[T1]{fontenc}\\else\\usepackage{unicode-math}\\fi\n",
    ):
        gd = tmp_path / f"guard_{abs(hash(snippet))}"
        gd.mkdir()
        (gd / "main.tex").write_text(
            "\\documentclass{article}\n"
            + snippet
            + "\\begin{document}\nHi\n\\end{document}\n",
            encoding="utf-8",
        )
        dec_g = route_project(gd, main_rel="main.tex")
        assert dec_g.engines == ("hjfy-pdflatex", "xelatex")
        assert dec_g.requires_xetex is False

    # 越界 main_rel 与越界软链不抛 ValueError
    outside = tmp_path / "outside.tex"
    outside.write_text(
        "\\documentclass{article}\n\\usepackage{fontspec}\n\\begin{document}x\\end{document}\n",
        encoding="utf-8",
    )
    esc = tmp_path / "esc"
    esc.mkdir()
    (esc / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}x\\end{document}\n",
        encoding="utf-8",
    )
    (esc / "bad.tex").symlink_to(outside)
    assert route_project(esc, main_rel="../outside.tex").engines == (
        "hjfy-pdflatex",
        "xelatex",
    )
    assert route_project(esc, main_rel="bad.tex").engines == (
        "hjfy-pdflatex",
        "xelatex",
    )

    # Gate G2 运行时兜底
    class _FakePdftex:
        family = "pdftex"

    pl = parse_log_text('! Fatal fontspec error: "cannot-use-pdftex"\n')
    ctx = FixContext(
        wdir=esc,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
        last_log=pl,
        err_head=pl.first_error.head if pl.first_error else "",
    )
    out = hjfy_unicode_pkg_fallback(ctx, _FakePdftex(), None)  # type: ignore[arg-type]
    assert out.applied is True
    assert out.fallback_engine == "xelatex"


def test_option_clash_passopts_already_and_unreadable_main(tmp_path: Path) -> None:
    """``main.tex`` 已有相同 ``\\PassOptionsToPackage`` 时仍回报 applied；主文件不可读时不先改子文件。"""
    (tmp_path / "sub.tex").write_text(
        "\\usepackage[colorlinks]{hyperref}\n", encoding="utf-8"
    )
    main = tmp_path / "main.tex"
    main.write_text(
        "\\PassOptionsToPackage{colorlinks}{hyperref}\n"
        "\\documentclass{article}\n\\input{sub}\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    ctx = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    res = option_clash_passopts(ctx, None, "hyperref")  # type: ignore[arg-type]
    assert res.applied is True
    assert "\\usepackage{hyperref}" in (tmp_path / "sub.tex").read_text(
        encoding="utf-8"
    )

    # 主文件缺失时不提前改动 sub.tex
    d2 = tmp_path / "missing_main"
    d2.mkdir()
    sub2 = d2 / "sub.tex"
    sub2.write_text("\\usepackage[colorlinks]{hyperref}\n", encoding="utf-8")
    ctx2 = FixContext(
        wdir=d2,
        main_rel="missing.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    res2 = option_clash_passopts(ctx2, None, "hyperref")  # type: ignore[arg-type]
    assert res2.applied is False
    assert sub2.read_text(encoding="utf-8") == "\\usepackage[colorlinks]{hyperref}\n"


def test_base_bib_pass_stale_biblatex_bbl_regenerates_without_spinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧版 ``biblatex`` ``.bbl`` 触发单次 ``biber`` 再生而非空转 4 趟；缺 ``biber`` 不留 ``.fixloop-bak``。"""
    (tmp_path / "main.tex").write_text("x\n", encoding="utf-8")
    (tmp_path / "main.aux").write_text("\\abx@aux@cite{a}\n", encoding="utf-8")
    (tmp_path / "main.bcf").write_text(
        "<bcf:controlfile>\n" + "x" * 220 + "\n</bcf:controlfile>\n", encoding="utf-8"
    )
    (tmp_path / "main.bbl").write_text(
        "\\entry{a}{article}{}\n\\endinput\n", encoding="utf-8"
    )
    calls: list[list[str]] = []

    def _fake_run(
        cmd: list[str], *, cwd: Path, **_kw: object
    ) -> tuple[int, str, float, bool]:
        calls.append(cmd)
        if cmd[0] == "/x/xelatex":
            (cwd / "main.pdf").write_bytes(b"%PDF")
            (cwd / "main.log").write_text("Output written\n", encoding="utf-8")
            n_xe = sum(1 for c in calls if c[0] == "/x/xelatex")
            if n_xe == 1:
                return (
                    0,
                    (
                        "File 'main.bbl' is wrong format version - expected 3.2.\n"
                        "Please (re)run Biber on the file: main\n"
                    ),
                    0.05,
                    False,
                )
            return 0, "", 0.05, False
        (cwd / "main.bbl").write_text(
            "\\entry{a}{article}{}\n\\endrefsection\n\\endinput\n", encoding="utf-8"
        )
        return 0, "", 0.05, False

    monkeypatch.setattr("texlate.compile.engine.base.run_process", _fake_run)
    monkeypatch.setattr(
        "texlate.compile.engine.base.find_tool",
        lambda n: f"/x/{n}" if n == "biber" else None,
    )
    res = XelatexEngine(binary="/x/xelatex").compile(
        tmp_path, "main.tex", sandbox=False
    )
    assert res.bib_ran == ["biber:main"]
    assert res.passes == 2  # noqa: PLR2004
    assert not list(tmp_path.glob("*.fixloop-bak"))

    # 缺 biber 时不得留下 .fixloop-bak
    calls.clear()
    monkeypatch.setattr("texlate.compile.engine.base.find_tool", lambda _n: None)
    eng_nobiber = XelatexEngine(binary="/x/xelatex")
    ran = eng_nobiber._bib_pass(  # noqa: SLF001
        tmp_path,
        tmp_path,
        {},
        stem="main",
        sandbox=False,
        per_pass=10.0,
        bbl_skewed=True,
    )
    assert ran == []
    assert not list(tmp_path.glob("*.fixloop-bak"))


def test_probe_ltx_and_numeric_dot_stem_not_reported_missing(tmp_path: Path) -> None:
    """``probe.py`` 复用 ``edge.target`` 并保留相对路径，避免同名子目录件互相去重或误报缺失。"""
    (tmp_path / "sec1").mkdir()
    (tmp_path / "sec2").mkdir()
    (tmp_path / "chap.ltx").write_text("Chapter\n", encoding="utf-8")
    (tmp_path / "1.2_sec.tex").write_text("Section\n", encoding="utf-8")
    (tmp_path / "sec1" / "body.tex").write_text("One\n", encoding="utf-8")
    (tmp_path / "sec2" / "body.tex").write_text("Two\n", encoding="utf-8")
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\input{chap}\n"
        "\\input{1.2_sec}\n"
        "\\input{sec1/body}\n"
        "\\input{sec2/body}\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    rep = target_probe(tmp_path, "main.tex", TlpdbIndex({"article.cls": ["latex"]}))
    assert rep.inputs == [
        "main.tex",
        "chap.ltx",
        "1.2_sec.tex",
        "sec1/body.tex",
        "sec2/body.tex",
    ]
    assert rep.missing == []
    by_fname = {d.fname: (d.detail, d.resolved) for d in rep.deps if d.kind == "input"}
    assert by_fname == {
        "chap.ltx": ("chap.ltx", "local"),
        "1.2_sec.tex": ("1.2_sec.tex", "local"),
        "sec1/body.tex": ("sec1/body.tex", "local"),
        "sec2/body.tex": ("sec2/body.tex", "local"),
    }
