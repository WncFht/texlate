"""Unified L2 ``pipeline.config`` — typed configs, callbacks, status maps, and scan helpers.

Strict L2 layer: imports ONLY ``core`` and L1 (``arxiv``/``latex``/``xlat``/``compile``/``export``),
NEVER ``server`` or ``cli``.
"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final, Protocol

from texlate.compile.mainfile import find_main_tex
from texlate.core.config import (
    ENV_FRONT_MATTER,
    ENV_NO_FIXLOOP,
    ENV_NO_LOGFIX,
    env_flag,
    env_str,
    opt_switch,
)
from texlate.core.fs import safe_is_file, safe_resolve
from texlate.latex.api import scan_tex_tree
from texlate.xlat.pipeline import chunk_to_in

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from texlate.compile.engine import Engine
    from texlate.compile.fixops.types import LlmHook
    from texlate.compile.judge import Verdict
    from texlate.core.models import ChunkIn
    from texlate.latex.model import ScanResult
    from texlate.xlat.client import ChatClient
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import ChunkResult
    from texlate.xlat.state import ChunkRecord

#: Target language allowlist shared by L2 pipelines (TeX / HTML / DOCX / EPUB / PDF).
TARGET_LANGS: Final[frozenset[str]] = frozenset({"zh-CN", "zh-TW", "en"})

#: Preamble front-matter allowlist for ``options.front_matter`` / ``TEXLATE_FRONT_MATTER``.
FRONT_MATTER_NAMES: Final[frozenset[str]] = frozenset({"abstract", "title", "author"})

_FRONT_MATTER_DEFAULT: Final[dict[str, bool]] = {
    "abstract": True,
    "title": True,
    "author": False,
}

#: Chunk DB status <-> XlatPipeline status bidirectional maps.
DB_TO_PIPE: Final[dict[str, str]] = {
    "ok": "ok",
    "fallback_orig": "skipped",
    "failed": "fault",
}
PIPE_TO_DB: Final[dict[str, str]] = {
    "ok": "ok",
    "partial": "ok",
    "skipped": "fallback_orig",
    "fault": "failed",
}
FAILED_DB: Final[frozenset[str]] = frozenset({"fallback_orig", "failed"})

#: Sentinels excluded from zh-src.zip and fix-overlay diffs.
SENTINELS: Final[frozenset[str]] = frozenset(
    {".fetch-done", ".base-done", ".splice-done", ".compile-done"}
)

#: TeX/support file extensions eligible for fix-overlay capture and replay.
FIX_OVERLAY_EXTS: Final[frozenset[str]] = frozenset(
    {
        ".tex",
        ".ltx",
        ".latex",
        ".sty",
        ".cls",
        ".bib",
        ".bst",
        ".def",
        ".cfg",
        ".clo",
        ".fd",
        ".tfm",
        ".vf",
        ".enc",
        ".map",
        ".pro",
        ".bbl",
        ".ist",
        ".ins",
        ".dtx",
        ".otf",
        ".ttf",
        ".ttc",
        ".pfb",
        ".afm",
    }
)


# ---------------------------------------------------------------- exceptions


class PipelineError(Exception):
    """Base error for unified L2 pipeline orchestration."""


class StageError(PipelineError):
    """Typed pipeline stage failure with server/CLI error code."""

    def __init__(
        self, code: str, message: str, *, retryable: bool = False, stage: str | None = None
    ) -> None:
        """Store typed error metadata alongside message."""
        self.code = code
        self.retryable = retryable
        self.stage = stage
        super().__init__(message)


class RouteRejectError(PipelineError):
    """Project routing rejected (e.g. no main .tex or policy reject)."""


class ShareRejectError(PipelineError):
    """Shared-cache bundle reconciliation rejected."""


# ---------------------------------------------------------------- front-matter & policy


def default_front_matter() -> frozenset[str]:
    """Env default front-matter set (``TEXLATE_FRONT_MATTER`` or abstract+title)."""
    raw = env_str(ENV_FRONT_MATTER)
    if not raw:
        return frozenset(k for k, v in _FRONT_MATTER_DEFAULT.items() if v)
    return frozenset(x.strip() for x in raw.split(",")) & FRONT_MATTER_NAMES


def front_matter_of(options: Mapping[str, Any]) -> frozenset[str]:
    """Resolve submission-time front-matter set from ``options.front_matter``."""
    fm = options.get("front_matter")
    if not isinstance(fm, dict):
        return default_front_matter()
    return frozenset(
        k for k in FRONT_MATTER_NAMES if bool(fm.get(k, _FRONT_MATTER_DEFAULT[k]))
    )


def ran_front_matter(options: Mapping[str, Any]) -> frozenset[str]:
    """Resolve post-run front-matter set (absent dict = pre-feature empty set)."""
    if not isinstance(options.get("front_matter"), dict):
        return frozenset()
    return front_matter_of(options)


def tgt_lang_name(target_lang: str) -> str:
    """Product ``target_lang`` code -> human language name for translation prompts."""
    return {"zh-TW": "Traditional Chinese", "en": "English"}.get(target_lang, "Chinese")


def _opt_switch(
    options: Mapping[str, Any] | None,
    key: str,
    env_name: str,
    *,
    explicit: bool | None,
) -> bool:
    return opt_switch(
        options,
        key,
        lambda: not env_flag(env_name, default=False),
        explicit=explicit,
    )


@dataclass(frozen=True, slots=True)
class RepairPolicy:
    """Resolved repair switches: explicit > options > ``TEXLATE_NO_*`` env (default on)."""

    fixloop: bool
    logfix: bool

    @classmethod
    def resolve(
        cls,
        options: Mapping[str, Any] | None = None,
        *,
        fixloop_on: bool | None = None,
        logfix_on: bool | None = None,
    ) -> RepairPolicy:
        """Resolve ``fixloop`` and ``logfix`` switches."""
        return cls(
            fixloop=_opt_switch(options, "fixloop", ENV_NO_FIXLOOP, explicit=fixloop_on),
            logfix=_opt_switch(options, "logfix", ENV_NO_LOGFIX, explicit=logfix_on),
        )


def reject_verdict(verdict: object) -> bool:
    """Whether a fixloop/precheck verdict string is a policy ``reject:<rid>``."""
    return str(verdict or "").startswith("reject:")


def precheck_reject(rep: Mapping[str, Any] | None) -> bool:
    """Whether a precheck report returned a ``reject:<rid>`` verdict."""
    return reject_verdict((rep or {}).get("verdict"))


# ---------------------------------------------------------------- chunk status helpers


def chunk_db_id(src_file: str, byte_start: int, byte_end: int) -> str:
    """Stable 24-hex chunk identifier derived from ``src_file:byte_start:byte_end``."""
    return hashlib.sha256(f"{src_file}:{byte_start}:{byte_end}".encode()).hexdigest()[:24]


def delivered(status: str, translation: object) -> bool:
    """XlatPipeline status delivery check (``ok``/``partial`` with non-empty str)."""
    return status in ("ok", "partial") and isinstance(translation, str) and bool(translation)


def delivered_db(status: str, translation: object) -> bool:
    """DB chunks row delivery check (``status == 'ok'`` with non-empty str)."""
    return status == "ok" and isinstance(translation, str) and bool(translation)


def zh_slot(row: Mapping[str, Any]) -> str:
    """Extract deliverable translated text from a chunk row (non-ok/non-str -> ``""``)."""
    t = row.get("translation")
    return t if delivered_db(str(row.get("status") or ""), t) and isinstance(t, str) else ""


def chunk_error_code(rec: ChunkResult | ChunkRecord) -> str | None:
    """Map ``ChunkResult``/``ChunkRecord`` failure state to canonical error_code."""
    if rec.error_kind in ("auth", "provider", "crash"):
        return {
            "auth": "provider_auth",
            "provider": "provider_error",
            "crash": "internal",
        }[rec.error_kind]
    if rec.fell_back:
        if "placeholder" in rec.skip_reason:
            return "placeholder_mismatch"
        return "validate"
    if rec.status == "fault":
        return "validate" if rec.error_kind == "validate" else "provider_error"
    return None


def dual_chunk_row(r: Mapping[str, Any]) -> dict[str, Any]:
    """Project a chunk row dict to ``dual.json`` ``chunks[]`` entry format."""
    return {
        "seq": r["seq"],
        "chunk_id": r["chunk_id"],
        "src_file": r["src_file"],
        "en": r["src_text"],
        "zh": zh_slot(r),
        "kind": r["kind"],
        "status": str(r["status"]),
    }


# ---------------------------------------------------------------- scan & glossary helpers


def scan_tree(
    root: Path,
    *,
    front_matter: frozenset[str] = frozenset(),
    main: Path | None = None,
) -> tuple[list[tuple[Path, ScanResult]], list[ChunkIn], list[str], list[str]]:
    """Scan ``.tex`` tree via ``latex.api.scan_tex_tree`` -> ``(scans, chunks, fault, support)``."""
    if main is None:
        main = find_main_tex(root)
    tree = scan_tex_tree(root, main=main, front_matter=front_matter)
    scans: list[tuple[Path, ScanResult]] = []
    chunks: list[ChunkIn] = []
    for f, _rel, res in tree.parsed:
        idx = len(scans)
        scans.append((f, res))
        chunks.extend(
            chunk_to_in(c, chunk_id=f"{idx}:{c.id}", ph_map=res.ph_map)
            for c in res.chunks
        )
    return scans, chunks, [rel for rel, _exc in tree.fault], tree.support


def row_json(row: Mapping[str, Any], key: str) -> dict[str, Any]:
    """Fault-tolerant JSON object loader for task ``*_json`` columns (corrupt/non-dict -> ``{}``)."""
    try:
        data = json.loads(str(row.get(key) or "{}"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def resolve_glossary_path(gpath: str, glossary_dir: str, base_dir: Path) -> Path | None:
    """Confined relative glossary path resolver (checks ``base_dir`` then ``glossary_dir``)."""
    rel = Path(gpath)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    roots = [safe_resolve(base_dir)]
    if glossary_dir:
        with suppress(OSError, RuntimeError, ValueError):
            roots.append(safe_resolve(Path(glossary_dir).expanduser()))
    for base in roots:
        if base is None:
            continue
        cand = safe_resolve(base / rel)
        if cand is not None and cand.is_relative_to(base) and safe_is_file(cand):
            return cand
    return None


def resolve_glossary_layers(
    base_dir: Path,
    *,
    gpath: str = "",
    gdir: str = "",
    confined: bool = True,
) -> tuple[Path | None, Path | None, bool]:
    """Resolve ``(user_layer, local_layer, user_rejected)`` for a task's ``base_dir``.

    When ``confined=True`` (server/pipeline default), ``gpath`` is resolved strictly
    within ``base_dir`` / ``gdir`` via :func:`resolve_glossary_path`. When ``confined=False``
    (CLI local pack), ``gpath`` allows ``expanduser()`` paths.
    """
    from texlate.xlat.glossary import LOCAL_GLOSSARY_NAME  # noqa: PLC0415

    user_layer: Path | None = None
    user_rejected = False
    if gpath:
        if confined:
            user_layer = resolve_glossary_path(gpath, gdir, base_dir)
        else:
            cand = Path(gpath).expanduser()
            user_layer = cand if safe_is_file(cand) else None
        if user_layer is None:
            user_rejected = True
    local = base_dir / LOCAL_GLOSSARY_NAME
    local_layer = local if safe_is_file(local) else None
    return user_layer, local_layer, user_rejected


def load_glossary(  # noqa: PLR0913 -- explicit layered glossary inputs
    base_dir: Path,
    *,
    gpath: str = "",
    gdir: str = "",
    categories: Sequence[str] = (),
    on_warning: Callable[[str, str], None] | None = None,
    on_error: Callable[[Exception], None] | None = None,
) -> Glossary | None:
    """Load layered ``Glossary`` (builtin + categories + user + local) with confined checks."""
    from texlate.xlat.glossary import Glossary  # noqa: PLC0415

    user_path, local_path, rejected = resolve_glossary_layers(
        base_dir, gpath=gpath, gdir=gdir, confined=True
    )
    if rejected and on_warning is not None:
        on_warning("glossary_rejected", f"glossary 不在允许根内或不存在: {gpath!r}")
    cats = [c for c in categories if isinstance(c, str)]
    try:
        if user_path is not None:
            return Glossary.load(
                user_path=user_path, local_path=local_path, categories=cats
            )
        return Glossary.load(local_path=local_path, categories=cats)
    except Exception as e:  # noqa: BLE001
        if on_error is not None:
            on_error(e)
        return None


def auto_glossary_fn(
    client: ChatClient | None,
    model: str,
    memo: dict[str, Any] | None = None,
    memo_key: str = "terms",
    reasoning_effort: str = "",
) -> Callable[[list[str]], Awaitable[dict[str, str]]] | None:
    """Build memoized ``auto_glossary_fn`` callback for ``XlatPipeline``."""
    if client is None:
        return None
    store: dict[str, Any] = {} if memo is None else memo

    async def _fn(texts: list[str]) -> dict[str, str]:
        from texlate.xlat.autogloss import extract_terms  # noqa: PLC0415

        if memo_key not in store:
            store[memo_key] = await extract_terms(
                texts,
                client,
                model=model,
                reasoning_effort=reasoning_effort,
            )
        return store[memo_key]

    return _fn


def pdf_pages(pdf: Path) -> int:
    """Best-effort PDF page count via pypdf (returns 0 on error/missing)."""
    try:
        from pypdf import PdfReader  # noqa: PLC0415

        return len(PdfReader(str(pdf)).pages)
    except Exception:  # noqa: BLE001
        return 0


def md_member_name(src_file: str, seen: set[str]) -> str:
    """Convert TeX ``src_file`` path to safe unique ``.md`` zip member name."""
    parts = [
        p
        for p in PurePosixPath(src_file.replace("\\", "/")).parts
        if p not in ("", ".", "..") and not p.endswith(":")
    ]
    name = "/".join(parts) or "document"
    name = re.sub(r"\.(?:tex|ltx|latex|txt)$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"[^A-Za-z0-9_./+-]", "_", name).strip("/") or "document"
    cand, n = name + ".md", 1
    while cand in seen:
        n += 1
        cand = f"{name}~{n}.md"
    seen.add(cand)
    return cand


# ---------------------------------------------------------------- sink / callbacks / config / result


class ReportSink(Protocol):
    """Lightweight event sink for CLI / bench live progress reporting."""

    def event(self, kind: str, payload: dict[str, Any]) -> None:
        """Emit a structured event."""
        ...


class _NullSink:
    def event(self, kind: str, payload: dict[str, Any]) -> None:
        _ = (kind, payload)


NULL_SINK: Final[ReportSink] = _NullSink()


@dataclass(slots=True)
class BuildArtifacts:
    """Deliverables materialized inside ``builds/rev-<N>-<engine>/``."""

    rev: int
    engine: str
    build_dir: Path
    en_pdf: Path | None = None
    zh_pdf: Path | None = None
    zh_src_zip: Path | None = None
    dual_json: Path | None = None
    seqpos_json: Path | None = None
    compile_log: Path | None = None
    md_zip: Path | None = None
    fix_overlay_dir: Path | None = None
    #: Mapping of DB file kind (``en_pdf``, ``zh_pdf``, ``dual_json``, ...) -> absolute Path.
    files: dict[str, Path] = field(default_factory=dict)


@dataclass(slots=True)
class PipelineCallbacks:
    """Optional hooks connecting L2 ``pipeline`` to L3 ``cli`` or ``server``."""

    on_stage: Callable[[str, str, int], None] | None = None
    on_progress: Callable[[int], None] | None = None
    on_log: Callable[[str], None] | None = None
    on_warning: Callable[[str, str], None] | None = None
    on_chunk_result: Callable[[ChunkResult], None] | None = None
    on_fixloop: Callable[[dict[str, Any]], None] | None = None
    on_logfix: Callable[[dict[str, Any]], None] | None = None
    on_publish: Callable[[int, str, BuildArtifacts], None] | None = None
    should_cancel: Callable[[], bool] | None = None
    sink: ReportSink = NULL_SINK

    def stage(self, stage: str, message: str, progress: int = 0) -> None:
        """Emit a stage transition event."""
        if self.on_stage is not None:
            self.on_stage(stage, message, progress)

    def progress(self, value: int) -> None:
        """Emit a numeric progress update."""
        if self.on_progress is not None:
            self.on_progress(value)

    def log(self, line: str) -> None:
        """Emit a diagnostic log line."""
        if self.on_log is not None:
            self.on_log(line)

    def warning(self, code: str, message: str) -> None:
        """Emit a typed user-facing warning."""
        if self.on_warning is not None:
            self.on_warning(code, message)

    def fixloop(self, payload: dict[str, Any]) -> None:
        """Emit a structured fixloop completion payload."""
        if self.on_fixloop is not None:
            self.on_fixloop(payload)

    def logfix(self, payload: dict[str, Any]) -> None:
        """Emit a structured logfix completion payload."""
        if self.on_logfix is not None:
            self.on_logfix(payload)

    def cancelled(self) -> bool:
        """Return True when cooperative cancellation has been requested."""
        return bool(self.should_cancel is not None and self.should_cancel())

    def sink_event(self, kind: str, payload: dict[str, Any]) -> None:
        """Emit a structured telemetry event to the configured sink."""
        self.sink.event(kind, payload)


@dataclass(slots=True)
class RunConfig:
    """Typed execution configuration for unified L2 pipelines."""

    work_dir: Path
    engine: str = "auto"
    target_lang: str = "zh-CN"
    model: str = ""
    main_override: str = ""
    front_matter: frozenset[str] | None = None
    compile_timeout: float = 240.0
    concurrency: int = 10
    seq_marks: bool | None = None
    env_judge: bool | None = None
    auto_glossary: bool | None = None
    resid_sweep: bool | None = None
    logfix_on: bool | None = None
    fixloop_on: bool | None = None
    logfix_max_chunks: int = 10
    glossary: Glossary | None = None
    glossary_path: str = ""
    glossary_dir: str = ""
    categories: tuple[str, ...] = ()
    share_sourced: bool = False
    compile_en: bool = True
    engine_factory: Callable[[str], Engine] | None = None
    deps_index: Any = None
    llm_hook: LlmHook | None = None


@dataclass(slots=True)
class RunResult:
    """Structured outcome of a unified L2 pipeline execution."""

    status: str  # "clean" | "partial" | "fail" | "done" | "fault"
    engine: str = ""
    rev: int = 0
    main_rel: str = ""
    verdict: Verdict | None = None
    artifacts: BuildArtifacts | None = None
    reject_at: str | None = None
    reject_code: str | None = None
    reject_reason: str | None = None
    fallback_used: bool = False
    stats: dict[str, Any] = field(default_factory=dict)
    report: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "DB_TO_PIPE",
    "FAILED_DB",
    "FIX_OVERLAY_EXTS",
    "FRONT_MATTER_NAMES",
    "NULL_SINK",
    "PIPE_TO_DB",
    "SENTINELS",
    "TARGET_LANGS",
    "BuildArtifacts",
    "PipelineCallbacks",
    "PipelineError",
    "RepairPolicy",
    "ReportSink",
    "RouteRejectError",
    "RunConfig",
    "RunResult",
    "ShareRejectError",
    "StageError",
    "auto_glossary_fn",
    "chunk_db_id",
    "chunk_error_code",
    "default_front_matter",
    "delivered",
    "delivered_db",
    "dual_chunk_row",
    "front_matter_of",
    "load_glossary",
    "md_member_name",
    "pdf_pages",
    "precheck_reject",
    "ran_front_matter",
    "reject_verdict",
    "resolve_glossary_layers",
    "resolve_glossary_path",
    "row_json",
    "scan_tree",
    "tgt_lang_name",
    "zh_slot",
]
