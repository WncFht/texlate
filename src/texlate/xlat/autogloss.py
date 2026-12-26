"""自动术语抽取（auto-extract-glossary）：masked chunk 文列 → LLM 域名词表 → 多数表决 ``{en: zh}``。

仿 BabelDOC ``automatic_term_extractor.py`` 的 prompt（≤5 词域名词短语 + 具名实体、
排数学项、JSON ``[{"src","tgt"}]`` 出）+ ``translation_config.
finalize_auto_extracted_glossary`` 的逐 src ``Counter.most_common`` 多数表决。
小样本探针（5 篇跨域 113 词 ~96% 正确）与扩样 A/B
（term_inconsistency 100%→43%）定案后产品化。

调用约定（术语抽取路径、非 judge 面）：默认模型 ``swe-2-medium``、temperature 0.1、
max_tokens 8192（reasoning 预算下限）；传输错误 ``call_with_backoff`` 3 试，
read timeout 沿用 ``ChatClient`` 默认 300s。网关地址/密钥不进本模块——
``client`` 由调用方注入。

失败降级：单批坏 JSON（``TermParseError``）或重试尽败（``ChatError``）只丢
该批，不炸整篇；零命中返 ``{}``；``max_batches`` 封顶防巨篇烧量（超量时按
等距抽样保整篇广度，照扩样探针的 strided subset）。返回键保留 src 原文形——
``Glossary.doc_filter`` 的词边界匹配要吃文中实形；大小写/复数/空白差异只
在表决归一键（``_norm_key``）里折合。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from functools import partial
from typing import TYPE_CHECKING, Final

from .client import (
    DEFAULT_MODEL,
    REASONING_MIN_MAX_TOKENS,
    ChatError,
    ChatOptions,
    usage_stage,
)
from .retry import RetryPolicy, call_with_backoff

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .client import ChatClient, ChatResult

log = logging.getLogger(__name__)

#: 术语抽取路径默认模型——非 judge 面；引 ``DEFAULT_MODEL`` 钉在免费集池首
EXTRACT_MODEL = DEFAULT_MODEL
#: 单批打包上限（字符）——合并为单批 12k 优先采样（摘要 + 节标题 + 等距正文），兼顾精度与耗时
EXTRACT_BATCH_CHARS = 12000
#: 单篇抽取调用封顶（默认 1 批，调用数减半并减少并发抖动）
EXTRACT_MAX_BATCHES = 1
#: 短标题类片段长度上限（优先收录进抽取语料，提升专业术语覆盖率）
_HEADING_MAX_CHARS = 160
#: 短标题配额占单批上限比例的分母（至多占 cap 的 1/5）
_HEADING_BUDGET_DIVISOR = 5
#: 枚举任务低温即可（探针定案值）
EXTRACT_TEMPERATURE = 0.1
#: reasoning 模型思考也吃预算——单源引 client 下限
EXTRACT_MAX_TOKENS = REASONING_MIN_MAX_TOKENS
#: 单批传输重试上限（探针定案值）
EXTRACT_TRIES = 3
#: 单条 src 长度上限——BabelDOC 同款 100 字闸（更长 = 句子泄漏非术语）
SRC_MAX_CHARS = 100
#: src==tgt 保原语条目的最短长度（``"AI"→"AI"`` 类短回显当噪音弃）
MIN_KEEP_CHARS = 3
#: 归一化去尾 s 的最短词长（更短的词去尾会削掉词干）
_MIN_SINGULAR_LEN = 4
#: 这些词尾的 s 不是复数（business/class/analysis/status 词干防削）
_PLURAL_SAFE_TAILS = ("ss", "us", "is")
#: prompt 占位符条款的约定关键词——钉测与 prompt 引同一常量，防条款漂移
MASK_CLAUSE_KEYWORD = "opaque"

#: 静态 system 抽取指令（跨批复用同一 system 前缀以命中 KV 缓存）
SYSTEM_PROMPT = """\
You are an expert multilingual terminologist. Extract key terms from the text and translate them into Simplified Chinese.

### Extraction Rules
1. Include only: named entities (people, orgs, locations, theorem/algorithm names, dates) and domain-specific nouns/noun phrases essential to meaning.
2. No full sentences. Ignore function words.
3. Use minimal noun phrases (<=5 words unless a named entity). No generic academic nouns (e.g., model, case, property) unless part of a standard term.
4. No mathematical items: variables (X1, a, epsilon), symbols, subscripts/superscripts, formula fragments, mappings (T: H1->H2), etc. Keep only natural-language concepts.
5. The text contains masked placeholders of the form [[WORD_n]] (e.g. [[MATH_12]], [[CITE_34]]). Treat them as opaque tokens: do not extract them, and do not emit them in "src" or "tgt".
6. Extract each term once. Keep order of first appearance.

### Translation Rules
1. Translate each term into Simplified Chinese.
2. Keep proper names in original language unless a well-known translation exists.
3. Ensure consistent translations.

### Output Format
- Return ONLY a valid JSON array.
- Each element: {"src": "...", "tgt": "..."}.
- No comments, no backticks, no extra text.
- If no terms: [].

### Example
For terms "LLM", "GPT":
[
  {"src": "LLM", "tgt": "大语言模型"},
  {"src": "GPT", "tgt": "GPT"}
]"""

#: 静态抽取指令对应的稳定 KV 缓存键（跨任务复用同一 ``SYSTEM_PROMPT`` 前缀）
_AUTOGLOSS_CACHE_KEY: Final = (
    "texlate:autogloss:"
    + hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:16]
)

_USER_TEMPLATE = """\
Input Text:
```
{text_to_process}
```

Return JSON ONLY. NO OTHER TEXT."""

#: 围栏标签剥除序——``<json>``/``````json``/`````` 前缀 + ``</json>``/`````` 尾
_FENCE_HEADS = ("<json>", "```json", "```")
_FENCE_TAILS = ("</json>", "```")


class TermParseError(ValueError):
    """抽取应答非约定 JSON 形态（坏 JSON / 非 list / 无 ``[…]`` 段）。"""


def _clean_json_output(raw: str) -> str:
    """剥 ``<json>``/`````` 围栏（BabelDOC ``_clean_json_output`` 同款，顺序先 ``json`` 后缀形）。"""
    s = raw.strip()
    for tag in _FENCE_HEADS:
        s = s.removeprefix(tag)
    for tag in _FENCE_TAILS:
        s = s.removesuffix(tag)
    return s.strip()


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
    """模型应答 → ``(src, tgt)`` 对列；整体形态非约定 → ``TermParseError``。

    接受裸数组 / `````` 围栏 / ``<json>`` 围栏 / 前后散文包裹四形态（散文形
    走 ``_json_span`` 最外 ``[…]`` 切片）。逐条校验：dict+src/tgt、
    src<SRC_MAX_CHARS、无 ``[[`` 占位符泄漏、src==tgt 短回显丢弃——单条
    畸形跳过不炸批，整批 JSON 坏才抛。
    """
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
            # 占位符泄漏——[[X_n]] 进术语表会原样污染 system prompt
            continue
        pairs.append((src, tgt))
    return pairs


def _norm_key(src: str) -> str:
    """表决归一键：小写 + 空白折叠 + 末词复数去尾 s（返回键不走此键，保留原文形）。

    ``System size`` / ``system sizes`` / ``system  size`` → 同键。
    ``_PLURAL_SAFE_TAILS`` 词尾（ss/us/is）不是复数 s，词干防削。只动末词——
    短语中部复数属原文差异，归一过狠会把真异词并票。
    """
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
    """优先收录开篇摘要与短节标题，余量按全篇等距抽样补齐至 ``cap`` 字符。

    - 全文不超过 ``cap`` 时原样返回；
    - 首条即超 ``cap`` 时仍保底返回首条（oversized-singleton 合同，不把整篇静默丢成 ``{}``）；
    - 短单行标题类片段优先占据至多 ``cap // 5`` 配额，其余正文片段按等距步长覆盖全篇并按原文序合并。
    """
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
    stride = max(1, -(-body_total // body_cap))  # ceil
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
) -> ChatResult:
    """单批一次抽取调用（静态 system 指令 + 动态 user 文本）；重试由 ``call_with_backoff`` 包。"""
    user_msg = _USER_TEMPLATE.replace("{text_to_process}", batch)
    with usage_stage("autogloss"):
        return await client.chat(
            model,
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            options=ChatOptions(
                temperature=EXTRACT_TEMPERATURE,
                max_tokens=EXTRACT_MAX_TOKENS,
                reasoning_effort=reasoning_effort,
                prompt_cache_key=_AUTOGLOSS_CACHE_KEY,
            ),
        )


async def extract_terms(  # noqa: PLR0913 -- corpus + model/batch cap/effort 独立旋钮
    texts: Iterable[str],
    client: ChatClient,
    *,
    model: str = EXTRACT_MODEL,
    batch_chars: int = EXTRACT_BATCH_CHARS,
    max_batches: int = EXTRACT_MAX_BATCHES,
    reasoning_effort: str = "",
) -> dict[str, str]:
    """Masked chunk 文列 → ``{en: zh}`` 术语表（并发多批抽取 + 确定性多数表决）。

    流程：``_pick_corpus`` 等距抽样到 ``batch_chars*max_batches`` 字内 →
    ``_pack_batches`` 打包 → ``asyncio.gather`` 并发执行各批 ``_ask``
    （``call_with_backoff`` 3 试 + ``usage_stage("autogloss")``）→
    按原批序合并 ``_parse_pairs`` 并多数表决，确保并发下结果仍完全确定。
    """
    if batch_chars < 1 or max_batches < 1:
        msg = f"batch_chars={batch_chars} / max_batches={max_batches} must be >= 1"
        raise ValueError(msg)
    srcs = [t for t in texts if t and t.strip()]
    if not srcs:
        return {}
    batches = _pack_batches(_pick_corpus(srcs, batch_chars * max_batches), batch_chars)[
        :max_batches
    ]
    policy = RetryPolicy(max_tries=EXTRACT_TRIES)

    async def _run_batch(i: int, batch: str) -> list[tuple[str, str]]:
        try:
            r = await call_with_backoff(
                partial(_ask, client, model, batch, reasoning_effort), policy=policy
            )
            return _parse_pairs(r.content)
        except (ChatError, TermParseError) as e:
            log.warning("autogloss: 第 %d/%d 批放弃（%s）", i + 1, len(batches), e)
            return []

    batch_results = await asyncio.gather(
        *(_run_batch(i, batch) for i, batch in enumerate(batches))
    )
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
