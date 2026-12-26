"""reader 路由：从 ``store.files``（``published_rev`` 构建产物）装配 dual.json + seqpos。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import Body, Request, Response
from fastapi.responses import JSONResponse

from texlate.compile.align import seqpos_for_build
from texlate.core.fs import atomic_json
from texlate.server._common import confine_task_path
from texlate.server.http import _json_error
from texlate.server.schemas.common import URL_KIND, OkResponse
from texlate.server.schemas.reader import ReaderInfoResponse, ReadingState

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps


_READING_BODY_DEFAULT = Body(default_factory=ReadingState)


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901, PLR0915
    """挂载 reader 端点（所有产物路径均由 store.files + published_rev 解析）。"""

    @app.get(
        "/api/task/{task_id}/reader",
        response_model=ReaderInfoResponse,
        response_model_exclude_none=True,
    )
    async def reader_get(request: Request, task_id: str) -> Response:  # noqa: C901
        """返回阅读器元数据 ``{documents, alignment, seqpos, reading, view, dual_url}``。"""
        row = deps.get_task(request, task_id)
        files = deps.store.files.list_files(task_id)
        task_root = deps.task_dir(task_id)
        dual_rec = files.get("dual_json")
        dual_path = (
            confine_task_path(
                task_root, str(dual_rec.get("path") or ""), must_exist=False
            )
            if dual_rec is not None
            else None
        )
        if dual_path is None:
            return _json_error(404, "dual.json 未产出", "not_found")

        rpath = task_root / "reading.json"

        def _load() -> tuple[dict[str, Any], dict[str, Any]]:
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
                        reading_data = raw_reading
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                reading_data = {}
            return cast("dict[str, Any]", data), reading_data

        try:
            dual, reading = await asyncio.to_thread(_load)
        except FileNotFoundError:
            return _json_error(404, "dual.json 未产出", "not_found")
        except (json.JSONDecodeError, TypeError):
            return _json_error(500, "dual.json 损坏", "internal")
        docs = dual.get("documents") or {}
        if not isinstance(docs, dict):
            return _json_error(500, "dual.json 损坏", "internal")

        def _sha_of(db_kind: str) -> str | None:
            raw = (files.get(db_kind) or {}).get("sha256")
            return raw if isinstance(raw, str) and raw else None

        doc_kinds = (
            (("original", "en.html"), ("translated", "zh.html"))
            if str(row["kind"]) == "arxiv_html"
            else (("original", "en.pdf"), ("translated", "zh.pdf"))
        )
        for side, kind in doc_kinds:
            if isinstance(docs.get(side), dict):
                # 仅取 SQLite files 表中的 sha256，避免与 dual.json 内部 version 不一致触发 409
                sha = _sha_of(URL_KIND[kind])
                docs[side]["url"] = (
                    f"/api/files/{task_id}/{kind}?version={sha}"
                    if sha
                    else f"/api/files/{task_id}/{kind}"
                )

        dual_sha = _sha_of("dual_json")
        dual_url = (
            f"/api/files/{task_id}/dual.json?version={dual_sha}"
            if dual_sha
            else f"/api/files/{task_id}/dual.json"
        )

        # Resolve en_pdf / zh_pdf / seqpos.json strictly from published revision paths
        en_rec = files.get("en_pdf")
        zh_rec = files.get("zh_pdf")
        en_pdf = (
            confine_task_path(
                task_root, str(en_rec.get("path") or ""), must_exist=False
            )
            if en_rec is not None
            else None
        )
        zh_pdf = (
            confine_task_path(
                task_root, str(zh_rec.get("path") or ""), must_exist=False
            )
            if zh_rec is not None
            else None
        )
        seqpos: dict[str, Any] | None = None
        if en_pdf is not None and zh_pdf is not None:
            seqpos_cache = dual_path.with_name("seqpos.json")
            zh_dir = dual_path.parent / "zh"
            src_root = zh_dir if zh_dir.is_dir() else dual_path.parent
            seqpos = await asyncio.to_thread(
                seqpos_for_build,
                en_pdf,
                zh_pdf,
                dual_path,
                seqpos_cache,
                dual=dual,
                source_root=src_root,
                known_shas=(_sha_of("en_pdf"), _sha_of("zh_pdf"), dual_sha),
            )

        return JSONResponse(
            {
                "documents": docs,
                "alignment": dual.get("alignment") or {"kind": "pages"},
                "seqpos": seqpos or {},
                "reading": reading,
                "view": (
                    "dom"
                    if files.get("zh_html")
                    else (
                        "html"
                        if files.get("md_zip") and not files.get("zh_pdf")
                        else "pdf"
                    )
                ),
                "dual_url": dual_url,
            }
        )

    @app.put(
        "/api/task/{task_id}/reader/position",
        response_model=OkResponse,
    )
    async def reader_put(
        request: Request,
        task_id: str,
        payload: Annotated[ReadingState, _READING_BODY_DEFAULT],
    ) -> Response:
        """阅读位置落盘（``tasks/{id}/reading.json``）；版本不符 409。"""
        deps.get_task(request, task_id)
        want = payload.document_version or ""
        if want:
            files = deps.store.files.list_files(task_id)
            rec = files.get("zh_pdf") or files.get("zh_html")
            cur = str((rec or {}).get("sha256") or "")
            if cur and want != cur:
                return _json_error(409, "document_version mismatch", "version_mismatch")
        keep = {
            k: v
            for k, v in payload.model_dump(
                exclude_unset=True, exclude_none=True
            ).items()
            if k in ("positions", "active", "mode", "zoom", "sync", "swapped")
        }

        def _persist() -> None:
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

        await asyncio.to_thread(_persist)
        return JSONResponse({"ok": True})
