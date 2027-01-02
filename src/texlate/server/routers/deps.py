"""路由共享依赖 ``AppDeps``（auth 决议、租户取行、配额闸与建行入队）。"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from texlate.arxiv.fetch import DEFAULT_UA
from texlate.core.cache import LruTtlCache
from texlate.core.config import ENV_TRANSLATOR, env_str
from texlate.llm.channels.validate import validate_model
from texlate.llm.gateway.client import AuthError
from texlate.llm.types import DEFAULT_CONCURRENCY
from texlate.server.auth import (
    AuthContext,
    auth_is_ready,
    env_base_url,
    env_model,
    is_loopback_url,
    pinned_auth,
    resolve_auth,
    routed_auth,
)
from texlate.server.http import ApiError, LoopClientPool, options_json_checked
from texlate.server.runner import Secrets, artifact_urls
from texlate.server.schemas.common import TARGET_LANGS
from texlate.server.settings import server_mode
from texlate.server.store import new_task_id, valid_task_id

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    from fastapi import Request

    from texlate.llm.channels import ChannelStore
    from texlate.server.events import EventBus
    from texlate.server.runner import TaskRunner
    from texlate.server.settings import SettingsStore
    from texlate.server.store import Store

#: per-IP 配额兜底桶上限，防换 key 轮转洪泛
_IP_QUOTA_MAX_PEERS = 4096
_AX_API = "https://api.alphaxiv.org"


def _new_discover_client() -> httpx.AsyncClient:
    import httpx  # noqa: PLC0415 -- 重依赖惰性加载

    return httpx.AsyncClient(
        base_url=_AX_API,
        timeout=httpx.Timeout(10.0),
        follow_redirects=True,
        headers={"User-Agent": "texlate-discover"},
    )


def _new_refs_client() -> httpx.AsyncClient:
    import httpx  # noqa: PLC0415 -- 重依赖惰性加载

    return httpx.AsyncClient(
        timeout=httpx.Timeout(15.0),
        follow_redirects=True,
        headers={"User-Agent": "texlate-refs (mailto:texlate@localhost)"},
    )


def _new_arxiv_client() -> httpx.AsyncClient:
    import httpx  # noqa: PLC0415 -- 重依赖惰性加载

    return httpx.AsyncClient(
        timeout=httpx.Timeout(10.0),
        follow_redirects=True,
        headers={"User-Agent": DEFAULT_UA, "Accept": "*/*"},
    )


@dataclass(slots=True)
class AppDeps:
    """路由共享装配与生命周期容器（托管上游 HTTP 客户端池、有界缓存与 per-IP 配额）。"""

    root: Path
    store: Store
    bus: EventBus
    runner: TaskRunner
    settings_store: SettingsStore
    channels_store: ChannelStore
    salt: str
    spool_dir: Path
    babeldoc: str | None
    ip_quota: OrderedDict[str, dict[str, int]] = field(default_factory=OrderedDict)
    task_peer: dict[str, str] = field(default_factory=dict)
    discover_clients: LoopClientPool[httpx.AsyncClient] = field(
        default_factory=lambda: LoopClientPool(_new_discover_client, label="discover")
    )
    refs_clients: LoopClientPool[httpx.AsyncClient] = field(
        default_factory=lambda: LoopClientPool(_new_refs_client, label="refs")
    )
    arxiv_clients: LoopClientPool[httpx.AsyncClient] = field(
        default_factory=lambda: LoopClientPool(
            _new_arxiv_client, label="arxiv_versions"
        )
    )
    discover_feed_cache: LruTtlCache[str, dict[str, Any]] = field(
        default_factory=lambda: LruTtlCache(ttl=600, max_entries=64)
    )
    discover_search_cache: LruTtlCache[str, list[dict[str, Any]]] = field(
        default_factory=lambda: LruTtlCache(ttl=120, max_entries=256)
    )
    discover_overview_cache: LruTtlCache[str, dict[str, Any]] = field(
        default_factory=lambda: LruTtlCache(ttl=1800, max_entries=256)
    )
    discover_og_cache: LruTtlCache[str, tuple[bytes, str]] = field(
        default_factory=lambda: LruTtlCache(ttl=86400, max_entries=64)
    )
    refs_meta_cache: LruTtlCache[str, dict[str, Any]] = field(
        default_factory=lambda: LruTtlCache(ttl=86400, max_entries=4096)
    )
    refs_neg_cache: LruTtlCache[str, dict[str, Any]] = field(
        default_factory=lambda: LruTtlCache(ttl=600, max_entries=2048)
    )
    refs_src_index_cache: LruTtlCache[str, Any] = field(
        default_factory=lambda: LruTtlCache(ttl=600, max_entries=64)
    )
    arxiv_versions_cache: LruTtlCache[str, dict[str, Any]] = field(
        default_factory=lambda: LruTtlCache(ttl=1800, max_entries=256)
    )

    async def aclose(self) -> None:
        """尽力关闭托管的全部上游 HTTP 客户端池。"""
        await self.discover_clients.aclose_all()
        await self.refs_clients.aclose_all()
        await self.arxiv_clients.aclose_all()

    def auth(self, request: Request) -> AuthContext:
        """解析并按请求缓存 ``AuthContext``（失败不缓存）；local 非 header 且无 env 覆盖时走渠道路由。"""
        cached = getattr(request.state, "auth_ctx", None)
        if isinstance(cached, AuthContext):
            return cached
        settings = self.settings_store.load()
        try:
            auth = resolve_auth(
                settings,
                headers=request.headers,
                mode=server_mode(),
                salt=self.salt,
                key_env_lookup=self.channels_store.key_env_for,
            )
        except ValueError as e:
            raise ApiError(400, str(e), "invalid_request") from e
        if (
            auth.source != "header"
            and server_mode() == "local"
            and not (env_base_url() or env_model())
        ):
            routed = self.channels_store.resolve_route()
            if routed is not None:
                auth = routed_auth(
                    routed,
                    settings=auth.settings,
                    mode=server_mode(),
                    salt=self.salt,
                )
        request.state.auth_ctx = auth
        return auth

    def get_task(self, request: Request, task_id: str) -> dict[str, Any]:
        """Id 形态 + 存在 + tenant 隔离三检；不过 → 404。"""
        row = self.store.get(task_id) if valid_task_id(task_id) else None
        if row is None or row["tenant"] != self.auth(request).tenant:
            raise ApiError(404, "task not found", "not_found")
        return row

    def secrets_for(self, request: Request, row: dict[str, Any]) -> Secrets:
        """重决议凭证 → 内存 ``Secrets``（retry/enqueue 用）。"""
        try:
            pinned = self.runner.pinned_secrets(row, headers=request.headers)
        except ValueError as e:
            raise ApiError(400, str(e), "invalid_request") from e
        except AuthError as e:
            raise ApiError(401, str(e), "auth_required") from e
        if pinned is not None:
            return pinned
        return Secrets.from_auth(self.auth(request), model=str(row["model"]))

    def reasoning_effort_for(self, request: Request, model: str) -> str:
        """渠道 + 模型名 → Responses reasoning effort；无渠道/条目 → 空串。"""
        auth = self.auth(request)
        secrets = Secrets.from_auth(auth, model=model)
        return self.runner.reasoning_effort_for(secrets)

    def resolve_model_lang(
        self, request: Request, model_raw: str, lang_raw: str, options: dict[str, Any]
    ) -> tuple[str, str]:
        """解析并校验 ``(model, target_lang)``；空值回落 ``auth(request)`` 快照，非法抛 400。"""
        try:
            if options.get("channel_id"):
                auth = pinned_auth(
                    self.channels_store,
                    options["channel_id"],
                    model_raw,
                    headers=request.headers,
                    settings=self.settings_store.load(),
                )
                # 缓存键、配额与入队必须共用该请求的凭据快照。
                request.state.auth_ctx = auth
            else:
                auth = self.auth(request)
            model = validate_model(model_raw or auth.model)
        except ValueError as e:
            raise ApiError(400, str(e), "invalid_request") from e
        target_lang = lang_raw or str(auth.settings["target_lang"])
        if target_lang not in TARGET_LANGS:
            raise ApiError(
                400, f"target_lang ∈ {sorted(TARGET_LANGS)}", "invalid_request"
            )
        return model, target_lang

    def task_dir(self, task_id: str) -> Path:
        """任务产物目录 ``root/tasks/<task_id>``——单源防各叶手拼漂移。"""
        return self.root / "tasks" / task_id

    async def drop_task_dir(self, task_id: str) -> None:
        """任务目录 rmtree（``ignore_errors``）——GB 级产物树重 I/O 卸出 loop。"""
        await asyncio.to_thread(
            shutil.rmtree, self.task_dir(task_id), ignore_errors=True
        )

    def snapshot(self, task_id: str) -> dict[str, Any]:
        """快照 + 产物 URL 映射——``store.snapshot`` 与 ``artifact_urls`` 的固定组合。"""
        return self.store.snapshot(
            task_id, artifacts=artifact_urls(self.store, task_id)
        )

    def _prune_stale_ip_quota(self, peer: str, bucket: dict[str, int]) -> None:
        """命中超限慢路径时对照数据库清除已不存在的任务条目。"""
        stale = [tid for tid in bucket if self.store.get(tid) is None]
        for tid in stale:
            bucket.pop(tid, None)
            self.task_peer.pop(tid, None)
        if not bucket:
            self.ip_quota.pop(peer, None)

    def check_quota(
        self, auth: AuthContext, incoming_bytes: int, peer: str = ""
    ) -> None:
        """校验租户配额（叠加进程内 per-IP 兜底桶防 key 轮转），超限抛 429。"""
        st = auth.settings
        q_tasks = int(st.get("quota_max_tasks") or 0)
        q_bytes = int(st.get("quota_max_bytes") or 0)
        if not (q_tasks or q_bytes):
            return
        usage = self.store.files.tenant_usage(auth.tenant)
        if q_tasks and usage["tasks"] >= q_tasks:
            raise ApiError(429, f"tenant 任务配额已用尽（{q_tasks}）", "quota_exceeded")
        if q_bytes and usage["bytes"] + incoming_bytes > q_bytes:
            raise ApiError(429, f"tenant 字节配额超限（{q_bytes}B）", "quota_exceeded")
        if not peer:
            return
        bucket = self.ip_quota.get(peer)
        if bucket is None:
            return
        self.ip_quota.move_to_end(peer)
        tasks_over = bool(q_tasks and len(bucket) >= q_tasks)
        bytes_over = bool(q_bytes and sum(bucket.values()) + incoming_bytes > q_bytes)
        if tasks_over or bytes_over:
            self._prune_stale_ip_quota(peer, bucket)
            tasks_over = bool(q_tasks and len(bucket) >= q_tasks)
            bytes_over = bool(
                q_bytes and sum(bucket.values()) + incoming_bytes > q_bytes
            )
        if tasks_over:
            raise ApiError(429, f"同 IP 任务配额已用尽（{q_tasks}）", "quota_exceeded")
        if bytes_over:
            raise ApiError(429, f"同 IP 字节配额超限（{q_bytes}B）", "quota_exceeded")

    def record_ip_quota(self, peer: str, task_id: str, incoming_bytes: int) -> None:
        """在任务落库后登记 per-IP 配额占用，避免被拒或失败建行泄漏配额。"""
        if not peer:
            return
        bucket = self.ip_quota.get(peer)
        if bucket is None:
            if len(self.ip_quota) >= _IP_QUOTA_MAX_PEERS:
                _old_peer, old_bucket = self.ip_quota.popitem(last=False)
                for old_tid in old_bucket:
                    self.task_peer.pop(old_tid, None)
            bucket = {}
            self.ip_quota[peer] = bucket
        else:
            self.ip_quota.move_to_end(peer)
        bucket[task_id] = incoming_bytes
        self.task_peer[task_id] = peer

    def release_ip_quota(self, task_id: str) -> None:
        """任务删除后释放其占用的 per-IP 配额桶条目。"""
        peer = self.task_peer.pop(task_id, None)
        if peer is None:
            return
        bucket = self.ip_quota.get(peer)
        if bucket is None:
            return
        bucket.pop(task_id, None)
        if not bucket:
            self.ip_quota.pop(peer, None)

    def create_and_enqueue(  # noqa: C901, PLR0912, PLR0913 -- dedup/reuse/建行阶梯 + 参数面平铺
        self,
        request: Request,
        *,
        kind: str,
        arxiv_id: str | None,
        source_name: str,
        title: str,
        model: str,
        target_lang: str,
        options: dict[str, Any],
        prefer: str,
        cache_key: str | None,
        task_id: str | None = None,
        incoming_bytes: int = 0,
    ) -> tuple[dict[str, Any], int, dict[str, Any]]:
        """幂等/去重/复用判别后建行入队，返回 ``(row, http_status, extra_body)``。"""
        auth = self.auth(request)
        store = self.store
        mock_env = env_str(ENV_TRANSLATOR) == "mock"
        explicit_mock = mock_env or self.runner.has_translator_factory
        idem = request.headers.get("idempotency-key") or options.get("idempotency_key")
        if idem:
            hit = store.tasks.find_by_idempotency(auth.tenant, str(idem))
            if hit is not None:
                return hit, 202, {"cache": "idempotent"}
            options = {**options, "idempotency_key": str(idem)}
        if cache_key and prefer == "reuse":
            # shared 模式跨租户 dedup 会暴露论文存在性；需要隔离时设 TEXLATE_CACHE_SCOPE=per_key
            active = store.tasks.find_active_by_cache_key(cache_key)
            if active is not None:
                raise ApiError(
                    409,
                    f"active task {active['id']} exists",
                    "duplicate_active",
                    task_id=active["id"],
                )
            # 只可直返本租户完整的任务。其他租户另建行，仍可使用共享段缓存。
            done = store.tasks.find_reusable(cache_key, tenant=auth.tenant)
            if done is not None:
                return done, 200, {"reused": True}
            # needs_auth 不占唯一索引槽，须显式收编以免堆积重复死行
            needs = store.tasks.find_needs_auth_by_cache_key(
                cache_key, tenant=auth.tenant
            )
            if needs is not None:
                return needs, 200, {"reused": True}
        peer = request.client.host if request.client is not None else ""
        self.check_quota(auth, incoming_bytes, peer)
        if mock_env and kind != "share":
            # share 包是真实译文，不可标 mock_run 否则会被踢出 reuse
            options = {**options, "mock_run": 1}
        tid = task_id or new_task_id()
        config = {
            "base_url": auth.base_url,
            "model": model,
            "glossary": str(
                options.get("glossary") or auth.settings.get("glossary") or ""
            ),
            # 取自受信 settings，防调用方伪造术语表根目录
            "glossary_dir": str(auth.settings.get("glossary_dir") or ""),
            "engine": str(options.get("engine") or "auto"),
            "context_guidance": auth.settings.get("context_guidance", True),
            "concurrency": int(
                options.get("concurrency")
                or auth.settings.get("concurrency")
                or DEFAULT_CONCURRENCY
            ),
        }
        if auth.pinned is not None:
            config.update(channel_id=auth.channel_id, dialect=auth.dialect)
            options["reasoning_effort"] = auth.pinned.entry.reasoning_effort
        options_json_checked(options)
        kw: dict[str, Any] = {
            "task_id": tid,
            "kind": kind,
            "target_lang": target_lang,
            "model": model,
            "arxiv_id": arxiv_id,
            "source_name": source_name,
            "title": title,
            "config": config,
            "options": options,
            "auth_source": auth.source,
            "tenant": auth.tenant,
            "cache_key": cache_key,
        }
        try:
            row = store.create_task(**kw)
        except sqlite3.IntegrityError:
            if prefer != "fresh" and cache_key is not None:
                # 并发撞 ACTIVE 唯一索引归一为 duplicate_active
                active = store.tasks.find_active_by_cache_key(cache_key)
                if active is not None:
                    raise ApiError(
                        409,
                        f"active task {active['id']} exists",
                        "duplicate_active",
                        task_id=active["id"],
                    ) from None
                # 查-写窗内持槽行已迁出 ACTIVE，优先收编 needs_auth 行
                needs = store.tasks.find_needs_auth_by_cache_key(
                    cache_key, tenant=auth.tenant
                )
                if needs is not None:
                    return needs, 200, {"reused": True}
                # 其余撞键（如活跃 mock 行或刚删除）放弃 dedup 键新建
                kw["cache_key"] = None
                row = store.create_task(**kw)
            else:
                kw["cache_key"] = None
                row = store.create_task(**kw)
        if peer and (
            int(auth.settings.get("quota_max_tasks") or 0)
            or (int(auth.settings.get("quota_max_bytes") or 0) and incoming_bytes > 0)
        ):
            self.record_ip_quota(peer, str(row["id"]), incoming_bytes)
        if (
            not auth_is_ready(
                auth,
                allow_loopback_keyless=bool(
                    auth.channel_id or is_loopback_url(env_base_url())
                ),
            )
            and not explicit_mock
            and kind != "share"
        ):
            # 缺 key 且非回环显式端点/mock/share 时直接落 needs_auth，防静默回落 mock
            row = store.transition(
                tid, "needs_auth", force=True, message="未配置 API Key"
            )
            return row, 202, {"cache": "miss"}
        self.runner.enqueue(
            tid,
            Secrets.from_auth(auth, model=model),
        )
        return row, 202, {"cache": "miss"}
