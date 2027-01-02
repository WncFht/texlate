"""统一就绪契约（``GET /api/health``）与本地工具安装端点（``POST /api/tools/install-hjfy``）。"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

from texlate.compile import toolchain

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from starlette.testclient import TestClient


class TestHealthReadiness:
    def test_local_health_includes_readiness_and_platform(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(toolchain, "probe_tex_packages", lambda: True)
        monkeypatch.setattr(toolchain, "probe_pymupdf", lambda: False)
        monkeypatch.setattr(toolchain, "resolve_tool", lambda _n: "/bin/hjfy-pdflatex")
        monkeypatch.setattr(toolchain, "find_tool", lambda _n: None)
        body = client.get("/api/health").json()
        assert body["mode"] == "local"
        assert body["compilers"]["tex_packages"] is True
        assert body["compilers"]["pymupdf"] is False
        assert body["ready"] == {"compiler": True, "credential": False}
        assert body["env_override"] == {
            "active": False,
            "base_url": False,
            "model": False,
            "effective_model": "",
        }
        assert body["platform"] in {"linux", "darwin", "windows"}

    def test_local_health_reports_env_override_and_credential(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TEXLATE_BASE_URL", "https://api.deepseek.com")
        monkeypatch.setenv("TEXLATE_MODEL", "deepseek-chat")
        monkeypatch.setenv("TEXLATE_API_KEY", "sk-env-override")
        body = client.get("/api/health").json()
        assert body["env_override"] == {
            "active": True,
            "base_url": True,
            "model": True,
            "effective_model": "deepseek-chat",
        }
        assert body["ready"]["credential"] is True


class TestInstallHjfyEndpoint:
    def test_server_mode_forbidden(self, server_client: TestClient) -> None:
        r = server_client.post(
            "/api/tools/install-hjfy", headers={"X-Texlate-Key": "sk-a"}
        )
        assert r.status_code == HTTPStatus.FORBIDDEN

    def test_download_disabled_returns_400(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(toolchain, "resolve_tool", lambda _n: None)
        monkeypatch.setattr(toolchain, "download_allowed", lambda: False)
        r = client.post("/api/tools/install-hjfy")
        assert r.status_code == HTTPStatus.BAD_REQUEST
        assert r.json()["code"] == "download_disabled"

    def test_install_succeeds(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "tools" / "hjfy-pdflatex"
        monkeypatch.setattr(toolchain, "resolve_tool", lambda _n: None)
        monkeypatch.setattr(toolchain, "download_allowed", lambda: True)
        monkeypatch.setattr(toolchain, "install_tool", lambda _spec: target)
        r = client.post("/api/tools/install-hjfy")
        assert r.status_code == HTTPStatus.OK
        assert r.json() == {
            "ok": True,
            "path": str(target),
            "version": toolchain.HJFY_PDFLATEX_SPEC.version,
        }
