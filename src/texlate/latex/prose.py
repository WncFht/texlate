r"""散文门：判定 chunk 或文件是否含可译散文。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from texlate.latex.placeholder import PH_RX
from texlate.latex.tables import CHUNK_ARG_NAMES

if TYPE_CHECKING:
    from collections.abc import Iterable

    from texlate.latex.model import Chunk

_ARGSPEC_STRUCT_CTX: frozenset[str] = frozenset(
    {
        "CorrectChoice",
        "alert",
        "answerline",
        "choice",
        "fillin",
        "framesubtitle",
        "frametitle",
        "intertext",
        "pdfbookmark",
        "question",
        "shortintertext",
        "structure",
        "subpart",
        "texorpdfstring",
        "textenv",
    }
)

_ENV_INTERNAL_CTX: frozenset[str] = frozenset(
    {
        "tablenotetext",
        "tablecomments",
        "pinlabel",
    }
)

PROSE_CONTEXTS: frozenset[str] = (
    frozenset(CHUNK_ARG_NAMES | {"abstract"} | _ARGSPEC_STRUCT_CTX) - _ENV_INTERNAL_CTX
)

# 不含 and/not/or/if/for（与 PostScript 算子重名）
FUNCWORDS: frozenset[str] = frozenset(
    {
        "about",
        "after",
        "again",
        "against",
        "all",
        "almost",
        "already",
        "also",
        "although",
        "always",
        "among",
        "any",
        "are",
        "because",
        "been",
        "before",
        "being",
        "between",
        "both",
        "but",
        "can",
        "cannot",
        "could",
        "does",
        "during",
        "each",
        "especially",
        "even",
        "finally",
        "firstly",
        "few",
        "from",
        "furthermore",
        "generally",
        "had",
        "has",
        "have",
        "hence",
        "here",
        "how",
        "however",
        "instead",
        "into",
        "its",
        "just",
        "many",
        "may",
        "meanwhile",
        "might",
        "more",
        "moreover",
        "most",
        "much",
        "must",
        "namely",
        "nearly",
        "never",
        "now",
        "of",
        "often",
        "once",
        "only",
        "other",
        "otherwise",
        "our",
        "over",
        "own",
        "particularly",
        "per",
        "quite",
        "rather",
        "respectively",
        "same",
        "secondly",
        "shall",
        "should",
        "since",
        "some",
        "still",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "therefore",
        "these",
        "they",
        "this",
        "those",
        "though",
        "through",
        "thus",
        "together",
        "too",
        "upon",
        "usually",
        "very",
        "via",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "within",
        "without",
        "would",
        "yet",
    }
)

_MIN_FUNCWORDS = 3
_WORD_RX = re.compile(r"[a-z]{3,}")


def is_prose(chunk: Chunk) -> bool:
    """判定单块是否为散文（结构 ctx 命中或不同功能词 ≥3）。"""
    if chunk.context in PROSE_CONTEXTS:
        return True
    text = PH_RX.sub(" ", chunk.content)
    return has_prose_words(text)


def has_prose_words(text: str) -> bool:
    """判定文本是否含足够多的不同功能词。"""
    hits = {w for w in _WORD_RX.findall(text.lower()) if w in FUNCWORDS}
    return len(hits) >= _MIN_FUNCWORDS


def file_has_prose(chunks: Iterable[Chunk]) -> bool:
    """任一块是散文即返回 True。"""
    return any(is_prose(c) for c in chunks)
