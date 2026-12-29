r"""L0 跨层共享占位符、控制词接缝与技术负载原语（``core/nets.py``）。

仅保留被 ``arxiv`` / ``latex`` / ``compile`` / ``pipeline`` / ``server`` 共同消费的
底层原语；翻译校验网簇（``bare_cs_net`` / ``dangerous_cs_net`` / ``ph_in_cs_net`` /
``residual_en_net`` 等）宿于 ``texlate.xlat.validate._nets``。
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "JSON_FENCE_RX",
    "PH_RX",
    "TECH_CHAR_RX",
    "PhIssuer",
    "cs_events_spans",
    "needs_seam_space",
    "technical_payload",
]

#: LLM JSON 应答的 ```json fence 剥皮（``xlat.pipeline`` 与 ``pipeline.llmfix`` 共用）。
JSON_FENCE_RX: Final = re.compile(
    r"^\s*```[A-Za-z]*\s*\n(?P<body>.*?)\n?\s*```\s*$", re.DOTALL
)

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


#: 控制序列与数学定界符单遍扫描正则。
_BARE_CS_SCAN_RX: Final = re.compile(r"\\[a-zA-Z][a-zA-Z@]*|\\.|\$")


def cs_events_spans(
    masked: str,
) -> tuple[list[tuple[str, int]], list[tuple[int, int]]]:
    r"""``(cs 名+pos 事件, 配对数学 span 表)``——单遍扫描产物。"""
    css: list[tuple[str, int]] = []
    evs: list[tuple[str, int]] = []
    for m in _BARE_CS_SCAN_RX.finditer(masked):
        t, p = m.group(0), m.start()
        if t[0] == "\\" and len(t) > 1 and t[1].isalpha():
            css.append((t[1:], p))
        elif t == "$" or t in ("\\(", "\\)", "\\[", "\\]"):
            evs.append((t, p))
    return css, _math_spans(evs)


def _math_spans(evs: list[tuple[str, int]]) -> list[tuple[int, int]]:
    r"""定界符事件 → 配对数学区间（``$..$``/``$$..$$``/``\\(..\\)``/``\\[..\\]``）。"""
    closer = {"\\(": "\\)", "\\[": "\\]"}
    spans: list[tuple[int, int]] = []
    open_: tuple[str, int] | None = None
    i = 0
    while i < len(evs):
        d, p = evs[i]
        nxt = evs[i + 1] if i + 1 < len(evs) else None
        pair = nxt is not None and nxt[0] == "$" and nxt[1] == p + 1
        if open_ is None:
            if d == "$":
                open_ = ("$$", p) if pair else ("$", p)
                i += pair
            elif d in closer:
                open_ = (d, p)
        elif open_[0] == "$$":
            if d == "$" and pair:
                spans.append((open_[1], p + 2))
                open_ = None
                i += 1
        elif open_[0] == "$":
            if d == "$":
                spans.append((open_[1], p + 1))
                open_ = None
        elif d == closer[open_[0]]:
            spans.append((open_[1], p + len(d)))
            open_ = None
        i += 1
    return spans


#: 「技术负载 token」字符特征（数字/=<>_{}\/.()[]:*+）。
TECH_CHAR_RX: Final = re.compile(r"[\d=<>_{}\\/.()\[\]:*+]")
_TECH_SHARE: Final = 0.5
_ENUM_MARKER_RX: Final = re.compile(r"[(\[]?[a-z0-9]{1,4}[)\]]")


def technical_payload(core: str) -> bool:
    """Run 是否技术负载（命令行/XML/代码/查询 payload）而非英文散句。"""
    toks = core.split()
    if not toks:
        return False
    tech = sum(
        1
        for t in toks
        if (TECH_CHAR_RX.search(t) or t.startswith("-"))
        and _ENUM_MARKER_RX.fullmatch(t) is None
    )
    return tech / len(toks) >= _TECH_SHARE


#: 严格接缝控制词尾正则（孤 ``\@`` 不算控制词尾）。
_CS_LETTER_TAIL_RX: Final = re.compile(r"\\[a-zA-Z@]*[a-zA-Z]\Z")


def _starts_letter(s: str) -> bool:
    r"""首字符是 ASCII 字母（TeX 控制词名续名判据——``\\foo``+``中`` 不算熔合）。"""
    return bool(s) and s[0].isascii() and s[0].isalpha()


def needs_seam_space(prev: str, nxt: str) -> bool:
    r"""``prev`` 尾落 ``\letters`` 控制词形 + ``nxt`` ASCII 字母头 → 接缝补 ``" "`` 判据。"""
    return _starts_letter(nxt) and _CS_LETTER_TAIL_RX.search(prev) is not None
