r"""xlat 输入契约与跨层占位符原语（L0）。

``ChunkIn`` 是翻译管线的输入块类型；``KIND_ALIASES`` / ``normalize_kind``
是 scanner context → 六 kind 的归一表；``PH_RX`` / ``PhIssuer`` 是
``[[TYPE_n]]`` 占位符词法与单调签发器单源。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

__all__ = ["KIND_ALIASES", "PH_RX", "ChunkIn", "PhIssuer", "normalize_kind"]

#: 带号占位符 ``[[TYPE_n]]`` 整 token 形（无分组：findall 直接出整 token）。
PH_RX: Final = re.compile(r"\[\[[A-Z_]+_\d+\]\]")


class PhIssuer:
    r"""``[[TYPE_n]]`` 单调签发器（跨层单源，裸名 ``str`` 面）。"""

    __slots__ = ("_n",)

    def __init__(self) -> None:
        """计数器归零。"""
        self._n = 0

    def new(
        self,
        typ: str,
        body: str,
        ph_map: dict[str, str],
        reserved: set[str] | frozenset[str] | None = None,
    ) -> str:
        """签发 ``[[typ_n]]`` 并把本体登记进 ``ph_map``。"""
        while True:
            self._n += 1
            ph = f"[[{typ}_{self._n}]]"
            if ph not in ph_map and (reserved is None or ph not in reserved):
                break
        ph_map[ph] = body
        return ph


@dataclass
class ChunkIn:
    """xlat 输入块（scanner Chunk 的轻量映射：`context` → `kind` 归一）。"""

    chunk_id: str
    content: str
    kind: str = "para"
    #: ``{ph_token: 原文 fragment}``——recover_copied_tokens 的判定底账；
    #: 给了才启用阶梯的抄回修复分支（None = 不启用）。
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
