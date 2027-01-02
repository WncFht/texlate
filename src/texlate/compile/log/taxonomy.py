r"""编译错误分类器与归因桶。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal

from texlate.compile.log.taxonomy_rules import (
    TAXONOMY_HEAD,
    TAXONOMY_TAIL,
    WARN_CATEGORIES,
    WARN_TAXONOMY_PRIORITY,
    TaxonomyRule,
)
from texlate.compile.log.texlog import (
    L_NUM_ROW_SRC,
    ParsedLog,
    WarningKind,
    is_runaway_output,
)
from texlate.compile.project.filemap import FILEMAP_OVERRIDES

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "DIRTY_FIRST_CATEGORIES",
    "FILEMAP_OVERRIDES",
    "TAXONOMY_HEAD",
    "TAXONOMY_TAIL",
    "WARN_CATEGORIES",
    "WARN_TAXONOMY_PRIORITY",
    "TaxonomyRule",
    "classify_head",
    "classify_logfix_bucket",
    "classify_parsed_log",
    "classify_stderr_tail",
    "err_candidates",
    "is_runaway_output",
]

#: 首错即判脏（``judge.py`` 与 ``fixloop.py`` 共享唯一事实源）。
DIRTY_FIRST_CATEGORIES: Final[frozenset[str]] = frozenset(
    {
        "emergency",
        "early_eof",
        "fatal",
        "missing_file",
        "missing_tfm",
        "missing_pfb",
        "missing_graphic",
        "fontspec_missing",
        "undefined_cs",
        "ps_image",
        "latex209",
        "driver_fatal",
        "pkg_engine",
        "invalid_char",
        "aux_scan_eof",
        "runaway_scan",
        "option_clash",
        "minted_froz",
        "babel_opt",
        "timeout",
    }
)


# ================================================================ payload_scan 提取器
_LN_ROW_RE: Final = re.compile(r"(?m)^" + L_NUM_ROW_SRC + r"[^\n]*")
_CS_NAME_RE: Final = re.compile(r"\\([a-zA-Z@]+)")
_CTX_HEAD_RE: Final = re.compile(r"^[ \t]*<[a-zA-Z ]+>")

_CAP_BRACKET_RX: Final = re.compile(
    r"TeX capacity exceeded[^\[\]]{0,40}?\[\s*([a-zA-Z][a-zA-Z ]{0,40}?)\s*=\s*\d+\s*\]"
)
_CAP_BRACKET_TAG: Final[dict[str, str]] = {
    "input stack size": "input_stack",
    "main memory size": "main_memory",
    "save size": "save_size",
    "pool size": "pool_size",
    "parameter stack size": "parameter_stack",
    "semantic nest size": "semantic_nest",
    "buffer size": "buffer_size",
    "hash size": "hash_size",
    "hash extra": "hash_extra",
    "text input levels": "text_input_levels",
    "grouping levels": "grouping_levels",
    "pattern memory": "pattern_memory",
    "pattern memory ops": "pattern_memory_ops",
    "number of strings": "strings",
    "string vacancies": "string_vacancies",
    "exception dictionary": "exception_dict",
    "font info": "font_info",
    "font mem size": "font_mem",
    "pdf memory size": "pdf_mem",
}
_CAP_CS_RX: Final = re.compile(r"\\([a-zA-Z@_:]{1,64}|[^\s\\{}])")
_CAP_MACRO_RX: Final = re.compile(r"^\\([a-zA-Z@_:]{1,64}|[^\s\\{}])")
_CAP_HEAD_RX: Final = re.compile(r"^<[a-zA-Z ]+>")
_CAP_LN_ROW_RX: Final = re.compile(r"^l\.\d+")
_CAP_UPSTREAM_RECURSION_CS: Final[frozenset[str]] = frozenset(
    {
        "@nomath",
        "q_recursion_tail",
        "__quark_if_recursion_tail:w",
        "__quark_if_recursion_tail_break:nN",
        "__quark_if_recursion_tail_stop:n",
        "__quark_if_recursion_tail_stop_do:nn",
    }
)

_UNDEF_MARK: Final = "Undefined control sequence"
_UNDEF_ANY_CS_RX: Final = re.compile(r"\\([a-zA-Z@]+|[^\s\\{}])")
_UNDEF_KERNEL_CS: Final[frozenset[str]] = frozenset(
    {
        "GenericError",
        "PackageError",
        "ClassError",
        "latexerr",
        "latex@error",
        "errmessage",
        "errhelp",
        "err@",
        "MessageBreak",
        "@err@",
        "@empty",
        "@ehc",
        "@ehd",
    }
)


def _ctx_body_lines(first: str | None, ctx: str | None) -> list[str]:
    lines = ctx.splitlines() if ctx else []
    if lines and first and lines[0].strip() == first.strip():
        return lines[1:]
    return lines


def _ctx_tail_css(ctx: str | None, *, first: str | None = None) -> set[str]:
    out: set[str] = set()
    lines = _ctx_body_lines(first, ctx)
    if not lines:
        return out
    ln_i = next((i for i, ln in enumerate(lines) if _LN_ROW_RE.match(ln)), len(lines))
    for ln in lines[:ln_i]:
        if _CTX_HEAD_RE.match(ln) and (hits := _CS_NAME_RE.findall(ln)):
            out.add(hits[-1])
    if hits := _CS_NAME_RE.findall("\n".join(lines[:ln_i])):
        out.add(hits[-1])
    if ln_i < len(lines) and (hits := _CS_NAME_RE.findall(lines[ln_i])):
        out.add(hits[0])
        out.add(hits[-1])
    return out


def _cap_bracket_tag(raw: str) -> str:
    name = " ".join(raw.split()).lower()
    if name in _CAP_BRACKET_TAG:
        return _CAP_BRACKET_TAG[name]
    return re.sub(r"[^a-z0-9]+", "_", name).strip("_")


def _capacity_pending(lines: list[str]) -> str | None:
    grab_next = False
    for ln in lines:
        hits = _CAP_CS_RX.findall(ln)
        if grab_next:
            if hits:
                return hits[0]
            grab_next = False
        if (m := _CAP_MACRO_RX.match(ln)) is not None:
            return m.group(1)
        if _CAP_HEAD_RX.match(ln) or _CAP_LN_ROW_RX.match(ln):
            if hits:
                return hits[-1]
            grab_next = True
    return None


def _capacity_payload(first: str | None, ctx: str | None) -> str | None:
    blob = (first or "") + ("\n" + ctx if ctx else "")
    m = _CAP_BRACKET_RX.search(blob)
    tag = _cap_bracket_tag(m.group(1)) if m else None
    lines = _ctx_body_lines(first, ctx)
    tok = _capacity_pending(lines)
    if tag is None:
        return f"?|{tok}" if tok else None
    return f"{tag}|{tok}" if tok else tag


def _cap_verdict_cat(entry_id: str, pay: str | None) -> str:
    if entry_id == "capacity" and pay is not None:
        tag, _, cs = pay.partition("|")
        if tag == "input_stack" and cs in _CAP_UPSTREAM_RECURSION_CS:
            return "input_stack"
    return entry_id


def _undefined_cs_payload(first: str | None, ctx: str | None) -> str | None:
    lines = (ctx or "").splitlines()
    i = next((k for k, ln in enumerate(lines) if _UNDEF_MARK in ln), -1)
    if i >= 0:
        rest = lines[i + 1 :]
    else:
        rest = _ctx_body_lines(first, ctx)
        if not rest:
            flines = (first or "").splitlines()
            fi = next((k for k, ln in enumerate(flines) if _UNDEF_MARK in ln), 0)
            rest = flines[fi + 1 :]
    if not rest:
        return None
    hits = _UNDEF_ANY_CS_RX.findall(rest[0])
    if hits and hits[-1] not in _UNDEF_KERNEL_CS:
        return hits[-1]
    ln_i = next((k for k, ln in enumerate(rest) if _LN_ROW_RE.match(ln)), len(rest))
    if ln_i < len(rest):
        for cs in reversed(_CS_NAME_RE.findall(rest[ln_i])):
            if cs not in _UNDEF_KERNEL_CS:
                return cs
    for ln in rest[1:ln_i]:
        hits = _UNDEF_ANY_CS_RX.findall(ln)
        if hits and hits[-1] not in _UNDEF_KERNEL_CS:
            return hits[-1]
    return None


_PAYLOAD_SCANS: Final[dict[str, Callable[[str | None, str | None], str | None]]] = {
    "capacity": _capacity_payload,
    "undefined_cs": _undefined_cs_payload,
}


# ================================================================ 分类函数
def _extract_payload(rule: TaxonomyRule, m: re.Match[str]) -> str | None:
    if rule.no_payload or not m.re.groups:
        return None
    if rule.payload_group is not None:
        return (
            m.group(rule.payload_group)
            if rule.payload_group <= len(m.groups())
            else None
        )
    return next((g for g in m.groups() if g), None)


def classify_head(
    first: str | None,
    ctx: str | None,
    *,
    pre: str = "",
    post: str = "",
) -> tuple[str | None, str | None] | None:
    """单条错误（错误行 + 上下文窗）的 head-scope 分类 → ``(cat, payload)``。"""
    if not first:
        return None
    head = first + ("\n" + ctx if ctx else "")
    for rule in TAXONOMY_HEAD:
        blob = head
        if pre and rule.use_pre:
            blob = pre + "\n" + blob
        if post and rule.use_post:
            blob = blob + "\n" + post
        m = rule.pattern.search(blob)
        if not m:
            continue
        scan = _PAYLOAD_SCANS.get(rule.payload_scan or "")
        pay = scan(first, ctx) if scan is not None else _extract_payload(rule, m)
        if rule.subclassify is not None:
            sub_rx, into_id, grp = rule.subclassify
            allowed = {pay} if pay else set()
            allowed.update(_ctx_tail_css(ctx, first=first))
            for sm in sub_rx.finditer(head):
                spay = (
                    sm.group(grp)
                    if grp is not None
                    else next((g for g in sm.groups() if g), None)
                )
                if spay is not None and spay in allowed:
                    return into_id, spay
        return _cap_verdict_cat(rule.id, pay), pay
    return None


def _tail_preempt(
    head_hit: tuple[str | None, str | None], tail_text: str
) -> tuple[str | None, str | None]:
    for rule in TAXONOMY_TAIL:
        if not rule.preempts or head_hit[0] not in rule.preempts:
            continue
        tm = rule.pattern.search(tail_text)
        if tm and (rule.guard is None or rule.guard.search(tail_text)):
            return rule.id, _extract_payload(rule, tm)
    return head_hit


def classify_parsed_log(
    pl: ParsedLog, *, timed_out: bool = False
) -> tuple[str | None, str | None]:
    """``ParsedLog`` → ``(category, payload)`` 单源分类入口。"""
    if timed_out:
        if pl.runaway_output or is_runaway_output(pl.tail_text):
            return "runaway_output", None
        return "timeout", None
    fe = pl.first_error
    if fe is not None:
        head_hit = classify_head(
            fe.head,
            fe.ctx_text,
            pre="\n".join(fe.pre),
            post="\n".join(fe.post),
        )
        if head_hit is not None:
            return _tail_preempt(head_hit, pl.tail_text)
    tail_text = pl.tail_text
    for rule in TAXONOMY_TAIL:
        m = rule.pattern.search(tail_text)
        if m and (rule.guard is None or rule.guard.search(tail_text)):
            return rule.id, _extract_payload(rule, m)
    kinds = pl.warnings.kinds
    warn_cat: str | None = None
    if WarningKind.FFFD_GLYPH in kinds:
        warn_cat = "warn_utf8"
    else:
        warn_cat = next(
            (cat_id for cat_id, kind in WARN_TAXONOMY_PRIORITY if kind in kinds),
            None,
        )
    if warn_cat is not None:
        return warn_cat, None
    return ("other" if fe is not None else "clean"), None


_STDERR_HEAD_IDS: Final[frozenset[str]] = frozenset(
    {"missing_pfb", "ps_image", "missing_file"}
)
_STDERR_EMERGENCY_RX: Final = re.compile(
    r"unrecoverable|Emergency|Fatal|cannot \\read", re.IGNORECASE
)


def classify_stderr_tail(text: str) -> tuple[str, str | None] | None:
    """对弱类无 PDF 失败的合并 ``stdout_tail`` 做二次归因（复用静态规则表）。"""
    if not text:
        return None
    for rule in TAXONOMY_HEAD:
        if rule.id in _STDERR_HEAD_IDS and (m := rule.pattern.search(text)):
            return rule.id, _extract_payload(rule, m)
    for rule in TAXONOMY_TAIL:
        if rule.id == "dvipdf" and (m := rule.pattern.search(text)):
            return rule.id, _extract_payload(rule, m)
    if _STDERR_EMERGENCY_RX.search(text):
        return "emergency", None
    return None


def err_candidates(
    pl: ParsedLog,
) -> list[tuple[str | None, str | None, str, str]]:
    """``ParsedLog.errors`` 逐条 head 分类 → 去重保序的 ``(cat, pay, head, ctx)``。"""
    out: list[tuple[str | None, str | None, str, str]] = []
    seen: set[tuple[str | None, str | None]] = set()
    for rec in pl.errors:
        cat, pay = classify_head(
            rec.head,
            rec.ctx_text,
            pre="\n".join(rec.pre),
            post="\n".join(rec.post),
        ) or ("other", None)
        if (cat, pay) in seen:
            continue
        seen.add((cat, pay))
        out.append((cat, pay, rec.head, rec.ctx_text))
    return out


# ================================================================ logfix 归因桶单源
_INFRA_CATS: Final[frozenset[str]] = frozenset(
    {
        "missing_file",
        "fontspec_missing",
        "missing_tfm",
        "missing_pfb",
        "xetexglyph_tfm",
        "ps_image",
        "missing_graphic",
        "inputenc_unicode",
        "latex209",
        "pkg_obsolete",
        "option_clash",
        "babel_opt",
        "babel_undef",
        "hyperref_driver",
        "float_opt",
        "float_unprocessed",
        "pkg_order",
        "key_unknown",
        "cannot_patch_macro",
        "hyphenation",
        "illegal_unit",
        "pream_token",
        "pdftex_prim",
        "invalid_in_math",
        "minted_froz",
        "toolchain_skew",
        "pkg_version_skew",
        "expl3_backend",
        "aux_scan_eof",
        "emergency",
    }
)
_STRUCT_CATS: Final[frozenset[str]] = frozenset(
    {"env_undefined", "env_mismatch", "already_def"}
)
_FILELEVEL_CATS: Final[frozenset[str]] = frozenset(
    {"undefined_cs", "capacity", "input_stack", "runaway_arg"}
)

_TAIL_INFRA_FALLBACK_RX: Final = re.compile(
    r"Enter\s+file\s+name"
    r"|please\s+update\s+your\s+system"
    r"|Illegal\s+pream-token"
    r"|(?:download|install|get|need)\s+\S+\.(?:cls|sty|clo|tex|def|fd|map|cfg)"
    r"|(?:Package|Class)\s+[\w@*+-]+\s+Error[\s\S]{0,600}?too\s+old",
    re.IGNORECASE,
)


def classify_logfix_bucket(
    head: str | None, ctx: str | None = ""
) -> Literal["infra", "struct", "filelevel"] | None:
    """直查 ``classify_head`` + 分类集合判定 logfix 归因桶（``infra`` 绝对优先）。"""
    hit = classify_head(head, ctx)
    cat = hit[0] if hit is not None else None
    blob = (head or "") + ("\n" + ctx if ctx else "")
    if cat in _INFRA_CATS or _TAIL_INFRA_FALLBACK_RX.search(blob):
        return "infra"
    if cat in _STRUCT_CATS:
        return "struct"
    if cat in _FILELEVEL_CATS:
        return "filelevel"
    return None
