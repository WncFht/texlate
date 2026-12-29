r"""flatten 边界契约钉（L4 车道）：W19/W51/W73/W104/B03 五机制。

- W73 ``openin_any`` 等价闸：候选 real path 须落根集（file_dir/root_dir/
  top_dir）内——``..``/绝对路径/根内 symlink 指出界一律 miss + 告警
  （与 v2 ``gullet/input.py`` ``_resolve_input`` 同口径）。
- W19 dist 依赖：``\input{amssym.def}`` 等发行版文件不在 tarball → 字面
  透传 + ``missing_input``——编译期由 texmf-dist 解析（0806.1728
  compile:clean 实证），不改写 ``\usepackage``。
- W51 显式非 .tex 扩展名：``\input{Definition.def}``/``{contr.latex}``
  原样命中（2203.13060/1003.1550 实证）；裸名不补 ``.ltx/.latex``——
  TeX 引擎亦不补，语料零案例（对齐 TeX 语义而非 locate 枚举口径）。
- W104 ``\openin/\ifeof`` 守卫的 ``\input``：宏参/计算式文件名静态不可
  判定 → 字面透传不瞎猜、不告警（1012.1032 ``\input#1`` 实证）。
- B03 深度/广度压力面：深度 ≥3 链与单层 ≥10 扇出全落地，深度闸边界明确。
"""

from pathlib import Path

from conftest import write_tex as _w

from texlate.latex import parse_file
from texlate.latex.inputs import resolve_input
from texlate.latex.model import ScanResult
from texlate.latex.tables import MAX_INPUTS

_DEEP = 5  # 深链钉的层数（≥3 即 B03 深度面）


def _parse_src(src: str, root: Path, *, top_dir: str | None = None) -> ScanResult:
    """将 ``src`` 写入 ``root/_main.tex`` 并走 ``parse_file``（产品路径）。"""
    main = _w(root, "_main.tex", src)
    return parse_file(main, top_dir=top_dir)


class TestEscapeGate:
    """W73：根集闸——出界候选按 miss（字面透传 + ``missing_input``）。"""

    def test_dotdot_outside_root_miss(self, tmp_path: Path) -> None:
        r"""``\input{../outside/secret}`` 指向根外 → 不内联 + 告警。"""
        root = tmp_path / "root"
        root.mkdir(parents=True)
        _w(tmp_path / "outside", "secret.tex", "SECRET-ESC")
        res = _parse_src("\\input{../outside/secret}", root)
        assert "SECRET-ESC" not in res.vtex
        assert "\\input{../outside/secret}" in res.vtex
        assert any(w.kind == "missing_input" for w in res.warnings)

    def test_abs_path_outside_miss(self, tmp_path: Path) -> None:
        r"""根外绝对路径候选 → miss（``/etc`` 类读本机文件面）。"""
        root = tmp_path / "root"
        root.mkdir(parents=True)
        secret = _w(tmp_path / "outside", "secret.tex", "SECRET-ABS")
        res = _parse_src(
            # win32 str(Path) 出 '\' —— TeX 面 \input 参数是 / 语法
            f"\\input{{{secret.as_posix()}}}",
            root,
        )
        assert "SECRET-ABS" not in res.vtex
        assert any(w.kind == "missing_input" for w in res.warnings)

    def test_abs_path_inside_root_hits(self, tmp_path: Path) -> None:
        r"""根内绝对路径合法——闸只判界不拒形态。"""
        root = tmp_path / "root"
        inner = _w(root, "sub/deep.tex", "INNER-ABS")
        res = _parse_src(f"\\input{{{inner.as_posix()}}}", root)
        assert "INNER-ABS" in res.vtex

    def test_symlink_out_miss(self, tmp_path: Path) -> None:
        r"""根内 symlink 指出界 → miss（real path 判界）。"""
        root = tmp_path / "root"
        root.mkdir(parents=True)
        _w(tmp_path / "outside", "secret.tex", "SECRET-LINK")
        (root / "linkout.tex").symlink_to(tmp_path / "outside" / "secret.tex")
        res = _parse_src("\\input{linkout}", root)
        assert "SECRET-LINK" not in res.vtex
        assert "\\input{linkout}" in res.vtex
        assert any(w.kind == "missing_input" for w in res.warnings)

    def test_symlink_inside_hits(self, tmp_path: Path) -> None:
        r"""根内 symlink 指根内 → 正常内联。"""
        root = tmp_path / "root"
        _w(root, "real.tex", "REAL-TARGET")
        (root / "alias.tex").symlink_to(root / "real.tex")
        res = _parse_src("\\input{alias}", root)
        assert "REAL-TARGET" in res.vtex

    def test_import_dotdot_miss(self, tmp_path: Path) -> None:
        r"""``\import{../outside}{secret}`` 前缀拼接逃逸同闸。"""
        root = tmp_path / "root"
        root.mkdir(parents=True)
        _w(tmp_path / "outside", "secret.tex", "SECRET-IMPORT")
        res = _parse_src("\\import{../outside}{secret}", root)
        assert "SECRET-IMPORT" not in res.vtex
        assert any(w.kind == "missing_input" for w in res.warnings)

    def test_dotdot_within_topdir_hits(self, tmp_path: Path) -> None:
        r"""界内 ``../`` 合法：e-print 内跨目录引用（cond-mat/0501221 拓扑）。

        ``paper/macros.tex`` 内 ``\input{../BiblioMacros/x}``——相对 file_dir
        出界但落在 ``top_dir``（e-print 根）内 → 正常内联。
        """
        paper = tmp_path / "paper"
        _w(paper / "BiblioMacros", "x.tex", "SIBLING-CONTENT")
        sub = paper / "sub"
        sub.mkdir(parents=True)  # including 文件目录须在（OS 遍历 ../ 前提）
        res = _parse_src("\\input{../BiblioMacros/x}", sub, top_dir=str(paper))
        assert "SIBLING-CONTENT" in res.vtex
        assert not res.warnings

    def test_empty_dirs_no_cwd_leak(self, tmp_path: Path) -> None:
        r"""空串 dir 不作根——``Path("")`` 按 cwd 解析同属泄漏面。"""
        probe = tmp_path / "probe.tex"
        probe.write_text("PROBE", encoding="utf-8")
        assert resolve_input("probe", "", "") is None
        assert resolve_input("probe", "", "", top_dir="") is None
        # 真根在场时空串 dir 不顶替 cwd 之外的查找序
        hit = resolve_input("probe", "", str(tmp_path))
        assert hit is not None
        assert Path(hit).resolve() == probe.resolve()

    def test_resolve_returns_inroot_form(self, tmp_path: Path) -> None:
        r"""界内 ``..`` 非逃逸（``sub/../x``）→ 命中，返回原形态串。"""
        root = tmp_path / "root"
        _w(root, "x.tex", "XMARK")
        (root / "sub").mkdir(parents=True)
        hit = resolve_input("sub/../x", str(root), str(root))
        assert hit is not None
        assert Path(hit).resolve() == (root / "x.tex").resolve()


class TestDistInputPassthrough:
    r"""W19：发行版文件 ``\input`` 不在 tarball → 字面透传留引擎解析。"""

    def test_brace_dist_file_literal(self, tmp_path: Path) -> None:
        r"""``\input{amssym.def}``/``{amssym.tex}`` 缺席 → 原文保留 + 告警。"""
        res = _parse_src("\\input{amssym.def}\n\\input{amssym.tex}", tmp_path)
        assert "\\input{amssym.def}" in res.vtex
        assert "\\input{amssym.tex}" in res.vtex
        assert len([w for w in res.warnings if w.kind == "missing_input"]) == 2  # noqa: PLR2004 -- 两枚 dist input 各一记

    def test_bare_dist_file_literal(self, tmp_path: Path) -> None:
        r"""``\input epsf`` 裸名形（1003.2039）缺席 → 原文保留。"""
        res = _parse_src("\\input epsf\nBODY", tmp_path)
        assert "\\input epsf" in res.vtex
        assert "BODY" in res.vtex
        assert any(w.kind == "missing_input" for w in res.warnings)

    def test_dist_dep_inside_inlined_tex(self, tmp_path: Path) -> None:
        r"""vendored .tex 内部的 dist 依赖（0707.4206 ``pstricks.con`` 拓扑）。

        ``pstricks.tex`` 在 tarball 正常内联；其内 ``\input pstricks.con``
        缺席 → 字面透传（编译期 texmf-dist 兜底）。
        """
        _w(tmp_path, "pstricks.tex", "PSTRICKS-BODY\n\\input pstricks.con\nTAIL")
        res = _parse_src("\\input{pstricks}", tmp_path)
        assert "PSTRICKS-BODY" in res.vtex
        assert "\\input pstricks.con" in res.vtex
        assert any(
            w.kind == "missing_input" and "pstricks.con" in w.detail
            for w in res.warnings
        )


class TestExplicitNonTexExt:
    """W51：显式非 .tex 扩展名原样命中；裸名不补 ``.ltx/.latex``。"""

    def test_def_ext_inline(self, tmp_path: Path) -> None:
        r"""``\input{Definition.def}``（2203.13060）→ 内联。"""
        _w(tmp_path, "Definition.def", "DEF-CONTENT")
        res = _parse_src("\\input{Definition.def}", tmp_path)
        assert "DEF-CONTENT" in res.vtex

    def test_latex_ext_inline(self, tmp_path: Path) -> None:
        r"""``\input{contr.latex}``（1003.1550）→ 内联。"""
        _w(tmp_path, "contr.latex", "LATEX-EXT-CONTENT")
        res = _parse_src("\\input{contr.latex}", tmp_path)
        assert "LATEX-EXT-CONTENT" in res.vtex

    def test_sty_ext_inline(self, tmp_path: Path) -> None:
        r"""``\input{epsf.sty}`` 显式 .sty → 在 tarball 即内联。"""
        _w(tmp_path, "epsf.sty", "EPSF-STY")
        res = _parse_src("\\input{epsf.sty}", tmp_path)
        assert "EPSF-STY" in res.vtex

    def test_bare_name_no_ltx_completion(self, tmp_path: Path) -> None:
        r"""裸名 ``\input{contr}`` 只有 ``contr.latex`` → 不补全（TeX 同语义）。

        引擎对无扩展名 ``\input`` 只追加 ``.tex``——补 ``.ltx/.latex`` 会
        偏离引擎真实行为；corpus 全量零裸名→.ltx 案例实证无需此面。
        """
        _w(tmp_path, "contr.latex", "NO-LTX-COMPLETION")
        res = _parse_src("\\input{contr}", tmp_path)
        assert "NO-LTX-COMPLETION" not in res.vtex
        assert "\\input{contr}" in res.vtex
        assert any(w.kind == "missing_input" for w in res.warnings)


class TestIfeofConditional:
    r"""W104：``\openin/\ifeof`` 守卫的 ``\input`` 静态不可判定 → 诚实降级。"""

    def test_openin_ifeof_macro_arg_passthrough(self, tmp_path: Path) -> None:
        r"""1012.1032 原型：``\input#1`` 宏参名 → 宏定义完整透传零告警。"""
        src = (
            "\\def\\maybeinput#1{\n"
            "\\openin\\testin=#1\n"
            "\\ifeof\\testin\\typeout{Warning: input #1 not found}"
            "\\else\\input#1\\fi\\closein\\testin}\n"
        )
        res = _parse_src(src, tmp_path)
        assert res.vtex == src  # 宏定义逐字节透传——运行时由引擎判存否
        assert not res.warnings

    def test_cs_fname_silent(self, tmp_path: Path) -> None:
        r"""``\input{\jobname}`` 计算式名 → 透传不告警（v2 ``_do_input`` 同点滤）。"""
        res = _parse_src("\\input{\\jobname} tail", tmp_path)
        assert "\\input{\\jobname}" in res.vtex
        assert not res.warnings

    def test_ifeof_literal_name_resolves(self, tmp_path: Path) -> None:
        r"""``\ifeof`` 包裹的字面名 ``\input``：文件在 → 内联，条件壳保留。"""
        _w(tmp_path, "realfile.tex", "IFEOF-REAL")
        src = "\\ifeof\\testin T\\else\\input realfile \\fi"
        res = _parse_src(src, tmp_path)
        assert "IFEOF-REAL" in res.vtex
        assert "\\ifeof" in res.vtex  # 条件壳逐字留——语义交引擎
        assert "\\fi" in res.vtex


class TestDepthBreadth:
    """B03：深度 ≥3 链 / 单层 ≥10 扇出 / ``MAX_INPUTS`` 闸边界。"""

    def test_deep_chain_lands(self, tmp_path: Path) -> None:
        r"""深度 5 链全部落地。"""
        for j in range(_DEEP):
            nxt = f"\\input{{f{j + 1}}}" if j + 1 < _DEEP else ""
            _w(tmp_path, f"f{j}.tex", f"C{j} {nxt} E{j}")
        res = _parse_src("\\input{f0}", tmp_path)
        for j in range(_DEEP):
            assert f"C{j}" in res.vtex

    def test_wide_fanout_lands(self, tmp_path: Path) -> None:
        r"""单层 12 扇出全部落地（n_tex ≥10 面）。"""
        for j in range(12):
            _w(tmp_path, f"w{j}.tex", f"W{j}")
        src = "\n".join(f"\\input{{w{j}}}" for j in range(12))
        res = _parse_src(src, tmp_path)
        for j in range(12):
            assert f"W{j}" in res.vtex

    def test_depth_gate_boundary(self, tmp_path: Path) -> None:
        r"""深度闸边界：``gullet`` 主文件占栈槽 1，``MAX_INPUTS`` 层子文件落地。"""
        chain = MAX_INPUTS + 3
        for j in range(chain):
            nxt = f"\\input{{f{j + 1}}}" if j + 1 < chain else ""
            _w(tmp_path, f"f{j}.tex", f"C{j} {nxt}")
        res = _parse_src("\\input{f0}", tmp_path)
        for j in range(MAX_INPUTS):
            assert f"C{j}" in res.vtex
        for j in range(MAX_INPUTS, chain):
            assert f"C{j}" not in res.vtex
        # 被拒层的 \input 字面留流——边界可见性
        assert f"\\input{{f{MAX_INPUTS}}}" in res.vtex
