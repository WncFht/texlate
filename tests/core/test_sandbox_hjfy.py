"""L0 ``core/sandbox.py`` 与 ``core/config.py`` / ``core/fs.py`` 针对 HJFY 与 ``extra_read`` 的单测。"""

from __future__ import annotations

import io
import os
import sys
import zipfile
from typing import TYPE_CHECKING

import pytest

import texlate.core.sandbox as sb
from texlate.core.archive import (
    ZipCapError,
    bounded_zip_read,
)
from texlate.core.config import (
    ENV_KEEP_PREFIXES,
    filtered_env,
)
from texlate.core.fs import (
    atomic_json,
    cache_root,
)
from texlate.core.sandbox import child_env

if TYPE_CHECKING:
    from pathlib import Path


def test_hjfy_env_passthrough_and_secret_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``HJFY_*`` 与 ``TEXFORMATS`` 透传 ``filtered_env`` / ``child_env``，敏感 env 仍被剥离。"""
    assert "HJFY_" in ENV_KEEP_PREFIXES
    assert "TEXFORMATS" in ENV_KEEP_PREFIXES

    fmt_spec = f"{tmp_path / 'hjfy-fmt'}:"
    monkeypatch.setenv("HJFY_CJK_FONT", "/fonts/NotoSerifCJK-Regular.ttc")
    monkeypatch.setenv("HJFY_CJK_BOLD_FONT", "/fonts/NotoSerifCJK-Bold.ttc")
    monkeypatch.setenv("HJFY_NO_AUTO_FMT", "1")
    monkeypatch.setenv("TEXFORMATS", fmt_spec)
    monkeypatch.setenv("TEXLATE_API_KEY", "sk-secret-do-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-do-not-leak")

    fenv = filtered_env({"PATH"})
    assert fenv["HJFY_CJK_FONT"] == "/fonts/NotoSerifCJK-Regular.ttc"
    assert fenv["HJFY_NO_AUTO_FMT"] == "1"
    assert fenv["TEXFORMATS"] == fmt_spec
    assert "TEXLATE_API_KEY" not in fenv
    assert "OPENAI_API_KEY" not in fenv

    cenv = child_env(extra={"shell_escape": "t", "HJFY_CUSTOM": "yes"})
    assert cenv["HJFY_CJK_FONT"] == "/fonts/NotoSerifCJK-Regular.ttc"
    assert cenv["HJFY_CJK_BOLD_FONT"] == "/fonts/NotoSerifCJK-Bold.ttc"
    assert cenv["HJFY_NO_AUTO_FMT"] == "1"
    assert cenv["HJFY_CUSTOM"] == "yes"
    assert cenv["TEXFORMATS"] == fmt_spec
    assert "TEXLATE_API_KEY" not in cenv
    assert "OPENAI_API_KEY" not in cenv
    # 安全阀恒赢
    assert cenv["shell_escape"] == "f"
    assert cenv["openin_any"] == "p"
    assert cenv["openout_any"] == "p"


def test_bwrap_mounts_includes_extra_read_and_hjfy_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_bwrap_mounts`` 把 ``extra_read``、``HJFY_CJK_*``/``TEXFORMATS`` 放入 ``ro``，``cache_root()`` 放入 ``rw``。"""
    monkeypatch.setattr(sb, "_kpathsea_dirs", lambda: ([], []))
    custom_cache = tmp_path / "custom_cache"
    monkeypatch.setenv("TEXLATE_CACHE", str(custom_cache))

    font_dir = tmp_path / "fonts"
    fmt_dir = tmp_path / "fmt"
    font_dir.mkdir()
    fmt_dir.mkdir()
    font_file = font_dir / "cjk.otf"
    font_file.write_bytes(b"OTTO")

    rw, ro = sb._bwrap_mounts(  # noqa: SLF001
        "/usr/bin/hjfy-pdflatex",
        root=tmp_path / "work",
        out=tmp_path / "work",
        env={
            "TEXFORMATS": f"{fmt_dir}{os.pathsep}",
            "HJFY_CJK_FONT": str(font_file),
        },
        extra_read=(font_dir,),
    )
    assert str(custom_cache) in rw
    assert str(font_dir.resolve()) in ro
    assert str(fmt_dir.resolve()) in ro
    assert str(font_file.resolve()) in ro


@pytest.mark.skipif(sys.platform != "linux", reason="bwrap 仅 Linux")
def test_bwrap_wrap_and_apply_sandbox_ro_bind_extra_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux ``_bwrap_wrap`` 与 ``_apply_sandbox`` 用 ``--ro-bind`` 挂载每个 ``extra_read`` 路径。"""
    monkeypatch.setattr(sb, "_bwrap_capable", lambda: True)
    monkeypatch.setattr(sb, "_kpathsea_dirs", lambda: ([], []))
    monkeypatch.setattr(sb, "find_tool", lambda n: f"/fake/{n}")

    work = tmp_path / "work"
    work.mkdir()
    extra_a = tmp_path / "ro_fonts"
    extra_b = tmp_path / "ro_fmt"
    extra_a.mkdir()
    extra_b.mkdir()

    argv, mode = sb._apply_sandbox(  # noqa: SLF001
        ["/fake/hjfy-pdflatex", "main.tex"],
        root=work,
        out=work,
        env=child_env(),
        enabled=True,
        allow_net=False,
        extra_read=(extra_a, extra_b),
    )
    assert mode == "bwrap"
    ro_binds = {
        (argv[i + 1], argv[i + 2])
        for i in range(len(argv) - 2)
        if argv[i] == "--ro-bind"
    }
    assert (str(extra_a.resolve()), str(extra_a.resolve())) in ro_binds
    assert (str(extra_b.resolve()), str(extra_b.resolve())) in ro_binds


def test_core_fs_unified_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``cache_root`` / ``atomic_json`` / ``bounded_zip_read`` 基础契约。"""
    monkeypatch.delenv("TEXLATE_CACHE", raising=False)
    monkeypatch.setenv("TEXLATE_DATA_DIR", str(tmp_path / "data"))
    assert cache_root() == tmp_path / "data" / "cache"
    monkeypatch.setenv("TEXLATE_CACHE", str(tmp_path / "override"))
    assert cache_root() == tmp_path / "override"

    jp = tmp_path / "sub" / "state.json"
    atomic_json(jp, {"ok": True, "zh": "中文"})
    assert '"中文"' in jp.read_text(encoding="utf-8")

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("a.txt", b"hello")
        zf.writestr("big.txt", b"x" * 100)
    with zipfile.ZipFile(io.BytesIO(zbuf.getvalue())) as zf:
        assert bounded_zip_read(zf, "a.txt", 10) == b"hello"
        with pytest.raises(ZipCapError, match="exceeds cap") as exc_info:
            bounded_zip_read(zf, "big.txt", 50)
        assert exc_info.value.reason == "declared_size"
