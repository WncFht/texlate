"""断点续跑 state 与段级缓存键（``segment_key``）。

- ``state.jsonl`` 五表之一：纯 append-only JSONL（``meta`` / ``chunk`` / ``finish``
  三类行），每块 O(1) 追加写盘彻底消除全表重写 $O(N^2)$ 写放大；崩溃截断
  末行时只 warn 跳过该行，已完块 100% 保留；其余四表 ``chunks_map/
  placeholders_map/glossary(term_dict)/errors_report`` 由 ``StateStore`` 一并管理。
- ``segment_key``：段级缓存键 ``sha256(source + role + 失效标签 + masked 快照)``，
  由上层 SQLite / 内存缓存统一消费（已移除遗留 JSON 磁盘缓存原型）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from texlate.core.config import utc_now
from texlate.core.fs import atomic_json
from texlate.core.sent_split import normalize_sent_groups

try:
    import fcntl
except ImportError:  # 无 fcntl 平台（win 等）→ 追加写退化为无锁
    fcntl = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Iterable

log = logging.getLogger(__name__)

STATE_VERSION = "1.0"


# ``atomic_json`` / ``_replace_retry`` 已统一上收至 ``texlate.core.fs``。


def _append_jsonl_batch(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    r"""单次追加多行 JSONL（0600 建档 + flock 串行化，O(batch) 零重写）。

    若旧文件因崩溃截断在行中（末字节非 ``\n``），先补写换行再追加，
    避免新记录粘连进残行导致续跑数据丢失。
    """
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


def _quarantine(path: Path, why: str, *args: object) -> None:
    """损坏文件改名隔离：`*-invalid-<rand>` 兄弟名 + warn，不删（留诊断现场）。

    `why` 为含 ``→ quarantined as %s`` 尾位的 log.warning 格式串（如
    ``"state %s corrupted (%s) → quarantined as %s"``），`args` 为其参数——
    隔离目标名由本函数统一生成并以末位 ``%s`` 补入，四处损坏出口共用同一命名口径。
    """
    bad = path.with_name(f"{path.stem}-invalid-{secrets.token_hex(4)}{path.suffix}")
    path.rename(bad)
    log.warning(why, *args, bad.name)


# ---------------------------------------------------------------- 缓存键


def segment_key(
    source: str,
    role: str,
    *,
    invalidation_tags: Iterable[str] = (),
    masked_snapshot: str = "",
) -> str:
    """段级缓存键：source + role + 失效标签 + masked/protected 快照。

    失效 tag 按需追加（如 accent/声明/数量级命中才加）；``masked_snapshot``
    是占位符布局摘要（如 ``repr(sorted(ph 位置/类型))``）——token 布局变则
    key 变，改 prompt 措辞由上层版本键失效。
    """
    material = source if not role else f"{role}\x00{source}"
    for tag in invalidation_tags:
        material += f"\x00{tag}"
    if masked_snapshot:
        material += f"\x00masked\x00{masked_snapshot}"
    return hashlib.sha256(material.encode()).hexdigest()


# ---------------------------------------------------------------- StateStore


@dataclass
class ChunkRecord:
    """`results[]` 里一条 chunk 记录。"""

    chunk_id: str
    source: str
    translation: str
    status: str = "ok"  # ok | skipped | fault | partial
    kind: str = "para"
    batched: bool = False
    batch_id: str | None = None
    skipped: bool = False
    skip_reason: str = ""
    attempts: int = 0
    warnings: list[str] = field(default_factory=list)
    #: 失败成因（""|auth|provider|crash|validate）——error_code 归一输入
    error_kind: str = ""
    #: 译期句级对齐区间 ``[[en_s, en_e, zh_s, zh_e], ...]``（可选，供原生 ``tlxs.*`` 注标）
    sent_groups: list[list[int]] | None = None

    @classmethod
    def from_dict(cls, r: dict[str, Any]) -> ChunkRecord:
        """``state.jsonl`` chunk 记录 dict → ``ChunkRecord``（字段级容错解析的唯一入口）。

        坏字段抛 ``KeyError``/``TypeError``/``ValueError``——调用方逐条隔离跳记。
        """
        return cls(
            chunk_id=str(r["chunk_id"]),
            source=str(r.get("source", "")),
            translation=str(r.get("translation", "")),
            status=str(r.get("status", "ok")),
            kind=str(r.get("kind", "para")),
            batched=bool(r.get("batched", False)),
            batch_id=r.get("batch_id"),
            skipped=bool(r.get("skipped", False)),
            skip_reason=str(r.get("skip_reason", "")),
            attempts=int(r.get("attempts", 0)),
            warnings=list(r.get("warnings") or []),
            error_kind=str(r.get("error_kind") or ""),
            sent_groups=normalize_sent_groups(r.get("sent_groups")),
        )

    def as_dict(self) -> dict[str, Any]:
        """→ ``state.jsonl`` chunk 记录 dict（``record()`` 落盘形态的唯一出处）。"""
        out: dict[str, Any] = {
            "chunk_id": self.chunk_id,
            "source": self.source,
            "translation": self.translation,
            "status": self.status,
            "kind": self.kind,
            "batched": self.batched,
            "batch_id": self.batch_id,
            "skipped": self.skipped,
            "skip_reason": self.skip_reason,
            "attempts": self.attempts,
            "warnings": self.warnings,
            "error_kind": self.error_kind,
        }
        if self.sent_groups is not None:
            out["sent_groups"] = self.sent_groups
        return out

    @property
    def fell_back(self) -> bool:
        """``skipped`` 读别名——与 ``ChunkResult.fell_back`` 同词，``ChunkResult | ChunkRecord`` 联合消费面读单名。"""
        return self.skipped


class StateStore:
    """`output/{paper}/` 五表 + append-only `state.jsonl` 的统一落盘口。

    - `record(rec)`：completed+results 追加，按 `save_every` 以 O(1) 追加行写入 `state.jsonl`。
    - `save_maps(chunks_map, placeholders_map, glossary)`：物化期一次写三表。
    - `load()`：续跑逐行回放 `state.jsonl` → (completed 集合，results 表)；崩溃截断行仅跳过不丢整档。
    """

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
        #: 每完成 `save_every` 块追加刷盘一次（默认逐块 O(1) 追加）
        self.save_every = max(1, save_every)
        self._completed: dict[str, None] = {}  # dict 当有序 set——重试块不重复登记
        self._results: list[dict[str, Any]] = []
        self._errors: list[dict[str, Any]] = []
        self._pending: list[dict[str, Any]] = []
        self._started_at = utc_now()
        self._finished_at: str | None = None
        self._total_chunks = 0
        self._dirty = 0

    # ------------------------------------------------------------ state.jsonl

    def state_path(self) -> Path:
        """state.jsonl 路径。"""
        return self.outdir / self.STATE_FILE

    def load(self) -> tuple[set[str], dict[str, ChunkRecord]]:  # noqa: C901, PLR0912, PLR0915 -- 逐行回放 + 单行容错与整档隔离
        """续跑加载 → (completed 集合，chunk_id→ChunkRecord)。

        逐行解析 ``state.jsonl``：单行崩溃截断/畸形仅 warn 跳过，不丢已完块；
        若全文件零有效行且存在损坏行（或非 UTF-8 字节），改名隔离回空。
        """
        path = self.state_path()
        if not path.exists():
            return set(), {}
        try:
            raw_bytes = path.read_bytes()
        except OSError as e:
            _quarantine(path, "state %s corrupted (%s) → quarantined as %s", path, e)
            return set(), {}

        completed_raw: dict[str, None] = {}
        results_map: dict[str, ChunkRecord] = {}
        results_raw: list[dict[str, Any]] = []
        errors_raw: list[dict[str, Any]] = []
        started_at = self._started_at
        finished_at = self._finished_at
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
                    rec = ChunkRecord.from_dict(rec_raw)
                except (KeyError, TypeError, ValueError) as e:
                    bad_lines += 1
                    log.warning("state record skipped: %s", e)
                    continue
                completed_raw[rec.chunk_id] = None
                results_map[rec.chunk_id] = rec
                results_raw.append(rec_raw)
                err = obj.get("error")
                if isinstance(err, dict):
                    errors_raw.append(err)
                valid_lines += 1
            elif kind == "finish":
                if isinstance(obj.get("finished_at"), str):
                    finished_at = obj["finished_at"]
                valid_lines += 1
            else:
                bad_lines += 1
                log.warning("state %s line %d unknown type %r", path, idx, kind)

        if valid_lines == 0 and bad_lines > 0:
            _quarantine(
                path,
                "state %s corrupted (%d bad lines, 0 valid) → quarantined as %s",
                path,
                bad_lines,
            )
            return set(), {}

        self._completed = completed_raw
        self._results = results_raw
        self._errors = errors_raw
        self._started_at = started_at
        self._finished_at = finished_at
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

    def record(self, rec: ChunkRecord, *, error: dict[str, Any] | None = None) -> None:
        """完成一块：completed+results 追加，按 save_every 以 O(1) 追加行落盘。

        续跑重试会让同一 chunk_id 二次经过——completed 按 key 去重
        （jsonl 仍各追加一条，留重试审计痕迹，load() 后者覆盖前者）。
        """
        self._completed[rec.chunk_id] = None
        row = rec.as_dict()
        self._results.append(row)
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
        self._finished_at = utc_now()
        self._pending.append({"type": "finish", "finished_at": self._finished_at})
        self.flush()
        if self._errors:
            atomic_json(self.outdir / self.ERRORS_FILE, self._errors)

    def flush(self) -> None:
        """将待写行追加写入 ``state.jsonl``（不重写历史行）。"""
        if self._pending:
            _append_jsonl_batch(self.state_path(), self._pending)
            self._pending.clear()
        self._dirty = 0

    # ------------------------------------------------------------ 其余四表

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
