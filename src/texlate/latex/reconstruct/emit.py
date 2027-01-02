r"""``latex.reconstruct.emit``: splice 落稿检查（单次 ``TexMask`` 复用）。"""

from __future__ import annotations

import re
from collections import Counter
from typing import Final

from texlate.core.texscan import TexMask
from texlate.latex.placeholder import PH_RX
from texlate.latex.reconstruct.fix import (
    _CJK_PUNCT_BREAK_GLUE,
    POST_DMATH_LEAD_RX,
    apply_post_fixes,
    unicode_math_fix,
)
from texlate.latex.reconstruct.mark import _brace_events, strip_seq_marks

_ENV_TOKEN_COUNT_RX = re.compile(r"\\(begin|end)\s*\{([^{}\s]+)\}")
_C1_CTRL_RX = re.compile(r"[\x80-\x9f]")

_SEG_HIT_MIN_CHARS: Final = 6
_WS_TIE_RX: Final = re.compile(r"[\s~]+")


def _brace_depth(masked: str) -> int:
    d = 0
    for ev, _name in _brace_events(masked):
        d += 1 if ev == "open" else -1
    return d


def _env_delta(masked: str) -> Counter[str]:
    d: Counter[str] = Counter()
    for m in _ENV_TOKEN_COUNT_RX.finditer(masked):
        d[m.group(2)] += 1 if m.group(1) == "begin" else -1
    return d


def _strip_dmath_lead(seg: str, *, prev_is_dmath: bool) -> str:
    if (
        prev_is_dmath
        and (lm := POST_DMATH_LEAD_RX.match(seg)) is not None
        and ".." not in lm.group(2)
    ):
        return seg[lm.end() :]
    return seg


def _iter_trans_segs(t_norm: str) -> list[str]:
    segs: list[str] = []
    pos = 0
    prev_is_dmath = False
    for m in PH_RX.finditer(t_norm):
        segs.append(
            _strip_dmath_lead(t_norm[pos : m.start()], prev_is_dmath=prev_is_dmath)
        )
        prev_is_dmath = m.group(0).startswith("[[DMATH_")
        pos = m.end()
    segs.append(_strip_dmath_lead(t_norm[pos:], prev_is_dmath=prev_is_dmath))
    return segs


def _trans_dropped_issue(
    zh_tex: str, translations: dict[int, str], rel: str
) -> str | None:
    zh_plain = _WS_TIE_RX.sub(
        "", strip_seq_marks(zh_tex).replace(_CJK_PUNCT_BREAK_GLUE, "")
    )
    total = hit = 0
    for t in translations.values():
        t_norm = apply_post_fixes(unicode_math_fix(t)).replace(
            _CJK_PUNCT_BREAK_GLUE, ""
        )
        for seg in _iter_trans_segs(t_norm):
            seg_s = _WS_TIE_RX.sub("", seg)
            if len(seg_s) < _SEG_HIT_MIN_CHARS:
                continue
            total += len(seg_s)
            if seg_s in zh_plain:
                hit += len(seg_s)
    if total and hit * 10 < total * 9:
        return f"emit_trans_dropped:{rel}:{hit * 100 // total}%"
    return None


def splice_emit_issues(
    src_tex: str,
    zh_tex: str,
    translations: dict[int, str] | None,
    rel: str,
) -> list[str]:
    """检查译文 splice 产物（只报不拦），返回 ``emit_*`` 问题列表。"""
    issues: list[str] = []
    src_mask = TexMask.build(src_tex).masked
    zh_mask = TexMask.build(zh_tex).masked

    skew = _brace_depth(zh_mask) - _brace_depth(src_mask)
    if skew:
        issues.append(f"emit_brace_skew:{rel}:{skew:+d}")

    src_env = _env_delta(src_mask)
    zh_env = _env_delta(zh_mask)
    new_unpaired = sorted(
        name for name, d in zh_env.items() if d != 0 and src_env.get(name, 0) == 0
    )
    if new_unpaired:
        issues.append(f"emit_env_unpaired:{rel}:{','.join(new_unpaired[:6])}")

    if translations and (drop := _trans_dropped_issue(zh_tex, translations, rel)):
        issues.append(drop)

    if (n := zh_tex.count("\ufffd")) > 0:
        issues.append(f"emit_fffd:{rel}:{n}")
    if (n := len(_C1_CTRL_RX.findall(zh_tex))) > 0:
        issues.append(f"emit_c1_ctrl:{rel}:{n}")
    return issues
