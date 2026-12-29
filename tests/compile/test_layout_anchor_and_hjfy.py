r"""Phase 2 Track B 全面回归与真实二进制冒烟测试（``tests/compile/test_layout_anchor_and_hjfy.py``）。

覆盖范围：
- ``ANCHOR_PREAMBLE`` 与 ``inject_anchor_preamble`` 幂等注入与一跳 ``\input`` 支持；
- ``apply_shared_layout`` 引擎族分层策略（``hjfy-pdflatex`` 零侵入、``xelatex`` 按需补丁、
  ``expect_cjk=False`` 跳过 CJK 版式、全仓零 ``.25`` ``\floatpagefraction`` 破坏）；
- ``prepare_build`` 正确透传 ``expect_cjk`` / ``engine_family`` / ``seq_marks``；
- 被动 ``fix/ops_layout.py``：仅在日志明确报 ``Too many unprocessed floats`` /
  ``Float(s) lost`` 时触发 ``float_unprocessed_relax``，仅报 ``Float too large`` 时触发
  ``\hsize`` 感知 ``float_oversize_fit``，且 ``tabular_overfull_fit`` 无 ``graphicx`` 选项冲突；
- ``HjfyPdflatexEngine`` 全部 6 槽中文字体解析 + ``HJFY_CJK_LANG=SC`` + ``bwrap`` 只读挂载；
- Reviewer Matrix R1 & R3 真实 ``hjfy-pdflatex`` / ``xelatex`` 编译冒烟：
  ``\section``/``\noindent``/``\[``/``\item``/``\multicolumn``+``\rowcolor``/嵌套 ``\footnote``/
  ``hyperref``+``babel``+``cleveref`` 书签 0 乱码、0 PDF-string 警告、``BDC``/``EMC`` 100% 配对、
  以及 ``compute_seqpos`` 对无标短中文标题（``引言``）与浮动体图题的精准对位。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pymupdf
import pytest
from pypdf import PdfReader
from pypdf.generic import ContentStream

import texlate.compile.engine.base as eng_mod
import texlate.compile.engine.hjfy as hjfy_mod
import texlate.core.sandbox as sb
from texlate.compile import toolchain
from texlate.compile.align import build_alignment, compute_seqpos
from texlate.compile.align.stream import _char_stream
from texlate.compile.engine import (
    HJFY_CJK_DEFAULT_LANG,
    HJFY_ZH_LOCALIZATION,
    CompRes,
    HjfyPdflatexEngine,
    XelatexEngine,
    prepare_build,
)
from texlate.compile.fix.fixloop import run_fixloop
from texlate.compile.fix.ops_layout import (
    float_oversize_fit,
    float_unprocessed_relax,
    tabular_overfull_fit,
)
from texlate.compile.fix.types import FixContext
from texlate.compile.log.judge import judge_compile
from texlate.compile.log.taxonomy import classify_parsed_log
from texlate.compile.log.texlog import parse_log_text
from texlate.compile.project import layout as layout_mod
from texlate.compile.project.layout import (
    ANCHOR_PREAMBLE,
    FLOAT_SIZING,
    OVERFLOW_MITIGATION,
    apply_shared_layout,
    inject_anchor_preamble,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


@pytest.fixture(autouse=True)
def _clear_probe_caches() -> Iterator[None]:
    """每个用例后清理沙箱探测缓存，避免 monkeypatch 污染后续真实引擎编译。"""
    yield
    sb._bwrap_capable.cache_clear()  # noqa: SLF001
    sb._kpathsea_dirs.cache_clear()  # noqa: SLF001


def _find_real_hjfy() -> str | None:
    env_bin = os.environ.get("HJFY_PDFLATEX_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    return toolchain.resolve_tool("hjfy-pdflatex")


def _assert_balanced_bdc_emc(pdf_path: Path) -> tuple[int, int]:
    """解析 PDF 页面内容流，校验全页 ``BDC``/``EMC`` 深度永不为负且归零，返回 ``(总 BDC 数, /TLXC 数)``。"""
    reader = PdfReader(str(pdf_path))
    total_bdc = 0
    total_tlxc = 0
    for page_idx, page in enumerate(reader.pages):
        stream = ContentStream(page.get_contents(), reader)
        depth = 0
        for operands, operator in stream.operations:
            if operator in (b"BDC", b"BMC"):
                depth += 1
                total_bdc += 1
                if operands and str(operands[0]) == "/TLXC":
                    total_tlxc += 1
            elif operator == b"EMC":
                depth -= 1
                assert depth >= 0, f"page {page_idx + 1} 出现未配对的多余 EMC"
        assert depth == 0, f"page {page_idx + 1} 结束时仍有 {depth} 层未闭合 BDC/BMC"
    return total_bdc, total_tlxc


def _bind_sources(cmd: list[str]) -> set[str]:
    flags = {"--bind", "--bind-try", "--ro-bind", "--ro-bind-try", "--dev-bind"}
    return {cmd[i + 1] for i, t in enumerate(cmd[:-1]) if t in flags}


# ================================================================ 1. 版式与锚点导言策略
def test_no_float_relax_point25_mutilation_globally() -> None:
    """全仓 ``compile/project/layout.py`` 彻底移除 ``FLOAT_RELAX`` 与 ``.25`` ``\\floatpagefraction``。"""
    assert not hasattr(layout_mod, "FLOAT_RELAX")
    assert ".25" not in OVERFLOW_MITIGATION
    assert (
        r"\ifdim\emergencystretch<1.5em\emergencystretch=1.5em\fi"
        in OVERFLOW_MITIGATION
    )


def test_inject_anchor_preamble_idempotent_and_one_hop_input(tmp_path: Path) -> None:
    """``inject_anchor_preamble`` 幂等，并支持一跳 ``\\input{preamble}``。"""
    main = tmp_path / "main.tex"
    main.write_text(
        "\\documentclass{article}\n"
        "\\abstract{\\TLXCB{50000}Preamble abstract text.\\TLXCE{}}\n"
        "\\begin{document}\nHello.\n\\end{document}\n",
        encoding="utf-8",
    )
    r1 = inject_anchor_preamble(tmp_path, "main.tex")
    assert r1["status"] == "injected"
    body1 = main.read_text(encoding="utf-8")
    assert "% texlate: safe /TLXC marked-content anchors" in body1
    assert r"\DeclareRobustCommand{\TLXCB}" in body1
    assert r"\DeclareRobustCommand{\TLXCE}[1]" in body1
    assert r"\pdfstringdefDisableCommands" in body1
    # R1-M1: 锚点导言必须插在 \documentclass 之后、导言区 \abstract{...} 之前
    assert body1.index(r"\DeclareRobustCommand{\TLXCB}") < body1.index(r"\abstract{")

    r2 = inject_anchor_preamble(tmp_path, "main.tex")
    assert r2["status"] == "already"
    assert main.read_text(encoding="utf-8") == body1

    # 一跳 \input 前导子件
    hop_dir = tmp_path / "hop"
    hop_dir.mkdir()
    (hop_dir / "preamble.tex").write_text(
        "\\documentclass{article}\n", encoding="utf-8"
    )
    (hop_dir / "main.tex").write_text("\\input{preamble}\nHi\n", encoding="utf-8")
    r3 = inject_anchor_preamble(hop_dir, "main.tex")
    assert r3["status"] == "injected"
    assert r3["target"] == "preamble.tex"
    assert "% texlate: safe /TLXC" in (hop_dir / "preamble.tex").read_text(
        encoding="utf-8"
    )


def test_apply_shared_layout_policy_matrix(tmp_path: Path) -> None:
    """``apply_shared_layout`` 按 ``expect_cjk`` / ``engine_family`` / ``seq_marks`` 精准分层。"""
    sample = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\begin{figure}[ht]\\caption{A}\\end{figure}\n"
        "\\begin{wrapfigure}{r}{0.4\\textwidth}x\\end{wrapfigure}\n"
        "\\end{document}\n"
    )

    # 1) expect_cjk=False, seq_marks=True（en.pdf 路径）
    en_dir = tmp_path / "en"
    en_dir.mkdir()
    (en_dir / "main.tex").write_text(sample, encoding="utf-8")
    en_info = apply_shared_layout(
        en_dir,
        "main.tex",
        expect_cjk=False,
        engine_family="hjfy-pdflatex",
        seq_marks=True,
    )
    en_txt = (en_dir / "main.tex").read_text(encoding="utf-8")
    assert en_info["preamble"] == {"status": "skipped"}
    assert "% texlate: safe /TLXC" in en_txt
    assert "emergencystretch" not in en_txt
    assert "TeXlate@thmtwin" not in en_txt
    assert "texlate@endfloatbox" not in en_txt
    assert "\\begin{figure}[ht]" in en_txt
    assert "wrapfigure" in en_txt

    # 2) expect_cjk=True, hjfy-pdflatex（零侵入：仅 OVERFLOW_MITIGATION + 按需 ANCHOR_PREAMBLE）
    hjfy_dir = tmp_path / "hjfy"
    hjfy_dir.mkdir()
    (hjfy_dir / "main.tex").write_text(sample, encoding="utf-8")
    hjfy_info = apply_shared_layout(
        hjfy_dir,
        "main.tex",
        expect_cjk=True,
        engine_family="hjfy-pdflatex",
        seq_marks=True,
    )
    hjfy_txt = (hjfy_dir / "main.tex").read_text(encoding="utf-8")
    assert "wrapfloats_demoted" not in hjfy_info
    assert r"\ifdim\emergencystretch<1.5em\emergencystretch=1.5em\fi" in hjfy_txt
    assert "% texlate: safe /TLXC" in hjfy_txt
    assert "TeXlate@thmtwin" not in hjfy_txt
    assert "texlate@endfloatbox" not in hjfy_txt
    assert "floatpagefraction" not in hjfy_txt
    assert "\\begin{figure}[ht]" in hjfy_txt
    assert "wrapfigure" in hjfy_txt

    # 3) expect_cjk=True, xelatex（OVERFLOW + THEOREM_ANCHOR + wrapfigure 降级；绝无 .25 / float_p / FLOAT_SIZING）
    xe_dir = tmp_path / "xe"
    xe_dir.mkdir()
    (xe_dir / "main.tex").write_text(sample, encoding="utf-8")
    xe_info = apply_shared_layout(
        xe_dir, "main.tex", expect_cjk=True, engine_family="xelatex", seq_marks=True
    )
    xe_txt = (xe_dir / "main.tex").read_text(encoding="utf-8")
    assert xe_info["wrapfloats_demoted"] == 1
    assert r"\ifdim\emergencystretch<1.5em\emergencystretch=1.5em\fi" in xe_txt
    assert "TeXlate@thmtwin" in xe_txt
    assert "% texlate: safe /TLXC" in xe_txt
    assert "wrapfigure" not in xe_txt
    assert "texlate@endfloatbox" not in xe_txt
    assert "floatpagefraction" not in xe_txt
    assert "\\begin{figure}[ht]" in xe_txt


def test_prepare_build_forwards_expect_cjk_engine_family_and_seq_marks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``prepare_build`` 透传 ``expect_cjk``、``engine_family`` 与 ``seq_marks``，不再输出 ``mark_style``。"""
    monkeypatch.setattr("texlate.compile.engine.hjfy.find_tool", lambda _n: None)
    base_tex = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\begin{wrapfigure}{r}{0.4\\textwidth}x\\end{wrapfigure}\n"
        "\\end{document}\n"
    )

    en_dir = tmp_path / "en_build"
    en_dir.mkdir()
    (en_dir / "main.tex").write_text(base_tex, encoding="utf-8")
    en_out = prepare_build(
        en_dir, "main.tex", "hjfy-pdflatex", expect_cjk=False, seq_marks=True
    )
    assert "mark_style" not in en_out
    en_txt = (en_dir / "main.tex").read_text(encoding="utf-8")
    assert "% texlate: safe /TLXC" in en_txt
    assert "tlx@zh@localize" not in en_txt
    assert "emergencystretch" not in en_txt

    zh_dir = tmp_path / "zh_build"
    zh_dir.mkdir()
    (zh_dir / "main.tex").write_text(base_tex, encoding="utf-8")
    prepare_build(zh_dir, "main.tex", "hjfy-pdflatex", expect_cjk=True, seq_marks=True)
    zh_txt = (zh_dir / "main.tex").read_text(encoding="utf-8")
    assert "% texlate: safe /TLXC" in zh_txt
    assert "tlx@zh@localize" in zh_txt
    assert "emergencystretch" in zh_txt
    assert "TeXlate@thmtwin" not in zh_txt
    assert "wrapfigure" in zh_txt

    xe_dir = tmp_path / "xe_build"
    xe_dir.mkdir()
    (xe_dir / "main.tex").write_text(base_tex, encoding="utf-8")
    prepare_build(xe_dir, "main.tex", "xelatex", expect_cjk=True, seq_marks=True)
    xe_txt = (xe_dir / "main.tex").read_text(encoding="utf-8")
    assert "% texlate: safe /TLXC" in xe_txt
    assert "{ctex}" in xe_txt
    assert "TeXlate@thmtwin" in xe_txt
    assert "wrapfigure" not in xe_txt


# ================================================================ 2. 被动 fixops 浮体兜底
class _ReactiveStubEngine:
    """最小引擎桩：按轮次返回预设日志验证被动浮体修复算子。"""

    family = "pdftex"
    caps: frozenset[str] = frozenset()

    def __init__(self, handler: Callable[[Path, str, int], CompRes]) -> None:
        self.name = "hjfy-pdflatex"
        self._handler = handler
        self.round_n = 0

    def detect(self) -> str:
        return "/fake/hjfy-pdflatex"

    def prepare(
        self, root: Path, main: str, *, expect_cjk: bool = True
    ) -> dict[str, object]:
        _ = (root, main, expect_cjk)
        return {}

    def compile(self, wdir: Path, main: str, **_kw: object) -> CompRes:
        self.round_n += 1
        return self._handler(wdir, main, self.round_n)

    def probe_file(self, fname: str, *, cwd: Path | None = None) -> str | None:
        _ = (fname, cwd)
        return None

    def install_file(self, fname: str, *, font_related: bool = False) -> bool:
        _ = (fname, font_related)
        return False

    def rebuild_fontmaps(self) -> bool:
        return False

    def filemap(self, fname: str) -> list[str]:
        _ = fname
        return []


def test_reactive_float_unprocessed_and_oversize_fixops(tmp_path: Path) -> None:
    """日志报 ``Too many unprocessed floats`` / ``Float(s) lost`` / ``Float too large`` 时被动触发对应算子。"""
    assert classify_parsed_log(
        parse_log_text("! LaTeX Error: Too many unprocessed floats.\nl.12\n")
    ) == ("float_unprocessed", None)
    assert classify_parsed_log(
        parse_log_text("! LaTeX Error: Float(s) lost.\nl.20\n")
    ) == ("float_unprocessed", None)

    # 1) Too many unprocessed floats -> float_unprocessed_relax 仅被动补 p
    d1 = tmp_path / "unproc"
    d1.mkdir()
    (d1 / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{figure}[ht]\\caption{X}\\end{figure}\n\\end{document}\n",
        encoding="utf-8",
    )

    def _h_unproc(wdir: Path, main: str, _rnd: int) -> CompRes:
        if "[htp]" in (wdir / main).read_text(encoding="utf-8"):
            pdf = wdir / "main.pdf"
            pdf.write_bytes(b"%PDF-1.4\n% ok\n")
            return CompRes(
                engine="hjfy-pdflatex",
                ok=True,
                pdf=pdf,
                pdf_bytes=pdf.stat().st_size,
                parsed_log=parse_log_text("Output written on main.pdf (1 page).\n"),
                rc=0,
            )
        return CompRes(
            engine="hjfy-pdflatex",
            ok=False,
            parsed_log=parse_log_text(
                "! LaTeX Error: Too many unprocessed floats.\nl.3\n"
            ),
            rc=1,
        )

    out1 = run_fixloop(d1, _ReactiveStubEngine(_h_unproc), main_rel="main.tex")
    assert out1.verdict == "clean"
    assert any(a["rule"] == "float_unprocessed_relax" for a in out1.actions)
    assert "\\begin{figure}[htp]" in (d1 / "main.tex").read_text(encoding="utf-8")

    # 2) Float too large -> float_oversize_fit 注入 \hsize 感知 + 无 graphicx 冲突的 FLOAT_SIZING
    d2 = tmp_path / "big"
    d2.mkdir()
    (d2 / "main.tex").write_text(
        "\\documentclass[twocolumn]{article}\n"
        "\\usepackage[draft]{graphicx}\n"
        "\\begin{document}\n"
        "\\begin{figure}[ht]\\caption{Wide}\\end{figure}\n\\end{document}\n",
        encoding="utf-8",
    )
    ctx2 = FixContext(
        wdir=d2,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    res2 = float_oversize_fit(ctx2, _ReactiveStubEngine(_h_unproc), None)
    assert res2.applied
    t2 = (d2 / "main.tex").read_text(encoding="utf-8")
    assert r"\xdef\texlate@maxw{\the\hsize}" in t2
    assert r"\@ifpackageloaded{graphicx}{}{\RequirePackage{graphicx}}" in t2
    assert "\\RequirePackage{graphicx}\n" not in t2

    # 3) tabular_overfull_fit 使用 \@ifpackageloaded{graphicx} 避免选项冲突
    d3 = tmp_path / "tab"
    d3.mkdir()
    (d3 / "main.tex").write_text(
        "\\documentclass{article}\n\\usepackage[draft]{graphicx}\n"
        "\\begin{document}\n\\begin{table}[ht]\\begin{tabular}{ll}a&b\\end{tabular}\\end{table}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    ctx3 = FixContext(
        wdir=d3,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    res3 = tabular_overfull_fit(ctx3, _ReactiveStubEngine(_h_unproc), None)
    assert res3.applied
    t3 = (d3 / "main.tex").read_text(encoding="utf-8")
    assert r"\@ifpackageloaded{graphicx}{}{\RequirePackage{graphicx}}" in t3
    assert "\\usepackage{graphicx}" not in t3

    # 4) float_unprocessed_relax 对无浮体文档返回未应用
    d4 = tmp_path / "plain"
    d4.mkdir()
    (d4 / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    ctx4 = FixContext(
        wdir=d4,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    assert not float_unprocessed_relax(
        ctx4, _ReactiveStubEngine(_h_unproc), None
    ).applied


# ================================================================ 3. HJFY 6 槽字体 + bwrap 挂载
def test_hjfy_resolves_all_six_cjk_fonts_and_mounts_in_bwrap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全部 6 个 ``HJFY_CJK_*`` 槽位 + ``HJFY_CJK_LANG=SC`` 透传至子进程并挂入 bwrap 只读面。"""
    # 在无 TeX Live 字体的构建机上也验证实际候选名和全部 6 个槽位。
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    for name in (
        "FandolSong-Regular.otf",
        "FandolSong-Bold.otf",
        "FandolHei-Regular.otf",
        "FandolHei-Bold.otf",
        "LXGWWenKaiMono-Regular.ttf",
        "FandolKai-Regular.otf",
    ):
        (fonts / name).write_bytes(b"OTTO")
    monkeypatch.setattr(hjfy_mod, "_font_search_roots", lambda: [fonts])
    real_eng = HjfyPdflatexEngine()
    real_fonts = real_eng.resolve_cjk_fonts()
    expected_slots = (
        "HJFY_CJK_SERIF",
        "HJFY_CJK_SERIF_BOLD",
        "HJFY_CJK_SANS",
        "HJFY_CJK_SANS_BOLD",
        "HJFY_CJK_MONO",
        "HJFY_CJK_ITALIC",
    )
    assert set(real_fonts) == set(expected_slots)
    for slot, fpath in real_fonts.items():
        assert fpath.is_file(), f"{slot} 路径不存在: {fpath}"

    # 2) 自定义 6 个独立目录字体均写入 env 且全部父目录挂进 bwrap extra_read
    custom_dirs: dict[str, Path] = {}
    for slot in expected_slots:
        d = tmp_path / f"font_{slot.lower()}"
        d.mkdir()
        fp = d / f"{slot.lower()}.otf"
        fp.write_bytes(b"OTTO")
        monkeypatch.setenv(slot, str(fp))
        custom_dirs[slot] = d

    monkeypatch.delenv("HJFY_CJK_LANG", raising=False)
    monkeypatch.setattr(sb, "_bwrap_capable", lambda: True)
    monkeypatch.setattr(sb, "find_tool", lambda n: f"/fake/{n}")
    calls: list[dict[str, Any]] = []

    def _fake_run(
        cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: float, **_kw: object
    ) -> tuple[int, str, float, bool]:
        _ = (cwd, timeout)
        calls.append({"cmd": list(cmd), "env": dict(env)})
        return 0, "", 0.01, False

    monkeypatch.setattr(eng_mod, "run_process", _fake_run)
    monkeypatch.setattr(sb, "run_process", _fake_run)
    wdir = tmp_path / "work"
    wdir.mkdir()
    (wdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8"
    )
    eng = HjfyPdflatexEngine(binary="/fake/hjfy-pdflatex")
    monkeypatch.setattr(eng, "ensure_fmt", lambda _b: tmp_path / "fmt")
    res = eng.compile(wdir, "main.tex", passes=1, sandbox=True)
    last = calls[-1]
    assert last["env"]["HJFY_CJK_LANG"] == HJFY_CJK_DEFAULT_LANG == "SC"
    for slot, d in custom_dirs.items():
        assert last["env"][slot].startswith(str(d))
    if sys.platform == "linux":
        assert res.sandbox_mode == "bwrap"
        srcs = _bind_sources(last["cmd"])
        for d in custom_dirs.values():
            assert str(d.resolve()) in srcs


# ================================================================ 4. Reviewer Matrix R1 & R3 真实编译冒烟
def test_real_hjfy_r1_anchor_babel_cleveref_bookmarks_and_fonts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 ``hjfy-pdflatex`` 全量 R1 矩阵：7 类 TeX 构造 + ``hyperref``/``babel``/``cleveref`` 0 错 0 乱码。"""
    bin_path = _find_real_hjfy()
    if bin_path is None:
        pytest.skip("hjfy-pdflatex binary not available")
    monkeypatch.setenv("HJFY_PDFLATEX_BIN", bin_path)

    tex = (
        "\\documentclass{article}\n"
        "\\usepackage[english]{babel}\n"
        "\\usepackage{amsmath,amsthm}\n"
        "\\usepackage[table]{xcolor}\n"
        "\\usepackage{multirow}\n"
        "\\usepackage{hyperref}\n"
        "\\usepackage[capitalize,noabbrev]{cleveref}\n"
        "\\newtheorem{theorem}{Theorem}\n"
        "\\begin{document}\n"
        "\\begin{abstract}这是摘要内容，用于校验本地化标题。\\end{abstract}\n"
        "\\section{引言}\\label{sec:intro}\n\n"
        "\\leavevmode\\TLXCB{50001}第一段包含宋体正文、\\textbf{粗宋体}、"
        "\\textsf{无衬线黑体 \\textbf{粗黑体}}、\\texttt{等宽中文}与\\textit{楷体斜体}。"
        "引用\\cref{sec:intro}、\\Cref{fig:one}、\\cref{tab:one}、\\cref{eq:one}与\\cref{thm:one}。\\TLXCE{}\n\n"
        "\\noindent\\TLXCB{50002}无缩进段落测试，校验锚点在水平模式发射。\\TLXCE{}\n\n"
        "\\TLXCB{50003}\\[ x = 1 \\]\\TLXCE{}\n\n"
        "\\begin{equation}\\label{eq:one} E = mc^2 \\end{equation}\n"
        "\\begin{theorem}\\label{thm:one} 这是一个测试定理。\\end{theorem}\n"
        "\\begin{itemize}\n"
        "  \\item \\leavevmode\\TLXCB{50004}列表项正文内容。\\TLXCE{}\n"
        "\\end{itemize}\n"
        "\\begin{table}[ht]\n"
        "  \\centering\n"
        "  \\begin{tabular}{ll}\n"
        "    \\rowcolor{gray!15}\\multicolumn{2}{c}{\\TLXCB{50005}合并表头\\TLXCE{}} \\\\\n"
        "    \\TLXCB{50006}左列数值\\TLXCE{} & \\TLXCB{50007}右列数值\\TLXCE{} \\\\\n"
        "  \\end{tabular}\n"
        "  \\caption{示例表格}\\label{tab:one}\n"
        "\\end{table}\n"
        "\\leavevmode\\TLXCB{50008}包含嵌套脚注的段落\\footnote{\\TLXCB{50009}脚注内独立锚点正文。\\TLXCE{}}以及后续文字。\\TLXCE{}\n\n"
        "\\section{\\TLXCB{50010}保护宏书签测试\\TLXCE{}}\\label{sec:two}\n\n"
        "\\leavevmode\\TLXCB{50011}第二节正文，内嵌跳过数学锚点$\\TLXCB{50012}y=2\\TLXCE{}$以及后续空格测试："
        "referring to\\TLXCE{} \\hyperref[sec:intro]{the first section}。\n"
        "\\begin{figure}[ht]\\centering\\fbox{图框}\\caption{第一张图}\\label{fig:one}\\end{figure}\n"
        "\\selectlanguage{english}\n"
        "\\begin{figure}[ht]\\centering\\fbox{图框二}\\caption{切语后的图}\\label{fig:two}\\end{figure}\n"
        "\\end{document}\n"
    )
    (tmp_path / "main.tex").write_text(tex, encoding="utf-8")
    prepare_build(
        tmp_path, "main.tex", "hjfy-pdflatex", expect_cjk=True, seq_marks=True
    )

    eng = HjfyPdflatexEngine()
    res = eng.compile(tmp_path, "main.tex", passes=2, timeout=90.0)
    assert res.has_pdf, res.log_text[-1500:]
    assert res.pdf is not None
    v = judge_compile(res, expect_cjk=True)
    assert v.status == "clean", f"verdict={v}, log={res.log_text[-1200:]}"
    assert "Token not allowed in a PDF string" not in res.log_text

    # 1) 书签 0 乱码检查（pymupdf doc.get_toc()）
    doc = pymupdf.open(res.pdf)
    try:
        toc = doc.get_toc()
        titles = [row[1] for row in toc]
        assert titles == ["引言", "保护宏书签测试"], f"unexpected TOC: {toc}"
        for title in titles:
            assert "/TLXC" not in title
            assert "BDC" not in title
            assert "EMC" not in title
            assert "pdfliteral" not in title

        full_text = "\n".join(page.get_text() for page in doc)
        for token in ("摘要", "第1节", "图1", "表1", "式(1)", "定理1", "图2"):
            assert token in full_text, (
                f"missing localized token {token!r} in:\n{full_text}"
            )
        assert "Figure 1" not in full_text
        assert "Figure 2" not in full_text
        assert "Table 1" not in full_text
        # R1-B1: \TLXCE{} 保持 State M，绝不吞掉与后续 \hyperref 之间的空格（归一化行折换行后校验）
        flat_text = " ".join(full_text.split())
        assert "referring to the first section" in flat_text

        # 验证嵌入式 CJK 字体多样化（Serif + Sans + Mono + Italic 均生效）
        hjfy_fonts = {f[3] for page in doc for f in page.get_fonts() if "HJFY" in f[3]}
        min_distinct_cjk_fonts = 4
        assert len(hjfy_fonts) >= min_distinct_cjk_fonts, f"HJFY fonts: {hjfy_fonts}"
    finally:
        doc.close()

    # 2) BDC/EMC 100% 配对 + 锚点提取（vmode 50003 与内嵌 mmode 50012 安全跳过，其余全中）
    _total_bdc, total_tlxc = _assert_balanced_bdc_emc(res.pdf)
    assert total_tlxc >= 8  # noqa: PLR2004
    cs = _char_stream(res.pdf, collect_marks=True)
    marks = cs.marks
    vmode_skipped_seq = 3
    mmode_skipped_seq = 12
    for expected_seq in (1, 2, 4, 5, 6, 7, 8, 9, 11):
        assert expected_seq in marks, (
            f"seq {expected_seq} missing from marks {sorted(marks)}"
        )
    assert vmode_skipped_seq not in marks
    assert mmode_skipped_seq not in marks


def test_real_hjfy_reactive_twocolumn_float_sizing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 ``hjfy-pdflatex`` 双栏文档：被动 ``FLOAT_SIZING`` 无 ``graphicx`` 冲突且按 ``\\hsize`` 区分单/双栏浮体。"""
    bin_path = _find_real_hjfy()
    if bin_path is None:
        pytest.skip("hjfy-pdflatex binary not available")
    monkeypatch.setenv("HJFY_PDFLATEX_BIN", bin_path)

    tex = (
        "\\documentclass[twocolumn]{article}\n"
        "\\usepackage[draft]{graphicx}\n"
        "\\begin{document}\n"
        "\\begin{figure}[ht]\\centering\\hbox{\\rule{300pt}{20pt}}\\caption{单栏超宽图}\\end{figure}\n"
        "\\begin{figure*}[t]\\centering\\hbox{\\rule{550pt}{20pt}}\\caption{通栏超宽图}\\end{figure*}\n"
        "这里是一段用于校验双栏被动浮体缩放的中文正文，包含足够数量的汉字以通过编译质量门禁。\n"
        "\\end{document}\n"
    )
    (tmp_path / "main.tex").write_text(tex, encoding="utf-8")
    ctx = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    eng = HjfyPdflatexEngine()
    assert float_oversize_fit(ctx, eng, None).applied
    res = eng.compile(tmp_path, "main.tex", passes=1, timeout=60.0)
    assert res.has_pdf
    assert "Option clash for package graphicx" not in res.log_text
    assert judge_compile(res, expect_cjk=True).status == "clean"
    fit_lines = [ln for ln in res.log_text.splitlines() if "TeXlate-Float-Fit:" in ln]
    expected_fits = 2
    assert len(fit_lines) == expected_fits, fit_lines
    assert "width 300.0pt; limit 229.5pt" in fit_lines[0]
    assert "width 550.0pt; limit 469.0pt" in fit_lines[1]


def test_real_hjfy_r3_compute_seqpos_unmarked_short_heading_and_caption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 ``hjfy-pdflatex`` R3 验收：``compute_seqpos`` 精准对齐无标短中文标题（``引言``）与浮动图题。"""
    bin_path = _find_real_hjfy()
    if bin_path is None:
        pytest.skip("hjfy-pdflatex binary not available")
    monkeypatch.setenv("HJFY_PDFLATEX_BIN", bin_path)

    en_p1 = (
        "Modern machine learning systems rely on large-scale optimization algorithms "
        "to train deep neural networks across diverse scientific and engineering domains. "
        "Understanding convergence stability under large step sizes remains essential."
    )
    en_p2 = (
        "We evaluate our proposed optimization scheme on standard benchmark datasets "
        "and compare wall-clock runtime, gradient norm stability, and generalization accuracy "
        "against multiple strong baseline methods in controlled ablation studies."
    )
    zh_p1 = (
        "现代机器学习系统高度依赖大规模优化算法，用于在多元科学与工程领域中训练深度神经网络。"
        "深入理解大步长条件下的收敛稳定性，对于提升训练效率与数值可靠性仍然具有至关重要的理论意义与实践价值。"
    )
    zh_p2 = (
        "我们在多个标准基准数据集上全面评估所提出的优化方案，并在受控消融实验条件下与多种强基线方法对比"
        "墙钟运行耗时、梯度范数稳定性以及最终泛化精度等核心评测指标。"
    )
    en_chunks = [
        (0, "Introduction"),
        (1, en_p1),
        (2, "Model Architecture Overview"),
        (3, "Experiments"),
        (4, en_p2),
    ]
    zh_chunks = [
        (0, "引言"),
        (1, zh_p1),
        (2, "模型架构全景对比示意图"),
        (3, "实验"),
        (4, zh_p2),
    ]

    def _build_tex(items: list[tuple[int, str]], *, is_zh: bool) -> str:
        # 模拟 mark_moving=False：\section 与 \caption 不挂 \TLXCB，正文段落挂 \leavevmode\TLXCB
        _ = is_zh
        return (
            "\\documentclass{article}\n"
            "\\usepackage{hyperref}\n"
            "\\begin{document}\n"
            f"\\section{{{items[0][1]}}}\n\n"
            f"\\leavevmode\\TLXCB{{50001}}{items[1][1]}\\TLXCE{{}}\n\n"
            "\\begin{figure}[t]\n"
            "  \\centering\\fbox{ARCH}\n"
            f"  \\caption{{{items[2][1]}}}\n"
            "\\end{figure}\n\n"
            f"\\section{{{items[3][1]}}}\n\n"
            f"\\leavevmode\\TLXCB{{50004}}{items[4][1]}\\TLXCE{{}}\n"
            "\\end{document}\n"
        )

    en_dir = tmp_path / "en"
    zh_dir = tmp_path / "zh"
    en_dir.mkdir()
    zh_dir.mkdir()
    (en_dir / "main.tex").write_text(
        _build_tex(en_chunks, is_zh=False), encoding="utf-8"
    )
    (zh_dir / "main.tex").write_text(
        _build_tex(zh_chunks, is_zh=True), encoding="utf-8"
    )

    prepare_build(en_dir, "main.tex", "hjfy-pdflatex", expect_cjk=False, seq_marks=True)
    prepare_build(zh_dir, "main.tex", "hjfy-pdflatex", expect_cjk=True, seq_marks=True)

    eng = HjfyPdflatexEngine()
    en_res = eng.compile(en_dir, "main.tex", passes=2, timeout=90.0)
    zh_res = eng.compile(zh_dir, "main.tex", passes=2, timeout=90.0)
    assert en_res.has_pdf
    assert en_res.pdf is not None
    assert zh_res.has_pdf
    assert zh_res.pdf is not None
    assert judge_compile(en_res, expect_cjk=False).status == "clean"
    assert judge_compile(zh_res, expect_cjk=True).status == "clean"

    align = build_alignment(en_res.pdf, zh_res.pdf)
    dual_chunks = [
        {"seq": seq, "en": en_txt, "zh": zh_txt}
        for (seq, en_txt), (_, zh_txt) in zip(en_chunks, zh_chunks, strict=True)
    ]
    seqpos = compute_seqpos(
        en_res.pdf, zh_res.pdf, dual_chunks, pairs=align.get("pairs")
    )

    for seq in (0, 1, 2, 3, 4):
        entry = seqpos.get(str(seq))
        assert entry is not None, f"seq {seq} 未对位: {seqpos}"
        assert "o" in entry, f"seq {seq} 缺原文位置: {entry}"
        assert "t" in entry, f"seq {seq} 缺译文位置: {entry}"
        assert entry["o"]["page"] == 1
        assert entry["t"]["page"] == 1
    # 顺序性验证：引言(0) < 第一段(1) < 实验(3) < 第二段(4)
    assert seqpos["0"]["t"]["fraction"] < seqpos["1"]["t"]["fraction"]
    assert seqpos["1"]["t"]["fraction"] < seqpos["3"]["t"]["fraction"]
    assert seqpos["3"]["t"]["fraction"] < seqpos["4"]["t"]["fraction"]


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("xelatex") is None, reason="xelatex not installed")
def test_real_xelatex_anchor_preamble_and_bookmarks(tmp_path: Path) -> None:
    """真实 ``xelatex`` 路径：同一套 ``\\TLXCB``/``\\TLXCE{}`` 自动走 ``\\special{pdf:code ...}``，书签 0 乱码且空格与嵌套栈完整。"""
    tex = (
        "\\documentclass{article}\n"
        "\\usepackage{hyperref}\n"
        "\\begin{document}\n"
        "\\section{\\TLXCB{50001}引言\\TLXCE{}}\\label{sec:1}\n\n"
        "\\leavevmode\\TLXCB{50002}XeLaTeX 路径下的中文正文测试段落，包含足够数量的中文字符以通过质量门禁校验，"
        "内嵌数学跳过$\\TLXCB{50003}a+b\\TLXCE{}$且保留空格：referring to\\TLXCE{} "
        "\\hyperref[sec:1]{\\TLXCB{50004}the first section\\TLXCE{}}。\n"
        "\\end{document}\n"
    )
    (tmp_path / "main.tex").write_text(tex, encoding="utf-8")
    prepare_build(tmp_path, "main.tex", "xelatex", expect_cjk=True, seq_marks=True)

    eng = XelatexEngine()
    res = eng.compile(tmp_path, "main.tex", passes=2, timeout=120.0)
    assert res.has_pdf, res.log_text[-1500:]
    assert res.pdf is not None
    assert judge_compile(res, expect_cjk=True).status == "clean"
    assert "Token not allowed in a PDF string" not in res.log_text

    doc = pymupdf.open(res.pdf)
    try:
        assert [row[1] for row in doc.get_toc()] == ["引言"]
        full_text = "\n".join(page.get_text() for page in doc)
        # R1-B1: State M 保留 to 与 the 之间的空格
        assert "referring to the first section" in full_text
    finally:
        doc.close()

    _total_bdc, total_tlxc = _assert_balanced_bdc_emc(res.pdf)
    assert total_tlxc >= 2  # noqa: PLR2004
    cs = _char_stream(res.pdf, collect_marks=True)
    marks = cs.marks
    assert 2 in marks  # noqa: PLR2004
    assert 4 in marks  # noqa: PLR2004
    # R1-M2: 内层 mmode 锚点安全压 0 跳过，不提前闭合外层 50002 的 BDC
    assert 3 not in marks  # noqa: PLR2004


def test_anchor_and_hjfy_constants_sanity() -> None:
    """核心常量结构契约守卫。"""
    assert r"\def\@tlx@stk{}" in ANCHOR_PREAMBLE
    assert r"\DeclareRobustCommand{\TLXCE}[1]" in ANCHOR_PREAMBLE
    assert r"\let\TLXCB\@gobble\let\TLXCE\@gobble" in ANCHOR_PREAMBLE
    assert r"\ifdefined\pdfliteral" in ANCHOR_PREAMBLE
    assert r"\special{pdf:code /TLXC <</MCID #1>> BDC}" in ANCHOR_PREAMBLE
    assert (
        r"\@ifundefined{abstractname}{}{\def\abstractname{摘要}}"
        in HJFY_ZH_LOCALIZATION
    )
    assert r"\crefname{section}{节}{节}" in HJFY_ZH_LOCALIZATION
    assert r"\crefname{section}{第}" not in HJFY_ZH_LOCALIZATION
    assert r"\xdef\texlate@maxw{\the\hsize}" in FLOAT_SIZING
