r"""散文门：判定 chunk 或文件是否含可译散文。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from texlate.core.text import technical_payload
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
_CELL_WORD_RX = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")
_CELL_DIGIT_RX = re.compile(r"\d")
_CELL_IDENT_RX = re.compile(r"[a-z_][a-z0-9_]*,?")
_CELL_ELISION_RX = re.compile(r"[a-z]+'[A-Z]")
_CELL_LINKERS: frozenset[str] = frozenset(
    {
        "al",
        "d",
        "da",
        "das",
        "de",
        "del",
        "den",
        "der",
        "des",
        "di",
        "dos",
        "du",
        "e",
        "el",
        "het",
        "i",
        "l",
        "la",
        "le",
        "ten",
        "ter",
        "van",
        "von",
        "y",
    }
)
_CELL_MIN_WORDS = 4
_CELL_FULL_WORDS = 8
_CELL_MIN_LATIN = 18
_CELL_NAME_MIN = 3
_CELL_NAME_CAP_SHARE = 0.70
_CELL_IDENT_MIN = 6
_CELL_IDENT_SHARE = 0.6
_CELL_IDENT_COMMA_SHARE = 0.5


def _is_name_or_ident_cell(core: str, words: list[str]) -> bool:
    if len(words) >= _CELL_NAME_MIN:
        cap = sum(
            1
            for w in words
            if w[:1].isupper()
            or w.lower() in _CELL_LINKERS
            or _CELL_ELISION_RX.match(w)
        )
        if cap / len(words) >= _CELL_NAME_CAP_SHARE:
            return True
    toks = core.split()
    if len(toks) >= _CELL_IDENT_MIN:
        ident = sum(1 for t in toks if _CELL_IDENT_RX.fullmatch(t))
        comma = sum(1 for t in toks if t.endswith(","))
        if (
            ident / len(toks) >= _CELL_IDENT_SHARE
            and comma / len(toks) >= _CELL_IDENT_COMMA_SHARE
        ):
            return True
    return False


def is_translatable_cell(text: str) -> bool:
    """无 LLM 依赖的纯词法表格单元格可译性判定（供原生 ``tabular`` 切分复用）。"""
    core = text.strip("()[].,:;!?' \t\n-")
    if not core:
        return False
    words = _CELL_WORD_RX.findall(core)
    latin = sum(1 for ch in core if ch.isascii() and ch.isalpha())
    if len(words) < _CELL_MIN_WORDS or latin < _CELL_MIN_LATIN:
        return False
    if len(words) < _CELL_FULL_WORDS:
        toks = core.split()
        dig = sum(1 for t in toks if _CELL_DIGIT_RX.search(t))
        if dig * 2 >= len(toks):
            return False
        segs = [s.strip() for s in core.split(",") if s.strip()]
        if len(segs) >= 2 and all(  # noqa: PLR2004 -- 至少两个逗号分段才视作小写词表
            len(_CELL_WORD_RX.findall(s)) == 1 and s.islower() for s in segs
        ):
            return False
    return not technical_payload(core) and not _is_name_or_ident_cell(core, words)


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
