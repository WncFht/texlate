"""Core verdict types, lexical scanner, and shared context view for ``texlate.llm.validate``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property

from texlate.core.texscan import mask_comments
from texlate.core.text import CJK_RX
from texlate.llm.validate.tables import CS_OR_SYM_RX, PH_ANY_LIKE_RX


class Severity(StrEnum):
    """问题严重度：error=硬判据（不过 → 重译/回退），warn=软信号（聚合参考）。"""

    ERROR = "error"
    WARN = "warn"


@dataclass(frozen=True, slots=True)
class Issue:
    """单条校验发现（``pos`` 为 zh 侧字符偏移，-1 表示无定位）。"""

    rule: str
    severity: Severity
    message: str
    pos: int = -1
    expected: str | None = None
    found: str | None = None

    def to_dict(self) -> dict[str, object]:
        """序列化为重试反馈字段可用的一级字典。"""
        d: dict[str, object] = {
            "rule": self.rule,
            "severity": self.severity.value,
            "message": self.message,
        }
        if self.pos >= 0:
            d["pos"] = self.pos
        if self.expected is not None:
            d["expected"] = self.expected
        if self.found is not None:
            d["found"] = self.found
        return d


@dataclass(slots=True)
class RulesReport:
    """一对 (src, zh) 的 rules 校验结果。"""

    src_len: int
    zh_len: int
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """无 error 级发现即过（warn 不阻塞）。"""
        return not any(i.severity is Severity.ERROR for i in self.issues)

    @property
    def n_error(self) -> int:
        """硬判据（error 级）条数。"""
        return sum(1 for i in self.issues if i.severity is Severity.ERROR)

    @property
    def n_warn(self) -> int:
        """软信号（warn 级）条数。"""
        return sum(1 for i in self.issues if i.severity is Severity.WARN)

    def by_rule(self) -> dict[str, list[Issue]]:
        """按规则名分组。"""
        d: dict[str, list[Issue]] = {}
        for i in self.issues:
            d.setdefault(i.rule, []).append(i)
        return d

    def to_dict(self) -> dict[str, object]:
        """序列化（state.jsonl / errors_report 可落盘）。"""
        return {
            "ok": self.ok,
            "src_len": self.src_len,
            "zh_len": self.zh_len,
            "n_error": self.n_error,
            "n_warn": self.n_warn,
            "issues": [i.to_dict() for i in self.issues],
        }

    def feedback(self) -> str:
        """给带错重翻的紧凑错误描述。"""
        return "\n".join(i.message for i in self.issues if i.severity is Severity.ERROR)

    def __str__(self) -> str:
        """PASS/FAIL 头 + 逐条 ``[级别] 规则：描述``。"""
        head = (
            f"{'PASS' if self.ok else 'FAIL'} (err={self.n_error} warn={self.n_warn})"
        )
        if not self.issues:
            return head
        lines = [
            f"  [{i.severity.value:5s}] {i.rule}: {i.message}" for i in self.issues
        ]
        return head + "\n" + "\n".join(lines)


_NL_RX = re.compile(r"[\r\n]")


def _lex(s: str) -> list[tuple[str, str, int]]:
    r"""逐字符扫出 ``(kind, text, pos)`` 三元组（``cs`` / ``bs`` / ``cmt`` / ``ch``）。"""
    out: list[tuple[str, str, int]] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "%":
            nl = _NL_RX.search(s, i)
            j = n if nl is None else nl.start()
            out.append(("cmt", s[i:j], i))
            i = j
            continue
        if c == "\\":
            j = i + 1
            if j < n and s[j].isalpha():
                k = j
                while k < n and (s[k].isalpha() or s[k] == "@"):
                    k += 1
                out.append(("cs", s[j:k], i))
                i = k
                continue
            j2 = min(i + 2, n)
            out.append(("bs", s[i:j2], i))
            i = j2
            continue
        out.append(("ch", c, i))
        i += 1
    return out


def prose_text(s: str) -> str:
    """剥占位符 + 控制序列 + 空白折叠后的散文本体。"""
    t = PH_ANY_LIKE_RX.sub(" ", s)
    t = CS_OR_SYM_RX.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def est_tokens(s: str) -> float:
    """Token 代理估计：CJK 1 字≈1 token，其余可见字符≈4/token。"""
    cjk = len(CJK_RX.findall(s))
    nonws = sum(1 for c in s if not c.isspace())
    return cjk + (nonws - cjk) / 4


class _Ctx:
    """``(src, zh)`` 校验对的共享预处理视图缓存（每视图每对惰性派生一次）。"""

    def __init__(self, src: str, zh: str, issues: list[Issue]) -> None:
        self.src = src
        self.zh = zh
        self.issues = issues

    @cached_property
    def lex_src(self) -> list[tuple[str, str, int]]:
        return _lex(self.src)

    @cached_property
    def lex_zh(self) -> list[tuple[str, str, int]]:
        return _lex(self.zh)

    @cached_property
    def masked_src(self) -> str:
        return mask_comments(self.src)

    @cached_property
    def masked_zh(self) -> str:
        return mask_comments(self.zh)

    @cached_property
    def prose_src(self) -> str:
        return prose_text(self.src)

    @cached_property
    def prose_zh(self) -> str:
        return prose_text(self.zh)

    @cached_property
    def est_src(self) -> float:
        return est_tokens(self.prose_src)

    @cached_property
    def est_zh(self) -> float:
        return est_tokens(self.prose_zh)


__all__ = [
    "Issue",
    "RulesReport",
    "Severity",
    "_Ctx",
    "_lex",
    "est_tokens",
    "prose_text",
]
