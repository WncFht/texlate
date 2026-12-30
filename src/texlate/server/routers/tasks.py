"""任务生命周期路由：建任务、快照/SSE、分块分页、列表、cancel/retry/delete 与单块重译。"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from contextlib import suppress
from http import HTTPStatus
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Body, FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, TypeAdapter
from sse_starlette.sse import EventSourceResponse

from texlate.arxiv.fetch import ARXIV_HOST, DEFAULT_UA, _parse_head, _src_url
from texlate.arxiv.id import normalize_arxiv_id, valid_id
from texlate.pipeline.config import zh_slot
from texlate.pipeline.share import task_cache_key
from texlate.server.common import confine_task_path, slim_terminal_tasks
from texlate.server.events import sse_frame
from texlate.server.http import (
    _accepted,
    _api_error,
    _clean_task_options,
    _json_error,
    _options_json_checked,
)
from texlate.server.runner import artifact_urls
from texlate.server.schemas.tasks import (
    AcceptedResponse,
    ArxivVersionsResponse,
    RetranslateChunkResponse,
    RetryRequest,
    SlimReport,
    TaskCancelResponse,
    TaskChunksPage,
    TaskDeleteResponse,
    TaskListResponse,
    TaskSnapshot,
    TranslateRequest,
)
from texlate.server.store import (
    ACTIVE_STATUSES,
    CHUNKS_PAGE_MAX,
    RETRYABLE_FROM,
    TERMINAL_STATUSES,
    StoreError,
    TransitionError,
    row_json,
)
from texlate.server.ttlcache import LoopClientPool, _TtlCache

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import httpx

    from texlate.arxiv.fetch import HeadInfo
    from texlate.server.routers.deps import AppDeps

_ALL_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES
#: 列表页截断错误消息，避免轮询重复拉取完整编译日志
_LIST_ERROR_MESSAGE_MAX = 300
_ARXIV_VERSION_MAX = 999
log = logging.getLogger(__name__)
_TRANSLATE_BODY_DEFAULT = Body(default_factory=TranslateRequest)
_RETRY_BODY_DEFAULT = Body(default_factory=RetryRequest)
_versions_cache = _TtlCache[dict[str, Any]](ttl=1800, max_entries=256)


def _new_arxiv_client() -> httpx.AsyncClient:
    """本环懒建 arXiv 只读 HEAD 客户端。"""
    import httpx  # noqa: PLC0415 -- 重依赖惰性加载

    return httpx.AsyncClient(
        timeout=httpx.Timeout(10.0),
        follow_redirects=True,
        headers={"User-Agent": DEFAULT_UA, "Accept": "*/*"},
    )


_arxiv_clients = LoopClientPool(_new_arxiv_client, label="arxiv_versions")


def _arxiv_client() -> httpx.AsyncClient:
    """取当前事件循环的共享 arXiv 客户端。"""
    return _arxiv_clients.get()


async def aclose_clients() -> None:
    """尽力关闭全部事件循环桶内的 arXiv HEAD 客户端。"""
    await _arxiv_clients.aclose_all()


async def _head_arxiv_src(base: str) -> HeadInfo:
    """轻量 ``HEAD /src/{base}``（解析最新版本号；404/上游异常转标准 API 错误）。"""
    import httpx  # noqa: PLC0415 -- 重依赖惰性加载

    url = _src_url(ARXIV_HOST, base, None)
    try:
        resp = await _arxiv_client().head(url)
    except httpx.HTTPError as e:
        log.warning("arxiv HEAD %s failed: %s", base, e)
        raise _api_error(502, "arxiv upstream error", "arxiv_upstream") from e
    if resp.status_code == HTTPStatus.NOT_FOUND:
        raise _api_error(404, f"arxiv paper not found: {base}", "arxiv_not_found")
    if resp.status_code != HTTPStatus.OK:
        raise _api_error(502, f"arxiv upstream: {resp.status_code}", "arxiv_upstream")
    return _parse_head(resp, str(resp.url), None)


_RETRANSLATE_CURSOR = "X-Texlate-Retranslate-Cursor"
_RetranslateCursor = Annotated[
    str, Field(pattern=r"^[0-9]{1,19}:[0-9]{1,19}:[0-9]{1,18}$")
]
_CURSOR_HEADERS = {
    _RETRANSLATE_CURSOR: {
        "description": "POST 返回入队前游标。定点 GET 仅在该段成功发布后回传同一游标。",
        "schema": TypeAdapter(_RetranslateCursor).json_schema(),
    }
}


def _missing_revision(deps: AppDeps, row: dict[str, Any]) -> bool:
    """只有 TeX 已交付稿需要修订证据。无产物的失败任务仍可重跑。"""
    if row["kind"] not in {"arxiv", "upload_tex", "share"}:
        return False
    rec = deps.store.files.file_record(row["id"], "dual_json")
    if not rec:
        return bool(row["published_rev"])
    dual = confine_task_path(deps.task_dir(row["id"]), rec["path"])
    return (
        not row["published_rev"]
        or rec["rev"] != row["published_rev"]
        or dual is None
        or not (dual.parent / "revision.json").is_file()
    )


def _archive_conflict() -> Response:
    return _json_error(
        409,
        "缺少可验证的译稿修订记录。原文件仍可阅读，请新建翻译任务以保留旧版。",
        "revision_unavailable",
    )


async def _wipe_retry_artifacts(deps: AppDeps, task_id: str) -> None:
    """仅未发布任务切主或模拟重试时清理分块、``base/``、``builds/`` 及派生文件记录。"""
    deps.store.chunks.delete_chunks(task_id)
    task_root = deps.task_dir(task_id)
    recs = [
        (kind, rec)
        for kind, rec in deps.store.files.list_files(task_id).items()
        if kind != "src_tar"
    ]

    def _wipe() -> None:
        for d in ("base", "builds"):
            shutil.rmtree(task_root / d, ignore_errors=True)
        for _kind, rec in recs:
            stale = confine_task_path(task_root, str(rec["path"]), must_exist=False)
            if stale is not None:
                with suppress(OSError):
                    stale.unlink(missing_ok=True)

    await asyncio.to_thread(_wipe)
    for kind, _rec in recs:
        deps.store.files.delete_file(task_id, kind)


def _merge_retry_options(
    opts: dict[str, Any],
    payload: RetryRequest,
    *,
    mock_done: bool,
    row: dict[str, Any],
) -> tuple[str, str]:
    """合并 retry 增量选项并校验序列化上限，返回 ``(options_json, main_req)``。"""
    opts.pop("rebuild_only", None)
    body_opts = payload.options.model_dump(exclude_unset=True)
    if "channel_id" in body_opts:
        raise _api_error(400, "变更渠道请新建任务", "invalid_request")
    if body_opts:
        # 合并路径不注入默认值，保留存量任务原有 source 等选项
        opts.update(_clean_task_options(body_opts, inject_defaults=False))
    if mock_done:
        opts["prefer"] = "fresh"
        opts["no_seg_cache"] = 1
    if payload.main:
        opts["main"] = payload.main
    published_main = row.get("main_tex")
    if (
        row["published_rev"]
        and row["kind"] in {"arxiv", "upload_tex", "share"}
        and published_main
        and not mock_done
        and payload.options.model_fields_set == {"engine"}
        and payload.options.engine
        and (not payload.main or payload.main == published_main)
    ):
        # 上次切主文件失败时 options.main 指向未发布的稿件。
        if row.get("published_options_json"):
            opts = row_json(row, "published_options_json")
        opts.update(
            main=published_main, engine=payload.options.engine, rebuild_only=True
        )
    return _options_json_checked(opts), str(opts.get("main") or "")


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901, PLR0915 -- 端点面平铺
    """挂载任务域端点（含 retranslate）。"""

    @app.get(
        "/api/arxiv/{arxiv_id:path}/versions",
        response_model=ArxivVersionsResponse,
    )
    async def arxiv_versions(arxiv_id: str) -> Response:
        """轻量只读探测 arXiv 论文版本列表（``v1..vN`` 升序，按 base ID 缓存 30 分钟）。"""
        base, _ver = normalize_arxiv_id(arxiv_id)
        if not valid_id(base):
            return _json_error(
                400, f"invalid arxiv id: {arxiv_id!r}", "invalid_arxiv_id"
            )
        cached = _versions_cache.get(base)
        if cached is not None:
            return JSONResponse(cached)
        head = await _head_arxiv_src(base)
        latest = (
            head.resolved_version
            if head.resolved_version is not None
            and 1 <= head.resolved_version <= _ARXIV_VERSION_MAX
            else None
        )
        body: dict[str, Any] = {
            "arxiv_id": base,
            "latest": latest,
            "versions": [f"v{i}" for i in range(1, latest + 1)] if latest else [],
        }
        if latest is not None:
            _versions_cache.put(base, body)
        return JSONResponse(body)

    @app.post(
        "/api/arxiv/{arxiv_id:path}/translate",
        response_model=AcceptedResponse,
        response_model_exclude_none=True,
    )
    async def arxiv_translate(
        request: Request,
        arxiv_id: str,
        payload: Annotated[TranslateRequest, _TRANSLATE_BODY_DEFAULT],
    ) -> Response:
        """建 arxiv 任务：202 + cache_key dedup/reuse。"""
        base, ver = normalize_arxiv_id(arxiv_id)
        if not valid_id(base):
            return _json_error(
                400, f"invalid arxiv id: {arxiv_id!r}", "invalid_arxiv_id"
            )
        options = payload.options.model_dump(exclude_unset=True)
        if payload.glossary:
            # 需在序列化上限校验前写入顶层 glossary
            options["glossary"] = payload.glossary
        options = _clean_task_options(options)
        model, target_lang = deps.resolve_model_lang(
            request,
            payload.model or "",
            payload.target_lang or "",
            options,
        )
        prefer = str(options.get("prefer") or "reuse")
        if prefer not in ("reuse", "fresh"):
            return _json_error(400, "options.prefer ∈ reuse|fresh", "invalid_request")
        source = str(options.get("source") or "eprint")
        kind = "arxiv_html" if source == "html" else "arxiv"
        effort = deps.reasoning_effort_for(request, model)
        if effort:
            # 持久化到 options_json，供 cache_key 重算与 retry 同源复用
            options["reasoning_effort"] = effort
        auth = deps.auth(request)
        cache_key = task_cache_key(
            arxiv_id=base,
            version=ver,
            model=model,
            target_lang=target_lang,
            api_key=auth.api_key,
            source=source,
            reasoning_effort=effort,
            options=options,
            config={
                **auth.settings,
                "base_url": auth.base_url,
                "dialect": auth.dialect,
            },
        )
        row, status, extra = deps.create_and_enqueue(
            request,
            kind=kind,
            arxiv_id=f"{base}v{ver}" if ver else base,
            source_name=arxiv_id,
            title="",
            model=model,
            target_lang=target_lang,
            options=options,
            prefer=prefer,
            cache_key=cache_key,
        )
        return _accepted(row, status, extra)

    @app.get(
        "/api/task/{task_id}",
        response_model=TaskSnapshot,
        response_model_exclude_none=True,
    )
    async def task_get(request: Request, task_id: str) -> Response:
        """快照 or SSE 流（Accept: text/event-stream；Last-Event-ID 重放）。"""
        deps.get_task(request, task_id)
        accept = request.headers.get("accept", "")
        # RFC 9110：媒体类型大小写不敏感——TEXT/EVENT-STREAM 也应进 SSE
        if "text/event-stream" not in accept.lower():
            return JSONResponse(deps.snapshot(task_id))
        raw_after = (
            request.headers.get("last-event-id")
            or request.query_params.get("after")
            or "0"
        )
        try:
            last_id = int(raw_after)
        except ValueError:
            last_id = 0
        # 钳位至 SQLite int64 范围，防 events_since 抛 OverflowError 断流
        last_id = max(-(2**63), min(last_id, 2**63 - 1))

        async def gen() -> AsyncIterator[dict[str, Any]]:
            snap = deps.snapshot(task_id)
            yield sse_frame({"seq": 0, "type": "snapshot", "data": snap})
            if snap["status"] in TERMINAL_STATUSES and last_id <= 0:
                return
            async for ev in deps.bus.stream(task_id, last_event_id=last_id):
                yield sse_frame(ev)

        return EventSourceResponse(gen(), ping=15)

    @app.get(
        "/api/task/{task_id}/chunks",
        response_model=TaskChunksPage,
        responses={200: {"headers": _CURSOR_HEADERS}},
    )
    async def task_chunks(  # noqa: PLR0913, PLR0917 -- FastAPI 查询参数与可选游标
        request: Request,
        task_id: str,
        offset: Annotated[int, Query(ge=0)] = 0,
        # 与 store 钳位同值，避免传参超限却静默丢尾页
        limit: Annotated[int, Query(ge=1, le=CHUNKS_PAGE_MAX)] = 200,
        seqs: str = "",
        cursor: Annotated[
            _RetranslateCursor | None, Header(alias=_RETRANSLATE_CURSOR)
        ] = None,
    ) -> Response:
        """分块分页与单段重译结果查询。

        返回 ``{chunks: [{seq, kind, status, en, zh}], total}``——pending
        块 ``zh`` 为空串；``total`` 是全集大小供前端翻页/进度条。
        ``?seqs=1,2,3`` 定点模式：只回命中 seq 的行（个数 ≤CHUNKS_PAGE_MAX，
        非整数/超限 400），total 语义不变。
        """
        task = deps.get_task(request, task_id)
        if seqs:
            try:
                wanted = {int(s) for s in seqs.split(",") if s.strip()}
            except ValueError:
                return _json_error(400, "seqs 须为逗号分隔整数", "invalid_request")
            if len(wanted) > CHUNKS_PAGE_MAX:
                return _json_error(
                    400,
                    f"seqs 个数 ≤{CHUNKS_PAGE_MAX}",
                    "invalid_request",
                )
            rows, total = deps.store.chunks.chunks_by_seqs(task_id, sorted(wanted))
        else:
            rows, total = deps.store.chunks.chunks_page(
                task_id, offset=offset, limit=limit
            )
        headers: dict[str, str] = {}
        if cursor and seqs:
            execution, seq, after = map(int, cursor.split(":"))
            # 重译成功发布后才发目标块的 ok 事件；整任务重跑和别段发布都不能确认。
            if execution != task["execution_no"]:
                return _json_error(409, "任务已重试，请刷新后重译", "version_mismatch")
            if (
                len(rows) == 1
                and seq == rows[0]["seq"]
                and any(
                    item["seq"] == seq and item["status"] == "ok"
                    for event in deps.store.events.events_since(task_id, after)
                    if event["type"] == "chunk"
                    for item in event["data"]["items"]
                )
            ):
                headers[_RETRANSLATE_CURSOR] = cursor
        return JSONResponse(
            {
                "chunks": [
                    {
                        "seq": r["seq"],
                        "chunk_id": r["chunk_id"],
                        "kind": r["kind"],
                        "status": r["status"],
                        "en": r.get("src_text") or "",
                        "zh": zh_slot(r),
                    }
                    for r in rows
                ],
                "total": total,
            },
            headers=headers,
        )

    @app.get("/api/tasks", response_model=TaskListResponse)
    async def tasks_list(
        request: Request,
        status: str = "",
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> Response:
        """Tenant 过滤任务列表（``?status=`` 枚举校验再过滤；``limit``/``offset`` 分页）。

        ``total`` = 过滤后全集大小（非本页行数），前端分页条用。
        非法 ``status`` 值 400——不校验会静默返空 200，调用方无从分辨
        「无匹配」与「参数打错」。
        """
        if status and status not in _ALL_STATUSES:
            return _json_error(
                400,
                f"status ∈ {sorted(_ALL_STATUSES)}",
                "invalid_request",
            )
        rows, total = deps.store.tasks.list_tasks_page(
            deps.auth(request).tenant,
            status=status or None,
            limit=limit,
            offset=offset,
        )

        # 与跨设备恢复阅读位置使用相同的数据源，不读取 PDF 或逐篇解析 JSON。
        def reading_times() -> dict[str, float]:
            times = {}
            for r in rows:
                if r["readable"]:
                    with suppress(OSError):
                        times[r["id"]] = (
                            (deps.task_dir(r["id"]) / "reading.json").stat().st_mtime
                        )
            return times

        read_at = await asyncio.to_thread(reading_times)

        # 容错解析并剥离嵌套诊断字段，仅保留截断后的标量摘要
        def _err_obj(raw: str | None) -> dict[str, Any] | None:
            try:
                obj = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                return None
            if not isinstance(obj, dict):
                return None
            out: dict[str, Any] = {
                k: v for k, v in obj.items() if not isinstance(v, (dict, list))
            }
            msg = out.get("message")
            if isinstance(msg, str) and len(msg) > _LIST_ERROR_MESSAGE_MAX:
                out["message"] = msg[:_LIST_ERROR_MESSAGE_MAX] + "…"
            return out

        return JSONResponse(
            {
                "tasks": [
                    {
                        "task_id": r["id"],
                        "kind": r["kind"],
                        "status": r["status"],
                        "stage": r["stage"],
                        "progress": r["progress"],
                        "message": r["message"],
                        "title": r["title"],
                        "readable": bool(r["readable"]),
                        **(
                            {"last_read_at": read_at[r["id"]]}
                            if r["id"] in read_at
                            else {}
                        ),
                        "arxiv_id": r["arxiv_id"],
                        "source_name": r["source_name"],
                        "target_lang": r["target_lang"],
                        "model": r["model"],
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                        "counters": {
                            "total": r["total_chunks"],
                            "done": r["done_chunks"],
                            "cached": r["cached_chunks"],
                            "failed": r["failed_chunks"],
                            "tokens": r["tokens"],
                        },
                        "error": _err_obj(r["error_json"]),
                        "published_rev": int(r["published_rev"] or 0),
                        "published_engine": r["published_engine"],
                        "last_seq": r["last_seq"],
                    }
                    for r in rows
                ],
                "total": total,
            }
        )

    @app.post("/api/task/{task_id}/cancel", response_model=TaskCancelResponse)
    async def task_cancel(request: Request, task_id: str) -> Response:
        """ACTIVE → cancelled；跑中任务 cancel asyncio task + done 事件。"""
        deps.get_task(request, task_id)
        try:
            deps.store.transition(task_id, "cancelled", message="已取消")
        except TransitionError as e:
            return _json_error(409, str(e), "invalid_transition")
        deps.runner.cancel_running(task_id)
        row = deps.store.get(task_id) or {}
        deps.bus.publish(
            task_id,
            "done",
            {
                "status": "cancelled",
                "artifacts": artifact_urls(deps.store, task_id),
                "stats": {
                    "tokens": row.get("tokens", 0),
                    "seconds": round(
                        time.time() - float(row.get("created_at") or 0), 1
                    ),
                    "chunks_failed": row.get("failed_chunks", 0),
                },
            },
        )
        return JSONResponse({"task_id": task_id, "status": "cancelled"})

    @app.post(
        "/api/task/{task_id}/retry",
        response_model=AcceptedResponse,
        response_model_exclude_none=True,
    )
    async def task_retry(
        request: Request,
        task_id: str,
        payload: Annotated[RetryRequest, _RETRY_BODY_DEFAULT],
    ) -> Response:
        """终态/needs_auth → queued 重入队；body 只收 ``{main, options}``。

        ``model``/``target_lang`` 是 cache_key 口径成员——换值得新建任务，
        静默丢弃比报错糟，故 body 白名单外的键一律 400。
        """
        row = deps.get_task(request, task_id)
        opts = row_json(row, "options_json")
        mock_done = row["status"] == "done" and (
            bool(row.get("is_mock")) or bool(opts.get("mock_run"))
        )
        if row["status"] not in RETRYABLE_FROM and not mock_done:
            raise TransitionError(task_id, row["status"], "queued")
        secrets = deps.secrets_for(request, row)
        header_key = request.headers.get("x-texlate-key", "")
        if row["status"] == "needs_auth" and not header_key and secrets.pinned is None:
            return _json_error(
                401,
                "auth_source=header：重试必须重带 X-Texlate-Key",
                "auth_required",
            )
        switching_main = (
            row["published_rev"] and payload.main and payload.main != row["main_tex"]
        )
        if not switching_main and _missing_revision(deps, row):
            return _archive_conflict()
        options_json, main_req = _merge_retry_options(
            opts,
            payload,
            mock_done=mock_done,
            row=row,
        )
        # 抢到 queued 前先拦在途任务与并发 retry，不做任何破坏清理
        if deps.runner.has_blocking_job(task_id):
            return _json_error(
                409,
                f"task {task_id} has an inflight job: wait or cancel first",
                "invalid_transition",
            )
        try:
            deps.store.transition(
                task_id, "queued", message="重试入队", force=mock_done
            )
        except TransitionError as e:
            return _json_error(409, str(e), "invalid_transition")
        try:
            upd_fields: dict[str, object] = {"options_json": options_json}
            change_main = main_req and main_req != str(row.get("main_tex") or "")
            if change_main or mock_done or payload.options.model_fields_set:
                upd_fields["cache_key"] = None
            if (change_main or mock_done) and not row["published_rev"]:
                await _wipe_retry_artifacts(deps, task_id)
            if mock_done:
                upd_fields["is_mock"] = 0
                upd_fields["tokens"] = 0
            deps.store.events.clear_warnings(task_id)
            deps.store.events.append_event(task_id, "round", {})
            deps.store.tasks.update_fields(task_id, **upd_fields)
        except Exception:
            # 清理失败时不留 queued 半成品给调度器拾取
            with suppress(StoreError):
                deps.store.transition(
                    task_id, "fault", force=True, message="retry 清理失败"
                )
            raise
        deps.runner.enqueue(task_id, secrets)
        return _accepted(deps.store.get(task_id) or row, 202, {"cache": "retry"})

    @app.post(
        "/api/task/{task_id}/chunk/{seq}/retranslate",
        response_model=RetranslateChunkResponse,
        status_code=202,
        responses={202: {"headers": _CURSOR_HEADERS}},
    )
    async def chunk_retranslate(  # noqa: PLR0911 -- 分开反馈身份冲突、缺失和鉴权失败
        request: Request,
        task_id: str,
        seq: int,
        chunk_id: str | None = None,
        dual_version: str | None = None,
    ) -> Response:
        """终态任务单块重译入队——202 ``{task_id, seq, status:"queued"}``。

        客户端可提供当前段的 chunk_id 和 dual.json URL 中的 dual_version。
        与已发布内容不符时返回 409。将响应游标带到单段查询以确认发布。
        """
        row = deps.get_task(request, task_id)
        if str(row["status"]) not in ("done", "partial"):
            return _json_error(
                409,
                f"任务状态 {row['status']}：仅 done/partial 终态可单块重译",
                "invalid_state",
            )
        target = deps.store.chunks.chunk_id_at(task_id, seq)
        if target is None:
            return _json_error(404, f"no chunk seq {seq}", "not_found")
        if chunk_id is not None and chunk_id != target:
            return _json_error(409, "目标段已变化，请刷新后重译", "version_mismatch")
        if dual_version is not None:
            dual = deps.store.files.file_record(task_id, "dual_json")
            if not dual or dual_version != dual["sha256"]:
                return _json_error(409, "文档已更新，请刷新后重译", "version_mismatch")
        if row["auth_source"] == "header" and not request.headers.get("x-texlate-key"):
            return _json_error(
                401,
                "auth_source=header：重译必须重带 X-Texlate-Key",
                "auth_required",
            )
        if _missing_revision(deps, row):
            return _archive_conflict()
        after = deps.store.events.last_seq(task_id)
        try:
            deps.runner.enqueue_retranslate(
                task_id, seq, deps.secrets_for(request, row)
            )
        except KeyError:
            return _json_error(404, "task not found", "not_found")
        except ValueError as e:
            return _json_error(409, str(e), "invalid_state")
        return JSONResponse(
            {"task_id": task_id, "seq": seq, "status": "queued"},
            status_code=202,
            headers={_RETRANSLATE_CURSOR: f"{row['execution_no']}:{seq}:{after}"},
        )

    @app.delete("/api/task/{task_id}", response_model=TaskDeleteResponse)
    async def task_delete(request: Request, task_id: str) -> Response:
        """终态任务删除：DB 行（FK 级联子表）+ ``tasks/{id}/`` 工作目录。

        ACTIVE 态 409——进行中任务先 ``POST cancel`` 收敛再删；删前补一条
        ``done{status:"deleted"}`` 事件让在听的 SSE 流正常收尾（事件随
        行级联删，只服务实时订阅者）。内存 ``secrets`` 一并摘。
        """
        row = deps.get_task(request, task_id)
        if row["status"] in ACTIVE_STATUSES:
            return _json_error(
                409,
                f"task {task_id} is {row['status']}: cancel first",
                "invalid_transition",
            )
        if task_id in deps.runner.inflight_task_ids():
            return _json_error(
                409,
                f"task {task_id} has an inflight job: wait or cancel first",
                "invalid_transition",
            )
        # 删前发 done（外键约束）；publish→delete 间无 await
        deps.bus.publish(
            task_id,
            "done",
            {"status": "deleted", "artifacts": {}, "stats": {}},
        )
        if not deps.store.tasks.delete_task_guard(task_id, blocked=ACTIVE_STATUSES):
            return _json_error(
                409,
                f"task {task_id} is active: cancel first",
                "invalid_transition",
            )
        deps.runner.secrets.pop(task_id, None)
        deps.release_ip_quota(task_id)
        await deps.drop_task_dir(task_id)
        return JSONResponse({"task_id": task_id, "status": "deleted"})

    @app.post("/api/tasks/slim", response_model=SlimReport)
    async def tasks_slim(request: Request) -> Response:
        """批量瘦身：终态任务 ``tasks/{id}/`` 清未登记字节，产物/记录全留。

        白名单 = files 表登记路径（``file_get`` 可服务面）；done/partial
        追加 ``zh``/``base`` 整树——单块重译（``_ensure_scans`` 重解析
        base/ + resplice 写 zh/）与 share 打包的 glossary 指纹都读活树。
        清理期间同任务的重试、单块重译返回 409。

        ``?dry=1`` 同口径只算不删——给 UI 出「约可释放 X」预估。
        """
        tenant = deps.auth(request).tenant
        dry = request.query_params.get("dry") in ("1", "true")
        slimmed, freed = await slim_terminal_tasks(
            deps.store,
            deps.root / "tasks",
            runner=deps.runner,
            tenant=tenant,
            dry=dry,
        )
        return JSONResponse({"slimmed": slimmed, "freed_bytes": freed})
