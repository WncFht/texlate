r"""Phase 2 Clean-Slate 编译内核核心回归与真实 ``hjfy-pdflatex`` 冒烟套件。

覆盖：
- ``route_project`` / ``engine_for`` 两态路由与 ``tectonic`` 彻底清零；
- ``HjfyPdflatexEngine`` 字体/预热/EPS 预转/轻中文标签 + 真 ``hjfy-pdflatex`` +
  ``bwrap`` + ``\pdfliteral page`` ``/TLXC`` BDC 端到端冒烟；
- ``XelatexEngine`` 精简 pdfTeX 剥离与 ``ctex`` 注入；
- ``prepare_common`` 驱动选项剥离（不硬写 ``xetex``）与 UTF-8 归一；
- 纯 Python ``taxonomy`` + 单遍 ``judge_compile``；
- ``run_fixloop`` 三条 ``hjfy -> xelatex`` 零重译快速退出 Gate、Precheck、
  ``legacy_journal_shim``、地板回滚与 ``CaseSink``；
- ``toolchain`` ``ToolSpec``/``HJFY_PDFLATEX_BIN``；
- ``compile/align`` 严格 ``/TLXC`` BDC 判定与 ``ContextVar`` 并发隔离。
"""

from __future__ import annotations

import os
import signal
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pypdf.generic import DictionaryObject, NameObject, NumberObject

from texlate.compile import toolchain
from texlate.compile.align.stream import _bdc_seq, _char_stream
from texlate.compile.cases import CaseSink
from texlate.compile.engine import (
    CompRes,
    HjfyPdflatexEngine,
    XelatexEngine,
    engine_for,
    route_project,
)
from texlate.compile.fixloop import precheck_pass, run_fixloop
from texlate.compile.judge import judge_compile
from texlate.compile.prepare import prepare_common
from texlate.compile.taxonomy import classify_parsed_log, logfix_bucket_rx
from texlate.core.texlog import parse_log_text
from texlate.latex.api import parse_tex
from texlate.latex.reconstruct import reconstruct

if TYPE_CHECKING:
    from collections.abc import Callable

_LOCAL_HJFY = Path(
    "/home/fanghaotian/.gemini/antigravity-cli/brain/"
    "faa563ef-94db-409a-b7ef-ce6c8cc9f120/scratch/bin/"
    "hjfy-pdflatex-v0.1.4-linux-x86_64/hjfy-pdflatex"
)


# ---------------------------------------------------------------- 路由与工厂
def test_route_project_defaults_and_unicode_detection(tmp_path: Path) -> None:
    """默认路由 ``hjfy-pdflatex -> xelatex``；含 ``fontspec`` 强制 ``xelatex``。"""
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n",
        encoding="utf-8",
    )
    dec = route_project(plain)
    assert dec.engines == ("hjfy-pdflatex", "xelatex")
    assert dec.requires_xetex is False
    assert route_project(plain, hjfy_enabled=False).engines == ("xelatex",)

    uni = tmp_path / "uni"
    uni.mkdir()
    (uni / "main.tex").write_text(
        "\\documentclass{article}\n\\usepackage{fontspec}\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    udec = route_project(uni)
    assert udec.engines == ("xelatex",)
    assert udec.requires_xetex is True


def test_engine_for_families_and_tectonic_removed() -> None:
    """``engine_for`` 只认 ``hjfy-pdflatex``/``xelatex``，拒绝 ``tectonic``。"""
    h = engine_for("hjfy-pdflatex")
    x = engine_for("xelatex")
    assert h.family == "pdftex"
    assert x.family == "xetex"
    assert not hasattr(h, "mark_style")
    assert not hasattr(x, "mark_style")
    with pytest.raises(ValueError, match="unsupported engine"):
        engine_for("tectonic")


# ---------------------------------------------------------------- prepare_common
def test_prepare_common_strips_dvips_without_forcing_xetex(tmp_path: Path) -> None:
    """引擎无关卫生：剥 ``[dvips]`` 而不强插 ``[xetex]``，统一 ``inputenc`` 为 ``utf8``。"""
    main = tmp_path / "main.tex"
    main.write_text(
        "\\documentclass{article}\n"
        "\\usepackage[latin1]{inputenc}\n"
        "\\usepackage[dvips]{graphicx}\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    (tmp_path / "aipcheck.tex").write_text(
        "% aipcheck interactive check\n\\typein{Enter file name}\n", encoding="utf-8"
    )
    prepare_common(tmp_path, "main.tex")
    out = main.read_text(encoding="utf-8")
    assert "[dvips]" not in out
    assert "[xetex]" not in out
    assert "\\usepackage[utf8]{inputenc}" in out
    assert "\\endinput" in (tmp_path / "aipcheck.tex").read_text(encoding="utf-8")


# ---------------------------------------------------------------- Hjfy & Xelatex prepare
def test_hjfy_prepare_zh_labels_and_eps_graceful_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``hjfy`` 仅在 ``expect_cjk=True`` 时注 9 行轻标签；缺 ``gs`` 时 EPS 预转静默跳过。"""
    eng = HjfyPdflatexEngine()
    tex = (
        "\\documentclass{article}\n"
        "\\usepackage[xetex]{hyperref}\n"
        "\\begin{document}\n中文正文\n\\end{document}\n"
    )
    (tmp_path / "main.tex").write_text(tex, encoding="utf-8")
    (tmp_path / "fig.eps").write_text("%!PS-Adobe-3.0 EPSF-3.0\n", encoding="utf-8")
    monkeypatch.setattr("texlate.compile.engine.hjfy.find_tool", lambda _n: None)

    en_info = eng.prepare(tmp_path, "main.tex", expect_cjk=False)
    assert en_info.get("zh_localization") == "skipped"
    assert "表格目录" not in (tmp_path / "main.tex").read_text(encoding="utf-8")

    zh_info = eng.prepare(tmp_path, "main.tex", expect_cjk=True)
    assert zh_info.get("zh_localization") == "injected"
    body = (tmp_path / "main.tex").read_text(encoding="utf-8")
    assert "表格目录" in body
    assert "[xetex]" not in body


def test_xelatex_prepare_strips_pdftex_and_injects_cjk(tmp_path: Path) -> None:
    """``XelatexEngine.prepare`` 剥 ``\\pdfoutput`` 并注入 ``ctex``。"""
    (tmp_path / "main.tex").write_text(
        "\\pdfoutput=1\n\\documentclass{article}\n\\usepackage{cmap}\n"
        "\\begin{document}\n中文\n\\end{document}\n",
        encoding="utf-8",
    )
    eng = XelatexEngine()
    eng.prepare(tmp_path, "main.tex", expect_cjk=True)
    out = (tmp_path / "main.tex").read_text(encoding="utf-8")
    assert "\\pdfoutput=1" not in out
    assert "{ctex}" in out


# ---------------------------------------------------------------- taxonomy & judge
def test_taxonomy_buckets_and_single_pass_judge(tmp_path: Path) -> None:
    """纯 Python 分类学与单遍 ``judge_compile``（零 YAML、零二次日志解析）。"""
    for bucket in ("infra", "struct", "filelevel"):
        assert logfix_bucket_rx(bucket).pattern

    pdf = tmp_path / "main.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% minimal\n")
    pl = parse_log_text("! LaTeX Error: File `elsart.cls' not found.\nl.1\n")
    assert classify_parsed_log(pl) == ("missing_file", "elsart.cls")

    res = CompRes(
        engine="hjfy-pdflatex",
        ok=False,
        pdf=pdf,
        pdf_bytes=pdf.stat().st_size,
        parsed_log=pl,
        rc=1,
    )
    v = judge_compile(res, expect_cjk=False)
    assert v.status == "partial"
    assert v.category == "missing_file"
    assert v.payload == "elsart.cls"


# ---------------------------------------------------------------- fixloop gates & rules
class _StubEngine:
    """可编程引擎替身（测试 3 条 Gate 与循环规则）。"""

    family = "pdftex"
    caps: frozenset[str] = frozenset()

    def __init__(
        self,
        name: str,
        handler: Callable[[Path, str, int], CompRes],
    ) -> None:
        self.name = name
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

    def install_file(
        self, fname: str, *, font_related: bool = False
    ) -> tuple[bool, str | None]:
        _ = (fname, font_related)
        return False, None

    def rebuild_fontmaps(self) -> bool:
        return False

    def filemap(self, fname: str) -> list[str]:
        _ = fname
        return []


@pytest.mark.parametrize(
    ("kind", "make_res"),
    [
        (
            "sigsegv",
            lambda _w: CompRes(
                engine="hjfy-pdflatex",
                ok=False,
                rc=-int(signal.SIGSEGV),
                killed_signal=int(signal.SIGSEGV),
                parsed_log=parse_log_text(""),
            ),
        ),
        (
            "fontspec",
            lambda _w: CompRes(
                engine="hjfy-pdflatex",
                ok=False,
                rc=1,
                parsed_log=parse_log_text(
                    '! Fatal fontspec error: "cannot-use-pdftex"\n'
                ),
            ),
        ),
        (
            "missing_glyph",
            lambda _w: CompRes(
                engine="hjfy-pdflatex",
                ok=False,
                rc=1,
                parsed_log=parse_log_text(
                    "! LaTeX Error: Unicode character α (U+03B1) not set up for use with LaTeX.\n"
                ),
            ),
        ),
    ],
)
def test_fixloop_hjfy_fast_fallback_gates(
    tmp_path: Path,
    kind: str,
    make_res: Callable[[Path], CompRes],
) -> None:
    """3 条 ``hjfy -> xelatex`` Gate 均在第 1 轮立刻中止并返回 ``fallback_engine='xelatex'``。"""
    _ = kind
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    eng = _StubEngine("hjfy-pdflatex", lambda w, _m, _n: make_res(w))
    sink = CaseSink(tmp_path / "cases.jsonl")
    out = run_fixloop(tmp_path, eng, main_rel="main.tex", case_sink=sink)
    assert out.verdict == "fallback:xelatex"
    assert out.fallback_engine == "xelatex"
    assert eng.round_n == 1
    assert (tmp_path / "cases.jsonl").read_text(encoding="utf-8").strip()


def test_fixloop_legacy_journal_shim_and_precheck(tmp_path: Path) -> None:
    """``precheck_pass`` 剥子档导言；``legacy_journal_shim`` 落 ``elsart.cls`` 替身。"""
    (tmp_path / "sub.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nBody\n\\end{document}\n",
        encoding="utf-8",
    )
    (tmp_path / "main.tex").write_text(
        "% !TEX program = pdflatex\n"
        "\\documentclass{elsart}\n"
        "\\begin{document}\n\\input{sub}\n\\end{document}\n",
        encoding="utf-8",
    )

    def _handler(wdir: Path, main: str, rnd: int) -> CompRes:
        if (wdir / "elsart.cls").is_file():
            pdf = wdir / Path(main).with_suffix(".pdf").name
            pdf.write_bytes(b"%PDF-1.4\n% ok\n")
            return CompRes(
                engine="hjfy-pdflatex",
                ok=True,
                pdf=pdf,
                pdf_bytes=pdf.stat().st_size,
                parsed_log=parse_log_text("Output written on main.pdf (1 page).\n"),
                rc=0,
            )
        _ = rnd
        return CompRes(
            engine="hjfy-pdflatex",
            ok=False,
            parsed_log=parse_log_text(
                "! LaTeX Error: File `elsart.cls' not found.\nl.1\n"
            ),
            rc=1,
        )

    eng = _StubEngine("hjfy-pdflatex", _handler)
    pre = precheck_pass(tmp_path, eng, main_rel="main.tex")
    assert any(a["rule"] == "subfile_docclass_strip" for a in pre["actions"])
    assert any(a["rule"] == "build_directive_harvest" for a in pre["actions"])

    out = run_fixloop(tmp_path, eng, main_rel="main.tex")
    assert out.verdict == "clean"
    assert (tmp_path / "elsart.cls").is_file()
    assert "\\LoadClassWithOptions{elsarticle}" in (tmp_path / "elsart.cls").read_text(
        encoding="utf-8"
    )
    assert "elsart.cls" in out.overlay_files


# ---------------------------------------------------------------- toolchain & align
def test_toolchain_hjfy_env_override_and_refuses_unhashed_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``HJFY_PDFLATEX_BIN`` 优先解析；缺 sha256 钉值时拒绝盲下。"""
    fake_bin = tmp_path / "hjfy-pdflatex"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("HJFY_PDFLATEX_BIN", str(fake_bin))
    assert toolchain.resolve_tool("hjfy-pdflatex") == str(fake_bin)

    monkeypatch.delenv("HJFY_PDFLATEX_BIN", raising=False)
    monkeypatch.setenv("TEXLATE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TEXLATE_NO_DOWNLOAD", "0")
    monkeypatch.setattr(toolchain, "find_tool", lambda _n: None)
    # 通过运行时的架构归一化路径核对发布文件名和已有校验值。
    assert (
        "github.com/nwind/hjfy-pdflatex/" in toolchain.HJFY_PDFLATEX_SPEC.url_template
    )
    sha256_hex_len = 64
    for system, platform in (("Linux", "linux"), ("Darwin", "macos")):
        for machine, arch in (
            ("x86_64", "x86_64"),
            ("aarch64", "aarch64"),
            ("arm64", "aarch64"),
        ):
            url, sha, _ = toolchain.asset_for(
                toolchain.HJFY_PDFLATEX_SPEC, system, machine
            )
            assert url.endswith(f"-{platform}-{arch}.tar.gz")
            assert len(sha) == sha256_hex_len

    unhashed = toolchain.ToolSpec(
        name="hjfy-pdflatex",
        version="0.1.4",
        assets={("Linux", "x86_64"): ("hjfy-pdflatex-v0.1.4-linux-x86_64.tar.gz", "")},
        url_template=toolchain.HJFY_PDFLATEX_SPEC.url_template,
    )
    with pytest.raises(RuntimeError, match="sha256"):
        toolchain.install_tool(unhashed, system="Linux", machine="x86_64")


def test_align_bdc_strict_tlxc_tag_and_thread_safety() -> None:
    """``_bdc_seq`` 严格要求 ``/TLXC`` + ``MCID >= 50000``，拒外国 ``/Artifact``。"""
    expected_seq = 7
    props = DictionaryObject({NameObject("/MCID"): NumberObject(50000 + expected_seq)})
    assert _bdc_seq([NameObject("/TLXC"), props]) == expected_seq
    assert _bdc_seq([NameObject("/Artifact"), props]) == -1
    low = DictionaryObject({NameObject("/MCID"): NumberObject(42)})
    assert _bdc_seq([NameObject("/TLXC"), low]) == -1


# ---------------------------------------------------------------- 真实 hjfy-pdflatex 冒烟
def _find_real_hjfy() -> str | None:
    env_bin = os.environ.get("HJFY_PDFLATEX_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    if _LOCAL_HJFY.is_file():
        return str(_LOCAL_HJFY)
    return toolchain.resolve_tool("hjfy-pdflatex")


def test_real_hjfy_pdflatex_chinese_and_pdfliteral_tlxc_anchors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 ``hjfy-pdflatex`` + ``bwrap`` 编译中文文档并验证 ``/TLXC`` BDC 锚点提取。"""
    bin_path = _find_real_hjfy()
    if bin_path is None:
        pytest.skip("hjfy-pdflatex binary not available in test environment")
    monkeypatch.setenv("HJFY_PDFLATEX_BIN", bin_path)

    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "This is a longer English paragraph that will be translated into Chinese.\n\n"
        "Second paragraph with mathematical formula $E = mc^2$ and text.\n"
        "\\end{document}\n"
    )
    scan = parse_tex(src)
    trans = {
        c.id: (
            "引言"
            if "Introduction" in c.content
            else "这是一段通过主力引擎编译的中文自然段，包含公式 $E = mc^2$ 与标点。"
        )
        for c in scan.chunks
    }
    zh_tex = reconstruct(
        scan,
        trans,
        mark_seq0=0,
        mark_moving=False,
    )
    assert "\\TLXCB{" in zh_tex
    assert "\\pdfliteral direct" not in zh_tex

    (tmp_path / "main.tex").write_text(zh_tex, encoding="utf-8")
    from texlate.compile.engine import prepare_build  # noqa: PLC0415

    prepare_build(
        tmp_path, "main.tex", "hjfy-pdflatex", expect_cjk=True, seq_marks=True
    )
    eng = HjfyPdflatexEngine()
    res = eng.compile(tmp_path, "main.tex", passes=1, timeout=60.0)
    assert res.has_pdf
    assert res.pdf is not None
    min_pdf_bytes = 2000
    assert res.pdf_bytes > min_pdf_bytes

    v = judge_compile(res, expect_cjk=True)
    assert v.status == "clean", f"unexpected verdict: {v}"
    min_cjk_chars = 10
    assert v.cjk_chars > min_cjk_chars

    # 并发提取 /TLXC BDC 锚点（同时验证 ContextVar 字体缓存线程安全）
    def _extract(_i: int) -> list[int]:
        cs = _char_stream(res.pdf, collect_marks=True)  # type: ignore[arg-type]
        return sorted(cs.marks)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_extract, range(4)))
    assert all(r == results[0] and len(r) >= 1 for r in results)


# ---------------------------------------------------------------- 审阅回归钉点
def test_fixloop_tail_salvage_passes_best_effort_true(tmp_path: Path) -> None:
    """兜底抢救趟必须向引擎透传 ``best_effort=True`` 并返回 ``best_effort_pdf``。"""
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    seen_best_effort: list[bool] = []

    class _BestEffortEngine(_StubEngine):
        family = "xetex"

        def compile(self, wdir: Path, main: str, **kw: object) -> CompRes:
            be = bool(kw.get("best_effort", False))
            seen_best_effort.append(be)
            if be:
                pdf = wdir / Path(main).with_suffix(".pdf").name
                pdf.write_bytes(b"%PDF-1.4\n% salvaged\n")
                return CompRes(
                    engine="xelatex",
                    ok=True,
                    pdf=pdf,
                    pdf_bytes=pdf.stat().st_size,
                    parsed_log=parse_log_text("! minor err\n"),
                    rc=1,
                )
            return CompRes(
                engine="xelatex",
                ok=False,
                parsed_log=parse_log_text(
                    "! Undefined control sequence.\nl.1 \\nope\n"
                ),
                rc=1,
            )

    eng = _BestEffortEngine("xelatex", lambda _w, _m, _n: CompRes(engine="xelatex"))
    out = run_fixloop(tmp_path, eng, main_rel="main.tex", max_rounds=2)
    assert out.verdict == "best_effort_pdf"
    assert seen_best_effort == [False, True]


def test_engine_compile_sigsegv_partial_pdf_no_retry_no_bib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """部分 PDF + SIGSEGV（-11）：仅跑 1 趟、不跑 bib、立刻返回 ``killed_signal=11``。"""
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHi\\cite{a}\n\\end{document}\n",
        encoding="utf-8",
    )
    (tmp_path / "refs.bib").write_text("@article{a, title={A}}\n", encoding="utf-8")
    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kw: object) -> tuple[int, str, float, bool]:
        calls.append(cmd)
        (tmp_path / "main.pdf").write_bytes(b"%PDF-1.4\n% partial\n")
        (tmp_path / "main.aux").write_text(
            "\\citation{a}\n\\bibdata{refs}\n", encoding="utf-8"
        )
        return (
            -int(signal.SIGSEGV),
            "Rerun to get cross-references right.\n",
            0.05,
            False,
        )

    monkeypatch.setattr("texlate.compile.engine.base.run_process", _fake_run)
    monkeypatch.setattr("texlate.compile.engine.base.find_tool", lambda n: f"/fake/{n}")
    eng = HjfyPdflatexEngine(binary="/fake/hjfy-pdflatex")
    monkeypatch.setattr(eng, "ensure_fmt", lambda _b: tmp_path / "fmt")
    monkeypatch.setattr(eng, "resolve_cjk_fonts", dict)

    res = eng.compile(tmp_path, "main.tex", passes=2, sandbox=False)
    assert res.killed_signal == int(signal.SIGSEGV)
    assert res.passes == 1
    assert res.bib_ran == []
    assert len(calls) == 1


def test_extract_tar_safely_enforces_member_and_size_caps(tmp_path: Path) -> None:
    """恶意 tar blob 受成员数、单文件与总字节三道上限封顶。"""
    import io  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    from texlate.compile.fixops.precheck import _extract_tar_safely  # noqa: PLC0415

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for i in range(6):
            data = b"x" * 100
            info = tarfile.TarInfo(f"f{i}.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    blob = tmp_path / "bundle.blob"
    blob.write_bytes(buf.getvalue())

    out_dir = tmp_path / "out1"
    out_dir.mkdir()
    max_members = 3
    assert _extract_tar_safely(blob, out_dir, max_members=max_members) == max_members

    out_dir2 = tmp_path / "out2"
    out_dir2.mkdir()
    assert _extract_tar_safely(blob, out_dir2, max_member_bytes=50) == 0

    out_dir3 = tmp_path / "out3"
    out_dir3.mkdir()
    assert _extract_tar_safely(blob, out_dir3, max_total_bytes=250) == 0
