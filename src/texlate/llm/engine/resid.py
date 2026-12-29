r"""块内残英补译：``sweep_chunks`` 处理选定译块，``sweep_tree`` 为独立文件树工具。"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from typing import TYPE_CHECKING, Final

from texlate.core.models import PH_RX
from texlate.core.texscan import (
    is_escaped_bs,
    mask_tex_and_math,
    match_brace,
    match_bracket,
)
from texlate.core.text import CJK_RX, technical_payload
from texlate.llm.engine.repair import BudgetGuard
from texlate.llm.engine.state import segment_key
from texlate.llm.gateway.client import (
    REASONING_MIN_MAX_TOKENS,
    AuthError,
    BillingError,
    ContentFilterError,
    EmptyContentError,
    LengthTruncatedError,
    MalformedResponseError,
    usage_stage,
)
from texlate.llm.protocol import prompts
from texlate.llm.protocol.batch import (
    encode_batch_members,
    pack_batches,
    parse_batch_response,
)
from texlate.llm.protocol.placeholders import decode_newlines
from texlate.llm.protocol.retry import clean_generated_spaces, no_contract_retry
from texlate.llm.translator import call_translator
from texlate.llm.validate import (
    RESID_EN_MIN_LATIN,
    RESID_EN_MIN_WORDS,
    RESID_EN_WORD_RX,
    ident_list_run,
    keep_verbatim_run,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from texlate.llm.protocol.prompts import PaperPromptPrefix
    from texlate.llm.translator import Translator

__all__ = [
    "DEFAULT_OPTS",
    "RESID_BATCH_MAX_CHARS",
    "RESID_BATCH_MAX_ITEMS",
    "SweepOpts",
    "find_resid_spans",
    "sweep_chunks",
    "sweep_tree",
]


#: 单 \n 不切（避开 80 列硬折行）；\x00 为遮盖区哨兵，防回写吞掉遮区原文
_SPAN_DELIM_RX: Final = re.compile(r"[\\{}&$%#^_~|\x00]")
_PARA_BOUND_RX: Final = re.compile(r"\n[ \t]*\n")
_ZH_BAD_RX: Final = re.compile(r"[\\{}&$%#^_~]|\[\[")

#: mask_tex_and_math 不覆盖 thebibliography（bib 留英合法）
_BIB_BEGIN_RX: Final = re.compile(r"\\begin\s*\{\s*thebibliography\s*\}")
_BIB_END_RX: Final = re.compile(r"\\end\s*\{\s*thebibliography\s*\}")

#: 剥除片首控制序列头（含可选 [...]），防 \item 被拼成 \中文；散文括号命令走 _CS_HEAD_NOOPT_RX
_CS_HEAD_RX: Final = re.compile(r"[A-Za-z@]+\*?[ \t]*(\[[^\]\n]*\])?[ \t]*")
_CS_HEAD_NOOPT_RX: Final = re.compile(r"[A-Za-z@]+\*?[ \t]*")
_CS_NAME_RX: Final = re.compile(r"[A-Za-z@]+\*?")

#: 短胞格档阈值（低于 nets 门槛但可能触发按行计词的残英检测）
_SPAN_MIN_WORDS_SHORT: Final = 4
_SPAN_MIN_LATIN_SHORT: Final = 18
_KEYLIST_MIN_SEGS: Final = 2
_DIGIT_IN_RX: Final = re.compile(r"\d")

#: 整段预置哨兵排除引用/标签/路径等键值参数；嵌套花括号另走 _BRACE_ARG_CS_RX
_KEY_ARG_RX: Final = re.compile(
    r"\\(?:cite[A-Za-z]*|nocite|ref|eqref|pageref|autoref|[cC]ref|label|"
    r"input|include|includegraphics|bibliography|bibliographystyle|"
    r"addbibresource|url|path|doi)[ \t]*"
    r"(?:\[[^\]\n]*\][ \t]*){0,2}\{[^}\n]*\}"
)

#: \tikzset 族花括号参数可嵌套 {...}，由 match_brace 配对扫描定位
_BRACE_ARG_CS_RX: Final = re.compile(
    r"\\(?:tikzset|pgfplotsset|pgfkeys|pgfqkeys|pgfkeysalso|"
    r"usetikzlibrary|hypersetup)\b"
)
_BRACE_ARG_MAX: Final = 2

#: pgfkeys [...] 键表开符定位（嵌套括号由 match_bracket 配对，转义 \[ 不计）
_BRACKET_OPEN_RX: Final = re.compile(r"(?<!\\)\[")
_KEY_NAME_RX: Final = re.compile(r"[A-Za-z@*./][A-Za-z0-9@* .+_'/-]*")
_KEYLIST_MAX_KEY_WORDS: Final = 3
#: 值域含命令/#/; 时整段哨兵，避免代码体漏进扫描面
_CODE_VALUE_RX: Final = re.compile(r"\\[A-Za-z@*]|[#;]")
#: 键名后缀属样式/代码/引用键（前缀约束避免误中 xlabel/ylabel）
_CODE_KEY_RX: Final = re.compile(r"(?:^|[\s/.])(?:style|code|cmd|label)$")
#: 以下散文命令后的 [...] 是读者可见文本，不按键表遮盖
_PROSE_BRACKET_CS: Final = frozenset(
    {
        "item",
        "caption",
        "chapter",
        "part",
        "section",
        "subsection",
        "subsubsection",
        "paragraph",
        "subparagraph",
        "footnote",
        "thanks",
        "title",
        "author",
    }
)
_PROSE_BRACKET_CS_RX: Final = re.compile(
    r"\\(?:" + "|".join(sorted(_PROSE_BRACKET_CS, key=len, reverse=True)) + r")\*?\s*$"
)


def _group_depth(c: str, prev: str, depth: int) -> int:
    r"""分组符深度迁移——``{}``/``()``/``[]`` 三类，``\x`` 转义不计。"""
    if prev == "\\":
        return depth
    if c in "{([":
        return depth + 1
    if c in "})]":
        return max(0, depth - 1)
    return depth


def _top0_segs(inner: str) -> list[tuple[int, int]]:
    """分组深度 -0 逗号切段——``{a, b}``/``(a, b)``/``[a, b]`` 内逗号不切。"""
    bounds: list[tuple[int, int]] = []
    depth = 0
    start = 0
    for i, c in enumerate(inner):
        nd = _group_depth(c, inner[i - 1] if i else "", depth)
        if c == "," and depth == 0:
            bounds.append((start, i))
            start = i + 1
        depth = nd
    bounds.append((start, len(inner)))
    return bounds


def _key_part(seg: str) -> tuple[str, bool]:
    r"""段内首个深度-0 ``=`` 前的键部；``\x`` 转义不计分组。"""
    depth = 0
    for i, c in enumerate(seg):
        nd = _group_depth(c, seg[i - 1] if i else "", depth)
        if c == "=" and depth == 0:
            return seg[:i], True
        depth = nd
    return seg, False


def _seg_whole_mask(key_norm: str, vstr: str) -> bool:
    r"""判断 ``key=val`` 是否整段遮盖（code/style 键、非花括号值、嵌套键表或含代码字符）。"""
    if _CODE_KEY_RX.search(key_norm):
        return True
    if not (vstr.startswith("{") and vstr.endswith("}")):
        return True
    vinner = vstr[1:-1]
    return (
        bool(_keylist_mask_spans(vinner, 0, 1))
        or _CODE_VALUE_RX.search(vinner) is not None
    )


def _keylist_mask_spans(inner: str, base: int, depth: int = 0) -> list[tuple[int, int]]:
    r"""返回键表内需遮盖的区间；非键表形返 ``[]``（嵌套键表整段遮盖）。"""
    bounds = _top0_segs(inner)
    spans: list[tuple[int, int]] = []
    has_eq = False
    nseg = 0
    for ss, se in bounds:
        seg = inner[ss:se]
        if not seg.strip(" \t\r\n\x00"):
            continue  # 尾逗残段/前级哨兵残段（``\cite{..}`` 已遮）——不违例不算段
        ktxt, eq = _key_part(seg)
        key = ktxt.strip()
        key_norm = re.sub(r"[\s\x00]+", " ", key)
        if not _KEY_NAME_RX.fullmatch(key_norm):
            return []
        has_eq = has_eq or eq
        if not eq and len(RESID_EN_WORD_RX.findall(key_norm)) > _KEYLIST_MAX_KEY_WORDS:
            return []
        nseg += 1
        val = seg[len(ktxt) + 1 :] if eq else ""
        whole = eq and depth == 0 and _seg_whole_mask(key_norm, val.strip())
        if whole:
            lead = len(seg) - len(seg.lstrip())
            spans.append((base + ss + lead, base + ss + len(seg.rstrip())))
            continue
        lead = len(ktxt) - len(ktxt.lstrip())
        spans.append((base + ss + lead, base + ss + lead + len(key)))
    if not has_eq and nseg < _KEYLIST_MIN_SEGS:
        return []
    return spans


def _line_end(text: str, start: int) -> int:
    """未闭合定界符的保守收尾：返回下一换行位置或串尾。"""
    nl = text.find("\n", start)
    return nl if nl != -1 else len(text)


def _brace_arg_spans(masked: str) -> list[tuple[int, int]]:
    r"""返回 ``\tikzset`` 族后的 ``{...}`` 参数区间（未闭合保守罩到行尾）。"""
    out: list[tuple[int, int]] = []
    for m in _BRACE_ARG_CS_RX.finditer(masked):
        pos = m.end()
        n_args = 0
        while n_args < _BRACE_ARG_MAX:
            while pos < len(masked) and masked[pos] in " \t\n":
                pos += 1
            if masked[pos : pos + 1] == "[":
                close = masked.find("]", pos)
                if close == -1:
                    break
                pos = close + 1
                continue
            if masked[pos : pos + 1] != "{":
                break
            end = match_brace(masked, pos, verbatim=True)
            out.append((pos, end if end is not None else _line_end(masked, pos)))
            n_args += 1
            pos = out[-1][1]
    return out


RESID_BATCH_MAX_CHARS: Final = 4000
RESID_BATCH_MAX_ITEMS: Final = 32

#: 行内排版壳等长透传，防将完整英文句劈碎
_TRANSPARENT_INLINE_CS: Final = (
    "mbox",
    "textup",
    "textnormal",
    "textbf",
    "textit",
    "emph",
    "textsc",
    "textsf",
    "textrm",
)
_TRANSPARENT_WRAP_RX: Final = re.compile(
    r"\\(?:"
    + "|".join(sorted(_TRANSPARENT_INLINE_CS, key=len, reverse=True))
    + r")[ \t]*\{([^{}\\\x00&$%#^_~|]*)\}"
)
_TRANSPARENT_MAX_DEPTH: Final = 3

_SYS_PROMPT: Final = (
    "Translate the English text to Simplified Chinese. The text is a fragment "
    "from a LaTeX document. Output ONLY the translated text on one line — "
    "no LaTeX commands, no math delimiters, no quotes, no explanations. "
    "Keep proper nouns, numbers and units as appropriate for an academic "
    "translation."
)
_SYS_BATCH_PROMPT: Final = (
    "Translate each numbered English fragment ([1], [2], ...) from a LaTeX "
    "document into Simplified Chinese. Output one [n] section per input in the "
    "same order, each translation on one line — no LaTeX commands, no math "
    "delimiters, no quotes, no explanations. Keep proper nouns, numbers and "
    "units as appropriate for an academic translation."
)
#: 改 prompt/口径时 bump 此值以失效旧缓存桶
_CACHE_ROLE: Final = "resid"


@dataclasses.dataclass(frozen=True)
class SweepOpts:
    """``sweep_tree`` 调参束。"""

    concurrency: int = 8
    temperature: float = 0.2
    max_tokens: int = REASONING_MIN_MAX_TOKENS
    span_timeout: float = 300.0
    batch_max_chars: int = RESID_BATCH_MAX_CHARS
    batch_max_items: int = RESID_BATCH_MAX_ITEMS
    target_lang: str = "zh-CN"
    max_calls: int | None = None


DEFAULT_OPTS: Final = SweepOpts()


def _excl_bib_regions(masked: str) -> list[tuple[int, int]]:
    """``thebibliography`` 体区间（未闭合保守遮到 EOF）。"""
    regions: list[tuple[int, int]] = []
    pos = 0
    while (bm := _BIB_BEGIN_RX.search(masked, pos)) is not None:
        em = _BIB_END_RX.search(masked, bm.end())
        end = em.start() if em is not None else len(masked)
        regions.append((bm.end(), end))
        pos = em.end() if em is not None else len(masked)
    return regions


def _edge_bounds(run: str) -> tuple[int, int]:
    """返回 strip 后 run 的 ASCII 字母数字核心区间，边沿标点留给原文保配对。"""
    i0 = 0
    n = len(run)
    while i0 < n and not (run[i0].isascii() and run[i0].isalnum()):
        i0 += 1
    i1 = n
    while i1 > i0 and not (run[i1 - 1].isascii() and run[i1 - 1].isalnum()):
        i1 -= 1
    return i0, i1


def _span_ok(core: str) -> bool:
    """判定候选核心是否为残英散文（复用 ``nets`` 门槛与豁免，另含短胞格档）。"""
    if not core:
        return False
    words = RESID_EN_WORD_RX.findall(core)
    lat = sum(1 for c in core if c.isascii() and c.isalpha())
    if len(words) < RESID_EN_MIN_WORDS or lat < RESID_EN_MIN_LATIN:
        if len(words) < _SPAN_MIN_WORDS_SHORT or lat < _SPAN_MIN_LATIN_SHORT:
            return False
        dig = sum(1 for w in words if _DIGIT_IN_RX.search(w))
        if dig * 2 >= len(words):
            return False
        segs = [s.strip() for s in core.split(",") if s.strip()]
        if len(segs) >= _KEYLIST_MIN_SEGS and all(
            len(RESID_EN_WORD_RX.findall(s)) == 1 and s.islower() for s in segs
        ):
            return False
    return not (
        technical_payload(core) or keep_verbatim_run(core) or ident_list_run(core)
    )


def _apply_mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    r"""将 ``spans`` 指定的字符区间等长替换为 ``\x00``（无区间时零拷贝返回，不修改入参）。"""
    if not spans:
        return text
    n = len(text)
    out: list[str] = []
    cur = 0
    for raw_start, raw_end in sorted(spans):
        start = max(raw_start, cur)
        end = min(raw_end, n)
        if end <= start:
            continue
        if start > cur:
            out.append(text[cur:start])
        out.append("\x00" * (end - start))
        cur = end
    if cur == 0:
        return text
    if cur < n:
        out.append(text[cur:])
    return "".join(out)


def _blank_span(seg: str) -> str:
    r"""将片段等长替换为空格，保留 ``\r``/``\n`` 行界。"""
    if "\n" not in seg and "\r" not in seg:
        return " " * len(seg)
    return "".join(c if c in "\r\n" else " " for c in seg)


def _mask_zones(text: str, base: str) -> str:
    r"""全部哨兵面罩管道——``mask_tex_and_math`` 差区+文献体+键值参+键表。"""
    masked = (
        base
        if text == base
        else "".join(["\x00" if a != b else b for a, b in zip(text, base, strict=True)])
    )
    zone_spans = [
        *_excl_bib_regions(masked),
        *_brace_arg_spans(masked),
        *(m.span() for m in _KEY_ARG_RX.finditer(masked)),
    ]
    if zone_spans:
        masked = _apply_mask_spans(masked, zone_spans)
    # 括号配对与前导 cs lookbehind 须看到前序遮盖后的最新视图。
    bracket_spans: list[tuple[int, int]] = []
    pos = 0
    while (m := _BRACKET_OPEN_RX.search(masked, pos)) is not None:
        pos = m.start() + 1  # 内层 [ 仍需再扫
        if _PROSE_BRACKET_CS_RX.search(masked[max(0, m.start() - 72) : m.start()]):
            continue
        end = match_bracket(masked, m.start(), verbatim=True)
        if end is None:
            end = _line_end(masked, m.start())
        inner_end = end - 1 if masked[end - 1 : end] == "]" else end
        bracket_spans.extend(
            _keylist_mask_spans(masked[m.start() + 1 : inner_end], m.start() + 1)
        )
    return _apply_mask_spans(masked, bracket_spans)


def _unwrap_transparent_inline(
    masked: str,
) -> tuple[str, list[tuple[int, int]]]:
    r"""等长替换无害行内排版壳为空格以保坐标对齐，并返回包裹区间表。"""
    wrappers: list[tuple[int, int]] = []
    cur = masked
    for _ in range(_TRANSPARENT_MAX_DEPTH):
        parts: list[str] | None = None
        pos = 0
        for m in _TRANSPARENT_WRAP_RX.finditer(cur):
            body = m.group(1)
            if "\n\n" in body or _PARA_BOUND_RX.search(body) is not None:
                continue
            ws, we = m.start(), m.end()
            if is_escaped_bs(cur, ws):
                continue
            body_s, body_e = m.start(1), m.end(1)
            if parts is None:
                parts = []
            parts.append(cur[pos:ws])
            parts.append(_blank_span(cur[ws:body_s]))
            parts.append(body)
            parts.append(_blank_span(cur[body_e:we]))
            pos = we
            wrappers.append((ws, we))
        if parts is None:
            break
        parts.append(cur[pos:])
        cur = "".join(parts)
    return cur, wrappers


def _balance_wrapper_span(
    start: int, end: int, wrappers: list[tuple[int, int]]
) -> tuple[int, int]:
    r"""扩张跨包裹边界的替换区间至完整覆盖 ``[ws, we)``，避免产生未闭合花括号。"""
    if not wrappers:
        return start, end
    changed = True
    while changed:
        changed = False
        for ws, we in wrappers:
            if start < we and end > ws and not (ws <= start and end <= we):
                ns = min(start, ws)
                ne = max(end, we)
                if ns != start or ne != end:
                    start, end = ns, ne
                    changed = True
    return start, end


def find_resid_spans(text: str) -> list[tuple[int, int, str]]:
    r"""抽取原文坐标系下的残英 span ``(start, end, span_text)``（按 ``end`` 降序回写）。"""
    base = mask_tex_and_math(text, unclosed_to_eol=True)
    if len(base) != len(text):  # 等长契约失效，坐标系不可用
        return []
    masked = _mask_zones(text, base)
    unwrapped, wrappers = _unwrap_transparent_inline(masked)

    spans: list[tuple[int, int, str]] = []
    p_start = 0
    bounds = [(m.start(), m.end()) for m in _PARA_BOUND_RX.finditer(unwrapped)]
    bounds.append((len(unwrapped), len(unwrapped)))
    for pb, pe in bounds:
        para = unwrapped[p_start:pb]
        base_off = p_start
        p_start = pe
        pos = 0
        for piece in _SPAN_DELIM_RX.split(para):
            start = base_off + pos
            pos += len(piece) + 1  # +1 = 被吃掉的分切字符
            body = piece
            if start > 0 and unwrapped[start - 1] == "\\":
                nm = _CS_NAME_RX.match(body)
                cs = nm.group(0).rstrip("*") if nm is not None else ""
                cm = (
                    _CS_HEAD_NOOPT_RX.match(body)
                    if cs in _PROSE_BRACKET_CS
                    else _CS_HEAD_RX.match(body)
                )
                if cm is not None:
                    start += cm.end()
                    body = body[cm.end() :]
            run = body.strip()
            i0, i1 = _edge_bounds(run)
            core = run[i0:i1]
            # 对经透传拼接出的多空格核心先折叠空白再校验词数与豁免
            norm_core = re.sub(r"[ \t]+", " ", core) if wrappers else core
            if _span_ok(norm_core):
                lead = len(body) - len(body.lstrip())
                s0 = start + lead + i0
                e0 = start + lead + i1
                s1, e1 = _balance_wrapper_span(s0, e0, wrappers)
                if wrappers and (s1 != s0 or e1 != e0):
                    core_out = re.sub(r"[ \t]+", " ", unwrapped[s1:e1]).strip()
                else:
                    core_out = norm_core
                if spans and s1 < spans[-1][1]:
                    continue
                spans.append((s1, e1, core_out))
    return spans


def _clean_zh(zh: str) -> str | None:
    r"""回译清理闸——零 CJK/含结构符（``\{}&$%#^_~``/``[[``）→ ``None``。"""
    zh = re.sub(r"\s+", " ", zh.strip())
    if not zh or _ZH_BAD_RX.search(zh) or not CJK_RX.search(zh):
        return None
    return zh


def _collect_jobs(
    texts: Mapping[str, str],
    *,
    protected: bool,
) -> list[tuple[str, str, list[tuple[int, int, str]]]]:
    jobs = []
    for key, raw in texts.items():
        # 占位符隔断两侧散文，坐标仍相对原块。不可跨命令吞掉格式壳。
        visible = PH_RX.sub(lambda m: "\x00" * len(m[0]), raw) if protected else raw
        if protected:
            # 已分块的正文中命令应由占位符保护，裸命令参数的用途无法推断。
            if "\\" in visible or "{" in visible or "}" in visible:
                continue
            visible = CJK_RX.sub(lambda m: "\x00" * len(m[0]), visible)
        spans = find_resid_spans(visible)
        if protected:
            spans = [
                (a, b, run) for a, b, run in spans if not _ZH_BAD_RX.search(raw[a:b])
            ]
        if spans:
            jobs.append((key, raw, spans))
    return jobs


def _apply_jobs(
    jobs: list[tuple[str, str, list[tuple[int, int, str]]]],
    table: dict[str, str | None],
    metrics: dict,
) -> dict[str, str]:
    updates = {}
    for key, raw, spans in jobs:
        text = raw
        for start, end, run in sorted(spans, key=lambda t: -t[0]):
            zh = table.get(run)
            if zh is None:
                metrics["kept_en"] += 1
                continue
            if (
                start > 0
                and text[start - 1].isascii()
                and text[start - 1].isalpha()
                and zh
                and zh[0].isascii()
                and zh[0].isalpha()
            ):
                i = start - 1
                while (
                    i >= 0
                    and text[i].isascii()
                    and (text[i].isalpha() or text[i] == "@")
                ):
                    i -= 1
                if i >= 0 and text[i] == "\\" and not is_escaped_bs(text, i):
                    zh = " " + zh
            text = text[:start] + zh + text[end:]
            metrics["replaced"] += 1
        if text != raw:
            updates[key] = text
    return updates


def _is_english_target(
    target_lang: str | None,
    opts: SweepOpts,
    prefix: PaperPromptPrefix | None,
) -> bool:
    """判断本次清扫目标语言是否为英文（英文目标下残英清扫为 no-op）。"""
    eff = (target_lang if target_lang is not None else opts.target_lang).strip().lower()
    if eff == "en" or eff.startswith("en-") or eff == "english":
        return True
    return (
        target_lang is None
        and prefix is not None
        and prefix.tgt_lang.strip().lower() == "english"
    )


#: 仅在合同违约类错误下允许批二分（429/5xx/400/Auth 等绝不二分放大负载）
_BISECT_ERRORS: Final = (
    LengthTruncatedError,
    EmptyContentError,
    ContentFilterError,
    MalformedResponseError,
)


def _resid_messages(
    body: str, *, batch: bool, prefix: PaperPromptPrefix | None
) -> tuple[str, str, str | None]:
    """组装残英清扫的 ``(system, user, prompt_cache_key)``（优先复用冻结 ``prefix``）。"""
    if prefix is not None:
        proto = "resid_batch" if batch else "resid"
        mode = "resid | batch" if batch else "resid | single"
        directive = prompts.mode_directive(
            "para", proto, src_lang=prefix.src_lang, tgt_lang=prefix.tgt_lang
        )
        return (
            prefix.system,
            prompts.compose_user_message(mode, directive, body),
            prefix.cache_key,
        )
    return (_SYS_BATCH_PROMPT if batch else _SYS_PROMPT), body, None


async def sweep_tree(  # noqa: PLR0913 -- 独立文件树清扫入口显式参数面
    root: Path,
    translator: Translator,
    opts: SweepOpts = DEFAULT_OPTS,
    *,
    cache: dict | None = None,
    prefix: PaperPromptPrefix | None = None,
    target_lang: str | None = None,
    seen_none: set[str] | None = None,
) -> dict:
    """独立工具入口。生产构建仅消费冻结的译块。"""

    def read_tree() -> dict[str, str]:
        return {
            p.relative_to(root).as_posix(): p.read_text(
                encoding="utf-8", errors="replace"
            )
            for p in sorted(root.rglob("*"), key=lambda p: p.as_posix())
            if p.suffix.lower() == ".tex"
        }

    updates, metrics = await sweep_chunks(
        await asyncio.to_thread(read_tree),
        translator,
        opts,
        cache=cache,
        prefix=prefix,
        target_lang=target_lang,
        seen_none=seen_none,
        protected=False,
    )
    for rel, text in updates.items():
        await asyncio.to_thread(
            (root / rel).write_text, text, encoding="utf-8", newline=""
        )
    return metrics


@dataclasses.dataclass
class _SweepCtx:
    """``sweep_chunks`` 执行态——收敛并发信号量、预算、缓存写入与批次二分方法。"""

    translator: Translator
    opts: SweepOpts
    prefix: PaperPromptPrefix | None
    cache: dict | None
    seen_none: set[str] | None
    cancelled: Callable[[], bool] | None
    budget: BudgetGuard
    sem: asyncio.Semaphore
    metrics: dict[str, int]
    table: dict[str, str | None] = dataclasses.field(default_factory=dict)
    aborted: bool = False

    def cache_key(self, run: str) -> str:
        return segment_key(
            run,
            _CACHE_ROLE,
            masked_snapshot=self.prefix.cache_key if self.prefix else "",
        )

    def mark_none(self, runs: list[str]) -> None:
        for r in runs:
            self.table[r] = None

    def record_result(self, run: str, raw_part: str) -> None:
        zh = _clean_zh(clean_generated_spaces(run, decode_newlines(raw_part)))
        if zh is not None and self.cache is not None:
            self.cache[self.cache_key(run)] = zh
        elif zh is None and self.seen_none is not None:
            self.seen_none.add(run)
        self.table[run] = zh

    async def invoke(
        self, system: str, user: str, prompt_cache_key: str | None
    ) -> str | None:
        async with self.sem:
            if self.cancelled and self.cancelled():
                raise asyncio.CancelledError
            if self.aborted:
                return None
            with usage_stage("resid"):
                return await asyncio.wait_for(
                    call_translator(
                        self.translator,
                        system=system,
                        user=user,
                        temperature=self.opts.temperature,
                        max_tokens=self.opts.max_tokens,
                        prompt_cache_key=prompt_cache_key,
                        reasoning_effort="none",
                    ),
                    timeout=self.opts.span_timeout,
                )

    async def translate_single(self, run: str) -> None:
        if self.aborted or not self.budget.try_consume():
            self.table[run] = None
            return
        system, user, prompt_cache_key = _resid_messages(
            re.sub(r"\s+", " ", run), batch=False, prefix=self.prefix
        )
        try:
            out = await self.invoke(system, user, prompt_cache_key)
        except (AuthError, BillingError):
            self.aborted = True
            self.table[run] = None
            return
        except Exception:  # noqa: BLE001 -- 单 span 失败留英文不拖垮整篇
            self.table[run] = None
            return
        if out is None:
            self.table[run] = None
            return
        self.metrics["calls"] += 1
        self.record_result(run, str(out))

    async def request_batch(self, runs: list[str]) -> tuple[str, list[str] | None]:
        """执行单次残英微批调用，返回 ``("ok", parts)`` / ``("bisect", None)`` / ``("skip", None)``。"""
        payload, _members = encode_batch_members([re.sub(r"\s+", " ", r) for r in runs])
        system, user, prompt_cache_key = _resid_messages(
            payload, batch=True, prefix=self.prefix
        )
        try:
            if len(runs) >= 2:  # noqa: PLR2004 -- 多成员批禁盲目合同重试，交由二分拆批
                with no_contract_retry():
                    raw = await self.invoke(system, user, prompt_cache_key)
            else:
                raw = await self.invoke(system, user, prompt_cache_key)
        except (AuthError, BillingError):
            self.aborted = True
            return "skip", None
        except _BISECT_ERRORS:
            return "bisect", None
        except Exception:  # noqa: BLE001 -- 非合同违约错误或超时跳过本批不二分
            return "skip", None
        if raw is None:
            return "skip", None
        self.metrics["calls"] += 1
        parts = parse_batch_response(str(raw), len(runs))
        return ("bisect", None) if parts is None else ("ok", parts)

    async def translate_batch(self, runs: list[str]) -> None:
        if self.aborted:
            self.mark_none(runs)
            return
        if len(runs) == 1:
            await self.translate_single(runs[0])
            return
        if not self.budget.try_consume():
            self.mark_none(runs)
            return
        status, parts = await self.request_batch(runs)
        if status == "ok" and parts is not None:
            for run, part in zip(runs, parts, strict=True):
                self.record_result(run, part)
            return
        if status == "bisect" and not self.aborted:
            mid = len(runs) // 2
            await asyncio.gather(
                self.translate_batch(runs[:mid]),
                self.translate_batch(runs[mid:]),
            )
            return
        self.mark_none(runs)


async def sweep_chunks(  # noqa: PLR0913 -- 块级残英清扫入口显式参数面
    texts: Mapping[str, str],
    translator: Translator,
    opts: SweepOpts = DEFAULT_OPTS,
    *,
    cache: dict | None = None,
    prefix: PaperPromptPrefix | None = None,
    target_lang: str | None = None,
    seen_none: set[str] | None = None,
    protected: bool = True,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[dict[str, str], dict[str, int]]:
    """按唯一残英段微批请求，返回发生变化的完整块和本轮统计。"""
    metrics = {
        "files": 0,
        "spans": 0,
        "uniq": 0,
        "calls": 0,
        "cache_hits": 0,
        "kept_en": 0,
        "replaced": 0,
    }
    if _is_english_target(target_lang, opts, prefix):
        return {}, metrics

    jobs = await asyncio.to_thread(_collect_jobs, texts, protected=protected)
    uniq = dict.fromkeys(run for _, _, spans in jobs for _, _, run in spans)
    metrics |= {
        "files": len(jobs),
        "spans": sum(len(s) for _p, _r, s in jobs),
        "uniq": len(uniq),
    }
    if not jobs:
        return {}, metrics

    ctx = _SweepCtx(
        translator=translator,
        opts=opts,
        prefix=prefix,
        cache=cache,
        seen_none=seen_none,
        cancelled=cancelled,
        budget=BudgetGuard.for_work_items(1, override=opts.max_calls),
        sem=asyncio.Semaphore(max(1, opts.concurrency)),
        metrics=metrics,
    )
    pending: list[str] = []
    for run in uniq:
        if seen_none is not None and run in seen_none:
            ctx.table[run] = None
            continue
        key = ctx.cache_key(run)
        if cache is not None and key in cache:
            zh = _clean_zh(str(cache[key]))
            if zh is not None:
                metrics["cache_hits"] += 1
                ctx.table[run] = zh
                continue
        pending.append(run)

    clean_for_pack = [re.sub(r"\s+", " ", r) for r in pending]
    batches = (
        pack_batches(
            clean_for_pack,
            max_chars=opts.batch_max_chars,
            max_items=opts.batch_max_items,
            min_chars=1,
            workers=1,
        )
        if pending
        else []
    )
    ctx.budget = BudgetGuard.for_work_items(len(batches), override=opts.max_calls)
    if batches:
        if len(batches) > 1:
            warmup_idx = min(
                range(len(batches)),
                key=lambda bi: sum(len(clean_for_pack[i]) for i in batches[bi]),
            )
            warmup_grp = batches.pop(warmup_idx)
            await ctx.translate_batch([pending[i] for i in warmup_grp])
        if batches:
            await asyncio.gather(
                *(ctx.translate_batch([pending[i] for i in grp]) for grp in batches)
            )

    return await asyncio.to_thread(_apply_jobs, jobs, ctx.table, metrics), metrics
