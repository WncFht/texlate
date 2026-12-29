"""latex209.py 受限升级器 + inject 挂点的单测。"""

from collections.abc import Callable
from pathlib import Path

import pytest

from texlate.compile.engine.xelatex import (
    CTEX_LINE,
    InjectRejectError,
    inject_xetex_cjk,
)
from texlate.compile.engine.xelatex import _inject_cjk_text as inject_cjk
from texlate.compile.latex209 import main as latex209_main
from texlate.compile.latex209 import upgrade_209
from texlate.compile.latex209.main import _target_resolvable
from texlate.compile.latex209.shim import COMPAT_SHIM
from texlate.compile.project.prepare import prepare_common

prepare_chinese = inject_xetex_cjk


@pytest.fixture(autouse=True)
def _target_always_resolvable(monkeypatch: pytest.MonkeyPatch) -> None:
    """改名目标类默认放行——升级器结果不依赖测试机 texmf 内容。

    守卫本身的用例在本文件内对 ``_target_resolvable`` 或其缝另行打桩。
    """
    monkeypatch.setattr(latex209_main, "_target_resolvable", lambda *_a: True)


def test_upgrade_simple_article() -> None:
    tex = "\\documentstyle{article}\n\\begin{document}\nx\\end{document}\n"
    out, info = upgrade_209(tex)
    assert info["status"] == "converted"
    assert "\\documentclass{article}" in out
    assert "\\documentstyle" not in out
    assert COMPAT_SHIM in out
    assert "latexsym" in out


def test_upgrade_option_routing() -> None:
    """内核选项留类选项；宏包名进 usepackage；未识别默认落类选项。"""
    tex = "\\documentstyle[12pt,epsfig,mystropt]{article}\nx\n"
    out, info = upgrade_209(tex)
    assert "\\documentclass[12pt,mystropt]{article}" in out
    assert "\\usepackage{epsfig}" in out
    assert info["class_opts"] == ["12pt", "mystropt"]
    assert info["pkg_opts"] == ["epsfig"]


def test_upgrade_shim_before_usepackage() -> None:
    r"""COMPAT_SHIM 必须先于路由出的 \usepackage——209 .sty 加载期就要见到
    \footheight 等定义（2501.05407 nips.sty 实证）。"""
    tex = "\\documentstyle[epsfig]{article}\nx\n"
    out, _ = upgrade_209(tex)
    assert out.index("\\newlength{\\footheight}") < out.index("\\usepackage{epsfig}")


def test_upgrade_maxsep_registers_before_docclass() -> None:
    r"""2.09 浮体间距寄存器必须在 ``\documentclass`` 之前分配——latex209.def:167-168
    的 ``\newdimen\@maxsep``/``\newdimen\@dblmaxsep`` 2e 内核不分配，209 类体在
    装载期（COMPAT_SHIM 执行之前）就裸赋值消费（aipproc.sty:207/213
    ``\@maxsep 20pt``/``\@dblmaxsep 20pt``，astro-ph/0104245 实证）。"""
    out, info = upgrade_209("\\documentstyle{aipproc}\nx\n")
    assert info["status"] == "converted"
    assert "\\newdimen\\@maxsep" in out
    assert "\\newdimen\\@dblmaxsep" in out
    # 守护式——内核/宏包已提供时不重复分配寄存器
    assert "\\@ifundefined{@maxsep}" in out
    assert "\\@ifundefined{@dblmaxsep}" in out
    # 类装载缝早于 COMPAT_SHIM——寄存器块必须落在 \documentclass 行之前
    assert out.index("\\@ifundefined{@maxsep}") < out.index("\\documentclass{aipproc}")
    assert out.index("\\documentclass{aipproc}") < out.index(COMPAT_SHIM)


def test_upgrade_commented_documentstyle_ignored() -> None:
    r"""注释掉的 ``\documentstyle`` 不得命中（掩码视图定位）。"""
    tex = (
        "% \\documentstyle[12pt]{IEEEtran}\n"
        "\\documentstyle{article}\n\\begin{document}\nx\\end{document}\n"
    )
    out, info = upgrade_209(tex)
    assert info["status"] == "converted"
    assert out.startswith("% \\documentstyle[12pt]{IEEEtran}\n")
    assert "\\documentclass{article}" in out
    assert "\\documentstyle[12pt]{IEEEtran}" in out  # 注释行原样保留


def test_upgrade_revtex_map_and_rename() -> None:
    """revtex→revtex4-2 + 选项改名（tighten→tightenlines, floats→floatfix）。"""
    tex = "\\documentstyle[aps,prl,preprint,tighten,floats,epsfig]{revtex}\nx\n"
    out, info = upgrade_209(tex)
    assert "\\documentclass[aps,prl,preprint,tightenlines,floatfix]{revtex4-2}" in out
    assert "\\usepackage{epsfig}" in out
    assert info["target"] == "revtex4-2"
    assert info["pkg_opts"] == ["epsfig"]


def test_upgrade_comment_interleaved_options() -> None:
    """选项段内穿插注释（revtex 五选一形态）——掩码剔除注释选项。"""
    tex = "\\documentstyle[aps,%\n %jmp,%\n prl]{revtex}\nx\n"
    out, _info = upgrade_209(tex)
    assert "\\documentclass[aps,prl]{revtex4-2}" in out


def test_upgrade_showkeys_class_vs_pkg() -> None:
    """同名冲突：showkeys 是 revtex4-2 类内建（留类选项），article 下是宏包。"""
    out_r, _ = upgrade_209("\\documentstyle[showkeys]{revtex}\nx\n")
    assert "\\documentclass[showkeys]{revtex4-2}" in out_r
    assert "usepackage{showkeys}" not in out_r
    out_a, _ = upgrade_209("\\documentstyle[showkeys]{article}\nx\n")
    assert "\\usepackage{showkeys}" in out_a
    assert "\\documentclass{article}" in out_a


def test_upgrade_class_map() -> None:
    """映射类改名；未映射类名原样保留（缺 .cls 交 fixloop CTAN fetch）。"""
    for src, tgt in [("mn", "mnras"), ("jpsj", "jpsj2"), ("elsart", "elsarticle")]:
        out, info = upgrade_209(f"\\documentstyle{{{src}}}\nx\n")
        assert f"\\documentclass{{{tgt}}}" in out
        assert info["target"] == tgt
    out, _ = upgrade_209("\\documentstyle{amsart}\nx\n")
    assert "\\documentclass{amsart}" in out
    out, _ = upgrade_209("\\documentstyle{ptptex}\nx\n")
    assert "\\documentclass{ptptex}" in out


def test_upgrade_ds_at_static_reject() -> None:
    """实证 ds@ 选项机类按名硬拒（无树可调）。"""
    for cls in ("ias", "jaa", "julie"):
        out, info = upgrade_209(f"\\documentstyle[pramana]{{{cls}}}\nx\n")
        assert out == f"\\documentstyle[pramana]{{{cls}}}\nx\n"
        assert info["status"] == "reject"
        assert info["reason"] == "latex209_ds_at"


def test_upgrade_ds_at_dynamic(tmp_path: Path) -> None:
    r"""随源 ``<cls>.sty`` 内检出 ds@ 选项分发定义 → ds@ 桥升级（不再拒）。

    桥只认 ``.sty`` 载体——只携 ``<cls>.cls`` 的 ds@ 工程维持原拒收契约。
    """
    (tmp_path / "myj.sty").write_text("\\@namedef{ds@opta}{\\relax}\n")
    out, info = upgrade_209("\\documentstyle[opta]{myj}\nx\n", root=tmp_path)
    assert info["status"] == "converted"
    assert info["ds_bridge"] is True
    assert "\\input{myj.sty}" in out

    (tmp_path / "myj.sty").unlink()
    (tmp_path / "myj.cls").write_text("\\@namedef{ds@opta}{\\relax}\n")
    tex = "\\documentstyle[opta]{myj}\nx\n"
    out, info = upgrade_209(tex, root=tmp_path)
    assert out == tex
    assert info["status"] == "reject"
    assert info["reason"] == "latex209_ds_at"


def test_upgrade_bare_documentstyle_no_decl_reject() -> None:
    r"""``\documentstyle`` 无类名组（裸写/只带选项）→ ``latex209_no_decl`` 拒转。

    残余 ``DOCSTYLE_RX`` 检出走独立子码而非泛 ``no-docstyle``——台账归因
    靠 ``reason`` 精确值区分「全文无声明」与「声明残缺」。
    """
    for tex in ("\\documentstyle\nx\n", "\\documentstyle[12pt]\n"):
        out, info = upgrade_209(tex)
        assert out == tex  # 拒转不改写原文
        assert info["status"] == "reject"
        assert info["reason"] == "latex209_no_decl"


def test_upgrade_dynamic_check_skips_mapped_and_std(tmp_path: Path) -> None:
    """映射类/标准类不吃随源 ds@ 探测——shipped revtex.sty 不改变 revtex4-2 映射。"""
    (tmp_path / "revtex.sty").write_text("\\def\\ds@prl{\\relax}\n")
    out, info = upgrade_209("\\documentstyle{revtex}\nx\n", root=tmp_path)
    assert info["status"] == "converted"
    assert "\\documentclass{revtex4-2}" in out
    out, info = upgrade_209("\\documentstyle{article}\nx\n", root=tmp_path)
    assert info["status"] == "converted"


def test_upgrade_shipped_sty_routes_to_usepackage(tmp_path: Path) -> None:
    r"""随源样式选项（nips/jkas 型）→ ``\usepackage``——静默落类选项等于不加载。"""
    (tmp_path / "nips.sty").write_text("\\newcommand{\\nipshead}{x}\n")
    out, info = upgrade_209("\\documentstyle[nips]{article}\nx\n", root=tmp_path)
    assert "\\usepackage{nips}" in out
    assert info["shipped"] == ["nips"]


def test_upgrade_shipped_sty_loses_to_class_opt(tmp_path: Path) -> None:
    """随源文件不抢类内建选项（判别序：类表先于随源探测）。"""
    (tmp_path / "preprint.sty").write_text("% local preprint hacks\n")
    out, _ = upgrade_209("\\documentstyle[preprint]{revtex}\nx\n", root=tmp_path)
    assert "\\documentclass[preprint]{revtex4-2}" in out
    assert "usepackage{preprint}" not in out


def test_upgrade_revtex_strips_incompat_pkgs() -> None:
    r"""revtex4-2 ``\incompatible@package`` 名单（cite/mcite/multicol）从
    ``\usepackage`` 剥除——loaded 即 ``\ClassError``+``\stop``（cls:6453-55）。"""
    tex = "\\documentstyle[prb,aps,epsfig,multicol,cite,mcite]{revtex}\nx\n"
    out, info = upgrade_209(tex)
    assert "\\documentclass[prb,aps]{revtex4-2}" in out
    assert info["stripped"] == ["multicol", "cite", "mcite"]
    assert info["pkg_opts"] == ["epsfig"]
    assert "\\usepackage{epsfig}" in out
    assert "\\usepackage{multicol" not in out
    assert "\\usepackage{cite" not in out


def test_upgrade_revtex_multicol_passthrough_shim() -> None:
    r"""剥 multicol 后附 ``multicols`` 透传环境——209 revtex 文稿常用
    ``\begin{multicols}{2}`` 裹正文（cond-mat/9901156、9901347 实证）。"""
    tex = (
        "\\documentstyle[aps,multicol]{revtex}\n"
        "\\begin{document}\n\\begin{multicols}{2}\nx\n\\end{multicols}\n"
        "\\end{document}\n"
    )
    out, info = upgrade_209(tex)
    assert info["stripped"] == ["multicol"]
    assert "\\newenvironment{multicols}" in out
    # multicols* 只在 _MULTICOLS_SHIM 里——判别透传 shim 真被附（``\newcount
    # \col@number`` 由通用 COMPAT_SHIM 无条件供，那条断言钉不死本路径）
    assert "\\newenvironment{multicols*}" in out
    assert "\\begin{multicols}{2}" in out  # 正文原样保留


def test_upgrade_multicol_kept_on_other_class() -> None:
    """非 revtex4-2 目标不剥 multicol——标准类下它是合法 ``\\usepackage``。"""
    out, info = upgrade_209("\\documentstyle[12pt,multicol]{article}\nx\n")
    assert "\\usepackage{multicol}" in out
    assert info["pkg_opts"] == ["multicol"]
    assert info["stripped"] == []
    assert "\\newenvironment{multicols}" not in out


def test_upgrade_direct_revtex42_also_strips() -> None:
    """``\\documentstyle{revtex4-2}`` 直写 2e 类名——按解析后 target 剥。"""
    out, info = upgrade_209("\\documentstyle[aps,multicol]{revtex4-2}\nx\n")
    assert "\\documentclass[aps]{revtex4-2}" in out
    assert info["stripped"] == ["multicol"]


def test_upgrade_shipped_incompat_sty_stripped(tmp_path: Path) -> None:
    """随源 ``cite.sty`` 在 revtex4-2 目标下同样剥除——shipped 不豁免硬不兼容。"""
    (tmp_path / "cite.sty").write_text("% local cite\n")
    out, info = upgrade_209("\\documentstyle[aps,cite]{revtex}\nx\n", root=tmp_path)
    assert info["stripped"] == ["cite"]
    assert "\\usepackage{cite" not in out


def _fake_kpse(
    rc: int, stdout: str = ""
) -> Callable[..., tuple[int | None, str, float, bool | str]]:
    """造 ``run_process`` 替身：模拟 kpsewhich 命中/未命中。"""

    def _run(*_a: object, **_k: object) -> tuple[int | None, str, float, bool | str]:
        return rc, stdout, 0.0, False

    return _run


def test_target_resolvable_shipped_cls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工程树内 ``<target>.cls`` 命中 → True（不依赖 kpsewhich）。"""
    (tmp_path / "jpsj3.cls").write_text("% vendored\n")
    monkeypatch.setattr(latex209_main.shutil, "which", lambda _n: None)
    assert _target_resolvable(tmp_path, "jpsj3") is True


def test_target_resolvable_kpse_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工程树无命中但 kpsewhich 找到 → True。"""
    monkeypatch.setattr(latex209_main.shutil, "which", lambda _n: "/usr/bin/kpsewhich")
    monkeypatch.setattr(
        latex209_main, "run_process", _fake_kpse(0, "/texmf/jpsj3.cls\n")
    )
    assert _target_resolvable(tmp_path, "jpsj3") is True


def test_target_resolvable_both_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """双侧无命中 → False（触发 ``latex209_no_target`` 的条件）。"""
    monkeypatch.setattr(latex209_main.shutil, "which", lambda _n: "/usr/bin/kpsewhich")
    monkeypatch.setattr(latex209_main, "run_process", _fake_kpse(1))
    assert _target_resolvable(tmp_path, "jpsj3") is False


def test_target_resolvable_no_kpse_fails_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """kpsewhich 缺席/探测失败 fail-open → True（缺工具不阻断）。"""
    monkeypatch.setattr(latex209_main.shutil, "which", lambda _n: None)
    assert _target_resolvable(tmp_path, "jpsj3") is True

    def _raise_fnf(*_a: object, **_k: object) -> tuple[int | None, str, float, bool]:
        raise FileNotFoundError

    monkeypatch.setattr(latex209_main, "run_process", _raise_fnf)
    monkeypatch.setattr(latex209_main.shutil, "which", lambda _n: "/gone/kpsewhich")
    assert _target_resolvable(tmp_path, "jpsj3") is True

    monkeypatch.setattr(
        latex209_main,
        "run_process",
        lambda *_a, **_k: (None, "exec failed", 0.0, False),
    )
    assert _target_resolvable(tmp_path, "jpsj3") is True

    monkeypatch.setattr(
        latex209_main, "run_process", lambda *_a, **_k: (1, "", 15.0, True)
    )
    assert _target_resolvable(tmp_path, "jpsj3") is True


def test_upgrade_rename_target_missing_rejects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """改名目标类双侧不可解析 → ``latex209_no_target`` 拒转（0111097 jpsj2 实证）。"""
    monkeypatch.setattr(latex209_main, "_target_resolvable", lambda *_a: False)
    tex = "\\documentstyle[epsfig,seceq,twocolumn]{jpsj}\nx\n"
    out, info = upgrade_209(tex, root=tmp_path)
    assert out == tex  # 拒转不改写原文
    assert info["status"] == "reject"
    assert info["reason"] == "latex209_no_target"
    assert info["target"] == "jpsj2"


def test_upgrade_target_guard_skips_unmapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未改名/未映射类不吃目标类守卫——aipproc 恒等映射、ptptex 未识别都放行。"""

    def _boom(*_a: object) -> bool:
        raise AssertionError

    monkeypatch.setattr(latex209_main, "_target_resolvable", _boom)
    out, info = upgrade_209("\\documentstyle{aipproc}\nx\n", root=tmp_path)
    assert info["status"] == "converted"
    assert "\\documentclass{aipproc}" in out
    out, info = upgrade_209("\\documentstyle{ptptex}\nx\n", root=tmp_path)
    assert info["status"] == "converted"
    assert "\\documentclass{ptptex}" in out


def test_inject_cjk_no_target_reject_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不可解析目标类被 ``upgrade_209`` 拒收，未升级的 2.09 原稿到 inject 层触发拒收。"""
    monkeypatch.setattr(latex209_main, "_target_resolvable", lambda *_a: False)
    out, conv = upgrade_209("\\documentstyle{jpsj}\nx\n", root=tmp_path)
    assert conv["status"] == "reject"
    assert conv["reason"] == "latex209_no_target"
    with pytest.raises(InjectRejectError) as exc:
        inject_cjk(out)
    assert exc.value.reason == "latex209"


def test_inject_cjk_no_decl_reject_reason() -> None:
    r"""裸 ``\documentstyle`` 被 ``upgrade_209`` 拒收（``latex209_no_decl``），inject 层不重复升级。"""
    out, conv = upgrade_209("\\documentstyle\nx\n")
    assert conv["status"] == "reject"
    assert conv["reason"] == "latex209_no_decl"
    with pytest.raises(InjectRejectError) as exc:
        inject_cjk(out)
    assert exc.value.reason == "latex209"


def test_upgrade_census_whitelist_names() -> None:
    """414 普查实证的真包名（曾静默落类选项位）必须进 ``\\usepackage``。"""
    names = (
        "tabularx",
        "multirow",
        "fullpage",
        "rotate",
        "pstricks",
        "flushrt",
        "dina4",
        "diagrams",
        "hangcaption",
        "amssym",
        "nato",
        "prabib",
        "espcrc2",
        "aas2pp4",
        "emulateapj",
    )
    out, info = upgrade_209("\\documentstyle[" + ",".join(names) + "]{article}\nx\n")
    assert info["pkg_opts"] == list(names)
    assert info["class_opts"] == []
    assert "\\usepackage{" + ",".join(names) + "}" in out


def test_upgrade_no_docstyle() -> None:
    tex = "\\documentclass{article}\nx\n"
    out, info = upgrade_209(tex)
    assert out == tex
    assert info["status"] == "no-docstyle"


def test_inject_cjk_converts_209() -> None:
    r"""``upgrade_209`` 升级后再进 ``inject_cjk``，正常注入 ``ctex``。"""
    tex = "\\documentstyle[epsfig]{article}\n\\begin{document}\nx\\end{document}\n"
    upgraded, conv = upgrade_209(tex)
    assert conv["status"] == "converted"
    out, info = inject_cjk(upgraded)
    assert info["status"] == "injected"
    assert "\\documentclass{article}" in out
    assert "\\usepackage{epsfig}" in out
    assert CTEX_LINE in out
    assert "latexsym" in out
    assert "\\documentstyle" not in out
    # 注入块落在 \documentclass 行后、转换出的 \usepackage 行前
    assert out.index(CTEX_LINE) > out.index("\\documentclass{article}")
    assert out.index(CTEX_LINE) < out.index("\\usepackage{epsfig}")


def test_inject_cjk_ds_at_reject_reason() -> None:
    tex = "\\documentstyle{ias}\n\\begin{document}\nx\\end{document}\n"
    out, conv = upgrade_209(tex)
    assert conv["status"] == "reject"
    assert conv["reason"] == "latex209_ds_at"
    with pytest.raises(InjectRejectError) as exc:
        inject_cjk(out)
    assert exc.value.reason == "latex209"


def test_inject_cjk_209_xecjk_mode() -> None:
    tex = "\\documentstyle{article}\n\\begin{document}\nx\\end{document}\n"
    upgraded, conv = upgrade_209(tex)
    assert conv["status"] == "converted"
    out, info = inject_cjk(upgraded, mode="xecjk")
    assert info["mode"] == "xecjk"
    assert "\\documentclass{article}" in out
    assert "xeCJK" in out


def test_prepare_chinese_209(tmp_path: Path) -> None:
    """``prepare_common`` 统一完成 2.09 升级（含随源 .sty 路由），引擎注入直接生效。"""
    (tmp_path / "nips.sty").write_text("\\newcommand{\\nipshead}{x}\n")
    (tmp_path / "main.tex").write_text(
        "\\documentstyle[12pt,nips]{article}\n\\begin{document}\nx\\end{document}\n"
    )
    stats = prepare_common(tmp_path, "main.tex")
    assert stats.upgraded_209["shipped"] == ["nips"]
    info = prepare_chinese(tmp_path, "main.tex")
    assert info["status"] == "injected"
    out = (tmp_path / "main.tex").read_text()
    assert "\\documentclass[12pt]{article}" in out
    assert "\\usepackage{nips}" in out
    assert CTEX_LINE in out


def test_upgrade_revtex209_shim_only_on_revtex42() -> None:
    r"""revtex4-2 目标才附 209 文稿面 polyfill——cls:4512/3912/2685 删除面 +
    ``\collaboration@sw`` 未武装闸（failmine3 普查 twocolumn×28/collab@sw×8
    实证）；非 revtex 目标不附。"""
    out_r, _ = upgrade_209("\\documentstyle[aps]{revtex}\nx\n")
    assert "\\frontmatter@init" in out_r
    assert "\\providecommand{\\twocolumn}[1][]{#1}" in out_r
    assert "\\@ifundefined{@makecol}" in out_r
    assert "\\providecommand{\\wideabs}[1]{#1}" in out_r
    assert "\\@ifundefined{abstract}" in out_r
    assert "\\@ifundefined{endabstract}" in out_r
    assert "\\AtBeginDocument{\\long\\def\\pacs#1" in out_r
    out_d, _ = upgrade_209("\\documentstyle{revtex4-2}\nx\n")
    assert "\\frontmatter@init" in out_d  # 直写 2e 类名同补
    for cls in ("article", "mn", "amsart"):
        out, _ = upgrade_209(f"\\documentstyle{{{cls}}}\nx\n")
        assert "\\frontmatter@init" not in out
        assert "\\providecommand{\\twocolumn}" not in out


def test_upgrade_revtex209_shim_ordering() -> None:
    r"""polyfill 块在 ``\documentclass`` 后（``\frontmatter@init`` 须见已装载
    类）、``\usepackage`` 前；init 武装先于 ``\abstract`` 守护兜底——cls:3143
    ``\let@environment`` 有机会先装真环境。"""
    out, _ = upgrade_209("\\documentstyle[aps,epsfig]{revtex}\nx\n")
    i_cls = out.index("\\documentclass[aps]{revtex4-2}")
    i_init = out.index("\\frontmatter@init")
    i_abs = out.index("\\@ifundefined{abstract}")
    assert i_cls < i_init < i_abs < out.index("\\usepackage{epsfig}")


def test_upgrade_compat_shim_209_surface() -> None:
    r"""COMPAT_SHIM 209 序言面普查件——全 ``\@ifundefined`` 守护幂等。

    ``\ifnfssone``（mn→mnras 序言 NFSS1 分支闸，astro-ph/9901066）；旧字体
    开关 ``\rm``..``\sc`` 按 article.cls:490-496 逐字面（elsarticle 零声明、
    aipproc.sty 体消费 ``\bf``/``\it``，astro-ph/0104245）；``\cal`` 取
    latex209.def:290（amsart.cls:452 注释残留，math-ph/0408053）；
    ``\tenrm``/``\*mi`` plain 字体系（hep-th/9901066、hep-th/9703214
    ``\skewchar\fivmi``）；``\theorembodyfont``→``\thm@bodyfont`` 转寄
    （math/9901046）；``\address``/``\collab``/``\abstracts`` 正文位透传
    （gr-qc/9901019、hep-ex/9703017、hep-ph/0104302）。
    """
    out, _ = upgrade_209("\\documentstyle{article}\nx\n")
    assert "\\@ifundefined{ifnfssone}{\\newif\\ifnfssone}{}" in out
    # nfsstwo 亦置 false——mnras.cls:214-343 原生吸收全套模板宏，
    # 任一支进真都 \newcommand 撞类定义（astro-ph/9901066 实证）
    assert "\\@ifundefined{ifnfsstwo}{\\newif\\ifnfsstwo}{}" in out
    # CUPmtlplainloaded 由 mnras.cls:1707 自携——守护只为覆盖无类补给的文稿
    assert "\\@ifundefined{ifCUPmtlplainloaded}{\\newif\\ifCUPmtlplainloaded}{}" in out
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
    for cs, font in [
        ("tenrm", "cmr10"),
        ("fivmi", "cmmi5"),
        ("tenmi", "cmmi10"),
        ("twtymi", "cmmi10 scaled\\magstep4"),
    ]:
        assert f"\\@ifundefined{{{cs}}}{{\\font\\{cs}={font}}}{{}}" in out, cs
    assert "\\@ifundefined{theorembodyfont}" in out
    assert "\\thm@bodyfont" in out
    assert "\\@ifundefined{address}{\\providecommand{\\address}[1]{#1}}{}" in out
    assert "\\@ifundefined{collab}{\\providecommand{\\collab}[1]{#1}}{}" in out
    assert "\\@ifundefined{abstracts}{\\providecommand{\\abstracts}[1]{#1}}{}" in out


def test_upgrade_multicol_registers_in_compat_shim() -> None:
    r"""multicol 机寄存器在通用 COMPAT_SHIM（全目标）——文稿自携 ``multicols``
    定义不走剥包路也消费 ``\col@number``（revpre:262-273，cond-mat/9910148）；
    ``\multicolsep`` 正文裸赋值（rnbc8.tex:314）；``\@kludgeins`` 被
    revtex4-2.cls:5394 ``\@undefined``-let 后 multicol 输出例程仍引用。
    209 类代供的草稿寄存器同块：prx.sty ``\@makethincaption`` 裸用
    ``\@testboxa``/``\@testboxb``/``\outertabfalse``（cond-mat/9910148）。"""
    out, _ = upgrade_209("\\documentstyle{article}\nx\n")
    assert "\\@ifundefined{col@number}{\\newcount\\col@number}{}" in out
    assert "\\@ifundefined{multicolsep}{\\newlength{\\multicolsep}}{}" in out
    assert "\\@ifundefined{@kludgeins}{\\newinsert\\@kludgeins}{}" in out
    assert "\\@ifundefined{@testboxa}{\\newbox\\@testboxa}{}" in out
    assert "\\@ifundefined{@testboxb}{\\newbox\\@testboxb}{}" in out
    assert "\\@ifundefined{ifoutertab}{\\newif\\ifoutertab}{}" in out
    # 剥 multicol 后环境透传仍只含环境——寄存器不重复分配
    out_r, info = upgrade_209("\\documentstyle[aps,multicol]{revtex}\nx\n")
    assert info["stripped"] == ["multicol"]
    assert "\\newenvironment{multicols}" in out_r
    assert out_r.count("\\newcount\\col@number") == 1


@pytest.mark.parametrize("mode", ["ctex", "xecjk"])
def test_cjk_fallback_only_for_injected_fonts(mode: str) -> None:
    source = "\\documentclass{article}\n\\begin{document}正文\\end{document}"
    tex, _ = inject_cjk(source, mode=mode)
    assert r"\IfFontExistsTF{Noto Sans CJK SC}" in tex
    for family in ("rm", "sf", "tt"):
        assert rf"\setCJKfallbackfamilyfont{{\CJK{family}default}}" in tex
    assert inject_cjk(tex, mode=mode)[0] == tex
    custom = source.replace(r"\begin", "\\usepackage{xeCJK}\n\\begin")
    assert inject_cjk(custom, mode=mode)[0] == custom
