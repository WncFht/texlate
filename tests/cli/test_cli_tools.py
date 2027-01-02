"""``texlate tools install-hjfy``：三态探测 + 安装分支（全 mock 不触网）。

探测面 ``resolve_tool``/``find_managed`` 与安装面 ``install_tool`` 全部
monkeypatch——本文件不下载、不写托管目录。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from typer.testing import CliRunner

from texlate.cli import app
from texlate.compile import toolchain

if TYPE_CHECKING:
    import pytest

_RUNNER = CliRunner()


def _probe(
    monkeypatch: pytest.MonkeyPatch, resolved: str | None, managed: str | None
) -> None:
    """钉住探测面：resolve_tool/find_managed 返回值。"""
    monkeypatch.setattr(toolchain, "resolve_tool", lambda _name: resolved)
    monkeypatch.setattr(
        toolchain, "find_managed", lambda _name="hjfy-pdflatex": managed
    )


class TestInstallHjfy:
    def test_system_hit_no_install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """PATH 命中 → 报系统件 exit 0，不触发下载。"""
        _probe(monkeypatch, "/usr/bin/hjfy-pdflatex", None)
        monkeypatch.setattr(toolchain, "installed_version", lambda _p, *_a: "0.1.4")
        called: list[bool] = []
        monkeypatch.setattr(
            toolchain, "install_tool", lambda _spec, **_kw: called.append(True)
        )
        result = _RUNNER.invoke(app, ["tools", "install-hjfy"])
        assert result.exit_code == 0, result.output
        assert f"系统件 {Path('/usr/bin/hjfy-pdflatex')}" in result.stdout
        assert not called

    def test_managed_hit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """托管目录命中且版本不旧 → 报托管件并跳过安装。"""
        managed = "/data/tools/hjfy-pdflatex"
        _probe(monkeypatch, managed, managed)
        monkeypatch.setattr(
            toolchain,
            "installed_version",
            lambda _p, *_a: toolchain.HJFY_PDFLATEX_SPEC.version,
        )
        result = _RUNNER.invoke(app, ["tools", "install-hjfy"])
        assert result.exit_code == 0, result.output
        assert f"托管件 {Path(managed)}" in result.stdout

    def test_managed_outdated_upgrades(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """托管目录命中但版本过旧 → 自动触发升级安装。"""
        managed = "/data/tools/hjfy-pdflatex"
        _probe(monkeypatch, managed, managed)
        monkeypatch.setattr(toolchain, "installed_version", lambda _p, *_a: "0.1.0")
        monkeypatch.setattr(toolchain, "download_allowed", lambda: True)
        target = tmp_path / "tools" / "hjfy-pdflatex"
        monkeypatch.setattr(toolchain, "install_tool", lambda _spec, **_kw: target)
        result = _RUNNER.invoke(app, ["tools", "install-hjfy"])
        assert result.exit_code == 0, result.output
        assert "已升级至" in result.stdout
        assert str(target) in result.stdout

    def test_dest_and_force_install(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--dest`` 与 ``--force`` 透传目标目录并强制重装。"""
        dest = tmp_path / "bin"
        dest.mkdir()
        existing = dest / (
            "hjfy-pdflatex.exe" if sys.platform == "win32" else "hjfy-pdflatex"
        )
        existing.write_bytes(b"bin")
        monkeypatch.setattr(
            toolchain,
            "installed_version",
            lambda _p, *_a: toolchain.HJFY_PDFLATEX_SPEC.version,
        )
        monkeypatch.setattr(toolchain, "download_allowed", lambda: True)
        seen: list[Path | None] = []

        def _fake_install(
            _spec: toolchain.ToolSpec,
            dest_dir: Path | None = None,
            **_kw: object,
        ) -> Path:
            seen.append(dest_dir)
            return (dest_dir or tmp_path) / "hjfy-pdflatex"

        monkeypatch.setattr(toolchain, "install_tool", _fake_install)
        skip = _RUNNER.invoke(app, ["tools", "install-hjfy", "--dest", str(dest)])
        assert skip.exit_code == 0, skip.output
        assert "目标已就绪" in skip.stdout
        assert seen == []

        forced = _RUNNER.invoke(
            app, ["tools", "install-hjfy", "--dest", str(dest), "--force"]
        )
        assert forced.exit_code == 0, forced.output
        assert seen == [dest]

    def test_missing_download_blocked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺失 + 下载关 → 指明开关 + exit 1。"""
        _probe(monkeypatch, None, None)
        monkeypatch.setattr(toolchain, "download_allowed", lambda: False)
        result = _RUNNER.invoke(app, ["tools", "install-hjfy"])
        assert result.exit_code == 1
        assert "缺失" in result.stdout
        assert "TEXLATE_NO_DOWNLOAD" in result.stderr

    def test_missing_installs_managed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """缺失 + 允许 → install_tool 落点 + 版本上 stdout。"""
        _probe(monkeypatch, None, None)
        monkeypatch.setattr(toolchain, "download_allowed", lambda: True)
        target = tmp_path / "tools" / "hjfy-pdflatex"
        monkeypatch.setattr(toolchain, "install_tool", lambda _spec, **_kw: target)
        result = _RUNNER.invoke(app, ["tools", "install-hjfy"])
        assert result.exit_code == 0, result.output
        assert str(target) in result.stdout
        assert toolchain.HJFY_PDFLATEX_SPEC.version in result.stdout

    def test_missing_install_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """下载/校验/自检失败 → 错误落 stderr + exit 1。"""
        _probe(monkeypatch, None, None)
        monkeypatch.setattr(toolchain, "download_allowed", lambda: True)

        def _boom(_spec: toolchain.ToolSpec, **_kw: object) -> Path:
            msg = "sha256 校验失败"
            raise RuntimeError(msg)

        monkeypatch.setattr(toolchain, "install_tool", _boom)
        result = _RUNNER.invoke(app, ["tools", "install-hjfy"])
        assert result.exit_code == 1
        assert "sha256 校验失败" in result.stderr
