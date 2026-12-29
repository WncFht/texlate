"""L2 翻译支撑原语：术语表分层加载、冻结前缀持久化、用量计量与客户端收集（``pipeline/_xlat_support.py``）。"""

from __future__ import annotations

import json
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from texlate.core.fs import atomic_json, safe_is_file, safe_resolve
from texlate.xlat.client import ChatClient

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from texlate.xlat.client import UsageRecord
    from texlate.xlat.glossary import Glossary
    from texlate.xlat.prompts import PaperPromptPrefix

#: 冻结论文级前置 Prompt 的持久化文件名（位于 ``export-state/`` 目录下）。
PROMPT_PREFIX_FILE: Final = "prefix.json"


def translator_clients(tr: object) -> list[ChatClient]:
    """收集翻译器或其包装对象下持有的全部 ``ChatClient`` 实例。"""
    raw = getattr(tr, "clients", None)
    if raw is not None:
        return [c for c in raw if isinstance(c, ChatClient)]
    single = getattr(tr, "client", None)
    return [single] if isinstance(single, ChatClient) else []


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


def save_prompt_prefix(path: Path, prefix: PaperPromptPrefix) -> None:
    """将冻结的 ``PaperPromptPrefix`` 原子持久化至 ``export-state/prefix.json``。"""
    atomic_json(path, prefix.to_dict())


def load_prompt_prefix(path: Path) -> PaperPromptPrefix | None:
    """从磁盘加载已持久化的 ``PaperPromptPrefix``；文件缺失或损坏时返回 ``None``。"""
    from texlate.xlat.prompts import PaperPromptPrefix  # noqa: PLC0415

    if not safe_is_file(path):
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        loaded = PaperPromptPrefix.from_dict(raw)
    except (KeyError, TypeError, ValueError):
        return None
    if not loaded.system or not loaded.cache_key:
        return None
    return loaded


def materialize_prompt_prefix(  # noqa: PLR0913 -- 重建冻结前缀可选参数面
    chunk_rows: Sequence[Mapping[str, Any]],
    *,
    tgt_lang: str,
    src_lang: str = "English",
    glossary: Glossary | None = None,
    auto_terms: Mapping[str, str] | None = None,
    prompt_domain: Literal["latex", "prose"] = "latex",
    context_guidance: bool = True,
) -> PaperPromptPrefix:
    """当 ``prefix.json`` 缺席时，根据分块输入、自动/人工术语表重建 ``PaperPromptPrefix``。"""
    from texlate.xlat.prompts import document_prefix  # noqa: PLC0415

    return document_prefix(
        ((str(r.get("kind") or ""), str(r.get("src_text") or "")) for r in chunk_rows),
        src_lang=src_lang,
        tgt_lang=tgt_lang,
        glossary=glossary,
        auto_terms=auto_terms,
        prompt_domain=prompt_domain,
        context_guidance=context_guidance,
    )


def resolve_prompt_prefix(  # noqa: PLR0913 -- 前缀三级决议参数面
    *,
    work_dir: Path,
    chunk_rows: Sequence[Mapping[str, Any]],
    tgt_lang: str,
    prefix: PaperPromptPrefix | None = None,
    glossary: Glossary | None = None,
    context_guidance: bool = True,
    materialize: bool = True,
) -> PaperPromptPrefix | None:
    """优先复用显式前缀，其次加载 ``export-state/prefix.json``，按需重建。"""
    if prefix is not None:
        return prefix
    loaded = load_prompt_prefix(work_dir / "export-state" / PROMPT_PREFIX_FILE)
    if loaded is not None or not materialize:
        return loaded
    return materialize_prompt_prefix(
        chunk_rows,
        tgt_lang=tgt_lang,
        context_guidance=context_guidance,
        glossary=glossary,
    )


__all__ = [
    "PROMPT_PREFIX_FILE",
    "auto_glossary_fn",
    "drain_usage_meter",
    "load_glossary",
    "load_prompt_prefix",
    "materialize_prompt_prefix",
    "new_usage_meter",
    "resolve_glossary_layers",
    "resolve_glossary_path",
    "resolve_prompt_prefix",
    "save_prompt_prefix",
    "translator_clients",
    "usage_cache_hit_rate",
]
