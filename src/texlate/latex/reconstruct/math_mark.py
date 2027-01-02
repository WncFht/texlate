r"""确定性公式锚点编号、``\TlxMB``/``\TlxME``/``\TlxDE``/``\TlxDM`` 标记正则与展示公式内锚注入。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.core.models import PH_RX
from texlate.core.texscan import BEGIN_DOC_RX, mask_tex
from texlate.latex.chars import is_escaped_bs, match_brace, match_bracket
from texlate.latex.placeholder import CHUNK_RX
from texlate.latex.tables import REGISTRY, EnvFlags

if TYPE_CHECKING:
    from texlate.latex.model import ScanResult

MATH_PH_RX: Final = re.compile(r"\[\[(?:MATH|DMATH)_\d+\]\]")
TLXM_OPEN_RX: Final = re.compile(r"\\TlxMB\{(\d+)\}")
TLXM_CLOSE_RX: Final = re.compile(r"\\Tlx(?:ME|DE)\{(\d+)\}")
TLXM_INNER_RX: Final = re.compile(r"\\TlxDM\{(\d+)\}")

_DMATH_ENV_OPEN_RX: Final = re.compile(
    r"\\begin\s*\{(?P<env>"
    + "|".join(
        re.escape(e)
        for e in sorted(
            REGISTRY.envs_with(EnvFlags.INNER_DMATH_MARK), key=len, reverse=True
        )
    )
    + r")\}"
)
_HALIGN_RX: Final = re.compile(r"\\halign(?![a-zA-Z@])")
_LABEL_RX: Final = re.compile(r"\\label(?![a-zA-Z@])")
_DMATH_UNSAFE_HEAD_RX: Final = re.compile(
    r"(?:&|\\\\|\\\]|\$\$"
    r"|\\(?:cr|noalign|omit|multicolumn|hline|(?:short)?intertext|end)(?![a-zA-Z@]))"
)


@dataclass(frozen=True, slots=True)
class MathMark:
    """单个公式占位符的跨双语稳定编号、归属与展开源码。"""

    mid: int
    seq: int
    tok: str
    display: int
    tex: str

    def as_row(self) -> tuple[int, int, str, int, str]:
        """导出可 JSON 序列化的五元组 ``(mid, seq, tok, display, tex)``。"""
        return (self.mid, self.seq, self.tok, self.display, self.tex)


def has_begin_document(vtex: str) -> bool:
    r"""判断源码在注释与 verbatim 遮盖后是否包含 ``\begin{document}``。"""
    return bool(vtex) and BEGIN_DOC_RX.search(mask_tex(vtex)) is not None


def _skip_ws_comments(s: str, pos: int) -> int:
    n = len(s)
    while pos < n:
        ch = s[pos]
        if ch in " \t\r\n":
            pos += 1
        elif ch == "%" and not is_escaped_bs(s, pos):
            nl = s.find("\n", pos + 1)
            pos = n if nl < 0 else nl + 1
        else:
            break
    return pos


def _after_dmath_opener(s: str, pos: int) -> int | None:
    n = len(s)
    if s.startswith(r"\[", pos):
        return pos + 2
    if s.startswith("$$", pos):
        after = pos + 2
        return None if _HALIGN_RX.search(mask_tex(s[after:])) is not None else after
    m = _DMATH_ENV_OPEN_RX.match(s, pos)
    if m is None:
        return None
    env = m.group("env").rstrip("*")
    cur = _skip_ws_comments(s, m.end())
    if cur < n and s[cur] == "[":
        end_opt = match_bracket(s, cur, verbatim=True)
        if end_opt is None:
            return None
        cur = _skip_ws_comments(s, end_opt)
    if env == "alignat":
        return match_brace(s, cur, verbatim=True) if cur < n and s[cur] == "{" else None
    return cur


def _skip_leading_labels(s: str, pos: int) -> int:
    n = len(s)
    while True:
        pos = _skip_ws_comments(s, pos)
        lm = _LABEL_RX.match(s, pos)
        if lm is None:
            return pos
        lb = _skip_ws_comments(s, lm.end())
        if lb >= n or s[lb] != "{":
            return pos
        end_lb = match_brace(s, lb, verbatim=True)
        if end_lb is None:
            return pos
        pos = end_lb


def inject_display_inner_mark(expanded_dmath: str, mid: int) -> str:
    r"""在标准展示公式首行安全位置注入单枚 ``\TlxDM{mid}``；不安全时原样返回。"""
    after_open = _after_dmath_opener(
        expanded_dmath, _skip_ws_comments(expanded_dmath, 0)
    )
    if after_open is None:
        return expanded_dmath
    pos = _skip_leading_labels(expanded_dmath, after_open)
    if (
        pos >= len(expanded_dmath)
        or _DMATH_UNSAFE_HEAD_RX.match(expanded_dmath, pos) is not None
    ):
        return expanded_dmath
    return f"{expanded_dmath[:pos]}\\TlxDM{{{mid}}}{expanded_dmath[pos:]}"


class _MathCollector:
    def __init__(self, res: ScanResult, *, mark_seq0: int, start_id: int) -> None:
        from texlate.latex.reconstruct.core import (  # noqa: PLC0415 -- 避免与 core 循环导入
            _Expander,
        )

        self.res = res
        self.mark_seq0 = mark_seq0
        self.next_id = start_id
        self.in_doc = not has_begin_document(res.vtex)
        self.plain = _Expander(res, {}, glue_latin=False)
        self.entries: list[MathMark] = []
        self.mid_map: dict[tuple[int, str], int] = {}
        self.active: set[str] = set()

    def _register(self, cur_seq: int, tok: str) -> None:
        key = (cur_seq, tok)
        if key in self.mid_map:
            return
        self.mid_map[key] = self.next_id
        self.entries.append(
            MathMark(
                mid=self.next_id,
                seq=cur_seq,
                tok=tok,
                display=1 if tok.startswith("[[DMATH_") else 0,
                tex=self.plain.expand(tok).strip(),
            )
        )
        self.next_id += 1

    def _visit_token(self, tok: str, cur_seq: int) -> None:
        if MATH_PH_RX.fullmatch(tok) is not None:
            self._register(cur_seq, tok)
            return
        if tok in self.active:
            return
        cm = CHUNK_RX.fullmatch(tok)
        if cm is not None:
            idx = int(cm.group(1))
            if 0 <= idx < len(self.res.chunks):
                self.active.add(tok)
                self.walk(
                    self.res.chunks[idx].content, self.mark_seq0 + idx, check_doc=False
                )
                self.active.discard(tok)
            return
        sub = self.res.ph_map.get(tok)
        if sub is not None:
            self.active.add(tok)
            self.walk(sub, cur_seq, check_doc=False)
            self.active.discard(tok)

    def _advance_doc(self, literal: str) -> None:
        if not self.in_doc and BEGIN_DOC_RX.search(mask_tex(literal)) is not None:
            self.in_doc = True

    def walk(self, body: str, cur_seq: int, *, check_doc: bool) -> None:
        pos = 0
        for mm in PH_RX.finditer(body):
            if check_doc:
                self._advance_doc(body[pos : mm.start()])
            pos = mm.end()
            if not check_doc or self.in_doc:
                self._visit_token(mm.group(0), cur_seq)
        if check_doc:
            self._advance_doc(body[pos:])


def collect_math_marks(
    res: ScanResult,
    *,
    mark_seq0: int = 0,
    start_id: int = 1,
) -> tuple[list[MathMark], dict[tuple[int, str], int], int]:
    r"""按源 AST 顺序为 ``MATH``/``DMATH`` 分配双侧共享的单调整数 ``mid`` 并展开源码。

    ``seq`` 为所属分块全局序号（``mark_seq0 + chunk_id``），顶层独立展示公式记 ``-1``。
    仅在存在 ``\begin{document}`` 时跳过其前导定义区中的占位符。
    """
    collector = _MathCollector(res, mark_seq0=mark_seq0, start_id=start_id)
    for piece in res.pieces:
        collector.walk(piece.text, -1, check_doc=True)
    return collector.entries, collector.mid_map, collector.next_id


__all__ = [
    "MATH_PH_RX",
    "TLXM_CLOSE_RX",
    "TLXM_INNER_RX",
    "TLXM_OPEN_RX",
    "MathMark",
    "collect_math_marks",
    "has_begin_document",
    "inject_display_inner_mark",
]
