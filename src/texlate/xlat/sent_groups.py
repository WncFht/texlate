"""译期句级标记（``⟨1⟩``/``⟨1-2⟩``）注入、解析与校验（``xlat/sent_groups.py``）。

仅作用于具备 ≥2 句的散文分块（``para``/``abstract``/``caption``/``env_text``）：
- ``annotate_source_sentences`` 在句首注入 ``⟨n⟩``；
- ``parse_sentence_groups`` 从模型译文中解析并验证单调全覆盖与每组占位符守恒
  （支持 1:1、N:1 合并如 ``⟨1-2⟩`` 与重复同标记的 1:N 拆分），同时无条件剥除
  标记确保下游校验、缓存和排版零残留；
- 标记缺失或无效时返回 ``(clean_zh, None)``，绝不因句标失败阻断翻译。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Final

from texlate.core.sent_split import (
    MAX_SENT_GROUPS,
    PROSE_KINDS,
    normalize_sent_groups,
    split_en_source,
    trim_span,
)
from texlate.xlat.placeholders import TYPED_PH_RX

SENT_MARKER_RX: Final = re.compile(r"⟨(\d+)(?:-(\d+))?⟩")


def sent_groups_enabled(*, translation_only: bool, prompt_domain: str) -> bool:
    """仅在通用 LaTeX 翻译模式启用句级 ``⟨n⟩`` 标注与解析（排除 Hy-MT 与 prose 导出）。"""
    return not translation_only and prompt_domain == "latex"


def valid_sent_groups(value: object) -> bool:
    """校验 ``sent_groups`` 为合法且单调的 ``[[en_s, en_e, zh_s, zh_e], ...]`` 整数四元组列表。"""
    return normalize_sent_groups(value) is not None


def strip_sentence_markers(text: str, *, src: str | None = None) -> str:
    """剥除译文中的 ``⟨n⟩``/``⟨a-b⟩`` 句标；若原文自身含同形字面则原样保留。"""
    if src is not None and SENT_MARKER_RX.search(src):
        return text
    return SENT_MARKER_RX.sub("", text)


def annotate_source_sentences(src: str, kind: str) -> tuple[str, list[tuple[int, int]]]:
    """为多句散文块在每句句首注入 ``⟨1⟩``、``⟨2⟩``、… 并返回 ``(annotated, spans)``。"""
    if kind not in PROSE_KINDS or SENT_MARKER_RX.search(src):
        return src, []
    spans = split_en_source(src, kind)
    if len(spans) < 2 or len(spans) > MAX_SENT_GROUPS:  # noqa: PLR2004
        return src, []
    parts: list[str] = []
    pos = 0
    for idx, (s, _e) in enumerate(spans, 1):
        parts.append(src[pos:s])
        parts.append(f"⟨{idx}⟩")
        pos = s
    parts.append(src[pos:])
    return "".join(parts), spans


def _collect_marker_ranges(
    raw_zh: str,
    hits: list[re.Match[str]],
    n_spans: int,
) -> list[tuple[int, int, int, int]] | None:
    """校验句标区间单调全覆盖，并合并相邻重复句标（1:N 拆分）。"""
    clean_off = len(raw_zh[: hits[0].start()])
    merged: list[tuple[int, int, int, int]] = []
    expected = 1
    prev_rng: tuple[int, int] | None = None
    for i, hit in enumerate(hits):
        lo = int(hit.group(1))
        hi = int(hit.group(2) or hit.group(1))
        if lo < 1 or hi < lo or hi > n_spans:
            return None
        seg_end = hits[i + 1].start() if i + 1 < len(hits) else len(raw_zh)
        zh_s = clean_off
        zh_e = clean_off + (seg_end - hit.end())
        clean_off = zh_e
        rng = (lo, hi)
        if prev_rng == rng:
            p_lo, p_hi, p_zs, _p_ze = merged[-1]
            merged[-1] = (p_lo, p_hi, p_zs, zh_e)
            continue
        if lo != expected:
            return None
        merged.append((lo, hi, zh_s, zh_e))
        prev_rng = rng
        expected = hi + 1
    return merged if expected == n_spans + 1 else None


def parse_sentence_groups(
    src: str,
    raw_zh: str,
    spans: list[tuple[int, int]],
) -> tuple[str, list[list[int]] | None]:
    """解析并校验译文中的 ``⟨k⟩`` / ``⟨a-b⟩`` 标记，返回 ``(clean_zh, groups | None)``。"""
    clean_zh = strip_sentence_markers(raw_zh, src=src if not spans else None)
    if not spans:
        return clean_zh, None
    hits = list(SENT_MARKER_RX.finditer(raw_zh))
    if not hits or raw_zh[: hits[0].start()].strip():
        return clean_zh, None

    merged_ranges = _collect_marker_ranges(raw_zh, hits, len(spans))
    if merged_ranges is None:
        return clean_zh, None

    groups: list[list[int]] = []
    for lo, hi, zs_raw, ze_raw in merged_ranges:
        trimmed = trim_span(clean_zh, zs_raw, ze_raw)
        if trimmed is None:
            return clean_zh, None
        zh_s, zh_e = trimmed
        en_s, en_e = spans[lo - 1][0], spans[hi - 1][1]
        if Counter(TYPED_PH_RX.findall(src[en_s:en_e])) != Counter(
            TYPED_PH_RX.findall(clean_zh[zh_s:zh_e])
        ):
            return clean_zh, None
        groups.append([en_s, en_e, zh_s, zh_e])

    return clean_zh, groups


__all__ = [
    "MAX_SENT_GROUPS",
    "PROSE_KINDS",
    "SENT_MARKER_RX",
    "annotate_source_sentences",
    "normalize_sent_groups",
    "parse_sentence_groups",
    "sent_groups_enabled",
    "strip_sentence_markers",
    "valid_sent_groups",
]
