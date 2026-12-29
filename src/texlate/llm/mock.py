r"""不触网、确定性的占位译文 ``MockTranslator``（用于 E2E/bench/干跑）。"""

from __future__ import annotations

import json
import re
from typing import Any

from texlate.llm.protocol import prompts

MOCK_ZH = "这是译文"

#: 原位保留占位符、控制序列及 fragile 符号，避免触发 cs_dropped/数学计数差
_MOCK_TOKEN_RX = re.compile(
    r"⟨\d+(?:-\d+)?⟩|\[\[[A-Z_]+_\d+\]\]|\[\[[A-Z][A-Z_]*\]\]|\\[a-zA-Z@]+\*?|\\(?!\[\[).|[][(){}|~$&]"
)
#: 仅替换 ASCII 字母 run 且不跨行，保留换行布局与控制序列边界
_PROSE_RUN_RX = re.compile(r"[a-zA-Z][^\n]*[a-zA-Z]|[a-zA-Z]")
_MOCK_NUM_RX = re.compile(r"^(\[\d+\])\s?(.*)$", re.DOTALL)
_UNTRUSTED_RX = re.compile(
    re.escape(prompts.UNTRUSTED_OPEN)
    + r"\n(.*?)\n"
    + re.escape(prompts.UNTRUSTED_CLOSE),
    re.DOTALL,
)
_UNTRUSTED_PAIRED_RX = re.compile(
    r"<(?P<tag>untrusted_source(?:_[0-9a-f]+)?)>\n(?P<body>.*?)\n</(?P=tag)>",
    re.DOTALL,
)


def unwrap_untrusted(user: str) -> str:
    """剥除 ``compose_user_message`` 的 ``<untrusted_source[_nonce]>`` 配对隔离外壳。"""
    m = _UNTRUSTED_PAIRED_RX.search(user)
    return m.group("body") if m is not None else user


#: 首行序号且全文 ≥2 头才按批处理，防单块字面 [1] 误判
_MOCK_HEAD_RX = re.compile(r"^\[\d+\](?:[ \t]|$)")
_MOCK_BATCH_MIN_HEADS = 2

#: 按 ~8 英文字符折倍 MOCK_ZH，避免短桩触发长度比误判
_MOCK_ZH_PER_CHARS = 8


def _mock_zh(text: str, zh: str) -> str:
    """``zh`` 按 ``text`` 长度折倍——产出 CJK≈拉丁/2 的拟真密度。"""
    return zh * max(1, len(text) // _MOCK_ZH_PER_CHARS)


def _mock_translate_text(text: str, zh: str) -> str:
    r"""原位保留 token，仅将行内字母 run 替换为按比例长度的中文串，防 ``\cs``+CJK 熔合。"""
    out: list[str] = []
    pos = 0
    for m in _MOCK_TOKEN_RX.finditer(text):
        out.append(
            _PROSE_RUN_RX.sub(
                lambda m2: _mock_zh(m2.group(0), zh), text[pos : m.start()]
            )
        )
        out.append(m.group(0))
        pos = m.end()
    out.append(_PROSE_RUN_RX.sub(lambda m2: _mock_zh(m2.group(0), zh), text[pos:]))
    return "".join(out)


class MockTranslator:
    """确定性占位译文器，保留占位符/控制字/括号并回显批编号。"""

    def __init__(self, zh: str = MOCK_ZH) -> None:
        """`zh` = 散文段替换成的固定中文串。"""
        self.zh = zh
        self.calls: list[dict[str, Any]] = []  # 测试可断言调用次数/内容

    async def translate(  # noqa: PLR0913 -- 对齐 Translator 协议参数面
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, str] | None = None,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        """返回 mock 译文（自动剥离 ``<untrusted_source>`` 外壳与参考块）。"""
        self.calls.append(
            {
                "system": system,
                "user": user,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "prompt_cache_key": prompt_cache_key,
                "reasoning_effort": reasoning_effort,
            }
        )
        inner = unwrap_untrusted(user)
        if response_format is not None and response_format.get("type") == "json_object":
            try:
                payload = json.loads(inner)
                slots = payload.get("slots") or {}
                return json.dumps(
                    {k: _mock_zh(str(v), self.zh) for k, v in slots.items()},
                    ensure_ascii=False,
                )
            except (json.JSONDecodeError, AttributeError):
                return "{}"
        # 剥离尾挂的 placeholder_values 参考块后再回显
        body = inner.partition("\n\n" + prompts.VALUE_CONTEXT_HEADER)[0]
        lines = body.split("\n")
        n_heads = sum(1 for ln in lines if _MOCK_HEAD_RX.match(ln))
        if lines and n_heads >= _MOCK_BATCH_MIN_HEADS and _MOCK_HEAD_RX.match(lines[0]):
            return "\n".join(
                f"{m.group(1)} {_mock_translate_text(m.group(2), self.zh)}"
                if (m := _MOCK_NUM_RX.match(ln))
                else _mock_translate_text(ln, self.zh)
                for ln in lines
            )
        return _mock_translate_text(body, self.zh)
