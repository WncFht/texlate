"""行内 ``[[TAG_n]]`` marker 占位协议（碰撞回避 + 宽容调和，绝不因 marker 重试）。"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

INLINE_MARKER_MAX_CHARS = 40
INLINE_MARKER_WORDLESS_MAX_CHARS = 400
_TOKEN_GLUE = r"[0-9A-Za-z_./:#?=&%~@+\-]"  # noqa: S105 -- 正则字符类，非凭据
#: 取 4 而非 3，避开 det/dim/sin/log 等数学短函数名误判为散文词。
_PROSE_WORD_RE = re.compile(rf"(?<!{_TOKEN_GLUE})[^\W\d_]{{4,}}(?!{_TOKEN_GLUE})")


def _erase_marks(text: str) -> str:
    r"""抹掉组合记号与零宽连接符，避免天城文等被误判为 wordless。"""
    return "".join(
        c for c in text if c not in "‌‍" and unicodedata.category(c) not in ("Mn", "Mc")
    )


def is_wordless(text: str) -> bool:
    """渲染文本是否不含散文词（仅用于选择 marker 长度上限）。"""
    return _PROSE_WORD_RE.search(_erase_marks(text or "")) is None


#: 名字半部封顶 32，数字尾不封以容纳高号 token。
MARKER_RE = re.compile(r"\[\[[A-Z_]{1,32}\d*\]\]")

_NAME_RE = re.compile(r"[^A-Z_]+")


def marker_name(tag_name: str | None) -> str:
    """Token 的名字半部：tag 名归约成 ``[A-Z_]+``（``h1``→``H``，``code``→``CODE``）。"""
    name = _NAME_RE.sub("", (tag_name or "").upper())
    return name or "X"


def marker_token(name: str, ordinal: int) -> str:
    """拼 ``[[NAME_n]]``。"""
    return f"[[{name}_{ordinal}]]"


class Ordinals:
    """单文档单调序号供给。"""

    def __init__(self, start: int = 1) -> None:
        """设置起始序号。"""
        self.next = start

    def allocate(
        self, tag_name: str | None, *, occupied: str = "", taken: Iterable[str] = ()
    ) -> str:
        """签发在 ``occupied`` 与 ``taken`` 中未出现过的 ``[[NAME_n]]``。"""
        name = marker_name(tag_name)
        taken_set = set(taken)
        while True:
            token = marker_token(name, self.next)
            self.next += 1
            if token not in occupied and token not in taken_set:
                return token


def find_markers(text: str | None) -> list[str]:
    """``text`` 中的 marker 形 token，按首次出现序、去重。"""
    found: list[str] = []
    for match in MARKER_RE.finditer(text or ""):
        token = match.group(0)
        if token not in found:
            found.append(token)
    return found


def _issued_and_literal(
    sent: str, issued: Iterable[str] | None
) -> tuple[list[str], list[str]]:
    """区分我方签发 token 与源文自有字面同形 token（后者绝不清洗）。"""
    shaped = find_markers(sent)
    if issued is None:
        return shaped, []
    issued_list = list(issued)
    return issued_list, [token for token in shaped if token not in issued_list]


def reconcile_markers(
    sent: str, reply: str | None, issued: Iterable[str] | None = None
) -> str:
    """宽容调和回复中的 marker（剥臆造与重复，缺失按源序补到句尾；永不抛错）。"""
    if reply is None:
        reply = ""
    issued_list, literal = _issued_and_literal(sent, issued)
    seen: list[str] = []

    def keep(match: re.Match[str]) -> str:
        token = match.group(0)
        if token in issued_list:
            if token in seen:
                return ""
            seen.append(token)
            return token
        if token in literal:
            return token
        return ""

    out = MARKER_RE.sub(keep, reply)
    missing = [token for token in issued_list if token not in seen]
    if missing:
        out = (out.rstrip() + " " + " ".join(missing)).strip()
    return out


def marker_report(
    unit_name: str, sent: str, reply: str | None, issued: Iterable[str] | None = None
) -> str | None:
    """调和动作的一行描述；无事发生返回 ``None``。"""
    issued_list, literal = _issued_and_literal(sent, issued)
    got = find_markers(reply or "")
    missing = [token for token in issued_list if token not in got]
    invented = [
        token for token in got if token not in issued_list and token not in literal
    ]
    if not missing and not invented:
        return None
    parts = []
    if missing:
        parts.append(f"{len(missing)} marker(s) missing ({', '.join(missing)})")
    if invented:
        parts.append(f"{len(invented)} invented ({', '.join(invented)})")
    return f"{unit_name}: " + "; ".join(parts) + " — reconciled"


def split_on_markers(text: str, tokens: Iterable[str]) -> list[tuple[str, str]]:
    """``text`` 切成 ``("text"|"marker", value)`` 有序片段——写回的形状。"""
    tokens = list(tokens)
    if not tokens:
        return [("text", text)] if text else []
    pattern = re.compile("|".join(re.escape(t) for t in tokens))
    pieces: list[tuple[str, str]] = []
    position = 0
    for match in pattern.finditer(text):
        if match.start() > position:
            pieces.append(("text", text[position : match.start()]))
        pieces.append(("marker", match.group(0)))
        position = match.end()
    if position < len(text):
        pieces.append(("text", text[position:]))
    return pieces
