"""``xlat.validate.ph`` — 占位符一致性校验规则。

复用 ``xlat.placeholders.match_placeholders`` 单源匹配引擎（``fold_core=True`` +
``PH_ANY_LIKE_RX``），叠加 E22 序守恒 warn、``_check_ph_anchor`` 行锚定双类
（BIBITEM 行首 + COMMENT 整行/行尾）与 ``_ph_in_comments`` 注释区专项。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING, Final

from texlate.xlat.placeholders import match_placeholders
from texlate.xlat.validate._nets import PH_ANY_LIKE_RX
from texlate.xlat.validate.report import Issue, Severity

if TYPE_CHECKING:
    from texlate.xlat.validate.lex import _Ctx

#: 结构占位符：必须保持行首锚定（`\bibitem` 脱位 mid-paragraph → 编译损伤）。
STRUCTURAL_PH_RX: Final = re.compile(r"\[\[BIBITEM_\d+\]\]")

#: 注释占位符（``%`` 展开吞到 EOL）。src 独占整行的 ``[[COMMENT_n]]`` 在 zh
#: 所在行必须整行只剩注释占位符——同行非注释邻居，前缀是 splice 残留垃圾、
#: 后缀是被注释吃掉的死字节（repro-2410b §4c）；src 行中的（ph 恒行尾，
#: 注释天然吃到换行）zh 尾段同样只许注释占位符。
COMMENT_PH_RX: Final = re.compile(r"\[\[COMMENT_\d+\]\]")
_COMMENT_LINE_RX: Final = re.compile(r"[ \t]*(?:\[\[COMMENT_\d+\]\][ \t]*)+")
_COMMENT_TAIL_RX: Final = re.compile(r"(?:[ \t]*\[\[COMMENT_\d+\]\])*[ \t]*")


def _line_of(s: str, start: int, end: int) -> str:
    r"""``s`` 中含 ``[start, end)`` 的整行（``\n`` 界，剥尾部 ``\r``）。"""
    lo = s.rfind("\n", 0, start) + 1
    hi = s.find("\n", end)
    line = s[lo:] if hi < 0 else s[lo:hi]
    return line.removesuffix("\r")


def _line_tail(s: str, end: int) -> str:
    r"""``s`` 中 ``end`` 处到行尾的残段（``\n`` 界，剥尾部 ``\r``）。"""
    hi = s.find("\n", end)
    tail = s[end:] if hi < 0 else s[end:hi]
    return tail.removesuffix("\r")


def _check_ph_anchor(snc: str, znc: str, issues: list[Issue]) -> None:
    r"""行锚定占位符脱位 → error（BIBITEM 行首 + COMMENT 整行/行尾两类）。

    BIBITEM 类（E22 硬判据余量）：src 行首锚定的 token 在 zh 带行内前缀
    → ``\\bibitem`` 落进段中编译损伤。
    COMMENT 类（repro-2410b §4c）：``%`` 展开吞到 EOL——src 独占整行的
    ``[[COMMENT_n]]`` 在 zh 同行不得混入非注释内容（前缀是 splice 残留
    垃圾注入注释槽位，后缀是被注释吃掉的死字节）；src 行中的 ph 恒处
    行尾（注释天然吃到换行），zh 尾段混入非注释内容同款报错。
    """
    anchored = {
        m.group(0)
        for m in STRUCTURAL_PH_RX.finditer(snc)
        if not snc[snc.rfind("\n", 0, m.start()) + 1 : m.start()].strip()
    }
    issues.extend(
        Issue(
            "placeholder",
            Severity.ERROR,
            f"结构占位符 {m.group(0)} 脱离行首位置（src 行首锚定，"
            f"脱位会让 \\bibitem 落进段中）",
            m.start(),
            expected=m.group(0),
            found=m.group(0),
        )
        for m in STRUCTURAL_PH_RX.finditer(znc)
        if m.group(0) in anchored
        and znc[znc.rfind("\n", 0, m.start()) + 1 : m.start()].strip()
    )

    cmt_anchored = {
        m.group(0)
        for m in COMMENT_PH_RX.finditer(snc)
        if _COMMENT_LINE_RX.fullmatch(_line_of(snc, m.start(), m.end()))
    }
    for m in COMMENT_PH_RX.finditer(znc):
        if m.group(0) in cmt_anchored:
            seg = _line_of(znc, m.start(), m.end())
            clean = _COMMENT_LINE_RX.fullmatch(seg)
        else:
            seg = _line_tail(znc, m.end())
            clean = _COMMENT_TAIL_RX.fullmatch(seg)
        if clean:
            continue
        issues.append(
            Issue(
                "placeholder",
                Severity.ERROR,
                f"注释占位符 {m.group(0)} 所在行混入非注释内容"
                f"（% 展开吞到行尾，同行邻居是死字节/splice 残留）"
                f": {seg.strip()!r}",
                m.start(),
                expected=m.group(0),
                found=m.group(0),
            )
        )


def _ph_in_comments(toks: list[tuple[str, str, int]]) -> Counter[str]:
    r"""注释区（``%``→行尾，``\%`` 豁免）内正规形占位符计数。

    mask 口径下注释区整体不可见，必须单独点算——zh 注释里臆造的占位符
    splice 后字面残留（sabotage 实测逃逸），src 自带注释占位符作净差豁免。
    入参为 ``_lex`` token 流（``_Ctx.lex_src``/``lex_zh`` 共享视图）。
    """
    c: Counter[str] = Counter()
    for kind, text, _ in toks:
        if kind == "cmt":
            c.update(PH_ANY_LIKE_RX.findall(text))
    return c


def _check_placeholder(ctx: _Ctx) -> None:
    """占位符 multiset diff + lev≤2 修复配对 + 序守恒软信号 + 行锚定（BIBITEM/COMMENT）。"""
    issues = ctx.issues
    snc, znc = ctx.masked_src, ctx.masked_zh
    extra_cmt = _ph_in_comments(ctx.lex_zh) - _ph_in_comments(ctx.lex_src)
    m = match_placeholders(
        ctx.src,
        ctx.zh,
        token_rx=PH_ANY_LIKE_RX,
        masked_src=snc,
        masked_zh=znc,
        comment_extra=extra_cmt,
        fold_core=True,
        benign_extra=frozenset(),
        benign_miss=frozenset(),
    )
    issues.extend(
        Issue("placeholder", Severity.ERROR, f"占位符缺失：{ph}", expected=ph)
        for ph in m.missing
    )
    issues.extend(
        Issue(
            "placeholder",
            Severity.ERROR,
            f"占位符疑似拼错：'{cand}' 应为 '{ph}' (lev={dist}, 可自动修复)",
            expected=ph,
            found=cand,
        )
        for cand, ph, dist in m.misspelled
    )
    issues.extend(
        Issue("placeholder", Severity.ERROR, f"多余/未识别占位符：{cand}", found=cand)
        for cand in m.extra
    )

    scnt, zcnt = Counter(m.src_seq), Counter(m.zh_seq)
    if not (scnt - zcnt) and not (zcnt - scnt) and m.src_seq != m.zh_seq:
        issues.append(
            Issue(
                "placeholder",
                Severity.WARN,
                "占位符顺序与原文不一致（合法中文换序常见，splice 不伤）",
            )
        )

    issues.extend(
        Issue(
            "placeholder",
            Severity.ERROR,
            f"注释区内臆造占位符：{tok} ×{n}（splice 后字面残留）",
            found=tok,
        )
        for tok, n in sorted(m.comment_extra.items())
    )

    _check_ph_anchor(snc, znc, issues)
