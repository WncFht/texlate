"""alphaXiv 公共只读代理路由（feed / 搜索 / 导读 / OG 卡，规避浏览器 CORS）。"""

from __future__ import annotations

import logging
import re
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from texlate.arxiv.id import try_canon
from texlate.server.http import ApiError
from texlate.server.schemas.discover import (
    FEED_INTERVALS,
    FEED_SORTS,
    DiscoverFeedResponse,
    DiscoverHit,
    DiscoverOverviewResponse,
)

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps

log = logging.getLogger(__name__)

_FEED_SORTS = frozenset(FEED_SORTS)
_FEED_INTERVALS = frozenset(FEED_INTERVALS)
_SEARCH_Q_MAX = 200
_PVID_RE = re.compile(r"[A-Za-z0-9._-]+")
_OG_MAX_BYTES = 4 * 1024 * 1024


async def _ax_get(
    client: httpx.AsyncClient, path: str, params: dict[str, Any] | None = None
) -> httpx.Response:
    """上游 GET：网络层失败一律 502 ``discover_upstream``；HTTP 状态留给调用方判定。"""
    import httpx  # noqa: PLC0415 -- 重依赖惰性加载

    try:
        return await client.get(path, params=params)
    except httpx.HTTPError as e:
        raise ApiError(502, f"alphaxiv upstream: {e}", "discover_upstream") from e


def _check_2xx(resp: httpx.Response, what: str) -> None:
    """上游非 200 → 502（404 语义由调用方在调本函数前自行拦截）。"""
    if resp.status_code != HTTPStatus.OK:
        raise ApiError(502, f"alphaxiv {what}: {resp.status_code}", "discover_upstream")


def _ax_json[T](resp: httpx.Response, what: str, expect: type[T]) -> T:
    """解析上游 JSON 并校验顶层类型；异常体统一返回 502 ``discover_upstream``。"""
    try:
        data = resp.json()
    except (TypeError, ValueError) as e:
        raise ApiError(
            502, f"alphaxiv {what}: bad json: {e}", "discover_upstream"
        ) from e
    if not isinstance(data, expect):
        raise ApiError(
            502,
            f"alphaxiv {what}: expect {expect.__name__}, got {type(data).__name__}",
            "discover_upstream",
        )
    return data


def _checked_arxiv_id(raw: str) -> str:
    """归一化并校验 arXiv id（保留 ``vN`` 版本后缀）。"""
    cid = try_canon(raw)
    if cid is None:
        raise ApiError(400, f"bad arxiv id {raw!r}", "invalid_request")
    return str(cid)


def _translation_done(translations: dict[str, Any], lang: str) -> bool:
    """安全读取 ``translations[lang].state == 'done'``，容忍非 dict 脏值。"""
    entry = translations.get(lang)
    return isinstance(entry, dict) and entry.get("state") == "done"


async def _fetch_overview(client: httpx.AsyncClient, aid: str) -> dict[str, Any] | None:
    """legacy→pvid→status→zh 优先/en 兜底三步链；任一 404/未生成 → ``None``。"""
    resp = await _ax_get(client, f"/papers/v3/legacy/{aid}")
    if resp.status_code == HTTPStatus.NOT_FOUND:
        return None
    _check_2xx(resp, "legacy")
    try:
        pvid = _ax_json(resp, "legacy", dict)["paper"]["paper_version"]["id"]
    except (KeyError, TypeError) as e:
        raise ApiError(
            502, f"alphaxiv legacy 形状异常：{e}", "discover_upstream"
        ) from e
    if not isinstance(pvid, str) or not _PVID_RE.fullmatch(pvid) or ".." in pvid:
        raise ApiError(
            502, f"alphaxiv legacy 形状异常：bad pvid {pvid!r}", "discover_upstream"
        )
    resp = await _ax_get(client, f"/papers/v3/{pvid}/overview/status")
    if resp.status_code == HTTPStatus.NOT_FOUND:
        return None
    _check_2xx(resp, "overview/status")
    status = _ax_json(resp, "overview/status", dict)
    translations = status.get("translations") or {}
    if not isinstance(translations, dict):
        translations = {}
    zh_done = _translation_done(translations, "zh")
    en_done = _translation_done(translations, "en") or status.get("state") == "done"
    lang = "zh" if zh_done else "en" if en_done else ""
    if not lang:
        return None
    resp = await _ax_get(client, f"/papers/v3/{pvid}/overview/{lang}")
    if resp.status_code == HTTPStatus.NOT_FOUND:
        return None
    _check_2xx(resp, "overview")
    ov = _ax_json(resp, "overview", dict)
    return {
        "available": True,
        "lang": lang,
        "arxiv_id": aid,
        "alphaxiv_url": f"https://www.alphaxiv.org/abs/{aid}",
        "title": ov.get("title"),
        "abstract": ov.get("abstract"),
        "summary": ov.get("summary"),
        "overview": ov.get("overview"),
        "citations": ov.get("citations"),
    }


def _card(paper: dict[str, Any]) -> dict[str, Any]:
    """仅传递榜单卡片需要的字段，避免下发整份作者和机构数据。"""
    fields = (
        "id",
        "universal_paper_id",
        "canonical_id",
        "title",
        "image_url",
        "github_stars",
        "publication_date",
    )
    card = {k: paper[k] for k in fields if k in paper}
    summary = paper.get("paper_summary")
    if not isinstance(summary, dict):
        summary = {}
    card["feed_description"] = (
        paper.get("feed_description")
        or summary.get("feedDescription")
        or summary.get("summary")
        or ""
    )
    metrics = paper.get("metrics")
    if isinstance(metrics, dict) and "visits_count" in metrics:
        card["metrics"] = {"visits_count": metrics["visits_count"]}
    return card


_OG_MEDIA_RE = re.compile(r"image/[a-z0-9.+-]+")


def _og_payload(resp: httpx.Response) -> tuple[bytes, str]:
    """校验 OG 上游响应媒体类型（``image/*``）与 4MB 体积上限。"""
    media_type = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if not _OG_MEDIA_RE.fullmatch(media_type):
        raise ApiError(
            502,
            f"alphaxiv open-graph: bad content-type {media_type!r}",
            "discover_upstream",
        )
    content = resp.content
    if len(content) > _OG_MAX_BYTES:
        raise ApiError(
            502,
            "alphaxiv open-graph: response too large",
            "discover_upstream",
        )
    return content, media_type


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901 -- 嵌套端点分支计入
    """挂载 discover 端点（全是只读 GET，不占配额/租户面）。"""

    @app.get(
        "/api/discover/feed",
        response_model=DiscoverFeedResponse,
        response_model_exclude_none=True,
    )
    async def discover_feed(
        sort: str = "Hot",
        interval: str = "7 Days",
        page: int = 1,
        page_size: int = 12,
        *,
        compact: bool = False,
    ) -> JSONResponse:
        """返回榜单原始数据，compact 模式仅返回卡片使用的字段。"""
        if sort not in _FEED_SORTS:
            raise ApiError(400, f"sort ∈ {sorted(_FEED_SORTS)}", "invalid_request")
        if interval not in _FEED_INTERVALS:
            raise ApiError(
                400, f"interval ∈ {sorted(_FEED_INTERVALS)}", "invalid_request"
            )
        page = max(1, min(100, page))
        page_size = max(1, min(30, page_size))
        key = f"{sort}|{interval}|{page}|{page_size}"
        cached = deps.discover_feed_cache.get(key)
        if cached is None:
            resp = await _ax_get(
                deps.discover_clients.get(),
                "/papers/v3/feed",
                params={
                    "sort": sort,
                    "interval": interval,
                    "pageNum": str(page - 1),
                    "pageSize": str(page_size),
                },
            )
            _check_2xx(resp, "feed")
            cached = _ax_json(resp, "feed", dict)
            deps.discover_feed_cache.put(key, cached)
        papers = cached.get("papers")
        if compact:
            return JSONResponse(
                content={
                    "page": page,
                    "papers": (
                        [_card(p) for p in papers if isinstance(p, dict)]
                        if isinstance(papers, list)
                        else []
                    ),
                }
            )
        return JSONResponse(content=cached)

    @app.get(
        "/api/discover/search",
        response_model=list[DiscoverHit],
        response_model_exclude_none=True,
    )
    async def discover_search(q: str = "") -> JSONResponse:
        """快搜建议代理（``search/v2/paper/fast``，``{paperId,title,snippet,link}`` 列表）。"""
        q = q.strip()
        if not q or len(q) > _SEARCH_Q_MAX:
            raise ApiError(400, f"q 须为 1–{_SEARCH_Q_MAX} 字符", "invalid_request")
        cached = deps.discover_search_cache.get(q)
        if cached is not None:
            return JSONResponse(content=cached)
        resp = await _ax_get(
            deps.discover_clients.get(),
            "/search/v2/paper/fast",
            params={"q": q, "includePrivate": "false"},
        )
        _check_2xx(resp, "search")
        body: list[dict[str, Any]] = _ax_json(resp, "search", list)
        deps.discover_search_cache.put(q, body)
        return JSONResponse(content=body)

    @app.get(
        "/api/discover/overview/{arxiv_id:path}",
        response_model=DiscoverOverviewResponse,
        response_model_exclude_none=True,
    )
    async def discover_overview(arxiv_id: str) -> JSONResponse:
        """机会型 AI 导读（zh 优先/en 兜底）。

        未收录或未生成 → ``{"available": false}``（非错误，前端静默隐藏）。
        回包裁掉 ``intermediateReport``（25KB 纯英文中间件，非用户内容）。
        """
        aid = _checked_arxiv_id(arxiv_id)
        cached = deps.discover_overview_cache.get(aid)
        if cached is not None:
            return JSONResponse(content=cached)
        body = await _fetch_overview(deps.discover_clients.get(), aid)
        body = (
            {"available": False}
            if body is None
            else {k: v for k, v in body.items() if v is not None}
        )
        # 缓存负结果，防止未收录论文每次打穿三步上游链
        deps.discover_overview_cache.put(aid, body)
        return JSONResponse(content=body)

    @app.get("/api/discover/og/{arxiv_id:path}")
    async def discover_og(request: Request, arxiv_id: str) -> Response:
        """OG 分享卡 PNG 代理（``open-graph/v1/paper/{id}``，任意 id 实时渲染）。"""
        aid = _checked_arxiv_id(arxiv_id)
        cached = deps.discover_og_cache.get(aid)
        if cached is None:
            resp = await _ax_get(
                deps.discover_clients.get(), f"/open-graph/v1/paper/{aid}"
            )
            if resp.status_code == HTTPStatus.NOT_FOUND:
                raise ApiError(404, "og not available", "not_found")
            _check_2xx(resp, "open-graph")
            cached = _og_payload(resp)
            deps.discover_og_cache.put(aid, cached)
        body, media_type = cached
        # 渲染图按 id 稳定，允许私有缓存 1 天
        request.state.cache_control = "private, max-age=86400"
        return Response(content=body, media_type=media_type)
