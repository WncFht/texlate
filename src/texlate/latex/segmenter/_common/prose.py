r"""``latex.segmenter._common.prose``: 散文参门控。"""

from __future__ import annotations

import re

from texlate.latex.tables import CS_RX, WORD_RX

_KEYVAL_GROUP_RX = re.compile(r"\s*(?:[\w@*.\-]+[ \t]*,[ \t]*)*[\w@*.\-]+[ \t]*=")
_COMMA_LIST_RX = re.compile(r"\s*[\w@*.\-/]+\s*(?:,\s*[\w@*.\-/]+\s*)*,?\s*")
_KV_COMMENT_RX = re.compile(r"(?<!\\)%[^\n\r]*")
_KEYVAL_ITEM_RX = re.compile(r"[\w@*.\-/!]+[ \t]*=")
_KEY_TOKEN_RX = re.compile(r"[\w@*.\-/!]+")


def _kv_list_shaped(ftext: str, cs: int, ce: int) -> bool:
    items = _KV_COMMENT_RX.sub(" ", ftext[cs:ce]).split(",")
    return any(_KEYVAL_ITEM_RX.search(it) for it in items) or all(
        bool(it.strip()) and _KEY_TOKEN_RX.fullmatch(it.strip()) is not None
        for it in items
    )


# 判形前剥离 \index/\label，防零宽标记打断词链
_ZERO_WIDTH_ARG_RX = re.compile(r"\\(?:index|label)\s*(?:\[[^\]\n]*\]\s*)?\{[^{}]*\}")
_OPAQUE_ARG_STRIP_RX = re.compile(r"%[^\n]*|" + CS_RX.pattern)
_OPAQUE_ARG_PROSE_RX = re.compile(
    r"[A-Za-z]{2,}(?:[ \t]*[,;:'’\-–—()/&]*[ \t\n]+[A-Za-z]{2,}){3,}"
)

_SWALLOW_ARG_NAMES = frozenset({"comment"})
_DEAD_ARG_NAMES = frozenset({"deleted", "removed"})
_DEAD_TAIL_NAMES = frozenset({"replaced"})


def _prose_word_hit(text: str) -> bool:
    for mm in _OPAQUE_ARG_PROSE_RX.finditer(text):
        words = WORD_RX.findall(mm.group(0))
        if len(words) >= 4 and not all(  # noqa: PLR2004 -- min prose word-run length
            w == w.upper() for w in words
        ):
            return True
    return False


def _prose_text_hit(text: str) -> bool:
    stripped = _KV_COMMENT_RX.sub(" ", text)
    if _COMMA_LIST_RX.fullmatch(stripped):
        return False
    if _kv_list_shaped(text, 0, len(text)):
        return False
    text = _ZERO_WIDTH_ARG_RX.sub(" ", text)
    text = _OPAQUE_ARG_STRIP_RX.sub(" ", text)
    return _prose_word_hit(text)


def _prose_arg_hit(name: str, nth: int, text: str) -> bool:
    if name in _SWALLOW_ARG_NAMES or name in _DEAD_ARG_NAMES:
        return False
    if name in _DEAD_TAIL_NAMES and nth != 0:
        return False
    return _prose_text_hit(text)
