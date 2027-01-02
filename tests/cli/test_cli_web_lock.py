"""``texlate web`` 单实例锁（web-layer §6）：flock service.lock 语义。

锁被持有 = 已有实例在跑 → 第二实例浏览器打开其地址并 exit 0，
而非端口冲突/静默双开。锁文件元数据（url）优先于请求端口。
"""

from __future__ import annotations

import contextlib
import json
import sys
import webbrowser
from typing import TYPE_CHECKING, Self

import pytest
from typer.testing import CliRunner

from texlate.cli import app

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

fcntl = pytest.importorskip("fcntl", reason="无 fcntl 平台锁语义不适用")

_RUNNER = CliRunner()


@contextlib.contextmanager
def _held_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meta: bytes = b""
) -> Iterator[list[str]]:
    """持 ``service.lock`` + ``webbrowser.open`` 捕获——contended 测试的占用侧脚手架。

    ``meta`` 非空则先写入锁文件（持有者登记的 {pid,url} 元数据）。"""
    holder = (tmp_path / "service.lock").open("a+b")
    if meta:
        holder.write(meta)
        holder.flush()
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    try:
        yield opened
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        holder.close()


@pytest.fixture
def _local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """TEXLATE_MODE=server 会按设计跳过锁——钉回 local。"""
    monkeypatch.delenv("TEXLATE_MODE", raising=False)


@pytest.mark.usefixtures("_local_mode")
class TestServiceLock:
    def test_contended_opens_existing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """锁被持有且为交互桌面/显式 ``--open`` → 读锁文件 url → webbrowser.open + exit 0。"""
        with _held_lock(
            tmp_path, monkeypatch, b'{"pid": 1, "url": "http://127.0.0.1:8765"}'
        ) as opened:
            result = _RUNNER.invoke(
                app, ["web", "--data-dir", str(tmp_path), "--port", "9999", "--open"]
            )
        assert result.exit_code == 0, result.output
        assert "已在运行" in result.stderr
        # 锁文件里的 url（8765）优先于本次请求的 --port 9999
        assert opened == ["http://127.0.0.1:8765"]

    def test_contended_no_meta_falls_back(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """锁文件无元数据 → 回退按 host/port 推断已运行实例地址。"""
        from texlate.cli import web as web_mod  # noqa: PLC0415

        # CliRunner 会替换 sys.stdout（非 TTY），故直接桩 _should_auto_open 验证撞锁回退 URL
        monkeypatch.setattr(web_mod, "_should_auto_open", lambda *_a, **_kw: True)
        with _held_lock(tmp_path, monkeypatch) as opened:
            result = _RUNNER.invoke(
                app, ["web", "--data-dir", str(tmp_path), "--port", "9999"]
            )
        assert result.exit_code == 0, result.output
        assert opened == ["http://127.0.0.1:9999"]

    def test_contended_respects_no_open_and_headless(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """撞锁分支复用 ``_should_auto_open``：无头/SSH/``--no-open`` 不弹浏览器。"""
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        monkeypatch.setenv("SSH_TTY", "/dev/pts/1")
        with _held_lock(
            tmp_path, monkeypatch, b'{"pid": 1, "url": "http://127.0.0.1:8765"}'
        ) as opened:
            r_ssh = _RUNNER.invoke(
                app, ["web", "--data-dir", str(tmp_path), "--port", "9999"]
            )
            r_flag = _RUNNER.invoke(
                app,
                ["web", "--data-dir", str(tmp_path), "--port", "9999", "--no-open"],
            )
        assert r_ssh.exit_code == 0
        assert r_flag.exit_code == 0
        assert opened == []

    def test_should_auto_open_matrix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``_should_auto_open`` 覆盖 SSH 变量、Linux 图形环境与显式旗标。"""
        from texlate.cli.web import _should_auto_open  # noqa: PLC0415

        for var in (
            "SSH_CONNECTION",
            "SSH_CLIENT",
            "SSH_TTY",
            "WAYLAND_DISPLAY",
            "WSL_DISTRO_NAME",
        ):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.delenv("DISPLAY", raising=False)
        assert _should_auto_open("127.0.0.1", mode="local", open_browser=None) is False
        monkeypatch.setenv("DISPLAY", ":0")
        assert _should_auto_open("127.0.0.1", mode="local", open_browser=None) is True
        monkeypatch.setenv("SSH_CLIENT", "1.2.3.4 1234 22")
        assert _should_auto_open("127.0.0.1", mode="local", open_browser=None) is False
        monkeypatch.delenv("SSH_CLIENT")
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
        monkeypatch.delenv("DISPLAY")
        # 纯终端 WSL2（无 DISPLAY/WAYLAND_DISPLAY）不误判为图形桌面
        assert _should_auto_open("127.0.0.1", mode="local", open_browser=None) is False
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        assert _should_auto_open("127.0.0.1", mode="local", open_browser=None) is True
        assert _should_auto_open("127.0.0.1", mode="local", open_browser=False) is False
        assert _should_auto_open("127.0.0.1", mode="server", open_browser=True) is True

    def test_open_when_ready_checks_started_at_stop_event_and_trust_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """校验 ``started_at`` 匹配、``server`` 形态直通、``stop_event`` 中止与 ``trust_env=False``。"""
        import threading  # noqa: PLC0415

        import httpx  # noqa: PLC0415

        from texlate.cli.web import _open_when_ready  # noqa: PLC0415

        opened: list[str] = []
        seen_trust_env: list[bool] = []
        monkeypatch.setattr(webbrowser, "open", opened.append)

        def _make_client_stub(payloads: list[dict[str, object]]) -> type:
            idx = 0

            class _StubClient:
                def __init__(self, *, trust_env: bool = True, **_kw: object) -> None:
                    seen_trust_env.append(trust_env)

                def __enter__(self) -> Self:
                    return self

                def __exit__(self, *_a: object) -> None:
                    return None

                def get(self, _url: str) -> httpx.Response:
                    nonlocal idx
                    body = payloads[min(idx, len(payloads) - 1)]
                    idx += 1
                    return httpx.Response(200, json=body)

            return _StubClient

        # 1) 旧实例 started_at 不匹配时拒开，收到匹配 started_at 后打开
        stop = threading.Event()
        monkeypatch.setattr(
            httpx,
            "Client",
            _make_client_stub(
                [
                    {"mode": "local", "started_at": "old"},
                    {"mode": "local", "started_at": "cur"},
                ]
            ),
        )
        _open_when_ready(
            "http://127.0.0.1:8765",
            expected_started_at="cur",
            stop_event=stop,
            timeout=1.0,
        )
        deadline = threading.Event()
        for _ in range(40):
            if opened:
                break
            deadline.wait(0.02)
        stop.set()
        assert opened == ["http://127.0.0.1:8765"]
        assert seen_trust_env == [False]

        # 2) stop_event 已置位时不发起轮询
        opened.clear()
        stop_early = threading.Event()
        stop_early.set()
        _open_when_ready(
            "http://127.0.0.1:8765",
            expected_started_at="cur",
            stop_event=stop_early,
            timeout=0.5,
        )
        deadline.wait(0.05)
        assert opened == []
        assert len(seen_trust_env) == 1

        # 3) server 模式（无 started_at）正常打开
        stop_srv = threading.Event()
        monkeypatch.setattr(
            httpx, "Client", _make_client_stub([{"mode": "server", "ok": True}])
        )
        _open_when_ready(
            "http://127.0.0.1:8765",
            expected_started_at="cur",
            stop_event=stop_srv,
            timeout=1.0,
        )
        for _ in range(40):
            if opened:
                break
            deadline.wait(0.02)
        stop_srv.set()
        assert opened == ["http://127.0.0.1:8765"]
        assert seen_trust_env == [False, False]

    def test_acquire_writes_meta_and_releases(self, tmp_path: Path) -> None:
        """拿锁写 {pid,url}；fd 关闭后锁可重获取（进程死亡释放语义）。"""
        from texlate.cli.web import _service_lock  # noqa: PLC0415

        fh, existing = _service_lock(tmp_path, "127.0.0.1", 8765)
        assert existing is None
        assert fh is not None
        meta = json.loads((tmp_path / "service.lock").read_text())
        assert meta["url"] == "http://127.0.0.1:8765"
        fh.close()
        fh2, existing2 = _service_lock(tmp_path, "127.0.0.1", 8765)
        assert existing2 is None
        assert fh2 is not None
        fh2.close()

    def test_server_mode_skips_lock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``TEXLATE_MODE=server`` 多副本部署形态跳过锁（§6）。"""
        from texlate.cli.web import _service_lock  # noqa: PLC0415

        monkeypatch.setenv("TEXLATE_MODE", "server")
        fh, existing = _service_lock(
            tmp_path,
            "0.0.0.0",  # noqa: S104 -- 参数非绑定
            8765,
        )
        assert (fh, existing) == (None, None)
