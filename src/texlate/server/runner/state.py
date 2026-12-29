"""任务执行器状态原语：内存凭据、SQLite 分块桥接、段级缓存与产物路径辅助。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from texlate.arxiv.fetch import normalize_arxiv_id
from texlate.core.config import ENV_COMPILE_TIMEOUT, env_float, opt_switch
from texlate.core.fs import sha256_file
from texlate.core.logging import scrub
from texlate.core.sent_split import normalize_sent_groups
from texlate.llm.engine.state import StateStore
from texlate.llm.gateway.client import normalize_base_url
from texlate.llm.protocol.prompts import PROMPT_VERSION, document_prefix
from texlate.llm.terms.glossary import _default_user_path as user_glossary_path
from texlate.llm.types import ChunkResult
from texlate.pipeline.config import (
    chunk_error_code,
    context_guidance_of,
    resolve_glossary_layers,
)
from texlate.pipeline.share import (
    cache_scope,
    glossary_content_hash,
    share_manifest,
)
from texlate.server.common import confine_task_path, published_input_root
from texlate.server.schemas.common import KIND_URL, URL_KIND
from texlate.server.settings import (
    COMPILE_TIMEOUT_MAX_S,
    DEFAULT_COMPILE_TIMEOUT_S,
)
from texlate.server.store import DB_TO_PIPE, FAILED_DB, PIPE_TO_DB, row_json

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from texlate.core.models import ChunkIn
    from texlate.llm.channels.routing import RoutedChannel
    from texlate.llm.protocol.prompts import PaperPromptPrefix
    from texlate.llm.terms.glossary import Glossary
    from texlate.llm.types import PipelineConfig
    from texlate.server.auth import AuthContext
    from texlate.server.store import Store

#: 各阶段进度区间（取源 / 解析 / 翻译 / 编译）。
PROGRESS: Final[dict[str, tuple[int, int]]] = {
    "fetching": (3, 9),
    "parsing": (9, 25),
    "translating": (25, 85),
    "compiling": (90, 99),
}


def env_timeout(name: str, default: float) -> float:
    """读取正值且受上限约束的超时环境变量，非法时回退 ``default``。"""
    v = env_float(name, default)
    return v if 0.0 < v <= COMPILE_TIMEOUT_MAX_S else default


COMPILE_TIMEOUT: Final = env_timeout(ENV_COMPILE_TIMEOUT, DEFAULT_COMPILE_TIMEOUT_S)


def file_meta(path: Path) -> tuple[int, str]:
    """返回磁盘文件的 ``(字节长度, sha256_hex)``（流式计算避免整文件读入内存）。"""
    return path.stat().st_size, sha256_file(path)


def artifact_urls(store: Store, task_id: str) -> dict[str, str]:
    """根据已登记文件记录构建 ``{db_kind: /api/files/{task_id}/{url_kind}}``。"""
    return {
        kind: f"/api/files/{task_id}/{KIND_URL.get(kind, kind)}"
        for kind in store.files.list_files(task_id)
    }


def scrub_deep(value: Any, api_key: str) -> Any:  # noqa: ANN401
    """递归脱敏可 JSON 序列化载荷中的敏感凭据。"""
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
    """将已完成分块比例线性映射到翻译阶段进度区间（25..85）。"""
    lo, hi = PROGRESS["translating"]
    return min(hi, lo + int((hi - lo) * done / max(1, total)))


def share_pack_manifest_for_row(
    task_root: Path, row: Mapping[str, Any]
) -> dict[str, object] | None:
    """根据任务数据库行与 ``base/`` 术语表层级构造 7 字段共享包清单。"""
    base, ver = normalize_arxiv_id(str(row.get("arxiv_id") or ""))
    if not base:
        return None
    cfg = row_json(row, "config_json")
    opts = row_json(row, "options_json")
    base_dir = published_input_root(task_root, row) / "base"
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
    """从 ``store.files.list_files(task_id)`` 解析 ``{zh-src.zip, zh.pdf, dual.json}`` 路径。"""
    files = store.files.list_files(task_id)
    out: dict[str, Path] = {}
    for db_kind, arcname in (
        ("zh_src_zip", "zh-src.zip"),
        ("zh_pdf", "zh.pdf"),
        ("dual_json", "dual.json"),
    ):
        rec = files.get(db_kind)
        if rec is None:
            continue
        cand = confine_task_path(task_root, str(rec["path"]), must_exist=True)
        if cand is not None:
            out[arcname] = cand
    return out


# ---------------------------------------------------------------- Secrets & RunContext


@dataclass(slots=True)
class Secrets:
    """仅存内存的调用凭据（绝不落盘至 SQLite 或日志）。"""

    api_key: str = field(default="", repr=False)
    base_url: str = ""
    model: str = ""
    dialect: str = "auto"
    source: str = "none"
    channel_id: str = ""
    pinned: RoutedChannel | None = field(default=None, repr=False)

    @classmethod
    def from_auth(cls, auth: AuthContext, *, model: str = "") -> Secrets:
        """从已解析的 ``AuthContext`` 构造 ``Secrets``。"""
        return cls(
            api_key=auth.api_key,
            base_url=auth.base_url,
            model=model,
            dialect=auth.dialect,
            source=auth.source,
            channel_id=auth.channel_id,
            pinned=auth.pinned,
        )


@dataclass(frozen=True, slots=True)
class RunContext:
    """传给 ``translator_factory`` 的轻量不可变运行上下文。"""

    task_id: str
    row: dict[str, Any]
    secrets: Secrets
    root: Path
    memo: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- DBStateBridge & SegmentCache


class WorkingChunks:
    """已有发布时只在本轮内存中合并译块，验收时整批提交。"""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        """索引本轮解析结果。"""
        self.rows = rows
        self.by_id = {r["chunk_id"]: r for r in rows}

    def apply(self, updates: list[tuple[str, dict[str, Any]]]) -> None:
        """按 chunk_id 应用翻译、环境判定和共享包对账结果；未同步句组时清旧偏移。"""
        for cid, fields in updates:
            row = self.by_id[cid]
            row.update(fields)
            if ("translation" in fields and "sent_groups" not in fields) or (
                "sent_groups" in fields and fields["sent_groups"] is None
            ):
                row.pop("sent_groups", None)


class DBStateBridge:
    """由 SQLite ``chunks`` 表驱动的 ``StateStore`` 兼容适配器。"""

    def __init__(
        self,
        store: Store,
        task_id: str,
        *,
        rows: list[dict[str, Any]] | None = None,
        state_dir: Path | None = None,
        working: WorkingChunks | None = None,
    ) -> None:
        """绑定指定存储实例与任务 ID。"""
        self.working = working
        self._store = store
        self._task_id = task_id
        self._rows = rows
        self._state_dir = state_dir
        self.buffer: list[ChunkResult] = []

    def load(self) -> tuple[set[str], dict[str, ChunkResult]]:
        """加载已持久化的分块状态行，返回 ``(已完成 ID 集合, 记录字典)``。"""
        completed: set[str] = set()
        recs: dict[str, ChunkResult] = {}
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
                attempts = int(r.get("attempts", 0))
            except (TypeError, ValueError):
                attempts = 0
            try:
                warnings = json.loads(r["warnings"]) if r.get("warnings") else []
            except (TypeError, ValueError):
                warnings = []
            rec = ChunkResult(
                chunk_id=r["chunk_id"],
                source=r["src_text"],
                translation=r["translation"] or "",
                status=DB_TO_PIPE[status],
                kind=r["kind"],
                attempts=attempts,
                warnings=warnings,
                sent_groups=normalize_sent_groups(r.get("sent_groups")),
            )
            recs[rec.chunk_id] = rec
            if status == "ok":
                completed.add(rec.chunk_id)
        return completed, recs

    def record(self, rec: ChunkResult, *, error: dict[str, Any] | None = None) -> None:
        """将单个分块结果暂存到缓冲区，待下次批量刷盘。"""
        del error
        self.buffer.append(rec)

    def start(self, total_chunks: int) -> None:
        """翻译启动时持久化总分块数（保留已被 env_judge 拦截的全量基数）。"""
        if self.working is not None:
            return
        total = (
            max(total_chunks, len(self._rows))
            if self._rows is not None
            else total_chunks
        )
        self._store.tasks.update_fields(self._task_id, total_chunks=total)

    def finish(self) -> None:
        """满足 ``StateStore`` 协议的空收尾钩子。"""

    def save_maps(
        self,
        *,
        chunks_map: object = None,
        placeholders_map: object = None,
        term_dict: object = None,
    ) -> None:
        """将可选的诊断映射文件持久化到 ``state_dir``。"""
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
    """面向 ``XlatPipeline(cache=...)`` 的 ``translation_cache`` 表映射适配器。"""

    def __init__(
        self,
        store: Store,
        *,
        prefix: str,
        model: str,
        target_lang: str,
    ) -> None:
        """初始化绑定配置前缀的段级缓存。"""
        self._store = store
        self._prefix = prefix
        self._model = model
        self._lang = target_lang
        self._pending: dict[str, str] = {}
        self._written: dict[str, str] = {}
        self._pre: dict[str, str] | None = None
        self.hits = 0

    def bind_document(
        self,
        inputs: list[ChunkIn],
        cfg: PipelineConfig,
        glossary: Glossary | None,
    ) -> PaperPromptPrefix | None:
        """预热前绑定实际上下文。自动词表命中时按当前模板重建前缀，缺失时保留延迟抽词。"""
        fragments = [(c.kind, c.content) for c in inputs]

        def build(terms: dict[str, str] | None = None) -> PaperPromptPrefix:
            return document_prefix(
                fragments,
                src_lang=cfg.src_lang,
                tgt_lang=cfg.tgt_lang,
                glossary=glossary,
                auto_terms=terms,
                prompt_domain=cfg.prompt_domain,
                context_guidance=cfg.context_guidance,
            )

        base = build()
        self._prefix += ":" + base.cache_key
        extract = cfg.auto_glossary_fn
        if extract is None:
            return base

        # 抽词看全文。缓存只保留自动词表，system 由当前模板与人工词表重建。
        doc = hashlib.sha256(
            json.dumps(fragments, ensure_ascii=False).encode()
        ).hexdigest()
        scope = self._full("auto:" + doc)
        key = scope + ":terms"
        raw = self._store.cache.cache_get(key)
        if raw is not None:
            try:
                terms = json.loads(raw)
            except (ValueError, RecursionError):
                terms = None
            if (
                isinstance(terms, dict)
                and terms
                and all(isinstance(v, str) for v in terms.values())
            ):
                prefix = build(terms)
                self._prefix = scope + ":" + prefix.cache_key
                return prefix

        # 词表丢失时无法确认原译文使用的前缀，跳过旧条目的预热。
        self._pre = {}

        # 同文并发抽词可能得到不同结果，译文始终按实际使用的前缀隔离。
        async def remember(texts: list[str]) -> dict[str, str]:
            self._prefix = scope + ":" + base.cache_key
            terms = await extract(texts)
            # 空表也可能来自传输失败，不能阻止下一次构建重新提取。
            if not terms:
                return {}
            prefix = build(terms)
            self._store.cache.flush_puts(
                [(key, json.dumps(terms, ensure_ascii=False), self._model, self._lang)]
            )
            self._prefix = scope + ":" + prefix.cache_key
            return terms

        cfg.auto_glossary_fn = remember
        return None

    def _full(self, seg_key: str) -> str:
        return f"{self._prefix}:{seg_key}"

    def prewarm(self, seg_keys: Iterable[str]) -> None:
        """单次 SQLite 查询批量预热候选缓存键。"""
        full = [self._full(k) for k in dict.fromkeys(seg_keys)]
        cut = len(self._prefix) + 1
        self._pre = {
            k[cut:]: v for k, v in self._store.cache.cache_get_many(full).items()
        }

    def __contains__(self, seg_key: object) -> bool:
        """判断 ``seg_key`` 是否命中内存缓冲区或 SQLite 缓存。"""
        if not isinstance(seg_key, str):
            return False
        if seg_key in self._pending or seg_key in self._written:
            return True
        if self._pre is not None:
            return seg_key in self._pre
        return self._store.cache.cache_contains(self._full(seg_key))

    def __getitem__(self, seg_key: str) -> str:
        """读取 ``seg_key`` 对应的缓存译文并累计命中计数。"""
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
        """将译文暂存至待写入缓冲，待下次批量刷盘。"""
        self._pending[seg_key] = translation

    def __delitem__(self, seg_key: str) -> None:
        """从内存与 SQLite 中剔除失效的缓存条目。"""
        self._pending.pop(seg_key, None)
        self._written.pop(seg_key, None)
        if self._pre is not None:
            self._pre.pop(seg_key, None)
        self._store.cache.cache_delete(self._full(seg_key))

    def __len__(self) -> int:
        """返回待刷盘条目数。"""
        return len(self._pending)

    def drain(self) -> list[tuple[str, str, str, str]]:
        """取出待写入批次供 SQLite 单事务原子落盘。"""
        out = [
            (self._full(k), v, self._model, self._lang)
            for k, v in self._pending.items()
        ]
        self._written.update(self._pending)
        self._pending.clear()
        return out

    def repend(self, puts: list[tuple[str, str, str, str]]) -> None:
        """当 SQLite 批量事务回滚时，将已取出的写入项放回待写缓冲。"""
        cut = len(self._prefix) + 1
        for key, translation, _model, _lang in puts:
            self._pending[key[cut:]] = translation


class NullSegmentCache:
    """用于模拟运行或显式禁用缓存（``no_seg_cache``）的空段级缓存。"""

    hits: int = 0

    def prewarm(self, _seg_keys: Iterable[str]) -> None:
        """空预热实现。"""

    def __contains__(self, _seg_key: object) -> bool:
        """对所有键固定返回 ``False``。"""
        return False

    def __getitem__(self, seg_key: str) -> str:
        """对所有键固定抛出 ``KeyError``。"""
        raise KeyError(seg_key)

    def __setitem__(self, _seg_key: str, _translation: str) -> None:
        """空写入实现。"""

    def __delitem__(self, _seg_key: str) -> None:
        """空删除实现。"""

    def __len__(self) -> int:
        """固定返回 0。"""
        return 0

    def drain(self) -> list[tuple[str, str, str, str]]:
        """返回空写入批次。"""
        return []

    def repend(self, _puts: list[tuple[str, str, str, str]]) -> None:
        """空回滚恢复实现。"""


#: 段级缓存前缀语义版本，独立于软件包版本。
CACHE_SCHEMA_VERSION: Final = "v3"


def _cache_prefix(material: str, secrets: Secrets, tenant: str) -> str:
    """按材料指纹与 ``cache_scope()`` 生成段级缓存前缀。"""
    route = [
        tenant,
        secrets.channel_id,
        normalize_base_url(secrets.base_url),
        secrets.dialect,
        secrets.model,
        material,
    ]
    prefix = hashlib.sha256(json.dumps(route).encode()).hexdigest()
    if cache_scope() == "per_key":
        kfp = hashlib.sha256(secrets.api_key.encode()).hexdigest()[:16]
        prefix = f"k{kfp}:{prefix}"
    return prefix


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
    tenant: str = "local",
) -> SegmentCache | NullSegmentCache:
    """按配置指纹构造 ``SegmentCache``；模拟或禁用缓存时返回 ``NullSegmentCache``。"""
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
    context = context_guidance_of(options, cfg)
    material = (
        f"{CACHE_SCHEMA_VERSION}|{PROMPT_VERSION}|{model}|{target_lang}|ctx={int(context)}|"
        f"{ghash}|ag={int(ag)}|re={reasoning_effort}"
    )
    return SegmentCache(
        store,
        prefix=_cache_prefix(material, secrets, tenant),
        model=model,
        target_lang=target_lang,
    )


def make_resid_segment_cache(  # noqa: PLR0913 -- 租户、渠道、模型和语言独立限定缓存范围
    store: Store,
    *,
    model: str,
    target_lang: str,
    secrets: Secrets,
    options: Mapping[str, Any],
    tenant: str = "local",
) -> SegmentCache | NullSegmentCache:
    """构造残英清扫专属 ``SegmentCache``（排除 ``ghash``/``ag``/``re``，防调参失效）。"""
    if options.get("mock_run") or options.get("no_seg_cache"):
        return NullSegmentCache()
    material = f"{CACHE_SCHEMA_VERSION}|{PROMPT_VERSION}|resid|{model}|{target_lang}"
    return SegmentCache(
        store,
        prefix=_cache_prefix(material, secrets, tenant),
        model=model,
        target_lang=target_lang,
    )


def flush_chunk_updates(  # noqa: PLR0913, PLR0917 -- 显式桥接存储与缓存
    store: Store,
    task_id: str,
    state: DBStateBridge,
    cache: SegmentCache | NullSegmentCache,
    status_map: dict[str, str],
    tokens_est: int | None = None,
) -> dict[str, int] | None:
    """在单次 SQLite 事务中批量刷入暂存的分块结果与段级缓存写入项。"""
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
                    "sent_groups": normalize_sent_groups(rec.sent_groups),
                },
            )
        )
    n_done = sum(v in DB_TO_PIPE for v in status_map.values())
    n_failed = sum(v in FAILED_DB for v in status_map.values())
    counts: dict[str, int] = {
        "total": len(status_map),
        "done": n_done,
        "cached": cache.hits,
        "failed": n_failed,
        "progress": translate_progress(n_done, len(status_map)),
    }
    if tokens_est is not None:
        counts["tokens"] = tokens_est
    if state.working is not None:
        state.working.apply(updates)
        state.buffer.clear()
        return counts
    puts = cache.drain()
    try:
        store.flush_chunk_batch(task_id, updates, puts, counts)
    except Exception:
        cache.repend(puts)
        raise
    state.buffer = []
    return counts


__all__ = [
    "CACHE_SCHEMA_VERSION",
    "COMPILE_TIMEOUT",
    "KIND_URL",
    "PROGRESS",
    "URL_KIND",
    "DBStateBridge",
    "NullSegmentCache",
    "RunContext",
    "Secrets",
    "SegmentCache",
    "WorkingChunks",
    "artifact_urls",
    "env_timeout",
    "file_meta",
    "flush_chunk_updates",
    "make_resid_segment_cache",
    "make_segment_cache",
    "scrub_deep",
    "share_artifact_paths",
    "share_pack_manifest_for_row",
    "translate_progress",
]
