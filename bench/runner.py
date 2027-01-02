"""Minimal shared helpers for ``bench/`` scripts (zero kernel, zero cross-run ledger).

Provides:
- JSONL manifest loading with ``texlate.core.ids`` normalization
- Read-only corpus lookup compatible with ``$TEXLATE_BENCH_ROOT/extracted/``
- Bounded thread concurrency + atomic flat ``results.jsonl`` append + ``--resume``
- Local SQLite ``LLMCache`` with budget cap, 401 circuit breaker, and model-downgrade guard
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from texlate.core.ids import try_canon

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

DEFAULT_BENCH_ROOT = Path.home() / ".local" / "share" / "texlate-bench"
#: Fallback (input, output) USD per 1M tokens when a model has no explicit price entry.
DEFAULT_PRICE_PER_MTOK: tuple[float, float] = (2.0, 8.0)
_DELIVERED_STATUSES = frozenset({"ok", "partial"})
_MODEL_SNAPSHOT_RX = re.compile(r"^\d[\d-]*$")


class BenchError(RuntimeError):
    """Base error for fatal bench execution guards."""


class AuthCircuitError(BenchError):
    """Raised when consecutive 401/auth failures trip the fast-fail circuit breaker."""


class BudgetExceededError(BenchError):
    """Raised when cumulative LLM spend reaches the configured ``budget_usd`` cap."""


class ModelDowngradeError(BenchError):
    """Raised when the upstream endpoint returns a different model than requested."""


def corpus_root(root: Path | str | None = None) -> Path:
    """Resolve bench corpus root: explicit arg → ``$TEXLATE_BENCH_ROOT`` → default."""
    if root is not None:
        return Path(root).expanduser()
    env = os.environ.get("TEXLATE_BENCH_ROOT", "").strip()
    return Path(env).expanduser() if env else DEFAULT_BENCH_ROOT


def safe_paper_id(paper_id: str) -> str:
    """Filesystem-safe paper identifier reusing ``texlate.core.ids.try_canon``.

    Rejects empty strings, embedded nulls, leading/trailing separators, and ``.``/``..``
    traversal segments for non-arXiv fallback identifiers.
    """
    cid = try_canon(paper_id)
    if cid is not None:
        return cid.safe()
    raw = paper_id.strip()
    if (
        not raw
        or "\x00" in raw
        or raw.startswith(("/", "\\"))
        or raw.endswith(("/", "\\"))
    ):
        msg = f"unsafe paper id: {paper_id!r}"
        raise ValueError(msg)
    parts = re.split(r"[\\/]", raw)
    if any(p in ("", ".", "..") for p in parts):
        msg = f"unsafe paper id: {paper_id!r}"
        raise ValueError(msg)
    return "--".join(parts)


def paper_src_dir(paper_id: str, root: Path | str | None = None) -> Path | None:
    """Read-only lookup for an extracted paper directory under ``corpus_root(root)``."""
    base = corpus_root(root).resolve()
    safe = safe_paper_id(paper_id)
    candidates = [base / "extracted" / safe]
    raw = paper_id.strip()
    if raw != safe and "/" not in raw and "\\" not in raw:
        candidates.append(base / "extracted" / raw)
    candidates.append(base / "src" / safe / "extracted")
    candidates.append(base / safe / "extracted")
    for cand in candidates:
        if not cand.is_dir():
            continue
        resolved = cand.resolve()
        if not resolved.is_relative_to(base):
            msg = f"paper source escapes corpus root: {paper_id!r} -> {resolved}"
            raise ValueError(msg)
        return cand
    return None


def copy_writable(src: Path, dst: Path) -> None:
    """Copy a source tree into ``dst`` and ensure ``dst`` and its children are writable."""
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, symlinks=True)
    if not dst.is_symlink():
        dst.chmod(dst.stat().st_mode | 0o700)
    for root, dirs, files in dst.walk():
        for name in dirs:
            p = root / name
            if not p.is_symlink():
                p.chmod(p.stat().st_mode | 0o700)
        for name in files:
            p = root / name
            if not p.is_symlink():
                p.chmod(p.stat().st_mode | 0o600)


def load_state_chunks(state_path: Path) -> list[dict[str, Any]]:
    """Read last-write-wins chunk rows keyed by ``chunk_id`` from ``state.jsonl`` or ``state.json``."""
    if not state_path.is_file():
        alt = state_path.with_suffix(".jsonl") if state_path.suffix == ".json" else None
        if alt is not None and alt.is_file():
            state_path = alt
        else:
            return []
    dedup: dict[str, dict[str, Any]] = {}
    if state_path.suffix == ".jsonl":
        for obj in iter_jsonl(state_path):
            rec = obj.get("record") if obj.get("type") == "chunk" else obj
            if isinstance(rec, dict) and rec.get("chunk_id"):
                dedup[str(rec["chunk_id"])] = rec
        return list(dedup.values())
    try:
        doc = json.loads(state_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []
    for row in doc.get("results") or []:
        if isinstance(row, dict) and row.get("chunk_id"):
            dedup[str(row["chunk_id"])] = row
    return list(dedup.values())


def load_delivered_chunks(state_path: Path) -> list[dict[str, Any]]:
    """Return last-write-wins delivered (``ok`` / ``partial``) rows from ``state.jsonl`` / ``state.json``."""
    return [
        row
        for row in load_state_chunks(state_path)
        if row.get("status") in _DELIVERED_STATUSES
    ]


def iter_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read valid JSON object lines from a JSONL file (skipping blank/corrupt tail lines)."""
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def load_manifest(
    path: Path,
    *,
    ids: set[str] | None = None,
    limit: int = 0,
) -> list[dict[str, Any]]:
    """Load frozen JSONL manifest rows normalized to carry ``id`` and optional ``version``."""
    want: set[str] | None = None
    if ids:
        want = set()
        for raw in ids:
            cid = try_canon(raw)
            want.add(cid.base if cid is not None else raw.strip())
    rows: list[dict[str, Any]] = []
    for raw_row in iter_jsonl(path):
        pid = str(raw_row.get("arxiv_id") or raw_row.get("id") or "").strip()
        if not pid:
            continue
        cid = try_canon(pid)
        norm_id = cid.base if cid is not None else pid
        if want is not None and norm_id not in want and pid not in want:
            continue
        row = dict(raw_row)
        row["id"] = norm_id
        if cid is not None and row.get("version") is None and cid.version is not None:
            row["version"] = cid.version
        rows.append(row)
        if limit > 0 and len(rows) >= limit:
            break
    return rows


def load_done_ids(results_path: Path, key_field: str = "cell_id") -> set[str]:
    """Return already-recorded keys from ``results.jsonl`` for ``--resume``."""
    done: set[str] = set()
    for row in iter_jsonl(results_path):
        key = row.get(key_field)
        if isinstance(key, str) and key:
            done.add(key)
    return done


def append_jsonl(
    path: Path,
    row: Mapping[str, Any],
    lock: threading.Lock | None = None,
) -> None:
    """Append one serialized JSON line atomically (single write + flush under lock)."""
    payload = (json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    ctx = lock if lock is not None else contextlib.nullcontext()
    with ctx:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() > 0:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    payload = b"\n" + payload
            fh.write(payload)
            fh.flush()


def parse_csv_set(raw: str | None) -> set[str]:
    """Split a comma-separated CLI flag into a stripped non-empty set."""
    if not raw:
        return set()
    return {part.strip() for part in raw.split(",") if part.strip()}


def run_parallel[T](
    items: list[T],
    worker: Callable[[T], dict[str, Any]],
    *,
    results_path: Path,
    key_fn: Callable[[T], str],
    concurrency: int = 1,
    resume: bool = True,
    key_field: str = "cell_id",
) -> list[dict[str, Any]]:
    """Run ``worker`` over ``items`` with bounded threads, atomic append, and resume."""
    if not resume:
        results_path.unlink(missing_ok=True)
        done: set[str] = set()
    else:
        done = load_done_ids(results_path, key_field)
    pending = [item for item in items if key_fn(item) not in done]
    if not pending:
        return []
    lock = threading.Lock()
    results: list[dict[str, Any]] = []

    def _run_one(item: T) -> dict[str, Any]:
        cid = key_fn(item)
        try:
            row = dict(worker(item))
        except BenchError:
            raise
        except Exception as exc:  # record per-item fault without aborting batch
            row = {
                key_field: cid,
                "status": "fault",
                "error": f"{type(exc).__name__}: {exc}",
            }
        row.setdefault(key_field, cid)
        append_jsonl(results_path, row, lock)
        return row

    workers = max(1, concurrency)
    if workers == 1:
        results.extend(_run_one(item) for item in pending)
        return results

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_run_one, item) for item in pending]
        try:
            results.extend(fut.result() for fut in as_completed(futs))
        except BenchError:
            for fut in futs:
                fut.cancel()
            raise
    return results


def sha256_text(text: str) -> str:
    """Hex SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prices_from_cli(
    model: str,
    price_in: float | None,
    price_out: float | None,
) -> dict[str, tuple[float, float]] | None:
    """Build an ``LLMCache.prices`` mapping from ``--price-in`` / ``--price-out`` flags."""
    if (price_in is None) != (price_out is None):
        msg = "pass both --price-in and --price-out together"
        raise ValueError(msg)
    if price_in is None or price_out is None:
        return None
    rate = (float(price_in), float(price_out))
    prices: dict[str, tuple[float, float]] = {"*": rate}
    if model.strip():
        prices[model.strip()] = rate
    return prices


def is_auth_error(exc: BaseException) -> bool:
    """Detect HTTP 401 / auth failures without hard-coupling to optional client classes."""
    name = type(exc).__name__.lower()
    if "auth" in name:
        return True
    status = getattr(exc, "status_code", None)
    if status == 401:
        return True
    resp_status = getattr(getattr(exc, "response", None), "status_code", None)
    if resp_status == 401:
        return True
    msg = str(exc)
    return "401" in msg and "unauthorized" in msg.lower()


class LLMCache:
    """Local SQLite cache keyed by ``(model, prompt_sha, input_sha)`` with safety guards.

    When a model has no entry in ``prices`` (and no ``"*"`` override), spend estimation
    falls back to ``DEFAULT_PRICE_PER_MTOK`` (USD per 1M input/output tokens).
    """

    def __init__(
        self,
        path: Path | str,
        *,
        budget_usd: float | None = None,
        prices: Mapping[str, tuple[float, float]] | None = None,
        auth_fail_limit: int = 2,
    ) -> None:
        self.path = Path(path)
        self.budget_usd = budget_usd
        self.prices = dict(prices or {})
        self.auth_fail_limit = max(1, auth_fail_limit)
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._auth_streak = 0
        self._tripped: BenchError | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path), check_same_thread=False)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_cache (
                model TEXT NOT NULL,
                prompt_sha TEXT NOT NULL,
                input_sha TEXT NOT NULL,
                response_text TEXT NOT NULL,
                returned_model TEXT NOT NULL DEFAULT '',
                in_tokens INTEGER NOT NULL DEFAULT 0,
                out_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                created_at REAL NOT NULL,
                PRIMARY KEY (model, prompt_sha, input_sha)
            )
            """
        )
        self._con.commit()
        row = self._con.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_cache"
        ).fetchone()
        self._spent_usd = float(row[0] if row else 0.0)

    def close(self) -> None:
        with self._lock:
            self._con.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _cost(self, model: str, in_tokens: int, out_tokens: int) -> float:
        in_p, out_p = self.prices.get(model) or self.prices.get(
            "*", DEFAULT_PRICE_PER_MTOK
        )
        return (in_tokens * in_p + out_tokens * out_p) / 1_000_000.0

    def spent_usd(self) -> float:
        with self._lock:
            return self._spent_usd

    def trip(self, exc: BenchError) -> BenchError:
        """Latch the first fatal ``BenchError`` so downstream swallowed failures still abort."""
        with self._lock:
            if self._tripped is None:
                self._tripped = exc
            return self._tripped

    def raise_if_tripped(self) -> None:
        """Re-raise the latched fatal ``BenchError`` if any guard tripped."""
        with self._lock:
            exc = self._tripped
        if exc is not None:
            raise exc

    def check_budget(self) -> None:
        if self.budget_usd is None:
            return
        with self._lock:
            spent = self._spent_usd
            if spent >= self.budget_usd:
                msg = f"LLM budget exceeded: spent ${spent:.4f} >= cap ${self.budget_usd:.4f}"
                err = BudgetExceededError(msg)
                if self._tripped is None:
                    self._tripped = err
                raise err

    def check_guards(self) -> None:
        """Check latched fatal error, budget cap, and auth circuit before any HTTP request."""
        with self._lock:
            if self._tripped is not None:
                raise self._tripped
            if self._auth_streak >= self.auth_fail_limit:
                msg = f"auth circuit tripped after {self._auth_streak} failure(s)"
                self._tripped = AuthCircuitError(msg)
                raise self._tripped
            if self.budget_usd is not None and self._spent_usd >= self.budget_usd:
                msg = f"LLM budget exceeded: spent ${self._spent_usd:.4f} >= cap ${self.budget_usd:.4f}"
                self._tripped = BudgetExceededError(msg)
                raise self._tripped

    @staticmethod
    def check_model(requested: str, returned: str | None) -> None:
        """Fail closed if an upstream omits or substitutes the requested model.

        Accepts an exact match or a dated snapshot suffix matching ``{requested}-<digits/hyphens>``.
        """
        req = (requested or "").strip()
        actual = (returned or "").strip()
        if not req:
            msg = "model guard failed: requested model is empty"
            raise ModelDowngradeError(msg)
        if not actual:
            msg = f"model guard failed: requested={req!r} returned empty model"
            raise ModelDowngradeError(msg)
        if actual == req:
            return
        prefix = f"{req}-"
        if actual.startswith(prefix) and _MODEL_SNAPSHOT_RX.fullmatch(
            actual[len(prefix) :]
        ):
            return
        msg = f"model downgrade detected: requested={req!r} returned={actual!r}"
        raise ModelDowngradeError(msg)

    def record_auth_success(self) -> None:
        with self._lock:
            self._auth_streak = 0

    def record_auth_failure(self, detail: str = "") -> None:
        with self._lock:
            self._auth_streak += 1
            if self._auth_streak >= self.auth_fail_limit:
                msg = f"auth circuit tripped after {self._auth_streak} failure(s)" + (
                    f": {detail[:200]}" if detail else ""
                )
                err = AuthCircuitError(msg)
                if self._tripped is None:
                    self._tripped = err
                raise err

    def record_spend(self, model: str, in_tokens: int, out_tokens: int) -> float:
        """Account for uncached response spend in memory (e.g. rejected malformed JSON)."""
        cost = self._cost(model, in_tokens, out_tokens)
        with self._lock:
            self._spent_usd += cost
        return cost

    def get(self, model: str, prompt_sha: str, input_sha: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._con.execute(
                """
                SELECT response_text, returned_model, in_tokens, out_tokens, cost_usd
                FROM llm_cache
                WHERE model = ? AND prompt_sha = ? AND input_sha = ?
                """,
                (model, prompt_sha, input_sha),
            ).fetchone()
            if row is None:
                self._misses += 1
                return None
            self._hits += 1
            return {
                "text": str(row[0]),
                "returned_model": str(row[1]),
                "in_tokens": int(row[2]),
                "out_tokens": int(row[3]),
                "cost_usd": float(row[4]),
            }

    def put(
        self,
        model: str,
        prompt_sha: str,
        input_sha: str,
        *,
        text: str,
        returned_model: str = "",
        in_tokens: int = 0,
        out_tokens: int = 0,
    ) -> float:
        cost = self._cost(model, in_tokens, out_tokens)
        with self._lock:
            old = self._con.execute(
                """
                SELECT cost_usd FROM llm_cache
                WHERE model = ? AND prompt_sha = ? AND input_sha = ?
                """,
                (model, prompt_sha, input_sha),
            ).fetchone()
            prev_cost = float(old[0]) if old else 0.0
            self._con.execute(
                """
                INSERT OR REPLACE INTO llm_cache (
                    model, prompt_sha, input_sha, response_text, returned_model,
                    in_tokens, out_tokens, cost_usd, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    model,
                    prompt_sha,
                    input_sha,
                    text,
                    returned_model,
                    int(in_tokens),
                    int(out_tokens),
                    cost,
                    time.time(),
                ),
            )
            self._con.commit()
            self._spent_usd += cost - prev_cost
        return cost

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "spent_usd": round(self._spent_usd, 6),
                "budget_usd": self.budget_usd,
            }


def open_chat_client(url: str, key: str, dialect: str | None = None) -> Any:
    """Create a ``texlate.llm.gateway.client.ChatClient`` lazily (keeps ``runner`` light)."""
    from texlate.llm.gateway.client import ChatClient

    return ChatClient(url, key, dialect=dialect or None)


def _message_cache_keys(
    messages: list[dict[str, str]],
    *,
    temperature: float | None,
    max_tokens: int | None,
    response_format: dict[str, str] | None,
    reasoning_effort: str | None,
) -> tuple[str, str]:
    system_text = "\n".join(
        m.get("content", "") for m in messages if m.get("role") == "system"
    )
    non_sys = [m for m in messages if m.get("role") != "system"]
    if len(non_sys) == 1 and non_sys[0].get("role") == "user":
        input_payload = non_sys[0].get("content", "")
    else:
        input_payload = json.dumps(non_sys, sort_keys=True, ensure_ascii=False)
    prompt_key = json.dumps(
        {
            "system": system_text,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": response_format,
            "reasoning_effort": reasoning_effort,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return sha256_text(prompt_key), sha256_text(input_payload)


async def _cached_invoke(
    cache: LLMCache,
    model: str,
    p_sha: str,
    i_sha: str,
    invoke: Callable[[], Awaitable[tuple[str, str, int, int]]],
    *,
    should_cache: Callable[[str], bool] | None = None,
) -> str:
    cached = cache.get(model, p_sha, i_sha)
    if cached is not None:
        return cached["text"]
    cache.check_guards()
    try:
        text, returned_model, in_tok, out_tok = await invoke()
    except BenchError as exc:
        cache.trip(exc)
        raise
    except Exception as exc:
        if is_auth_error(exc):
            cache.record_auth_failure(str(exc))
        raise
    try:
        cache.check_model(model, returned_model)
    except BenchError as exc:
        cache.trip(exc)
        raise
    cache.record_auth_success()
    if should_cache is None or should_cache(text):
        cache.put(
            model,
            p_sha,
            i_sha,
            text=text,
            returned_model=returned_model,
            in_tokens=in_tok,
            out_tokens=out_tok,
        )
    else:
        cache.record_spend(model, in_tok, out_tok)
    return text


async def cached_chat(
    cache: LLMCache,
    client: Any,
    model: str,
    messages: list[dict[str, str]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    response_format: dict[str, str] | None = None,
    prompt_cache_key: str | None = None,
    reasoning_effort: str | None = None,
    should_cache: Callable[[str], bool] | None = None,
) -> str:
    """Execute ``client.chat(...)`` through ``LLMCache`` with full fatal-guard latching."""
    from texlate.llm.gateway.client import ChatOptions

    p_sha, i_sha = _message_cache_keys(
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        response_format=response_format,
        reasoning_effort=reasoning_effort,
    )

    async def _invoke() -> tuple[str, str, int, int]:
        opts = ChatOptions(
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            prompt_cache_key=prompt_cache_key,
            reasoning_effort=reasoning_effort or "",
        )
        res = await client.chat(model, messages, options=opts)
        return (
            res.content,
            str(res.model or ""),
            int(res.usage.prompt_tokens),
            int(res.usage.completion_tokens),
        )

    return await _cached_invoke(
        cache, model, p_sha, i_sha, _invoke, should_cache=should_cache
    )


class CachingTranslator:
    """``Translator`` wrapper backed by ``LLMCache`` with budget/auth/downgrade guards."""

    def __init__(
        self,
        cache: LLMCache,
        *,
        model: str,
        client: Any = None,
        call: Callable[..., Awaitable[tuple[str, str, int, int]]] | None = None,
    ) -> None:
        if (client is None) == (call is None):
            msg = "pass exactly one of client or call"
            raise ValueError(msg)
        self.cache = cache
        self.model = model
        self._client = client
        self._call = call

    async def translate(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        if self._client is not None:
            return await cached_chat(
                self.cache,
                self._client,
                self.model,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
                prompt_cache_key=prompt_cache_key,
                reasoning_effort=reasoning_effort,
            )
        p_sha, i_sha = _message_cache_keys(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            reasoning_effort=reasoning_effort,
        )
        kwargs: dict[str, Any] = {
            "system": system,
            "user": user,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        if prompt_cache_key is not None:
            kwargs["prompt_cache_key"] = prompt_cache_key
        if reasoning_effort is not None:
            kwargs["reasoning_effort"] = reasoning_effort
        call_fn = self._call
        assert call_fn is not None
        return await _cached_invoke(
            self.cache,
            self.model,
            p_sha,
            i_sha,
            lambda: call_fn(**kwargs),
        )
