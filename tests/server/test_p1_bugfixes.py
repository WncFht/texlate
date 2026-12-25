"""Phase 1A 专项回归测试：Bug 3（_PerCallTranslator auto_glossary_fn）、Bug 6（splice_emit_issues + logfix_job expect_cjk）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from texlate.compile.engine import CompRes
from texlate.compile.judge import Verdict
from texlate.latex.api import parse_file
from texlate.pipecore._logfix import logfix_job
from texlate.pipecore.chain import repair_chain
from texlate.pipecore.tail import PipeJob
from texlate.repair import TreeRun
from texlate.server.worker._common import Secrets, TaskCtx, chunk_db_id
from texlate.server.worker.compile.splice import _CompileSplice
from texlate.server.worker.translate.xlator import _TranslateXlator
from texlate.xlat import autogloss as ag
from texlate.xlat.pipeline import XlatPipeline

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from texlate.xlat.client import ChatClient

# ---------------------------------------------------------------- Bug 3


class _DummyXlatorHost(_TranslateXlator):
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self._translator_factory = None
        self._mock_warned: set[str] = set()
        self.warnings: list[tuple[str, str]] = []

    def _warning(self, _ctx: TaskCtx, code: str, message: str) -> None:
        self.warnings.append((code, message))

    def _on_loop(
        self, fn: Callable[..., object], *args: object, **kw: object
    ) -> object:
        return fn(*args, **kw)


def _mk_ctx(tmp_path: Path, *, auto_glossary: bool) -> TaskCtx:
    row = {
        "id": "t_0123456789abcdef",
        "kind": "upload_docx",
        "status": "translating",
        "target_lang": "zh-CN",
        "model": "m1",
        "config_json": "{}",
        "options_json": '{"auto_glossary": true}'
        if auto_glossary
        else '{"auto_glossary": false}',
    }
    secrets = Secrets(
        base_url="http://mock.local:3033",
        api_key="sk-test",
        model="m1",
        dialect="openai",
        source="settings",
    )
    return TaskCtx(
        store=None,  # type: ignore[arg-type]
        bus=None,  # type: ignore[arg-type]
        task_id=row["id"],
        root=tmp_path,
        row=row,
        secrets=secrets,
    )


class TestPerCallAutoGlossary:
    """Bug 3 回归：``_resolve_translator(sink=...)`` 产出的 ``_PerCallTranslator`` 拿到惰性 ``auto_glossary_fn``。"""

    def test_sink_branch_provides_lazy_ephemeral_auto_glossary(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("TEXLATE_TRANSLATOR", raising=False)
        host = _DummyXlatorHost(tmp_path)
        ctx = _mk_ctx(tmp_path, auto_glossary=True)
        tr = host._resolve_translator(ctx, sink=lambda _u: None)  # noqa: SLF001

        assert getattr(tr, "auto_glossary_fn", None) is not None
        # XlatPipeline(config=None) 能从 _PerCallTranslator 上拾取 auto_glossary_fn（export/common.py 路径）
        pipe = XlatPipeline(tr)
        assert pipe.cfg.auto_glossary_fn is tr.auto_glossary_fn

        # 验证跨 loop 惰性构造并正确关闭短命 ChatClient（不提前绑 loop）
        seen_clients: list[ChatClient] = []
        seen_models: list[str] = []

        async def fake_extract(
            texts: list[str],
            client: ChatClient,
            *,
            model: str = "",
            reasoning_effort: str = "",  # noqa: ARG001
        ) -> dict[str, str]:
            seen_clients.append(client)
            seen_models.append(model)
            assert not client._http.is_closed  # noqa: SLF001
            assert texts == ["quantum circuit"]
            return {"quantum circuit": "量子电路"}

        monkeypatch.setattr(ag, "extract_terms", fake_extract)

        # 在独立 ephemeral asyncio.run loop 中调用
        got = asyncio.run(tr.auto_glossary_fn(["quantum circuit"]))
        assert got == {"quantum circuit": "量子电路"}
        assert len(seen_clients) == 1
        assert seen_models == ["m1"]
        assert seen_clients[0]._http.is_closed  # noqa: SLF001 -- async with 退出即关

        # 二次调用命中 ctx.memo，不再重复建 client
        got2 = asyncio.run(tr.auto_glossary_fn(["other"]))
        assert got2 == {"quantum circuit": "量子电路"}
        assert len(seen_clients) == 1

    def test_sink_branch_respects_auto_glossary_false(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("TEXLATE_TRANSLATOR", raising=False)
        host = _DummyXlatorHost(tmp_path)
        ctx = _mk_ctx(tmp_path, auto_glossary=False)
        tr = host._resolve_translator(ctx, sink=lambda _u: None)  # noqa: SLF001
        assert getattr(tr, "auto_glossary_fn", None) is None


# ---------------------------------------------------------------- Bug 6A


class _DummySpliceHost(_CompileSplice):
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.logs: list[str] = []
        self.warnings: list[tuple[str, str]] = []
        self._translator_factory = None

    def _abort_if_cancelled(self, _ctx: TaskCtx) -> None:
        pass

    def _on_loop(
        self, fn: Callable[..., object], *args: object, **kw: object
    ) -> object:
        return fn(*args, **kw)

    def _all_chunks(self, _ctx: TaskCtx) -> list[dict[str, Any]]:
        return self._rows

    def _env_judge_filter(
        self,
        _ctx: TaskCtx,
        trans: dict[str, str],
        _rows: list[dict[str, Any]],
    ) -> dict[str, str]:
        return trans

    def _log(self, _ctx: TaskCtx, line: str) -> None:
        self.logs.append(line)

    def _warning(self, _ctx: TaskCtx, code: str, message: str) -> None:
        self.warnings.append((code, message))

    def _resid_sweep(self, _ctx: TaskCtx) -> None:
        pass

    def _register(self, _ctx: TaskCtx, _kind: str, _rel: str) -> None:
        pass


def test_build_zh_invokes_splice_emit_issues_sentinel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 6A 回归：``_build_zh`` 补调 ``splice_emit_issues``，命中时记日志并发 ``splice_emit`` warning。"""
    import texlate.server.worker.compile.splice as splice_mod  # noqa: PLC0415

    base_dir = tmp_path / "base"
    base_dir.mkdir()
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "This is a clean English paragraph for testing splice emit checks. "
        "It has enough prose sentences to pass the document scanner cleanly.\n"
        "\\end{document}\n"
    )
    (base_dir / "main.tex").write_text(src, encoding="utf-8")
    res = parse_file(base_dir / "main.tex")
    scans = {"main.tex": res}
    assert res.chunks

    c0 = res.chunks[0]
    cid = chunk_db_id("main.tex", c0.span.start, c0.span.end)
    # 故意注入不配平的孤立 '{' 与 U+FFFD，触发 emit_brace_skew + emit_fffd
    bad_zh = "这是一段带坏花括号 { 和替换符 \ufffd 的测试译文。"
    rows = [{"chunk_id": cid, "status": "ok", "translation": bad_zh}]

    ctx = TaskCtx(
        store=None,  # type: ignore[arg-type]
        bus=None,  # type: ignore[arg-type]
        task_id="t_1111111111111111",
        root=tmp_path,
        row={"id": "t_1111111111111111", "options_json": '{"seq_marks": false}'},
        secrets=Secrets(base_url="", api_key="", model="m", dialect="auto"),
    )
    ctx.main_rel = "main.tex"
    ctx.scans = scans

    monkeypatch.setattr(
        splice_mod, "prepare_build", lambda _d, _m, *_a, **_kw: {"ok": True}
    )
    host = _DummySpliceHost(rows)
    host._build_zh(ctx)  # noqa: SLF001

    assert any("splice_emit" in line for line in host.logs)
    codes = [code for code, _msg in host.warnings]
    assert "splice_emit" in codes
    warn_msg = next(msg for code, msg in host.warnings if code == "splice_emit")
    assert "emit_brace_skew" in warn_msg
    assert "emit_fffd" in warn_msg


# ---------------------------------------------------------------- Bug 6B


def test_logfix_job_and_repair_chain_forward_expect_cjk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 6B 回归：``logfix_job`` 与 ``repair_chain`` 透传 ``expect_cjk=False``，不再硬编码 ``True``。"""
    import texlate.pipecore._logfix as logfix_mod  # noqa: PLC0415
    import texlate.pipecore.chain as chain_mod  # noqa: PLC0415

    seen_expect_cjk: list[bool] = []
    dummy_res = CompRes(engine="xelatex", ok=True, pdf=tmp_path / "main.pdf", rc=0)
    dummy_verdict = Verdict(status="clean", reasons=[], cjk_chars=-1)

    def fake_compile_judge(
        _job: PipeJob, *, expect_cjk: bool = True, **_kw: object
    ) -> tuple[CompRes, Verdict]:
        seen_expect_cjk.append(expect_cjk)
        return dummy_res, dummy_verdict

    def fake_logfix(
        _run: TreeRun,
        _work: Path,
        _main_rel: str,
        _res: CompRes,
        _cap: int,
        *,
        retranslate: object,  # noqa: ARG001
        recompile: Callable[[], tuple[CompRes, Verdict]],
        **_kw: object,
    ) -> tuple[dict[str, Any], CompRes, Verdict]:
        new_res, verdict = recompile()
        return {"enabled": True, "errors": 0}, new_res, verdict

    monkeypatch.setattr(logfix_mod, "_compile_judge_job", fake_compile_judge)
    monkeypatch.setattr(logfix_mod, "logfix", fake_logfix)

    job = PipeJob(tmp_path, "main.tex", "xelatex", 10.0)
    run = TreeRun(scans=[], trans={}, chunk_ins={}, pipe=None)  # type: ignore[arg-type]

    # 1) 直调 logfix_job(expect_cjk=False)
    _rep, _res, tail = logfix_job(job, run, dummy_res, 5, expect_cjk=False)
    assert tail is not None
    assert seen_expect_cjk == [False]

    # 2) 经 repair_chain(expect_cjk=False) 透传到 logfix_job
    seen_expect_cjk.clear()
    monkeypatch.setattr(chain_mod, "logfix_job", logfix_job)
    rec: dict[str, Any] = {"status": "fail"}
    repair_chain(
        rec,
        job,
        run,
        dummy_res,
        expect_cjk=False,
        logfix_on=True,
        fixloop_on=False,
        logfix_max_chunks=5,
    )
    assert seen_expect_cjk == [False]
