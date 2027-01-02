"""L2 管线类型化配置、回调接口、异常与策略（``pipeline/config.py``）。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Protocol

from texlate.core.config import (
    ENV_FRONT_MATTER,
    ENV_NO_FIXLOOP,
    ENV_NO_LOGFIX,
    env_flag,
    env_str,
    opt_switch,
)
from texlate.core.contracts import (
    FRONT_MATTER_NAMES,
    TARGET_LANGS,
    usage_cache_hit_rate,
)
from texlate.pipeline.chunks import (
    chunk_db_id,
    chunk_error_code,
    chunk_to_in,
    delivered,
    delivered_db,
    dual_chunk_row,
    md_member_name,
    pdf_pages,
    scan_tree,
    zh_slot,
)
from texlate.pipeline.xlat_support import (
    PROMPT_PREFIX_FILE,
    auto_glossary_fn,
    drain_usage_meter,
    load_glossary,
    load_prompt_prefix,
    materialize_prompt_prefix,
    new_usage_meter,
    resolve_glossary_layers,
    resolve_glossary_path,
    resolve_prompt_prefix,
    save_prompt_prefix,
    translator_clients,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from texlate.compile.engine import Engine
    from texlate.compile.fix.types import LlmHook
    from texlate.compile.log.judge import Verdict
    from texlate.llm.terms.glossary import Glossary
    from texlate.llm.types import ChunkResult

_FRONT_MATTER_DEFAULT: Final[dict[str, bool]] = {
    "abstract": True,
    "title": True,
    "author": False,
}

SENTINELS: Final[frozenset[str]] = frozenset({".fetch-done", ".base-done"})

#: 构建目录内非 ``files`` 表登记但终态瘦身须保留的伴随文件与目录（单源事实）。
BUILD_SIDECAR_FILES: Final[tuple[str, ...]] = (
    "dual.json",
    "bib.json",
    "revision.json",
    "seqpos.json",
    "sentmap.json",
    "en.refs.json",
    "zh.refs.json",
    "en.pos",
    "zh.pos",
    "geomap.meta.json",
)
BUILD_SIDECAR_DIRS: Final[tuple[str, ...]] = ("fix-overlay",)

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


def context_guidance_of(options: Mapping[str, Any], config: Mapping[str, Any]) -> bool:
    """任务显式值优先，其次使用创建时的设置快照。"""
    return opt_switch(
        options, "context_guidance", lambda: bool(config.get("context_guidance", True))
    )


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
            fixloop=opt_switch(
                options,
                "fixloop",
                lambda: not env_flag(ENV_NO_FIXLOOP, default=False),
                explicit=fixloop_on,
            ),
            logfix=opt_switch(
                options,
                "logfix",
                lambda: not env_flag(ENV_NO_LOGFIX, default=False),
                explicit=logfix_on,
            ),
        )


def reject_verdict(verdict: object) -> bool:
    """判断修复或预检裁决字符串是否为 ``reject:<rid>`` 策略拒收。"""
    return str(verdict or "").startswith("reject:")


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


_ARTIFACT_FILE_FIELDS: Final[tuple[str, ...]] = (
    "en_pdf",
    "zh_pdf",
    "dual_pdf",
    "zh_src_zip",
    "dual_json",
    "compile_log",
    "md_zip",
    "en_html",
    "zh_html",
)


@dataclass(slots=True)
class BuildArtifacts:
    """落盘在 ``builds/rev-<N>-<engine>-<token>/`` 内的可交付构建产物集合。"""

    rev: int
    engine: str
    build_dir: Path
    en_pdf: Path | None = None
    zh_pdf: Path | None = None
    dual_pdf: Path | None = None
    zh_src_zip: Path | None = None
    dual_json: Path | None = None
    seqpos_json: Path | None = None
    compile_log: Path | None = None
    md_zip: Path | None = None
    en_html: Path | None = None
    zh_html: Path | None = None
    fix_overlay_dir: Path | None = None

    @property
    def files(self) -> dict[str, Path]:
        """由具名产物字段派生的 ``{db_kind: Path}`` 只读视图。"""
        out: dict[str, Path] = {}
        for name in _ARTIFACT_FILE_FIELDS:
            val = getattr(self, name)
            if val is not None:
                out[name] = val
        return out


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

    def check_cancelled(self) -> None:
        """若已触发协作式取消则抛出 ``asyncio.CancelledError``。"""
        if self.cancelled():
            raise asyncio.CancelledError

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
    context_guidance: bool = True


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
    "BUILD_SIDECAR_DIRS",
    "BUILD_SIDECAR_FILES",
    "ENV_FRONT_MATTER",
    "FIX_OVERLAY_EXTS",
    "FRONT_MATTER_NAMES",
    "NULL_SINK",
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
    "chunk_to_in",
    "context_guidance_of",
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
    "reject_verdict",
    "resolve_glossary_layers",
    "resolve_glossary_path",
    "resolve_prompt_prefix",
    "save_prompt_prefix",
    "scan_tree",
    "tgt_lang_name",
    "translator_clients",
    "usage_cache_hit_rate",
    "zh_slot",
]
