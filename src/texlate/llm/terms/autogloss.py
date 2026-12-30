"""从摘要、标题和正文样本提取双语术语；总预算耗尽抛 ``TimeoutError``，单批失败不影响他批。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from typing import TYPE_CHECKING

from texlate.core.text import JSON_FENCE_RX
from texlate.llm.gateway.client import (
    DEFAULT_MODEL,
    REASONING_MIN_MAX_TOKENS,
    ChatError,
    ChatOptions,
    usage_stage,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from texlate.llm.gateway.client import ChatClient, ChatResult

log = logging.getLogger(__name__)

EXTRACT_MODEL = DEFAULT_MODEL
EXTRACT_BATCH_CHARS = 12000
EXTRACT_MAX_BATCHES = 1
_HEADING_MAX_CHARS = 160
#: 短标题配额占单批上限 1/5
_HEADING_BUDGET_DIVISOR = 5
EXTRACT_TEMPERATURE = 0.1
EXTRACT_MAX_TOKENS = REASONING_MIN_MAX_TOKENS
#: 容忍上游排队尖峰，远低于 DEFAULT_TIMEOUT.read（300s），避免可选增强长时间阻塞正文翻译
EXTRACT_TIMEOUT_S = 45.0
#: 超长文本通常是句子泄漏而非术语
SRC_MAX_CHARS = 100
#: 丢弃 "AI"→"AI" 类短原语回显
MIN_KEEP_CHARS = 3
_MIN_SINGULAR_LEN = 4
#: 这些词尾的 s 不是复数（business/class/analysis/status）
_PLURAL_SAFE_TAILS = ("ss", "us", "is")
#: 单测与 SYSTEM_PROMPT 共用此关键词防条款漂移
MASK_CLAUSE_KEYWORD = "opaque"


def _build_system_prompt(target_lang: str = "Simplified Chinese") -> str:
    lang = target_lang.strip() or "Simplified Chinese"
    llm_tgt = (
        "大语言模型"
        if lang.lower() == "simplified chinese"
        else f"<translation of LLM in {lang}>"
    )
    return f"""\
You are an expert multilingual terminologist. Extract key terms from the text and translate them into {lang}.

### Extraction Rules
1. Include only: named entities (people, orgs, locations, theorem/algorithm names, dates) and domain-specific nouns/noun phrases essential to meaning.
2. No full sentences. Ignore function words.
3. Use minimal noun phrases (<=5 words unless a named entity). No generic academic nouns (e.g., model, case, property) unless part of a standard term.
4. No mathematical items: variables (X1, a, epsilon), symbols, subscripts/superscripts, formula fragments, mappings (T: H1->H2), etc. Keep only natural-language concepts.
5. The text contains masked placeholders of the form [[WORD_n]] (e.g. [[MATH_12]], [[CITE_34]]). Treat them as opaque tokens: do not extract them, and do not emit them in "src" or "tgt".
6. Return at most 24 terms. Prioritize recurring technical phrases from the title and abstract. Extract each term once, in order of first appearance.

### Translation Rules
1. Translate each term into {lang}.
2. Keep proper names in original language unless a well-known translation exists.
3. Ensure consistent translations.

### Output Format
- Return ONLY a valid JSON array.
- Each element: {{"src": "...", "tgt": "..."}}.
- No comments, no backticks, no extra text.
- If no terms: [].

### Example
For terms "LLM", "GPT":
[
  {{"src": "LLM", "tgt": "{llm_tgt}"}},
  {{"src": "GPT", "tgt": "GPT"}}
]"""


SYSTEM_PROMPT = _build_system_prompt()


def _prompt_cache_key(prompt: str) -> str:
    return (
        "texlate:autogloss:" + hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
    )


_USER_TEMPLATE = """\
Input Text:
```
{text_to_process}
```

Return JSON ONLY. NO OTHER TEXT."""


class TermParseError(ValueError):
    """抽取应答非约定 JSON 形态（坏 JSON / 非 list / 无 ``[…]`` 段）。"""


def _clean_json_output(raw: str) -> str:
    """剥 Markdown ``` 围栏（复用 ``core.text.JSON_FENCE_RX``）或 ``<json>`` 标签。"""
    s = raw.strip()
    if m := JSON_FENCE_RX.match(s):
        s = m.group("body").strip()
    if s.startswith("<json>"):
        s = s.removeprefix("<json>").removesuffix("</json>").strip()
    return s


def _json_span(cleaned: str) -> object:
    """前后散文包裹形的兜底：取最外 ``[…]`` 切片 strict loads；无片/坏片 → ``TermParseError``。"""
    i, j = cleaned.find("["), cleaned.rfind("]")
    if i == -1 or j <= i:
        msg = f"no JSON array span in response: {cleaned[:120]!r}"
        raise TermParseError(msg)
    try:
        return json.loads(cleaned[i : j + 1])
    except (json.JSONDecodeError, RecursionError) as e:
        msg = f"JSON array span decode failed: {e}"
        raise TermParseError(msg) from e


def _parse_pairs(content: str) -> list[tuple[str, str]]:
    """解析模型应答为 ``(src, tgt)`` 对列；单条畸形跳过，整体非约定 JSON 抛 ``TermParseError``。"""
    cleaned = _clean_json_output(content)
    try:
        data: object = json.loads(cleaned)
    except (json.JSONDecodeError, RecursionError):
        data = _json_span(cleaned)
    if not isinstance(data, list):
        msg = f"extractor response is not a list: {type(data).__name__}"
        raise TermParseError(msg)
    pairs: list[tuple[str, str]] = []
    for item in data:
        if not isinstance(item, dict) or "src" not in item or "tgt" not in item:
            continue
        src, tgt = str(item["src"]).strip(), str(item["tgt"]).strip()
        if not src or not tgt or len(src) >= SRC_MAX_CHARS:
            continue
        if src == tgt and len(src) < MIN_KEEP_CHARS:
            continue
        if "[[" in src or "[[" in tgt:
            # 防占位符泄漏进 system prompt
            continue
        pairs.append((src, tgt))
    return pairs


def _norm_key(src: str) -> str:
    """表决归一键：小写、折叠空白并对末词去复数 ``s``（仅用于票数聚合，返回键保留原文）。"""
    s = re.sub(r"\s+", " ", src.strip().lower())
    head, _, last = s.rpartition(" ")
    if (
        len(last) >= _MIN_SINGULAR_LEN
        and last.endswith("s")
        and not last.endswith(_PLURAL_SAFE_TAILS)
    ):
        last = last[:-1]
    return f"{head} {last}".strip()


def _is_heading_like(text: str) -> bool:
    """判断片段是否为紧凑单行标题/小节名（术语密度高，优先纳入抽取批）。"""
    s = text.strip()
    return bool(s) and len(s) <= _HEADING_MAX_CHARS and "\n" not in s


def _pick_corpus(texts: list[str], cap: int) -> list[str]:
    """优先收录开篇与短标题（≤``cap // 5``），余量等距抽样；首条即超限时仍保留首条。"""
    total = sum(len(t) for t in texts)
    if total <= cap:
        return list(texts)
    if len(texts[0]) > cap:
        return [texts[0]]

    heading_cap = cap // _HEADING_BUDGET_DIVISOR
    heading_idxs: set[int] = set()
    heading_acc = 0
    for idx in range(1, len(texts)):
        t = texts[idx]
        if _is_heading_like(t) and heading_acc + len(t) <= heading_cap:
            heading_idxs.add(idx)
            heading_acc += len(t)

    body_idxs = [idx for idx in range(len(texts)) if idx not in heading_idxs]
    body_cap = max(1, cap - heading_acc)
    body_total = sum(len(texts[idx]) for idx in body_idxs)
    stride = max(1, -(-body_total // body_cap))
    picked_idxs: set[int] = set(heading_idxs)
    acc = heading_acc
    for picked_body, idx in enumerate(body_idxs[::stride]):
        t = texts[idx]
        if picked_body and acc + len(t) > cap:
            break
        picked_idxs.add(idx)
        acc += len(t)
    return [texts[idx] for idx in sorted(picked_idxs)]


def _pack_batches(texts: list[str], batch_chars: int) -> list[str]:
    """文列贪心打包：空行相接、每批 ≤batch_chars（单条超长独占一批）。"""
    batches, cur = [], ""
    for t in texts:
        if cur and len(cur) + len(t) + 2 > batch_chars:
            batches.append(cur)
            cur = t
        else:
            cur = f"{cur}\n\n{t}" if cur else t
    if cur:
        batches.append(cur)
    return batches


async def _ask(
    client: ChatClient,
    model: str,
    batch: str,
    reasoning_effort: str = "",
    *,
    target_lang: str = "Simplified Chinese",
) -> ChatResult:
    """单批一次抽取调用（静态 system 指令 + 动态 user 文本）。"""
    prompt = _build_system_prompt(target_lang)
    user_msg = _USER_TEMPLATE.replace("{text_to_process}", batch)
    with usage_stage("autogloss"):
        return await client.chat(
            model,
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": user_msg},
            ],
            options=ChatOptions(
                temperature=EXTRACT_TEMPERATURE,
                max_tokens=EXTRACT_MAX_TOKENS,
                reasoning_effort=reasoning_effort,
                prompt_cache_key=_prompt_cache_key(prompt),
            ),
        )


async def extract_terms(  # noqa: PLR0913 -- corpus + model/batch cap/effort/target_lang 独立旋钮
    texts: Iterable[str],
    client: ChatClient,
    *,
    model: str = EXTRACT_MODEL,
    batch_chars: int = EXTRACT_BATCH_CHARS,
    max_batches: int = EXTRACT_MAX_BATCHES,
    reasoning_effort: str = "",
    target_lang: str = "Simplified Chinese",
) -> dict[str, str]:
    """并发多批抽取双语术语并按确定性多数表决返回 ``{en: zh}``。"""
    if batch_chars < 1 or max_batches < 1:
        msg = f"batch_chars={batch_chars} / max_batches={max_batches} must be >= 1"
        raise ValueError(msg)
    srcs = [t for t in texts if t and t.strip()]
    if not srcs:
        return {}
    batches = _pack_batches(_pick_corpus(srcs, batch_chars * max_batches), batch_chars)[
        :max_batches
    ]

    errors: list[Exception] = []

    async def _run_batch(i: int, batch: str) -> list[tuple[str, str]]:
        try:
            r = await _ask(
                client, model, batch, reasoning_effort, target_lang=target_lang
            )
            return _parse_pairs(r.content)
        except (ChatError, TermParseError) as e:
            errors.append(e)
            log.warning("autogloss: 第 %d/%d 批放弃（%s）", i + 1, len(batches), e)
            return []

    async with asyncio.timeout(EXTRACT_TIMEOUT_S):
        batch_results = await asyncio.gather(
            *(_run_batch(i, batch) for i, batch in enumerate(batches))
        )
    if len(errors) == len(batches):
        raise errors[0]
    votes: dict[str, list[str]] = {}
    forms: dict[str, list[str]] = {}
    for pairs in batch_results:
        for src, tgt in pairs:
            key = _norm_key(src)
            if not key:
                continue
            votes.setdefault(key, []).append(tgt)
            forms.setdefault(key, []).append(src)
    table: dict[str, str] = {}
    for key, tgts in votes.items():
        win_tgt = Counter(tgts).most_common(1)[0][0]
        win_src = Counter(forms[key]).most_common(1)[0][0]
        table[win_src] = win_tgt
    log.info("autogloss: %d 批 → %d 词", len(batches), len(table))
    return table
