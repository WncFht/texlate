"""参考文献端点：``GET /bib``、``GET /refs/meta``、``GET/PUT /refs/kept`` 与 ``GET /refs.bib``。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from fastapi import Request, Response
from fastapi.responses import FileResponse

from texlate.compile.bib import (
    BIB_SCHEMA_VERSION,
    build_bib_json,
    canon_cite_key,
    canonical_bib_lookup,
    load_raw_bib,
)
from texlate.core.fs import sha256_file
from texlate.core.ids import norm_doi, normalize_arxiv_id, valid_id
from texlate.server.common import (
    confine_task_path,
    published_input_root,
    src_tar_path,
    task_file_path,
)
from texlate.server.http import ApiError
from texlate.server.reader import bibexport
from texlate.server.schemas.refs import (
    BibDoc,
    KeptRefPutRequest,
    KeptRefsResponse,
    KeptRefStatusResponse,
    RefsMetaResponse,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    import httpx
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps

log = logging.getLogger(__name__)

_S2_BATCH = "https://api.semanticscholar.org/graph/v1/paper/batch"
_S2_FIELDS = "title,authors,year,venue,citationCount,tldr,externalIds"
_S2_BATCH_MAX = 450
_CR_WORKS = f"{bibexport.CROSSREF_API}/"
_CR_FALLBACK_MAX = 24
_CR_CONCURRENCY = 4
_MAX_REFS = 400
_MAX_DOI = 256
_MAX_ARXIV = 64


def _resolve_dual_path(deps: AppDeps, task_id: str) -> Path | None:
    rec = deps.store.files.file_record(task_id, "dual_json")
    if rec is None:
        return None
    return confine_task_path(
        deps.task_dir(task_id), str(rec.get("path") or ""), must_exist=False
    )


def _bib_path(deps: AppDeps, task_id: str) -> Path:
    dual_path = _resolve_dual_path(deps, task_id)
    if dual_path is not None:
        return dual_path.with_name("bib.json")
    return deps.task_dir(task_id) / "bib.json"


def _read_bib_file(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None, None
    if (
        not isinstance(raw, dict)
        or raw.get("v") != BIB_SCHEMA_VERSION
        or not isinstance(raw.get("entries"), list)
    ):
        return None, None
    return raw, sha256_file(path)


def _bib_source_paths(
    deps: AppDeps, task_id: str, row: Mapping[str, Any], bib_path: Path
) -> dict[str, Any]:
    task_root = deps.task_dir(task_id)
    inputs_root = published_input_root(task_root, row)
    base_dir = inputs_root / "base"
    bdir = bib_path.parent
    zh_zip = task_file_path(deps, task_id, "zh_src_zip")
    if zh_zip is None and (bdir / "zh-src.zip").is_file():
        zh_zip = bdir / "zh-src.zip"
    en_html = task_file_path(deps, task_id, "en_html")
    if en_html is None and (bdir / "en.html").is_file():
        en_html = bdir / "en.html"
    refs_paths = tuple(
        p for p in (bdir / "zh.refs.json", bdir / "en.refs.json") if p.is_file()
    )
    return {
        "base_dir": base_dir if base_dir.is_dir() else None,
        "zh_src_zip": zh_zip,
        "src_tar": src_tar_path(deps, task_id),
        "en_html": en_html,
        "refs_json_paths": refs_paths,
    }


def _s2_to_meta(paper: dict[str, Any]) -> dict[str, Any]:
    """S2 paper 对象 → RefMeta 平面（字段缺位即不出键）。"""
    ext = paper.get("externalIds") or {}
    out: dict[str, Any] = {}
    if isinstance(paper.get("title"), str):
        out["title"] = paper["title"]
    auth = paper.get("authors")
    if isinstance(auth, list):
        names = [
            a["name"]
            for a in auth
            if isinstance(a, dict) and isinstance(a.get("name"), str)
        ]
        if names:
            out["authors"] = names
    if isinstance(paper.get("year"), int):
        out["year"] = paper["year"]
    if isinstance(paper.get("venue"), str) and paper["venue"]:
        out["venue"] = paper["venue"]
    if isinstance(paper.get("citationCount"), int):
        out["citationCount"] = paper["citationCount"]
    tl = paper.get("tldr")
    if isinstance(tl, dict) and isinstance(tl.get("text"), str):
        out["tldr"] = tl["text"]
    if isinstance(ext.get("ArXiv"), str):
        out["arxivId"] = ext["ArXiv"]
    if isinstance(ext.get("DOI"), str):
        out["doi"] = ext["DOI"].lower()
    return out


def _cr_to_meta(msg: dict[str, Any]) -> dict[str, Any]:  # noqa: C901 -- 字段映射阶梯
    """Crossref work.message → RefMeta 平面。"""
    out: dict[str, Any] = {}
    t = msg.get("title")
    if isinstance(t, list) and t and isinstance(t[0], str):
        out["title"] = t[0]
    auth = msg.get("author")
    if isinstance(auth, list):
        names = []
        for a in auth:
            if not isinstance(a, dict):
                continue
            name = " ".join(
                x for x in (a.get("given"), a.get("family")) if isinstance(x, str)
            ).strip()
            if name:
                names.append(name)
        if names:
            out["authors"] = names
    issued = msg.get("issued")
    if isinstance(issued, dict):
        parts = issued.get("date-parts")
        if (
            isinstance(parts, list)
            and parts
            and isinstance(parts[0], list)
            and parts[0]
            and isinstance(parts[0][0], int)
        ):
            out["year"] = parts[0][0]
    cont = msg.get("container-title")
    if isinstance(cont, list) and cont and isinstance(cont[0], str):
        out["venue"] = cont[0]
    if isinstance(msg.get("is-referenced-by-count"), int):
        out["citationCount"] = msg["is-referenced-by-count"]
    if isinstance(msg.get("DOI"), str):
        out["doi"] = msg["DOI"].lower()
    return out


async def _s2_batch(
    client: httpx.AsyncClient, ids: list[str]
) -> dict[str, dict[str, Any] | None]:
    """S2 ``/paper/batch``：``id → meta|None``（整批失败抛异常，调用方归并 ``degraded``）。"""
    out: dict[str, dict[str, Any] | None] = {}
    resp = await client.post(
        _S2_BATCH,
        params={"fields": _S2_FIELDS},
        json={"ids": ids},
    )
    resp.raise_for_status()
    arr = resp.json()
    if not isinstance(arr, list):
        msg = "s2 batch: non-list body"
        raise TypeError(msg)
    for sid, paper in zip(ids, arr, strict=False):
        out[sid] = _s2_to_meta(paper) if isinstance(paper, dict) else None
    return out


def _entry_sids(entry: Mapping[str, Any]) -> tuple[str | None, str | None, str | None]:
    """提取 ``(arxiv_sid, doi_sid, norm_doi)``。"""
    raw_ax = entry.get("arxivId")
    arxiv_sid: str | None = None
    if isinstance(raw_ax, str) and raw_ax and len(raw_ax) <= _MAX_ARXIV:
        base, _ver = normalize_arxiv_id(raw_ax)
        if base and valid_id(base):
            arxiv_sid = f"ARXIV:{base}"
    raw_doi = entry.get("doi")
    doi = (
        norm_doi(raw_doi)
        if isinstance(raw_doi, str) and raw_doi and len(raw_doi) <= _MAX_DOI
        else None
    )
    doi_sid = f"DOI:{doi}" if doi else None
    return arxiv_sid, doi_sid, doi


def _cached_meta_for(
    deps: AppDeps, entries: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """独立查询 ``ARXIV:`` 与 ``DOI:`` 正缓存（``ARXIV:`` 负缓存绝不遮蔽 ``DOI:`` 命中）。"""
    meta: dict[str, dict[str, Any]] = {}
    for entry in entries:
        key = str(entry.get("key") or "")
        if not key:
            continue
        arxiv_sid, doi_sid, _doi = _entry_sids(entry)
        hit = (
            deps.refs_meta_cache.get(arxiv_sid) if arxiv_sid is not None else None
        ) or (deps.refs_meta_cache.get(doi_sid) if doi_sid is not None else None)
        if hit is not None:
            meta[key] = hit
    return meta


async def _s2_resolve(  # noqa: C901, PLR0912 -- 独立维护双键负缓存语义
    deps: AppDeps,
    s2_waiters: dict[str, list[tuple[str, str | None]]],
    meta: dict[str, dict[str, Any]],
) -> tuple[dict[str, list[str]], bool]:
    """Semantic Scholar 批量查询（按 450 切批）；绝不把未由 Crossref 确认的 ``DOI:`` 写入负缓存。"""
    cr_waiters: dict[str, list[str]] = {}
    degraded = False
    ids = list(s2_waiters)
    if not ids:
        return cr_waiters, degraded
    client = deps.refs_clients.get()

    def _queue_cr(doi: str | None, key: str) -> None:
        if doi and deps.refs_neg_cache.get(f"DOI:{doi}") is None:
            cr_waiters.setdefault(doi, []).append(key)

    for i in range(0, len(ids), _S2_BATCH_MAX):
        batch = ids[i : i + _S2_BATCH_MAX]
        try:
            got = await _s2_batch(client, batch)
        except Exception as e:  # noqa: BLE001 -- 上游整挂=degraded，不写入负缓存
            log.info("s2 batch failed: %s: %s", type(e).__name__, e)
            degraded = True
            for sid in batch:
                for key, doi in s2_waiters[sid]:
                    _queue_cr(doi, key)
            continue
        for sid in batch:
            if sid not in got:
                degraded = True
                for key, doi in s2_waiters[sid]:
                    _queue_cr(doi, key)
                continue
            m = got[sid]
            if m:
                deps.refs_meta_cache.put(sid, m)
                for key, _doi in s2_waiters[sid]:
                    meta[key] = m
            else:
                # 仅在 S2 显式返回 null 且为 ARXIV: 键时负缓存该键；
                # DOI: 须等 Crossref 确认 404/410 才可入负缓存。
                if sid.startswith("ARXIV:"):
                    deps.refs_neg_cache.put(sid, {})
                for key, doi in s2_waiters[sid]:
                    _queue_cr(doi, key)
    return cr_waiters, degraded


async def _cr_fallback(
    deps: AppDeps,
    cr_waiters: dict[str, list[str]],
    meta: dict[str, dict[str, Any]],
) -> bool:
    """Crossref DOI 兜底（并发 4、上限 24）；仅 404/410 写负缓存，瞬态错/超上限均不投毒。"""
    if not cr_waiters:
        return False
    dois = list(cr_waiters)
    degraded = len(dois) > _CR_FALLBACK_MAX
    client = deps.refs_clients.get()
    sem = asyncio.Semaphore(_CR_CONCURRENCY)

    async def one(doi: str) -> None:
        nonlocal degraded
        async with sem:
            msg, definitive_miss = await bibexport.crossref_get_message(
                client, f"{_CR_WORKS}{doi}"
            )
        sid = f"DOI:{doi}"
        if msg is not None:
            m = _cr_to_meta(msg)
            if m:
                deps.refs_meta_cache.put(sid, m)
                for key in cr_waiters[doi]:
                    meta[key] = m
                return
        if definitive_miss:
            deps.refs_neg_cache.put(sid, {})
        else:
            degraded = True

    await asyncio.gather(
        *(one(d) for d in dois[:_CR_FALLBACK_MAX]),
        return_exceptions=True,
    )
    return degraded


async def _resolve_meta_for_entries(
    deps: AppDeps, entries: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    meta = _cached_meta_for(deps, entries)
    s2_waiters: dict[str, list[tuple[str, str | None]]] = {}
    cr_direct: dict[str, list[str]] = {}
    for entry in entries:
        key = str(entry.get("key") or "")
        if not key or key in meta:
            continue
        arxiv_sid, doi_sid, doi = _entry_sids(entry)
        arxiv_open = (
            arxiv_sid is not None and deps.refs_neg_cache.get(arxiv_sid) is None
        )
        doi_open = doi_sid is not None and deps.refs_neg_cache.get(doi_sid) is None
        if arxiv_sid is not None and arxiv_open:
            s2_waiters.setdefault(arxiv_sid, []).append(
                (key, doi if doi_open else None)
            )
        elif doi_sid is not None and doi_open:
            s2_waiters.setdefault(doi_sid, []).append((key, doi))
        elif doi is not None and doi_open:
            cr_direct.setdefault(doi, []).append(key)

    cr_waiters, s2_degraded = await _s2_resolve(deps, s2_waiters, meta)
    for doi, keys in cr_direct.items():
        cr_waiters.setdefault(doi, []).extend(keys)
    cr_degraded = await _cr_fallback(deps, cr_waiters, meta)
    return {"meta": meta, "degraded": bool(s2_degraded or cr_degraded)}


def _qint(request: Request, name: str) -> int:
    raw = request.query_params.get(name) or "0"
    try:
        return int(raw)
    except ValueError as e:
        raise ApiError(400, f"{name}: int flag", "invalid_request") from e


def _canonical_kept_keys(
    raw_kept: Mapping[str, Any], bib_doc: Mapping[str, Any] | None
) -> list[str]:
    entries = (bib_doc or {}).get("entries") or []
    out: list[str] = []
    seen: set[str] = set()
    for k in raw_kept:
        mapped = canonical_bib_lookup(entries, k) if entries else None
        final = mapped or k
        if final not in seen:
            seen.add(final)
            out.append(final)
    return out


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901, PLR0915 -- 单路由包内聚 singleflight 与端点
    """挂载 ``GET /bib``、``GET /refs/meta``、``GET/PUT /refs/kept`` 与 ``GET /refs.bib``。"""
    inflight_bib: dict[str, asyncio.Task[tuple[Path, str]]] = {}
    inflight_meta: dict[str, asyncio.Task[dict[str, Any]]] = {}

    async def _ensure_bib(task_id: str, row: Mapping[str, Any]) -> tuple[Path, str]:
        bib_path = _bib_path(deps, task_id)
        doc, sha = await asyncio.to_thread(_read_bib_file, bib_path)
        if doc is not None and sha is not None:
            return bib_path, sha
        existing = inflight_bib.get(task_id)
        if existing is None or existing.done():

            async def _build() -> tuple[Path, str]:
                try:
                    srcs = _bib_source_paths(deps, task_id, row, bib_path)
                    await asyncio.to_thread(build_bib_json, bib_path, **srcs)
                    return bib_path, await asyncio.to_thread(sha256_file, bib_path)
                finally:
                    inflight_bib.pop(task_id, None)

            existing = asyncio.create_task(_build())
            inflight_bib[task_id] = existing
        return await asyncio.shield(existing)

    async def _load_bib_doc(
        task_id: str, row: Mapping[str, Any]
    ) -> tuple[Path, str, dict[str, Any]]:
        bib_path, sha = await _ensure_bib(task_id, row)
        doc, cur_sha = await asyncio.to_thread(_read_bib_file, bib_path)
        if doc is None or cur_sha is None:
            return (
                bib_path,
                sha,
                {
                    "v": BIB_SCHEMA_VERSION,
                    "source": "none",
                    "has_bib_src": False,
                    "entries": [],
                },
            )
        return bib_path, cur_sha, doc

    @app.get(
        "/api/task/{task_id}/bib",
        responses={200: {"model": BibDoc}},
    )
    async def task_bib_get(
        request: Request, task_id: str, version: str = ""
    ) -> Response:
        """返回权威参考文献索引 ``bib.json``（冷旧任务懒建并单飞，版本不符 409）。"""
        row = deps.get_task(request, task_id)
        bib_path, cur_sha = await _ensure_bib(task_id, row)
        if version and version != cur_sha:
            raise ApiError(
                409,
                f"version mismatch: have {cur_sha[:12]}",
                "version_mismatch",
            )
        if version and version == cur_sha:
            request.state.cache_control = "private, max-age=31536000, immutable"
        return FileResponse(bib_path, media_type="application/json")

    @app.get(
        "/api/task/{task_id}/refs/meta",
        response_model=RefsMetaResponse,
        response_model_exclude_none=True,
    )
    async def task_refs_meta(request: Request, task_id: str) -> dict[str, Any]:
        """按任务单飞批拉 S2（450/批）+ Crossref 兜底元数据（无 400 上限，防负缓存投毒）。"""
        row = deps.get_task(request, task_id)
        _bib_path_p, _sha, bib_doc = await _load_bib_doc(task_id, row)
        entries: list[dict[str, Any]] = bib_doc.get("entries") or []
        if not entries:
            return {"meta": {}, "degraded": False}
        existing = inflight_meta.get(task_id)
        if existing is None or existing.done():

            async def _run() -> dict[str, Any]:
                try:
                    return await _resolve_meta_for_entries(deps, entries)
                finally:
                    inflight_meta.pop(task_id, None)

            existing = asyncio.create_task(_run())
            inflight_meta[task_id] = existing
        return await asyncio.shield(existing)

    @app.get(
        "/api/task/{task_id}/refs/kept",
        response_model=KeptRefsResponse,
    )
    async def refs_kept_list(request: Request, task_id: str) -> dict[str, Any]:
        """返回任务收藏引用键列表（旧前缀键如 ``bib.bib20`` 按 ``bib.json`` 自动映射）。"""
        deps.get_task(request, task_id)
        raw_kept = deps.store.kept.kept_list(task_id)
        bib_doc, _sha = await asyncio.to_thread(
            _read_bib_file, _bib_path(deps, task_id)
        )
        return {"keys": _canonical_kept_keys(raw_kept, bib_doc)}

    @app.put(
        "/api/task/{task_id}/refs/kept",
        response_model=KeptRefStatusResponse,
    )
    async def refs_kept_put(
        request: Request, task_id: str, payload: KeptRefPutRequest
    ) -> dict[str, Any]:
        """幂等写入或取消收藏引用键（复用既有 ``kept_refs`` 表，零数据库迁移）。"""
        deps.get_task(request, task_id)
        if payload.kept:
            deps.store.kept.kept_put(task_id, payload.key, {})
            return {"kept": True}
        deps.store.kept.kept_delete(task_id, payload.key)
        # 同步清理旧格式别名（如 bib.bib20）以防取消收藏后回现
        bib_doc, _sha = await asyncio.to_thread(
            _read_bib_file, _bib_path(deps, task_id)
        )
        entries = (bib_doc or {}).get("entries") or []
        if entries:
            target = canonical_bib_lookup(entries, payload.key) or canon_cite_key(
                payload.key
            )
            for old_key in list(deps.store.kept.kept_list(task_id)):
                if (
                    canonical_bib_lookup(entries, old_key) or canon_cite_key(old_key)
                ) == target:
                    deps.store.kept.kept_delete(task_id, old_key)
        return {"kept": False}

    @app.get("/api/task/{task_id}/refs.bib")
    async def refs_bib(request: Request, task_id: str) -> Response:
        """``.bib`` 导出：基于 ``bib.json`` + 按需原始 ``.bib`` + 远端解析 + 元数据合成（绝不 502）。"""
        row = deps.get_task(request, task_id)
        keys_param = request.query_params.get("keys") or ""
        all_flag = _qint(request, "all")
        download = _qint(request, "download")

        bib_path_p, _sha, bib_doc = await _load_bib_doc(task_id, row)
        entries_list: list[dict[str, Any]] = bib_doc.get("entries") or []
        bib_by_key = {str(e["key"]): e for e in entries_list if e.get("key")}
        raw_kept = deps.store.kept.kept_list(task_id)
        kept_keys = _canonical_kept_keys(raw_kept, bib_doc)

        if keys_param:
            wanted = [k.strip() for k in keys_param.split(",") if k.strip()]
        elif all_flag or not kept_keys:
            wanted = list(bib_by_key)
            for k in kept_keys:
                if k not in bib_by_key:
                    wanted.append(k)
        else:
            wanted = kept_keys
        truncated = len(wanted) > _MAX_REFS
        if truncated:
            wanted = wanted[:_MAX_REFS]

        raw_bib = None
        if bib_doc.get("has_bib_src"):
            srcs = _bib_source_paths(deps, task_id, row, bib_path_p)
            raw_bib = await asyncio.to_thread(
                load_raw_bib,
                base_dir=srcs["base_dir"],
                zh_src_zip=srcs["zh_src_zip"],
                src_tar=srcs["src_tar"],
            )

        meta_by_key = _cached_meta_for(deps, entries_list)
        items = bibexport.plan_items(wanted, bib_by_key, raw_bib, meta_by_key)
        remote_items = [it for it in items if it.verbatim is None and it.remote_worthy]
        remote = (
            await bibexport.resolve_remote(deps.refs_clients.get(), remote_items)
            if remote_items
            else {}
        )
        body, degraded = bibexport.build_bib(
            items,
            remote,
            raw_bib.strings if raw_bib is not None else {},
            truncated=truncated,
        )
        headers = {"X-Refs-Degraded": str(len(degraded))}
        if truncated:
            headers["X-Refs-Truncated"] = "1"
        if download:
            headers["Content-Disposition"] = (
                f'attachment; filename="texlate-{task_id}-refs.bib"'
            )
        return Response(content=body, media_type="text/x-bibtex", headers=headers)
