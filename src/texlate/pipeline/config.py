"""L2 管线类型化配置、回调接口、状态映射与扫描/术语表辅助（``pipeline/config.py``）。

严格位于 L2 层：仅导入 ``core`` 与 L1 领域包，不依赖 ``server`` 或 ``cli``。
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
from texlate.core.fs import atomic_json, safe_is_file, safe_resolve
from texlate.latex.api import scan_tex_tree
from texlate.xlat.pipeline import chunk_to_in

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from texlate.compile.engine import Engine
    from texlate.compile.fixops.types import LlmHook
    from texlate.compile.judge import Verdict
    from texlate.core.models import ChunkIn
    from texlate.latex.model import ScanResult
    from texlate.xlat.client import ChatClient, UsageRecord
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.pipeline import ChunkResult
    from texlate.xlat.prompts import PaperPromptPrefix
    from texlate.xlat.state import ChunkRecord

#: L2 各管线共享的目标语言白名单（TeX / HTML / DOCX / EPUB / PDF）。
TARGET_LANGS: Final[frozenset[str]] = frozenset({"zh-CN", "zh-TW", "en"})

#: 冻结论文级前置 Prompt 的持久化文件名（位于 ``export-state/`` 目录下）。
PROMPT_PREFIX_FILE: Final = "prefix.json"

#: 前言要素开关白名单（供 ``options.front_matter`` 与 ``TEXLATE_FRONT_MATTER`` 使用）。
FRONT_MATTER_NAMES: Final[frozenset[str]] = frozenset({"abstract", "title", "author"})

_FRONT_MATTER_DEFAULT: Final[dict[str, bool]] = {
    "abstract": True,
    "title": True,
    "author": False,
}

#: 数据库分块状态与 XlatPipeline 状态的双向映射。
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

#: 不纳入 zh-src.zip 与 fix-overlay 差异对比的阶段哨兵文件。
SENTINELS: Final[frozenset[str]] = frozenset(
    {".fetch-done", ".base-done", ".splice-done", ".compile-done"}
)

#: 允许纳入 fix-overlay 快照与回放的 TeX 及支持文件后缀。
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


# ---------------------------------------------------------------- 异常定义


class PipelineError(Exception):
    """L2 统一管线编排基类异常。"""


class StageError(PipelineError):
    """带结构化错误码的管线阶段失败异常。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        stage: str | None = None,
    ) -> None:
        """保存结构化错误元信息与消息文本。"""
        self.code = code
        self.retryable = retryable
        self.stage = stage
        super().__init__(message)


class RouteRejectError(PipelineError):
    """工程路由拒收异常（如缺少主 .tex 文件或触发策略拒收）。"""


class ShareRejectError(PipelineError):
    """共享缓存包对账拒收异常。"""


# ---------------------------------------------------------------- 前言要素与修复策略


def default_front_matter() -> frozenset[str]:
    """解析默认前言要素集合（读取 ``TEXLATE_FRONT_MATTER``，默认 abstract+title）。"""
    raw = env_str(ENV_FRONT_MATTER)
    if not raw:
        return frozenset(k for k, v in _FRONT_MATTER_DEFAULT.items() if v)
    return frozenset(x.strip() for x in raw.split(",")) & FRONT_MATTER_NAMES


def front_matter_of(options: Mapping[str, Any]) -> frozenset[str]:
    """从 ``options.front_matter`` 解析本次任务生效的前言要素集合。"""
    fm = options.get("front_matter")
    if not isinstance(fm, dict):
        return default_front_matter()
    return frozenset(
        k for k in FRONT_MATTER_NAMES if bool(fm.get(k, _FRONT_MATTER_DEFAULT[k]))
    )


def tgt_lang_name(target_lang: str) -> str:
    """将产品语言码映射为翻译提示词使用的自然语言名称。"""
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
    """解析后的修复开关（优先级：显式参数 > options > ``TEXLATE_NO_*``，默认开启）。"""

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
        """统一解析 ``fixloop`` 与 ``logfix`` 开关。"""
        return cls(
            fixloop=_opt_switch(
                options, "fixloop", ENV_NO_FIXLOOP, explicit=fixloop_on
            ),
            logfix=_opt_switch(options, "logfix", ENV_NO_LOGFIX, explicit=logfix_on),
        )


def reject_verdict(verdict: object) -> bool:
    """判断修复或预检裁决字符串是否为 ``reject:<rid>`` 策略拒收。"""
    return str(verdict or "").startswith("reject:")


def precheck_reject(rep: Mapping[str, Any] | None) -> bool:
    """判断预检报告是否返回 ``reject:<rid>`` 拒收结论。"""
    return reject_verdict((rep or {}).get("verdict"))


# ---------------------------------------------------------------- 分块状态辅助


def chunk_db_id(src_file: str, byte_start: int, byte_end: int) -> str:
    """由 ``src_file:byte_start:byte_end`` 生成稳定的 24 位十六进制分块 ID。"""
    return hashlib.sha256(f"{src_file}:{byte_start}:{byte_end}".encode()).hexdigest()[
        :24
    ]


def delivered(status: str, translation: object) -> bool:
    """判定 XlatPipeline 结果是否已交付有效译文（``ok``/``partial`` 且非空）。"""
    return (
        status in ("ok", "partial")
        and isinstance(translation, str)
        and bool(translation)
    )


def delivered_db(status: str, translation: object) -> bool:
    """判定数据库分块行是否已交付有效译文（``status == 'ok'`` 且非空）。"""
    return status == "ok" and isinstance(translation, str) and bool(translation)


def zh_slot(row: Mapping[str, Any]) -> str:
    """从分块行提取可交付译文，非 ok 或非字符串返回空串。"""
    t = row.get("translation")
    return (
        t
        if delivered_db(str(row.get("status") or ""), t) and isinstance(t, str)
        else ""
    )


def chunk_error_code(rec: ChunkResult | ChunkRecord) -> str | None:
    """将 ``ChunkResult``/``ChunkRecord`` 的失败状态映射为规范错误码。"""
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
    """将分块行字典投影为 ``dual.json`` 的 ``chunks[]`` 条目格式。"""
    return {
        "seq": r["seq"],
        "chunk_id": r["chunk_id"],
        "src_file": r["src_file"],
        "en": r["src_text"],
        "zh": zh_slot(r),
        "kind": r["kind"],
        "status": str(r["status"]),
    }


# ---------------------------------------------------------------- 扫描与术语表辅助


def scan_tree(
    root: Path,
    *,
    front_matter: frozenset[str] = frozenset(),
    main: Path | None = None,
) -> tuple[list[tuple[Path, ScanResult]], list[ChunkIn], list[str], list[str]]:
    """调用 ``latex.api.scan_tex_tree`` 扫描 ``.tex`` 工程，返回 ``(scans, chunks, fault, support)``。"""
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
    """容错解析任务表 ``*_json`` 字段为字典（损坏或非对象返回 ``{}``）。"""
    try:
        data = json.loads(str(row.get(key) or "{}"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def resolve_glossary_path(gpath: str, glossary_dir: str, base_dir: Path) -> Path | None:
    """在受限根目录（依次为 ``base_dir``、``glossary_dir``）内解析相对术语表路径。"""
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
    """解析任务的 ``(user_layer, local_layer, user_rejected)`` 术语表路径。

    ``confined=True``（服务端/管线默认）严格限制 ``gpath`` 在 ``base_dir`` / ``gdir`` 内；
    ``confined=False``（CLI 本地打包）允许展开用户主目录路径。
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


def load_glossary(  # noqa: PLR0913 -- 显式分层术语表入参
    base_dir: Path,
    *,
    gpath: str = "",
    gdir: str = "",
    categories: Sequence[str] = (),
    on_warning: Callable[[str, str], None] | None = None,
    on_error: Callable[[Exception], None] | None = None,
) -> Glossary | None:
    """按内建 + 学科分类 + 用户层 + 工程本地层加载并合并 ``Glossary``。"""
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
    """为 ``XlatPipeline`` 构造带缓存的自动术语抽取回调。"""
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


def _blank_stage_usage() -> dict[str, Any]:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cached_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "truncated_calls": 0,
        "latency_s": 0.0,
    }


def new_usage_meter() -> tuple[dict[str, Any], Callable[[UsageRecord], None]]:
    """创建用量累计字典及对应的 ``ChatClient.usage_sink`` 回调。

    统一累计调用次数、输入/输出/缓存读取/缓存写入/思考 token、截断次数与分阶段明细 ``by_stage``。
    """
    meter: dict[str, Any] = {
        **_blank_stage_usage(),
        "by_stage": {},
    }

    def sink(rec: UsageRecord) -> None:
        prompt = int(rec.get("prompt_tokens", 0) or 0)
        completion = int(rec.get("completion_tokens", 0) or 0)
        cached = int(rec.get("cached_tokens", 0) or 0)
        cache_write = int(rec.get("cache_write_tokens", 0) or 0)
        reasoning = int(rec.get("reasoning_tokens", 0) or 0)
        latency = float(rec.get("latency_s", 0.0) or 0.0)
        stage = str(rec.get("stage") or "translate")
        outcome = str(rec.get("outcome") or "ok")
        is_trunc = 1 if outcome == "truncated" else 0

        meter["calls"] += 1
        meter["prompt_tokens"] += prompt
        meter["completion_tokens"] += completion
        meter["cached_tokens"] += cached
        meter["cache_write_tokens"] += cache_write
        meter["reasoning_tokens"] += reasoning
        meter["truncated_calls"] += is_trunc
        meter["latency_s"] += latency

        by_stage: dict[str, dict[str, Any]] = meter["by_stage"]
        st = by_stage.get(stage)
        if st is None:
            st = _blank_stage_usage()
            by_stage[stage] = st
        st["calls"] += 1
        st["prompt_tokens"] += prompt
        st["completion_tokens"] += completion
        st["cached_tokens"] += cached
        st["cache_write_tokens"] += cache_write
        st["reasoning_tokens"] += reasoning
        st["truncated_calls"] += is_trunc
        st["latency_s"] += latency

    return meter, sink


def save_prompt_prefix(path: Path, prefix: PaperPromptPrefix) -> None:
    """将冻结的 ``PaperPromptPrefix`` 原子持久化至 ``export-state/prefix.json``。"""
    to_dict = getattr(prefix, "to_dict", None)
    if callable(to_dict):
        data = to_dict()
    else:
        data = {
            "src_lang": prefix.src_lang,
            "tgt_lang": prefix.tgt_lang,
            "doc_glossary": dict(prefix.doc_glossary),
            "paper_ctx": prefix.paper_ctx,
            "ph_manifest": prefix.ph_manifest,
            "system": prefix.system,
            "cache_key": prefix.cache_key,
            "prompt_domain": str(getattr(prefix, "prompt_domain", "latex")),
        }
    atomic_json(path, data)


def _parse_prompt_prefix(raw: dict[str, Any]) -> PaperPromptPrefix | None:
    """将已反序列化的字典还原为 ``PaperPromptPrefix``，字段非法时返回 ``None``。"""
    from texlate.xlat.prompts import PaperPromptPrefix  # noqa: PLC0415

    from_dict = getattr(PaperPromptPrefix, "from_dict", None)
    if callable(from_dict):
        try:
            loaded = from_dict(raw)
        except (KeyError, TypeError, ValueError):
            return None
        return loaded if isinstance(loaded, PaperPromptPrefix) else None
    system = raw.get("system")
    cache_key = raw.get("cache_key")
    src_lang = raw.get("src_lang")
    tgt_lang = raw.get("tgt_lang")
    if not (
        isinstance(system, str)
        and system
        and isinstance(cache_key, str)
        and cache_key
        and isinstance(src_lang, str)
        and isinstance(tgt_lang, str)
    ):
        return None
    raw_gloss = raw.get("doc_glossary")
    doc_glossary = (
        {str(k): str(v) for k, v in raw_gloss.items()}
        if isinstance(raw_gloss, dict)
        else {}
    )
    paper_ctx = raw.get("paper_ctx")
    ph_manifest = raw.get("ph_manifest")
    return PaperPromptPrefix(
        system=system,
        cache_key=cache_key,
        src_lang=src_lang,
        tgt_lang=tgt_lang,
        doc_glossary=doc_glossary,
        paper_ctx=paper_ctx if isinstance(paper_ctx, str) else "",
        ph_manifest=ph_manifest if isinstance(ph_manifest, str) else "",
    )


def load_prompt_prefix(path: Path) -> PaperPromptPrefix | None:
    """从磁盘加载已持久化的 ``PaperPromptPrefix``；文件缺失或损坏时返回 ``None``。"""
    if not safe_is_file(path):
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return _parse_prompt_prefix(raw) if isinstance(raw, dict) else None


def materialize_prompt_prefix(
    chunk_rows: Sequence[Mapping[str, Any]],
    *,
    tgt_lang: str,
    src_lang: str = "English",
    glossary: Glossary | None = None,
) -> PaperPromptPrefix:
    """当 ``prefix.json`` 缺席时，根据分块输入与术语表优雅重建 ``PaperPromptPrefix``。"""
    from texlate.xlat import placeholders, prompts  # noqa: PLC0415

    texts = [str(r.get("src_text") or "") for r in chunk_rows]
    doc_glossary = glossary.doc_filter(texts) if glossary is not None else {}
    paper_ctx = next(
        (
            str(r.get("src_text") or "")[: prompts.PAPER_CTX_MAX_CHARS]
            for r in chunk_rows
            if str(r.get("kind") or "") == "abstract" and r.get("src_text")
        ),
        "",
    )
    ph_manifest = placeholders.render_placeholder_manifest(
        placeholders.collect_doc_placeholders(texts),
        max_chars=prompts.PH_MANIFEST_MAX_CHARS,
    )
    return prompts.build_paper_prefix(
        src_lang=src_lang,
        tgt_lang=tgt_lang,
        doc_glossary=doc_glossary,
        paper_ctx=paper_ctx,
        ph_manifest=ph_manifest,
    )


def drain_usage_meter(meter: dict[str, Any]) -> dict[str, Any]:
    """取出当前用量快照并清零计数器，确保多阶段增量落库不重复计账。"""
    snap: dict[str, Any] = {
        "calls": int(meter.get("calls", 0) or 0),
        "prompt_tokens": int(meter.get("prompt_tokens", 0) or 0),
        "completion_tokens": int(meter.get("completion_tokens", 0) or 0),
        "cached_tokens": int(meter.get("cached_tokens", 0) or 0),
        "cache_write_tokens": int(meter.get("cache_write_tokens", 0) or 0),
        "reasoning_tokens": int(meter.get("reasoning_tokens", 0) or 0),
        "truncated_calls": int(meter.get("truncated_calls", 0) or 0),
        "latency_s": float(meter.get("latency_s", 0.0) or 0.0),
        "by_stage": {
            str(k): dict(v)
            for k, v in (meter.get("by_stage") or {}).items()
            if isinstance(v, dict)
        },
    }
    meter.update(_blank_stage_usage())
    meter["by_stage"] = {}
    return snap


def usage_cache_hit_rate(prompt_tokens: int, cached_tokens: int) -> float:
    """计算输入缓存命中率（范围 ``0.0..1.0``，保留 4 位小数）。"""
    if prompt_tokens <= 0 or cached_tokens <= 0:
        return 0.0
    return round(min(1.0, max(0.0, cached_tokens / prompt_tokens)), 4)


def pdf_pages(pdf: Path) -> int:
    """使用 pypdf 统计 PDF 页数（读取失败或缺失时返回 0）。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415

        return len(PdfReader(str(pdf)).pages)
    except Exception:  # noqa: BLE001
        return 0


def md_member_name(src_file: str, seen: set[str]) -> str:
    """将 TeX 源文件路径规范化为安全且唯一的 ``.md`` 压缩包成员名。"""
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


# ---------------------------------------------------------------- 报告槽、回调、配置与结果


class ReportSink(Protocol):
    """面向 CLI 与基准测试的轻量级进度事件接收槽。"""

    def event(self, kind: str, payload: dict[str, Any]) -> None:
        """上报一条结构化事件。"""
        ...


class _NullSink:
    def event(self, kind: str, payload: dict[str, Any]) -> None:
        _ = (kind, payload)


NULL_SINK: Final[ReportSink] = _NullSink()


@dataclass(slots=True)
class BuildArtifacts:
    """落盘在 ``builds/rev-<N>-<engine>/`` 内的可交付构建产物集合。"""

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
    #: 数据库产物类型（``en_pdf``、``zh_pdf``、``dual_json`` 等）到绝对路径的映射。
    files: dict[str, Path] = field(default_factory=dict)


@dataclass(slots=True)
class PipelineCallbacks:
    """连接 L2 ``pipeline`` 与 L3 ``cli`` / ``server`` 的可选回调集合。"""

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
        """上报阶段切换事件。"""
        if self.on_stage is not None:
            self.on_stage(stage, message, progress)

    def progress(self, value: int) -> None:
        """上报百分比进度更新。"""
        if self.on_progress is not None:
            self.on_progress(value)

    def log(self, line: str) -> None:
        """上报诊断日志行。"""
        if self.on_log is not None:
            self.on_log(line)

    def warning(self, code: str, message: str) -> None:
        """上报面向用户的结构化告警。"""
        if self.on_warning is not None:
            self.on_warning(code, message)

    def fixloop(self, payload: dict[str, Any]) -> None:
        """上报修复循环完成后的结构化摘要。"""
        if self.on_fixloop is not None:
            self.on_fixloop(payload)

    def logfix(self, payload: dict[str, Any]) -> None:
        """上报日志级修复完成后的结构化摘要。"""
        if self.on_logfix is not None:
            self.on_logfix(payload)

    def cancelled(self) -> bool:
        """若已触发协作式取消则返回 ``True``。"""
        return bool(self.should_cancel is not None and self.should_cancel())

    def sink_event(self, kind: str, payload: dict[str, Any]) -> None:
        """向已配置的事件槽发送结构化遥测事件。"""
        self.sink.event(kind, payload)


@dataclass(slots=True)
class RunConfig:
    """L2 统一管线的强类型运行配置。"""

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
    """L2 统一管线执行的结构化返回结果。"""

    status: str  # 取值："clean" | "partial" | "fail" | "done" | "fault"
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
    "PROMPT_PREFIX_FILE",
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
    "drain_usage_meter",
    "dual_chunk_row",
    "front_matter_of",
    "load_glossary",
    "load_prompt_prefix",
    "materialize_prompt_prefix",
    "md_member_name",
    "new_usage_meter",
    "pdf_pages",
    "precheck_reject",
    "reject_verdict",
    "resolve_glossary_layers",
    "resolve_glossary_path",
    "row_json",
    "save_prompt_prefix",
    "scan_tree",
    "tgt_lang_name",
    "usage_cache_hit_rate",
    "zh_slot",
]
