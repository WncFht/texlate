r"""``hjfy.py`` 并行 EPS/PS 预转去重、二进制哈希缓存与字体缓存环境变量失效测试。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

import texlate.compile.engine.hjfy as hjfy_mod
import texlate.compile.project.graphics as graphics_mod
from texlate.compile.engine.hjfy import HjfyPdflatexEngine


def test_preconvert_eps_ps_deduplicates_collisions_and_runs_parallel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同目录 ``fig.eps`` + ``fig.ps`` 按目标 ``fig.pdf`` 去重，多文件并发转换且顺序稳定。"""
    (tmp_path / "fig.eps").write_bytes(b"%!PS-Adobe-3.0\n")
    (tmp_path / "fig.ps").write_bytes(b"%!PS-Adobe-3.0\n")
    (tmp_path / "other.eps").write_bytes(b"%!PS-Adobe-3.0\n")
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\includegraphics{fig.eps}\n"
        "\\includegraphics{other.eps}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        graphics_mod, "find_tool", lambda n: "/fake/gs" if n == "gs" else None
    )

    lock = threading.Lock()
    seen_sources: list[str] = []
    barrier = threading.Barrier(2, timeout=2.0)

    def _fake_run_process(
        cmd: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout: float,
    ) -> tuple[int, str, float, bool]:
        _ = (cwd, env, timeout)
        src_path = Path(cmd[-1])
        out_arg = next(a for a in cmd if a.startswith("-sOutputFile="))
        out_path = Path(out_arg.split("=", 1)[1])
        with lock:
            seen_sources.append(src_path.name)
        # 若未并发执行，两文件互相等待会在 barrier 上超时失败
        barrier.wait()
        out_path.write_bytes(b"%PDF-1.4\n% stub\n")
        return 0, "", 0.01, False

    monkeypatch.setattr(graphics_mod, "run_process", _fake_run_process)

    eng = HjfyPdflatexEngine(binary="/fake/hjfy-pdflatex")
    rep = eng.preconvert_eps_ps(tmp_path)

    expected_count = 2
    assert rep["converted"] == expected_count
    assert rep["failed"] == []
    assert rep["rewritten_refs"] == expected_count
    assert sorted(seen_sources) == ["fig.eps", "other.eps"]
    assert (tmp_path / "fig.pdf").is_file()
    assert (tmp_path / "other.pdf").is_file()


def test_file_sha256_short_caches_by_stat_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_file_sha256_short`` 按 ``(resolved_path, mtime_ns, size)`` 缓存，文件变更后自动失效。"""
    bin_file = tmp_path / "hjfy-pdflatex"
    bin_file.write_bytes(b"binary-v1")

    calls = 0
    real_sha = hjfy_mod.sha256_file

    def _counting_sha(path: Path) -> str:
        nonlocal calls
        calls += 1
        return real_sha(path)

    monkeypatch.setattr(hjfy_mod, "sha256_file", _counting_sha)
    hjfy_mod._sha256_short_cached.cache_clear()  # noqa: SLF001

    h1 = hjfy_mod._file_sha256_short(bin_file)  # noqa: SLF001
    h2 = hjfy_mod._file_sha256_short(bin_file)  # noqa: SLF001
    assert h1 == h2
    assert calls == 1

    # 改写大小不同内容 → stat 签名变化，必须重新计算哈希
    bin_file.write_bytes(b"binary-v2-longer")
    h3 = hjfy_mod._file_sha256_short(bin_file)  # noqa: SLF001
    assert h3 != h1
    expected_calls = 2
    assert calls == expected_calls


def test_resolve_cjk_fonts_respects_env_overrides_without_stale_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``resolve_cjk_fonts`` 随 ``HJFY_*`` 环境变量覆盖即时失效缓存，无跨测试脏读。"""
    font_a = tmp_path / "font_a.otf"
    font_b = tmp_path / "font_b.otf"
    font_a.write_bytes(b"OTTO-A")
    font_b.write_bytes(b"OTTO-B")

    hjfy_mod._resolve_cjk_fonts_cached.cache_clear()  # noqa: SLF001
    eng = HjfyPdflatexEngine(cjk_lang="SC")

    monkeypatch.setenv("HJFY_CJK_SERIF", str(font_a))
    resolved_a = eng.resolve_cjk_fonts()
    assert resolved_a["HJFY_CJK_SERIF"] == font_a.resolve()

    # 改写环境变量指向另一字体，不得命中旧缓存
    monkeypatch.setenv("HJFY_CJK_SERIF", str(font_b))
    resolved_b = eng.resolve_cjk_fonts()
    assert resolved_b["HJFY_CJK_SERIF"] == font_b.resolve()

    # 切回 font_a 仍命中正确值
    monkeypatch.setenv("HJFY_CJK_SERIF", str(font_a))
    resolved_a2 = eng.resolve_cjk_fonts()
    assert resolved_a2["HJFY_CJK_SERIF"] == font_a.resolve()

    # 返回字典副本：外部篡改不得污染缓存
    resolved_a2["HJFY_CJK_SERIF"] = Path("/nonexistent/poison.otf")
    assert eng.resolve_cjk_fonts()["HJFY_CJK_SERIF"] == font_a.resolve()


def test_resolve_cjk_fonts_skips_empty_negative_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``resolve_cjk_fonts`` 不得缓存空结果 ``{}``，避免后续新安装字体被永久屏蔽。"""
    hjfy_mod._resolve_cjk_fonts_cached.cache_clear()  # noqa: SLF001
    for key in hjfy_mod._ALL_CJK_ENV_KEYS:  # noqa: SLF001
        monkeypatch.delenv(key, raising=False)

    empty_root = tmp_path / "fonts"
    empty_root.mkdir()

    def _empty_roots() -> list[Path]:
        return [empty_root]

    monkeypatch.setattr(hjfy_mod, "_font_search_roots", _empty_roots)
    monkeypatch.setattr(hjfy_mod, "_DEFAULT_FONT_SEARCH_ROOTS", _empty_roots)

    try:
        eng = HjfyPdflatexEngine(cjk_lang="SC")
        assert eng.resolve_cjk_fonts() == {}

        # 模拟后续新安装字体
        new_font = empty_root / "NotoSerifCJKsc-Regular.otf"
        new_font.write_bytes(b"OTTO-NEW")
        assert eng.resolve_cjk_fonts()["HJFY_CJK_SERIF"] == new_font.resolve()
    finally:
        hjfy_mod._resolve_cjk_fonts_cached.cache_clear()  # noqa: SLF001


def test_convert_ps_to_pdf_cleans_tmp_on_non_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_convert_ps_to_pdf`` 在非 ``OSError`` 异常下也必须清理 ``.pdf.tmp`` 临时文件。"""
    src = tmp_path / "fig.eps"
    src.write_bytes(b"%!PS-Adobe-3.0\n")
    dst = tmp_path / "fig.pdf"

    def _raise_runtime(
        *_args: object, **_kwargs: object
    ) -> tuple[int, str, float, bool]:
        msg = "unexpected gs wrapper failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(graphics_mod, "run_process", _raise_runtime)

    with pytest.raises(RuntimeError, match="unexpected gs wrapper failure"):
        graphics_mod._convert_ps_to_pdf(  # noqa: SLF001
            "/fake/gs",
            tmp_path,
            (src, dst, dst.resolve()),
            env={},
            timeout_per_file=5.0,
        )

    assert list(tmp_path.glob("*.pdf.tmp")) == []
