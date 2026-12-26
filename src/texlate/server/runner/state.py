"""Runner state primitives: credentials, DB chunk bridge, segment cache, and artifact helpers."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from texlate.arxiv.fetch import normalize_arxiv_id
from texlate.core.config import ENV_COMPILE_TIMEOUT, env_float, opt_switch
from texlate.pipeline.config import (
    DB_TO_PIPE,
    FAILED_DB,
    PIPE_TO_DB,
    chunk_error_code,
    resolve_glossary_layers,
    row_json,
)
from texlate.pipeline.share import (
    PIPELINE_VERSION,
    cache_scope,
    glossary_content_hash,
    share_manifest,
)
from texlate.server.logredact import scrub
from texlate.server.schemas.common import KIND_URL, URL_KIND
from texlate.server.settings import (
    COMPILE_TIMEOUT_MAX_S,
    DEFAULT_COMPILE_TIMEOUT_S,
)
from texlate.xlat.client import normalize_base_url
from texlate.xlat.glossary import _default_user_path as user_glossary_path
from texlate.xlat.prompts import PROMPT_VERSION
from texlate.xlat.state import ChunkRecord, StateStore

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from texlate.server.auth import AuthContext
    from texlate.server.store import Store

#: Stage progress ranges (fetching / parsing / translating / compiling).
PROGRESS: Final[dict[str, tuple[int, int]]] = {
    "fetching": (3, 9),
    "parsing": (9, 25),
    "translating": (25, 85),
    "compiling": (90, 99),
}


def env_timeout(name: str, default: float) -> float:
    """Read positive bounded timeout env var (fallback to ``default``)."""
    v = env_float(name, default)
    return v if 0.0 < v <= COMPILE_TIMEOUT_MAX_S else default


COMPILE_TIMEOUT: Final = env_timeout(ENV_COMPILE_TIMEOUT, DEFAULT_COMPILE_TIMEOUT_S)


def file_meta(path: Path) -> tuple[int, str]:
    """Return ``(byte_length, sha256_hex)`` for a file on disk."""
    blob = path.read_bytes()
    return len(blob), hashlib.sha256(blob).hexdigest()


def artifact_urls(store: Store, task_id: str) -> dict[str, str]:
    """Build ``{db_kind: /api/files/{task_id}/{url_kind}}`` from registered files."""
    return {
        kind: f"/api/files/{task_id}/{KIND_URL.get(kind, kind)}"
        for kind in store.files.list_files(task_id)
    }


def scrub_deep(value: Any, api_key: str) -> Any:  # noqa: ANN401
    """Recursively scrub secrets from JSON-serializable payloads."""
    if isinstance(value, str):
        return scrub(value, api_key)
    if isinstance(value, (list, tuple)):
        return [scrub_deep(v, api_key) for v in value]
    if isinstance(value, dict):
        return {
            scrub_deep(k, api_key): scrub_deep(v, api_key) for k, v in value.items()
        }
    return value


def translate_progress(done: int, total: int) -> int:
    """Linearly map chunk progress into the translating range (25..85)."""
    lo, hi = PROGRESS["translating"]
    return min(hi, lo + int((hi - lo) * done / max(1, total)))


def share_pack_manifest_for_row(
    task_root: Path, row: Mapping[str, Any]
) -> dict[str, object] | None:
    """Derive 7-part share manifest dict from a task DB row and ``base/`` glossary layers."""
    base, ver = normalize_arxiv_id(str(row.get("arxiv_id") or ""))
    if not base:
        return None
    cfg = row_json(row, "config_json")
    opts = row_json(row, "options_json")
    base_dir = task_root / "base"
    gpath = str(cfg.get("glossary") or opts.get("glossary") or "")
    gdir = str(cfg.get("glossary_dir") or "")
    user_layer, local_layer, _rejected = resolve_glossary_layers(
        base_dir, gpath=gpath, gdir=gdir, confined=True
    )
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
    """Resolve ``{zh-src.zip, zh.pdf, dual.json}`` from ``store.files.list_files(task_id)``."""
    files = store.files.list_files(task_id)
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


# ---------------------------------------------------------------- Secrets & RunContext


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
        """Build ``Secrets`` from resolved ``AuthContext``."""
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
        """Bind bridge to ``store`` and ``task_id``."""
        self._store = store
        self._task_id = task_id
        self._rows = rows
        self._state_dir = state_dir
        self.buffer: list[ChunkRecord] = []

    def load(self) -> tuple[set[str], dict[str, ChunkRecord]]:
        """Load persisted chunk status rows into ``(completed_ids, records)``."""
        completed: set[str] = set()
        recs: dict[str, ChunkRecord] = {}
        rows = (
            self._rows
            if self._rows is not None
            else self._store.all_chunks(self._task_id)
        )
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
        """Buffer a chunk result for the next batch flush."""
        del error
        self.buffer.append(rec)

    def start(self, total_chunks: int) -> None:
        """Persist total chunk count at translation start."""
        self._store.tasks.update_fields(self._task_id, total_chunks=total_chunks)

    def finish(self) -> None:
        """No-op hook satisfying ``StateStore`` protocol."""

    def save_maps(
        self,
        *,
        chunks_map: object = None,
        placeholders_map: object = None,
        term_dict: object = None,
    ) -> None:
        """Persist optional diagnostic maps into ``state_dir``."""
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
        """Initialize segment cache scoped to ``prefix``."""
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
        """Batch-fetch candidate keys in one SQLite pass."""
        full = [self._full(k) for k in dict.fromkeys(seg_keys)]
        cut = len(self._prefix) + 1
        self._pre = {
            k[cut:]: v for k, v in self._store.cache.cache_get_many(full).items()
        }

    def __contains__(self, seg_key: object) -> bool:
        """Return whether ``seg_key`` exists in memory or SQLite."""
        if not isinstance(seg_key, str):
            return False
        if seg_key in self._pending or seg_key in self._written:
            return True
        if self._pre is not None:
            return seg_key in self._pre
        return self._store.cache.cache_contains(self._full(seg_key))

    def __getitem__(self, seg_key: str) -> str:
        """Fetch cached translation for ``seg_key`` and record a hit."""
        hit = self._pending.get(seg_key)
        if hit is None:
            hit = self._written.get(seg_key)
        if hit is not None:
            self.hits += 1
            return hit
        if self._pre is not None:
            if seg_key not in self._pre:
                raise KeyError(seg_key)
            self._store.cache.count_hit(self._full(seg_key))
            self.hits += 1
            return self._pre[seg_key]
        hit = self._store.cache.cache_get(self._full(seg_key))
        if hit is None:
            raise KeyError(seg_key)
        self.hits += 1
        return hit

    def __setitem__(self, seg_key: str, translation: str) -> None:
        """Stage a translation for the next batch flush."""
        self._pending[seg_key] = translation

    def __delitem__(self, seg_key: str) -> None:
        """Remove a poisoned entry from memory and SQLite."""
        self._pending.pop(seg_key, None)
        self._written.pop(seg_key, None)
        if self._pre is not None:
            self._pre.pop(seg_key, None)
        self._store.cache.cache_delete(self._full(seg_key))

    def __len__(self) -> int:
        """Return number of pending unflushed puts."""
        return len(self._pending)

    def drain(self) -> list[tuple[str, str, str, str]]:
        """Drain buffered puts for atomic SQLite batch flush."""
        out = [
            (self._full(k), v, self._model, self._lang)
            for k, v in self._pending.items()
        ]
        self._written.update(self._pending)
        self._pending.clear()
        return out

    def repend(self, puts: list[tuple[str, str, str, str]]) -> None:
        """Restore drained puts if the SQLite batch transaction rolled back."""
        cut = len(self._prefix) + 1
        for key, translation, _model, _lang in puts:
            self._pending[key[cut:]] = translation


class NullSegmentCache:
    """No-op segment cache used for mock or ``no_seg_cache`` runs."""

    hits: int = 0

    def prewarm(self, _seg_keys: Iterable[str]) -> None:
        """No-op prewarm."""

    def __contains__(self, _seg_key: object) -> bool:
        """Return ``False`` for all keys."""
        return False

    def __getitem__(self, seg_key: str) -> str:
        """Raise ``KeyError`` for all keys."""
        raise KeyError(seg_key)

    def __setitem__(self, _seg_key: str, _translation: str) -> None:
        """No-op put."""

    def __delitem__(self, _seg_key: str) -> None:
        """No-op delete."""

    def __len__(self) -> int:
        """Return 0."""
        return 0

    def drain(self) -> list[tuple[str, str, str, str]]:
        """Return an empty batch."""
        return []

    def repend(self, _puts: list[tuple[str, str, str, str]]) -> None:
        """No-op restore."""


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
    user_layer, local_layer, _rejected = resolve_glossary_layers(
        base_dir, gpath=gpath, gdir=gdir, confined=True
    )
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
    "KIND_URL",
    "PROGRESS",
    "URL_KIND",
    "DBStateBridge",
    "NullSegmentCache",
    "RunContext",
    "Secrets",
    "SegmentCache",
    "artifact_urls",
    "env_timeout",
    "file_meta",
    "flush_chunk_updates",
    "make_segment_cache",
    "scrub_deep",
    "share_artifact_paths",
    "share_pack_manifest_for_row",
    "translate_progress",
]
