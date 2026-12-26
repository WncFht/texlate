r"""xlat 输入契约的低层共享模型（L0）。

``ChunkIn`` 是翻译管线的输入块类型；``KIND_ALIASES`` / ``normalize_kind``
是 scanner context → 六 kind 的归一表。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["KIND_ALIASES", "ChunkIn", "normalize_kind"]


@dataclass
class ChunkIn:
    """xlat 输入块（scanner Chunk 的轻量映射：`context` → `kind` 归一）。"""

    chunk_id: str
    content: str
    kind: str = "para"
    #: ``{ph_token: 原文 fragment}``——recover_copied_tokens 的判定底账；
    #: 给了才启用阶梯的抄回修复分支（None = 不武装，行为同旧版）。
    ph_fragments: dict[str, str] | None = None


#: 上游 scanner context → xlat kind 归一表
KIND_ALIASES: dict[str, str] = {
    "para": "para",
    "item": "para",
    "caption": "caption",
    "subcaption": "caption",
    "captionof": "caption",
    "title": "caption",
    "subtitle": "caption",
    "keywords": "caption",
    "section": "section_title",
    "subsection": "section_title",
    "subsubsection": "section_title",
    "chapter": "section_title",
    "section_title": "section_title",
    "paragraph": "section_title",
    "subparagraph": "section_title",
    "part": "section_title",
    "sect": "section_title",
    "subsect": "section_title",
    "abstract": "abstract",
    "abst": "abstract",
    "author": "para",
    "table_text": "table_text",
    "table": "table_text",
    "env_text": "env_text",
}


def normalize_kind(context: str) -> str:
    """Scanner context → 六 kind 之一；未知一律归 `para`（最宽条款兜底）。"""
    return KIND_ALIASES.get(context.strip().lower(), "para")
