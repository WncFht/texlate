r"""TeX-side validation rules: placeholders, structure, control sequences, and unsafe literals."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from typing import Final

from texlate.core.texscan import (
    cs_events_spans,
    mask_comments,
    mask_tex_and_math,
    match_brace,
)
from texlate.llm.protocol.placeholders import ANY_PH_RX, match_placeholders
from texlate.llm.validate.base import Issue, Severity, _Ctx, _lex
from texlate.llm.validate.tables import (
    DANGEROUS_CS,
    FRAGILE_BS,
    FRAGILE_CHARS,
    MATH_CS,
    PH_ANY_LIKE_RX,
    STRUCT_CMDS,
)

#: 结构占位符：必须保持行首锚定（`\bibitem` 脱位 mid-paragraph → 编译损伤）。
STRUCTURAL_PH_RX: Final = re.compile(r"\[\[BIBITEM_\d+\]\]")
#: 注释占位符（``%`` 展开吞到 EOL）。
COMMENT_PH_RX: Final = re.compile(r"\[\[COMMENT_\d+\]\]")
_COMMENT_LINE_RX: Final = re.compile(r"[ \t]*(?:\[\[COMMENT_\d+\]\][ \t]*)+")
_COMMENT_TAIL_RX: Final = re.compile(r"(?:[ \t]*\[\[COMMENT_\d+\]\])*[ \t]*")


def _line_of(s: str, start: int, end: int) -> str:
    lo = s.rfind("\n", 0, start) + 1
    hi = s.find("\n", end)
    line = s[lo:] if hi < 0 else s[lo:hi]
    return line.removesuffix("\r")


def _line_tail(s: str, end: int) -> str:
    hi = s.find("\n", end)
    tail = s[end:] if hi < 0 else s[end:hi]
    return tail.removesuffix("\r")


def _check_ph_anchor(snc: str, znc: str, issues: list[Issue]) -> None:
    """行锚定占位符脱位 → error（BIBITEM 行首 + COMMENT 整行/行尾两类）。"""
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
    """注释区（``%``→行尾）内正规形占位符计数。"""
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


KEY_CMD_RX: Final = re.compile(
    r"\\[a-zA-Z@]*[Cc]ites\*?"
    r"(?:\s*\[[^\]\n]*\])*"
    r"\s*((?:\{[^{}]*\})+)"
    r"|\\(?:[a-zA-Z@]*[Cc]ite[a-zA-Z]*|[a-zA-Z@]*ref|[a-zA-Z@]*label|bibitem"
    r"|addbibresource|addglobalbib|addsectionbib|[a-zA-Z@]*bibliography(?:style)?)\*?"
    r"(?:\s*\[[^\]\n]*\])*"
    r"\s*\{([^{}]*)\}"
    r"|\\[a-zA-Z@]*refrange\*?"
    r"(?:\s*\[[^\]\n]*\])*"
    r"\s*\{([^{}]*)\}(?:\{([^{}]*)\})?"
)
_BRACE_SEQ_RX: Final = re.compile(r"\{([^{}]*)\}")
ENV_RX: Final = re.compile(r"\\(begin|end)\s*\{([^{}]*)\}")
_ENV_CHECK_TAIL_LIMIT: Final = 50


def _brace_profile_toks(
    toks: list[tuple[str, str, int]],
) -> tuple[int, int, int, int, int]:
    depth = opens = closes = minpref = 0
    first_neg = -1
    for kind, ch, pos in toks:
        if kind != "ch":
            continue
        if ch == "{":
            depth += 1
            opens += 1
        elif ch == "}":
            depth -= 1
            closes += 1
            minpref = min(minpref, depth)
            if depth < 0 and first_neg < 0:
                first_neg = pos
    return opens, closes, depth, minpref, first_neg


def _brace_profile(s: str) -> tuple[int, int, int, int, int]:
    """``(open 数，close 数，净深度，最小前缀深度，首个负深度 pos)`` 字符串入口。"""
    return _brace_profile_toks(_lex(s))


def _check_brace(ctx: _Ctx) -> None:
    """``{}`` 平衡：zh 最小前缀深度 < src 最小前缀深度，或净余额不同 → error。"""
    issues = ctx.issues
    so, sc, sd, smin, _ = _brace_profile_toks(ctx.lex_src)
    zo, zc, zd, zmin, zneg = _brace_profile_toks(ctx.lex_zh)
    if zmin < smin:
        issues.append(
            Issue(
                "brace",
                Severity.ERROR,
                f"'}}' 透支: pos {zneg} 处深度 {zmin} < 原文最小深度 {smin}",
                zneg,
            )
        )
    if zd != sd:
        issues.append(
            Issue(
                "brace",
                Severity.ERROR,
                f"brace 净余额不同: src {sd:+d} vs zh {zd:+d} "
                f"(src open={so} close={sc}, zh open={zo} close={zc})",
            )
        )
    elif (zo, zc) != (so, sc):
        issues.append(
            Issue(
                "brace",
                Severity.WARN,
                f"brace 计数不同但净额一致: src open={so} close={sc} vs "
                f"zh open={zo} close={zc}",
            )
        )


def _env_tokens(snc: str) -> list[tuple[str, str, int]]:
    return [(m.group(1), m.group(2).strip(), m.start()) for m in ENV_RX.finditer(snc)]


def _env_signature_masked(
    snc: str,
) -> tuple[int, int, Counter[str], Counter[str], Counter[str]]:
    stack: list[tuple[str, int]] = []
    n_orphan_end = n_mismatch = 0
    toks = _env_tokens(snc)
    for kind, name, pos in toks:
        if kind == "begin":
            stack.append((name, pos))
        elif not stack:
            n_orphan_end += 1
        else:
            if stack[-1][0] != name:
                n_mismatch += 1
            stack.pop()
    begins = Counter(n for k, n, _ in toks if k == "begin")
    ends = Counter(n for k, n, _ in toks if k == "end")
    return n_orphan_end, n_mismatch, Counter(n for n, _ in stack), begins, ends


def _env_signature(
    s: str,
) -> tuple[int, int, Counter[str], Counter[str], Counter[str]]:
    """``(多余 end 数，不匹配数，未闭合 begin 名，begin 名，end 名)`` 字符串入口。"""
    return _env_signature_masked(mask_comments(s))


def _check_env(ctx: _Ctx) -> None:
    r"""``\begin{X}``/``\end{X}`` 栈配对 + 环境名 multiset 标记差分。"""
    issues = ctx.issues
    s_orph, s_mis, s_left, s_beg, s_end = _env_signature_masked(ctx.masked_src)
    z_orph, z_mis, z_left, z_beg, z_end = _env_signature_masked(ctx.masked_zh)
    if z_orph > s_orph:
        issues.append(
            Issue(
                "env",
                Severity.ERROR,
                f"多余 \\end{{}}: zh {z_orph} 处 > src {s_orph} 处",
            )
        )
    if z_mis > s_mis:
        issues.append(
            Issue(
                "env",
                Severity.ERROR,
                f"\\end{{}} 名称不匹配: zh {z_mis} 处 > src {s_mis} 处",
            )
        )
    issues.extend(
        Issue("env", Severity.ERROR, f"\\begin{{{name}}} 未闭合 ×{cnt}")
        for name, cnt in (z_left - s_left).items()
    )
    issues.extend(
        Issue("env", Severity.ERROR, f"译文新增环境 \\begin{{{name}}} ×{cnt}")
        for name, cnt in (z_beg - s_beg).items()
    )
    issues.extend(
        Issue("env", Severity.ERROR, f"环境 \\begin{{{name}}} 未保留 ×{cnt}")
        for name, cnt in (s_beg - z_beg).items()
    )
    issues.extend(
        Issue("env", Severity.WARN, f"\\end{{{name}}} 比原文多 ×{cnt}")
        for name, cnt in [
            (nme, c)
            for nme, c in (z_end - s_end).items()
            if z_beg.get(nme, 0) <= s_beg.get(nme, 0)
        ][:_ENV_CHECK_TAIL_LIMIT]
    )


def _key_multiset_masked(snc: str) -> Counter[str]:
    c: Counter[str] = Counter()
    for m in KEY_CMD_RX.finditer(snc):
        for gi in (1, 2, 3, 4):
            grp = m.group(gi)
            if grp is None:
                continue
            for piece in _BRACE_SEQ_RX.findall(grp) or [grp]:
                for raw in piece.split(","):
                    key = raw.strip()
                    if key:
                        c[key] += 1
    return c


def _key_multiset(s: str) -> Counter[str]:
    """cite/ref/label/bib key 多重集字符串入口。"""
    return _key_multiset_masked(mask_comments(s))


def _check_key(ctx: _Ctx) -> None:
    """cite/ref/label/bib key multiset：src−zh=error，zh−src=warn。"""
    issues = ctx.issues
    sk = _key_multiset_masked(ctx.masked_src)
    zk = _key_multiset_masked(ctx.masked_zh)
    for k, n in sorted((sk - zk).items()):
        issues.append(
            Issue("key", Severity.ERROR, f"引用/标签 key 丢失: '{k}' ×{n}", expected=k)
        )
    for k, n in sorted((zk - sk).items()):
        issues.append(
            Issue(
                "key", Severity.WARN, f"译文新增 key: '{k}' ×{n} (幻觉引用?)", found=k
            )
        )


def _math_profile_toks(
    toks: list[tuple[str, str, int]],
) -> tuple[int, int, int, int, int]:
    d = lp = rp = lb = rb = 0
    for kind, text, _ in toks:
        if kind == "ch":
            if text == "$":
                d += 1
        elif kind == "bs":
            if text == "\\(":
                lp += 1
            elif text == "\\)":
                rp += 1
            elif text == "\\[":
                lb += 1
            elif text == "\\]":
                rb += 1
    return d, lp, rp, lb, rb


def _math_profile(s: str) -> tuple[int, int, int, int, int]:
    r"""``($数, \(数, \)数, \[数, \]数)`` 字符串入口。"""
    return _math_profile_toks(_lex(s))


def _check_math(ctx: _Ctx) -> None:
    r"""``$`` ``\(\)`` ``\[\]`` 计数一致性（未转义，注释豁免）。"""
    issues = ctx.issues
    sd, slp, srp, slb, srb = _math_profile_toks(ctx.lex_src)
    zd, zlp, zrp, zlb, zrb = _math_profile_toks(ctx.lex_zh)
    if zd != sd:
        issues.append(
            Issue("math", Severity.ERROR, f"'$' 计数不同: src {sd} vs zh {zd}")
        )
    elif zd % 2:
        issues.append(
            Issue(
                "math", Severity.WARN, f"'$' 奇数个 ({zd})，行内数学未闭合 (继承自原文)"
            )
        )
    if (zlp, zrp) != (slp, srp):
        issues.append(
            Issue(
                "math",
                Severity.ERROR,
                f"\\( \\) 计数不同: src ({slp},{srp}) vs zh ({zlp},{zrp})",
            )
        )
    if (zlb, zrb) != (slb, srb):
        issues.append(
            Issue(
                "math",
                Severity.ERROR,
                f"\\[ \\] 计数不同: src ({slb},{srb}) vs zh ({zlb},{zrb})",
            )
        )


_NONASCII_RX: Final = re.compile(r"[^\x00-\x7f]")
_PH_IN_CS_RX: Final = re.compile(r"\\[a-zA-Z@]+\[\[[^\[\]\n]{1,48}?\]\][a-zA-Z@]")
_MIN_FUSED_PREFIX: Final = 3


def ph_in_cs_net(src: str, zh: str) -> Counter[str]:
    r"""``\cs名[[..]]字母`` 双侧夹持标记净差（zh 侧多出，Counter 多重集）。"""
    return Counter(_PH_IN_CS_RX.findall(mask_comments(zh))) - Counter(
        _PH_IN_CS_RX.findall(mask_comments(src))
    )


def _cs_out_of_math(
    evs: list[tuple[str, int]], spans: list[tuple[int, int]]
) -> Counter[str]:
    starts = [a for a, _ in spans]
    return Counter(
        n
        for n, p in evs
        if not ((i := bisect_right(starts, p) - 1) >= 0 and p < spans[i][1])
    )


def bare_cs_net(src: str, zh: str) -> Counter[str]:
    r"""译文侧裸 cs 注入净差（数学域外数学 cs + 粘合 cs，Counter 多重集）。"""
    snc, znc = mask_comments(src), mask_comments(zh)
    s_ev, s_sp = cs_events_spans(snc)
    z_ev, z_sp = cs_events_spans(znc)
    sn = Counter(n for n, _ in s_ev)
    zn = Counter(n for n, _ in z_ev)
    new = zn - sn
    if not new:
        return Counter()
    out: Counter[str] = Counter()
    for nme, n in (_cs_out_of_math(z_ev, z_sp) - _cs_out_of_math(s_ev, s_sp)).items():
        if nme in MATH_CS:
            out[nme] = n
    for nme, n in new.items():
        if nme in MATH_CS or nme in out:
            continue
        pre = max(
            (s for s in sn if len(s) >= _MIN_FUSED_PREFIX and nme.startswith(s)),
            key=len,
            default=None,
        )
        if pre is not None and any(c.isupper() for c in nme[len(pre) :]):
            out[nme] = n
    return out


def dangerous_cs_net(src: str, zh: str) -> Counter[str]:
    r"""译文侧危险 cs 注入净差（Counter 多重集，数学域不豁免）。"""
    s_ev, _ = cs_events_spans(mask_comments(src))
    z_ev, _ = cs_events_spans(mask_comments(zh))
    diff = Counter(n for n, _ in z_ev) - Counter(n for n, _ in s_ev)
    return Counter({n: c for n, c in diff.items() if n in DANGEROUS_CS})


def _cs_names_toks(
    toks: list[tuple[str, str, int]],
) -> tuple[Counter[str], Counter[str]]:
    cs: Counter[str] = Counter()
    frag: Counter[str] = Counter()
    for kind, text, _ in toks:
        if kind == "cs":
            cs[text] += 1
        elif kind == "bs":
            tok = "\\ " if text[1:].isspace() else text
            if tok in FRAGILE_BS:
                frag[tok] += 1
        elif kind == "ch" and text in FRAGILE_CHARS:
            frag[text] += 1
    return cs, frag


def _cs_names(s: str) -> tuple[Counter[str], Counter[str]]:
    """``(cs 名 Counter, 脆弱间距 token Counter)`` 字符串入口。"""
    return _cs_names_toks(_lex(s))


def _macro_new_issues(sn: Counter[str], zn: Counter[str], issues: list[Issue]) -> None:
    new = zn - sn
    for nme in sorted(new):
        if _NONASCII_RX.search(nme):
            issues.append(
                Issue(
                    "macro",
                    Severity.ERROR,
                    f"译文出现含非 ASCII 的控制序列 \\{nme} ×{new[nme]} "
                    f"(疑似 \\ + 中文熔合，未定义 cs 编译炸弹)",
                )
            )
        elif nme in STRUCT_CMDS:
            issues.append(
                Issue(
                    "macro",
                    Severity.ERROR,
                    f"译文新增结构命令 \\{nme} ×{new[nme]} (幻觉结构)",
                )
            )
        else:
            issues.append(
                Issue(
                    "macro",
                    Severity.ERROR,
                    f"译文新增控制序列 \\{nme} ×{new[nme]} "
                    f"(新控制词可携 prompt-injection 直进 .tex，拒收)",
                )
            )


def _check_macro(ctx: _Ctx) -> None:
    """控制序列双向 diff（``~`` 放宽至 warn，其余脆弱间距保持 error）。"""
    issues = ctx.issues
    sn, sf = _cs_names_toks(ctx.lex_src)
    zn, zf = _cs_names_toks(ctx.lex_zh)
    _macro_new_issues(sn, zn, issues)
    for tok in sorted(FRAGILE_BS | FRAGILE_CHARS):
        dropped = sf.get(tok, 0) - zf.get(tok, 0)
        if dropped > 0:
            sev = Severity.WARN if tok in FRAGILE_CHARS else Severity.ERROR
            issues.append(
                Issue(
                    "macro",
                    sev,
                    f"脆弱间距命令 {tok!r} 丢失: src {sf[tok]} 处 → zh {zf.get(tok, 0)} 处 "
                    f"(cs_dropped，\\ +中文熔合/间距丢失高发)",
                )
            )
    issues.extend(
        Issue(
            "macro",
            Severity.WARN,
            f"控制序列 \\{nme} 未保留: src ×{sn[nme]} → zh ×{zn.get(nme, 0)}",
        )
        for nme in sorted(sn - zn)
        if nme not in STRUCT_CMDS
    )


def _check_item_glue(ctx: _Ctx) -> None:
    r"""``\item``+含大写 ASCII 字母粘合标记（``\itemFSU`` 类）。"""

    def glued(toks: list[tuple[str, str, int]]) -> Counter[str]:
        return Counter(
            t
            for k, t, _ in toks
            if k == "cs"
            and t != "item"
            and t.startswith("item")
            and any(c.isupper() for c in t[4:])
        )

    extra = glued(ctx.lex_zh) - glued(ctx.lex_src)
    if extra:
        toks = ", ".join(f"\\{t} ×{n}" for t, n in sorted(extra.items()))
        ctx.issues.append(
            Issue(
                "item_glue",
                Severity.WARN,
                f"\\item 与后随文本粘合成非法控制序列 ×{sum(extra.values())}: "
                f"{toks}（未定义 cs 编译炸弹，应拆回 \\item + 空格）",
                found=toks,
            )
        )


def _check_ph_in_cs(ctx: _Ctx) -> None:
    r"""``\cs名[..[[PH]]..]字母`` 双侧夹持标记。"""
    extra = ph_in_cs_net(ctx.src, ctx.zh)
    if extra:
        toks = ", ".join(f"{t} ×{n}" for t, n in sorted(extra.items()))
        ctx.issues.append(
            Issue(
                "ph_in_cs",
                Severity.ERROR,
                f"占位符嵌进控制序列名 ×{sum(extra.values())}: "
                f"{toks}（splice 后断 cs 成未定义命令，载荷不可复原——"
                f"应整体重译或回退原文）",
                found=toks,
            )
        )


def _check_bare_cs(ctx: _Ctx) -> None:
    """译文裸 cs 注入：数学域外数学 cs 与粘合 cs 分层报错。"""
    net = bare_cs_net(ctx.src, ctx.zh)
    if not net:
        return
    issues = ctx.issues
    bombs = {nme: n for nme, n in net.items() if nme in MATH_CS}
    if bombs:
        toks = ", ".join(f"\\{nme} ×{n}" for nme, n in sorted(bombs.items()))
        issues.append(
            Issue(
                "bare_cs",
                Severity.ERROR,
                f"译文注入数学控制序列 ×{sum(bombs.values())}: {toks}"
                f"（文本域 Missing $ 编译炸弹——应为普通文字或 $…$ 包裹）",
                found=toks,
            )
        )
    fused = {nme: n for nme, n in net.items() if nme not in MATH_CS}
    if fused:
        sn = {t for k, t, _ in ctx.lex_src if k == "cs"}
        parts = []
        for nme, n in sorted(fused.items()):
            pre = max((s for s in sn if nme.startswith(s)), key=len, default=None)
            parts.append(
                f"\\{nme}（\\{pre}+{nme[len(pre) :]} 粘合）×{n}"
                if pre is not None
                else f"\\{nme} ×{n}"
            )
        issues.append(
            Issue(
                "bare_cs",
                Severity.ERROR,
                f"译文出现粘合控制序列 ×{sum(fused.values())}: "
                f"{', '.join(parts)}"
                f"（未定义 cs 编译炸弹——应拆回 \\前缀 + 空格）",
                found=", ".join(parts),
            )
        )


def _check_dangerous_cs(ctx: _Ctx) -> None:
    """译文新增危险控制序列净差。"""
    net = dangerous_cs_net(ctx.src, ctx.zh)
    if net:
        toks = ", ".join(f"\\{nme} ×{n}" for nme, n in sorted(net.items()))
        ctx.issues.append(
            Issue(
                "dangerous_cs",
                Severity.ERROR,
                f"译文注入危险控制序列 ×{sum(net.values())}: {toks}"
                f"（IO/定义覆写/catcode/装包逃逸族——应整体重译或回退原文）",
                found=toks,
            )
        )


_URL = re.compile(
    r"(?:https?://|ftp://|www\.)(?:[a-z0-9_~:/?#@!$&'()*+,;=.%-]|\\[_%&#])+",
    re.IGNORECASE | re.ASCII,
)
_SPECIAL_CHARS: Final = ("_", "^", "&", "#")
_TEXT_TOKEN = re.compile(
    r"(\\(?:ensuremath|detokenize|url|nolinkurl|path|href)\s*\{)|\\[\s\S]|([_^&#])"
)


def _urls(text: str) -> Counter[str]:
    return Counter(m[0].rstrip(".,:;!?)'") for m in _URL.finditer(mask_comments(text)))


def _bare_specials(text: str) -> Counter[str]:
    text = ANY_PH_RX.sub(" ", text)
    if not any(ch in text for ch in _SPECIAL_CHARS):
        return Counter()
    masked = mask_tex_and_math(text)
    counts: Counter[str] = Counter()
    end = 0
    for m in _TEXT_TOKEN.finditer(masked):
        if m.start() < end:
            continue
        if m[2]:
            counts[m[2]] += 1
        elif m[1]:
            end = match_brace(masked, m.end() - 1) or m.end()
    return counts


def unsafe_literal(src: str, zh: str) -> str:
    """拒绝译文新引入的网址和文本域未转义特殊字符（``_ ^ & #``）。"""
    if _URL.search(zh) and _urls(zh) - _urls(src):
        return "译文新增网址，请删除原文没有的链接并原样保留占位符。"
    if any(ch in zh for ch in _SPECIAL_CHARS) and (
        added := _bare_specials(zh) - _bare_specials(src)
    ):
        if set(added) == {"_"}:
            return r"译文新增文本域裸下划线，请保留原文的转义写法 \_。"
        chars = " ".join(sorted(added))
        escaped = " ".join(f"\\{ch}" for ch in sorted(added))
        return f"译文新增文本域未转义特殊字符（{chars}），请改为转义写法（{escaped}）。"
    return ""


def _check_unsafe_literal(ctx: _Ctx) -> None:
    if reason := unsafe_literal(ctx.src, ctx.zh):
        ctx.issues.append(Issue("unsafe_literal", Severity.ERROR, reason))


__all__ = [
    "COMMENT_PH_RX",
    "ENV_RX",
    "KEY_CMD_RX",
    "STRUCTURAL_PH_RX",
    "_brace_profile",
    "_check_bare_cs",
    "_check_brace",
    "_check_dangerous_cs",
    "_check_env",
    "_check_item_glue",
    "_check_key",
    "_check_macro",
    "_check_math",
    "_check_ph_in_cs",
    "_check_placeholder",
    "_check_unsafe_literal",
    "_cs_names",
    "_env_signature",
    "_key_multiset",
    "_math_profile",
    "bare_cs_net",
    "dangerous_cs_net",
    "ph_in_cs_net",
    "unsafe_literal",
]
