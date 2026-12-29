r"""占位符编解码、字面转义闭链与 src↔zh 多重集对账。"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

from texlate.core.models import PH_RX
from texlate.core.texscan import mask_comments

#: 模糊占位符候选（zh 侧变体）。
PH_FUZZY_RX = re.compile(
    r"\[\[(?=[^\[\]\n]{0,47}[A-Za-z])[^\[\]\n]{1,48}?\]\]"
    r"|\[\[(?=[^\[\]\n]{0,47}[A-Za-z])[^\[\]\n]{1,48}?\](?!\])"
    r"|(?<!\[)\[[A-Za-z_]+_?-?\d+\](?!\])"
    r"|【(?=[^【】\n]{0,47}[A-Za-z])[^【】\n]{1,48}?】"
)


def lev_capped(a: str, b: str, cap: int) -> int:
    """Levenshtein 距离，超 ``cap`` 提前返回 ``cap + 1``。"""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        rowmin = i
        for j, cb in enumerate(b, 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            cur.append(v)
            rowmin = min(rowmin, v)
        if rowmin > cap:
            return cap + 1
        prev = cur
    return min(prev[-1], cap + 1)


TYPED_PH_RX = PH_RX
#: 取裸 ALLCAPS 超集（不与含数字的 TYPED_PH_RX 相交）；LIT 哨兵对 ANY_PH_RX 不可见
BARE_PH_RX = re.compile(r"\[\[[A-Z][A-Z_]*\]\]")
ANY_PH_RX = re.compile(rf"(?:{TYPED_PH_RX.pattern})|(?:{BARE_PH_RX.pattern})")
PURE_PH_RX = re.compile(
    rf"\s*(?:{ANY_PH_RX.pattern})(?:\s+(?:{ANY_PH_RX.pattern}))*\s*"
)

#: 仅剩 [n] 序号桩视为实质空译
STUB_ONLY_RX = re.compile(r"\s*(?:\[\d+\]\s*)+")

SOFT_NEWLINE = "[[SL]]"
PARA_NEWLINE = "[[PL]]"
SOFT_NEWLINE_RAW = "[[SL_RAW]]"
PARA_NEWLINE_RAW = "[[PL_RAW]]"
#: 裸间距命令易被模型吞掉，编码为占位符受保护，decode 后还原
SOFT_SPACE = "[[SP]]"
SOFT_SPACE_RAW = "[[SP_RAW]]"
NBSP = "[[NBSP]]"  # ~
NBSP_RAW = "[[NBSP_RAW]]"
THINSP = "[[THINSP]]"  # \,
THINSP_RAW = "[[THINSP_RAW]]"
MEDSP = "[[MEDSP]]"  # \:
MEDSP_RAW = "[[MEDSP_RAW]]"
THICKSP = "[[THICKSP]]"  # \;
THICKSP_RAW = "[[THICKSP_RAW]]"
NEGSP = "[[NEGSP]]"  # \!
NEGSP_RAW = "[[NEGSP_RAW]]"

#: (tag, token, RAW, lit)；字面防碰撞转义走不限深闭链 token→RAW→LIT→LIT2→…
_NEWLINE_FAM: tuple[tuple[str, str, str, str], ...] = (
    ("SL", SOFT_NEWLINE, SOFT_NEWLINE_RAW, ""),
    ("PL", PARA_NEWLINE, PARA_NEWLINE_RAW, ""),
)
_SPACE_FAM: tuple[tuple[str, str, str, str], ...] = (
    ("SP", SOFT_SPACE, SOFT_SPACE_RAW, "\\ "),
    ("NBSP", NBSP, NBSP_RAW, "~"),
    ("THINSP", THINSP, THINSP_RAW, "\\,"),
    ("MEDSP", MEDSP, MEDSP_RAW, "\\:"),
    ("THICKSP", THICKSP, THICKSP_RAW, "\\;"),
    ("NEGSP", NEGSP, NEGSP_RAW, "\\!"),
)
_ALL_FAM: tuple[tuple[str, str, str, str], ...] = _NEWLINE_FAM + _SPACE_FAM

_SENT_RX = {
    tag: re.compile(rf"\[\[__TEXLATE_{tag}_LIT(\d*)__\]\]")
    for tag, _tok, _raw, _lit in _ALL_FAM
}

_SENT_BASE = 2


def _sentinel(tag: str, level: int) -> str:
    """转义链 level≥2 的哨兵名：2→``[[__TEXLATE_{tag}_LIT__]]``、k≥3→``LIT{k-1}``。"""
    n = "" if level == _SENT_BASE else str(level - 1)
    return f"[[__TEXLATE_{tag}_LIT{n}__]]"


def _sent_d(tag: str, d: str) -> str:
    """按哨兵后缀 d 直取名（``""``=level 2）——免 ``int()`` 的任意长后缀路径。"""
    return f"[[__TEXLATE_{tag}_LIT{d}__]]"


def _sentinel_ds(text: str, tag: str) -> list[str]:
    """返回规范哨兵后缀升序去重表；按 ``(len, str)`` 排序以避开 ``int()`` 位限与稀疏空转。"""
    ds = {
        d for d in _SENT_RX[tag].findall(text) if d == "" or (d[0] != "0" and d != "1")
    }
    return sorted(ds, key=lambda d: (d != "", len(d), d))


def _dec_succ(d: str) -> str:
    """规范十进制后缀 +1（字符串进位——任意长不触 int 位限）。"""
    i = len(d) - 1
    while i >= 0 and d[i] == "9":
        i -= 1
    if i < 0:
        return "1" + "0" * len(d)
    return d[:i] + chr(ord(d[i]) + 1) + "0" * (len(d) - i - 1)


def _dec_pred(d: str) -> str:
    """规范十进制后缀 -1（仅 d≥``"2"`` 调用；``"2"→""`` 即 level 3→2 降档）。"""
    if d == "2":
        return ""
    i = len(d) - 1
    while d[i] == "0":
        i -= 1
    return (d[:i] + chr(ord(d[i]) - 1) + "9" * (len(d) - i - 1)).lstrip("0")


def _escape_family(text: str, tag: str, tok: str, raw: str) -> str:
    """自顶向下升层（sent→sent+1, RAW→sent(2), tok→RAW），避免新产物被后续替换二次命中。"""
    for d in reversed(_sentinel_ds(text, tag)):
        succ = "2" if d == "" else _dec_succ(d)
        text = text.replace(_sent_d(tag, d), _sent_d(tag, succ))
    return text.replace(raw, _sentinel(tag, _SENT_BASE)).replace(tok, raw)


def _unescape_family(text: str, tag: str, tok: str, raw: str) -> str:
    """反向降链（RAW→tok, sent(2)→RAW, sent(k)→sent(k-1) 升序），避免降级产物被二次降。"""
    text = text.replace(raw, tok).replace(_sentinel(tag, _SENT_BASE), raw)
    for d in _sentinel_ds(text, tag):
        text = text.replace(_sent_d(tag, d), _sent_d(tag, _dec_pred(d)))
    return text


_FUZZY_LEV_CAP = 2
_PH_CORE_RX = re.compile(r"[A-Za-z0-9_]+")


def find_all(text: str) -> list[str]:
    """返回文本中出现的全部占位符（去重、按首次出现序）。"""
    return list(dict.fromkeys(ANY_PH_RX.findall(text)))


def ph_type(ph: str) -> str:
    """取占位符类型名（刻意裸 ``rpartition("_")`` 不加 ``isdigit`` 守卫，``[[NBSP_RAW]]``→``NBSP``）。"""
    body = ph.strip("[]")
    return body.rpartition("_")[0] or body


def is_placeholder_only(text: str) -> bool:
    """Chunk 内容是否纯由占位符构成（+ 空白）——此类不发请求，translation=source。"""
    return bool(PURE_PH_RX.fullmatch(text))


_PARA_BREAK_MIN = 2


def encode_newlines(text: str) -> tuple[str, dict[str, int]]:
    r"""转义字面 token 与脆弱空白后编码换行（``\n``→``[[SL]]``，``\n\n+``→``[[PL]]``）。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    escaped = normalized
    for tag, tok, raw, _lit in _ALL_FAM:
        escaped = _escape_family(escaped, tag, tok, raw)
    for _tag, tok, _raw, lit in _SPACE_FAM:
        escaped = escaped.replace(lit, tok)

    out: list[str] = []
    i, n = 0, len(escaped)
    sl = pl = 0
    while i < n:
        if escaped[i] == "\n":
            j = i
            while j < n and escaped[j] == "\n":
                j += 1
            run = j - i
            if run >= _PARA_BREAK_MIN:
                # k 个换行 = [[PL]]×(k//2) + [[SL]]×(k%2)——k≥3 无损 round-trip
                out.append(PARA_NEWLINE * (run // _PARA_BREAK_MIN))
                pl += run // _PARA_BREAK_MIN
                if run % _PARA_BREAK_MIN:
                    out.append(SOFT_NEWLINE)
                    sl += 1
            else:
                out.append(SOFT_NEWLINE)
                sl += 1
            i = j
        else:
            out.append(escaped[i])
            i += 1
    return "".join(out), {"source_sl": sl, "source_pl": pl}


#: 行界归一（含 VT/FF/NEL/U+2028/U+2029，不收非行界 \x1c-\x1e）
EOL_RX = re.compile("\r\n|[\r\x0b\x0c\x85\u2028\u2029]")


def decode_newlines(text: str) -> str:
    r"""先经 ``EOL_RX`` 归一裸行界符，再还原换行/空白占位符与转义字面 token。"""
    decoded = EOL_RX.sub("\n", text)
    decoded = decoded.replace(PARA_NEWLINE, "\n\n").replace(SOFT_NEWLINE, "\n")
    for _tag, tok, _raw, lit in _SPACE_FAM:
        decoded = decoded.replace(tok, lit)
    for tag, tok, raw, _lit in _ALL_FAM:
        decoded = _unescape_family(decoded, tag, tok, raw)
    return decoded


#: 仅在轻量对账中豁免无载荷 [[NBSP]] 多余项；交付校验仍检查解码后译文
_BENIGN_EXTRA_TYPES = frozenset({"NBSP"})


@dataclass
class PhDiff:
    """占位符 src↔zh 对账结果。`ok` = 无缺失/多余/拼错。"""

    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    #: (译文里的疑似拼错 token, 期望 token) —— lev≤2 配对，可自动修复
    misspelled: list[tuple[str, str]] = field(default_factory=list)
    #: extra 豁免类型集合（默认 ``_BENIGN_EXTRA_TYPES``；传入 ``frozenset()`` 关闭豁免）
    benign_extra: frozenset[str] = _BENIGN_EXTRA_TYPES

    @property
    def real_extra(self) -> list[str]:
        """``extra`` 剔除幂等无载荷类型（``self.benign_extra``）后的净多 token。"""
        return [e for e in self.extra if ph_type(e) not in self.benign_extra]

    @property
    def ok(self) -> bool:
        """无差异（多余仅含 benign 类型不算差异）。"""
        return not (self.missing or self.real_extra or self.misspelled)

    def describe(self) -> str:
        """一行错误描述，供重试反馈 / errors_report 使用。"""
        parts = [f"missing placeholder: {ph}" for ph in self.missing]
        parts += [f"extra/unrecognized placeholder: {ph}" for ph in self.real_extra]
        parts += [
            f"misspelled placeholder: '{bad}' should be '{good}'"
            for bad, good in self.misspelled
        ]
        return "; ".join(parts)


def _ph_in_comments(
    s: str, masked: str, token_rx: re.Pattern[str] = ANY_PH_RX
) -> Counter[str]:
    """注释区内占位符多重集 = 原文计数 − masked 计数（mask 保位等长，差集恰是注释区）。"""
    return Counter(token_rx.findall(s)) - Counter(token_rx.findall(masked))


def _typo_adjacency(
    missing: list[str],
    cands: list[str],
    *,
    lev_cap: int,
    fold_core: bool,
) -> tuple[list[list[int]], list[dict[int, int]]]:
    """缺失↔候选 lev≤``lev_cap`` 邻接表（(lev, 下标) 升序）+ 距离表。"""
    adj: list[list[int]] = []
    cost: list[dict[int, int]] = []
    for ph in missing:
        ph_key = ph.strip("[]").upper() if fold_core else ph
        row: list[tuple[int, int]] = []
        cmap: dict[int, int] = {}
        for ci, cand in enumerate(cands):
            if fold_core:
                core = _PH_CORE_RX.search(cand)
                cand_key = (core.group(0) if core else cand).upper()
            else:
                cand_key = cand
            d = lev_capped(ph_key, cand_key, lev_cap)
            if d <= lev_cap:
                row.append((d, ci))
                cmap[ci] = d
        adj.append([ci for _, ci in sorted(row)])
        cost.append(cmap)
    return adj, cost


def _max_pairs(adj: list[list[int]], n_cands: int) -> list[int]:
    """Kuhn 增广路最大二分匹配 → ``match_of[cand]=missing``（-1=未配）。

    使用迭代栈避免深递归触限。
    """
    match_of = [-1] * n_cands
    for start in range(len(adj)):
        seen: set[int] = set()
        it = [0] * len(adj)
        stack = [start]
        pc = [-1]
        free = -1
        while stack and free < 0:
            cur = stack[-1]
            ci = -1
            while it[cur] < len(adj[cur]):
                cand = adj[cur][it[cur]]
                it[cur] += 1
                if cand not in seen:
                    seen.add(cand)
                    ci = cand
                    break
            if ci < 0:
                stack.pop()
                pc.pop()
            elif match_of[ci] < 0:
                free = ci
            else:
                stack.append(match_of[ci])
                pc.append(ci)
        if free >= 0:
            ci = free
            for j in range(len(stack) - 1, 0, -1):
                match_of[ci] = stack[j]
                ci = pc[j]
            match_of[ci] = stack[0]
    return match_of


@dataclass(slots=True)
class PhMatch:
    """占位符 src↔zh 统一多重集差分与 Kuhn 最大匹配结果。"""

    missing: list[str]
    extra: list[str]
    #: (译文候选, 期望 token, lev 距离)
    misspelled: list[tuple[str, str, int]]
    comment_extra: Counter[str]
    src_seq: list[str]
    zh_seq: list[str]
    benign_extra: frozenset[str] = frozenset()


def match_placeholders(  # noqa: PLR0913 -- 统一对账引擎显式策略参数面
    src: str,
    zh: str,
    *,
    token_rx: re.Pattern[str] = ANY_PH_RX,
    masked_src: str | None = None,
    masked_zh: str | None = None,
    comment_extra: Counter[str] | None = None,
    fold_core: bool = False,
    benign_extra: frozenset[str] = frozenset(),
    benign_miss: frozenset[str] = frozenset(),
    lev_cap: int = _FUZZY_LEV_CAP,
) -> PhMatch:
    """占位符多重集差分 + Kuhn lev≤``lev_cap`` 最大匹配单源引擎。

    ``benign_miss`` 在配对前按 ``ph_type`` 豁免缺失；``benign_extra`` 透传到
    ``PhMatch.benign_extra``，保留 ``extra`` 供审计并由调用方按策略过滤（见 ``PhDiff.real_extra``）。
    """
    snc = mask_comments(src) if masked_src is None else masked_src
    znc = mask_comments(zh) if masked_zh is None else masked_zh
    sseq = token_rx.findall(snc)
    zseq = token_rx.findall(znc)
    scnt, zcnt = Counter(sseq), Counter(zseq)
    raw_missing = sorted((scnt - zcnt).elements())
    missing_in = (
        [ph for ph in raw_missing if ph_type(ph) not in benign_miss]
        if benign_miss
        else raw_missing
    )

    cands = list((zcnt - scnt).elements())
    src_literal = Counter(
        m.group(0)
        for m in PH_FUZZY_RX.finditer(src)
        if not token_rx.fullmatch(m.group(0))
    )
    zh_fuzzy = Counter(
        m.group(0)
        for m in PH_FUZZY_RX.finditer(zh)
        if not token_rx.fullmatch(m.group(0))
    )
    cands += list((zh_fuzzy - src_literal).elements())

    adj, cost = _typo_adjacency(missing_in, cands, lev_cap=lev_cap, fold_core=fold_core)
    match_of = _max_pairs(adj, len(cands))
    paired = {mi: ci for ci, mi in enumerate(match_of) if mi >= 0}
    used: set[int] = set()
    missing: list[str] = []
    misspelled: list[tuple[str, str, int]] = []
    for mi, ph in enumerate(missing_in):
        ci = paired.get(mi)
        if ci is None:
            missing.append(ph)
            continue
        used.add(ci)
        misspelled.append((cands[ci], ph, cost[mi][ci]))
    extra = [cand for ci, cand in enumerate(cands) if ci not in used]
    cmt_extra = (
        comment_extra
        if comment_extra is not None
        else (_ph_in_comments(zh, znc, token_rx) - _ph_in_comments(src, snc, token_rx))
    )
    return PhMatch(
        missing=missing,
        extra=extra,
        misspelled=misspelled,
        comment_extra=cmt_extra,
        src_seq=sseq,
        zh_seq=zseq,
        benign_extra=benign_extra,
    )


def diff(
    src: str,
    zh: str,
    *,
    benign_extra: frozenset[str] = _BENIGN_EXTRA_TYPES,
    benign_miss: frozenset[str] = frozenset(),
) -> PhDiff:
    """占位符多重集差分与 Kuhn lev≤2 最大匹配（``fold_core=False``；注释区净增直计 ``extra``）。"""
    m = match_placeholders(
        src,
        zh,
        token_rx=ANY_PH_RX,
        fold_core=False,
        benign_extra=benign_extra,
        benign_miss=benign_miss,
    )
    extra = [*m.extra, *sorted(m.comment_extra.elements())]
    return PhDiff(
        missing=m.missing,
        extra=extra,
        misspelled=[(cand, expected) for cand, expected, _d in m.misspelled],
        benign_extra=m.benign_extra,
    )


_COPIED_RX_CACHE_MAX_LEN = 128


def _compile_copied_boundary_rx(fragment: str) -> re.Pattern[str]:
    r"""按片段类型选边界守卫，避免 ``\alpha`` 误配 ``\alphax`` 或 ``$x$`` 误配 ``$$x$$``。"""
    pat = re.escape(fragment)
    if fragment.startswith("$") and fragment.endswith("$"):
        return re.compile(rf"(?<!\$){pat}(?!\$)")
    if fragment.startswith("\\") and (fragment[-1].isalpha() or fragment[-1] == "@"):
        return re.compile(rf"{pat}(?![A-Za-z@])")
    if fragment[-1].isalnum() or fragment[-1] == "_":
        return re.compile(rf"{pat}(?![A-Za-z0-9_.])")
    return re.compile(pat)


@lru_cache(maxsize=512)
def _cached_copied_boundary_rx(fragment: str) -> re.Pattern[str]:
    return _compile_copied_boundary_rx(fragment)


def _copied_boundary_rx(fragment: str) -> re.Pattern[str]:
    """短片段走进程级 LRU，超长片段按需编译避免常驻内存与挤出热点。"""
    if len(fragment) <= _COPIED_RX_CACHE_MAX_LEN:
        return _cached_copied_boundary_rx(fragment)
    return _compile_copied_boundary_rx(fragment)


def recover_copied_tokens(zh: str, ph_map: Mapping[str, str]) -> tuple[str, list[str]]:
    """当缺失占位符的原文片段在 ``zh`` 中恰好唯一命中时换回 token。"""
    present = set(ANY_PH_RX.findall(zh))
    recovered: list[str] = []
    # 长片段先认领，防 $x$ 啃坏 $$x$$ 副本
    for ph, fragment in sorted(ph_map.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if ph in present or not fragment or fragment not in zh:
            continue
        rx = _copied_boundary_rx(fragment)
        if len(rx.findall(zh)) == 1:
            zh = rx.sub(ph, zh, count=1)
            recovered.append(ph)
    return zh, recovered
