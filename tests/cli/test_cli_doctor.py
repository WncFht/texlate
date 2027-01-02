"""``texlate doctor``：环境自检各检查项三态 + 退出码语义（全 mock，不触网/不跑真二进制）。

探测面全部 monkeypatch：``cli.find_tool``/``toolchain.resolve_tool`` 定位置，
``subprocess.run`` 按 argv 桩出版本/kpsewhich/fc-list 应答，``httpx.get`` 桩网关
探活。data-dir 走 ``TEXLATE_DATA_DIR`` 真 tmp_path（mkdir/写删语义要真文件系统
过一遍）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from typer.testing import CliRunner

from texlate.cli import app
from texlate.cli import doctor as doctor_mod
from texlate.cli.service import _ServiceStatus
from texlate.compile import toolchain

if TYPE_CHECKING:
    from pathlib import Path

_RUNNER = CliRunner()

_GW_URL = "https://gw.test:3003"
_GW_KEY = "sk-doctor-test-secret"


def _cp(
    stdout: bytes = b"", stderr: bytes = b"", rc: int = 0
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(
        args=[], returncode=rc, stdout=stdout, stderr=stderr
    )


_RunStub = (
    bytes
    | subprocess.CompletedProcess[bytes]
    | Callable[[list[str]], subprocess.CompletedProcess[bytes]]
)


def _fake_run(
    tools: dict[str, _RunStub], *, default: bytes | None = None
) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """``subprocess.run`` 桩工厂——按 ``argv[0]`` 基名派发应答。

    应答值三形：``bytes`` → ``_cp(stdout=..)`` 命中；``CompletedProcess`` →
    原样返回；``callable`` → ``fn(argv)`` 参级再分发。未列名工具回通用
    版本串（``default`` 缺省 ``<tool> 1.2.3``）。
    """

    def _run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[Any]:
        tool = argv[0].rsplit("/", 1)[-1]
        resp = tools.get(tool)
        if callable(resp):
            out = resp(argv)
        elif isinstance(resp, bytes):
            out = _cp(stdout=resp)
        elif resp is not None:
            out = resp
        else:
            out = _cp(
                stdout=default if default is not None else f"{tool} 1.2.3\n".encode()
            )
        if kw.get("text"):
            return subprocess.CompletedProcess(
                args=out.args,
                returncode=out.returncode,
                stdout=out.stdout.decode("utf-8", "replace"),
                stderr=out.stderr.decode("utf-8", "replace"),
            )
        return out

    return _run


def _statuses(output: str) -> dict[str, str]:
    """stdout → ``{check_name: status}``（检查行首词即状态列）。"""
    out: dict[str, str] = {}
    for line in output.splitlines():
        match line.split(None, 2):
            case [status, name, *_] if status in {"ok", "warn", "fail", "n/a"}:
                out[name] = status
    return out


def _write_settings(data: Path, **kw: object) -> None:
    """``<data>/settings.json`` 落盘——BYOK 键已非读径，只剩「文件在」语义。"""
    data.mkdir(parents=True, exist_ok=True)
    (data / "settings.json").write_text(json.dumps(kw), encoding="utf-8")


def _write_channels(data: Path, base_url: str, api_key: str = "") -> None:
    """``<data>/channels.json`` 落盘单渠道（gateway 检查的配置面）。

    base_url 必须 https——``validate_base_url`` 拒非 loopback/tailnet 的
    http，过不了校验的渠道会被 ``_load_channel`` 容错丢弃。
    """
    data.mkdir(parents=True, exist_ok=True)
    (data / "channels.json").write_text(
        json.dumps(
            {
                "version": 2,
                "channels": [
                    {
                        "id": "ch-gw",
                        "base_url": base_url,
                        "api_key": api_key,
                        "models": [{"model": "m1", "redirect_model": ""}],
                    }
                ],
                "route": {"channel_id": "auto", "model": ""},
            }
        ),
        encoding="utf-8",
    )


def _svc_status(root: Path, **over: object) -> _ServiceStatus:
    """``_probe_service`` 桩返回值——缺省 stopped，``over`` 逐字段覆盖。"""
    base: dict[str, object] = {
        "state": "stopped",
        "pid": None,
        "pid_alive": False,
        "url": "",
        "root": root,
        "version": "",
        "started_at": "",
        "uptime": "",
        "foreign": "",
    }
    return _ServiceStatus(**{**base, **over})  # type: ignore[arg-type]


@pytest.fixture
def doctor_env(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """全件 ok 基线：工具全命中 + 版本应答 + 字体全核到。

    ``TEXLATE_DATA_DIR`` 落 ``tmp_path/data``；返回 monkeypatch 供各测试
    再翻单件。网关默认不配（无 channels.json/env）→ n/a，要探活的用例
    自己写 channels 并桩 ``httpx.get``。
    """
    clean_env.setenv("TEXLATE_DATA_DIR", str(tmp_path / "data"))
    clean_env.setattr(toolchain, "resolve_tool", lambda _n: "/fake/hjfy-pdflatex")
    clean_env.setattr(toolchain, "find_managed", lambda _n="hjfy-pdflatex": None)
    clean_env.setattr(doctor_mod, "find_tool", lambda name: f"/fake/{name}")
    clean_env.setattr(doctor_mod, "_doc_hjfy_cjk_slots", lambda: (6, []))

    clean_env.setattr(
        subprocess,
        "run",
        _fake_run(
            {
                "kpsewhich": lambda argv: _cp(stdout=f"/texmf/{argv[1]}\n".encode()),
                "fc-list": b"Noto Sans CJK SC\n",
                # poppler -v 版本走 stderr
                "pdftotext": _cp(stderr=b"pdftotext version 24.01\n"),
            }
        ),
    )
    return clean_env


def test_help() -> None:
    """``--help`` 出命令文档，exit 0。"""
    r = _RUNNER.invoke(app, ["doctor", "--help"])
    assert r.exit_code == 0
    assert "环境自检" in r.stdout


class TestDoctor:
    def test_all_ok(self, tmp_path: Path, doctor_env: pytest.MonkeyPatch) -> None:
        """全绿基线：13 项全 ok（渠道档 + httpx 桩 200），exit 0。"""
        _write_channels(tmp_path / "data", _GW_URL, _GW_KEY)
        doctor_env.setattr(toolchain, "probe_pymupdf", lambda: True)
        doctor_env.setattr(
            doctor_mod,
            "_probe_service",
            lambda _root: _svc_status(
                tmp_path / "data",
                state="running",
                pid=1,
                pid_alive=True,
                url="http://127.0.0.1:8765",
                version="0.1.0",
            ),
        )
        seen: dict[str, object] = {}

        def _get(url: str, **kw: object) -> httpx.Response:
            seen["url"] = url
            seen["headers"] = kw.get("headers")
            return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})

        doctor_env.setattr(httpx, "get", _get)
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert set(st) == {
            "python",
            "hjfy-pdflatex",
            "xelatex",
            "tex-packages",
            "cjk-fonts",
            "ghostscript",
            "pdftotext",
            "pymupdf",
            "gateway",
            "data-dir",
            "babeldoc",
            "service",
            "channels",
        }
        assert all(v == "ok" for v in st.values()), r.stdout
        assert seen["url"] == f"{_GW_URL}/v1/models"
        assert seen["headers"] == {"Authorization": f"Bearer {_GW_KEY}"}
        assert _GW_KEY not in r.stdout  # key 绝不进输出
        assert "2 models" in r.stdout

    def test_python_too_old_fail(self, doctor_env: pytest.MonkeyPatch) -> None:
        """python <3.12 → fail + exit 1（tuple 桩兼容 sys.version_info 索引访问）。"""
        doctor_env.setattr(sys, "version_info", (3, 11, 9))
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 1
        assert _statuses(r.stdout)["python"] == "fail"

    def test_engines_both_missing_fail(self, doctor_env: pytest.MonkeyPatch) -> None:
        """双引擎缺席 → 两项 fail，exit 1。"""
        doctor_env.setattr(toolchain, "resolve_tool", lambda _n: None)
        doctor_env.setattr(doctor_mod, "find_tool", lambda _n: None)
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 1
        st = _statuses(r.stdout)
        assert st["hjfy-pdflatex"] == "fail"
        assert st["xelatex"] == "fail"

    def test_engine_single_missing_warn(self, doctor_env: pytest.MonkeyPatch) -> None:
        """hjfy-pdflatex 在、xelatex 缺 → warn 不 fail（auto 仍有腿），exit 0。"""
        doctor_env.setattr(
            doctor_mod,
            "find_tool",
            lambda n: None if n == "xelatex" else f"/fake/{n}",
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert st["hjfy-pdflatex"] == "ok"
        assert st["xelatex"] == "warn"
        assert "系统件" in r.stdout
        assert "托管件" not in r.stdout

    def test_managed_tectonic_label(self, doctor_env: pytest.MonkeyPatch) -> None:
        """resolve 命中托管目录 → detail 标托管件。"""
        doctor_env.setattr(
            toolchain, "resolve_tool", lambda _n: "/data/tools/hjfy-pdflatex"
        )
        doctor_env.setattr(
            toolchain,
            "find_managed",
            lambda _n="hjfy-pdflatex": "/data/tools/hjfy-pdflatex",
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert "托管件 /data/tools/hjfy-pdflatex" in r.stdout

    def test_cjk_fonts_na(self, doctor_env: pytest.MonkeyPatch) -> None:
        """kpsewhich/fc-list 与 hjfy 字体槽全空 → n/a。"""
        doctor_env.setattr(
            doctor_mod,
            "find_tool",
            lambda n: None if n in ("kpsewhich", "fc-list") else f"/fake/{n}",
        )
        doctor_env.setattr(
            doctor_mod, "_doc_hjfy_cjk_slots", lambda: (0, ["HJFY_CJK_SERIF"])
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["cjk-fonts"] == "n/a"

    def test_cjk_fonts_macos_hjfy_slots_ok(
        self, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """无 kpsewhich/fc-list（如原生 macOS）但 hjfy 6 槽命中 → ok。"""
        doctor_env.setattr(
            doctor_mod,
            "find_tool",
            lambda n: None if n in ("kpsewhich", "fc-list") else f"/fake/{n}",
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["cjk-fonts"] == "ok"
        assert "hjfy 6/6 槽" in r.stdout

    def test_doctor_fix_installs_missing_hjfy(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """``doctor --fix`` 仅修复托管项（创建数据目录 + 安装缺失的 hjfy-pdflatex）。"""
        doctor_env.setattr(toolchain, "resolve_tool", lambda _n: None)
        doctor_env.setattr(toolchain, "download_allowed", lambda: True)
        seen: list[str] = []

        def _fake_install(spec: toolchain.ToolSpec, **_kw: object) -> Path:
            seen.append(spec.name)
            return tmp_path / "tools" / spec.name

        doctor_env.setattr(toolchain, "install_tool", _fake_install)
        r = _RUNNER.invoke(app, ["doctor", "--fix"])
        assert "fix: 已安装 hjfy-pdflatex" in r.stdout
        assert seen == ["hjfy-pdflatex"]
        assert (tmp_path / "data").is_dir()

    def test_cjk_fonts_macos_ctex_without_fclist_hjfy_ok(
        self, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """有 ctex 但无 fc-list（原生 macOS）且 hjfy 6 槽齐备 → ok。"""
        doctor_env.setattr(
            doctor_mod,
            "find_tool",
            lambda n: None if n == "fc-list" else f"/fake/{n}",
        )

        def _kpsewhich(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
            if argv[1] == "ctex.sty":
                return _cp(stdout=b"/texmf/ctex.sty\n")
            return _cp()

        doctor_env.setattr(
            subprocess,
            "run",
            _fake_run({"kpsewhich": _kpsewhich}, default=b"t 1.0\n"),
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["cjk-fonts"] == "ok"
        assert "ctex 在且系统字体直探就绪" in r.stdout

    def test_cjk_fonts_warn(self, doctor_env: pytest.MonkeyPatch) -> None:
        """可探但全空（kpsewhich 无 ctex/fandol + fc-list 无 zh）→ warn。"""
        doctor_env.setattr(
            subprocess,
            "run",
            _fake_run({"kpsewhich": b"", "fc-list": b""}, default=b"t 1.0\n"),
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["cjk-fonts"] == "warn"

    def test_cjk_fonts_sys_zh_ok(self, doctor_env: pytest.MonkeyPatch) -> None:
        """fandol 缺但系统 zh 字体在 → ok（ctex fontset 可回落）。"""

        def _kpsewhich(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
            # ctex.sty 命中、fandol 不命中
            if argv[1] == "ctex.sty":
                return _cp(stdout=b"/texmf/ctex.sty\n")
            return _cp()

        doctor_env.setattr(
            subprocess,
            "run",
            _fake_run(
                {"kpsewhich": _kpsewhich, "fc-list": b"Noto Sans CJK\n"},
                default=b"t 1.0\n",
            ),
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["cjk-fonts"] == "ok"

    def test_pdftotext_missing_warn(self, doctor_env: pytest.MonkeyPatch) -> None:
        """pdftotext 缺席 → warn（judge 降级，不 fail）。"""
        doctor_env.setattr(
            doctor_mod,
            "find_tool",
            lambda n: None if n == "pdftotext" else f"/fake/{n}",
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert st["pdftotext"] == "warn"
        assert "log 判据" in r.stdout

    def test_gateway_unconfigured_na(
        self,
        doctor_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> None:
        """无 channels/env → n/a + 配渠提示，exit 0。"""
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert st["gateway"] == "n/a"
        assert "texlate channels" in r.stdout

    def test_gateway_settings_without_keys_na(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """settings.json 在（BYOK 已非读径）+ 无渠道档 → n/a——绝不因
        settings 在场就误诊 fail（非 tailnet 用户不受默认网关连坐）。"""
        _write_settings(tmp_path / "data", model="some-model")

        def _boom(*_a: object, **_kw: object) -> httpx.Response:
            msg = "should not probe"
            raise AssertionError(msg)

        doctor_env.setattr(httpx, "get", _boom)
        # service 检查的 health 探测同走 httpx——桩掉免触炸桩
        doctor_env.setattr(
            doctor_mod, "_probe_service", lambda _root: _svc_status(tmp_path / "data")
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["gateway"] == "n/a"

    def test_gateway_unauthorized_warn(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """网关可达但 401 → warn（key 无效），exit 0。"""
        _write_channels(tmp_path / "data", _GW_URL, _GW_KEY)
        doctor_env.setattr(httpx, "get", lambda *_a, **_kw: httpx.Response(401))
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert st["gateway"] == "warn"
        assert "401" in r.stdout

    def test_gateway_unreachable_fail(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """网关连不上（传输层）→ fail + exit 1。"""

        def _down(*_a: object, **_kw: object) -> httpx.Response:
            msg = "connection refused"
            raise httpx.ConnectError(msg)

        _write_channels(tmp_path / "data", _GW_URL, _GW_KEY)
        doctor_env.setattr(httpx, "get", _down)
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 1
        st = _statuses(r.stdout)
        assert st["gateway"] == "fail"

    def test_gateway_env_config(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """无 settings.json 但 TEXLATE_BASE_URL/API_KEY env 在 → 照样探活。"""
        doctor_env.setenv("TEXLATE_BASE_URL", _GW_URL)
        doctor_env.setenv("TEXLATE_API_KEY", _GW_KEY)
        # service 检查的 health 探测同走 httpx.get——桩掉免污染 seen 列表
        doctor_env.setattr(
            doctor_mod, "_probe_service", lambda _root: _svc_status(tmp_path / "data")
        )
        seen: list[str] = []

        def _get(url: str, **_kw: object) -> httpx.Response:
            seen.append(url)
            return httpx.Response(200, json={"data": []})

        doctor_env.setattr(httpx, "get", _get)
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["gateway"] == "ok"
        assert seen == [f"{_GW_URL}/v1/models"]

    def test_gateway_env_key_only_probes_default_base(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """仅设 TEXLATE_API_KEY（无 BASE_URL 与渠道）时仍与 health 同源探活默认端点。"""
        from texlate.llm.gateway.client import DEFAULT_BASE_URL  # noqa: PLC0415

        doctor_env.setenv("TEXLATE_API_KEY", _GW_KEY)
        doctor_env.setattr(
            doctor_mod, "_probe_service", lambda _root: _svc_status(tmp_path / "data")
        )
        seen: list[str] = []

        def _get(url: str, **_kw: object) -> httpx.Response:
            seen.append(url)
            return httpx.Response(200, json={"data": []})

        doctor_env.setattr(httpx, "get", _get)
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["gateway"] == "ok"
        assert seen == [f"{DEFAULT_BASE_URL.rstrip('/')}/v1/models"]

    def test_gateway_cooling_warns(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """启用渠道全在冷却中 → gateway 与 channels 均判 warn 并提示冷却。"""
        from texlate.llm import channels as ch  # noqa: PLC0415

        cd = ch.Cooldowns()
        cd.mark("ch-gw", "", 300.0)
        doctor_env.setattr(ch, "cooldowns", cd)
        doctor_env.setattr(ch.routing, "cooldowns", cd)
        _write_channels(tmp_path / "data", _GW_URL, _GW_KEY)
        doctor_env.setattr(
            doctor_mod, "_probe_service", lambda _root: _svc_status(tmp_path / "data")
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert st["gateway"] == "warn"
        assert st["channels"] == "warn"
        assert "冷却中" in r.stdout

    def test_gateway_remote_keyless_200_warns(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """远端渠道无 Key 且 /v1/models 匿名 200 → gateway 判 warn 而非 ok。"""
        _write_channels(tmp_path / "data", _GW_URL, "")
        doctor_env.setattr(
            doctor_mod, "_probe_service", lambda _root: _svc_status(tmp_path / "data")
        )
        doctor_env.setattr(
            httpx, "get", lambda *_a, **_kw: httpx.Response(200, json={"data": []})
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["gateway"] == "warn"
        assert "未配置 API Key" in r.stdout

    def test_channels_env_missing_key_warns(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """``TEXLATE_BASE_URL`` 指向远端但无 Key → channels 判 warn。"""
        _write_channels(tmp_path / "data", _GW_URL, _GW_KEY)
        doctor_env.setenv("TEXLATE_BASE_URL", "https://override.example")
        doctor_env.setattr(
            doctor_mod, "_probe_service", lambda _root: _svc_status(tmp_path / "data")
        )
        doctor_env.setattr(
            httpx, "get", lambda *_a, **_kw: httpx.Response(200, json={"data": []})
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert st["gateway"] == "warn"
        assert st["channels"] == "warn"

    def test_data_dir_unwritable_fail(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """``TEXLATE_DATA_DIR`` 指向已存在文件 → mkdir 炸 → fail + exit 1。"""
        blocker = tmp_path / "blocker"
        blocker.write_text("x", encoding="utf-8")
        doctor_env.setenv("TEXLATE_DATA_DIR", str(blocker))
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 1
        st = _statuses(r.stdout)
        assert st["data-dir"] == "fail"

    def test_babeldoc_na(self, doctor_env: pytest.MonkeyPatch) -> None:
        """babeldoc 缺席 → n/a（可选件不计 fail）。"""
        doctor_env.setattr(
            doctor_mod,
            "find_tool",
            lambda n: None if n == "babeldoc" else f"/fake/{n}",
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["babeldoc"] == "n/a"

    def test_channels_absent_na(
        self,
        doctor_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> None:
        """无 channels.json（亦无旧档）→ n/a（未建渠道是常态，读径投影兜底）。"""
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["channels"] == "n/a"

    def test_channels_ok_counts(
        self, tmp_path: Path, doctor_env: pytest.MonkeyPatch
    ) -> None:
        """渠道档在 → ok：条数/启用数/路由决议命中。

        base_url 用 https——``validate_base_url`` 拒非 loopback/tailnet 的
        http（过不了渠道校验会被 ``_load_channel`` 容错丢弃）。
        """
        ep_url = "https://ep.test/api"
        (tmp_path / "data").mkdir(parents=True)
        (tmp_path / "data" / "channels.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "channels": [
                        {
                            "id": "p1",
                            "base_url": ep_url,
                            "models": [{"model": "m1", "redirect_model": ""}],
                        },
                        {
                            "id": "p2",
                            "base_url": "https://or.test/api",
                            "enabled": False,
                        },
                    ],
                    "route": {"channel_id": "auto", "model": ""},
                }
            ),
            encoding="utf-8",
        )
        # gateway 检查会真 GET ep.test/v1/models——桩 200 免触网
        doctor_env.setattr(
            httpx, "get", lambda *_a, **_kw: httpx.Response(200, json={"data": []})
        )
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        st = _statuses(r.stdout)
        assert st["channels"] == "ok"
        assert "2 条渠道（1 启用），活动=p1" in r.stdout

    def test_channels_quarantined_warn(
        self,
        tmp_path: Path,
        doctor_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> None:
        """损坏 channels.json → load 隔离成 ``*-invalid-*`` 兄弟 → warn 留痕。"""
        data = tmp_path / "data"
        data.mkdir(parents=True)
        (data / "channels.json").write_text("{broken", encoding="utf-8")
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["channels"] == "warn"
        assert "隔离残件" in r.stdout
        assert list(data.glob("channels-invalid-*.json"))

    def test_channels_quarantine_residue_warn(
        self,
        tmp_path: Path,
        doctor_env: pytest.MonkeyPatch,  # noqa: ARG002 -- fixture 副作用
    ) -> None:
        """无渠道档但有隔离残件（channels-invalid-*）→ warn 引人看一眼；不再扫 v1 endpoints-invalid-*。"""
        data = tmp_path / "data"
        data.mkdir(parents=True)
        (data / "channels-invalid-deadbeef.json").write_text("{x", encoding="utf-8")
        r = _RUNNER.invoke(app, ["doctor"])
        assert r.exit_code == 0, r.output
        assert _statuses(r.stdout)["channels"] == "warn"
        assert "隔离残件" in r.stdout
