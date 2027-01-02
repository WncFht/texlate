r"""``\input`` 八形态、壳剥离、tag 提取、防环单测（经 ``parse_file`` + ``inputs``）。"""

from pathlib import Path

from conftest import write_tex as _w

from texlate.latex import parse_file
from texlate.latex.inputs import strip_doc_shell
from texlate.latex.model import ScanResult


def _parse_src(src: str, root: Path, *, top_dir: str | None = None) -> ScanResult:
    """将 ``src`` 写入 ``root/_main.tex`` 并走 ``parse_file``（产品路径）。"""
    main = _w(root, "_main.tex", src)
    return parse_file(main, top_dir=top_dir)


def test_input_brace(tmp_path: Path) -> None:
    _w(tmp_path, "chap.tex", "CHAP CONTENT")
    res = _parse_src("A\n\\input{chap}\nB", tmp_path)
    assert "CHAP CONTENT" in res.vtex


def test_input_brace_inline_comment(tmp_path: Path) -> None:
    r"""``\input{%\nfile}``：花括实参内 ``%``→EOL 注释段剔除——实参 ``file`` 照常内联。"""
    _w(tmp_path, "file.tex", "BRACE COMMENT CONTENT")
    res = _parse_src("A\n\\input{%\nfile}\nB", tmp_path)
    assert "BRACE COMMENT CONTENT" in res.vtex


def test_input_bare_filename(tmp_path: Path) -> None:
    r"""裸文件名形 ``\input chap``（无花括号）。"""
    _w(tmp_path, "chap2.tex", "BARE CONTENT")
    res = _parse_src("A\n\\input chap2\nB", tmp_path)
    assert "BARE CONTENT" in res.vtex


def test_input_quoted_brace(tmp_path: Path) -> None:
    r"""``\input{"a b.tex"}`` 引号壳剥除照常解析（web2c 带空格文件名约定）。"""
    _w(tmp_path, "a b.tex", "QUOTED CONTENT")
    res = _parse_src('A\n\\input{"a b.tex"}\nB', tmp_path)
    assert "QUOTED CONTENT" in res.vtex


def test_input_quoted_bare(tmp_path: Path) -> None:
    r"""``\input"a b.tex"`` 裸引号形同规——开引号收至闭引号。"""
    _w(tmp_path, "a b2.tex", "QUOTED BARE")
    res = _parse_src('A\n\\input"a b2.tex"\nB', tmp_path)
    assert "QUOTED BARE" in res.vtex


def test_input_quoted_missing_warns(tmp_path: Path) -> None:
    r"""引号名 miss → ``missing_input`` 登记 + 原文保留（剥壳名查找）。"""
    res = _parse_src('\\input{"no such.tex"}', tmp_path)
    assert '\\input{"no such.tex"}' in res.vtex
    assert any(w.kind == "missing_input" for w in res.warnings)


def test_at_input(tmp_path: Path) -> None:
    r"""``\@input`` 整名触发（2308.12597：``\makeatletter\@input{xx}\makeatother``）。"""
    _w(tmp_path, "xx.tex", "AT INPUT CONTENT")
    res = _parse_src("\\makeatletter\\@input{xx}\\makeatother", tmp_path)
    assert "AT INPUT CONTENT" in res.vtex


def test_topdir_fallback(tmp_path: Path) -> None:
    r"""``top_dir`` 第三级兜底：深位 root 按 e-print 根相对路径 ``\input``。

    hep-ex/0307068 实例：``LaTeX/examples/talk/ztalk.tex`` 内
    ``\\input ./LaTeX/zeus/x`` 只在 extracted/ 基底下命中。
    """
    _w(tmp_path, "LaTeX/zeus/zeus_other_def.tex", "TOPDIR CONTENT")
    deep = tmp_path / "LaTeX" / "examples" / "talk"
    deep.mkdir(parents=True)
    src = "\\input ./LaTeX/zeus/zeus_other_def.tex\nB"
    assert "TOPDIR CONTENT" not in _parse_src(src, deep).vtex
    res = _parse_src(src, deep, top_dir=str(tmp_path))
    assert "TOPDIR CONTENT" in res.vtex


def test_include(tmp_path: Path) -> None:
    _w(tmp_path, "inc.tex", "INC CONTENT")
    res = _parse_src("\\include{inc}", tmp_path)
    assert "INC CONTENT" in res.vtex


def test_input_if_file_exists(tmp_path: Path) -> None:
    r"""``\InputIfFileExists{f}{then}{else}``：命中取 then+文件，缺失告警并取 else。"""
    _w(tmp_path, "opt.tex", "OPT CONTENT words from included file.")
    res = _parse_src(
        "\\InputIfFileExists{opt}{THEN branch words here long enough}"
        "{ELSE branch words here long enough}",
        tmp_path,
    )
    chunks = "\n".join(c.content for c in res.chunks)
    assert "OPT CONTENT words from included file." in chunks
    assert "THEN branch words here long enough" in chunks
    assert "ELSE branch words here long enough" not in chunks
    res_miss = _parse_src(
        "\\InputIfFileExists{missing_opt}{THEN branch words here long enough}"
        "{ELSE branch words here long enough}",
        tmp_path,
    )
    miss_chunks = "\n".join(c.content for c in res_miss.chunks)
    assert "ELSE branch words here long enough" in miss_chunks
    assert "THEN branch words here long enough" not in miss_chunks
    assert any(w.kind == "missing_input" for w in res_miss.warnings)


def test_import_subdir(tmp_path: Path) -> None:
    r"""``\import{dir/}{file}``：相对子目录解析。"""
    _w(tmp_path / "sub", "deep.tex", "DEEP CONTENT")
    res = _parse_src("\\import{sub/}{deep}", tmp_path)
    assert "DEEP CONTENT" in res.vtex


def test_subfile_strips_doc_shell(tmp_path: Path) -> None:
    r"""``\subfile`` 展开剥 document 壳——壳内正文见光，壳外 preamble 丢弃。"""
    _w(
        tmp_path,
        "sub.tex",
        "\\documentclass{article}\n\\begin{document}\nSUB BODY\n\\end{document}\n",
    )
    res = _parse_src("MAIN\n\\subfile{sub}\nEND", tmp_path)
    assert "SUB BODY" in res.vtex
    assert "documentclass" not in res.vtex


def test_includestandalone_same_shell(tmp_path: Path) -> None:
    _w(
        tmp_path,
        "sa.tex",
        "\\documentclass{article}\n\\begin{document}\nSA BODY\n\\end{document}",
    )
    res = _parse_src("\\includestandalone{sa}", tmp_path)
    assert "SA BODY" in res.vtex
    assert "documentclass" not in res.vtex


def test_comment_input_not_expanded(tmp_path: Path) -> None:
    r"""注释掉的 ``\input`` 不展开（铁律 3）。"""
    _w(tmp_path, "ghost.tex", "GHOST MUST NOT APPEAR")
    res = _parse_src("A\n% \\input{ghost}\nB", tmp_path)
    assert "GHOST" not in res.vtex


def test_verbatim_input_not_expanded(tmp_path: Path) -> None:
    r"""verbatim 环境内的 ``\input`` 不展开。"""
    _w(tmp_path, "ghost2.tex", "GHOST2 MUST NOT APPEAR")
    res = _parse_src("\\begin{verbatim}\n\\input{ghost2}\n\\end{verbatim}", tmp_path)
    assert "GHOST2" not in res.vtex


def test_nested_input_resolves_vs_subdir(tmp_path: Path) -> None:
    r"""嵌套 ``\input``：先相对 including 文件目录，再回退项目根。"""
    _w(tmp_path / "sub", "a.tex", "\\input{b}\nA-END")
    _w(tmp_path / "sub", "b.tex", "B CONTENT")
    res = _parse_src("\\input{sub/a}", tmp_path)
    assert "B CONTENT" in res.vtex
    assert "A-END" in res.vtex


def test_root_dir_fallback(tmp_path: Path) -> None:
    r"""including 目录找不到 → 回退 root_dir。"""
    _w(tmp_path / "sub", "a.tex", "\\input{rootonly}\n")
    _w(tmp_path, "rootonly.tex", "ROOT CONTENT")
    res = _parse_src("\\input{sub/a}", tmp_path)
    assert "ROOT CONTENT" in res.vtex


def test_seen_blocks_reinclude(tmp_path: Path) -> None:
    r"""W12 已修：``_seen`` 是祖先栈——兄弟位二次 ``\input`` 照常内联。"""
    _w(tmp_path, "dup.tex", "DUP CONTENT")
    res = _parse_src("\\input{dup}\nmid\n\\input{dup}", tmp_path)
    assert res.vtex.count("DUP CONTENT") == 2  # noqa: PLR2004 - 重包含两次内联


def test_cycle_protected(tmp_path: Path) -> None:
    r"""a↔b 互引断环不挂死：栈内命中逐字留存，兄弟位重包含仍展开。"""
    _w(tmp_path, "a.tex", "A\\input{b}")
    _w(tmp_path, "b.tex", "B\\input{a}")
    res = _parse_src("\\input{a}\n\\input{a}", tmp_path)
    assert "A" in res.vtex
    assert "B" in res.vtex
    assert res.vtex.count("B") == 2  # noqa: PLR2004 - 第二个顶层 \input{a} 合法展开


def test_uppercase_tex_extension(tmp_path: Path) -> None:
    r"""``.TEX`` 大写扩展名在野存在（corpus）——大小写敏感 FS 上也要命中。"""
    _w(tmp_path, "up.TEX", "UPPER CONTENT")
    res = _parse_src("\\input{up}", tmp_path)
    assert "UPPER CONTENT" in res.vtex


def test_missing_input_warning(tmp_path: Path) -> None:
    res = _parse_src("\\input{nonexistent}", tmp_path)
    assert "\\input{nonexistent}" in res.vtex  # 找不到 → 原文保留
    assert any(w.kind == "missing_input" for w in res.warnings)


def test_strip_doc_shell_no_begin() -> None:
    assert strip_doc_shell("plain body") == "plain body"


def test_strip_doc_shell_no_end() -> None:
    out = strip_doc_shell("pre\\begin{document}BODY")
    assert out == "BODY"
