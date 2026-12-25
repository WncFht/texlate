"""Lean async ``TaskRunner`` directly driving L2 ``texlate.pipeline.*``.

Zero Mixins, zero ``TaskCtx`` god object, zero ``seams.py``, zero ``PipelineWorker``,
zero ``def __getattr__``, and zero v1 ``legacy_path`` references.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import secrets as secrets_mod
import shutil
import sqlite3
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, TypeVar

from texlate.arxiv.acquire import acquire_source
from texlate.arxiv.cache import SourceCache
from texlate.arxiv.fetch import AcquireStatus, Fetcher, normalize_arxiv_id
from texlate.arxiv.meta import fetch_metadata
from texlate.arxiv.ratelimit import RateLimiter
from texlate.arxiv.unpack import UnpackError, unpack_sniffed
from texlate.compile.engine import InjectRejectError
from texlate.core.config import opt_switch
from texlate.core.sandbox import find_tool
from texlate.export.common import ExportError
from texlate.pipeline.config import (
    PIPE_TO_DB,
    BuildArtifacts,
    PipelineCallbacks,
    RepairPolicy,
    RouteRejectError,
    RunConfig,
    ShareRejectError,
    StageError,
    chunk_error_code,
    delivered_db,
    front_matter_of,
    resolve_glossary_path,
    tgt_lang_name,
)
from texlate.pipeline.doc import run_doc_pipeline
from texlate.pipeline.html import (
    emit_html_artifacts,
    fetch_arxiv_html_doc,
    html_chunk_rows,
    html_ph_frag_map,
)
from texlate.pipeline.logfix import make_llm_hook
from texlate.pipeline.pdf import (
    BabeldocJob,
    lang_out_for,
    run_babeldoc,
    write_glossary_csv,
)
from texlate.pipeline.pdf import default_timeout as babeldoc_default_timeout
from texlate.pipeline.retranslate import retranslate_chunk
from texlate.pipeline.share import (
    OPTION_FALSE_WORDS,
    ShareError,
    cache_key_for,
    glossary_content_hash,
    index_lookup,
    reconcile_share_chunks,
    share_key,
    share_manifest,
    share_pack_publish,
    unpack_share,
)
from texlate.pipeline.tex import (
    build_dual_and_seqpos,
    compile_and_align_revision,
    parse_base,
    ph_frag_map_for_scans,
    prepare_base,
)
from texlate.server._bridge import (
    COMPILE_TIMEOUT,
    KIND_URL,
    PROGRESS,
    URL_KIND,
    DBStateBridge,
    RunContext,
    Secrets,
    aclose_clients,
    artifact_urls,
    channel_of,
    env_timeout,
    flush_chunk_updates,
    load_task_glossary,
    make_auto_glossary_fn,
    make_segment_cache,
    new_usage_meter,
    resolve_translator,
    scrub_deep,
    translator_clients,
)
from texlate.server.channels import ChannelStore, routed_auth
from texlate.server.settings import (
    SettingsStore,
    env_base_url,
    env_model,
    resolve_auth,
    scrub,
    server_mode,
    share_dir,
)
from texlate.server.store import ACTIVE_STATUSES, TERMINAL_STATUSES, Store, row_json
from texlate.server.upload import _classify_upload, _safe_name, unpack_zip
from texlate.xlat.client import AuthError, ChatError, RetryableHTTPError
from texlate.xlat.glossary import LOCAL_GLOSSARY_NAME
from texlate.xlat.glossary import _default_user_path as user_glossary_path
from texlate.xlat.pipeline import (
    ChunkIn,
    ChunkResult,
    MockTranslator,
    PipelineConfig,
    XlatPipeline,
)
from texlate.xlat.validate import pair_feedback

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from texlate.compile.engine import Engine
    from texlate.server.events import EventBus
    from texlate.xlat.pipeline import Translator

log = logging.getLogger(__name__)
_T = TypeVar("_T")

_HEARTBEAT_S: Final = 15.0
_FLUSH_N: Final = 8
_FLUSH_MS: Final = 0.5
_FETCH_NO_RETRY: Final = frozenset(
    {
        AcquireStatus.PDF_ONLY,
        AcquireStatus.UNKNOWN_FORMAT,
        AcquireStatus.TOO_LARGE,
        AcquireStatus.NOT_FOUND,
    }
)


def share_pack_manifest_for_row(
    task_root: Path, row: Mapping[str, Any]
) -> dict[str, object] | None:
    """Derive 7-part share manifest dict from a task DB row and ``base/`` glossary layers."""
    base, ver = normalize_arxiv_id(str(row.get("arxiv_id") or ""))
    if not base:
        return None
    cfg = row_json(dict(row), "config_json")
    opts = row_json(dict(row), "options_json")
    base_dir = task_root / "base"
    gpath = str(cfg.get("glossary") or opts.get("glossary") or "")
    gdir = str(cfg.get("glossary_dir") or "")
    user_layer = resolve_glossary_path(gpath, gdir, base_dir) if gpath else None
    local = base_dir / LOCAL_GLOSSARY_NAME
    local_layer = local if local.is_file() else None
    ghash = glossary_content_hash(
        user_layer=user_layer,
        local_layer=local_layer,
        fallback_user=user_glossary_path(),
        strict_layers=frozenset(f for f in (user_layer, local_layer) if f is not None),
    )
    return share_manifest(
        arxiv_base=base,
        version=ver,
        model=str(row["model"]),
        target_lang=str(row["target_lang"]),
        glossary_hash=ghash,
        options=opts,
    )


def share_artifact_paths(
    store: Store, task_id: str, task_root: Path
) -> dict[str, Path]:
    """Resolve ``{zh-src.zip, zh.pdf, dual.json}`` from ``store.files(task_id)``."""
    files = store.files(task_id)
    out: dict[str, Path] = {}
    root_r = task_root.resolve()
    for db_kind, arcname in (
        ("zh_src_zip", "zh-src.zip"),
        ("zh_pdf", "zh.pdf"),
        ("dual_json", "dual.json"),
    ):
        rec = files.get(db_kind)
        if rec is None:
            continue
        cand = (task_root / str(rec["path"])).resolve()
        if cand.is_relative_to(root_r) and cand.is_file():
            out[arcname] = cand
    return out


def _file_meta(path: Path) -> tuple[int, str]:
    blob = path.read_bytes()
    return len(blob), hashlib.sha256(blob).hexdigest()


@dataclass(frozen=True, slots=True)
class _RetranslateJob:
    task_id: str
    seq: int
    secrets: Secrets | None = None


class TaskRunner:
    """Single-slot async task queue + SSE/store bridge driving ``texlate.pipeline.*``."""

    def __init__(  # noqa: PLR0913 -- explicit dependency injection
        self,
        store: Store,
        bus: EventBus,
        data_dir: Path,
        *,
        translator_factory: Callable[[RunContext], Translator] | None = None,
        fetcher: Fetcher | None = None,
        source_cache: SourceCache | None = None,
        engine_factory: Callable[[str], Engine] | None = None,
        babeldoc: str | None = None,
        compile_timeout: float = COMPILE_TIMEOUT,
        worker_id: str | None = None,
    ) -> None:
        """Initialize the single-slot task runner."""
        self.store = store
        self.bus = bus
        self.data_dir = data_dir
        self._translator_factory = translator_factory
        self._fetcher = fetcher
        self._src_cache = source_cache
        self._engine_factory = engine_factory
        self._babeldoc = babeldoc
        self._compile_timeout = compile_timeout
        self.worker_id = worker_id or f"w-{secrets_mod.token_hex(6)}"
        self.secrets: dict[str, Secrets] = {}
        self._queue: asyncio.Queue[str | _RetranslateJob] | None = None
        self._pending_enqueue: list[str | _RetranslateJob] = []
        self._retr_pending: set[tuple[str, int]] = set()
        self._dispatcher: asyncio.Task[None] | None = None
        self._ticker: asyncio.Task[None] | None = None
        self._current: tuple[str, threading.Event, asyncio.Task[None]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_tid: int = 0

    @property
    def has_translator_factory(self) -> bool:
        """Whether a custom ``translator_factory`` test/embed hook was injected."""
        return self._translator_factory is not None

    def reasoning_effort_for(self, secrets: Secrets) -> str:
        """Resolve configured ``reasoning_effort`` for a channel+model pair."""
        _ch, entry = channel_of(self.data_dir, secrets)
        return str((entry or {}).get("reasoning_effort") or "")

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the dispatcher and heartbeat tasks on the active event loop."""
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
        rows = self.store.queued_rows()
        if not rows:
            return
        cstore = ChannelStore(self.data_dir)
        auth = resolve_auth(
            SettingsStore(self.data_dir).load(),
            key_env_lookup=cstore.key_env_for,
        )
        if server_mode() == "local" and not (env_base_url() or env_model()):
            routed = cstore.resolve_route()
            if routed is not None:
                auth = routed_auth(routed, settings=auth.settings, mode=server_mode())
        for r in rows:
            self.enqueue(str(r["id"]), Secrets.from_auth(auth, model=str(r["model"])))
        log.info("replayed %d queued task(s) after restart", len(rows))

    async def stop(self) -> None:
        """Stop dispatcher/heartbeat tasks and signal cancellation to active work."""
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

    # ------------------------------------------------------------ queue ops

    def enqueue(self, task_id: str, secrets: Secrets | None = None) -> None:
        """Enqueue a task ID for execution."""
        if secrets is not None:
            self.secrets[task_id] = secrets
        if self._queue is not None:
            self._queue.put_nowait(task_id)
        else:
            self._pending_enqueue.append(task_id)

    def enqueue_retranslate(
        self, task_id: str, seq: int, secrets: Secrets | None = None
    ) -> None:
        """Validate and enqueue a single-chunk retranslation job."""
        row = self.store.get(task_id)
        if row is None:
            msg = f"unknown task {task_id}"
            raise KeyError(msg)
        if row["status"] not in ("done", "partial"):
            msg = f"task {task_id} status {row['status']} not retranslatable"
            raise ValueError(msg)
        base_dir = self.data_dir / "tasks" / task_id / "base"
        if not base_dir.is_dir():
            msg = f"task {task_id} has no base/ tree"
            raise ValueError(msg)
        if not self.store.chunk_exists(task_id, seq):
            msg = f"task {task_id} has no chunk seq={seq}"
            raise ValueError(msg)
        key = (task_id, seq)
        if key in self._retr_pending:
            return
        self._retr_pending.add(key)
        job = _RetranslateJob(task_id=task_id, seq=seq, secrets=secrets)
        if self._queue is not None:
            self._queue.put_nowait(job)
        else:
            self._pending_enqueue.append(job)

    def cancel_running(self, task_id: str) -> bool:
        """Cancel ``task_id`` if it is currently executing."""
        if self._current is not None and self._current[0] == task_id:
            self._current[1].set()
            self._current[2].cancel()
            return True
        return False

    def inflight_task_ids(self) -> set[str]:
        """Return task IDs currently queued or running."""
        ids: set[str] = set()
        items: list[str | _RetranslateJob] = list(self._pending_enqueue)
        if self._queue is not None:
            items.extend(self._queue._queue)  # noqa: SLF001
        for item in items:
            ids.add(item.task_id if isinstance(item, _RetranslateJob) else item)
        if self._current is not None:
            ids.add(self._current[0])
        return ids

    # ------------------------------------------------------------ loop bridge

    def _on_loop(self, fn: Callable[..., _T], *args: object, **kw: object) -> _T:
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

    def _task_dir(self, task_id: str) -> Path:
        return self.data_dir / "tasks" / task_id

    def _status_of(self, task_id: str) -> str:
        row = self._on_loop(self.store.get, task_id)
        return str(row["status"]) if row else "fault"

    def _emit_stage(
        self, task_id: str, stage: str, message: str, progress: int
    ) -> None:
        def _do() -> None:
            if self._status_of(task_id) in TERMINAL_STATUSES:
                return
            self.store.transition(
                task_id, stage, message=message, progress=progress, force=True
            )
            self.bus.publish(
                task_id,
                "stage",
                {"stage": stage, "progress": progress, "message": message, "at": time.time()},
            )

        self._on_loop(_do)

    def _emit_progress(self, task_id: str, value: int) -> None:
        def _do() -> None:
            if self._status_of(task_id) in TERMINAL_STATUSES:
                return
            self.store.update_fields(task_id, progress=value)

        self._on_loop(_do)

    def _emit_log(
        self, task_id: str, line: str, api_key: str, *, force: bool = False
    ) -> None:
        clean = scrub(line, api_key)

        def _do() -> None:
            if not force and self._status_of(task_id) in TERMINAL_STATUSES:
                return
            self.bus.publish(task_id, "log", {"line": clean})

        self._on_loop(_do)

    def _emit_warning(
        self, task_id: str, code: str, message: str, api_key: str, *, force: bool = False
    ) -> None:
        clean = scrub(message, api_key)

        def _do() -> None:
            if not force and self._status_of(task_id) in TERMINAL_STATUSES:
                return
            self.bus.publish(task_id, "warning", {"code": code, "message": clean})

        self._on_loop(_do)

    def _emit_logfix(
        self, task_id: str, report: dict[str, Any], api_key: str
    ) -> None:
        clean = scrub_deep(report, api_key)

        def _do() -> None:
            if self._status_of(task_id) in TERMINAL_STATUSES:
                return
            self.bus.publish(task_id, "logfix", {"phase": "done", **clean})

        self._on_loop(_do)

    def _emit_fixloop(
        self, task_id: str, cell: dict[str, Any], api_key: str
    ) -> None:
        clean = scrub_deep(cell, api_key)

        def _do() -> None:
            if self._status_of(task_id) in TERMINAL_STATUSES:
                return
            self.bus.publish(task_id, "fixloop", {"phase": "done", "cell": clean})

        self._on_loop(_do)

    def _publish_artifacts_atomic(
        self,
        task_id: str,
        rev: int,
        engine: str | None,
        artifacts: BuildArtifacts,
        *,
        force: bool = False,
    ) -> None:
        """Compute hashes off-loop if needed, then atomically flip ``published_rev`` in SQLite."""
        task_root = self._task_dir(task_id).resolve()
        file_specs: dict[str, dict[str, Any]] = {}
        for kind, path in artifacts.files.items():
            if not path.is_file():
                continue
            rel = path.resolve().relative_to(task_root).as_posix()
            size, sha = _file_meta(path)
            file_specs[kind] = {"path": rel, "bytes": size, "sha256": sha}

        def _commit() -> None:
            if not force and self._status_of(task_id) in TERMINAL_STATUSES:
                return
            self.store.publish_revision(
                task_id,
                rev,
                engine,
                file_specs,
                remove_kinds=("md_zip",) if "zh_pdf" in file_specs else (),
            )

        self._on_loop(_commit)

    def _finish_terminal(  # noqa: PLR0913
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
        if self._status_of(task_id) in TERMINAL_STATUSES:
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
        counts = self.store.chunk_counts(task_id)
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

    async def _dispatch_loop(self) -> None:
        assert self._queue is not None  # noqa: S101
        while True:
            item = await self._queue.get()
            try:
                if isinstance(item, _RetranslateJob):
                    await self._dispatch_retranslate(item)
                    continue
                task_id = item
                row = self.store.get(task_id)
                if row is None or row["status"] != "queued":
                    self.secrets.pop(task_id, None)
                    continue
                sec = self.secrets.get(task_id) or Secrets(model=str(row["model"]))
                self.store.claim(task_id, self.worker_id)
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
                tid = item.task_id if isinstance(item, _RetranslateJob) else item
                self.secrets.pop(tid, None)
                self._dispatch_fault(tid)
            finally:
                self._queue.task_done()

    def _dispatch_fault(self, task_id: str) -> None:
        with contextlib.suppress(Exception):
            row = self.store.get(task_id)
            if row is None or row["status"] != "queued":
                return
            err = {"code": "internal", "message": "dispatch setup failed", "retryable": True}
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err=err,
                message="dispatch setup failed",
                emit_error=True,
                progress=None,
            )

    async def _dispatch_retranslate(self, job: _RetranslateJob) -> None:
        self._retr_pending.discard((job.task_id, job.seq))
        row = self.store.get(job.task_id)
        if row is None or row["status"] not in ("done", "partial"):
            return
        sec = job.secrets or Secrets(model=str(row["model"]))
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
                raise
        except Exception:
            log.exception("retranslate %s seq=%d escaped", job.task_id, job.seq)
        finally:
            self._current = None

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_S)
            cur = self._current
            if cur is None:
                continue
            with contextlib.suppress(Exception):
                self.store.heartbeat(cur[0])

    # ------------------------------------------------------------ top-level task execution

    async def _execute_task(  # noqa: C901, PLR0912 -- task kind router
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        cancel_flag: threading.Event,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._loop_tid = threading.get_ident()
        kind = str(row["kind"])
        if cancel_flag.is_set() or self._status_of(task_id) == "cancelled":
            self._handle_cancel(task_id, row)
            return
        try:
            if kind == "upload_pdf":
                await self._run_pdf(task_id, row, secrets, cancel_flag)
            elif kind in ("docx", "epub"):
                await self._run_doc(task_id, row, secrets, cancel_flag)
            elif kind == "arxiv_html":
                await self._run_html(task_id, row, secrets, cancel_flag)
            elif kind == "share":
                await self._run_tex_or_share(
                    task_id, row, secrets, cancel_flag, is_share_import=True
                )
            else:
                await self._run_tex_or_share(
                    task_id, row, secrets, cancel_flag, is_share_import=False
                )
        except asyncio.CancelledError:
            cancel_flag.set()
            if self._status_of(task_id) in ACTIVE_STATUSES:
                self._finish_terminal(
                    task_id,
                    row,
                    "interrupted",
                    message="worker cancelled",
                    progress=None,
                )
            raise
        except StageError as e:
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": e.code, "message": scrub(str(e), secrets.api_key), "retryable": e.retryable},
                message=scrub(str(e), secrets.api_key),
                emit_error=True,
                stage=e.stage,
                progress=None,
            )
        except AuthError as e:
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": "provider_auth", "message": scrub(str(e), secrets.api_key), "retryable": False},
                message=scrub(str(e), secrets.api_key),
                emit_error=True,
                progress=None,
            )
        except RetryableHTTPError as e:
            code = "provider_rate" if e.status == HTTPStatus.TOO_MANY_REQUESTS else "provider_timeout"
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": code, "message": scrub(str(e), secrets.api_key), "retryable": True},
                message=scrub(str(e), secrets.api_key),
                emit_error=True,
                progress=None,
            )
        except ChatError as e:
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": "provider_error", "message": scrub(str(e), secrets.api_key), "retryable": e.retryable},
                message=scrub(str(e), secrets.api_key),
                emit_error=True,
                progress=None,
            )
        except RouteRejectError as e:
            self._finish_terminal(
                task_id,
                row,
                "partial",
                err={"code": "route_reject", "message": f"route reject: {e}", "retryable": False, "reject_at": "route"},
                message="部分完成",
                progress=None,
            )
        except ShareRejectError as e:
            self._finish_terminal(
                task_id,
                row,
                "partial",
                err={"code": "share_verify", "message": f"share verify: {e}", "retryable": False, "reject_at": "share_verify"},
                message="部分完成",
                progress=None,
            )
        except InjectRejectError as e:
            self._finish_terminal(
                task_id,
                row,
                "partial",
                err={"code": "inject_reject", "message": f"inject reject: {e.reason}", "retryable": False, "reject_at": "inject"},
                message="部分完成",
                progress=None,
            )
        except ExportError as e:
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": "unsupported_format", "message": scrub(str(e), secrets.api_key), "retryable": False},
                message=scrub(str(e), secrets.api_key),
                emit_error=True,
                progress=None,
            )
        except (UnpackError, ValueError, OSError) as e:
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": "parse", "message": scrub(str(e), secrets.api_key), "retryable": False},
                message=scrub(str(e), secrets.api_key),
                emit_error=True,
                progress=None,
            )
        except Exception as e:
            log.exception("task %s crashed", task_id)
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={"code": "internal", "message": scrub(f"{type(e).__name__}: {e}", secrets.api_key), "retryable": True},
                message=f"{type(e).__name__}: {e}",
                emit_error=True,
                progress=None,
            )

    # ------------------------------------------------------------ source fetch + reuse

    def _source_cache(self) -> SourceCache:
        if self._src_cache is None:
            self._src_cache = SourceCache(self.data_dir / "src-cache")
        return self._src_cache

    def _materialize_reuse(
        self, task_id: str, task_root: Path, hit: Mapping[str, Any]
    ) -> int:
        hit_id = str(hit["id"])
        hit_root = self._task_dir(hit_id)
        n = 0
        rev = int(hit.get("published_rev") or 0)
        engine = hit.get("published_engine")
        file_specs: dict[str, dict[str, Any]] = {}
        for kind, f in self.store.files(hit_id).items():
            rel = Path(str(f["path"]))
            src = hit_root / rel
            dst = task_root / rel
            if (
                rel.is_absolute()
                or ".." in rel.parts
                or not dst.resolve().is_relative_to(task_root.resolve())
                or not src.is_file()
            ):
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            size, sha = _file_meta(dst)
            file_specs[kind] = {"path": rel.as_posix(), "bytes": size, "sha256": sha}
            n += 1
        if n > 0:
            self.store.publish_revision(
                task_id, rev, str(engine) if engine else None, file_specs
            )
        return n

    def _try_post_resolve_reuse(  # noqa: PLR0913
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        base_id: str,
        ver: int | None,
        *,
        source: str = "eprint",
    ) -> dict[str, Any] | None:
        if row["kind"] not in ("arxiv", "arxiv_html"):
            return None
        opts = row_json(row, "options_json")
        stored = str(row.get("cache_key") or "")
        if not stored or str(opts.get("prefer") or "reuse") == "fresh":
            return None
        effort = self.reasoning_effort_for(secrets)
        resolved_key = cache_key_for(
            arxiv_id=base_id,
            version=ver,
            model=str(row["model"]),
            target_lang=str(row["target_lang"]),
            api_key=secrets.api_key,
            source=source,
            front_matter=front_matter_of(opts),
            reasoning_effort=effort,
        )
        if resolved_key == stored:
            return None
        hit = self.store.find_reusable(resolved_key)
        if hit is not None:
            return hit
        if self.store.find_active_by_cache_key(resolved_key) is None:
            with contextlib.suppress(sqlite3.IntegrityError):
                self.store.update_fields(task_id, cache_key=resolved_key)
                row["cache_key"] = resolved_key
        return None

    async def _fetch_tex_source(  # noqa: C901, PLR0912, PLR0915 -- arxiv/upload acquisition
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        task_root: Path,
        cancel_flag: threading.Event,
    ) -> bool:
        """Fetch arXiv e-print or unpack uploaded TeX into ``src/``. Returns True if reused."""
        src_dir = task_root / "src"
        if (src_dir / ".fetch-done").is_file():
            return False
        self._emit_stage(task_id, "fetching", "取源", PROGRESS["fetching"][0])
        if row["kind"] in ("arxiv", "share"):
            arxiv_id = str(row["arxiv_id"])

            def _do_arxiv() -> tuple[Any, list[str]]:
                own = self._fetcher is None
                cache = self._source_cache()
                fetcher = self._fetcher or Fetcher(RateLimiter(cache.root / "ratelimit.json"))
                try:
                    res = acquire_source(arxiv_id, fetcher=fetcher, cache=cache)
                    cats: list[str] = []
                    if res.status in (AcquireStatus.OK, AcquireStatus.HIT):
                        with contextlib.suppress(Exception):
                            meta = fetch_metadata(arxiv_id, fetcher=fetcher)
                            if meta is not None:
                                cats = [
                                    c
                                    for c in dict.fromkeys(
                                        [meta.primary_category, *meta.categories]
                                    )
                                    if c
                                ]
                    return res, cats
                finally:
                    if own:
                        fetcher.close()

            res, cats = await asyncio.to_thread(_do_arxiv)
            if cancel_flag.is_set():
                raise asyncio.CancelledError
            if res.status not in (AcquireStatus.OK, AcquireStatus.HIT):
                code = (
                    "no_latex_source"
                    if res.status in (AcquireStatus.PDF_ONLY, AcquireStatus.UNKNOWN_FORMAT)
                    else "arxiv_fetch"
                )
                raise StageError(
                    code,
                    res.detail or res.status.value,
                    retryable=res.status not in _FETCH_NO_RETRY,
                    stage="fetching",
                )
            entry = res.entry
            assert entry is not None  # noqa: S101
            opts = row_json(row, "options_json")
            if cats:
                opts["arxiv_categories"] = cats
            upd: dict[str, Any] = {
                "arxiv_id": f"{entry.arxiv_id}v{entry.resolved_version}",
                "title": str(entry.meta.get("title") or ""),
                "options_json": json.dumps(opts, ensure_ascii=False),
            }
            self.store.update_fields(task_id, **upd)
            row.update(upd)

            hit = self._try_post_resolve_reuse(
                task_id, row, secrets, entry.arxiv_id, entry.resolved_version
            )
            if hit is not None:
                n = await asyncio.to_thread(self._materialize_reuse, task_id, task_root, hit)
                if n > 0:
                    opts["reuse_hit"] = str(hit["id"])
                    reuse_upd: dict[str, Any] = {
                        "options_json": json.dumps(opts, ensure_ascii=False),
                        "progress": 100,
                    }
                    if hit.get("main_tex"):
                        reuse_upd["main_tex"] = str(hit["main_tex"])
                    if hit.get("title") and not row.get("title"):
                        reuse_upd["title"] = str(hit["title"])
                    self.store.update_fields(task_id, **reuse_upd)
                    self._finish_terminal(task_id, row, "done")
                    return True

            if src_dir.exists():
                shutil.rmtree(src_dir)
            await asyncio.to_thread(shutil.copytree, entry.extracted_dir, src_dir)
            if entry.raw_path is not None and entry.raw_path.is_file():
                dst_tar = task_root / "src.tar"
                await asyncio.to_thread(shutil.copyfile, entry.raw_path, dst_tar)
                size, sha = await asyncio.to_thread(_file_meta, dst_tar)
                self.store.put_file(task_id, "src_tar", "src.tar", size=size, sha256=sha)
        else:
            uploads = sorted((task_root / "upload").glob("*"))
            if not uploads:
                code, msg = "internal", "upload payload missing"
                raise StageError(code, msg, stage="fetching")
            blob_path = uploads[0]

            def _do_upload() -> None:
                data = blob_path.read_bytes()
                src_dir.mkdir(parents=True, exist_ok=True)
                kind, s = _classify_upload(data, blob_path.name)
                if kind == "zip":
                    unpack_zip(data, src_dir)
                elif kind in ("tar", "single_gz") and s is not None:
                    unpack_sniffed(s, src_dir, stem_hint=blob_path.name)
                elif kind == "text":
                    (src_dir / _safe_name(blob_path.name)).write_bytes(data)
                else:
                    code = "unsupported_format"
                    msg = f"unrecognized upload format: {blob_path.name}"
                    raise StageError(code, msg, stage="fetching")

            await asyncio.to_thread(_do_upload)
            size, sha = await asyncio.to_thread(_file_meta, blob_path)
            self.store.put_file(
                task_id, "src_tar", f"upload/{blob_path.name}", size=size, sha256=sha
            )

        (src_dir / ".fetch-done").write_text("", encoding="utf-8", newline="")
        self._emit_stage(task_id, "fetching", "取源完成", PROGRESS["fetching"][1])
        return False

    # ------------------------------------------------------------ TeX / Share pipeline

    async def _run_tex_or_share(  # noqa: C901, PLR0912, PLR0915
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        cancel_flag: threading.Event,
        *,
        is_share_import: bool,
    ) -> None:
        task_root = self._task_dir(task_id)
        task_root.mkdir(parents=True, exist_ok=True)
        if await self._fetch_tex_source(task_id, row, secrets, task_root, cancel_flag):
            return

        # Parse stage -> immutable engine-agnostic base/ + stable chunks
        base_dir = task_root / "base"
        opts = row_json(row, "options_json")
        cfg_json = row_json(row, "config_json")
        fm = front_matter_of(opts)

        cb = PipelineCallbacks(
            on_log=lambda ln: self._emit_log(task_id, ln, secrets.api_key),
            on_warning=lambda c, m: self._emit_warning(task_id, c, m, secrets.api_key),
            should_cancel=cancel_flag.is_set,
        )

        main_rel = str(row.get("main_tex") or "")
        if not self.store.has_chunks(task_id):
            self._emit_stage(task_id, "parsing", "解析工程", PROGRESS["parsing"][0])
            if not (base_dir / ".base-done").is_file():
                main_rel, _norm = await asyncio.to_thread(
                    prepare_base,
                    task_root / "src",
                    base_dir,
                    main_override=str(opts.get("main") or ""),
                    callbacks=cb,
                )
                (base_dir / ".base-done").write_text("", encoding="utf-8", newline="")
            parsed = await asyncio.to_thread(
                parse_base, base_dir, main_rel, front_matter=fm, callbacks=cb
            )
            opts["front_matter"] = {k: k in fm for k in ("abstract", "title", "author")}
            self.store.update_fields(
                task_id,
                main_tex=main_rel,
                options_json=json.dumps(opts, ensure_ascii=False),
            )
            row["main_tex"] = main_rel
            row["options_json"] = json.dumps(opts, ensure_ascii=False)
            self.store.insert_chunks(task_id, parsed.chunk_rows)
            scans = parsed.scans
            self._emit_stage(task_id, "parsing", "解析完成", PROGRESS["parsing"][1])
        else:
            parsed = await asyncio.to_thread(
                parse_base, base_dir, main_rel, front_matter=fm, callbacks=cb
            )
            scans = parsed.scans

        # Implicit share cache lookup (for non-share arxiv tasks)
        share_sourced = is_share_import or bool(opts.get("share"))
        share_stats: dict[str, int] | None = None
        if not is_share_import and row["kind"] == "arxiv" and str(opts.get("prefer") or "reuse") != "fresh":
            share_sourced = await asyncio.to_thread(
                self._try_implicit_share_lookup, task_id, task_root, row
            )

        # Translate or reconcile share chunks
        glossary = load_task_glossary(
            base_dir,
            cfg_json,
            opts,
            on_warning=lambda c, m: self._emit_warning(task_id, c, m, secrets.api_key),
        )
        translator: Translator | None = None
        if share_sourced:
            try:
                share_stats = await self._apply_share_reconcile(
                    task_id, task_root, cancel_flag
                )
            except ShareRejectError as e:
                if is_share_import:
                    raise
                self._emit_warning(
                    task_id, "share_apply", f"共享包对账失败，回退自译：{e}", secrets.api_key
                )
                share_sourced = False
                shutil.rmtree(task_root / "share", ignore_errors=True)
                opts = row_json(row, "options_json")
                opts.pop("share", None)
                if str(opts.get("reuse_hit") or "").startswith("share:"):
                    opts.pop("reuse_hit", None)
                raw_opts = json.dumps(opts, ensure_ascii=False)
                row["options_json"] = raw_opts
                self.store.update_fields(task_id, options_json=raw_opts)

        if not share_sourced:
            translator = await self._run_translate_stage(
                task_id, row, secrets, task_root, scans, glossary, cancel_flag
            )

        # Compile stage -> isolated builds/rev-<N>-<eng>/ + zero-retranslation fallback + atomic publish_revision
        self._emit_stage(task_id, "compiling", "编译", PROGRESS["compiling"][0])
        db_rows = self.store.all_chunks(task_id)
        translations = {
            str(r["chunk_id"]): str(r["translation"])
            for r in db_rows
            if delivered_db(str(r["status"]), r["translation"])
            and isinstance(r["translation"], str)
        }
        next_rev = int(row.get("published_rev") or 0) + 1
        policy = RepairPolicy.resolve(opts)
        llm_hook = None
        if not share_sourced and opt_switch(
            opts, "fixloop_llm", lambda: False
        ) and (self._translator_factory is not None or secrets.api_key):
            llm_usage, llm_sink = new_usage_meter()
            llm_tr = resolve_translator(
                data_dir=self.data_dir,
                run_ctx=RunContext(task_id, row, secrets, task_root),
                options=opts,
                translator_factory=self._translator_factory,
                sink=llm_sink,
                retry=False,
            )
            llm_hook = make_llm_hook(translator=llm_tr, model=secrets.model or str(row["model"]))
            _ = llm_usage

        run_cfg = RunConfig(
            work_dir=task_root,
            engine=str(opts.get("engine") or cfg_json.get("engine") or "auto"),
            target_lang=str(row["target_lang"]),
            model=str(row["model"]),
            front_matter=fm,
            compile_timeout=self._compile_timeout,
            concurrency=int(opts.get("concurrency") or cfg_json.get("concurrency") or 10),
            seq_marks=opts.get("seq_marks") if "seq_marks" in opts else None,
            resid_sweep=opts.get("resid_sweep") if "resid_sweep" in opts else None,
            logfix_on=policy.logfix,
            fixloop_on=policy.fixloop,
            glossary=glossary,
            share_sourced=share_sourced,
            compile_en=True,
            engine_factory=self._engine_factory,
            llm_hook=llm_hook,
        )

        fixloop_emitted = False

        def _on_fixloop(cell: dict[str, Any]) -> None:
            nonlocal fixloop_emitted
            fixloop_emitted = True
            self._emit_fixloop(task_id, cell, secrets.api_key)

        publish_cb = PipelineCallbacks(
            on_log=lambda ln: self._emit_log(task_id, ln, secrets.api_key),
            on_warning=lambda c, m: self._emit_warning(task_id, c, m, secrets.api_key),
            on_fixloop=_on_fixloop,
            on_logfix=lambda rep: self._emit_logfix(task_id, rep, secrets.api_key),
            on_publish=lambda rev, eng, arts: self._publish_artifacts_atomic(
                task_id, rev, eng, arts
            ),
            should_cancel=cancel_flag.is_set,
        )

        # Build a clean translator for logfix if needed
        lf_translator = translator
        lf_clients: list[Any] = []
        if lf_translator is None and not share_sourced and policy.logfix:
            with contextlib.suppress(AuthError):
                lf_translator = resolve_translator(
                    data_dir=self.data_dir,
                    run_ctx=RunContext(task_id, row, secrets, task_root),
                    options=opts,
                    translator_factory=self._translator_factory,
                    retry=False,
                )
                lf_clients = translator_clients(lf_translator)

        try:
            result = await compile_and_align_revision(
                base_dir=base_dir,
                work_dir=task_root,
                rev=next_rev,
                main_rel=main_rel,
                scans=scans,
                translations=translations,
                chunk_rows=db_rows,
                config=run_cfg,
                callbacks=publish_cb,
                translator=lf_translator,
                glossary=glossary,
                policy=policy,
            )
        finally:
            if lf_clients:
                await aclose_clients(lf_clients)

        # Persist resolved engine in options_json (re-read row options so share/reuse_hit survive)
        if result.engine:
            opts = row_json(row, "options_json")
            opts["engine_resolved"] = result.engine
            raw_opts = json.dumps(opts, ensure_ascii=False)
            row["options_json"] = raw_opts
            self.store.update_fields(task_id, options_json=raw_opts)

        if result.reject_at is not None:
            self._finish_terminal(
                task_id,
                row,
                "partial",
                err={
                    "code": result.reject_code or "compile",
                    "message": result.reject_reason or f"rejected at {result.reject_at}",
                    "retryable": False,
                    "reject_at": result.reject_at,
                },
                message="部分完成",
                progress=None,
            )
            await self._maybe_share_pack(
            task_id, task_root, secrets, share_sourced=share_sourced
        )
            return

        fl_cell = result.stats.get("fixloop")
        if fl_cell:
            if not fixloop_emitted:
                self.bus.publish(task_id, "fixloop", {"phase": "done", "cell": fl_cell})
            with contextlib.suppress(OSError):
                cases_path = self.data_dir / "fixloop-cases.jsonl"
                cases_path.parent.mkdir(parents=True, exist_ok=True)
                with cases_path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {"corpus": task_id, "cell": fl_cell},
                            ensure_ascii=False,
                        )
                        + "\n"
                    )

        has_zh_pdf = bool(result.artifacts and result.artifacts.zh_pdf is not None)
        failed = self.store.chunk_counts(task_id)["failed"]
        stats_extra: dict[str, Any] = {}
        if share_stats is not None:
            stats_extra["share"] = share_stats
        if fl_cell:
            stats_extra["fixloop"] = fl_cell.get("verdict")

        if result.status == "clean" and failed == 0:
            self._finish_terminal(task_id, row, "done", stats_extra=stats_extra)
        elif result.status != "fail" or has_zh_pdf:
            err: dict[str, Any] = {
                "code": "compile",
                "message": "有 pdf 但判据未全绿或块级失败",
                "retryable": True,
            }
            if share_stats is not None:
                err["share"] = share_stats
            if fl_cell:
                err["fixloop"] = fl_cell
            self._finish_terminal(
                task_id, row, "partial", err=err, stats_extra=stats_extra
            )
        elif share_sourced:
            self._finish_terminal(
                task_id,
                row,
                "partial",
                err={
                    "code": "share_verify",
                    "message": "share zh compile: no pdf",
                    "retryable": False,
                    "reject_at": "share_verify",
                },
                message="部分完成",
                progress=None,
            )
        else:
            fl_ran = bool(fl_cell)
            fault_err: dict[str, Any] = {
                "code": "fixloop_exhausted" if fl_ran else "compile",
                "message": "zh compile: no pdf",
                "retryable": True,
            }
            if fl_ran:
                fault_err["fixloop"] = {
                    **fl_cell,
                    "trace": fl_cell.get("rounds", []),
                }
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err=fault_err,
                message="zh compile: no pdf",
                emit_error=True,
                stage="compiling",
                progress=None,
                stats_extra=stats_extra,
            )

        await self._maybe_share_pack(
            task_id, task_root, secrets, share_sourced=share_sourced
        )

    async def _run_translate_stage(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917 -- translate stage bridge
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        task_root: Path,
        scans: Mapping[str, Any],
        glossary: Any,  # noqa: ANN401
        cancel_flag: threading.Event,
        *,
        extra_ph_frags: Mapping[str, dict[str, str]] | None = None,
    ) -> Translator | None:
        rows = self.store.all_chunks(task_id)
        if not rows:
            self._emit_stage(task_id, "translating", "无可译块", PROGRESS["translating"][1])
            return None
        self._emit_stage(task_id, "translating", "翻译中", PROGRESS["translating"][0])
        opts = row_json(row, "options_json")
        cfg_json = row_json(row, "config_json")
        served_by: dict[str, int] = {}

        def _on_served(label: str) -> None:
            served_by[label] = served_by.get(label, 0) + 1

        translator = resolve_translator(
            data_dir=self.data_dir,
            run_ctx=RunContext(task_id, row, secrets, task_root),
            options=opts,
            translator_factory=self._translator_factory,
            on_warning=lambda c, m: self._emit_warning(task_id, c, m, secrets.api_key),
            on_served=_on_served,
        )
        if isinstance(translator, MockTranslator):
            if not opts.get("mock_run"):
                opts["mock_run"] = 1
                self.store.update_fields(
                    task_id, options_json=json.dumps(opts, ensure_ascii=False)
                )
            self._emit_warning(
                task_id,
                "mock_translator",
                "本任务译文由 MockTranslator 产出——占位译文而非真实翻译",
                secrets.api_key,
            )

        clients = translator_clients(translator)
        usage, usage_sink = new_usage_meter()
        for c in clients:
            c.usage_sink = usage_sink

        frag_of = (
            dict(extra_ph_frags)
            if extra_ph_frags is not None
            else (ph_frag_map_for_scans(scans) if scans else {})
        )
        inputs = [
            ChunkIn(
                chunk_id=str(r["chunk_id"]),
                content=str(r["src_text"]),
                kind=str(r["kind"]),
                ph_fragments=frag_of.get(str(r["chunk_id"])),
            )
            for r in rows
        ]
        seq_map = {str(r["chunk_id"]): int(r["seq"]) for r in rows}
        status_map = {str(r["chunk_id"]): str(r["status"]) for r in rows}
        state = DBStateBridge(
            self.store, task_id, rows=rows, state_dir=task_root / "export-state"
        )
        effort = self.reasoning_effort_for(secrets)
        seg_cache = make_segment_cache(
            self.store,
            base_dir=task_root / "base",
            model=str(row["model"]),
            target_lang=str(row["target_lang"]),
            secrets=secrets,
            cfg=cfg_json,
            options=opts,
            reasoning_effort=effort,
        )
        sse_items: list[dict[str, Any]] = []
        tokens_est = int(row.get("tokens") or 0)
        last_flush = time.monotonic()

        def on_result(r: ChunkResult) -> None:
            nonlocal tokens_est
            item: dict[str, Any] = {
                "seq": seq_map.get(r.chunk_id, -1),
                "status": PIPE_TO_DB.get(r.status, "failed"),
            }
            code = chunk_error_code(r)
            if code is not None:
                item["error_code"] = code
            sse_items.append(item)
            tokens_est += (len(r.source) + len(r.translation)) // 4

        concurrency = max(
            1,
            min(16, int(opts.get("concurrency") or cfg_json.get("concurrency") or 10)),
        )
        memo: dict[str, Any] = {}
        pipe = XlatPipeline(
            translator,
            config=PipelineConfig(
                concurrency=concurrency,
                tgt_lang=tgt_lang_name(str(row["target_lang"])),
                auto_glossary_fn=make_auto_glossary_fn(
                    opts, clients, str(row["model"]), memo, reasoning_effort=effort
                ),
            ),
            glossary=glossary,
            state=state,  # type: ignore[arg-type]
            validator=pair_feedback,
            cache=seg_cache,  # type: ignore[arg-type]
            on_result=on_result,
        )
        seg_cache.prewarm(pipe._seg_key(c) for c in inputs)  # noqa: SLF001

        def _flush_now() -> None:
            counts = flush_chunk_updates(
                self.store, task_id, state, seg_cache, status_map, tokens_est
            )
            if counts is not None or sse_items:
                c = counts or {
                    "done": sum(1 for v in status_map.values() if v != "pending"),
                    "total": len(status_map),
                    "cached": seg_cache.hits,
                    "failed": sum(1 for v in status_map.values() if v in ("fallback_orig", "failed")),
                }
                items_now = list(sse_items)
                sse_items.clear()
                self.bus.publish(
                    task_id,
                    "chunk",
                    {
                        "done": c["done"],
                        "total": c["total"],
                        "cached": c["cached"],
                        "failed": c["failed"],
                        "items": items_now,
                    },
                )

        run_task = asyncio.create_task(pipe.run(inputs))
        try:
            while not run_task.done():
                await asyncio.wait({run_task}, timeout=0.5)
                if cancel_flag.is_set() or self._status_of(task_id) == "cancelled":
                    cancel_flag.set()
                    raise asyncio.CancelledError
                if len(state.buffer) >= _FLUSH_N or time.monotonic() - last_flush >= _FLUSH_MS:
                    _flush_now()
                    last_flush = time.monotonic()
            await run_task
            if glossary is not None:
                with contextlib.suppress(Exception):
                    state.save_maps(term_dict=pipe._doc_glossary)  # noqa: SLF001
        finally:
            if not run_task.done():
                run_task.cancel()
                await asyncio.wait({run_task})
            if usage["calls"] > 0:
                real_tokens = usage["prompt_tokens"] + usage["completion_tokens"]
                if real_tokens > 0:
                    tokens_est = real_tokens
                self.store.record_usage(
                    task_id,
                    model=str(row["model"]),
                    calls=usage["calls"],
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    cached_tokens=usage["cached_tokens"],
                    latency_s=usage["latency_s"],
                )
                self.store.update_fields(task_id, tokens=tokens_est)
            if served_by:
                opts["served_by"] = served_by
                self.store.update_fields(
                    task_id, options_json=json.dumps(opts, ensure_ascii=False)
                )
            with contextlib.suppress(Exception):
                _flush_now()
            await aclose_clients(clients)

        self._emit_stage(task_id, "translating", "翻译完成", PROGRESS["translating"][1])
        counts = self.store.chunk_counts(task_id)
        if counts["failed"]:
            self._emit_warning(
                task_id,
                "chunks_failed",
                f"{counts['failed']} 块回退原文（fallback_orig/failed）",
                secrets.api_key,
            )
        return None  # Clients closed; compile stage resolves fresh if needed

    # ------------------------------------------------------------ share helpers

    def _try_implicit_share_lookup(  # noqa: PLR0911 -- early-exit validation guards
        self, task_id: str, task_root: Path, row: dict[str, Any]
    ) -> bool:
        try:
            manifest = share_pack_manifest_for_row(task_root, row)
            if manifest is None:
                return False
            key = share_key(
                str(manifest["arxiv_id"]),
                str(manifest["version"]),
                str(manifest["model"]),
                str(manifest["prompt_ver"]),
                str(manifest["target_lang"]),
                str(manifest["glossary_hash"]),
                str(manifest["pipeline_ver"]),
                front_matter=str(manifest.get("front_matter") or ""),
            )
        except ShareError:
            return False
        out_dir = share_dir(self.data_dir)
        try:
            hit = index_lookup(out_dir / "index.jsonl", key)
        except (OSError, UnicodeDecodeError):
            return False
        if hit is None:
            return False
        name = str(hit.get("url") or "")
        if "/" in name or "\\" in name or "\x00" in name or name in ("", ".", ".."):
            return False
        bundle = out_dir / name
        if not bundle.is_file():
            return False
        dest = task_root / "share"
        try:
            mf = unpack_share(bundle, dest)
        except (ShareError, OSError):
            shutil.rmtree(dest, ignore_errors=True)
            return False
        opts = row_json(row, "options_json")
        opts["share"] = {
            "share_key": mf.share_key,
            "contributor": mf.contributor,
            "created_at": mf.created_at,
            "key_parts": dict(mf.key_parts),
        }
        opts["reuse_hit"] = f"share:{mf.share_key}"
        raw_opts = json.dumps(opts, ensure_ascii=False)
        row["options_json"] = raw_opts
        self._on_loop(
            self.store.update_fields,
            task_id,
            options_json=raw_opts,
        )
        return True

    async def _apply_share_reconcile(
        self, task_id: str, task_root: Path, cancel_flag: threading.Event
    ) -> dict[str, int]:
        self._emit_stage(task_id, "translating", "共享译文对账", PROGRESS["translating"][0])
        rows = self.store.all_chunks(task_id)
        updates, stats = await asyncio.to_thread(
            reconcile_share_chunks,
            task_root / "share" / "dual.json",
            rows,
            should_cancel=cancel_flag.is_set,
        )
        counts = {
            "total": stats["total"],
            "done": stats["total"],
            "cached": 0,
            "failed": stats["dropped"] + stats["missed"],
            "tokens": 0,
            "progress": PROGRESS["translating"][1],
        }
        self.store.flush_chunk_batch(task_id, updates, [], counts)
        self._emit_stage(task_id, "translating", "对账完成", PROGRESS["translating"][1])
        return stats

    async def _maybe_share_pack(  # noqa: PLR0911 -- early-exit guards
        self,
        task_id: str,
        task_root: Path,
        secrets: Secrets,
        *,
        share_sourced: bool,
    ) -> None:
        row = self.store.get(task_id)
        if row is None or share_sourced:
            return
        opts = row_json(row, "options_json")
        if opts.get("reuse_hit"):
            return
        opt_v = opts.get("share_pack")
        if opt_v is None:
            return
        if isinstance(opt_v, bool):
            if not opt_v:
                return
        elif str(opt_v).strip().lower() in OPTION_FALSE_WORDS:
            return
        if str(row["status"]) not in ("done", "partial", "fault"):
            return
        try:
            manifest = await asyncio.to_thread(share_pack_manifest_for_row, task_root, row)
            if manifest is None:
                return
            art_paths = share_artifact_paths(self.store, task_id, task_root)
            out_dir = share_dir(self.data_dir)
            bundle, _mf = await asyncio.to_thread(
                share_pack_publish,
                task_root,
                manifest,
                out_dir,
                artifact_paths=art_paths or None,
            )
            self._emit_log(
                task_id, f"share pack: {bundle.name} -> {out_dir}", secrets.api_key, force=True
            )
        except Exception as e:  # noqa: BLE001
            self._emit_warning(
                task_id,
                "share_pack",
                f"共享打包失败（任务不受影响）: {e}",
                secrets.api_key,
                force=True,
            )

    # ------------------------------------------------------------ HTML / DOCX / EPUB / PDF pipelines

    async def _run_html(
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        cancel_flag: threading.Event,
    ) -> None:
        task_root = self._task_dir(task_id)
        src_dir = task_root / "src"
        src_dir.mkdir(parents=True, exist_ok=True)
        if not (src_dir / ".fetch-done").is_file():
            self._emit_stage(task_id, "fetching", "取源", PROGRESS["fetching"][0])

            def _do_html_fetch() -> Any:  # noqa: ANN401
                own = self._fetcher is None
                cache = self._source_cache()
                fetcher = self._fetcher or Fetcher(RateLimiter(cache.root / "ratelimit.json"))
                try:
                    return fetch_arxiv_html_doc(str(row["arxiv_id"]), fetcher=fetcher)
                finally:
                    if own:
                        fetcher.close()

            fetched = await asyncio.to_thread(_do_html_fetch)
            upd = {
                "arxiv_id": (
                    f"{fetched.base_id}v{fetched.version}"
                    if fetched.version
                    else fetched.base_id
                ),
                "title": fetched.doc.title,
            }
            self.store.update_fields(task_id, **upd)
            row.update(upd)
            hit = self._try_post_resolve_reuse(
                task_id, row, secrets, fetched.base_id, fetched.version, source="html"
            )
            if hit is not None:
                n = await asyncio.to_thread(self._materialize_reuse, task_id, task_root, hit)
                if n > 0:
                    self._finish_terminal(task_id, row, "done")
                    return
            src_html = src_dir / "index.html"
            src_html.write_text(fetched.html, encoding="utf-8", newline="")
            size, sha = _file_meta(src_html)
            self.store.put_file(task_id, "src_html", "src/index.html", size=size, sha256=sha)
            (src_dir / ".fetch-done").write_text("", encoding="utf-8", newline="")
            self._emit_stage(task_id, "fetching", "取源完成", PROGRESS["fetching"][1])
            html_doc = fetched.doc
        else:
            from texlate.arxiv.html import parse_arxiv_html  # noqa: PLC0415

            html_doc = parse_arxiv_html(
                (src_dir / "index.html").read_text(encoding="utf-8"),
                arxiv_id=str(row["arxiv_id"]),
            )

        if not self.store.has_chunks(task_id):
            self._emit_stage(task_id, "parsing", "解析工程", PROGRESS["parsing"][0])
            self.store.insert_chunks(task_id, html_chunk_rows(html_doc))
            self._emit_stage(task_id, "parsing", "解析完成", PROGRESS["parsing"][1])

        await self._run_translate_stage(
            task_id,
            row,
            secrets,
            task_root,
            {},
            None,
            cancel_flag,
            extra_ph_frags=html_ph_frag_map(html_doc),
        )

        self._emit_stage(task_id, "compiling", "生成阅读页", PROGRESS["compiling"][0])
        rev = int(row.get("published_rev") or 0) + 1
        build_dir = task_root / "builds" / f"rev-{rev}-html"
        emitted = await asyncio.to_thread(
            emit_html_artifacts,
            src_dir / "index.html",
            build_dir,
            self.store.all_chunks(task_id),
            arxiv_id=str(row["arxiv_id"]),
            n_blocks=len(html_doc.blocks),
            should_cancel=cancel_flag.is_set,
        )
        arts = BuildArtifacts(rev=rev, engine="html", build_dir=build_dir, files=emitted)
        self._publish_artifacts_atomic(task_id, rev, "html", arts)
        failed = self.store.chunk_counts(task_id)["failed"]
        if failed == 0:
            self._finish_terminal(task_id, row, "done")
        else:
            self._finish_terminal(
                task_id,
                row,
                "partial",
                err={
                    "code": "translate",
                    "message": "有块级失败，译文 HTML 部分生成",
                    "retryable": True,
                },
            )

    async def _run_doc(  # noqa: C901, PLR0915 -- full doc export lifecycle
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        cancel_flag: threading.Event,
    ) -> None:
        task_root = self._task_dir(task_id)
        uploads = sorted((task_root / "upload").glob("*"))
        if not uploads:
            code, msg = "internal", "upload payload missing"
            raise StageError(code, msg, stage="translating")
        src = uploads[0]
        size, sha = await asyncio.to_thread(_file_meta, src)
        self.store.put_file(task_id, "src_tar", f"upload/{src.name}", size=size, sha256=sha)
        self._emit_stage(task_id, "translating", "文档插译", PROGRESS["translating"][0])

        ext = src.suffix.lower()
        if ext not in (".docx", ".epub"):
            ext = f".{row['kind']}"
        dst = task_root / f"{src.stem}_bilingual{ext}"
        opts = row_json(row, "options_json")
        cfg_json = row_json(row, "config_json")

        usage, usage_sink = new_usage_meter()
        warn_cb = lambda c, m: self._emit_warning(task_id, c, m, secrets.api_key)  # noqa: E731
        translator = resolve_translator(
            data_dir=self.data_dir,
            run_ctx=RunContext(task_id, row, secrets, task_root),
            options=opts,
            translator_factory=self._translator_factory,
            sink=usage_sink,
            on_warning=warn_cb,
        )
        if self._translator_factory is None and isinstance(translator, MockTranslator):
            self._emit_warning(
                task_id,
                "mock_translator",
                "使用 MockTranslator（显式 mock 模式）",
                secrets.api_key,
            )
        clients = translator_clients(translator)
        for c in clients:
            c.usage_sink = usage_sink

        done_cnt = 0
        failed_cnt = 0
        tokens_est = 0

        def on_result(r: ChunkResult) -> None:
            nonlocal done_cnt, failed_cnt, tokens_est
            done_cnt += 1
            if r.status in ("skipped", "fault"):
                failed_cnt += 1
            tokens_est += (len(r.source) + len(r.translation)) // 4
            lo, hi = PROGRESS["translating"]
            self.store.update_fields(
                task_id,
                done_chunks=done_cnt,
                failed_chunks=failed_cnt,
                tokens=tokens_est,
                progress=min(hi - 1, lo + done_cnt),
            )
            self.bus.publish(
                task_id,
                "chunk",
                {
                    "done": done_cnt,
                    "total": 0,
                    "cached": 0,
                    "failed": failed_cnt,
                    "items": [
                        {
                            "seq": done_cnt,
                            "status": PIPE_TO_DB.get(r.status, "failed"),
                        }
                    ],
                },
            )

        glossary = load_task_glossary(task_root / "base", cfg_json, opts)
        cb = PipelineCallbacks(
            on_warning=lambda c, m: self._emit_warning(task_id, c, m, secrets.api_key),
            on_chunk_result=on_result,
            should_cancel=cancel_flag.is_set,
        )
        try:
            doc_res = await run_doc_pipeline(
                src,
                dst,
                translator,
                target_lang=str(row["target_lang"]),
                model=secrets.model or str(row["model"]),
                state_dir=task_root / "export-state",
                glossary=glossary,
                on_result=on_result,
                callbacks=cb,
            )
        finally:
            if usage["calls"] > 0:
                real_tok = usage["prompt_tokens"] + usage["completion_tokens"]
                if real_tok > 0:
                    tokens_est = real_tok
                self.store.record_usage(
                    task_id,
                    model=str(row["model"]),
                    calls=usage["calls"],
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    cached_tokens=usage["cached_tokens"],
                    latency_s=usage["latency_s"],
                )
            aclose = getattr(translator, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()
            if clients:
                await aclose_clients(clients)

        d_size, d_sha = await asyncio.to_thread(_file_meta, dst)
        self.store.put_file(task_id, f"zh_{row['kind']}", dst.name, size=d_size, sha256=d_sha)
        report = doc_res.report
        n_bad = report.skipped + report.fault
        self.store.update_fields(
            task_id,
            total_chunks=report.units,
            done_chunks=report.translated + report.unchanged,
            failed_chunks=n_bad,
            tokens=tokens_est,
        )
        err = (
            {
                "code": doc_res.error_code or "validate",
                "message": doc_res.error_message,
                "retryable": doc_res.retryable,
            }
            if doc_res.status == "partial"
            else None
        )
        self._finish_terminal(task_id, row, doc_res.status, err=err)

    async def _run_pdf(  # noqa: C901, PLR0915 -- full babeldoc lifecycle
        self,
        task_id: str,
        row: dict[str, Any],
        secrets: Secrets,
        cancel_flag: threading.Event,
    ) -> None:
        task_root = self._task_dir(task_id)
        self._emit_stage(task_id, "compiling", "BabelDOC 双语转换", 30)
        uploads = sorted((task_root / "upload").glob("*"))
        if not uploads:
            code, msg = "internal", "upload payload missing"
            raise StageError(code, msg, stage="compiling")
        src = uploads[0]
        binary = self._babeldoc or find_tool("babeldoc")
        if binary is None:
            code = "internal"
            msg = "babeldoc 未安装（pipx/uv tool install babeldoc）"
            raise StageError(
                code,
                msg,
                retryable=False,
                stage="compiling",
            )
        rev = int(row.get("published_rev") or 0) + 1
        build_dir = task_root / "builds" / f"rev-{rev}-babeldoc"
        build_dir.mkdir(parents=True, exist_ok=True)
        en_pdf = build_dir / "en.pdf"
        shutil.copyfile(src, en_pdf)
        outdir = task_root / "babeldoc-out"
        workdir = task_root / "babeldoc-work"
        for d in (outdir, workdir):
            if d.exists():
                shutil.rmtree(d)

        opts = row_json(row, "options_json")
        cfg_json = row_json(row, "config_json")
        glossary = load_task_glossary(task_root / "base", cfg_json, opts)
        glossary_csv = (
            write_glossary_csv(workdir / "glossary.csv", list(glossary.as_dict().items()))
            if glossary is not None
            else None
        )
        job = BabeldocJob(
            src=src,
            outdir=outdir,
            workdir=workdir,
            model=secrets.model or str(row["model"]),
            base_url=secrets.base_url or str(cfg_json.get("base_url") or ""),
            api_key=secrets.api_key,
            lang_out=lang_out_for(str(row["target_lang"])),
            qps=max(1, min(50, int(opts.get("qps") or 4))),
            pages=str(opts.get("pages") or "") or None,
            dual=bool(opts.get("dual", True)),
            alternating=bool(opts.get("alternating", True)),
            send_temperature=bool(opts.get("send_temperature", False)),
            custom_system_prompt=str(opts.get("custom_system_prompt") or "") or None,
            glossary_csv=glossary_csv,
            timeout=babeldoc_default_timeout(),
        )
        last_stage = ""

        def _on_pdf_progress(pct: int, stage: str) -> None:
            nonlocal last_stage
            if stage and stage != last_stage:
                last_stage = stage
                self._emit_log(task_id, f"babeldoc stage: {stage}", secrets.api_key)
            self._emit_progress(task_id, 30 + min(65, round(65 * pct / 100)))

        run = await run_babeldoc(
            job,
            binary=binary,
            on_progress=_on_pdf_progress,
            on_log=lambda ln: self._emit_log(task_id, f"babeldoc: {ln}", secrets.api_key),
            should_cancel=cancel_flag.is_set,
        )
        tokens = int(run.stats.get("total_tokens") or 0)
        self.store.update_fields(task_id, tokens=tokens)
        if tokens:
            self.store.record_usage(
                task_id,
                model=str(row["model"]),
                calls=0,
                prompt_tokens=int(run.stats.get("prompt_tokens") or 0),
                completion_tokens=int(run.stats.get("completion_tokens") or 0),
                cached_tokens=int(run.stats.get("cache_hit_prompt_tokens") or 0),
                latency_s=float(run.seconds),
            )
        files_map: dict[str, Path] = {"en_pdf": en_pdf}
        zh_pdf: Path | None = None
        if (mono := run.outputs.get("mono")) is not None:
            zh_pdf = build_dir / "zh.pdf"
            shutil.copyfile(mono, zh_pdf)
            files_map["zh_pdf"] = zh_pdf
        if (dual_out := run.outputs.get("dual")) is not None:
            dual_pdf = build_dir / "dual.pdf"
            shutil.copyfile(dual_out, dual_pdf)
            files_map["dual_pdf"] = dual_pdf

        if run.status == "failed":
            self._finish_terminal(
                task_id,
                row,
                "fault",
                err={
                    "code": run.error_code or "compile",
                    "message": scrub(run.error or "babeldoc 失败", secrets.api_key),
                    "retryable": run.retryable,
                    "babeldoc": scrub_deep(run.stats, secrets.api_key),
                },
                message=scrub(run.error or "babeldoc 失败", secrets.api_key),
                emit_error=True,
                stage="compiling",
                progress=None,
            )
            return

        dual_path, _ = await asyncio.to_thread(
            build_dual_and_seqpos,
            build_dir,
            en_pdf=en_pdf,
            zh_pdf=zh_pdf,
            chunk_rows=[],
            scans={},
            zh_dir=build_dir,
            callbacks=PipelineCallbacks(),
        )
        files_map["dual_json"] = dual_path
        arts = BuildArtifacts(rev=rev, engine="babeldoc", build_dir=build_dir, files=files_map)
        self._publish_artifacts_atomic(task_id, rev, "babeldoc", arts)
        status = "done" if run.status == "ok" else "partial"
        err = (
            {
                "code": "degraded",
                "message": scrub(run.error, secrets.api_key),
                "retryable": True,
            }
            if status == "partial"
            else None
        )
        self._finish_terminal(
            task_id,
            row,
            status,
            err=err,
            stats_extra={"babeldoc": scrub_deep(run.stats, secrets.api_key)},
        )

    # ------------------------------------------------------------ single-chunk retranslate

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
        task_root = self._task_dir(task_id)
        base_dir = task_root / "base"
        main_rel = str(row.get("main_tex") or "")
        opts = row_json(row, "options_json")
        cfg_json = row_json(row, "config_json")
        pub_rev = int(row.get("published_rev") or 0)
        engine_name = str(
            row.get("published_engine") or opts.get("engine_resolved") or "hjfy-pdflatex"
        )
        files = self.store.files(task_id)
        prior_had_zh_pdf = "zh_pdf" in files
        prior_build_dir: Path | None = None
        if "dual_json" in files:
            prior_build_dir = (task_root / str(files["dual_json"]["path"])).parent

        usage, usage_sink = new_usage_meter()
        try:
            translator = resolve_translator(
                data_dir=self.data_dir,
                run_ctx=RunContext(task_id, row, secrets, task_root),
                options=opts,
                translator_factory=self._translator_factory,
                retry=False,
            )
        except AuthError as e:
            self._emit_log(
                task_id, f"retranslate skipped（无 BYOK）: {e}", secrets.api_key, force=True
            )
            return

        clients = translator_clients(translator)
        for c in clients:
            c.usage_sink = usage_sink

        db_rows = self.store.all_chunks(task_id)
        translations = {
            str(r["chunk_id"]): str(r["translation"])
            for r in db_rows
            if delivered_db(str(r["status"]), r["translation"])
            and isinstance(r["translation"], str)
        }
        glossary = load_task_glossary(base_dir, cfg_json, opts)
        run_cfg = RunConfig(
            work_dir=task_root,
            engine=engine_name,
            target_lang=str(row["target_lang"]),
            model=str(row["model"]),
            front_matter=front_matter_of(opts),
            compile_timeout=self._compile_timeout,
            seq_marks=opts.get("seq_marks") if "seq_marks" in opts else None,
            engine_factory=self._engine_factory,
        )
        cb = PipelineCallbacks(
            on_log=lambda ln: self._emit_log(task_id, ln, secrets.api_key, force=True),
            on_warning=lambda c, m: self._emit_warning(
                task_id, c, m, secrets.api_key, force=True
            ),
            on_publish=lambda rev, eng, arts: self._publish_artifacts_atomic(
                task_id, rev, eng, arts, force=True
            ),
            should_cancel=cancel_flag.is_set,
        )

        try:
            res = await retranslate_chunk(
                work_dir=task_root,
                base_dir=base_dir,
                main_rel=main_rel,
                target_seq=seq,
                chunk_rows=db_rows,
                translations=translations,
                published_rev=pub_rev,
                engine_name=engine_name,
                translator=translator,
                config=run_cfg,
                prior_build_dir=prior_build_dir,
                prior_had_zh_pdf=prior_had_zh_pdf,
                glossary=glossary,
                callbacks=cb,
            )
        finally:
            if usage["calls"] > 0:
                self.store.record_usage(
                    task_id,
                    model=str(row["model"]),
                    calls=usage["calls"],
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    cached_tokens=usage["cached_tokens"],
                    latency_s=usage["latency_s"],
                )
            await aclose_clients(clients)

        if res.ok and res.published and res.translation is not None:
            upd_fields: dict[str, Any] = {
                "status": "ok",
                "translation": res.translation,
                "error_code": None,
            }
            if res.chunk_result and res.chunk_result.warnings:
                upd_fields["warnings"] = json.dumps(
                    res.chunk_result.warnings, ensure_ascii=False
                )
            counts = self.store.update_chunk_and_recount(
                task_id,
                res.chunk_id,
                upd_fields,
                cached=int(row.get("cached_chunks") or 0),
                tokens=int(row.get("tokens") or 0),
                progress=int(row.get("progress") or 100),
            )
            self.bus.publish(
                task_id,
                "chunk",
                {
                    "done": counts["done"],
                    "total": counts["total"],
                    "cached": int(row.get("cached_chunks") or 0),
                    "failed": counts["failed"],
                    "items": [{"seq": seq, "status": "ok"}],
                },
            )
        elif res.chunk_id and res.error_code:
            self.store.update_chunk_and_recount(
                task_id,
                res.chunk_id,
                {"error_code": res.error_code},
                cached=int(row.get("cached_chunks") or 0),
                tokens=int(row.get("tokens") or 0),
                progress=int(row.get("progress") or 100),
            )
        self._emit_log(task_id, f"retranslate: {res.message}", secrets.api_key, force=True)
        self.store.heartbeat(task_id)


__all__ = [
    "COMPILE_TIMEOUT",
    "KIND_URL",
    "PROGRESS",
    "URL_KIND",
    "RunContext",
    "Secrets",
    "TaskRunner",
    "artifact_urls",
    "env_timeout",
    "share_artifact_paths",
    "share_pack_manifest_for_row",
]
