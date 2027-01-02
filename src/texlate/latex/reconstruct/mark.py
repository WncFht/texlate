r"""``\TlxSB`` / ``\TlxSE{}`` 与 ``\TlxMB`` / ``\TlxME`` 译文内局部位点守卫与完整性校验。"""

from __future__ import annotations

import re
from collections import Counter
from functools import cache
from typing import TYPE_CHECKING

from texlate.core.texscan import mask_tex
from texlate.latex.argspec import ArgRole, ParamKind
from texlate.latex.chars import is_escaped_bs, match_brace, match_bracket
from texlate.latex.model import SiteFlags
from texlate.latex.reconstruct.math_mark import (
    TLXM_CLOSE_RX,
    TLXM_INNER_RX,
    TLXM_OPEN_RX,
)
from texlate.latex.tables import ACCENT_CHARS, REGISTRY, CmdFlags, EnvFlags

if TYPE_CHECKING:
    from collections.abc import Iterator

    from texlate.latex.argspec import ArgSpecIR

TLXS_OPEN_RX = re.compile(r"\\TlxSB\{(\d+)\}")
_TLXS_CLOSE_RX = re.compile(r"\\TlxSE\{\}")

SEQ_MARK_RX = re.compile(
    r"(?:\\TlxSB\{\d+\}|\\TlxSE\{\}|\\TlxMB\{\d+\}|\\Tlx(?:ME|DE)\{\d+\}|\\TlxDM\{\d+\})"
)

# 全部集合直读 REGISTRY（零副本表）
_MARK_SOUL_CS = frozenset(n.lower() for n in REGISTRY.cmds_with(CmdFlags.SOUL))
_MARK_NONTEXT_CS = frozenset(
    n.lower() for n in REGISTRY.cmds_with(CmdFlags.NONTEXT_MARK)
)
_MARK_ALIGN_ENVS = frozenset(n.lower() for n in REGISTRY.envs_with(EnvFlags.ALIGN))
_MARK_MOVING_CTX = frozenset(n.lower() for n in REGISTRY.cmds_with(CmdFlags.MOVING_CTX))
_MARK_SKIP_CTX = frozenset(
    n.lower() for n in REGISTRY.cmds_with(CmdFlags.SKIP_MARK_CTX)
)

_MARK_ROW_HEAD_RX = re.compile(
    r"^\s*(?:\\\\|\\(?:hline|noalign|midrule|cline|cmidrule|toprule|bottomrule"
    r"|specialrule|morecmidrules|rowcolor|cellcolor|rowfont|rowstyle"
    r"|hdashline|cdashline|Xhline|addlinespace)\b)"
)
_MARK_ROW_TAIL_RX = re.compile(r"\\\\(?:\[[^\]]*\])?\s*$")


def _scan_balanced_group(s: str, i: int) -> int | None:
    ch = s[i]
    if ch == "{":
        return match_brace(s, i, verbatim=True)
    if ch == "[":
        return match_bracket(s, i, verbatim=True)
    return None


def _scan_arg_prefix(s: str, pos: int = 0) -> tuple[list[str], int]:
    n = len(s)
    i = pos
    kinds: list[str] = []
    while i < n:
        c = s[i]
        if c.isspace() or c == "*":
            i += 1
            continue
        if c in "{[":
            end = _scan_balanced_group(s, i)
            if end is None:
                break
            kinds.append(c)
            i = end
            continue
        break
    return kinds, i


def _spec_roles_from_ir(
    spec: ArgSpecIR, *, force_nontext: bool = False
) -> tuple[str, ...] | None:
    out: list[str] = []
    for p in spec:
        if p.kind is ParamKind.OPT:
            out.append("opt")
        elif p.kind in (ParamKind.MAND, ParamKind.VERB, ParamKind.NAME):
            out.append(
                "text"
                if not force_nontext and p.role in (ArgRole.TEXT, ArgRole.OPT_TEXT)
                else "nontext"
            )
    return tuple(out) or None


@cache
def _mark_arg_spec(name: str) -> tuple[str, ...] | None:
    key = name.rstrip("*")
    if key in ACCENT_CHARS:
        return ("nontext",)
    entry = REGISTRY.lookup_cmd_ci(key)
    if entry is not None:
        flags = entry.flags
        if CmdFlags.HEAD_SPEC in flags:
            head = _spec_roles_from_ir(entry.spec, force_nontext=True) or ()
            out = (*head, "text") if CmdFlags.TRANSPARENT in flags else head
            return out or None
        if CmdFlags.NO_SPEC_TRANS in flags:
            return None
        if entry.spec:
            return _spec_roles_from_ir(entry.spec)
        if CmdFlags.TRANSPARENT in flags:
            return ("text",)
    return None


_MARK_CS_TAIL_RX = re.compile(r"\\(?:[a-zA-Z@]+\*?|[^\s])")
_MARK_SPECIAL_TAIL_RX = re.compile(
    r"(?:\\TlxSB\{\d+\}|\\TlxSE\{\}|\\TlxMB\{\d+\}|\\Tlx(?:ME|DE)\{\d+\}|\\TlxDM\{\d+\}|\s)*$"
)


def _first_slot(
    spec: tuple[str, ...], toks: list[str], *, include_opt: bool
) -> str | None:
    i = 0
    for kind in spec:
        tok = toks[i] if i < len(toks) else None
        if kind == "opt":
            if tok == "[":
                i += 1
                continue
            if include_opt and i == len(toks):
                return "opt"
            continue
        if tok == "{":
            i += 1
            continue
        return kind
    return None


def _pending_slot(text: str, *, include_opt: bool = False) -> tuple[str, int] | None:
    win = text[-4096:]
    seg = _MARK_SPECIAL_TAIL_RX.sub("", win)
    stripped = seg.rstrip()
    matches = list(_MARK_CS_TAIL_RX.finditer(seg)) if stripped else []
    if not matches or (stripped[-1] not in "}*]" and matches[-1].end() < len(stripped)):
        return None
    base = len(text) - len(win)
    for m in reversed(matches):
        toks, end = _scan_arg_prefix(seg, m.end())
        if end != len(seg):
            continue
        spec = _mark_arg_spec(m.group(0)[1:])
        if spec is None:
            return None
        slot = _first_slot(spec, toks, include_opt=include_opt)
        return (slot, base + m.start()) if slot is not None else None
    return None


def _pending_opt_arg(text: str) -> bool:
    hit = _pending_slot(text, include_opt=True)
    return hit is not None and hit[0] == "opt"


def _pending_arg(text: str) -> tuple[str, int] | None:
    return _pending_slot(text, include_opt=False)


_NOINDENT_HEAD_RX = re.compile(r"^(\\(?:noindent|indent)(?![a-zA-Z@])[ \t]*)")
_TRAIL_VMODE_RX = re.compile(r"(?:[ \t]*\\par(?![a-zA-Z@])|[ \t]*\r?\n)\s*$")
_SAFE_INLINE_MACRO_RX = re.compile(
    r"^\\(?:textbf|emph|textit|textrm|textsf|texttt|textsc|textsl|textmd"
    r"|textup|textnormal|underline|mbox|fbox|textcolor|colorbox|fcolorbox"
    r"|enquote|textquote|mkbibquote|textsuperscript|textsubscript"
    r"|href|hyperref|cite[a-zA-Z]*|ref|eqref|autoref|cref|Cref|pageref"
    r"|nameref|url|nolinkurl)(?![a-zA-Z@])"
)
_SAFE_OPEN_PUNCT = frozenset("(\"'`“‘（【《〈「『—–")


def _split_trailing_comment(s: str) -> tuple[str, str]:
    i = s.rfind("\n") + 1
    while (i := s.find("%", i)) != -1:
        if not is_escaped_bs(s, i):
            return s[:i], s[i:]
        i += 1
    return s, ""


def _split_tail_vmode_and_comment(core: str) -> tuple[str, str]:
    core_body, ws_tail = core, ""
    while True:
        changed = False
        m_tw = _TRAIL_VMODE_RX.search(core_body)
        if m_tw is not None:
            ws_tail = core_body[m_tw.start() :] + ws_tail
            core_body = core_body[: m_tw.start()]
            changed = True
        head_c, comment_tail = _split_trailing_comment(core_body)
        if comment_tail:
            ws_tail = comment_tail + ws_tail
            core_body = head_c
            changed = True
        if not changed:
            break
    return core_body, ws_tail


def _is_safe_prose_head(s: str) -> bool:
    if not s:
        return False
    while True:
        if (m_tlxs := TLXS_OPEN_RX.match(s)) is not None:
            s = s[m_tlxs.end() :]
        elif (m_tlxm := TLXM_OPEN_RX.match(s)) is not None:
            s = s[m_tlxm.end() :]
        else:
            break
        if not s:
            return False
    ch = s[0]
    if ch == "\\":
        return _SAFE_INLINE_MACRO_RX.match(s) is not None
    if ch.isascii() and ch.isalnum():
        return True
    if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff":
        return True
    return ch in _SAFE_OPEN_PUNCT


_BRACE_TOK_RX = re.compile(r"\\([a-zA-Z@]+\*?)[ \t]*\{|[{}]")


def _brace_events(text: str) -> Iterator[tuple[str, str | None]]:
    for m in _BRACE_TOK_RX.finditer(text):
        if is_escaped_bs(text, m.end() - 1):
            continue
        if m.group(0) == "}":
            yield ("close", None)
            continue
        yield ("open", m.group(1))


def _open_cs(text: str) -> frozenset[str]:
    stack: list[str | None] = []
    for ev, name in _brace_events(text):
        if ev == "open":
            stack.append(name)
        elif stack:
            stack.pop()
    return frozenset(n.rstrip("*").lower() for n in stack if n is not None)


# 注：后续可与 segmenter/util.py:_cmd_site_flag 合并至 latex/tables.py。
def _cs_flags(names: frozenset[str]) -> SiteFlags:
    out = SiteFlags.NONE
    if names & _MARK_SOUL_CS:
        out |= SiteFlags.IN_SOUL_CS
    if names & _MARK_NONTEXT_CS:
        out |= SiteFlags.IN_NONTEXT_CS
    if names & _MARK_MOVING_CTX:
        out |= SiteFlags.IN_MOVING_CTX
    return out


def seq_mark_issues(text: str) -> list[str]:
    r"""检查 ``\TlxSB`` / ``\TlxSE{}`` 与 ``\TlxMB`` / ``\TlxME`` / ``\TlxDE`` 配对及 ID 唯一性。"""
    vis = mask_tex(text)
    issues: list[str] = []
    tlxs_opens = TLXS_OPEN_RX.findall(vis)
    tlxs_closes = len(_TLXS_CLOSE_RX.findall(vis))
    if len(tlxs_opens) != tlxs_closes:
        issues.append(f"tlxs_b={len(tlxs_opens)} tlxs_e={tlxs_closes}")
    dup_tlxs = sorted(m for m, n in Counter(tlxs_opens).items() if n > 1)
    if dup_tlxs:
        issues.append("dup_tlxs=" + ",".join(dup_tlxs[:5]))
    tlxm_opens = TLXM_OPEN_RX.findall(vis)
    tlxm_closes = TLXM_CLOSE_RX.findall(vis)
    if Counter(tlxm_opens) != Counter(tlxm_closes):
        issues.append(f"tlxm_b={len(tlxm_opens)} tlxm_e={len(tlxm_closes)}")
    dup_tlxm = sorted(m for m, n in Counter(tlxm_opens).items() if n > 1)
    if dup_tlxm:
        issues.append("dup_tlxm=" + ",".join(dup_tlxm[:5]))
    dup_tlxdm = sorted(
        m for m, n in Counter(TLXM_INNER_RX.findall(vis)).items() if n > 1
    )
    if dup_tlxdm:
        issues.append("dup_tlxdm=" + ",".join(dup_tlxdm[:5]))
    return issues


def strip_seq_marks(text: str) -> str:
    r"""剥除全部注锚宏（含前置 ``\leavevmode``）。"""
    return SEQ_MARK_RX.sub("", text)
