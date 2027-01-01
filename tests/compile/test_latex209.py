r"""精简版 ``compile/project/latex209.py`` 单测。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from texlate.compile.engine.xelatex import (
    CTEX_LINE,
    InjectRejectError,
    inject_xetex_cjk,
)
from texlate.compile.engine.xelatex import _inject_cjk_text as inject_cjk
from texlate.compile.project.latex209 import COMPAT_SHIM, KERNEL_OPTS, upgrade_209
from texlate.compile.project.prepare import prepare_common

if TYPE_CHECKING:
    from pathlib import Path


def test_upgrade_simple_article() -> None:
    tex = "\\documentstyle{article}\n\\begin{document}\nx\\end{document}\n"
    out, info = upgrade_209(tex)
    assert info["status"] == "converted"
    assert "\\documentclass{article}" in out
    assert "\\documentstyle" not in out
    assert COMPAT_SHIM in out
    assert "latexsym" in out
    assert "12pt" in KERNEL_OPTS


def test_upgrade_option_routing_and_shim_order() -> None:
    """内核选项留类选项；宏包名进 usepackage；COMPAT_SHIM 先于 \\usepackage。"""
    tex = "\\documentstyle[12pt,epsfig,mystropt]{article}\nx\n"
    out, info = upgrade_209(tex)
    assert "\\documentclass[12pt,mystropt]{article}" in out
    assert "\\usepackage{epsfig}" in out
    assert info["class_opts"] == ["12pt", "mystropt"]
    assert info["pkg_opts"] == ["epsfig"]
    assert out.index("\\newlength{\\footheight}") < out.index("\\usepackage{epsfig}")


def test_upgrade_maxsep_registers_before_docclass() -> None:
    r"""``\@maxsep`` / ``\@dblmaxsep`` 须落在 ``\documentclass`` 行之前。"""
    out, info = upgrade_209("\\documentstyle{aipproc}\nx\n")
    assert info["status"] == "converted"
    assert out.index("\\@ifundefined{@maxsep}") < out.index("\\documentclass{aipproc}")
    assert out.index("\\documentclass{aipproc}") < out.index(COMPAT_SHIM)


def test_upgrade_commented_documentstyle_and_comment_interleaved_opts() -> None:
    """注释掉的 ``\\documentstyle`` 忽略；选项段内穿插注释被遮罩剔除。"""
    tex = (
        "% \\documentstyle[12pt]{IEEEtran}\n"
        "\\documentstyle[aps,%\n %jmp,%\n prl]{revtex}\nx\n"
    )
    out, info = upgrade_209(tex)
    assert info["status"] == "converted"
    assert out.startswith("% \\documentstyle[12pt]{IEEEtran}\n")
    assert "\\documentclass[aps,prl]{revtex4-2}" in out


def test_upgrade_revtex_map_rename_and_incompat_strip() -> None:
    """revtex → revtex4-2、选项改名、showkeys 分流与不兼容包剥除。"""
    tex = "\\documentstyle[aps,prl,preprint,tighten,floats,showkeys,epsfig,multicol,cite,mcite]{revtex}\nx\n"
    out, info = upgrade_209(tex)
    assert (
        "\\documentclass[aps,prl,preprint,tightenlines,floatfix,showkeys]{revtex4-2}"
        in out
    )
    assert info["stripped"] == ["multicol", "cite", "mcite"]
    assert info["pkg_opts"] == ["epsfig"]
    assert "\\newenvironment{multicols*}" in out
    assert "\\frontmatter@init" in out
    assert "\\providecommand{\\twocolumn}[1][]{#1}" in out

    out_a, _ = upgrade_209("\\documentstyle[showkeys]{article}\nx\n")
    assert "\\usepackage{showkeys}" in out_a


def test_upgrade_class_map_and_shipped_sty(tmp_path: Path) -> None:
    """4 条真实映射类改名；随源 ``.sty`` 进 ``\\usepackage`` 且不抢类选项。"""
    for src, tgt in [("mn", "mnras"), ("jpsj", "jpsj2"), ("elsart", "elsarticle")]:
        out, info = upgrade_209(f"\\documentstyle{{{src}}}\nx\n")
        assert f"\\documentclass{{{tgt}}}" in out
        assert info["target"] == tgt

    (tmp_path / "nips.sty").write_text("\\newcommand{\\nipshead}{x}\n")
    (tmp_path / "preprint.sty").write_text("% local\n")
    out, info = upgrade_209(
        "\\documentstyle[preprint,nips]{revtex}\nx\n", root=tmp_path
    )
    assert "\\documentclass[preprint]{revtex4-2}" in out
    assert "\\usepackage{nips}" in out
    assert info["shipped"] == ["nips"]


def test_upgrade_bare_documentstyle_and_no_docstyle() -> None:
    """裸 ``\\documentstyle`` 返 ``latex209_no_decl``；无声明返 ``no-docstyle``。"""
    for tex in ("\\documentstyle\nx\n", "\\documentstyle[12pt]\n"):
        out, info = upgrade_209(tex)
        assert out == tex
        assert info["status"] == "reject"
        assert info["reason"] == "latex209_no_decl"
        with pytest.raises(InjectRejectError, match="latex209"):
            inject_cjk(out)

    normal = "\\documentclass{article}\nx\n"
    out2, info2 = upgrade_209(normal)
    assert out2 == normal
    assert info2["status"] == "no-docstyle"


def test_upgrade_compat_shim_core_surface() -> None:
    """核心 ``COMPAT_SHIM`` 保留旧字体开关 ``\\rm..\\sc`` 与 ``\\cal``。"""
    out, _ = upgrade_209("\\documentstyle{article}\nx\n")
    for cs, fam, math in [
        ("rm", "\\rmfamily", "\\mathrm"),
        ("sf", "\\sffamily", "\\mathsf"),
        ("tt", "\\ttfamily", "\\mathtt"),
        ("bf", "\\bfseries", "\\mathbf"),
        ("it", "\\itshape", "\\mathit"),
        ("sl", "\\slshape", "\\@nomath\\sl"),
        ("sc", "\\scshape", "\\@nomath\\sc"),
    ]:
        want = (
            f"\\@ifundefined{{{cs}}}{{\\DeclareOldFontCommand{{\\{cs}}}"
            f"{{\\normalfont{fam}}}{{{math}}}}}{{}}"
        )
        assert want in out, cs
    assert "\\@ifundefined{cal}{\\DeclareSymbolFontAlphabet{\\cal}{symbols}}{}" in out


def test_prepare_chinese_209_and_cjk_fallback(tmp_path: Path) -> None:
    """``prepare_common`` 升级 2.09 后正常注入 ``ctex`` / ``xeCJK``。"""
    (tmp_path / "nips.sty").write_text("\\newcommand{\\nipshead}{x}\n")
    (tmp_path / "main.tex").write_text(
        "\\documentstyle[12pt,nips]{article}\n\\begin{document}\nx\\end{document}\n"
    )
    stats = prepare_common(tmp_path, "main.tex")
    assert stats.upgraded_209["shipped"] == ["nips"]
    info = inject_xetex_cjk(tmp_path, "main.tex")
    assert info["status"] == "injected"
    out = (tmp_path / "main.tex").read_text()
    assert "\\documentclass[12pt]{article}" in out
    assert "\\usepackage{nips}" in out
    assert CTEX_LINE in out

    for mode in ("ctex", "xecjk"):
        src = "\\documentclass{article}\n\\begin{document}正文\\end{document}"
        tex, _ = inject_cjk(src, mode=mode)
        assert r"\IfFontExistsTF{Noto Sans CJK SC}" in tex
        assert inject_cjk(tex, mode=mode)[0] == tex
