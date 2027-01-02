r"""未注册环境首参列型前导启发。"""

from __future__ import annotations

import re

_CS_RX = re.compile(r"\\[a-zA-Z@]+\*?|\\[^a-zA-Z]")

# 不剥 *{n} 计数组，保持 star 重复型可解卷
_COLSPEC_GROUP_RX = re.compile(r"(?<!\*)\{[^{}]*\}")
_COLSPEC_STAR_RX = re.compile(r"\*\{\d+\}\{([^{}]*)\}")
_COLSPEC_COLS = frozenset("lcrpmbXLCRJDwWs")
_COLSPEC_CHARS = _COLSPEC_COLS | frozenset("|><@!*.,:;-+= \t0123456789")


def looks_like_colspec(content: str) -> bool:
    r"""判断 ``{...}`` 是否形似表格列型前导。"""
    s = _CS_RX.sub("", content)
    while True:
        # 须先解卷 *{n}{spec}，否则外层剥组会先吞掉 spec
        s2 = _COLSPEC_STAR_RX.sub(r"\1", s)
        if s2 != s:
            s = s2
            continue
        s3 = _COLSPEC_GROUP_RX.sub("", s)
        if s3 == s:
            break
        s = s3
    s = s.strip()
    if not s or any(c not in _COLSPEC_CHARS for c in s):
        return False
    return any(c in _COLSPEC_COLS for c in s)
