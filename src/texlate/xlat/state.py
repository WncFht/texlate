"""断点续跑 state + 段级缓存（docs/spec/translate.md）。

- `state.jsonl` 五表之一：纯 append-only JSONL（`meta` / `chunk` / `finish`
  三类行），每块 O(1) 追加写盘彻底消除全表重写 $O(N^2)$ 写放大；崩溃截断
  末行时只 warn 跳过该行，已完块 100% 保留；其余四表 `chunks_map/
  placeholders_map/glossary(term_dict)/errors_report` 由 `StateStore` 一并管理。
- `atomic_json`：tmp+rename+0600（tmp 名带 uuid 防同路径并发写撞）。
- 缓存双层键（照 texglot §3 教科书结构）：
    段级 `sha256(source + role + 失效标签 + masked/protected 快照)`——
    失效 tag 按需追加，masked/protected 快照使 token 布局变则 key 变；
    文件级 `sha256(prompt_version + base_url + model + lang + glossary + context)`
    → `cache-{16h}.json`。
- 缓存读入逐条再校验，损坏文件改名隔离不删（`*-invalid-<rand>.json`）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from texlate.textutil import utc_now

try:
    import fcntl
except ImportError:  # 无 fcntl 平台（win 等）→ 追加写退化为无锁
    fcntl = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Iterable

log = logging.getLogger(__name__)

STATE_VERSION = "1.0"


#: ``_replace_retry`` 尝试上限——读者持柄是微秒/毫秒级瞬态，~0.3s
#: 预算足够；超限上抛意味着真锁/ACL 拒绝而非并发抖动
_REPLACE_ATTEMPTS = 60


def _replace_retry(src: Path, dst: Path) -> None:
    """``os.replace`` + win32 并发读柄抖动退避重试。

    win32 对已打开目标文件拒绝 rename/replace（POSIX 无此限）——另一
    线程读柄的瞬时窗口内并发写会撞 ``PermissionError``。POSIX 侧同路
    实现：真拒也只是在原报错前多等 ~0.3s。
    """
    for _ in range(_REPLACE_ATTEMPTS - 1):
        try:
            src.replace(dst)
        except PermissionError:
            time.sleep(0.005)
        else:
            return
    src.replace(dst)


def atomic_json(path: Path, obj: object) -> None:
    """tmp+rename+0600 原子落盘。tmp 名带随机后缀防同路径并发撞名。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
        Path(tmp_name).chmod(0o600)
        _replace_retry(Path(tmp_name), path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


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

    失效 tag 按需追加（如 accent/声明/数量级命中才加）；`masked_snapshot`
    是占位符布局摘要（如 `repr(sorted(ph 位置/类型))`）——token 布局变则
    key 变，改 prompt 措辞由 `prompt_version` 走文件级键失效。
    """
    material = source if not role else f"{role}\x00{source}"
    for tag in invalidation_tags:
        material += f"\x00{tag}"
    if masked_snapshot:
        material += f"\x00masked\x00{masked_snapshot}"
    return hashlib.sha256(material.encode()).hexdigest()


def file_cache_key(  # noqa: PLR0913 -- 缓存键六个成分字段，spec 定案公式
    *,
    prompt_version: str,
    base_url: str,
    model: str,
    lang: str,
    glossary: object = None,
    context: str = "",
) -> str:
    """文件级缓存键 → `cache-{16hex}.json` 文件名。"""
    payload = json.dumps(
        {
            "version": prompt_version,
            "base": base_url,
            "model": model,
            "language": lang,
            "glossary": glossary,
            "context": context,
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def load_cache(path: Path) -> dict[str, str]:
    """读段级缓存；损坏文件改名隔离（不删——留诊断现场），返回干净 dict。"""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError) as e:
        _quarantine(path, "cache %s corrupted (%s) → quarantined as %s", path, e)
        return {}
    if not isinstance(data, dict):
        # 顶层非 dict 同属损坏——与 StateStore.load 同口径隔离留诊断现场
        _quarantine(
            path,
            "cache %s malformed (top-level %s) → quarantined as %s",
            path,
            type(data).__name__,
        )
        return {}
    # 逐条再校验：只留 str→str 条目
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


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

    @classmethod
    def from_dict(cls, r: dict[str, Any]) -> ChunkRecord:
        """state.json ``results[]`` 一条 → ``ChunkRecord``（字段级容错解析的唯一入口）。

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
        )

    def as_dict(self) -> dict[str, Any]:
        """→ state.json ``results[]`` 条目 dict（``record()`` 落盘形态的唯一出处）。"""
        return {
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

    @property
    def fell_back(self) -> bool:
        """``skipped`` 读别名——与 ``ChunkResult.fell_back`` 同词，``ChunkResult | ChunkRecord`` 联合消费面读单名。"""
        return self.skipped


class StateStore:
    """`output/{paper}/` 五表 + append-only `state.jsonl` + 段级缓存的统一落盘口。

    - `record(rec)`：completed+results 追加，按 `save_every` 以 O(1) 追加行写入 `state.jsonl`。
    - `save_maps(chunks_map, placeholders_map, glossary)`：物化期一次写三表。
    - `load()`：续跑逐行回放 `state.jsonl` → (completed 集合，results 表)；崩溃截断行仅跳过不丢整档。
    - 缓存：`cache_path(file_key)` → `load_cache`/`save_cache`。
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
        save_every: int = 1,
    ) -> None:
        """`outdir` 为 output/{paper}/ 目录；`save_every` 控制追加批量（≥1）。"""
        self.outdir = Path(outdir)
        self.model = model
        self.pipeline_version = pipeline_version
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

    # ------------------------------------------------------------ 段级缓存

    def cache_path(self, file_key: str) -> Path:
        """`cache-{file_key16}.json`."""
        return self.outdir / f"cache-{file_key}.json"

    def load_cache(self, file_key: str) -> dict[str, str]:
        """读段级缓存（损坏隔离）。"""
        return load_cache(self.cache_path(file_key))

    def save_cache(self, file_key: str, cache: dict[str, str]) -> None:
        """写段级缓存（全表原子重写——texglot 的 O(n²) 写放大已知）。"""
        atomic_json(self.cache_path(file_key), cache)
