r"""L0 TeX ``.log`` 单遍结构化解析器（``core/texlog.py``）。

基于 ``core/texlog_scan.py`` 的底层词法原语，单遍扫描输出 ``ParsedLog``：

1. 首错文件栈双口径：``stack_before``/``popped_before`` 与 ``stack_after``/``popped_after``；
2. 首错上下文多窗：``ctx_after``、``ctx_block``、``pre``、``post`` 与 ``ctx9_text``；
3. EOF 失控 16 行窗口 ``eof_file`` 与 ``site_frames()``；
4. 9 类行级警告分类、缺失字符 / 非法 UTF-8 归因及 ``engine_hits``/``rules_hits``；
5. ``log_missing=True`` 区分缺失日志与零错误；
6. 精确错误总数 ``n_errors``，存储错误截顶 ``MAX_STORED_ERRORS``，归因截顶 ``MAX_ATTR_ERRORS``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.core.diagnostic import (
    ENGINE_RED_LINES,
    LOGATTR_REDLINE_CLASSES,
    LOGATTR_WARNING_RULES,
    REDLINES_BY_ID,
    RULES_WARNINGS,
    name_pattern,
)
from texlate.core.fs import safe_is_file
from texlate.core.texlog_scan import (
    _RUNAWAY_PAGE_MAX,
    _RUNAWAY_PAGE_RX,
    _RUNAWAY_VBOX_DENSITY,
    _RUNAWAY_VBOX_MIN,
    _RUNAWAY_VBOX_RX,
    CTX_FOLLOW,
    CTX_LINES,
    DOS_EPS_MAGIC,
    DRIVER_FATAL_RE,
    EOF_POP_WINDOW,
    ERR_BANG_RE,
    ERR_FILELINE_RE,
    ERR_FILELINE_ROW_RE,
    ERR_FNAME,
    FATAL_TRAILER_SRC,
    L_NUM_RE,
    L_NUM_ROW_SRC,
    L_NUM_SRC,
    MAX_ATTR_ERRORS,
    MAX_STORED_ERRORS,
    MAX_WARN_SAMPLES,
    NONERR_FILELINE_RE,
    NONERR_MSG_RE,
    POST_LINES,
    PRE_LINES,
    PS_GRAPHIC_EXTS,
    TAIL_LINES,
    TEX_FILE_EXTS,
    WARN_MSG_SRC,
    ErrHit,
    LogEvent,
    _LogTextSource,
    _mc_parse_log,
    driver_fatal_line,
    file_stack_at,
    is_dos_eps,
    is_project_file,
    is_runaway_output,
    iter_log_events,
    log_text_of,
    looks_like_input_file,
    match_error_line,
    misschar_sweep_hits,
    patch_graphic_top,
    producer_tag,
    update_file_stack,
)
from texlate.core.text import is_cjk_cp

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

__all__ = [
    "CTX_FOLLOW",
    "CTX_LINES",
    "DOS_EPS_MAGIC",
    "DRIVER_FATAL_RE",
    "EOF_POP_WINDOW",
    "ERR_BANG_RE",
    "ERR_FILELINE_RE",
    "ERR_FILELINE_ROW_RE",
    "ERR_FNAME",
    "FATAL_TRAILER_SRC",
    "L_NUM_RE",
    "L_NUM_ROW_SRC",
    "L_NUM_SRC",
    "MAX_ATTR_ERRORS",
    "MAX_STORED_ERRORS",
    "MAX_WARN_SAMPLES",
    "NONERR_FILELINE_RE",
    "NONERR_MSG_RE",
    "POST_LINES",
    "PRE_LINES",
    "PS_GRAPHIC_EXTS",
    "TAIL_LINES",
    "TEX_FILE_EXTS",
    "WARN_MSG_SRC",
    "_RUNAWAY_PAGE_MAX",
    "_RUNAWAY_PAGE_RX",
    "_RUNAWAY_VBOX_DENSITY",
    "_RUNAWAY_VBOX_MIN",
    "_RUNAWAY_VBOX_RX",
    "ErrHit",
    "LogErrorRecord",
    "LogEvent",
    "ParsedLog",
    "WarningSummary",
    "_mc_parse_log",
    "driver_fatal_line",
    "file_stack_at",
    "is_dos_eps",
    "is_project_file",
    "is_runaway_output",
    "iter_log_events",
    "log_text_of",
    "looks_like_input_file",
    "match_error_line",
    "misschar_sweep_hits",
    "parse_comp_log",
    "parse_log_file",
    "parse_log_text",
    "patch_graphic_top",
    "producer_tag",
    "update_file_stack",
]

# ================================================================ 四合一单遍 ParsedLog
_ENGINE_RX: Final = re.compile(r"^This is (\w+)")
_EOF_ERR_RX: Final = re.compile(r"File ended while scanning")
_MISSING_CHAR_CP_RX: Final = re.compile(
    r'Missing character: There is no (?:\S+ )?\((?:"|U\+)([0-9A-Fa-f]{4,6})\)'
)
_UTF8_WARN_RX: Final = re.compile(
    name_pattern(REDLINES_BY_ID["invalid_utf8"].engine)[1], re.IGNORECASE
)
_MISSCHAR_GATE_RX: Final = re.compile(
    name_pattern(REDLINES_BY_ID["missing_char"].judge)[1]
)
_MISSCHAR_NULLFONT_RX: Final = re.compile(
    name_pattern(REDLINES_BY_ID["missing_char_nullfont"].judge)[1]
)


def _rl(rid: str) -> tuple[str, re.Pattern[str]]:
    name, pat = LOGATTR_WARNING_RULES[rid]
    return name, re.compile(pat, re.IGNORECASE)


_WARNING_RULES: Final = (
    _rl("invalid_utf8"),
    _rl("missing_char_nullfont"),
    _rl("missing_char"),
    ("citation", re.compile(r"Citation.*undefined|undefined citations", re.IGNORECASE)),
    (
        "reference",
        re.compile(
            r"(?:Reference|Label|Citation).*(?:multiply[- ]defined|undefined)"
            r"|undefined references|multiply[- ]defined",
            re.IGNORECASE,
        ),
    ),
    ("rerun", re.compile(r"\b[Rr]erun\b|may have changed", re.IGNORECASE)),
    (
        "font_subst",
        re.compile(r"Font shape.*undefined|Some font shapes", re.IGNORECASE),
    ),
    _rl("missing_graphic"),
    ("overfull", re.compile(r"(?:Over|Under)full \\[hv]box", re.IGNORECASE)),
)
_ANY_WARNING_RX: Final = re.compile(
    r"^(?:LaTeX|Package|Class)\b[^:\n]*Warning:|Warning:", re.IGNORECASE
)
_MARKERLESS_WARN_RX: Final = re.compile(
    r"Missing character:|Invalid UTF-8 byte|(?:Over|Under)full \\[hv]box"
    r"|File `[^']+' not found|cannot (?:find|open)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class LogErrorRecord:
    """单条编译错误的结构化记录（融合 logparse / loginfo / logattr 三口径）。"""

    log_line: int
    head: str
    tex_file: str | None = None
    tex_line: int | None = None
    ctx_after: tuple[str, ...] = ()
    ctx_block: tuple[str, ...] = ()
    pre: tuple[str, ...] = ()
    post: tuple[str, ...] = ()
    stack_before: tuple[str, ...] = ()
    stack_after: tuple[str, ...] = ()
    popped_before: tuple[str, ...] = ()
    popped_after: tuple[str, ...] = ()
    eof_file: str | None = None

    @property
    def ctx_text(self) -> str:
        """Logparse ``ErrReport.ctx`` 等价文本（8 行，含错误行）。"""
        return "\n".join(self.ctx_block)

    @property
    def ctx9_text(self) -> str:
        """Loginfo ``LogInfo.error_ctx`` 等价文本（9 行，含错误行 + 8 后续行）。"""
        extra = self.post[:1] if self.post else ()
        return "\n".join((*self.ctx_block, *extra))

    def to_dict(self) -> dict[str, object]:
        """序列化为一级字典。"""
        return {
            "log_line": self.log_line,
            "head": self.head,
            "tex_file": self.tex_file,
            "tex_line": self.tex_line,
            "ctx_after": list(self.ctx_after),
            "ctx_block": list(self.ctx_block),
            "pre": list(self.pre),
            "post": list(self.post),
            "stack_before": list(self.stack_before),
            "stack_after": list(self.stack_after),
            "popped_before": list(self.popped_before),
            "popped_after": list(self.popped_after),
            "eof_file": self.eof_file,
        }


@dataclass(slots=True)
class WarningSummary:
    """单遍归类产出的全量警告摘要（融合 logattr WarningSummary + engine/rules 红线）。"""

    total: int = 0
    by_class: dict[str, int] = field(default_factory=dict)
    samples: dict[str, list[str]] = field(default_factory=dict)
    hits: dict[str, list[dict[str, object]]] = field(default_factory=dict)
    redlines: list[str] = field(default_factory=list)
    cjk_missing: int = 0
    sys_hits: list[str] = field(default_factory=list)
    engine_hits: list[str] = field(default_factory=list)
    rules_hits: list[str] = field(default_factory=list)
    misschar_sweep: int = 0
    misschar_nullfont: int = 0
    misschar_gate: int = 0

    def to_dict(self) -> dict[str, object]:
        """序列化为一级字典。"""
        return {
            "total": self.total,
            "by_class": dict(self.by_class),
            "samples": {k: list(v) for k, v in self.samples.items()},
            "hits": {k: [dict(h) for h in v] for k, v in self.hits.items()},
            "redlines": list(self.redlines),
            "cjk_missing": self.cjk_missing,
            "sys_hits": list(self.sys_hits),
            "engine_hits": list(self.engine_hits),
            "rules_hits": list(self.rules_hits),
            "misschar_sweep": self.misschar_sweep,
            "misschar_nullfont": self.misschar_nullfont,
            "misschar_gate": self.misschar_gate,
        }


@dataclass(slots=True)
class ParsedLog:
    """全系统唯一单遍 TeX .log 解析产物，挂载于 CompRes.parsed_log。"""

    lines: tuple[str, ...] = ()
    engine_banner: str | None = None
    log_missing: bool = False
    n_errors: int = 0
    errors: tuple[LogErrorRecord, ...] = ()
    tail: tuple[str, ...] = ()
    warnings: WarningSummary = field(default_factory=WarningSummary)
    raw_text: str = ""

    @property
    def ok(self) -> bool:
        """零编译错误即 ok。"""
        return self.n_errors == 0

    @property
    def first_error(self) -> LogErrorRecord | None:
        """首条错误记录；无错返回 ``None``。"""
        return self.errors[0] if self.errors else None

    @property
    def tail_text(self) -> str:
        """末 ``TAIL_LINES`` 行拼接文本。"""
        return "\n".join(self.tail)

    def site_frames(self, *, inclusive: bool = False) -> Iterator[str]:
        """报错站点候选帧流：内→外栈 + 新→旧弹栈史（fixloop/logfix/llm_hook 单源）。"""
        fe = self.first_error
        if fe is None:
            return
        st = fe.stack_after if inclusive else fe.stack_before
        pp = fe.popped_after if inclusive else fe.popped_before
        yield from reversed(st)
        yield from reversed(pp)

    def append_driver_fatal(self, fatal_lines: Iterable[str]) -> None:
        """从 stdout_tail 打捞驱动 fatal 行追加进 errors（同步更新 n_errors）。"""
        errs = list(self.errors)
        base_line = len(self.lines)
        added = 0
        for raw in fatal_lines:
            head = raw.strip()[:300]
            if not head:
                continue
            added += 1
            self.n_errors += 1
            if len(errs) < MAX_STORED_ERRORS:
                errs.append(
                    LogErrorRecord(
                        log_line=base_line + added,
                        head=head,
                        ctx_block=(head,),
                    )
                )
        if added:
            self.errors = tuple(errs)

    def attribution_dict(self) -> dict[str, object]:
        """原 LogVerdict.attribution_dict 零回归等价实现（前 50 错 + 每类 ≤5 warning hits 按 log_line 排序）。"""
        ws = self.warnings
        hits: list[dict[str, object]] = [
            {
                "kind": "error",
                "file": e.tex_file,
                "line": e.tex_line,
                "head": e.head,
                "log_line": e.log_line,
                "stack_file": e.stack_after[-1] if e.stack_after else None,
                "eof_file": e.eof_file,
            }
            for e in self.errors[:MAX_ATTR_ERRORS]
        ]
        for cls, bucket in ws.hits.items():
            hits.extend({"kind": cls, **h} for h in bucket)
        hits.sort(key=lambda h: v if isinstance(v := h["log_line"], int) else 0)
        return {
            "n_errors": self.n_errors,
            "log_missing": self.log_missing,
            "engine": self.engine_banner,
            "hits": hits,
            "warn_by_class": dict(ws.by_class),
            "redlines": list(ws.redlines),
            "sys_hits": list(ws.sys_hits),
            "cjk_missing": ws.cjk_missing,
        }

    def to_dict(self) -> dict[str, object]:
        """序列化为一级字典。"""
        return {
            "ok": self.ok,
            "n_errors": self.n_errors,
            "first_error": self.first_error.to_dict() if self.first_error else None,
            "errors": [e.to_dict() for e in self.errors],
            "warnings": self.warnings.to_dict(),
            "tail": list(self.tail),
            "engine_banner": self.engine_banner,
            "log_missing": self.log_missing,
        }


@dataclass(slots=True)
class _WarnScan:
    ws: WarningSummary
    project_root: Path | None
    dos_eps_cache: dict[str, bool] = field(default_factory=dict)
    seen_red: set[str] = field(default_factory=set)
    seen_sys: set[str] = field(default_factory=set)


def _is_warning_form(ln: str) -> bool:
    return bool(_ANY_WARNING_RX.search(ln) or _MARKERLESS_WARN_RX.search(ln))


def _misschar_next_ln(lines: list[str], i: int) -> str:
    ln = lines[i]
    if (
        "Missing character:" in ln
        and "in font " not in ln
        and i + 1 < len(lines)
        and "in font" in lines[i + 1]
        and not _is_warning_form(lines[i + 1])
    ):
        return lines[i + 1]
    return ""


def _mark_redline(
    cls: str,
    line: str,
    scan: _WarnScan,
    stack: tuple[str | None, ...],
) -> None:
    ws = scan.ws
    if cls == "invalid_utf8":
        inner = next((s for s in reversed(stack) if s), None)
        tag = producer_tag(inner, scan.project_root, scan.dos_eps_cache)
        if tag is not None:
            hit = f"{cls}@{tag}"
            if hit not in scan.seen_sys:
                scan.seen_sys.add(hit)
                ws.sys_hits.append(hit)
            return
    red = f"{cls}: {line.strip()[:120]}"
    if red not in scan.seen_red:
        scan.seen_red.add(red)
        ws.redlines.append(red)


def _record_warn_hit(
    ws: WarningSummary,
    cls: str,
    stack: tuple[str | None, ...],
    head: str,
    log_line: int,
) -> None:
    bucket = ws.samples.setdefault(cls, [])
    if len(bucket) < MAX_WARN_SAMPLES:
        bucket.append(head)
    hb = ws.hits.setdefault(cls, [])
    if len(hb) < MAX_WARN_SAMPLES:
        inner = next((s for s in reversed(stack) if s), None)
        hb.append({"file": inner, "line": None, "head": head, "log_line": log_line})


def _classify_warning(
    line: str,
    scan: _WarnScan,
    stack: tuple[str | None, ...],
    *,
    log_line: int,
    next_ln: str = "",
) -> None:
    if not _is_warning_form(line):
        return
    ws = scan.ws
    cls = "generic"
    probe = line + "\n" + next_ln if next_ln else line
    for name, rx in _WARNING_RULES:
        if rx.search(probe):
            cls = name
            break
    if cls == "missing_glyph":
        m = _MISSING_CHAR_CP_RX.search(line)
        if m is not None:
            cp = int(m.group(1), 16)
            if cp == 0xFFFD:  # noqa: PLR2004
                cls = "fffd_glyph"
            elif is_cjk_cp(cp):
                ws.cjk_missing += 1
                cls = "missing_glyph_cjk"
    ws.total += 1
    ws.by_class[cls] = ws.by_class.get(cls, 0) + 1
    _record_warn_hit(ws, cls, stack, line.strip(), log_line)
    if cls in LOGATTR_REDLINE_CLASSES:
        _mark_redline(cls, line, scan, stack)


def _error_ctx_after(lines: list[str], i: int) -> tuple[str, ...]:
    """错误行后 ≤``CTX_LINES`` 行上下文——截断于下一错误行。"""
    ctx = lines[i + 1 : i + 1 + CTX_LINES]
    for k, cln in enumerate(ctx):
        if match_error_line(cln) is not None:
            return tuple(ctx[:k])
    return tuple(ctx)


def _tex_line_from_ctx(ctx: tuple[str, ...]) -> int | None:
    for ln in ctx:
        m = L_NUM_RE.match(ln.strip())
        if m:
            return int(m.group(1))
    return None


def _eof_culprit(head: str, last_pop: tuple[int, str] | None, i: int) -> str | None:
    if last_pop is None or i - last_pop[0] > EOF_POP_WINDOW:
        return None
    if not _EOF_ERR_RX.search(head):
        return None
    return last_pop[1]


def _fill_engine_hits(ws: WarningSummary, text: str, *, utf8_proj: bool) -> None:
    for name, pat in ENGINE_RED_LINES:
        if name == "invalid_utf8":
            if utf8_proj:
                ws.engine_hits.append(name)
        elif name == "missing_chars":
            if ws.misschar_gate > 0:
                ws.engine_hits.append(name)
        elif re.search(pat, text, re.MULTILINE):
            ws.engine_hits.append(name)


def _fill_rules_hits(ws: WarningSummary, text: str, *, utf8_proj: bool) -> None:
    for name, pat in RULES_WARNINGS:
        if name == "invalid_utf8":
            if utf8_proj or ws.by_class.get("fffd_glyph", 0) > 0:
                ws.rules_hits.append(name)
        elif name == "missing_char":
            if ws.misschar_gate > 0:
                ws.rules_hits.append(name)
        elif re.search(pat, text, re.IGNORECASE | re.MULTILINE):
            ws.rules_hits.append(name)


def _finalize_warning_hits(
    ws: WarningSummary,
    text: str,
    *,
    utf8_proj: bool,
    utf8_sys: set[str],
    seen_sys: set[str],
) -> None:
    """单遍尾段：基于全文一次性回填 engine_hits / rules_hits / misschar_*。"""
    for tag in sorted(utf8_sys):
        hit = f"invalid_utf8@{tag}"
        if hit not in seen_sys:
            seen_sys.add(hit)
            ws.sys_hits.append(hit)

    gate_raw = len(_MISSCHAR_GATE_RX.findall(text))
    sweep = misschar_sweep_hits(text) if gate_raw > 0 else 0
    nullfont = len(_MISSCHAR_NULLFONT_RX.findall(text))
    ws.misschar_sweep = sweep
    ws.misschar_nullfont = nullfont
    ws.misschar_gate = max(0, gate_raw - sweep)

    _fill_engine_hits(ws, text, utf8_proj=utf8_proj)
    _fill_rules_hits(ws, text, utf8_proj=utf8_proj)


def _build_error_record(  # noqa: PLR0913 -- 单条错误记录字段组装
    ev: LogEvent,
    lines: list[str],
    *,
    is_first: bool,
    prev_stack: tuple[str | None, ...],
    popped_hist: list[str | None],
    last_pop: tuple[int, str] | None,
) -> LogErrorRecord:
    assert ev.err is not None  # noqa: S101 -- 仅在 ev.err 非空分支调用
    ctx_after = _error_ctx_after(lines, ev.i)
    ctx_block = tuple(lines[ev.i : ev.i + CTX_LINES])
    tex_line = (
        ev.err.tex_line
        if ev.err.tex_line is not None
        else _tex_line_from_ctx(ctx_after)
    )
    eof_file = _eof_culprit(ev.err.head, last_pop, ev.i)
    pre: tuple[str, ...] = ()
    post: tuple[str, ...] = ()
    popped_before: tuple[str, ...] = ()
    popped_after: tuple[str, ...] = ()
    if is_first:
        pre = tuple(lines[max(0, ev.i - PRE_LINES) : ev.i])
        post = tuple(lines[ev.i + CTX_LINES : ev.i + CTX_LINES + POST_LINES])
        popped_before = tuple(t for t in popped_hist if t is not None)
        popped_after = tuple(t for t in (*popped_hist, *ev.popped) if t is not None)
    return LogErrorRecord(
        log_line=ev.i + 1,
        head=ev.err.head,
        tex_file=ev.err.tex_file,
        tex_line=tex_line,
        ctx_after=ctx_after,
        ctx_block=ctx_block,
        pre=pre,
        post=post,
        stack_before=tuple(s for s in prev_stack if s),
        stack_after=tuple(s for s in ev.stack if s),
        popped_before=popped_before,
        popped_after=popped_after,
        eof_file=eof_file,
    )


def _detect_banner(lines: list[str]) -> str | None:
    if not lines:
        return None
    m = _ENGINE_RX.match(lines[0])
    return m.group(1) if m else None


def _last_non_none_pop(
    ev: LogEvent, current: tuple[int, str] | None
) -> tuple[int, str] | None:
    res = current
    for tok in ev.popped:
        if tok is not None:
            res = (ev.i, tok)
    return res


def parse_log_text(
    text: str,
    *,
    project_root: Path | None = None,
) -> ParsedLog:
    """单遍解析 TeX ``.log`` 文本 → ``ParsedLog``。"""
    lines = text.splitlines()
    ws = WarningSummary()
    scan = _WarnScan(ws=ws, project_root=project_root)
    prev_stack: tuple[str | None, ...] = ()
    popped_hist: list[str | None] = []
    last_pop: tuple[int, str] | None = None
    utf8_proj = False
    utf8_sys: set[str] = set()
    n_errors = 0
    errors: list[LogErrorRecord] = []

    for ev in iter_log_events(lines):
        last_pop = _last_non_none_pop(ev, last_pop)

        if _UTF8_WARN_RX.search(ev.line):
            tag = producer_tag(ev.inner, project_root, scan.dos_eps_cache)
            if tag is None:
                utf8_proj = True
            else:
                utf8_sys.add(tag)

        if ev.err is not None:
            n_errors += 1
            if len(errors) < MAX_STORED_ERRORS:
                errors.append(
                    _build_error_record(
                        ev,
                        lines,
                        is_first=(n_errors == 1),
                        prev_stack=prev_stack,
                        popped_hist=popped_hist,
                        last_pop=last_pop,
                    )
                )
            prev_stack = ev.stack
            continue

        if n_errors == 0:
            popped_hist.extend(ev.popped)
        prev_stack = ev.stack
        _classify_warning(
            ev.line,
            scan,
            ev.stack,
            log_line=ev.i + 1,
            next_ln=_misschar_next_ln(lines, ev.i),
        )

    _finalize_warning_hits(
        ws,
        text,
        utf8_proj=utf8_proj,
        utf8_sys=utf8_sys,
        seen_sys=scan.seen_sys,
    )
    return ParsedLog(
        lines=tuple(lines),
        engine_banner=_detect_banner(lines),
        log_missing=False,
        n_errors=n_errors,
        errors=tuple(errors),
        tail=tuple(lines[-TAIL_LINES:]),
        warnings=ws,
        raw_text=text,
    )


def parse_log_file(
    path: str | Path | None,
    *,
    project_root: Path | None = None,
) -> ParsedLog:
    """从路径读 ``.log`` 解析；非正规文件（缺席/目录/FIFO/NUL）返回 ``log_missing=True``。"""
    if path is None:
        return ParsedLog(log_missing=True)
    p = Path(path)
    if not safe_is_file(p):
        return ParsedLog(log_missing=True)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ParsedLog(log_missing=True)
    return parse_log_text(text, project_root=project_root)


def parse_comp_log(res: _LogTextSource) -> ParsedLog:
    """若 ``res.parsed_log`` 已缓存直接返回；否则从 ``log_text_of(res)`` 单遍解析。"""
    cached = getattr(res, "parsed_log", None)
    if isinstance(cached, ParsedLog):
        return cached
    root = getattr(res, "workdir", None)
    return parse_log_text(
        log_text_of(res),
        project_root=root if isinstance(root, Path) else None,
    )
