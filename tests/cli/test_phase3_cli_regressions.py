"""Phase 3 Track 3 CLI 与脚本回归测试。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from typer.main import get_command
from typer.testing import CliRunner

from texlate.cli import app
from texlate.cli import doctor as doctor_mod
from texlate.cli import service as service_mod
from texlate.cli.service import _ServiceStatus
from texlate.compile import toolchain
from texlate.compile.engine.hjfy import HjfyPdflatexEngine

if TYPE_CHECKING:
    import pytest

_RUNNER = CliRunner()
_EXIT_USAGE = 2


def test_service_start_and_restart_forward_trust_tailnet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``service start/restart --trust-tailnet`` 将 ``--trust-tailnet`` 透传至子进程 argv。"""
    spawned: list[list[str]] = []
    monkeypatch.setattr(service_mod, "_health_probe", lambda _u: {})
    monkeypatch.setattr(
        service_mod,
        "_probe_service",
        lambda root, _hint="": _ServiceStatus(
            state="stopped",
            pid=None,
            pid_alive=False,
            url="http://127.0.0.1:8765",
            root=root,
            version="",
            started_at="",
            uptime="",
            foreign="",
        ),
    )

    def _fake_spawn(argv: list[str], _log: Path) -> int:
        spawned.append(list(argv))
        return 4242

    monkeypatch.setattr(service_mod, "_spawn_detached", _fake_spawn)
    monkeypatch.setattr(service_mod, "_wait_health", lambda *_a, **_kw: True)

    r1 = _RUNNER.invoke(
        app,
        [
            "service",
            "start",
            "--data-dir",
            str(tmp_path),
            "--trust-tailnet",
            "--no-open",
        ],
    )
    assert r1.exit_code == 0, r1.output
    assert "--trust-tailnet" in spawned[-1]

    r2 = _RUNNER.invoke(
        app,
        [
            "service",
            "restart",
            "--data-dir",
            str(tmp_path),
            "--trust-tailnet",
        ],
    )
    assert r2.exit_code == 0, r2.output
    assert "--trust-tailnet" in spawned[-1]


def test_channels_effort_chip_and_set_effort_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``channels list`` 展示 ``[effort=...]``，``channels set-effort`` 可设置与清空推理强度。"""
    monkeypatch.setenv("TEXLATE_DATA_DIR", str(tmp_path))
    (tmp_path / "channels.json").write_text(
        json.dumps(
            {
                "version": 2,
                "channels": [
                    {
                        "id": "demo",
                        "name": "Demo",
                        "base_url": "https://api.example.com",
                        "models": [{"model": "gpt-5.2", "redirect_model": ""}],
                    }
                ],
                "route": {"channel_id": "demo", "model": "gpt-5.2"},
            }
        ),
        encoding="utf-8",
    )

    r_set = _RUNNER.invoke(app, ["channels", "set-effort", "demo", "gpt-5.2", "none"])
    assert r_set.exit_code == 0, r_set.output
    assert "reasoning_effort → none" in r_set.stdout

    r_list = _RUNNER.invoke(app, ["channels", "list"])
    assert r_list.exit_code == 0, r_list.output
    assert "gpt-5.2 [effort=none]" in r_list.stdout

    r_clear = _RUNNER.invoke(
        app, ["channels", "set-effort", "demo", "gpt-5.2", "default"]
    )
    assert r_clear.exit_code == 0, r_clear.output
    assert "（默认）" in r_clear.stdout

    r_bad = _RUNNER.invoke(
        app, ["channels", "set-effort", "demo", "gpt-5.2", "ultra-invalid"]
    )
    assert r_bad.exit_code == _EXIT_USAGE


def test_doctor_surfaces_missing_hjfy_slots_and_channel_key_env_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``doctor`` 检测 6 槽 hjfy 字体缺槽，并展示渠道 ``key_env`` 与 ``reasoning_effort``。"""
    monkeypatch.setenv("TEXLATE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DEMO_MISSING_KEY", raising=False)
    monkeypatch.setattr(toolchain, "resolve_tool", lambda _n: "/fake/hjfy-pdflatex")
    monkeypatch.setattr(toolchain, "find_managed", lambda _n="hjfy-pdflatex": None)
    monkeypatch.setattr(doctor_mod, "find_tool", lambda name: f"/fake/{name}")

    def _fake_run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
        exe = Path(argv[0]).name
        if exe == "kpsewhich":
            return subprocess.CompletedProcess(
                argv, 0, stdout=f"/texmf/{argv[1]}\n".encode(), stderr=b""
            )
        if exe == "fc-list":
            return subprocess.CompletedProcess(
                argv, 0, stdout=b"Noto Sans CJK SC\n", stderr=b""
            )
        return subprocess.CompletedProcess(argv, 0, stdout=b"tool 1.0\n", stderr=b"")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(
        HjfyPdflatexEngine,
        "resolve_cjk_fonts",
        lambda _self: {"HJFY_CJK_SERIF": Path("/fake/serif.otf")},
    )
    (tmp_path / "data").mkdir(parents=True)
    (tmp_path / "data" / "channels.json").write_text(
        json.dumps(
            {
                "version": 2,
                "channels": [
                    {
                        "id": "p1",
                        "base_url": "https://ep.test/api",
                        "key_env": "DEMO_MISSING_KEY",
                        "models": [
                            {
                                "model": "gpt-5.2",
                                "redirect_model": "",
                                "reasoning_effort": "none",
                            }
                        ],
                    }
                ],
                "route": {"channel_id": "p1", "model": "gpt-5.2"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        httpx, "get", lambda *_a, **_kw: httpx.Response(200, json={"data": []})
    )
    r = _RUNNER.invoke(app, ["doctor"])
    assert r.exit_code == 0, r.output
    assert "hjfy 1/6 槽" in r.stdout
    assert "HJFY_CJK_MONO" in r.stdout
    assert "key_env=DEMO_MISSING_KEY（未设）" in r.stdout
    assert "effort=gpt-5.2:none" in r.stdout


def test_fetch_drops_short_v_collision() -> None:
    """``fetch --help`` 保留 ``--version`` 且移除冲突的 ``-v`` 短选项。"""
    r = _RUNNER.invoke(app, ["fetch", "--help"])
    assert r.exit_code == 0
    # Rich 可在两个短横线之间插入颜色控制符，直接检查注册选项。
    opts = {
        o for param in get_command(app).commands["fetch"].params for o in param.opts
    }
    assert "--version" in opts
    assert "-v" not in opts
