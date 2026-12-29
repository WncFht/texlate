r"""``latex.reconstruct.emit``: splice 落稿检查。"""

from __future__ import annotations

import re
from collections import Counter
from typing import Final

from texlate.core.texscan import mask_tex
from texlate.latex.placeholder import PH_RX
from texlate.latex.reconstruct.fix import (
    _CJK_PUNCT_BREAK_GLUE,
    apply_post_fixes,
    unicode_math_fix,
)
from texlate.latex.reconstruct.mark import _brace_events, strip_seq_marks

_ENV_TOKEN_COUNT_RX = re.compile(r"\\(begin|end)\s*\{([^{}\s]+)\}")
_C1_CTRL_RX = re.compile(r"[\x80-\x9f]")

_SEG_HIT_MIN_CHARS: Final = 6
_WS_TIE_RX: Final = re.compile(r"[\s~]+")
# 排除省略号，剥除将被 post_display_math_punct_fix 删除/折入的 [[DMATH_n]] 后置标点
_POST_DMATH_PH_PUNCT_RX: Final = re.compile(
    r"(\[\[DMATH_\d+\]\])[ \t]*(?:\n[ \t]*)?(?![，。；：、,.;:]*\.\.)[，。；：、,.;:]+"
)


def splice_emit_issues(  # noqa: C901 -- four emit integrity checks
    src_tex: str,
    zh_tex: str,
    translations: dict[int, str] | None,
    rel: str,
) -> list[str]:
    """检查译文 splice 产物（只报不拦），返回 ``emit_*`` 问题列表。"""
    issues: list[str] = []

    def _brace_depth(text: str) -> int:
        d = 0
        for ev, _name in _brace_events(mask_tex(text)):
            d += 1 if ev == "open" else -1
        return d

    skew = _brace_depth(zh_tex) - _brace_depth(src_tex)
    if skew:
        issues.append(f"emit_brace_skew:{rel}:{skew:+d}")

    def _env_delta(text: str) -> Counter[str]:
        d: Counter[str] = Counter()
        for m in _ENV_TOKEN_COUNT_RX.finditer(mask_tex(text)):
            d[m.group(2)] += 1 if m.group(1) == "begin" else -1
        return d

    src_env = _env_delta(src_tex)
    zh_env = _env_delta(zh_tex)
    new_unpaired = sorted(
        name for name, d in zh_env.items() if d != 0 and src_env.get(name, 0) == 0
    )
    if new_unpaired:
        issues.append(f"emit_env_unpaired:{rel}:{','.join(new_unpaired[:6])}")

    if translations:
        zh_plain = _WS_TIE_RX.sub(
            "", strip_seq_marks(zh_tex).replace(_CJK_PUNCT_BREAK_GLUE, "")
        )
        total = hit = 0
        for t in translations.values():
            # 对称归一化后比对；未展开的 [[DMATH_n]] 无法探测公式尾字符，先剥后置标点
            t_norm = apply_post_fixes(
                _POST_DMATH_PH_PUNCT_RX.sub(r"\1", unicode_math_fix(t))
            ).replace(_CJK_PUNCT_BREAK_GLUE, "")
            for seg in PH_RX.split(t_norm):
                seg_s = _WS_TIE_RX.sub("", seg)
                if len(seg_s) < _SEG_HIT_MIN_CHARS:
                    continue
                total += len(seg_s)
                if seg_s in zh_plain:
                    hit += len(seg_s)
        if total and hit * 10 < total * 9:
            issues.append(f"emit_trans_dropped:{rel}:{hit * 100 // total}%")

    if (n := zh_tex.count("\ufffd")) > 0:
        issues.append(f"emit_fffd:{rel}:{n}")
    if (n := len(_C1_CTRL_RX.findall(zh_tex))) > 0:
        issues.append(f"emit_c1_ctrl:{rel}:{n}")
    return issues
