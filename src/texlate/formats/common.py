"""export 包共享件：错误族 + 统一报告 + ``glossary`` 入参归一 + 双驱骨架。"""

from __future__ import annotations

import logging
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, cast

import yaml

from texlate.formats.markers import reconcile_markers
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.engine.state import StateStore
from texlate.llm.protocol.placeholders import STUB_ONLY_RX as STUB_ONLY_RE
from texlate.llm.protocol.placeholders import diff as _ph_diff
from texlate.llm.terms.glossary import Glossary, TermEntry
from texlate.llm.types import ChunkResult, PipelineConfig

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from texlate.core.models import ChunkIn
    from texlate.llm.translator import Translator

log = logging.getLogger(__name__)


class ExportError(Exception):
    """导出管线基错。"""


class UnsupportedFormatError(ExportError):
    """输入不是可识别的 epub/docx。"""


class DrmError(ExportError):
    """EPUB 声明了技术保护措施（``rights.check_epub`` 判定）。"""


class FixedLayoutError(ExportError):
    """``rendition:layout=pre-paginated`` 的书插译必破版式——检测后拒翻。"""


class MalformedEpubError(ExportError):
    """zip/container/OPF 结构不合法。"""


@dataclass
class ExportReport:
    """EPUB/DOCX 导出统一报告。"""

    src: Path
    dst: Path
    format: str
    units: int
    translated: int
    unchanged: int
    skipped: int
    fault: int
    documents: int
    warnings: list[str] = field(default_factory=list)


#: ``export_*``/``translate_*`` 的 ``glossary`` 入参并集——归一处 ``coerce_glossary``。
GlossaryArg = Glossary | Mapping[str, str] | str | Path


@dataclass(frozen=True, slots=True)
class ExportOptions:
    """EPUB/DOCX 双语插译共享运行时选项（消除多层重复关键字透传）。"""

    target_lang: str = "zh-CN"
    state_dir: Path | None = None
    glossary: GlossaryArg | None = None
    on_result: Callable[[ChunkResult], None] | None = None
    on_chunks: Callable[[list[str]], None] | None = None
    model: str | None = None
    concurrency: int | None = None
    cache: dict[str, str] | None = None


def resolve_export_options(  # noqa: PLR0913 -- 向后兼容的公共关键字参数归一入口
    options: ExportOptions | None = None,
    *,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    on_chunks: Callable[[list[str]], None] | None = None,
    model: str | None = None,
    concurrency: int | None = None,
    cache: dict[str, str] | None = None,
) -> ExportOptions:
    """优先使用显式 ``options``，否则由平铺关键字参数构造 :class:`ExportOptions`。"""
    if options is not None:
        return options
    return ExportOptions(
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        on_chunks=on_chunks,
        model=model,
        concurrency=concurrency,
        cache=cache,
    )


#: 白名单防 OPF 正则文本替换时的 XML 注入。
_LANG_SAFE_RE = re.compile(r"[\w-]+")


def safe_language(language: str | None) -> str | None:
    """返回可安全写入 XML 的 BCP47 子集语言码；非法返回 ``None``。"""
    return language if language and _LANG_SAFE_RE.fullmatch(language) else None


def coerce_glossary(glossary: GlossaryArg | None) -> Glossary | None:
    """将 ``glossary`` 归一为 ``Glossary | None``；文件路径不存在或损坏抛 ``ExportError``。"""
    if glossary is None or isinstance(glossary, Glossary):
        return glossary
    if isinstance(glossary, Mapping):
        return Glossary(
            terms={
                en: TermEntry(en, str(zh).strip() or en, "user")
                for k, zh in glossary.items()
                if (en := str(k).strip())
            }
        )
    path = Path(glossary).expanduser()
    if not path.is_file():
        msg = f"glossary 文件不可读: {path}"
        raise ExportError(msg)
    try:
        return Glossary.load(user_path=path)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as e:
        msg = f"glossary 加载失败: {path} ({e})"
        raise ExportError(msg) from e


# ---------------------------------------------------------------- 双驱骨架


@dataclass
class ApplyCounts:
    """``apply_fn`` 计数包：插译成功/逐字同原文/真失败 + 插译警告。"""

    translated: int = 0
    unchanged: int = 0
    fault: int = 0
    warnings: list[str] = field(default_factory=list)


#: 导出目标语言码 → 提示词目标语言名映射表（与产品支持三语 ``zh-CN``/``zh-TW``/``en`` 对齐）
_TARGET_LANG_NAMES: Final[dict[str, str]] = {
    "zh-cn": "Chinese",
    "zh-tw": "Traditional Chinese",
    "en": "English",
}


def target_lang_name(lang: str | None) -> str:
    """将 BCP47 语言码映射为 ``PipelineConfig.tgt_lang`` 提示词目标语言名。"""
    if not lang:
        return "Chinese"
    low = lang.strip().lower()
    if low in _TARGET_LANG_NAMES:
        return _TARGET_LANG_NAMES[low]
    if low.startswith(("zh-tw", "zh-hant")):
        return "Traditional Chinese"
    if low.startswith("zh"):
        return "Chinese"
    if low.startswith("en"):
        return "English"
    return lang


class _ApplyUnit(Protocol):
    """``apply_translations`` 对单元的最低面：结果键 ``job_id`` + echo 比对 ``text``。"""

    job_id: str
    text: str


def _all_units(_unit: _ApplyUnit) -> bool:
    return True


def apply_translations[U: _ApplyUnit](
    units: Iterable[U],
    results: Mapping[str, ChunkResult],
    *,
    preview_zh: Callable[[U, ChunkResult], str],
    insert: Callable[[U, ChunkResult, str], str | None],
    counts_unchanged: Callable[[U], bool] = _all_units,
) -> ApplyCounts:
    """EPUB/DOCX 公共译文回放、unchanged 预判、插译与计数骨架。"""
    counts = ApplyCounts()
    for u in units:
        r = results.get(u.job_id)
        if r is None:
            continue
        if r.status in ("skipped", "fault"):
            if r.status == "fault":
                counts.fault += 1
            continue
        zh = preview_zh(u, r)
        if counts_unchanged(u) and (
            not zh.strip() or STUB_ONLY_RE.fullmatch(zh) or zh.strip() == u.text.strip()
        ):
            counts.unchanged += 1
            continue
        warn = insert(u, r, zh)
        if warn:
            counts.warnings.append(warn)
        counts.translated += 1
    return counts


def _export_validator(src: str, zh: str) -> str:
    """先用 ``reconcile_markers`` 宽容调和 marker 再对账，避免因 marker 差异重试。"""
    return _ph_diff(src, reconcile_markers(src, zh)).describe()


def _translator_model(translator: Translator, model: str | None = None) -> str:
    """从显式 ``model`` 或 translator（含包装链）解析真实模型名（告别硬编码 ``"export"``）。"""
    if model:
        return model
    seen: set[int] = set()
    cur: object = translator
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        for attr in ("model", "_model"):
            m = getattr(cur, attr, None)
            if isinstance(m, str) and m.strip():
                return m.strip()
        nxt = getattr(cur, "_inner", None)
        if nxt is None:
            nxt = getattr(cur, "translator", None)
        cur = nxt
    return type(translator).__name__


async def adrive_pipeline(  # noqa: PLR0913 -- 骨架即双驱共享参数面（chunks/翻译/断点/回调/apply/save）
    chunks: list[ChunkIn],
    *,
    translator: Translator,
    store: StateStore,
    options: ExportOptions,
    apply_fn: Callable[[Mapping[str, ChunkResult]], ApplyCounts],
    save_fn: Callable[[int], None],
    lang: str | None = None,
    reconcile_fn: Callable[[ChunkIn, str], str] | None = None,
) -> tuple[dict[str, ChunkResult], ApplyCounts]:
    """原生异步 ``XlatPipeline`` 全编排 + 半成品落盘——EPUB/DOCX 两驱动共用核心。"""
    g = coerce_glossary(options.glossary)
    cfg = PipelineConfig(
        tgt_lang=target_lang_name(lang),
        prompt_domain="prose",
    )
    if options.concurrency is not None:
        cfg.concurrency = max(1, options.concurrency)
    auto_fn = getattr(translator, "auto_glossary_fn", None)
    if auto_fn is not None:
        cfg.auto_glossary_fn = cast(
            "Callable[[list[str]], Awaitable[dict[str, str]]]", auto_fn
        )
    pipe = XlatPipeline(
        translator,
        config=cfg,
        state=store,
        glossary=g,
        validator=_export_validator if reconcile_fn is not None else None,
        cache=options.cache,
        on_result=options.on_result,
        reconcile_fn=reconcile_fn,
    )
    if options.on_chunks is not None:
        options.on_chunks([c.chunk_id for c in chunks])
    try:
        raw_results = await pipe.run(chunks)
        results = {r.chunk_id: r for r in raw_results}
    except BaseException:
        _completed, recs = store.load()
        partial = dict(recs.items())
        try:
            save_fn(apply_fn(partial).translated)
        except Exception as e:
            # salvage 失败给用户一行 warning 就够；traceback 细节留 DEBUG
            log.warning("partial export save failed: %s", e)
            log.debug("partial export save detail", exc_info=True)
        raise
    counts = apply_fn(results)
    save_fn(counts.translated)
    return results, counts


async def arun_export(  # noqa: PLR0913 -- 双驱共享参数面（adrive_pipeline 先例）
    src: Path,
    dst: Path,
    translator: Translator,
    *,
    options: ExportOptions,
    lang: str | None,
    chunks: list[ChunkIn],
    apply_fn: Callable[[Mapping[str, ChunkResult]], ApplyCounts],
    save_fn: Callable[[int], None],
    err_cls: type[ExportError],
    fmt: str,
    documents: int,
    pipeline_version: str,
    reconcile_fn: Callable[[ChunkIn, str], str] | None = None,
) -> ExportReport:
    """原生异步枚举后段公共尾：``StateStore`` → ``adrive_pipeline`` → 清理 → ``ExportReport``。"""
    state_dir = options.state_dir or dst.with_name(dst.name + ".state")
    store = StateStore(
        state_dir,
        model=_translator_model(translator, options.model),
        pipeline_version=pipeline_version,
        target_lang=target_lang_name(lang),
    )
    try:
        results, counts = await adrive_pipeline(
            chunks,
            translator=translator,
            store=store,
            options=options,
            apply_fn=apply_fn,
            save_fn=save_fn,
            lang=lang,
            reconcile_fn=reconcile_fn,
        )
    except RecursionError as e:
        msg = f"{fmt.upper()} 文档嵌套过深，无法翻译: {src.name}"
        raise err_cls(msg) from e

    if state_dir.exists():
        shutil.rmtree(state_dir, ignore_errors=True)
    n_skipped = sum(1 for r in results.values() if r.status == "skipped")
    return ExportReport(
        src=src,
        dst=dst,
        format=fmt,
        units=len(chunks),
        translated=counts.translated,
        unchanged=counts.unchanged,
        skipped=n_skipped,
        fault=counts.fault,
        documents=documents,
        warnings=counts.warnings,
    )
