"""reader 路由：从 ``store.files``（``published_rev`` 构建产物）装配 dual.json + seqpos + sentmap。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import Body, Request, Response
from fastapi.responses import FileResponse
from pydantic import ValidationError

from texlate.compile.align import (
    align_for_build,
    read_align_cache_fast,
    read_sentmap_state,
    sentmap_absent_in_fresh_cache,
)
from texlate.compile.bib import BIB_SCHEMA_VERSION
from texlate.core.fs import atomic_json, sha256_file
from texlate.server.common import confine_task_path
from texlate.server.http import ApiError
from texlate.server.schemas.common import URL_KIND, OkResponse
from texlate.server.schemas.reader import (
    AlignResponse,
    ReaderInfoResponse,
    ReadingState,
    SentMapV2,
)

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from texlate.compile.align.assemble import BuildAlignResult
    from texlate.server.routers.deps import AppDeps


_READING_BODY_DEFAULT = Body(default_factory=ReadingState)
log = logging.getLogger(__name__)


def _sha_of(files: dict[str, dict[str, Any]], db_kind: str) -> str | None:
    raw = (files.get(db_kind) or {}).get("sha256")
    return raw if isinstance(raw, str) and raw else None


def _resolve_align_paths(
    task_root: Path,
    files: dict[str, dict[str, Any]],
    dual_path: Path,
) -> tuple[
    Path | None,
    Path | None,
    Path,
    tuple[str | None, str | None, str | None],
]:
    """从已发布修订记录统一解析 ``en_pdf``、``zh_pdf``、``sentmap_path`` 与已知哈希。"""
    en_rec = files.get("en_pdf")
    zh_rec = files.get("zh_pdf")
    en_pdf = (
        confine_task_path(task_root, str(en_rec.get("path") or ""), must_exist=False)
        if en_rec is not None
        else None
    )
    zh_pdf = (
        confine_task_path(task_root, str(zh_rec.get("path") or ""), must_exist=False)
        if zh_rec is not None
        else None
    )
    sentmap_path = dual_path.with_name("sentmap.json")
    known_shas = (
        _sha_of(files, "en_pdf"),
        _sha_of(files, "zh_pdf"),
        _sha_of(files, "dual_json"),
    )
    return en_pdf, zh_pdf, sentmap_path, known_shas


def _run_align_for_build(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    *,
    dual: dict[str, Any] | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> BuildAlignResult | None:
    """在工作线程内执行单遍 ``align_for_build``。"""
    return align_for_build(
        en_pdf,
        zh_pdf,
        dual_path,
        dual_path.with_name("seqpos.json"),
        dual=dual,
        known_shas=known_shas,
    )


def _align_key(
    task_id: str, known_shas: tuple[str | None, str | None, str | None]
) -> str:
    """构造同任务同已发布产物版本的对位并发合并键。"""
    return (
        f"{task_id}:{known_shas[0] or ''}:{known_shas[1] or ''}:{known_shas[2] or ''}"
    )


def _probe_align_cache(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    *,
    dual: dict[str, Any],
    known_shas: tuple[str | None, str | None, str | None],
) -> tuple[bool, BuildAlignResult | None]:
    """在工作线程快速探测对位缓存，返回 ``(can_align, cache_hit)``。"""
    if not (en_pdf.is_file() and zh_pdf.is_file()):
        return False, None
    hit = read_align_cache_fast(
        en_pdf,
        zh_pdf,
        dual_path,
        dual_path.with_name("seqpos.json"),
        dual=dual,
        known_shas=known_shas,
    )
    return True, hit


def _resolve_dual_path(
    task_root: Path, files: dict[str, dict[str, Any]]
) -> Path | None:
    dual_rec = files.get("dual_json")
    dual_rel = str(dual_rec.get("path") or "") if dual_rec is not None else ""
    if not dual_rel:
        return None
    return confine_task_path(task_root, dual_rel, must_exist=False)


def _probe_bib_url(task_id: str, dual_path: Path) -> str | None:
    """快速探测 ``bib.json`` 状态（仅 stat/小读，绝不在 ``/reader`` 解包归档）。"""
    bib_path = dual_path.with_name("bib.json")
    if not bib_path.is_file():
        return f"/api/task/{task_id}/bib"
    try:
        raw = json.loads(bib_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return f"/api/task/{task_id}/bib"
    if not isinstance(raw, dict) or raw.get("v") != BIB_SCHEMA_VERSION:
        return f"/api/task/{task_id}/bib"
    entries = raw.get("entries")
    if not isinstance(entries, list):
        return f"/api/task/{task_id}/bib"
    if not entries:
        return None
    sha = sha256_file(bib_path)
    return f"/api/task/{task_id}/bib?version={sha}"


def _load_dual_and_reading(
    dual_path: Path, rpath: Path, task_id: str
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    if not dual_path.is_file():
        raise FileNotFoundError(dual_path)
    data: Any = json.loads(dual_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError
    reading_data: dict[str, Any] = {}
    try:
        if rpath.is_file():
            raw_reading = json.loads(rpath.read_text(encoding="utf-8"))
            if isinstance(raw_reading, dict):
                reading_data = ReadingState.model_validate(raw_reading).model_dump(
                    exclude_none=True
                )
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValidationError) as e:
        log.warning("reading.json 无效或损坏，已回落空状态: %s (%s)", rpath, e)
        reading_data = {}
    bib_url = _probe_bib_url(task_id, dual_path)
    return cast("dict[str, Any]", data), reading_data, bib_url


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901, PLR0915 -- 挂载 reader 端点与路径校验
    """挂载 reader 端点（所有产物路径均由 store.files + published_rev 解析）。"""
    inflight_align: dict[str, asyncio.Task[BuildAlignResult | None]] = {}

    async def _coalesced_align(  # noqa: PLR0913 -- 与 _run_align_for_build 参数对齐
        key: str,
        en_pdf: Path,
        zh_pdf: Path,
        dual_path: Path,
        *,
        dual: dict[str, Any] | None = None,
        known_shas: tuple[str | None, str | None, str | None] | None = None,
    ) -> BuildAlignResult | None:
        existing = inflight_align.get(key)
        if existing is None or existing.done():

            async def _run() -> BuildAlignResult | None:
                try:
                    return await asyncio.to_thread(
                        _run_align_for_build,
                        en_pdf,
                        zh_pdf,
                        dual_path,
                        dual=dual,
                        known_shas=known_shas,
                    )
                finally:
                    inflight_align.pop(key, None)

            existing = asyncio.create_task(_run())
            inflight_align[key] = existing
        # 屏蔽单个请求断连对共享任务的取消，避免同任务其余等待方被连带中断
        return await asyncio.shield(existing)

    @app.get(
        "/api/task/{task_id}/reader",
        response_model=ReaderInfoResponse,
        response_model_exclude_none=True,
    )
    async def reader_get(request: Request, task_id: str) -> dict[str, Any]:  # noqa: C901, PLR0912 -- 元数据装配与仅缓存对位探测单路由内聚
        """返回阅读器元数据（仅查缓存不触发同步对位；缓存未命中时标记 ``align_pending``）。"""
        row = deps.get_task(request, task_id)
        files = deps.store.files.list_files(task_id)
        task_root = deps.task_dir(task_id)
        dual_path = _resolve_dual_path(task_root, files)
        if dual_path is None:
            raise ApiError(404, "dual.json 未产出", "not_found")

        rpath = task_root / "reading.json"
        try:
            dual, reading, bib_url = await asyncio.to_thread(
                _load_dual_and_reading, dual_path, rpath, task_id
            )
        except FileNotFoundError as e:
            raise ApiError(404, "dual.json 未产出", "not_found") from e
        except (json.JSONDecodeError, TypeError) as e:
            raise ApiError(500, "dual.json 损坏", "internal") from e
        docs = dual.get("documents") or {}
        if not isinstance(docs, dict):
            raise ApiError(500, "dual.json 损坏", "internal")

        doc_kinds = (
            (("original", "en.html"), ("translated", "zh.html"))
            if str(row["kind"]) == "arxiv_html"
            else (("original", "en.pdf"), ("translated", "zh.pdf"))
        )
        for side, kind in doc_kinds:
            if isinstance(docs.get(side), dict):
                # 仅用 SQLite files 表 sha256，防与 dual.json 内部 version 不一致触发 409
                sha = _sha_of(files, URL_KIND[kind])
                docs[side]["url"] = (
                    f"/api/files/{task_id}/{kind}?version={sha}"
                    if sha
                    else f"/api/files/{task_id}/{kind}"
                )

        dual_sha = _sha_of(files, "dual_json")
        dual_url = (
            f"/api/files/{task_id}/dual.json?version={dual_sha}"
            if dual_sha
            else f"/api/files/{task_id}/dual.json"
        )

        en_pdf, zh_pdf, _sentmap_path, known_shas = _resolve_align_paths(
            task_root, files, dual_path
        )
        chunks = dual.get("chunks")
        has_chunks = isinstance(chunks, list) and bool(chunks)
        seqpos: dict[str, Any] | None = None
        sentmap_url: str | None = None
        align_pending = False
        if en_pdf is not None and zh_pdf is not None and has_chunks:
            can_align, align_res = await asyncio.to_thread(
                _probe_align_cache,
                en_pdf,
                zh_pdf,
                dual_path,
                dual=dual,
                known_shas=known_shas,
            )
            if align_res is not None:
                seqpos = align_res.seqpos
                if align_res.sentmap_sha256:
                    sentmap_url = f"/api/task/{task_id}/sentmap?version={align_res.sentmap_sha256}"
            elif can_align:
                align_pending = True

        payload: dict[str, Any] = {
            "documents": docs,
            "alignment": dual.get("alignment") or {"kind": "pages"},
            "seqpos": seqpos or {},
            "reading": reading,
            "view": (
                "dom"
                if files.get("zh_html")
                else (
                    "html" if files.get("md_zip") and not files.get("zh_pdf") else "pdf"
                )
            ),
            "dual_url": dual_url,
        }
        if bib_url:
            payload["bib_url"] = bib_url
        if sentmap_url:
            payload["sentmap_url"] = sentmap_url
        if align_pending:
            payload["align_pending"] = True
        return payload

    @app.get(
        "/api/task/{task_id}/align",
        response_model=AlignResponse,
        response_model_exclude_none=True,
    )
    async def align_get(request: Request, task_id: str) -> dict[str, Any]:
        """合并同任务并发对位请求并懒算返回 ``{seqpos, sentmap_url?}``。"""
        deps.get_task(request, task_id)
        files = deps.store.files.list_files(task_id)
        task_root = deps.task_dir(task_id)
        dual_path = _resolve_dual_path(task_root, files)
        if dual_path is None:
            return {"seqpos": {}}
        en_pdf, zh_pdf, _sentmap_path, known_shas = _resolve_align_paths(
            task_root, files, dual_path
        )
        if en_pdf is None or zh_pdf is None:
            return {"seqpos": {}}
        align_res = await _coalesced_align(
            _align_key(task_id, known_shas),
            en_pdf,
            zh_pdf,
            dual_path,
            known_shas=known_shas,
        )
        payload: dict[str, Any] = {
            "seqpos": align_res.seqpos if align_res is not None else {},
        }
        if align_res is not None and align_res.sentmap_sha256:
            payload["sentmap_url"] = (
                f"/api/task/{task_id}/sentmap?version={align_res.sentmap_sha256}"
            )
        return payload

    async def _ensure_sentmap_v2(  # noqa: PLR0913, PLR0917 -- 与 _resolve_align_paths 解包面一致
        task_id: str,
        en_pdf: Path | None,
        zh_pdf: Path | None,
        dual_path: Path,
        sentmap_path: Path,
        known_shas: tuple[str | None, str | None, str | None],
    ) -> str:
        cur_sha, is_v2 = await asyncio.to_thread(read_sentmap_state, sentmap_path)
        if cur_sha is not None and is_v2:
            return cur_sha
        if en_pdf is None or zh_pdf is None:
            raise ApiError(404, "sentmap.json 未产出", "not_found")
        if cur_sha is None and await asyncio.to_thread(
            sentmap_absent_in_fresh_cache,
            en_pdf,
            zh_pdf,
            dual_path,
            dual_path.with_name("seqpos.json"),
            known_shas=known_shas,
        ):
            raise ApiError(404, "sentmap.json 未产出", "not_found")
        align_res = await _coalesced_align(
            _align_key(task_id, known_shas),
            en_pdf,
            zh_pdf,
            dual_path,
            known_shas=known_shas,
        )
        if align_res is None or not align_res.sentmap_sha256:
            raise ApiError(404, "sentmap.json 未产出", "not_found")
        return align_res.sentmap_sha256

    @app.get(
        "/api/task/{task_id}/sentmap",
        responses={200: {"model": SentMapV2}},
    )
    async def sentmap_get(
        request: Request, task_id: str, version: str = ""
    ) -> Response:
        """返回不可变句级几何缓存 ``sentmap.json`` ``v=2``（缺失或旧版 v1 时懒升版，版本不符 409）。"""
        deps.get_task(request, task_id)
        files = deps.store.files.list_files(task_id)
        task_root = deps.task_dir(task_id)
        dual_path = _resolve_dual_path(task_root, files)
        if dual_path is None:
            raise ApiError(404, "sentmap.json 未产出", "not_found")
        en_pdf, zh_pdf, sentmap_path, known_shas = _resolve_align_paths(
            task_root, files, dual_path
        )
        cur_sha = await _ensure_sentmap_v2(
            task_id, en_pdf, zh_pdf, dual_path, sentmap_path, known_shas
        )
        if version and version != cur_sha:
            raise ApiError(
                409,
                f"version mismatch: have {cur_sha[:12]}",
                "version_mismatch",
            )
        if version and version == cur_sha:
            request.state.cache_control = "private, max-age=31536000, immutable"
        return FileResponse(sentmap_path, media_type="application/json")

    @app.put(
        "/api/task/{task_id}/reader/position",
        response_model=OkResponse,
    )
    async def reader_put(
        request: Request,
        task_id: str,
        payload: Annotated[ReadingState, _READING_BODY_DEFAULT],
    ) -> dict[str, bool]:
        """阅读位置落盘（``tasks/{id}/reading.json``）并同步 DB ``last_read_at``；版本不符 409。"""
        deps.get_task(request, task_id)
        want = payload.document_version or ""
        if want:
            files = deps.store.files.list_files(task_id)
            rec = files.get("zh_pdf") or files.get("zh_html")
            cur = str((rec or {}).get("sha256") or "")
            if cur and want != cur:
                raise ApiError(409, "document_version mismatch", "version_mismatch")
        keep = {
            k: v
            for k, v in payload.model_dump(
                exclude_unset=True, exclude_none=True
            ).items()
            if k in ("positions", "active", "mode", "zoom", "sync", "swapped")
        }

        def _persist() -> float:
            tdir = deps.task_dir(task_id)
            tdir.mkdir(parents=True, exist_ok=True)
            path = tdir / "reading.json"
            existing: dict[str, Any] = {}
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = None
            if isinstance(raw, dict):
                existing = raw
            merged = {**existing, **keep}
            old_pos = existing.get("positions")
            new_pos = keep.get("positions")
            if isinstance(old_pos, dict) and isinstance(new_pos, dict):
                merged["positions"] = {**old_pos, **new_pos}
            atomic_json(path, merged)
            return path.stat().st_mtime

        read_at = await asyncio.to_thread(_persist)
        deps.store.tasks.set_last_read_at(task_id, read_at)
        return {"ok": True}
