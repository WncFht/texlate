"""Server-side DB state bridge, segment cache, and channel-aware translator factory.

Clean L3 helper module for ``server/runner.py`` — zero Mixins, zero ``TaskCtx``,
zero ``def __getattr__``, and zero v1 ``legacy_path`` references.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from texlate.core.config import (
    ENV_COMPILE_TIMEOUT,
    env_float,
    opt_switch,
    translator_mode,
)
from texlate.pipeline.config import (
    DB_TO_PIPE,
    FAILED_DB,
    PIPE_TO_DB,
    auto_glossary_fn,
    chunk_error_code,
    resolve_glossary_path,
)
from texlate.pipeline.share import (
    PIPELINE_VERSION,
    cache_scope,
    glossary_content_hash,
)
from texlate.server._ttlcache import LoopClientPool
from texlate.server.channels import (
    ChannelStore,
    cooldowns,
    credential_for,
    local_model_name,
    wire_model,
)
from texlate.server.settings import (
    COMPILE_TIMEOUT_MAX_S,
    DEFAULT_COMPILE_TIMEOUT_S,
    SettingsStore,
    scrub,
    server_mode,
    validate_model,
)
from texlate.xlat.client import (
    DEFAULT_MODEL,
    AuthError,
    BillingError,
    ChatClient,
    ChatError,
    EndpointNotFoundError,
    normalize_base_url,
    provider_for_url,
)
from texlate.xlat.glossary import LOCAL_GLOSSARY_NAME, Glossary
from texlate.xlat.glossary import _default_user_path as user_glossary_path
from texlate.xlat.pipeline import GatewayTranslator, MockTranslator
from texlate.xlat.prompts import PROMPT_VERSION
from texlate.xlat.state import ChunkRecord, StateStore

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping
    from pathlib import Path

    from texlate.server.settings import AuthContext
    from texlate.server.store import Store
    from texlate.xlat.client import UsageRecord
    from texlate.xlat.pipeline import Translator

log = logging.getLogger(__name__)

FALLBACK_ARM_MAX: Final = 4

#: Stage progress ranges (fetching / parsing / translating / compiling).
PROGRESS: Final[dict[str, tuple[int, int]]] = {
    "fetching": (3, 9),
    "parsing": (9, 25),
    "translating": (25, 85),
    "compiling": (90, 99),
}

#: DB artifact kind <-> HTTP URL kind bidirectional allowlist.
KIND_URL: Final[dict[str, str]] = {
    "src_tar": "src.tar",
    "en_pdf": "en.pdf",
    "zh_pdf": "zh.pdf",
    "dual_pdf": "dual.pdf",
    "dual_json": "dual.json",
    "zh_src_zip": "zh-src.zip",
    "compile_log": "compile.log",
    "md_zip": "md",
    "zh_docx": "zh.docx",
    "zh_epub": "zh.epub",
    "src_html": "src.html",
    "en_html": "en.html",
    "zh_html": "zh.html",
    "share_zip": "share.zip",
}
URL_KIND: Final[dict[str, str]] = {v: k for k, v in KIND_URL.items()}


def env_timeout(name: str, default: float) -> float:
    """Read positive bounded timeout env var (fallback to ``default``)."""
    v = env_float(name, default)
    return v if 0.0 < v <= COMPILE_TIMEOUT_MAX_S else default


COMPILE_TIMEOUT: Final = env_timeout(ENV_COMPILE_TIMEOUT, DEFAULT_COMPILE_TIMEOUT_S)


def artifact_urls(store: Store, task_id: str) -> dict[str, str]:
    """Build ``{db_kind: /api/files/{task_id}/{url_kind}}`` from registered files."""
    return {
        kind: f"/api/files/{task_id}/{KIND_URL.get(kind, kind)}"
        for kind in store.files(task_id)
    }


def scrub_deep(value: Any, api_key: str) -> Any:  # noqa: ANN401
    """Recursively scrub secrets from JSON-serializable payloads."""
    if isinstance(value, str):
        return scrub(value, api_key)
    if isinstance(value, (list, tuple)):
        return [scrub_deep(v, api_key) for v in value]
    if isinstance(value, dict):
        return {scrub_deep(k, api_key): scrub_deep(v, api_key) for k, v in value.items()}
    return value


def translate_progress(done: int, total: int) -> int:
    """Linearly map chunk progress into the translating range (25..85)."""
    lo, hi = PROGRESS["translating"]
    return min(hi, lo + int((hi - lo) * done / max(1, total)))


# ---------------------------------------------------------------- Secrets & RunHandle


@dataclass(slots=True)
class Secrets:
    """In-memory BYOK credentials (never persisted to SQLite or logs)."""

    api_key: str = field(default="", repr=False)
    base_url: str = ""
    model: str = ""
    dialect: str = "auto"
    source: str = "none"
    channel_id: str = ""

    @classmethod
    def from_auth(cls, auth: AuthContext, *, model: str = "") -> Secrets:
        return cls(
            api_key=auth.api_key,
            base_url=auth.base_url,
            model=model,
            dialect=auth.dialect,
            source=auth.source,
            channel_id=auth.channel_id,
        )


@dataclass(frozen=True, slots=True)
class RunContext:
    """Lightweight immutable descriptor passed to ``translator_factory``."""

    task_id: str
    row: dict[str, Any]
    secrets: Secrets
    root: Path
    memo: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- DBStateBridge & SegmentCache


class DBStateBridge:
    """``StateStore`` duck-type backed by SQLite ``chunks`` rows."""

    def __init__(
        self,
        store: Store,
        task_id: str,
        *,
        rows: list[dict[str, Any]] | None = None,
        state_dir: Path | None = None,
    ) -> None:
        self._store = store
        self._task_id = task_id
        self._rows = rows
        self._state_dir = state_dir
        self.buffer: list[ChunkRecord] = []

    def load(self) -> tuple[set[str], dict[str, ChunkRecord]]:
        completed: set[str] = set()
        recs: dict[str, ChunkRecord] = {}
        rows = self._rows if self._rows is not None else self._store.all_chunks(self._task_id)
        for r in rows:
            status = r["status"]
            if status not in DB_TO_PIPE:
                continue
            try:
                attempts = int(r["attempts"])
            except (TypeError, ValueError):
                attempts = 0
            try:
                warnings = json.loads(r["warnings"]) if r.get("warnings") else []
            except (TypeError, ValueError):
                warnings = []
            rec = ChunkRecord(
                chunk_id=r["chunk_id"],
                source=r["src_text"],
                translation=r["translation"] or "",
                status=DB_TO_PIPE[status],
                kind=r["kind"],
                skipped=(status == "fallback_orig"),
                attempts=attempts,
                warnings=warnings,
            )
            recs[rec.chunk_id] = rec
            if status == "ok":
                completed.add(rec.chunk_id)
        return completed, recs

    def record(self, rec: ChunkRecord, *, error: dict[str, Any] | None = None) -> None:
        del error
        self.buffer.append(rec)

    def start(self, total_chunks: int) -> None:
        self._store.update_fields(self._task_id, total_chunks=total_chunks)

    def finish(self) -> None:
        pass

    def save_maps(
        self,
        *,
        chunks_map: object = None,
        placeholders_map: object = None,
        term_dict: object = None,
    ) -> None:
        from texlate.core.fs import atomic_json  # noqa: PLC0415

        out = self._state_dir
        if out is None:
            return
        if chunks_map is not None:
            atomic_json(out / StateStore.CHUNKS_MAP, chunks_map)
        if placeholders_map is not None:
            atomic_json(out / StateStore.PLACEHOLDERS_MAP, placeholders_map)
        if term_dict is not None:
            atomic_json(out / StateStore.GLOSSARY_FILE, term_dict)


class SegmentCache:
    """``translation_cache`` table mapping adapter for ``XlatPipeline(cache=...)``."""

    def __init__(
        self,
        store: Store,
        *,
        prefix: str,
        model: str,
        target_lang: str,
    ) -> None:
        self._store = store
        self._prefix = prefix
        self._model = model
        self._lang = target_lang
        self._pending: dict[str, str] = {}
        self._written: dict[str, str] = {}
        self._pre: dict[str, str] | None = None
        self.hits = 0

    def _full(self, seg_key: str) -> str:
        return f"{self._prefix}:{seg_key}"

    def prewarm(self, seg_keys: Iterable[str]) -> None:
        full = [self._full(k) for k in dict.fromkeys(seg_keys)]
        cut = len(self._prefix) + 1
        self._pre = {k[cut:]: v for k, v in self._store.cache_get_many(full).items()}

    def __contains__(self, seg_key: object) -> bool:
        if not isinstance(seg_key, str):
            return False
        if seg_key in self._pending or seg_key in self._written:
            return True
        if self._pre is not None:
            return seg_key in self._pre
        return self._store.cache_contains(self._full(seg_key))

    def __getitem__(self, seg_key: str) -> str:
        hit = self._pending.get(seg_key)
        if hit is None:
            hit = self._written.get(seg_key)
        if hit is not None:
            self.hits += 1
            return hit
        if self._pre is not None:
            if seg_key not in self._pre:
                raise KeyError(seg_key)
            self._store.count_hit(self._full(seg_key))
            self.hits += 1
            return self._pre[seg_key]
        hit = self._store.cache_get(self._full(seg_key))
        if hit is None:
            raise KeyError(seg_key)
        self.hits += 1
        return hit

    def __setitem__(self, seg_key: str, translation: str) -> None:
        self._pending[seg_key] = translation

    def __delitem__(self, seg_key: str) -> None:
        self._pending.pop(seg_key, None)
        self._written.pop(seg_key, None)
        if self._pre is not None:
            self._pre.pop(seg_key, None)
        self._store.cache_delete(self._full(seg_key))

    def __len__(self) -> int:
        return len(self._pending)

    def drain(self) -> list[tuple[str, str, str, str]]:
        out = [
            (self._full(k), v, self._model, self._lang)
            for k, v in self._pending.items()
        ]
        self._written.update(self._pending)
        self._pending.clear()
        return out

    def repend(self, puts: list[tuple[str, str, str, str]]) -> None:
        cut = len(self._prefix) + 1
        for key, translation, _model, _lang in puts:
            self._pending[key[cut:]] = translation


class NullSegmentCache:
    """No-op segment cache used for mock or ``no_seg_cache`` runs."""

    hits: int = 0

    def prewarm(self, _seg_keys: Iterable[str]) -> None:
        pass

    def __contains__(self, _seg_key: object) -> bool:
        return False

    def __getitem__(self, seg_key: str) -> str:
        raise KeyError(seg_key)

    def __setitem__(self, _seg_key: str, _translation: str) -> None:
        pass

    def __delitem__(self, _seg_key: str) -> None:
        pass

    def __len__(self) -> int:
        return 0

    def drain(self) -> list[tuple[str, str, str, str]]:
        return []

    def repend(self, _puts: list[tuple[str, str, str, str]]) -> None:
        pass


def make_segment_cache(  # noqa: PLR0913
    store: Store,
    *,
    base_dir: Path,
    model: str,
    target_lang: str,
    secrets: Secrets,
    cfg: Mapping[str, Any],
    options: Mapping[str, Any],
    reasoning_effort: str = "",
) -> SegmentCache | NullSegmentCache:
    """Build config-fingerprinted ``SegmentCache`` (or ``NullSegmentCache`` for mock runs)."""
    if options.get("mock_run") or options.get("no_seg_cache"):
        return NullSegmentCache()
    gpath = str(cfg.get("glossary") or options.get("glossary") or "")
    gdir = str(cfg.get("glossary_dir") or "")
    user_layer = resolve_glossary_path(gpath, gdir, base_dir) if gpath else None
    local = base_dir / LOCAL_GLOSSARY_NAME
    local_layer = local if local.is_file() else None
    ghash = glossary_content_hash(
        user_layer=user_layer,
        local_layer=local_layer,
        fallback_user=user_glossary_path(),
    )
    ag = opt_switch(options, "auto_glossary", lambda: False)
    material = (
        f"{model}|{PROMPT_VERSION}|{PIPELINE_VERSION}|{target_lang}|"
        f"{normalize_base_url(secrets.base_url)}|{ghash}|ag={int(ag)}|re={reasoning_effort}"
    )
    prefix = hashlib.sha256(material.encode()).hexdigest()[:16]
    if cache_scope() == "per_key":
        kfp = hashlib.sha256(secrets.api_key.encode()).hexdigest()[:16]
        prefix = f"k{kfp}:{prefix}"
    return SegmentCache(store, prefix=prefix, model=model, target_lang=target_lang)


# ---------------------------------------------------------------- Usage & Translators


def new_usage_meter() -> tuple[dict[str, Any], Callable[[UsageRecord], None]]:
    """Create usage accumulator dict + ``ChatClient.usage_sink`` callback."""
    meter: dict[str, Any] = {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cached_tokens": 0,
        "latency_s": 0.0,
    }

    def sink(rec: UsageRecord) -> None:
        meter["calls"] += 1
        meter["prompt_tokens"] += int(rec.prompt_tokens)
        meter["completion_tokens"] += int(rec.completion_tokens)
        meter["cached_tokens"] += int(getattr(rec, "cached_tokens", 0) or 0)
        meter["latency_s"] += float(rec.latency_s)

    return meter, sink


def translator_clients(tr: object) -> list[ChatClient]:
    """Collect underlying ``ChatClient`` instances from a translator/wrapper."""
    raw = getattr(tr, "clients", None)
    if raw is not None:
        return [c for c in raw if isinstance(c, ChatClient)]
    single = getattr(tr, "client", None)
    return [single] if isinstance(single, ChatClient) else []


async def aclose_clients(clients: Iterable[ChatClient]) -> None:
    """Close all ``ChatClient`` httpx pools safely."""
    for c in clients:
        with contextlib.suppress(Exception):
            await c.aclose()


def _arm_label(tr: object) -> str:
    client = getattr(tr, "client", None)
    return f"{getattr(tr, 'model', '?')}@{getattr(client, 'base_url', '?')}"


def _arm_could_help(frm: object, to: object, e: ChatError) -> bool:
    if e.retryable:
        return True
    if getattr(frm, "client", None) is getattr(to, "client", None):
        return False
    return isinstance(e, (AuthError, BillingError, EndpointNotFoundError))


class FallbackTranslator:
    """Multi-arm failover translator (primary -> retry_model -> channel arms)."""

    def __init__(
        self,
        primary: GatewayTranslator,
        fallbacks: list[GatewayTranslator],
        *,
        on_switch: Callable[[GatewayTranslator, GatewayTranslator, ChatError], None]
        | None = None,
        on_error: Callable[[GatewayTranslator, ChatError], None] | None = None,
        on_served: Callable[[GatewayTranslator], None] | None = None,
    ) -> None:
        self._primary = primary
        self._fallbacks = list(fallbacks)
        self._on_switch = on_switch
        self._on_error = on_error
        self._on_served = on_served
        self.client = getattr(primary, "client", None)
        self.model = primary.model

    @property
    def clients(self) -> list[object]:
        out: list[object] = []
        for tr in (self._primary, *self._fallbacks):
            c = getattr(tr, "client", None)
            if c is not None and all(c is not seen for seen in out):
                out.append(c)
        return out

    async def translate(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
    ) -> str:
        arms = [self._primary, *self._fallbacks]
        for idx, tr in enumerate(arms):
            try:
                out = await tr.translate(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                )
            except ChatError as e:
                if self._on_error is not None:
                    self._on_error(tr, e)
                nxt = arms[idx + 1] if idx + 1 < len(arms) else None
                if nxt is None or not _arm_could_help(tr, nxt, e):
                    raise
                log.warning(
                    "fallback: %s failed (%s) -> %s", _arm_label(tr), e, _arm_label(nxt)
                )
                if self._on_switch is not None:
                    self._on_switch(tr, nxt, e)
            else:
                if idx > 0 and self._on_served is not None:
                    self._on_served(tr)
                return out
        msg = "unreachable"
        raise ChatError(msg)  # pragma: no cover


class PerCallTranslator:
    """Loop-scoped ``ChatClient`` pool translator (for ``LlmFixer`` and native async doc runs)."""

    def __init__(  # noqa: PLR0913
        self,
        base_url: str,
        api_key: str,
        model: str,
        sink: Callable[[UsageRecord], None],
        *,
        retry_model: str = "",
        dialect: str = "auto",
        channel_id: str = "",
        limits: tuple[tuple[str, int | None], ...] = (),
        reasoning_effort: str = "",
        auto_glossary_fn: Callable[[list[str]], Awaitable[dict[str, str]]]
        | None = None,
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._model = model
        self.model = model
        self._retry_model = retry_model
        self._dialect = dialect
        self._channel_id = channel_id
        self._limits = limits
        self._reasoning_effort = reasoning_effort
        self.auto_glossary_fn = auto_glossary_fn
        self._sink = sink
        self._pool: LoopClientPool[ChatClient] = LoopClientPool(
            self._make_client, label="per-call"
        )

    @property
    def clients(self) -> list[ChatClient]:
        return self._pool.live()

    def _make_client(self) -> ChatClient:
        return ChatClient(
            self._base_url,
            self._api_key,
            usage_sink=self._sink,
            dialect=self._dialect,
        )

    async def aclose(self) -> None:
        await self._pool.aclose_current()

    async def translate(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
    ) -> str:
        client = self._pool.get()
        primary = GatewayTranslator(
            client,
            self._model,
            channel_id=self._channel_id,
            limits=self._limits,
            reasoning_effort=self._reasoning_effort,
            auto_glossary_fn=self.auto_glossary_fn,
        )
        try:
            return await primary.translate(
                system=system,
                user=user,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
        except ChatError as e:
            if not self._retry_model or not e.retryable:
                raise
            log.warning(
                "retry_model: primary %s failed (%s) -> %s",
                self._model,
                e,
                self._retry_model,
            )
        return await GatewayTranslator(
            client,
            self._retry_model,
            channel_id=self._channel_id,
            limits=self._limits,
            reasoning_effort=self._reasoning_effort,
        ).translate(
            system=system,
            user=user,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )


def channel_of(
    data_dir: Path, secrets: Secrets
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve ``(channel_dict, model_entry)`` from v2 ``channels.json`` (never reads legacy_path)."""
    cstore = ChannelStore(data_dir)
    if not cstore.path.is_file():
        return None, None
    channels = cstore.load()["channels"]
    cid = str(secrets.channel_id or "")
    ch = next((c for c in channels if c["id"] == cid), None) if cid else None
    if ch is None:
        url = normalize_base_url(secrets.base_url)
        ch = next(
            (c for c in channels if normalize_base_url(str(c["base_url"])) == url),
            None,
        )
    if ch is None:
        return None, None
    model = str(secrets.model or "")
    entry = next((e for e in ch["models"] if wire_model(e) == model), None) or next(
        (e for e in ch["models"] if local_model_name(e) == model), None
    )
    return ch, entry


def _scope_limits(
    ch: dict[str, Any] | None,
    entry: dict[str, Any] | None,
    wire: str,
    gcap: int,
) -> tuple[tuple[str, int | None], ...]:
    scopes: list[tuple[str, int | None]] = []
    if gcap > 0:
        scopes.append(("global", gcap))
    if ch is not None:
        cap = ch.get("max_concurrency")
        if cap:
            scopes.append((f"ch:{ch['id']}", int(cap)))
        if entry is not None and entry.get("max_concurrency"):
            scopes.append((f"ch:{ch['id']}:{wire}", int(entry["max_concurrency"])))
    return tuple(scopes)


def _channel_arms(  # noqa: C901 -- channel fallback priority ordering
    data_dir: Path,
    secrets: Secrets,
    client: ChatClient,
    exclude: set[str],
    gcap: int,
) -> list[GatewayTranslator]:
    if secrets.source == "header" or server_mode() != "local":
        return []
    cstore = ChannelStore(data_dir)
    if not cstore.path.is_file():
        return []
    channels = sorted(
        (c for c in cstore.load()["channels"] if c.get("enabled")),
        key=lambda c: -int(c["priority"]),
    )
    active_id = str(secrets.channel_id or "")
    active_url = normalize_base_url(secrets.base_url)

    def _is_active(ch: dict[str, Any]) -> bool:
        if active_id:
            return str(ch["id"]) == active_id
        return normalize_base_url(str(ch["base_url"])) == active_url

    arms: list[GatewayTranslator] = []
    for ch in channels:
        if not _is_active(ch) or cooldowns.is_cooled(ch["id"], ""):
            continue
        for entry in ch["models"]:
            if not entry.get("enabled"):
                continue
            wire = wire_model(entry)
            if wire in exclude or cooldowns.is_cooled(ch["id"], wire):
                continue
            exclude.add(wire)
            arms.append(
                GatewayTranslator(
                    client,
                    wire,
                    channel_id=str(ch["id"]),
                    limits=_scope_limits(ch, entry, wire, gcap),
                    reasoning_effort=str(entry.get("reasoning_effort") or ""),
                )
            )
    for ch in channels:
        if _is_active(ch) or cooldowns.is_cooled(ch["id"], ""):
            continue
        entry = next((e for e in ch["models"] if e.get("enabled")), None)
        if entry is None:
            continue
        wire = wire_model(entry)
        if cooldowns.is_cooled(ch["id"], wire):
            continue
        base_url = str(ch["base_url"])
        key, _src = credential_for(ch)
        if not key and provider_for_url(base_url) != "gateway":
            continue
        arm_client = ChatClient(base_url, key, dialect=str(ch["protocol"] or "auto"))
        arms.append(
            GatewayTranslator(
                arm_client,
                wire,
                channel_id=str(ch["id"]),
                limits=_scope_limits(ch, entry, wire, gcap),
                reasoning_effort=str(entry.get("reasoning_effort") or ""),
            )
        )
    return arms


def ephemeral_auto_glossary_fn(
    run_ctx: RunContext,
    options: Mapping[str, Any],
    *,
    sink: Callable[[UsageRecord], None],
    model: str,
    reasoning_effort: str = "",
) -> Callable[[list[str]], Awaitable[dict[str, str]]] | None:
    """Build lazy ephemeral-client ``auto_glossary_fn`` for ``PerCallTranslator``.

    Opens a short-lived ``ChatClient(..., usage_sink=sink)`` on demand inside the
    active event loop and caches extracted terms in ``run_ctx.memo["autogloss_terms"]``.
    """
    if not opt_switch(options, "auto_glossary", lambda: False):
        return None
    base_url = run_ctx.secrets.base_url
    api_key = run_ctx.secrets.api_key
    dialect = run_ctx.secrets.dialect
    memo = run_ctx.memo

    async def _fn(texts: list[str]) -> dict[str, str]:
        from texlate.xlat.autogloss import extract_terms  # noqa: PLC0415

        if "autogloss_terms" not in memo:
            async with ChatClient(
                base_url,
                api_key,
                usage_sink=sink,
                dialect=dialect,
            ) as tmp_client:
                memo["autogloss_terms"] = await extract_terms(
                    texts,
                    tmp_client,
                    model=model,
                    reasoning_effort=reasoning_effort,
                )
        return memo["autogloss_terms"]

    return _fn


def resolve_translator(  # noqa: C901, PLR0913 -- translator resolution policy
    *,
    data_dir: Path,
    run_ctx: RunContext,
    options: Mapping[str, Any],
    translator_factory: Callable[[RunContext], Translator] | None = None,
    sink: Callable[[UsageRecord], None] | None = None,
    retry: bool = True,
    on_warning: Callable[[str, str], None] | None = None,
    on_served: Callable[[str], None] | None = None,
) -> Translator:
    """Resolve ``Translator``: injected factory -> mock env -> channel gateway -> AuthError."""
    if translator_factory is not None:
        return translator_factory(run_ctx)
    force = translator_mode()
    if force == "mock":
        return MockTranslator()
    secrets = run_ctx.secrets
    if force != "gateway" and not secrets.api_key:
        if on_warning is not None:
            on_warning("mock_translator", "未配置 API key——翻译中止（请配置 key 后重试）")
        msg = "未配置 API key——请在设置页或 X-Texlate-Key 头提供"
        raise AuthError(msg)

    model = secrets.model or DEFAULT_MODEL
    retry_model = ""
    if retry:
        rm = str(options.get("retry_model") or "").strip()
        if rm and rm != model:
            try:
                retry_model = validate_model(rm)
            except ValueError:
                if on_warning is not None:
                    on_warning("retry_model", f"options.retry_model {rm!r} 非法，忽略")
    ch, ch_entry = channel_of(data_dir, secrets)
    cid = str(ch["id"]) if ch is not None else ""
    gcap = int(SettingsStore(data_dir).load().get("concurrency") or 0)
    limits = _scope_limits(ch, ch_entry, model, gcap)
    effort = str((ch_entry or {}).get("reasoning_effort") or "")

    if sink is not None:
        return PerCallTranslator(
            secrets.base_url,
            secrets.api_key,
            model,
            sink,
            retry_model=retry_model,
            dialect=secrets.dialect,
            channel_id=cid,
            limits=limits,
            reasoning_effort=effort,
            auto_glossary_fn=ephemeral_auto_glossary_fn(
                run_ctx,
                options,
                sink=sink,
                model=model,
                reasoning_effort=effort,
            ),
        )

    client = ChatClient(secrets.base_url, secrets.api_key, dialect=secrets.dialect)
    primary = GatewayTranslator(
        client,
        model,
        channel_id=cid,
        limits=limits,
        reasoning_effort=effort,
    )
    arms: list[GatewayTranslator] = []
    if retry:
        if retry_model:
            rentry = (
                next((e for e in ch["models"] if wire_model(e) == retry_model), None)
                if ch is not None
                else None
            )
            arms.append(
                GatewayTranslator(
                    client,
                    retry_model,
                    channel_id=cid,
                    limits=_scope_limits(ch, rentry, retry_model, gcap),
                    reasoning_effort=str((rentry or {}).get("reasoning_effort") or ""),
                )
            )
        arms.extend(
            _channel_arms(data_dir, secrets, client, exclude={model, retry_model}, gcap=gcap)
        )

    seen_switches: set[str] = set()

    def _on_switch(frm: GatewayTranslator, to: GatewayTranslator, e: ChatError) -> None:
        to_url = str(getattr(getattr(to, "client", None), "base_url", "") or "")
        if to_url in seen_switches:
            return
        seen_switches.add(to_url)
        frm_url = str(getattr(getattr(frm, "client", None), "base_url", "") or "")
        if on_warning is not None:
            on_warning(
                "channel_fallback",
                f"翻译回退：{frm.model}@{frm_url} 失败"
                f"（{type(e).__name__} status={e.status}）→ {to.model}@{to_url}",
            )

    def _on_served(arm: GatewayTranslator) -> None:
        if on_served is not None:
            on_served(_arm_label(arm))

    return FallbackTranslator(
        primary,
        arms[:FALLBACK_ARM_MAX],
        on_switch=_on_switch,
        on_error=lambda arm, e: cooldowns.mark_error(arm.channel_id, arm.model, e),
        on_served=_on_served,
    )


def load_task_glossary(
    base_dir: Path,
    cfg: Mapping[str, Any],
    options: Mapping[str, Any],
    *,
    on_warning: Callable[[str, str], None] | None = None,
) -> Glossary | None:
    """Load task glossary respecting confined relative path + local layer + categories."""
    gpath = str(cfg.get("glossary") or options.get("glossary") or "")
    gdir = str(cfg.get("glossary_dir") or "")
    user_path: Path | None = None
    if gpath:
        user_path = resolve_glossary_path(gpath, gdir, base_dir)
        if user_path is None and on_warning is not None:
            on_warning("glossary_rejected", f"glossary 不在允许根内或不存在: {gpath!r}")
    local = base_dir / LOCAL_GLOSSARY_NAME
    local_path = local if local.is_file() else None
    raw_cats = options.get("arxiv_categories")
    cats = [c for c in raw_cats if isinstance(c, str)] if isinstance(raw_cats, list) else []
    try:
        if user_path is not None:
            return Glossary.load(user_path=user_path, local_path=local_path, categories=cats)
        return Glossary.load(local_path=local_path, categories=cats)
    except Exception:  # noqa: BLE001
        return None


def make_auto_glossary_fn(
    options: Mapping[str, Any],
    clients: list[ChatClient],
    model: str,
    memo: dict[str, Any],
    reasoning_effort: str = "",
) -> Callable[[list[str]], Awaitable[dict[str, str]]] | None:
    """Wire ``auto_glossary`` when enabled in options and a ``ChatClient`` exists."""
    if not opt_switch(options, "auto_glossary", lambda: False) or not clients:
        return None
    return auto_glossary_fn(
        clients[0], model, memo, "autogloss_terms", reasoning_effort=reasoning_effort
    )


def flush_chunk_updates(  # noqa: PLR0913, PLR0917 -- explicit store/cache bridge
    store: Store,
    task_id: str,
    state: DBStateBridge,
    cache: SegmentCache | NullSegmentCache,
    status_map: dict[str, str],
    tokens_est: int,
) -> dict[str, int] | None:
    """Flush buffered chunk results + segment cache puts in a single SQLite transaction."""
    if not state.buffer:
        return None
    updates: list[tuple[str, dict[str, Any]]] = []
    for rec in state.buffer:
        db_status = PIPE_TO_DB.get(rec.status, "failed")
        status_map[rec.chunk_id] = db_status
        updates.append(
            (
                rec.chunk_id,
                {
                    "status": db_status,
                    "translation": rec.translation,
                    "error_code": chunk_error_code(rec),
                    "warnings": (
                        json.dumps(rec.warnings, ensure_ascii=False)
                        if rec.warnings
                        else None
                    ),
                    "attempts": rec.attempts,
                },
            )
        )
    n_done = sum(v in DB_TO_PIPE for v in status_map.values())
    n_failed = sum(v in FAILED_DB for v in status_map.values())
    counts = {
        "total": len(status_map),
        "done": n_done,
        "cached": cache.hits,
        "failed": n_failed,
        "tokens": tokens_est,
        "progress": translate_progress(n_done, len(status_map)),
    }
    puts = cache.drain()
    try:
        store.flush_chunk_batch(task_id, updates, puts, counts)
    except Exception:
        cache.repend(puts)
        raise
    state.buffer = []
    return counts


__all__ = [
    "COMPILE_TIMEOUT",
    "FALLBACK_ARM_MAX",
    "KIND_URL",
    "PROGRESS",
    "URL_KIND",
    "DBStateBridge",
    "FallbackTranslator",
    "NullSegmentCache",
    "PerCallTranslator",
    "RunContext",
    "Secrets",
    "SegmentCache",
    "aclose_clients",
    "artifact_urls",
    "channel_of",
    "env_timeout",
    "flush_chunk_updates",
    "load_task_glossary",
    "make_auto_glossary_fn",
    "make_segment_cache",
    "new_usage_meter",
    "resolve_translator",
    "scrub_deep",
    "translate_progress",
    "translator_clients",
]
