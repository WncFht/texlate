"""Prose quality and delivery-guard validation rules plus residual-English helpers."""

from __future__ import annotations

import re
from collections import Counter
from typing import Final

from texlate.core.texscan import mask_comments
from texlate.core.text import CJK_RX, TECH_CHAR_RX, technical_payload
from texlate.llm.validate.base import Issue, Severity, _Ctx, est_tokens, prose_text
from texlate.llm.validate.tables import (
    CJK_SHARE_MIN,
    ECHO_SIGS,
    RESID_EN_MIN_LATIN,
    RESID_EN_MIN_WORDS,
    RESID_EN_WORD_RX,
    TOKEN_RATIO_HI,
    TOKEN_RATIO_HI_NAMELIST,
    TOKEN_RATIO_LO,
    UNTRUSTED_TAG_RX,
    UNTRUSTED_TAGS,
)
from texlate.llm.validate.tex import COMMENT_PH_RX

# ---------------------------------------------------------------- 残英与专名 helper

_RESID_EN_MIN_EST: Final = 10
_RESID_EN_NAME_MIN_TOKENS: Final = 3
_RESID_EN_NAME_CAP_SHARE: Final = 0.70
_RESID_EN_ADDR_RX: Final = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?:https?://|www\.)[\w./?=&%#+:-]+"
)
_RESID_EN_LINKERS: Final = frozenset(
    {
        "al",
        "d",
        "da",
        "das",
        "de",
        "del",
        "den",
        "der",
        "des",
        "di",
        "dos",
        "du",
        "e",
        "el",
        "het",
        "i",
        "l",
        "la",
        "le",
        "ten",
        "ter",
        "van",
        "von",
        "y",
    }
)
_RESID_EN_ELISION_RX: Final = re.compile(r"[a-z]+'[A-Z]")
_RESID_EN_EDGE_RX: Final = re.compile(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$")


def keep_verbatim_run(run: str) -> bool:
    """Run 是否人名/专名/地址列标记（≥70% 大写词、连接词或地址 span）。"""
    wms = list(RESID_EN_WORD_RX.finditer(run))
    if len(wms) < _RESID_EN_NAME_MIN_TOKENS:
        return False
    spans = [m.span() for m in _RESID_EN_ADDR_RX.finditer(run)]
    covered = sum(
        1
        for m in wms
        if m.group(0)[:1].isupper()
        or m.group(0).lower() in _RESID_EN_LINKERS
        or _RESID_EN_ELISION_RX.match(m.group(0))
        or any(s <= m.start() < e for s, e in spans)
    )
    return covered / len(wms) >= _RESID_EN_NAME_CAP_SHARE


_RESID_EN_IDENT_RX: Final = re.compile(r"[a-z_][a-z0-9_]*,?")
_RESID_EN_IDENT_MIN_TOKENS: Final = 6
_RESID_EN_IDENT_SHARE: Final = 0.6
_RESID_EN_IDENT_COMMA_SHARE: Final = 0.5


def ident_list_run(core: str) -> bool:
    """Run 是否逗号分隔全小写标识符清单（verbatim 照抄豁免）。"""
    toks = core.split()
    if len(toks) < _RESID_EN_IDENT_MIN_TOKENS:
        return False
    ident = sum(1 for t in toks if _RESID_EN_IDENT_RX.fullmatch(t))
    comma = sum(1 for t in toks if t.endswith(","))
    return (
        ident / len(toks) >= _RESID_EN_IDENT_SHARE
        and comma / len(toks) >= _RESID_EN_IDENT_COMMA_SHARE
    )


def name_list_prose(s: str) -> bool:
    """整段 prose 是否人名/专名/地址列标记。"""
    return keep_verbatim_run(s)


_TTFAMILY_CS_RX: Final = re.compile(r"\\ttfamily(?![a-zA-Z@])")
_CODE_DECL_RX: Final = re.compile(
    r"\bfrom\s+[A-Za-z_][\w.]*\s+import\s+[A-Za-z_*]"
    r"|\bdef\s+[A-Za-z_]\w*\s*\("
    r"|\bclass\s+[A-Za-z_]\w*\s*[:(]"
    r"|\bfunction\s+[A-Za-z_$]\w*\s*\("
    r"|\b(?:const|let|var)\s+[A-Za-z_$]\w*\s*="
)
_CODE_HINT_RX: Final = re.compile(
    r"\b(?:import|return|yield|def|class|async|await|lambda|elif|except|finally)\b"
)
_CODE_MIN_HINTS: Final = 2


def _is_ttfamily_block(src_nc: str) -> bool:
    m = _TTFAMILY_CS_RX.search(src_nc)
    if m is None:
        return False
    return not prose_text(src_nc[: m.start()]).strip(" {}[]")


def _code_stmt_run(core: str) -> bool:
    if not _CODE_DECL_RX.search(core):
        return False
    if TECH_CHAR_RX.search(core) is not None:
        return True
    return len(set(_CODE_HINT_RX.findall(core))) >= _CODE_MIN_HINTS


def residual_en_net(src: str, zh: str) -> list[str]:
    """译文段内残留英文 run 检测（Tier-A 回显 / Tier-B 混血，豁免技术负载与专名）。"""
    if "[[BIB_" in src:
        return []
    src_nc = mask_comments(src)
    is_ttfamily = _is_ttfamily_block(src_nc)
    ss = prose_text(src_nc)
    sz = prose_text(mask_comments(zh))
    if not CJK_RX.search(sz):
        return []
    hits: list[str] = []
    for seg in CJK_RX.split(sz):
        run = seg.strip()
        core = _RESID_EN_EDGE_RX.sub("", run)
        if not core:
            continue
        words = RESID_EN_WORD_RX.findall(run)
        if technical_payload(core) or keep_verbatim_run(run):
            continue
        if core in ss and (is_ttfamily or ident_list_run(core) or _code_stmt_run(core)):
            continue
        if est_tokens(core) >= _RESID_EN_MIN_EST and core in ss:
            hits.append(run)
            continue
        lat = sum(1 for c in core if c.isascii() and c.isalpha())
        if (
            core not in ss
            and len(words) >= RESID_EN_MIN_WORDS
            and lat >= RESID_EN_MIN_LATIN
        ):
            hits.append(run)
    return hits


# ---------------------------------------------------------------- 散文规则

_MIN_PROSE_TOKENS: Final = 10
_MIN_LATIN_FOR_CJK_CHECK: Final = 8
_NONLING_RX: Final = re.compile(
    r"\\(?:url|href|doi|path)\{[^{}]*\}(?:\{[^{}]*\})?"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|(?:https?://|www\.)[^\s{}\[\]()<>'\"]+"
    r"|\bdoi:\s*\S+"
    r"|\b10\.\d{4,9}/[^\s{}\[\]()<>'\"]+"
)
_RESID_EN_SHOW: Final = 80


def _cjk_latin_counts(s: str) -> tuple[int, int]:
    return len(CJK_RX.findall(s)), sum(1 for c in s if c.isascii() and c.isalpha())


def _check_same_source(ctx: _Ctx) -> None:
    """整段原文回显拒收：规范化等值 src==zh 且拉丁主导 → error。"""
    if "[[BIB_" in ctx.src:
        return
    ss, sz = ctx.prose_src.lower(), ctx.prose_zh.lower()
    if ctx.est_src < _MIN_PROSE_TOKENS or ss != sz or name_list_prose(ctx.prose_src):
        return
    if not re.search(r"[a-z]", _NONLING_RX.sub("", ss)):
        return
    cjk, lat = _cjk_latin_counts(ss)
    if lat >= _MIN_LATIN_FOR_CJK_CHECK and cjk / (cjk + lat) < CJK_SHARE_MIN:
        ctx.issues.append(
            Issue(
                "same_source",
                Severity.ERROR,
                f"整段原文回显（剥占位符规范化后 src==zh，est={ctx.est_src:.0f}）",
            )
        )


def _check_length(ctx: _Ctx) -> None:
    """长度比 sanity（token 代理口径）+ 疑似未翻译（拉丁字符占比）。"""
    issues = ctx.issues
    sz = ctx.prose_zh
    ts = ctx.est_src
    if ts >= _MIN_PROSE_TOKENS:
        tz = ctx.est_zh
        r = tz / ts
        hi = (
            TOKEN_RATIO_HI_NAMELIST
            if name_list_prose(ctx.prose_src)
            else TOKEN_RATIO_HI
        )
        if not TOKEN_RATIO_LO <= r <= hi:
            issues.append(
                Issue(
                    "length",
                    Severity.ERROR,
                    f"长度比 (token 代理) {r:.2f} 超出 "
                    f"[{TOKEN_RATIO_LO},{hi}] "
                    f"(src~{ts:.0f} zh~{tz:.0f})",
                )
            )
    cjk, lat = _cjk_latin_counts(sz)
    if lat >= _MIN_LATIN_FOR_CJK_CHECK:
        share = cjk / (cjk + lat)
        if share < CJK_SHARE_MIN:
            issues.append(
                Issue(
                    "length",
                    Severity.WARN,
                    f"CJK 占比 {share:.0%} <{CJK_SHARE_MIN:.0%} "
                    f"(lat={lat} cjk={cjk}) — 疑似未翻译",
                )
            )


def _check_residual_en(ctx: _Ctx) -> None:
    """段内残英句拒收：zh 夹未翻译英文 run → error。"""
    ctx.issues.extend(
        Issue(
            "residual_en",
            Severity.ERROR,
            f"译文残留未翻译英文 run: {run[:_RESID_EN_SHOW]}"
            f"{'…' if len(run) > _RESID_EN_SHOW else ''}"
            "（行级修复原文回退/半译签名）",
            found=run,
        )
        for run in residual_en_net(ctx.src, ctx.zh)
    )


# ---------------------------------------------------------------- 交付守卫


def _tail_unterminated_comment(toks: list[tuple[str, str, int]], sm: str) -> str | None:
    if toks and toks[-1][0] == "cmt":
        return "%"
    i = sm.rfind("[[COMMENT_")
    if i < 0:
        return None
    m = COMMENT_PH_RX.match(sm, i)
    if m is not None and not sm[m.end() :].strip(" \t"):
        return m.group(0)
    return None


def _check_comment_eof(ctx: _Ctx) -> None:
    """译文尾段未终结注释 → error。"""
    tok = _tail_unterminated_comment(ctx.lex_zh, ctx.masked_zh)
    if (
        tok is None
        or _tail_unterminated_comment(ctx.lex_src, ctx.masked_src) is not None
    ):
        return
    ctx.issues.append(
        Issue(
            "comment_eof",
            Severity.ERROR,
            f"译文尾段注释未终结到行尾：{tok}"
            f"（splice 后紧随字面首行被注释吞掉——}} 类结构字节死字节化，"
            f"\\caption{{ 类参数不闭合 → runaway）",
            found=tok,
        )
    )


def _check_protocol_echo(ctx: _Ctx) -> None:
    """协议回显守卫：zh 净多出重试/校验协议字面 → error。"""
    for sig in ECHO_SIGS:
        if sig in UNTRUSTED_TAGS:
            continue
        n = ctx.zh.count(sig) - ctx.src.count(sig)
        if n > 0:
            ctx.issues.append(
                Issue(
                    "protocol_echo",
                    Severity.ERROR,
                    f"协议字面 {sig!r} 进入交付译文 ×{n}"
                    f"（corrector 反馈/重试协议被当正文回显，载荷脏）",
                    ctx.zh.find(sig),
                    found=sig,
                )
            )
    zh_tags = Counter(UNTRUSTED_TAG_RX.findall(ctx.zh))
    if zh_tags:
        src_tags = Counter(UNTRUSTED_TAG_RX.findall(ctx.src))
        for tag, cnt in zh_tags.items():
            n = cnt - src_tags[tag]
            if n > 0:
                ctx.issues.append(
                    Issue(
                        "protocol_echo",
                        Severity.ERROR,
                        f"协议字面 {tag!r} 进入交付译文 ×{n}"
                        f"（corrector 反馈/重试协议被当正文回显，载荷脏）",
                        ctx.zh.find(tag),
                        found=tag,
                    )
                )


__all__ = [
    "_check_comment_eof",
    "_check_length",
    "_check_protocol_echo",
    "_check_residual_en",
    "_check_same_source",
    "ident_list_run",
    "keep_verbatim_run",
    "name_list_prose",
    "residual_en_net",
]
