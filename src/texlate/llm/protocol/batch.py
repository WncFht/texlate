r"""批量协议：K 量化等大装箱、``[n]`` 编号主协议、``@@`` 兜底与句界切分。"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, TypeVar

from texlate.core.texscan import match_brace
from texlate.llm.protocol.placeholders import (
    EOL_RX,
    PARA_NEWLINE,
    SOFT_NEWLINE,
    STUB_ONLY_RX,
    encode_newlines,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

#: 12K 字符 ≈ 4.2K 输出 token，为 max_tokens=8192 下 reasoning+content 留余量
BATCH_MAX_CHARS = 12000
#: 限制整批退单翻的爆炸半径
BATCH_MAX_ITEMS = 32
#: 低于此负载拆批不抵单请求固定开销
BATCH_MIN_CHARS = 2500
BATCH_ITEM_OVERHEAD = 8
CHUNK_HARD_LIMIT = 6000

T = TypeVar("T")

#: 仅认行首锚定，避免误切译文行内 [k] 引用号
_NUM_LINE_RX = re.compile(r"^\s*\[(\d+)\]", re.MULTILINE)
_ATAT_LINE_RX = re.compile(r"^\s*@@\s*$", re.MULTILINE)
_ATAT_ONLY_RX = re.compile(r"\s*@@\s*")
#: 排除双括号占位符，检查 @@ 段内是否泄漏序号 [k]
_LEAKED_MARK_RX = re.compile(r"(?<!\[)\[(\d+)\](?!\])")


def pack_batches(  # noqa: PLR0913 -- 装箱旋钮面即 PipelineConfig.batch_* 四件 + workers
    contents: Sequence[str],
    *,
    max_chars: int = BATCH_MAX_CHARS,
    max_items: int = BATCH_MAX_ITEMS,
    min_chars: int = BATCH_MIN_CHARS,
    item_overhead: int = BATCH_ITEM_OVERHEAD,
    workers: int = 1,
) -> list[list[int]]:
    r"""按顺序等大装箱并对 ``n_req > workers`` 向上取 ``workers`` 整数倍（硬顶优先）。"""
    lens = [len(t) + item_overhead for t in contents]
    if not lens:
        return []
    total = sum(lens)
    n_req = max(
        math.ceil(total / max(max_chars, 1)),
        min(max(workers, 1), max(1, total // max(min_chars, 1))),
    )
    n_req = min(n_req, len(lens))
    w = max(workers, 1)
    if n_req > w:
        n_req = min(math.ceil(n_req / w) * w, len(lens))
    target = total / n_req
    batches: list[list[int]] = []
    cur: list[int] = []
    cur_len = 0
    for i, need in enumerate(lens):
        if cur and (
            cur_len + need > max_chars
            or len(cur) >= max_items
            or (cur_len + need > target and len(batches) < n_req - 1)
        ):
            batches.append(cur)
            cur, cur_len = [], 0
        cur.append(i)
        cur_len += need
    if cur:
        batches.append(cur)
    return batches


def encode_batch(contents: Sequence[str]) -> str:
    r"""`[1] xxx\n[2] yyy`——内容先经 `encode_newlines` 换行编码。"""
    payload, _members = encode_batch_members(contents)
    return payload


def encode_batch_members(contents: Sequence[str]) -> tuple[str, list[str]]:
    r"""返回 ``(拼接 payload, 各成员编码后文本)``，单次编码兼供 ``bare_token_audit``。"""
    members = [encode_newlines(text)[0] for text in contents]
    lines = [f"[{i}] {enc}" for i, enc in enumerate(members, 1)]
    return "\n".join(lines), members


def _parse_numbered(text: str, n: int, rx: re.Pattern[str]) -> list[str] | None:
    """按标号切分并校验序号多重集恰为 ``{1..n}`` 且段段非空（剥除段内残余 ``@@`` 行）。"""
    matches = list(rx.finditer(text))
    if not matches:
        return None
    idxs = [int(m.group(1)) for m in matches]
    if sorted(idxs) != list(range(1, n + 1)):
        return None
    out = [""] * n
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[m.end() : end]
        seg = "\n".join(ln for ln in seg.split("\n") if not _ATAT_ONLY_RX.fullmatch(ln))
        out[int(m.group(1)) - 1] = seg.strip()
    return out if all(out) else None


def parse_batch_response(text: str, n: int) -> list[str] | None:
    """解析批量响应为 ``n`` 段译文（行首 ``[n]`` 优先，``@@`` 兜底）；失败返回 ``None``。"""
    text = EOL_RX.sub("\n", text).strip()
    if not text or n <= 0:
        return None

    out = _parse_numbered(text, n, _NUM_LINE_RX)
    if out is not None:
        return out

    parts = [p.strip() for p in _ATAT_LINE_RX.split(text)]
    # 丢弃裸 [n] 桩段，避免 n=1 时原样漏成译文
    parts = [p for p in parts if p and not STUB_ONLY_RX.fullmatch(p)]
    if len(parts) != n:
        return None
    for part in parts:
        if any(1 <= int(m.group(1)) <= n for m in _LEAKED_MARK_RX.finditer(part)):
            return None
    return parts


def split_long_chunk(text: str, *, max_chars: int = CHUNK_HARD_LIMIT) -> list[str]:
    """超大原子 chunk 按句界切分，返回保序片段列表。"""
    if max_chars < 1 or len(text) <= max_chars:
        return [text]  # max_chars<1 时不可切——原样返回胜过死循环
    out: list[str] = []
    rest = text
    while len(rest) > max_chars:
        cut = _best_split(rest, max_chars)
        out.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    if rest:
        out.append(rest)
    return out


#: 避让占位符与 \cmd(+非嵌套参数组)，嵌套/未闭合组由 _safe_cut 兜底
_ATOMIC_CUT_RX = re.compile(
    r"\[\[[A-Z][A-Z_]*\]\]|\[\[[A-Z_]+_\d+\]\]"
    r"|\\[a-zA-Z@]+\*?(?:\s*\[[^\[\]]*\])?(?:\s*\{[^{}]*\})*"
    r"|\\."
)
_CS_TAIL_RX = re.compile(r"\\[a-zA-Z@]+\*?$")


def _group_end(text: str, start: int, cap: int) -> int | None:
    r"""返回 ``{``/``[`` 起的同符配对尾后位置；与 ``compile.project.mask.group_end`` 契约不同勿并。"""
    if start >= len(text) or text[start] not in "{[":
        return None
    return match_brace(
        text, start, openers="{[", nest=text[start], verbatim=True, cap=cap
    )


def _cs_arg_heads(text: str, cut: int, w: int) -> list[int]:
    r"""返回 ``cut`` 处的候选参数组头（内→外），覆盖当前字符、未闭合栈与紧邻左闭合组。"""
    heads: list[int] = []
    if cut < len(text) and text[cut] in "{[":
        heads.append(cut)
    stack: list[tuple[str, int]] = []
    last_closed: tuple[int, int] | None = None  # (头，尾后)
    i = w
    while i < cut:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c in "{[":
            stack.append((c, i))
        elif c in "}]":
            want = "{" if c == "}" else "["
            if stack and stack[-1][0] == want:
                last_closed = (stack.pop()[1], i + 1)
        i += 1
    heads.extend(pos for _c, pos in reversed(stack))
    if last_closed is not None and not text[last_closed[1] : cut].strip():
        heads.append(last_closed[0])
    return heads


def _safe_cut(text: str, cut: int, lo: int) -> int:
    r"""若 ``cut`` 落在原子 span 或 ``\cmd`` 参数组内，则退至头部（越 ``lo`` 则进至尾部）。"""
    for m in _ATOMIC_CUT_RX.finditer(text, max(0, cut - 64), min(len(text), cut + 64)):
        if m.start() < cut < m.end():
            return m.start() if m.start() >= lo else m.end()
    for head in _cs_arg_heads(text, cut, max(0, cut - 128)):
        m = _CS_TAIL_RX.search(text[max(0, head - 128) : head].rstrip())
        if m is None:
            continue
        cs = max(0, head - 128) + m.start()
        if cs >= lo:
            return cs
        end = _group_end(text, head, cut + 64)
        if end is not None:
            return end
        if cs >= 1:
            return cs
    return cut


_ABBREV_TAIL_RX = re.compile(r"([A-Za-z][A-Za-z.]*)$")
_ABBREV_MAX_WORD = 3


def abbrev_cut(text: str, i: int) -> bool:
    """判定 ``text[i]`` 是否为缩写尾点（含 ``.`` 或 ≤3 字母词，宁欠切勿毁句）。"""
    m = _ABBREV_TAIL_RX.search(
        text, 0, i
    )  # endpos 截窗——$ 语义同 text[:i]，免 O(i) 拷贝
    if m is None:
        return False
    w = m.group(1)
    return "." in w or len(w) <= _ABBREV_MAX_WORD


def sentence_ends(text: str, stop: int | None = None) -> Iterator[int]:
    r"""产出 ``depth==0`` 的 ``.!?`` 后随空白或 ``[[SL]]``/``[[PL]]`` 的句界切点。"""
    depth = 0
    i, n = 0, len(text) if stop is None else min(len(text), stop)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth = max(0, depth - 1)
        elif (
            c in ".!?"
            and depth == 0
            and i + 1 < n
            and (
                text[i + 1] in " \n"
                or text.startswith(SOFT_NEWLINE, i + 1)
                or text.startswith(PARA_NEWLINE, i + 1)
            )
            and not abbrev_cut(text, i)
        ):
            yield i + 1
        i += 1


def _best_split(text: str, limit: int) -> int:
    """在 [limit//2, limit] 窗口里找最右闭合-scope 句号切点；找不到退化到 limit。"""
    n = min(len(text), limit)
    lo = max(1, limit // 2)
    best = -1
    for cut in sentence_ends(text, stop=limit):
        best = cut  # 句号后切（含句号）——取窗内最右
    if best >= lo:
        return _safe_cut(text, best, lo)
    # 兜底：找 limit 内最后一个换行/空格，再不行硬切
    for j in range(n, lo, -1):
        if text[j - 1] in " \n":
            return _safe_cut(text, j, lo)
    return _safe_cut(text, n, lo)
