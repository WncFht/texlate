"""P0 回归测试：``run_tool_in_wdir`` 密钥隔离与 4-tuple 解包 + ``run_fixloop`` 多错候选解包。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from texlate.compile.engine.base import CompRes, EngineFamily
from texlate.compile.fix import helpers as fix_helpers
from texlate.compile.fix.fixloop import run_fixloop
from texlate.compile.fix.types import FixContext
from texlate.compile.log.texlog import parse_log_text

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    import pytest


class _StubEngine:
    """最小 Engine 桩：按轮次回调产出 ``CompRes``。"""

    family: EngineFamily = "pdftex"
    caps: frozenset[str] = frozenset()

    def __init__(self, handler: Callable[[Path, str, int], CompRes]) -> None:
        self.name = "hjfy-pdflatex"
        self._handler = handler
        self.round_n = 0

    def detect(self) -> str | None:
        return "/usr/bin/true"

    def prepare(
        self, root: Path, main: str, *, expect_cjk: bool = True
    ) -> dict[str, object]:
        _ = (root, main, expect_cjk)
        return {}

    def compile(  # noqa: PLR0913 -- 对齐 Engine 协议签名
        self,
        wdir: Path,
        main: str,
        *,
        passes: int | None = None,
        timeout: float = 120.0,
        outdir: Path | None = None,
        sandbox: bool = True,
        env_extra: dict[str, str] | None = None,
        best_effort: bool = False,
        flags: Iterable[str] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> CompRes:
        _ = (
            passes,
            timeout,
            outdir,
            sandbox,
            env_extra,
            best_effort,
            flags,
            should_cancel,
        )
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


def test_run_tool_in_wdir_strips_secrets_and_unpacks_4tuple(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run_tool_in_wdir`` 严禁泄漏 ``OPENAI_API_KEY`` 并正确解包 ``run_process`` 四元组。"""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-must-not-leak")
    monkeypatch.setenv("TEXLATE_API_KEY", "sk-texlate-secret")
    captured: dict[str, object] = {}

    def _fake_run_process(
        cmd: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout: float,
    ) -> tuple[int | None, str, float, bool | str]:
        captured["cmd"] = cmd
        captured["cwd"] = cwd
        captured["env"] = env
        captured["timeout"] = timeout
        return 0, "biber ok\n", 0.12, False

    monkeypatch.setattr(fix_helpers, "find_tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(fix_helpers, "run_process", _fake_run_process)

    ctx = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    rc, out, timed_out = fix_helpers.run_tool_in_wdir(
        ctx, ["biber", "main"], timeout=30.0
    )

    assert rc == 0
    assert out == "biber ok\n"
    assert timed_out is False
    env = captured["env"]
    assert isinstance(env, dict)
    assert "OPENAI_API_KEY" not in env
    assert "TEXLATE_API_KEY" not in env
    assert env["openin_any"] == "p"
    assert env["openout_any"] == "p"
    assert env["shell_escape"] == "f"


def test_run_tool_in_wdir_none_rc_and_sentry_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run_process`` 返回 ``rc=None`` 与字符串 ``timed_out`` 哨兵名时归一为 ``(-1, out, True)``。"""
    monkeypatch.setattr(fix_helpers, "find_tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        fix_helpers,
        "run_process",
        lambda *_a, **_kw: (None, "killed output", 1.5, "vbox_flood"),
    )
    ctx = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    rc, out, timed_out = fix_helpers.run_tool_in_wdir(ctx, ["gs", "-v"])
    assert rc == -1
    assert out == "killed output"
    assert timed_out is True


def test_run_fixloop_multi_error_log_does_not_crash_on_unpack(tmp_path: Path) -> None:
    """多错日志下 ``err_candidates(pl)[1:]`` 四元组正确拆为二元组，不抛 ``ValueError``。"""
    (tmp_path / "main.tex").write_text(
        "\\documentclass{elsart}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    multi_err_log = (
        "! Undefined control sequence.\n"
        "l.5 \\totallyUnknownMacroOne\n\n"
        "! LaTeX Error: File `elsart.cls' not found.\n"
        "l.1 \\documentclass{elsart}\n"
    )

    def _handler(wdir: Path, main: str, _rnd: int) -> CompRes:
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
        return CompRes(
            engine="hjfy-pdflatex",
            ok=False,
            rc=1,
            parsed_log=parse_log_text(multi_err_log),
        )

    eng = _StubEngine(_handler)
    out = run_fixloop(tmp_path, eng, main_rel="main.tex")
    # 第二条错（missing_file elsart.cls）被成功派发至 legacy_journal_shim 而不是在解包时炸 ValueError
    assert out.verdict == "clean"
    assert (tmp_path / "elsart.cls").is_file()
