"""异步任务执行器：单槽队列调度、事件推送与 L2 管线驱动。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets as secrets_mod
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Final, TypeVar

from texlate.arxiv.cache import SourceCache
from texlate.arxiv.unpack import UnpackError
from texlate.compile.engine import InjectRejectError
from texlate.core.config import translator_mode
from texlate.core.logging import scrub
from texlate.formats.common import ExportError
from texlate.llm.channels import ChannelStore
from texlate.llm.gateway.client import AuthError, ChatError, RetryableHTTPError
from texlate.pipeline.config import (
    BuildArtifacts,
    RouteRejectError,
    ShareRejectError,
    StageError,
)
from texlate.pipeline.share import task_cache_key
from texlate.server.auth import (
    env_base_url,
    env_model,
    pinned_auth,
    resolve_auth,
    routed_auth,
)
from texlate.server.common import published_input_root
from texlate.server.runner.other import run_doc_task, run_html_task, run_pdf_task
from texlate.server.runner.state import (
    COMPILE_TIMEOUT,
    RunContext,
    Secrets,
    artifact_urls,
    file_meta,
    scrub_deep,
)
from texlate.server.runner.tex import execute_retranslate, run_tex_or_share
from texlate.server.runner.translators import channel_of
from texlate.server.settings import SettingsStore, server_mode
from texlate.server.store import (
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    StalePublicationError,
    Store,
    row_json,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from texlate.arxiv.fetch import Fetcher
    from texlate.compile.engine import Engine
    from texlate.llm.translator import Translator
    from texlate.server.events import EventBus
    from texlate.server.store import RevisionInput

log = logging.getLogger(__name__)
_T = TypeVar("_T")

_HEARTBEAT_S: Final = 15.0
_STOP_DRAIN_TIMEOUT_S: Final = 10.0


@dataclass(frozen=True, slots=True)
class _ErrorSpec:
    exc_types: tuple[type[Exception], ...]
    status: str
    code: str
    retryable: bool = False
    emit_error: bool = True
    reject_at: str | None = None
    msg_prefix: str = ""
    use_reason: bool = False
    fixed_message: str | None = None


_STATIC_ERROR_SPECS: Final[tuple[_ErrorSpec, ...]] = (
    _ErrorSpec((AuthError,), "fault", "provider_auth"),
    _ErrorSpec(
        (RouteRejectError,),
        "partial",
        "route_reject",
        emit_error=False,
        reject_at="route",
        msg_prefix="route reject: ",
        fixed_message="部分完成",
    ),
    _ErrorSpec(
        (ShareRejectError,),
        "partial",
        "share_verify",
        emit_error=False,
        reject_at="share_verify",
        msg_prefix="share verify: ",
        fixed_message="部分完成",
    ),
    _ErrorSpec(
        (InjectRejectError,),
        "partial",
        "inject_reject",
        emit_error=False,
        reject_at="inject",
        msg_prefix="inject reject: ",
        use_reason=True,
        fixed_message="部分完成",
    ),
    _ErrorSpec((ExportError,), "fault", "unsupported_format"),
    _ErrorSpec((UnpackError, ValueError, OSError), "fault", "parse"),
)


@dataclass(frozen=True, slots=True)
class _RetranslateJob:
    task_id: str
    seq: int
    execution_no: int
    chunk_id: str
    secrets: Secrets | None = None


class TaskRunner:
    """单槽异步任务队列与事件/存储运行时，直接驱动 ``texlate.pipeline.*``。"""

    def __init__(  # noqa: PLR0913 -- 显式依赖注入
        self,
        store: Store,
        bus: EventBus,
        data_dir: Path,
        *,
        settings_store: SettingsStore | None = None,
        channels_store: ChannelStore | None = None,
        translator_factory: Callable[[RunContext], Translator] | None = None,
        fetcher: Fetcher | None = None,
        source_cache: SourceCache | None = None,
        engine_factory: Callable[[str], Engine] | None = None,
        babeldoc: str | None = None,
        compile_timeout: float = COMPILE_TIMEOUT,
        worker_id: str | None = None,
    ) -> None:
        """初始化单槽异步任务执行器。"""
        self.store = store
        self.bus = bus
        self.data_dir = data_dir
        self.settings_store = settings_store or SettingsStore(data_dir)
        self.channels_store = channels_store or ChannelStore(data_dir)
        self.translator_factory = translator_factory
        self.fetcher = fetcher
        self._src_cache = source_cache
        self.engine_factory = engine_factory
        self.babeldoc = babeldoc
        self.compile_timeout = compile_timeout
        self.worker_id = worker_id or f"w-{secrets_mod.token_hex(6)}"
        self.secrets: dict[str, Secrets] = {}
        self._queue: asyncio.Queue[str | _RetranslateJob] | None = None
        self._pending_enqueue: list[str | _RetranslateJob] = []
        self._queued_counts: Counter[str] = Counter()
        self._slimming: set[str] = set()
        self._retr_pending: set[tuple[str, int]] = set()
        self._dispatcher: asyncio.Task[None] | None = None
        self._ticker: asyncio.Task[None] | None = None
        self._current: tuple[str, threading.Event, asyncio.Task[None]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_tid: int = 0

    @property
    def has_translator_factory(self) -> bool:
        """是否注入了自定义 ``translator_factory``（测试或嵌入场景）。"""
        return self.translator_factory is not None

    def reasoning_effort_for(self, secrets: Secrets) -> str:
        """解析渠道与模型条目配置的 ``reasoning_effort``。"""
        _ch, entry = channel_of(
            self.data_dir, secrets, channels_store=self.channels_store
        )
        return entry.reasoning_effort if entry is not None else ""

    # ------------------------------------------------------------ 生命周期

    def start(self) -> None:
        """在当前事件循环上启动调度协程与心跳协程。"""
        self._loop = asyncio.get_running_loop()
        self._loop_tid = threading.get_ident()
        self._queue = asyncio.Queue()
        pending, self._pending_enqueue = self._pending_enqueue, []
        for item in pending:
            self._queue.put_nowait(item)
        self._replay_queued()
        self._dispatcher = asyncio.create_task(
            self._dispatch_loop(), name="texlate-dispatch"
        )
        self._ticker = asyncio.create_task(
            self._heartbeat_loop(), name="texlate-heartbeat"
        )

    def _replay_queued(self) -> None:
        rows = self.store.tasks.queued_rows()
        for row in rows:
            self.enqueue(str(row["id"]))
        if rows:
            log.info("replayed %d queued task(s) after restart", len(rows))

    def pinned_secrets(
        self, row: Mapping[str, Any], *, headers: Mapping[str, str] | None = None
    ) -> Secrets | None:
        """按建任务时的受信配置重新取原渠道凭据，未指定渠道的任务沿用默认路径。"""
        cfg = row_json(row, "config_json")
        if "channel_id" not in cfg:
            return None
        auth = pinned_auth(
            self.channels_store,
            cfg["channel_id"],
            str(row["model"]),
            headers=headers,
        )
        if auth.base_url != cfg.get("base_url") or auth.dialect != cfg.get("dialect"):
            msg = "任务渠道的端点或协议已变化，请恢复原配置或新建任务"
            raise ValueError(msg)
        if (
            not auth.api_key
            and not self.has_translator_factory
            and translator_mode() != "mock"
        ):
            msg = "请在设置中配置原渠道的 API Key"
            raise AuthError(msg)
        # 使用任务创建时的推理强度，保证执行与缓存寻址一致。
        if auth.pinned is not None:
            auth.pinned.entry.reasoning_effort = str(
                row_json(row, "options_json").get("reasoning_effort") or ""
            )
        return Secrets.from_auth(auth, model=auth.model)

    def _execution_secrets(
        self, row: Mapping[str, Any], queued: Secrets | None
    ) -> Secrets:
        # 排队期间渠道可能已停用或换址。包括 PDF 在内的所有入口均在执行前复核。
        try:
            pinned = self.pinned_secrets(row)
        except ValueError as exc:
            raise AuthError(str(exc)) from exc
        if pinned is not None:
            return pinned
        if queued is not None:
            return queued
        auth = resolve_auth(
            self.settings_store.load(),
            key_env_lookup=self.channels_store.key_env_for,
        )
        if server_mode() == "local" and not (env_base_url() or env_model()):
            routed = self.channels_store.resolve_route()
            if routed is not None:
                auth = routed_auth(routed, settings=auth.settings, mode=server_mode())
        return Secrets.from_auth(auth, model=str(row["model"]))

    async def stop(self) -> None:
        """停止调度与心跳协程，并向正在运行的任务发出取消信号。"""
        for t in (self._ticker, self._dispatcher):
            if t is not None:
                t.cancel()
        if self._current is not None:
            self._current[1].set()
        for t in (self._ticker, self._dispatcher):
            if t is None:
                continue
            try:
                await t
            except asyncio.CancelledError:
                cur = asyncio.current_task()
                if cur is not None and cur.cancelling() > 0:
                    raise
            except Exception:  # noqa: BLE001, S112
                continue

    # ------------------------------------------------------------ 队列操作

    def enqueue(self, task_id: str, secrets: Secrets | None = None) -> None:
        """将任务 ID 推入执行队列。"""
        if secrets is not None:
            self.secrets[task_id] = secrets
        self._queued_counts[task_id] += 1
        if self._queue is not None:
            self._queue.put_nowait(task_id)
        else:
            self._pending_enqueue.append(task_id)

    def enqueue_retranslate(
        self, task_id: str, seq: int, secrets: Secrets | None = None
    ) -> None:
        """校验前置条件并将单分块重译作业推入队列。"""
        row = self.store.get(task_id)
        if row is None:
            msg = f"unknown task {task_id}"
            raise KeyError(msg)
        if row["status"] not in ("done", "partial"):
            msg = f"task {task_id} status {row['status']} not retranslatable"
            raise ValueError(msg)
        if task_id in self._slimming:
            msg = f"task {task_id} is being slimmed"
            raise ValueError(msg)
        base_dir = published_input_root(self.task_dir(task_id), row) / "base"
        if not base_dir.is_dir():
            msg = f"task {task_id} has no base/ tree"
            raise ValueError(msg)
        chunk_id = self.store.chunks.chunk_id_at(task_id, seq)
        if chunk_id is None:
            msg = f"task {task_id} has no chunk seq={seq}"
            raise ValueError(msg)
        key = (task_id, seq)
        if key in self._retr_pending:
            return
        self._retr_pending.add(key)
        job = _RetranslateJob(task_id, seq, row["execution_no"], chunk_id, secrets)
        self._queued_counts[task_id] += 1
        if self._queue is not None:
            self._queue.put_nowait(job)
        else:
            self._pending_enqueue.append(job)

    def cancel_running(self, task_id: str) -> bool:
        """若 ``task_id`` 正在执行则触发取消信号并返回 ``True``。"""
        if self._current is not None and self._current[0] == task_id:
            self._current[1].set()
            self._current[2].cancel()
            return True
        return False

    def inflight_task_ids(self) -> set[str]:
        """返回当前排队中或执行中的全部任务 ID 集合。"""
        ids = {tid for tid, count in self._queued_counts.items() if count > 0}
        if self._current is not None:
            ids.add(self._current[0])
        return ids | self._slimming

    async def slim_if_idle(
        self, task_id: str, walk: Callable[[], int], *, dry: bool
    ) -> int:
        """白名单读取到登记清理之间不让出事件循环。取消请求也要等文件线程退出才解锁。"""
        if task_id in self._queued_counts or self.has_blocking_job(task_id):
            return 0
        if dry:
            return await asyncio.to_thread(walk)
        future = asyncio.get_running_loop().run_in_executor(None, walk)
        self._slimming.add(task_id)
        future.add_done_callback(lambda _: self._slimming.discard(task_id))
        return await asyncio.shield(future)

    def has_blocking_job(self, task_id: str) -> bool:
        """返回任务是否正在执行或仍有待处理的单块重译作业（用于 retry 并发护栏）。"""
        if self._current is not None and self._current[0] == task_id:
            return True
        return task_id in self._slimming or any(
            tid == task_id for tid, _seq in self._retr_pending
        )

    # ------------------------------------------------------------ 运行时公开接口（线程桥接、存储与事件推送）

    def on_loop(self, fn: Callable[..., _T], *args: object, **kw: object) -> _T:
        """确保回调在事件循环线程执行（工作线程通过 ``call_soon_threadsafe`` 投递）。"""
        if self._loop is None or threading.get_ident() == self._loop_tid:
            return fn(*args, **kw)
        fut: Future[_T] = Future()

        def _run() -> None:
            try:
                fut.set_result(fn(*args, **kw))
            except Exception as e:  # noqa: BLE001
                fut.set_exception(e)

        self._loop.call_soon_threadsafe(_run)
        return fut.result()

    def task_dir(self, task_id: str) -> Path:
        """返回任务工作目录 ``<data_dir>/tasks/<task_id>``。"""
        return self.data_dir / "tasks" / task_id

    def status_of(self, task_id: str) -> str:
        """查询任务当前状态；记录不存在时返回 ``"fault"``。"""
        row = self.on_loop(self.store.get, task_id)
        return str(row["status"]) if row else "fault"

    def merge_options(
        self,
        task_id: str,
        row: dict[str, Any],
        *,
        remove: Iterable[str] = (),
        extra_fields: Mapping[str, object] | None = None,
        **updates: Any,  # noqa: ANN401 -- 任意 JSON 选项值
    ) -> dict[str, Any]:
        """从数据库读取最新 ``options_json``，合并变更后写回并同步内存 ``row``。"""
        fresh = self.store.get(task_id) or row
        opts = row_json(fresh, "options_json")
        for key in remove:
            opts.pop(key, None)
        opts.update(updates)
        raw_opts = json.dumps(opts, ensure_ascii=False)
        fields: dict[str, object] = {"options_json": raw_opts}
        if extra_fields:
            fields.update(extra_fields)
        self.store.tasks.update_fields(task_id, **fields)
        row.update(fields)
        return opts

    def source_cache(self) -> SourceCache:
        """返回共享 arXiv 源码缓存实例（按需初始化）。"""
        if self._src_cache is None:
            self._src_cache = SourceCache(self.data_dir / "src-cache")
        return self._src_cache

    def bind_resolved_cache_key(  # noqa: PLR0913
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        base_id: str,
        ver: int | None,
        *,
        source: str = "eprint",
    ) -> None:
        """钉版后仅更新寻址，继续本任务的解析、翻译与发布，保留完整的可编辑状态。"""
        if row["published_rev"] or row["kind"] not in ("arxiv", "arxiv_html"):
            return
        stored = row.get("cache_key")
        if not stored:
            return
        opts = row_json(row, "options_json")
        effort = self.reasoning_effort_for(secrets)
        resolved_key = task_cache_key(
            arxiv_id=base_id,
            version=ver,
            model=str(row["model"]),
            target_lang=str(row["target_lang"]),
            api_key=secrets.api_key,
            source=source,
            reasoning_effort=effort,
            options=opts,
            config=row_json(row, "config_json"),
        )
        if resolved_key == stored:
            return
        try:
            self.store.tasks.update_fields(task_id, cache_key=resolved_key)
        except sqlite3.IntegrityError:
            # 钉版任务已占活动槽。不得留下 latest 别名供后续其他版本复用。
            self.store.tasks.update_fields(task_id, cache_key=None)
            row["cache_key"] = None
        else:
            row["cache_key"] = resolved_key

    # ------------------------------------------------------------ SSE 事件推送与产物发布

    def _emit_if_active(
        self, task_id: str, action: Callable[[], object], *, force: bool = False
    ) -> None:
        """在事件循环线程执行副作用；默认仅在非终态下触发。"""

        def _do() -> None:
            if not force and self.status_of(task_id) in TERMINAL_STATUSES:
                return
            action()

        self.on_loop(_do)

    def emit_stage(self, task_id: str, stage: str, message: str, progress: int) -> None:
        """推进任务阶段并广播 ``stage`` 事件。"""

        def _do() -> None:
            self.store.transition(
                task_id, stage, message=message, progress=progress, force=True
            )
            self.bus.publish(
                task_id,
                "stage",
                {
                    "stage": stage,
                    "progress": progress,
                    "message": message,
                    "at": time.time(),
                },
            )

        self._emit_if_active(task_id, _do)

    def emit_progress(self, task_id: str, value: int) -> None:
        """更新任务进度百分比（仅在非终态下写入）。"""
        self._emit_if_active(
            task_id, lambda: self.store.tasks.update_fields(task_id, progress=value)
        )

    def emit_log(
        self, task_id: str, line: str, api_key: str, *, force: bool = False
    ) -> None:
        """脱敏后推送 ``log`` 事件。"""
        clean = scrub(line, api_key)
        self._emit_if_active(
            task_id,
            lambda: self.bus.publish(task_id, "log", {"line": clean}),
            force=force,
        )

    def emit_warning(
        self,
        task_id: str,
        code: str,
        message: str,
        api_key: str,
        *,
        force: bool = False,
    ) -> None:
        """脱敏后推送 ``warning`` 事件。"""
        clean = scrub(message, api_key)
        self._emit_if_active(
            task_id,
            lambda: self.bus.publish(
                task_id, "warning", {"code": code, "message": clean}
            ),
            force=force,
        )

    def emit_logfix(self, task_id: str, report: dict[str, Any], api_key: str) -> None:
        """脱敏后推送 ``logfix`` 完成事件。"""
        clean = scrub_deep(report, api_key)
        self._emit_if_active(
            task_id,
            lambda: self.bus.publish(task_id, "logfix", {"phase": "done", **clean}),
        )

    def emit_fixloop(self, task_id: str, cell: dict[str, Any], api_key: str) -> None:
        """脱敏后推送 ``fixloop`` 完成事件。"""
        clean = scrub_deep(cell, api_key)
        self._emit_if_active(
            task_id,
            lambda: self.bus.publish(
                task_id, "fixloop", {"phase": "done", "cell": clean}
            ),
        )

    def publish_artifacts_atomic(  # noqa: PLR0913
        self,
        task_id: str,
        rev: int,
        engine: str | None,
        artifacts: BuildArtifacts,
        *,
        force: bool = False,
        execution_no: int | None = None,
        chunk_rows: list[dict[str, Any]] | None = None,
        revision_input: RevisionInput | None = None,
    ) -> None:
        """计算产物文件大小与哈希后，在事件循环线程原子发布修订版。"""
        task_root = self.task_dir(task_id).resolve()
        file_specs: dict[str, dict[str, Any]] = {}
        for kind, path in artifacts.files.items():
            if not path.is_file():
                raise FileNotFoundError(path)
            rel = path.resolve().relative_to(task_root).as_posix()
            size, sha = file_meta(path)
            file_specs[kind] = {"path": rel, "bytes": size, "sha256": sha}

        def _commit() -> None:
            if (
                execution_no is None
                and not force
                and self.status_of(task_id) in TERMINAL_STATUSES
            ):
                return
            self.store.publish_revision(
                task_id,
                rev,
                engine,
                file_specs,
                remove_kinds=(
                    (
                        "md_zip",
                        "dual_json",
                        "zh_pdf",
                        "en_pdf",
                        "zh_src_zip",
                        "compile_log",
                    )
                    if execution_no is not None
                    else ()
                ),
                execution_no=execution_no,
                chunk_rows=chunk_rows,
                retranslate=force,
                revision_input=revision_input,
            )

        self.on_loop(_commit)

    def finish_terminal(  # noqa: PLR0913
        self,
        task_id: str,
        row: Mapping[str, Any],
        status: str,
        *,
        err: dict[str, Any] | None = None,
        message: str | None = None,
        emit_error: bool = False,
        stage: str | None = None,
        progress: int | None = 100,
        stats_extra: dict[str, Any] | None = None,
    ) -> None:
        """将任务推进至终态并推送 ``error``（按需）与 ``done`` 事件。"""
        if self.status_of(task_id) in TERMINAL_STATUSES:
            return
        cur_row = self.store.get(task_id) or dict(row)
        eff_prog = progress
        if eff_prog is None:
            try:
                eff_prog = int(cur_row.get("progress") or 0)
            except (TypeError, ValueError):
                eff_prog = 0
        self.store.transition(
            task_id,
            status,
            progress=eff_prog,
            error=err,
            force=True,
            message=(
                message
                if message is not None
                else ("完成" if status == "done" else "部分完成")
            ),
        )
        if emit_error and err is not None:
            st = str(cur_row.get("stage") or stage or "") or None
            self.bus.publish(task_id, "error", {**err, "stage": st, "chunk_seq": None})
        counts = self.store.chunks.chunk_counts(task_id)
        try:
            seconds = round(time.time() - float(cur_row.get("created_at") or 0), 1)
        except (TypeError, ValueError):
            seconds = 0.0
        stats: dict[str, Any] = {
            "tokens": int(cur_row.get("tokens") or 0),
            "seconds": seconds,
            "chunks_failed": counts["failed"],
        }
        if stats_extra:
            stats.update(stats_extra)
        self.bus.publish(
            task_id,
            "done",
            {
                "status": status,
                "artifacts": artifact_urls(self.store, task_id),
                "stats": stats,
            },
        )

    # ------------------------------------------------------------ dispatcher

    def _pop_queued_count(self, task_id: str) -> None:
        remaining = self._queued_counts.get(task_id, 0) - 1
        if remaining > 0:
            self._queued_counts[task_id] = remaining
        else:
            self._queued_counts.pop(task_id, None)

    async def _drain_active_task(
        self,
        cancel_flag: threading.Event,
        task: asyncio.Task[None],
        label: str,
    ) -> None:
        """停机取消时先取消并限时排空在跑子任务，避免 ``store.close()`` 抢先关闭连接。"""
        cancel_flag.set()
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=_STOP_DRAIN_TIMEOUT_S)
        except asyncio.CancelledError:
            pass
        except TimeoutError:
            log.warning(
                "active %s did not finish within %.1fs during stop",
                label,
                _STOP_DRAIN_TIMEOUT_S,
            )
        except Exception:
            log.exception("active %s raised during stop drain", label)

    async def _dispatch_loop(self) -> None:
        assert self._queue is not None  # noqa: S101
        while True:
            item = await self._queue.get()
            item_tid = item.task_id if isinstance(item, _RetranslateJob) else item
            self._pop_queued_count(item_tid)
            try:
                if isinstance(item, _RetranslateJob):
                    try:
                        await self._dispatch_retranslate(item)
                    finally:
                        self._retr_pending.discard((item.task_id, item.seq))
                    continue
                task_id = item
                row = self.store.get(task_id)
                if row is None or row["status"] != "queued":
                    self.secrets.pop(task_id, None)
                    continue
                sec = self.secrets.get(task_id)
                self.store.tasks.claim(task_id, self.worker_id)
                cancel_flag = threading.Event()
                task = asyncio.create_task(
                    self._execute_task(task_id, row, sec, cancel_flag),
                    name=f"texlate-task-{task_id}",
                )
                self._current = (task_id, cancel_flag, task)
                try:
                    await task
                except asyncio.CancelledError:
                    cur = asyncio.current_task()
                    if cur is not None and cur.cancelling() > 0:
                        await self._drain_active_task(
                            cancel_flag, task, f"task {task_id}"
                        )
                        raise
                except Exception:
                    log.exception("task %s escaped", task_id)
                finally:
                    self._current = None
                    self.secrets.pop(task_id, None)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("dispatch setup failed for %s", item)
                self.secrets.pop(item_tid, None)
                self._dispatch_fault(item_tid)
            finally:
                self._queue.task_done()

    def _dispatch_fault(self, task_id: str) -> None:
        with contextlib.suppress(Exception):
            row = self.store.get(task_id)
            if row is None or row["status"] != "queued":
                return
            err = {
                "code": "internal",
                "message": "dispatch setup failed",
                "retryable": True,
            }
            self.finish_terminal(
                task_id,
                row,
                "fault",
                err=err,
                message="dispatch setup failed",
                emit_error=True,
                progress=None,
            )

    async def _dispatch_retranslate(self, job: _RetranslateJob) -> None:
        row = self.store.get(job.task_id)
        # 另一段可以先发布。只有执行轮次和目标块仍一致时才在最新版本上重译。
        if (
            row is None
            or row["status"] not in ("done", "partial")
            or row["execution_no"] != job.execution_no
            or self.store.chunks.chunk_id_at(job.task_id, job.seq) != job.chunk_id
        ):
            return
        try:
            sec = self._execution_secrets(
                row, job.secrets or Secrets(model=str(row["model"]))
            )
        except AuthError as exc:
            self.emit_log(job.task_id, str(exc), "", force=True)
            return
        cancel_flag = threading.Event()
        task = asyncio.create_task(
            self._execute_retranslate(job.task_id, row, job.seq, sec, cancel_flag),
            name=f"texlate-retr-{job.task_id}-{job.seq}",
        )
        self._current = (job.task_id, cancel_flag, task)
        try:
            await task
        except asyncio.CancelledError:
            cur = asyncio.current_task()
            if cur is not None and cur.cancelling() > 0:
                await self._drain_active_task(
                    cancel_flag, task, f"retranslate {job.task_id} seq={job.seq}"
                )
                raise
        except StalePublicationError as exc:
            log.info("discarding %s", exc)
        except Exception:
            log.exception("retranslate %s seq=%d escaped", job.task_id, job.seq)
        finally:
            self._current = None

    async def _execute_retranslate(
        self,
        task_id: str,
        row: dict[str, Any],
        seq: int,
        secrets: Secrets,
        cancel_flag: threading.Event,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._loop_tid = threading.get_ident()
        await execute_retranslate(self, task_id, row, seq, secrets, cancel_flag)

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_S)
            cur = self._current
            if cur is None:
                continue
            with contextlib.suppress(Exception):
                self.store.tasks.heartbeat(cur[0])

    # ------------------------------------------------------------ top-level task execution

    async def _execute_task(  # noqa: C901 -- task kind & error router
        self,
        task_id: str,
        row: dict[str, Any],
        queued: Secrets | None,
        cancel_flag: threading.Event,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._loop_tid = threading.get_ident()
        kind = str(row["kind"])
        if cancel_flag.is_set() or self.status_of(task_id) == "cancelled":
            if self.status_of(task_id) != "cancelled":
                self.finish_terminal(
                    task_id,
                    row,
                    "cancelled",
                    message="已取消",
                    progress=None,
                )
            return
        secrets = queued or Secrets(model=str(row["model"]))
        try:
            secrets = self._execution_secrets(row, queued)
            if kind == "upload_pdf":
                await run_pdf_task(self, task_id, row, secrets, cancel_flag)
            elif kind in ("docx", "epub"):
                await run_doc_task(self, task_id, row, secrets, cancel_flag)
            elif kind == "arxiv_html":
                await run_html_task(self, task_id, row, secrets, cancel_flag)
            elif kind == "share":
                await run_tex_or_share(
                    self, task_id, row, secrets, cancel_flag, is_share_import=True
                )
            else:
                await run_tex_or_share(
                    self, task_id, row, secrets, cancel_flag, is_share_import=False
                )
        except asyncio.CancelledError:
            cancel_flag.set()
            if self.status_of(task_id) in ACTIVE_STATUSES:
                self.finish_terminal(
                    task_id,
                    row,
                    "interrupted",
                    message="worker cancelled",
                    progress=None,
                )
            raise
        except StalePublicationError as e:
            log.info("discarding %s", e)
        except Exception as e:
            if not self._handle_mapped_error(task_id, row, e, secrets.api_key):
                log.exception("task %s crashed", task_id)
                clean = scrub(f"{type(e).__name__}: {e}", secrets.api_key)
                self.finish_terminal(
                    task_id,
                    row,
                    "fault",
                    err={"code": "internal", "message": clean, "retryable": True},
                    message=clean,
                    emit_error=True,
                    progress=None,
                )

    def _handle_mapped_error(
        self,
        task_id: str,
        row: Mapping[str, Any],
        exc: Exception,
        api_key: str,
    ) -> bool:
        """按声明式错误映射表将已知任务异常收敛为终态；未命中返回 ``False``。"""
        if isinstance(exc, StageError):
            clean = scrub(str(exc), api_key)
            self.finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": exc.code, "message": clean, "retryable": exc.retryable},
                message=clean,
                emit_error=True,
                stage=exc.stage,
                progress=None,
            )
            return True
        if isinstance(exc, RetryableHTTPError):
            code = (
                "provider_rate"
                if exc.status == HTTPStatus.TOO_MANY_REQUESTS
                else "provider_timeout"
            )
            clean = scrub(str(exc), api_key)
            self.finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": code, "message": clean, "retryable": True},
                message=clean,
                emit_error=True,
                progress=None,
            )
            return True
        for spec in _STATIC_ERROR_SPECS:
            if isinstance(exc, spec.exc_types):
                raw_msg = (
                    exc.reason
                    if spec.use_reason and isinstance(exc, InjectRejectError)
                    else str(exc)
                )
                err_msg = (
                    f"{spec.msg_prefix}{raw_msg}"
                    if spec.msg_prefix
                    else scrub(raw_msg, api_key)
                )
                err: dict[str, Any] = {
                    "code": spec.code,
                    "message": err_msg,
                    "retryable": spec.retryable,
                }
                if spec.reject_at is not None:
                    err["reject_at"] = spec.reject_at
                self.finish_terminal(
                    task_id,
                    row,
                    spec.status,
                    err=err,
                    message=(
                        spec.fixed_message
                        if spec.fixed_message is not None
                        else err_msg
                    ),
                    emit_error=spec.emit_error,
                    progress=None,
                )
                return True
        if isinstance(exc, ChatError):
            clean = scrub(str(exc), api_key)
            self.finish_terminal(
                task_id,
                row,
                "fault",
                err={
                    "code": "provider_error",
                    "message": clean,
                    "retryable": exc.retryable,
                },
                message=clean,
                emit_error=True,
                progress=None,
            )
            return True
        return False


__all__ = ["TaskRunner"]
