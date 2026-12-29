"""断点续跑 append-only ``state.jsonl``（五表存储）与段级缓存键 ``segment_key``。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from texlate.core.config import utc_now
from texlate.core.fs import atomic_json, quarantine_file
from texlate.llm.types import ChunkResult

try:
    import fcntl
except ImportError:  # 无 fcntl 平台退化为无锁追加
    fcntl = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Iterable

log = logging.getLogger(__name__)

STATE_VERSION = "1.0"


def _append_jsonl_batch(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    r"""以 0600 和 flock 追加 JSONL；末字节非 ``\n`` 时先补换行防粘连崩溃残行。"""
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    if not payload:
        return
    data = payload.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "a+b") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            prefix = b""
            if size > 0:
                fh.seek(size - 1)
                if fh.read(1) != b"\n":
                    prefix = b"\n"
                fh.seek(0, os.SEEK_END)
            fh.write(prefix + data)
            fh.flush()
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def segment_key(
    source: str,
    role: str,
    *,
    invalidation_tags: Iterable[str] = (),
    masked_snapshot: str = "",
) -> str:
    """生成段级缓存键：``sha256(source + role + invalidation_tags + masked_snapshot)``。"""
    material = source if not role else f"{role}\x00{source}"
    for tag in invalidation_tags:
        material += f"\x00{tag}"
    if masked_snapshot:
        material += f"\x00masked\x00{masked_snapshot}"
    return hashlib.sha256(material.encode()).hexdigest()


class StateStore:
    """``output/{paper}/`` 五表与 append-only ``state.jsonl`` 落盘口。"""

    STATE_FILE = "state.jsonl"
    CHUNKS_MAP = "chunks_map.json"
    PLACEHOLDERS_MAP = "placeholders_map.json"
    GLOSSARY_FILE = "term_dict.json"
    ERRORS_FILE = "errors_report.json"

    def __init__(
        self,
        outdir: Path,
        *,
        model: str = "",
        pipeline_version: str = "",
        target_lang: str = "",
        save_every: int = 1,
    ) -> None:
        """`outdir` 为 output/{paper}/ 目录；`save_every` 控制追加批量（≥1）。"""
        self.outdir = Path(outdir)
        self.model = model
        self.pipeline_version = pipeline_version
        self.target_lang = target_lang
        self.save_every = max(1, save_every)
        self._completed: dict[str, None] = {}  # 有序去重 set
        self._errors: list[dict[str, Any]] = []
        self._pending: list[dict[str, Any]] = []
        self._started_at = utc_now()
        self._total_chunks = 0
        self._dirty = 0

    def state_path(self) -> Path:
        """state.jsonl 路径。"""
        return self.outdir / self.STATE_FILE

    def load(self) -> tuple[set[str], dict[str, ChunkResult]]:  # noqa: C901, PLR0912, PLR0915 -- 逐行回放 + 单行容错与整档隔离
        """逐行回放 ``state.jsonl``；跳过损坏单行，全坏时隔离文件并返回空。"""
        path = self.state_path()
        if not path.exists():
            return set(), {}
        try:
            raw_bytes = path.read_bytes()
        except OSError as e:
            bad = quarantine_file(path)
            log.warning(
                "state %s corrupted (%s) → quarantined as %s",
                path,
                e,
                bad.name if bad is not None else "<failed>",
            )
            return set(), {}

        completed_raw: dict[str, None] = {}
        results_map: dict[str, ChunkResult] = {}
        errors_raw: list[dict[str, Any]] = []
        started_at = self._started_at
        total_chunks = self._total_chunks
        valid_lines = 0
        bad_lines = 0

        scope = {
            "model": self.model,
            "pipeline_version": self.pipeline_version,
            "target_lang": self.target_lang,
        }
        selected = not any(scope.values())
        for idx, raw_ln in enumerate(raw_bytes.splitlines(), start=1):
            if not raw_ln.strip():
                continue
            try:
                ln = raw_ln.decode("utf-8")
            except UnicodeDecodeError as e:
                bad_lines += 1
                log.warning("state %s line %d skipped (%s)", path, idx, e)
                continue
            try:
                obj = json.loads(ln)
            except (json.JSONDecodeError, RecursionError) as e:
                bad_lines += 1
                log.warning("state %s line %d skipped (%s)", path, idx, e)
                continue
            if not isinstance(obj, dict):
                bad_lines += 1
                log.warning(
                    "state %s line %d malformed (got %s)",
                    path,
                    idx,
                    type(obj).__name__,
                )
                continue
            kind = obj.get("type")
            if kind == "meta":
                # 同一目录可能追加过多次运行。仅回放与调用方指定条件一致的区间。
                selected = all(not v or obj.get(k) == v for k, v in scope.items())
                if not selected:
                    valid_lines += 1
                    continue
                ver = obj.get("version")
                if ver is not None and ver != STATE_VERSION:
                    log.warning(
                        "state %s version %r ≠ %r — 按当前格式尽力解析",
                        path,
                        ver,
                        STATE_VERSION,
                    )
                tc = obj.get("total_chunks")
                if tc is not None:
                    try:
                        total_chunks = int(tc)
                    except (TypeError, ValueError):
                        bad_lines += 1
                        log.warning("state %s line %d bad total_chunks", path, idx)
                        continue
                if isinstance(obj.get("started_at"), str):
                    started_at = obj["started_at"]
                valid_lines += 1
            elif not selected:
                continue
            elif kind == "chunk":
                rec_raw = obj.get("record")
                if not isinstance(rec_raw, dict):
                    bad_lines += 1
                    log.warning("state %s line %d bad record", path, idx)
                    continue
                try:
                    rec = ChunkResult.from_dict(rec_raw)
                except (KeyError, TypeError, ValueError) as e:
                    bad_lines += 1
                    log.warning("state record skipped: %s", e)
                    continue
                completed_raw[rec.chunk_id] = None
                results_map[rec.chunk_id] = rec
                err = obj.get("error")
                if isinstance(err, dict):
                    errors_raw.append(err)
                valid_lines += 1
            elif kind == "finish":
                valid_lines += 1
            else:
                bad_lines += 1
                log.warning("state %s line %d unknown type %r", path, idx, kind)

        if valid_lines == 0 and bad_lines > 0:
            bad = quarantine_file(path)
            log.warning(
                "state %s corrupted (%d bad lines, 0 valid) → quarantined as %s",
                path,
                bad_lines,
                bad.name if bad is not None else "<failed>",
            )
            return set(), {}

        self._completed = completed_raw
        self._errors = errors_raw
        self._started_at = started_at
        self._total_chunks = total_chunks
        return set(completed_raw), results_map

    def start(self, total_chunks: int) -> None:
        """开跑登记：追加 ``meta`` 头行。"""
        self._total_chunks = total_chunks
        self._started_at = utc_now()
        self._pending.append(
            {
                "type": "meta",
                "version": STATE_VERSION,
                "model": self.model,
                "pipeline_version": self.pipeline_version,
                "target_lang": self.target_lang,
                "total_chunks": self._total_chunks,
                "started_at": self._started_at,
            }
        )
        self.flush()

    def record(self, rec: ChunkResult, *, error: dict[str, Any] | None = None) -> None:
        """记录单块结果并按 ``save_every`` 追加落盘；重复 ``chunk_id`` 保留轨迹且回放时后写覆盖。"""
        self._completed[rec.chunk_id] = None
        row = rec.as_dict()
        entry: dict[str, Any] = {"type": "chunk", "record": row}
        if error is not None:
            err_row = {"chunk_id": rec.chunk_id, **error}
            self._errors.append(err_row)
            entry["error"] = err_row
        self._pending.append(entry)
        self._dirty += 1
        if self._dirty >= self.save_every:
            self.flush()

    def finish(self) -> None:
        """收尾：追加 ``finish`` 尾行并刷盘；有错误时落 ``errors_report.json``。"""
        finished_at = utc_now()
        self._pending.append({"type": "finish", "finished_at": finished_at})
        self.flush()
        if self._errors:
            atomic_json(self.outdir / self.ERRORS_FILE, self._errors)

    def flush(self) -> None:
        """将待写行追加写入 ``state.jsonl``（不重写历史行）。"""
        if self._pending:
            _append_jsonl_batch(self.state_path(), self._pending)
            self._pending.clear()
        self._dirty = 0

    def save_maps(
        self,
        *,
        chunks_map: object = None,
        placeholders_map: object = None,
        term_dict: object = None,
    ) -> None:
        """物化期一次写 chunks_map/placeholders_map/term_dict 三表。"""
        if chunks_map is not None:
            atomic_json(self.outdir / self.CHUNKS_MAP, chunks_map)
        if placeholders_map is not None:
            atomic_json(self.outdir / self.PLACEHOLDERS_MAP, placeholders_map)
        if term_dict is not None:
            atomic_json(self.outdir / self.GLOSSARY_FILE, term_dict)
