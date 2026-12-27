"""L0 ``core/sandbox.py`` 与 ``core/config.py`` / ``core/fs.py`` 针对 HJFY 与 ``extra_read`` 的单测。"""

from __future__ import annotations

import io
import os
import sys
import tarfile
import zipfile
from typing import TYPE_CHECKING

import pytest

import texlate.core.sandbox as sb
from texlate.core.config import (
    _ENV_KEEP_PREFIXES,
    filtered_env,
)
from texlate.core.fs import (
    atomic_json,
    bounded_zip_read,
    cache_root,
    safe_extract,
)
from texlate.core.sandbox import child_env

if TYPE_CHECKING:
    from pathlib import Path


def test_hjfy_env_passthrough_and_secret_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``HJFY_*`` 与 ``TEXFORMATS`` 透传 ``filtered_env`` / ``child_env``，敏感 env 仍被剥离。"""
    assert "HJFY_" in _ENV_KEEP_PREFIXES
    assert "TEXFORMATS" in _ENV_KEEP_PREFIXES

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
    """``cache_root`` / ``atomic_json`` / ``bounded_zip_read`` / ``safe_extract`` 基础契约。"""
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
        with pytest.raises(ValueError, match="exceeds cap"):
            bounded_zip_read(zf, "big.txt", 50)

    tbuf = io.BytesIO()
    with tarfile.open(fileobj=tbuf, mode="w") as tf:
        info = tarfile.TarInfo("dir/ok.tex")
        payload = b"\\documentclass{article}\n"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    dest_ok = tmp_path / "untar_ok"
    with tarfile.open(fileobj=io.BytesIO(tbuf.getvalue()), mode="r:") as tf:
        landed = safe_extract(tf, dest_ok)
    assert landed == ["dir/ok.tex"]
    assert (dest_ok / "dir" / "ok.tex").read_bytes() == payload

    bad_buf = io.BytesIO()
    with tarfile.open(fileobj=bad_buf, mode="w") as tf:
        i1 = tarfile.TarInfo("good.tex")
        i1.size = 2
        tf.addfile(i1, io.BytesIO(b"ok"))
        i2 = tarfile.TarInfo("../evil.tex")
        i2.size = 3
        tf.addfile(i2, io.BytesIO(b"bad"))
    dest_bad = tmp_path / "untar_bad"
    dest_bad.mkdir()
    with (
        tarfile.open(fileobj=io.BytesIO(bad_buf.getvalue()), mode="r:") as tf,
        pytest.raises(ValueError, match="unsafe tar member"),
    ):
        safe_extract(tf, dest_bad)
    assert not (dest_bad / "good.tex").exists()


def test_safe_extract_prefix_stripping_preserves_dotfiles_and_rejects_traversal(
    tmp_path: Path,
) -> None:
    """``_safe_tar_rel`` 精准剥 ``./`` 前缀：保留点文件、拒收 ``./../`` 与 ``.//`` 穿越。"""
    # 1. 合法点文件 "./.latexmkrc" 保留前导点原名落盘
    dot_buf = io.BytesIO()
    with tarfile.open(fileobj=dot_buf, mode="w") as tf:
        info = tarfile.TarInfo("./.latexmkrc")
        payload = b"$pdf_mode = 1;\n"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    dest_dot = tmp_path / "dot"
    dest_dot.mkdir()
    with tarfile.open(fileobj=io.BytesIO(dot_buf.getvalue()), mode="r:") as tf:
        landed = safe_extract(tf, dest_dot)
    assert landed == [".latexmkrc"]
    assert (dest_dot / ".latexmkrc").read_bytes() == payload

    # 2. "./../escape.tex" 与 ".//etc/passwd" 均抛 ValueError 并回滚已落盘文件
    for bad_name in ("./../escape.tex", ".//etc/passwd"):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            ok_info = tarfile.TarInfo("good.tex")
            ok_info.size = 2
            tf.addfile(ok_info, io.BytesIO(b"ok"))
            bad_info = tarfile.TarInfo(bad_name)
            bad_info.size = 4
            tf.addfile(bad_info, io.BytesIO(b"evil"))
        dest = tmp_path / f"reject_{abs(hash(bad_name))}"
        dest.mkdir()
        with (
            tarfile.open(fileobj=io.BytesIO(buf.getvalue()), mode="r:") as tf,
            pytest.raises(ValueError, match="unsafe tar member"),
        ):
            safe_extract(tf, dest)
        assert not (dest / "good.tex").exists()
