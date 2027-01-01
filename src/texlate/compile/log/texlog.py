r"""TeX ``.log`` 真单遍结构化解析与 ``WarningKind`` 统一枚举。"""

from __future__ import annotations

import os
import re
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Final, Protocol

from texlate.compile.contracts import (
    DOS_EPS_MAGIC,
    DRIVER_FATAL_RE,
    PS_GRAPHIC_EXTS,
    driver_fatal_line,
)
from texlate.core.fs import safe_is_file, safe_resolve
from texlate.core.sandbox import (
    _RUNAWAY_PAGE_MAX,
    _RUNAWAY_PAGE_RX,
    _RUNAWAY_VBOX_DENSITY,
    _RUNAWAY_VBOX_MIN,
    _RUNAWAY_VBOX_RX,
)
from texlate.core.text import is_cjk_cp

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

__all__ = [
    "CTX_LINES",
    "DOS_EPS_MAGIC",
    "DRIVER_FATAL_RE",
    "EOF_POP_WINDOW",
    "ERR_BANG_RE",
    "ERR_FILELINE_RE",
    "L_NUM_RE",
    "L_NUM_ROW_SRC",
    "MAX_ATTR_ERRORS",
    "MAX_STORED_ERRORS",
    "MAX_WARN_SAMPLES",
    "NONERR_FILELINE_RE",
    "POST_LINES",
    "PS_GRAPHIC_EXTS",
    "LogErrorRecord",
    "ParsedLog",
    "WarningKind",
    "WarningSummary",
    "driver_fatal_line",
    "is_dos_eps",
    "is_project_file",
    "is_runaway_output",
    "iter_log_events",
    "log_text_of",
    "looks_like_input_file",
    "match_error_line",
    "parse_comp_log",
    "parse_log_file",
    "parse_log_text",
    "patch_graphic_top",
    "update_file_stack",
]


class WarningKind(StrEnum):
    """全编译栈唯一告警/红线枚举（统一 engine / rules / logattr / judge 四层）。"""

    INVALID_UTF8 = "invalid_utf8"
    FFFD_GLYPH = "fffd_glyph"
    MISSING_CHAR = "missing_char"
    MISSING_CHAR_NULLFONT = "missing_char_nullfont"
    MISSING_CHAR_CJK = "missing_char_cjk"
    MISSING_GRAPHIC = "missing_graphic"
    DEGRADED_FILE = "degraded_file"
    OVERFULL_HBOX = "overfull_hbox"
    OVERFULL_VBOX = "overfull_vbox"
    FLOAT_TOO_LARGE = "float_too_large"
    UNDEF_REF = "undef_ref"
    BBL_VERSION = "bbl_version"
    RERUN = "rerun"
    THM_RESTATE = "thm_restate_loaded"


# ================================================================ 词法常量
CTX_LINES: Final = 8
_PRE_LINES: Final = 4
POST_LINES: Final = 6
_TAIL_LINES: Final = 30
EOF_POP_WINDOW: Final = 16
MAX_STORED_ERRORS: Final = 200
MAX_WARN_SAMPLES: Final = 5
MAX_ATTR_ERRORS: Final = 50
_SWEEP_RUN_MIN: Final = 25

_TEX_FILE_EXTS: Final[frozenset[str]] = frozenset(
    {
        "tex",
        "sty",
        "cls",
        "def",
        "cfg",
        "clo",
        "fd",
        "ldf",
        "dtx",
        "ins",
        "ltx",
        "bib",
        "bst",
        "bbl",
        "bbx",
        "cbx",
        "map",
        "enc",
        "aux",
        "out",
        "toc",
        "mf",
        "tfm",
        "vf",
        "ofm",
        "ovp",
    }
)

_OPEN_TOKEN_RX: Final = re.compile(r"[^\s(){}]+")
_FILE_EXT_RX: Final = re.compile(r"[a-z][a-z0-9_]{0,9}")
_MISS_CHAR_PAREN_RX: Final = re.compile(
    r"Missing character: There is no ([()])(?=[ (]|$)"
)

_SYS_TREE_RX: Final = re.compile(r"[^/]*texmf[^/]*/")

_ERR_FNAME: Final = r"[^()\s:]+\.[A-Za-z0-9_-]{1,10}"
ERR_FILELINE_RE: Final = re.compile(r"^" + _ERR_FNAME + r":\d+: \S")
_ERR_FILELINE_ROW_RE: Final = re.compile(r"^(" + _ERR_FNAME + r"):(\d+): (\S[^\n]*)$")
_WARN_MSG_SRC: Final = r"(?:LaTeX|Package|Class)\b[^\n]*?\bWarning\b"
_FATAL_TRAILER_SRC: Final = r"==>"
_NONERR_MSG_SRC: Final = r"(?:" + _WARN_MSG_SRC + r"|" + _FATAL_TRAILER_SRC + r")"
_NONERR_MSG_RE: Final = re.compile(r"^" + _NONERR_MSG_SRC)
NONERR_FILELINE_RE: Final = re.compile(
    r"^" + _ERR_FNAME + r":\d+:\s*" + _NONERR_MSG_SRC
)
ERR_BANG_RE: Final = re.compile(r"^!")

_L_NUM_SRC: Final = r"l\.(\d+)"
L_NUM_ROW_SRC: Final = r"l\.\d+"
L_NUM_RE: Final = re.compile(r"^" + _L_NUM_SRC)

_ENGINE_RX: Final = re.compile(r"^This is (\w+)")
_EOF_ERR_RX: Final = re.compile(r"File ended while scanning")
_DIED_MID_DOC_RX: Final = re.compile(
    r"Emergency stop|cannot \\read|Fatal error|job aborted|makes \d+ errors"
)
_UTF8_WARN_RX: Final = re.compile(
    r"Invalid UTF-8 byte|replaced by U\+FFFD", re.IGNORECASE
)
_MISSCHAR_MSG_RX: Final = re.compile(
    r"Missing character:\s*There is no (?P<what>.*?)"
    r"(?:\s*\((?P<cp>U\+[0-9A-Fa-f]+|\"[0-9A-Fa-f]+)\))?\s*in font\s+(?P<font>[^\s!;]+)"
)
_MISSCHAR_FONT_DONE_RX: Final = re.compile(r"in font\s+\S+")
_CARET_HEX_RX: Final = re.compile(r"\^{2,3}([0-9a-fA-F]{2,4})")
_CARET_NAME_RX: Final = re.compile(r"\^{2}(.)", re.DOTALL)

_ENG_GRAPHIC_RX: Final = re.compile(
    r"File `[^']+\.(?:pdf|png|jpg|jpeg|eps|mps|bb)' not found"
    r"|Cannot determine size of graphic|Unknown graphics extension"
)
_RUL_GRAPHIC_RX: Final = re.compile(
    r"File `[^']+\.(?:eps|png|jpg|pdf)' not found|cannot (?:find|open) image",
    re.IGNORECASE,
)
_ENG_DEGRADED_RX: Final = re.compile(r"^!.*(?:File|package)[^\n]*not found")
_RUL_DEGRADED_RX: Final = re.compile(r"^!+ .*not found", re.IGNORECASE)
_OVERFULL_HBOX_RX: Final = re.compile(r"Overfull \\hbox", re.IGNORECASE)
_OVERFULL_VBOX_RX: Final = re.compile(r"Overfull \\vbox", re.IGNORECASE)
_FLOAT_BIG_RX: Final = re.compile(r"Float too large for page", re.IGNORECASE)
_UNDEF_REF_RX: Final = re.compile(
    r"LaTeX Warning: (?:Reference|Citation|Label).{0,80}undefined"
    r"|There were undefined references",
    re.IGNORECASE,
)
_BBL_VERSION_RX: Final = re.compile(r"is wrong format version", re.IGNORECASE)
_RERUN_RX: Final = re.compile(r"\b[Rr]erun\b|may have changed", re.IGNORECASE)
_THM_RESTATE_RX: Final = re.compile(r"thm-restate\.sty|Package: thm-restate\b")

_WARNING_RULES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("invalid_utf8", _UTF8_WARN_RX),
    (
        "missing_glyph_nullfont",
        re.compile(r"Missing character:.*in font\s+nullfont", re.IGNORECASE),
    ),
    ("missing_glyph", re.compile(r"Missing character:", re.IGNORECASE)),
    ("citation", re.compile(r"Citation.*undefined|undefined citations", re.IGNORECASE)),
    (
        "reference",
        re.compile(
            r"(?:Reference|Label|Citation).*(?:multiply[- ]defined|undefined)"
            r"|undefined references|multiply[- ]defined",
            re.IGNORECASE,
        ),
    ),
    ("rerun", _RERUN_RX),
    (
        "font_subst",
        re.compile(r"Font shape.*undefined|Some font shapes", re.IGNORECASE),
    ),
    (
        "file_not_found",
        re.compile(
            r"File `[^']+' not found|cannot (?:find|open)|Could not locate",
            re.IGNORECASE,
        ),
    ),
    ("overfull", re.compile(r"(?:Over|Under)full \\[hv]box", re.IGNORECASE)),
)
_LOGATTR_REDLINE_CLASSES: Final[frozenset[str]] = frozenset(
    {
        "invalid_utf8",
        "fffd_glyph",
        "missing_glyph",
        "missing_glyph_cjk",
        "file_not_found",
    }
)
_ANY_WARNING_RX: Final = re.compile(
    r"^(?:LaTeX|Package|Class)\b[^:\n]*Warning:|Warning:", re.IGNORECASE
)
_MARKERLESS_WARN_RX: Final = re.compile(
    r"Missing character:|Invalid UTF-8 byte|(?:Over|Under)full \\[hv]box"
    r"|File `[^']+' not found|cannot (?:find|open)",
    re.IGNORECASE,
)


# ================================================================ 文件栈原语
def looks_like_input_file(token: str) -> bool:
    """``(`` 后 token 是否文件名形——不限 tex 系扩展名。"""
    base = token.rsplit("/", 1)[-1]
    if "." not in base:
        return False
    ext = base.rsplit(".", 1)[-1].lower()
    if ext in _TEX_FILE_EXTS:
        return True
    if "@" in token or "://" in token or "," in base:
        return False
    return _FILE_EXT_RX.fullmatch(ext) is not None


def update_file_stack(
    ln: str,
    stack: list[str | None],
    popped: list[str | None] | None = None,
) -> None:
    """单行扫 ``(``/``)`` 增量维护文件栈；非文件 ``(`` 入栈 ``None`` 保持配对。"""
    if "(" not in ln and ")" not in ln:
        return
    skip: frozenset[int] = (
        frozenset(m.start(1) for m in _MISS_CHAR_PAREN_RX.finditer(ln))
        if "Missing character" in ln
        else frozenset()
    )
    j = 0
    while j < len(ln):
        c = ln[j]
        if j in skip:
            j += 1
        elif c == "(":
            m = _OPEN_TOKEN_RX.match(ln, j + 1)
            if m and looks_like_input_file(m.group(0)):
                stack.append(m.group(0))
                j = m.end()
                continue
            stack.append(None)
            j += 1
        elif c == ")":
            if stack:
                top = stack.pop()
                if popped is not None:
                    popped.append(top)
            j += 1
        else:
            j += 1


def patch_graphic_top(ln: str, stack: list[str | None]) -> None:
    """栈顶 ``None`` 配对帧是 graphic 打开时补真名。"""
    if not stack or stack[-1] is not None:
        return
    lp = ln.rfind("(")
    if lp < 0 or lp < ln.rfind(")"):
        return
    m = _OPEN_TOKEN_RX.match(ln, lp + 1)
    if m and Path(m.group(0)).suffix.lower() in PS_GRAPHIC_EXTS:
        stack[-1] = m.group(0)


# ================================================================ 产生者归因
@lru_cache(maxsize=64)
def _resolved_root(root: Path) -> Path | None:
    return safe_resolve(root)


def is_project_file(token: str | None, root: Path | None = None) -> bool:
    """文件栈 token → 工程文件判定（invalid_utf8 类红线按产生者归因用）。"""
    if token is None or "\x00" in token:
        return True
    win_abs = PureWindowsPath(token).is_absolute()
    if "\\" in token:
        token = PureWindowsPath(token).as_posix()
    if "/" not in token and "\\" not in token:
        try:
            probed = root is not None and (root / token).is_file()
        except (OSError, ValueError):
            probed = True
        if (
            root is not None
            and not probed
            and (len(token) > 255 or len(os.fsencode(token)) > 255)  # noqa: PLR2004 -- POSIX 文件名长度上限
        ):
            probed = True
        return probed or root is None
    if not token.startswith("/") and not win_abs:
        return True
    if _SYS_TREE_RX.search(token):
        return False
    if root is not None:
        tr, rr = safe_resolve(Path(token)), _resolved_root(Path(root))
        if tr is not None and rr is not None:
            return tr.is_relative_to(rr)
    return True


def is_dos_eps(token: str | None, root: Path | None, cache: dict[str, bool]) -> bool:
    """文件栈 token → DOS 二进制 EPS 判定（按 token 缓存；相对路径以 ``root`` 解析）。"""
    if not token or root is None:
        return False
    if token in cache:
        return cache[token]
    p = Path(token)
    if not p.is_absolute():
        p = root / p
    try:
        if p.is_file():
            with p.open("rb") as fh:
                ok = fh.read(4) == DOS_EPS_MAGIC
        else:
            ok = False
    except (OSError, ValueError):
        ok = False
    cache[token] = ok
    return ok


def _producer_tag(
    inner: str | None, root: Path | None, cache: dict[str, bool]
) -> str | None:
    """警告产生者三支判定——工程件 → ``None``；系统件 → 文件名 tag。"""
    if is_dos_eps(inner, root, cache):
        return f"{Path(inner).name if inner else '?'}(dos-eps)"
    if is_project_file(inner, root):
        return None
    return Path(inner).name if inner else "?"


# ================================================================ Runaway 判据
def is_runaway_output(text: str) -> bool:
    """Log 输出例程暴走判据——与 ``core.sandbox._RunawaySentry`` 活哨同语义双分支。"""
    page_marks = 0
    env = 0
    last = -1
    for m in _RUNAWAY_PAGE_RX.finditer(text):
        page_marks += 1
        n = int(m.group(0)[1:-1])
        if n >= last:
            env += 1
            last = n
            if env >= _RUNAWAY_PAGE_MAX:
                return True
    vbox_hits = sum(1 for _m in _RUNAWAY_VBOX_RX.finditer(text))
    return (
        vbox_hits >= _RUNAWAY_VBOX_MIN
        and vbox_hits > _RUNAWAY_VBOX_DENSITY * page_marks
    )


def _misschar_cp(what: str, cp: str | None) -> int | None:
    """``(U+XXXX)``/``("XXXX)``/``^^X`` 名/``^^xx``/裸字符 → 码位；不可判 → None。"""
    if cp:
        return int(cp[2:] if cp.startswith("U+") else cp[1:], 16)
    w = what.strip()
    if m := _CARET_NAME_RX.fullmatch(w):
        o = ord(m.group(1))
        return o - 64 if o >= 64 else o + 64  # noqa: PLR2004 -- TeX ^^X 控制字符偏移
    if m := _CARET_HEX_RX.fullmatch(w):
        return int(m.group(1), 16)
    if len(w) == 1:
        return ord(w)
    return None


# ================================================================ 单遍事件流
@dataclass(frozen=True, slots=True)
class _ErrHit:
    head: str
    tex_file: str | None = None
    tex_line: int | None = None


def match_error_line(ln: str) -> _ErrHit | None:
    """错误行判定单源——``^!`` 或 ``file:line:`` 非 Warning/``==>`` 复述形。"""
    if ERR_BANG_RE.match(ln):
        return _ErrHit(head=ln.strip())
    if m := _ERR_FILELINE_ROW_RE.match(ln):
        if _NONERR_MSG_RE.match(m.group(3)):
            return None
        return _ErrHit(
            head=m.group(0).strip(), tex_file=m.group(1), tex_line=int(m.group(2))
        )
    return None


@dataclass(frozen=True, slots=True)
class _LogEvent:
    i: int
    line: str
    stack: tuple[str | None, ...]
    popped: tuple[str | None, ...]
    inner: str | None
    err: _ErrHit | None


def iter_log_events(lines: Iterable[str]) -> Iterator[_LogEvent]:
    """单遍扫 ``lines`` 发事件——栈走查/错误判定在本层各做一次。"""
    stack: list[str | None] = []
    for i, ln in enumerate(lines):
        popped: list[str | None] = []
        update_file_stack(ln, stack, popped)
        patch_graphic_top(ln, stack)
        yield _LogEvent(
            i=i,
            line=ln,
            stack=tuple(stack),
            popped=tuple(popped),
            inner=next((s for s in reversed(stack) if s), None),
            err=match_error_line(ln),
        )


# ================================================================ log 全文提取
class _LogTextSource(Protocol):
    log_text: str
    log_path: Path | None
    stdout_tail: str


def log_text_of(res: _LogTextSource) -> str:
    """``CompRes`` → log 全文（``.log`` 非空优先、``stdout_tail`` 兜底）。"""
    text = getattr(res, "log_text", "") or ""
    if not text and res.log_path is not None:
        with suppress(OSError):
            text = res.log_path.read_text(encoding="utf-8", errors="replace")
    return text or res.stdout_tail or ""


# ================================================================ 单遍 ParsedLog
@dataclass(frozen=True, slots=True)
class LogErrorRecord:
    """单条编译错误的结构化记录。"""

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
        """错误行上下文文本（8 行，含错误行）。"""
        return "\n".join(self.ctx_block)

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
    """单遍归类产出的全量警告摘要。"""

    total: int = 0
    by_class: dict[str, int] = field(default_factory=dict)
    samples: dict[str, list[str]] = field(default_factory=dict)
    hits: dict[str, list[dict[str, object]]] = field(default_factory=dict)
    redlines: list[str] = field(default_factory=list)
    cjk_missing: int = 0
    sys_hits: list[str] = field(default_factory=list)
    engine_hits: list[str] = field(default_factory=list)
    rules_hits: list[str] = field(default_factory=list)
    kinds: set[WarningKind] = field(default_factory=set)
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
            "kinds": sorted(k.value for k in self.kinds),
            "misschar_sweep": self.misschar_sweep,
            "misschar_nullfont": self.misschar_nullfont,
            "misschar_gate": self.misschar_gate,
        }


@dataclass(slots=True)
class ParsedLog:
    """全系统唯一单遍 TeX ``.log`` 解析产物，挂载于 ``CompRes.parsed_log``。"""

    lines: tuple[str, ...] = ()
    engine_banner: str | None = None
    log_missing: bool = False
    n_errors: int = 0
    errors: tuple[LogErrorRecord, ...] = ()
    tail: tuple[str, ...] = ()
    warnings: WarningSummary = field(default_factory=WarningSummary)
    died_mid_doc: str | None = None
    runaway_output: bool = False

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
        """末 ``_TAIL_LINES`` 行拼接文本。"""
        return "\n".join(self.tail)

    def site_frames(self, *, inclusive: bool = False) -> Iterator[str]:
        """报错站点候选帧流：内→外栈 + 新→旧弹栈史。"""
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
        """归因载荷（兼容 ``bench/`` 与离线聚类：前 50 错 + 每类 ≤5 warning hits）。"""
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
            "died_mid_doc": self.died_mid_doc,
            "runaway_output": self.runaway_output,
        }


@dataclass(slots=True)
class _PassState:
    ws: WarningSummary
    project_root: Path | None
    dos_eps_cache: dict[str, bool] = field(default_factory=dict)
    seen_red: set[str] = field(default_factory=set)
    seen_sys: set[str] = field(default_factory=set)
    utf8_proj: bool = False
    utf8_sys: set[str] = field(default_factory=set)
    eng_graphic: bool = False
    rul_graphic: bool = False
    eng_degraded: bool = False
    rul_degraded: bool = False
    gate_raw: int = 0
    nullfont_hits: int = 0
    sweep_hits: int = 0
    mc_prev: dict[str, int] = field(default_factory=dict)
    mc_run: dict[str, int] = field(default_factory=dict)
    page_marks: int = 0
    page_env: int = 0
    page_last: int = -1
    vbox_hits: int = 0
    runaway: bool = False
    died_mid_doc: str | None = None


def _is_warning_form(ln: str) -> bool:
    return bool(_ANY_WARNING_RX.search(ln) or _MARKERLESS_WARN_RX.search(ln))


def _stitch_misschar(lines: list[str], i: int) -> str:
    """单条 ``Missing character:`` 拼行（至多 2 行续行，消除多余双空格，零整本拷贝）。"""
    probe = lines[i]
    for step in (1, 2):
        tail = probe.rsplit("Missing character:", 1)[-1]
        if _MISSCHAR_FONT_DONE_RX.search(tail):
            break
        j = i + step
        if j >= len(lines):
            break
        nxt = lines[j]
        if _is_warning_form(nxt) or match_error_line(nxt) is not None:
            break
        probe = f"{probe.rstrip()} {nxt.lstrip()}"
    return probe


def _record_c0_sweep(font: str, cp: int, state: _PassState) -> None:
    prev = state.mc_prev.get(font, -1)
    if cp > prev:
        state.mc_run[font] = state.mc_run.get(font, 0) + 1
    else:
        run = state.mc_run.get(font, 0)
        if run >= _SWEEP_RUN_MIN:
            state.sweep_hits += run
        state.mc_run[font] = 1
    state.mc_prev[font] = cp


def _classify_misschar_match(m: re.Match[str], state: _PassState) -> str:
    ws = state.ws
    font = m.group("font").rstrip(".,;")
    if font == "nullfont":
        state.nullfont_hits += 1
        ws.kinds.add(WarningKind.MISSING_CHAR_NULLFONT)
        return "missing_glyph_nullfont"
    state.gate_raw += 1
    cp = _misschar_cp(m.group("what"), m.group("cp"))
    if cp == 0xFFFD:  # noqa: PLR2004 -- Unicode 替换字符 U+FFFD
        ws.kinds.add(WarningKind.FFFD_GLYPH)
        return "fffd_glyph"
    if cp is not None and is_cjk_cp(cp):
        ws.cjk_missing += 1
        ws.kinds.add(WarningKind.MISSING_CHAR_CJK)
        return "missing_glyph_cjk"
    if cp is not None and (cp < 0x20 or cp == 0x7F):  # noqa: PLR2004 -- ASCII C0/DEL
        _record_c0_sweep(font, cp, state)
    return "missing_glyph"


def _process_misschar_line(
    line: str,
    probe: str,
    state: _PassState,
    stack: tuple[str | None, ...],
    *,
    log_line: int,
) -> None:
    """基于 ``probe`` 单次解析 ``Missing character:`` 统计、码点细分与告警记账。"""
    ws = state.ws
    n_matched = 0
    last_end = 0
    first_cls: str | None = None
    for m in _MISSCHAR_MSG_RX.finditer(probe):
        n_matched += 1
        last_end = m.end()
        cls = _classify_misschar_match(m, state)
        if first_cls is None:
            first_cls = cls
    unmatched = max(0, probe.count("Missing character:") - n_matched)
    if unmatched:
        state.gate_raw += unmatched
        tail = probe[last_end:]
        has_fffd = "(U+FFFD)" in tail or '("FFFD)' in tail
        if has_fffd:
            ws.kinds.add(WarningKind.FFFD_GLYPH)
        if first_cls is None:
            first_cls = "fffd_glyph" if has_fffd else "missing_glyph"
    cls_out = first_cls or "missing_glyph"
    ws.total += 1
    ws.by_class[cls_out] = ws.by_class.get(cls_out, 0) + 1
    _record_warn_hit(ws, cls_out, stack, line.strip(), log_line)
    if cls_out in _LOGATTR_REDLINE_CLASSES:
        _mark_redline(cls_out, line, state, stack)


def _scan_runaway_line(ln: str, state: _PassState) -> None:
    if "[" in ln:
        for m in _RUNAWAY_PAGE_RX.finditer(ln):
            state.page_marks += 1
            n = int(m.group(0)[1:-1])
            if n >= state.page_last:
                state.page_env += 1
                state.page_last = n
                if state.page_env >= _RUNAWAY_PAGE_MAX:
                    state.runaway = True
    if "\\vbox" in ln and "\\output" in ln:
        state.vbox_hits += sum(1 for _m in _RUNAWAY_VBOX_RX.finditer(ln))


_SIGNAL_CHECKS: Final[tuple[tuple[str, re.Pattern[str], WarningKind], ...]] = (
    ("wrong format", _BBL_VERSION_RX, WarningKind.BBL_VERSION),
    ("thm-restate", _THM_RESTATE_RX, WarningKind.THM_RESTATE),
    ("hbox", _OVERFULL_HBOX_RX, WarningKind.OVERFULL_HBOX),
    ("vbox", _OVERFULL_VBOX_RX, WarningKind.OVERFULL_VBOX),
    ("float too large", _FLOAT_BIG_RX, WarningKind.FLOAT_TOO_LARGE),
)


def _scan_signal_line(ln: str, ln_low: str, state: _PassState) -> None:
    ws = state.ws
    if state.died_mid_doc is None and (dm := _DIED_MID_DOC_RX.search(ln)) is not None:
        state.died_mid_doc = dm.group(0)
    if "not found" in ln_low or "graphic" in ln_low or "image" in ln_low:
        if _ENG_GRAPHIC_RX.search(ln):
            state.eng_graphic = True
            ws.kinds.add(WarningKind.MISSING_GRAPHIC)
        if _RUL_GRAPHIC_RX.search(ln):
            state.rul_graphic = True
            ws.kinds.add(WarningKind.MISSING_GRAPHIC)
    for needle, rx, kind in _SIGNAL_CHECKS:
        if needle in ln_low and rx.search(ln):
            ws.kinds.add(kind)
    if ("rerun" in ln_low or "changed" in ln_low) and _RERUN_RX.search(ln):
        ws.kinds.add(WarningKind.RERUN)
    if (
        "warning:" in ln_low or "undefined references" in ln_low
    ) and _UNDEF_REF_RX.search(ln):
        ws.kinds.add(WarningKind.UNDEF_REF)


def _mark_redline(
    cls: str,
    line: str,
    state: _PassState,
    stack: tuple[str | None, ...],
) -> None:
    ws = state.ws
    if cls == "invalid_utf8":
        inner = next((s for s in reversed(stack) if s), None)
        tag = _producer_tag(inner, state.project_root, state.dos_eps_cache)
        if tag is not None:
            hit = f"{cls}@{tag}"
            if hit not in state.seen_sys:
                state.seen_sys.add(hit)
                ws.sys_hits.append(hit)
            return
    red = f"{cls}: {line.strip()[:120]}"
    if red not in state.seen_red:
        state.seen_red.add(red)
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
    state: _PassState,
    stack: tuple[str | None, ...],
    *,
    log_line: int,
) -> None:
    if not _is_warning_form(line):
        return
    ws = state.ws
    cls = "generic"
    for name, rx in _WARNING_RULES:
        if rx.search(line):
            cls = name
            break
    ws.total += 1
    ws.by_class[cls] = ws.by_class.get(cls, 0) + 1
    _record_warn_hit(ws, cls, stack, line.strip(), log_line)
    if cls in _LOGATTR_REDLINE_CLASSES:
        _mark_redline(cls, line, state, stack)


def _error_ctx_after(lines: list[str], i: int) -> tuple[str, ...]:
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


def _build_error_record(  # noqa: PLR0913 -- 单条错误记录字段组装
    ev: _LogEvent,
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
        pre = tuple(lines[max(0, ev.i - _PRE_LINES) : ev.i])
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


_RULES_HIT_ORDER: Final[tuple[tuple[WarningKind, str], ...]] = (
    (WarningKind.OVERFULL_HBOX, "overfull_hbox"),
    (WarningKind.FLOAT_TOO_LARGE, "float_too_large"),
    (WarningKind.UNDEF_REF, "undef_ref_warn"),
    (WarningKind.BBL_VERSION, "bbl_version"),
    (WarningKind.OVERFULL_VBOX, "overfull_vbox"),
)


def _finalize_hits(state: _PassState) -> None:
    ws = state.ws
    ws.engine_hits.extend(
        name
        for flag, name in (
            (state.utf8_proj, "invalid_utf8"),
            (WarningKind.FFFD_GLYPH in ws.kinds, "fffd_glyph"),
            (ws.misschar_gate > 0, "missing_chars"),
            (state.eng_graphic, "missing_graphic"),
            (state.eng_degraded, "degraded_file"),
        )
        if flag
    )
    ws.rules_hits.extend(
        name
        for flag, name in (
            (state.utf8_proj or WarningKind.FFFD_GLYPH in ws.kinds, "invalid_utf8"),
            (ws.misschar_gate > 0, "missing_char"),
            (state.rul_graphic, "missing_graphic"),
            (state.rul_degraded, "degraded_file"),
        )
        if flag
    )
    ws.rules_hits.extend(name for kind, name in _RULES_HIT_ORDER if kind in ws.kinds)


def _finalize_pass(state: _PassState) -> None:
    ws = state.ws
    for tag in sorted(state.utf8_sys):
        hit = f"invalid_utf8@{tag}"
        if hit not in state.seen_sys:
            state.seen_sys.add(hit)
            ws.sys_hits.append(hit)
    state.sweep_hits += sum(r for r in state.mc_run.values() if r >= _SWEEP_RUN_MIN)
    ws.misschar_sweep = state.sweep_hits
    ws.misschar_nullfont = state.nullfont_hits
    ws.misschar_gate = max(0, state.gate_raw - state.sweep_hits)
    for flag, kind in (
        (state.utf8_proj, WarningKind.INVALID_UTF8),
        (ws.misschar_gate > 0, WarningKind.MISSING_CHAR),
        (state.eng_graphic or state.rul_graphic, WarningKind.MISSING_GRAPHIC),
        (state.eng_degraded or state.rul_degraded, WarningKind.DEGRADED_FILE),
    ):
        if flag:
            ws.kinds.add(kind)
    _finalize_hits(state)
    if (
        not state.runaway
        and state.vbox_hits >= _RUNAWAY_VBOX_MIN
        and state.vbox_hits > _RUNAWAY_VBOX_DENSITY * state.page_marks
    ):
        state.runaway = True


def _record_degraded(ln: str, state: _PassState) -> None:
    if _ENG_DEGRADED_RX.search(ln):
        state.eng_degraded = True
        state.ws.kinds.add(WarningKind.DEGRADED_FILE)
    if _RUL_DEGRADED_RX.search(ln):
        state.rul_degraded = True
        state.ws.kinds.add(WarningKind.DEGRADED_FILE)


def _detect_banner(lines: list[str]) -> str | None:
    if not lines:
        return None
    m = _ENGINE_RX.match(lines[0])
    return m.group(1) if m else None


def _last_non_none_pop(
    ev: _LogEvent, current: tuple[int, str] | None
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
    """真单遍解析 TeX ``.log`` 文本 → ``ParsedLog``（零整本正则重扫与拷贝）。"""
    lines = text.splitlines()
    ws = WarningSummary()
    state = _PassState(ws=ws, project_root=project_root)
    prev_stack: tuple[str | None, ...] = ()
    popped_hist: list[str | None] = []
    last_pop: tuple[int, str] | None = None
    n_errors = 0
    errors: list[LogErrorRecord] = []

    for ev in iter_log_events(lines):
        ln = ev.line
        ln_low = ln.lower()
        last_pop = _last_non_none_pop(ev, last_pop)
        _scan_runaway_line(ln, state)
        _scan_signal_line(ln, ln_low, state)

        if ("utf-8" in ln_low or "u+fffd" in ln_low) and _UTF8_WARN_RX.search(ln):
            tag = _producer_tag(ev.inner, project_root, state.dos_eps_cache)
            if tag is None:
                state.utf8_proj = True
            else:
                state.utf8_sys.add(tag)

        if ev.err is not None:
            if "not found" in ln_low:
                _record_degraded(ln, state)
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

        if "Missing character:" in ln:
            probe = _stitch_misschar(lines, ev.i)
            _process_misschar_line(ln, probe, state, ev.stack, log_line=ev.i + 1)
        else:
            _classify_warning(ln, state, ev.stack, log_line=ev.i + 1)

    _finalize_pass(state)
    return ParsedLog(
        lines=tuple(lines),
        engine_banner=_detect_banner(lines),
        log_missing=False,
        n_errors=n_errors,
        errors=tuple(errors),
        tail=tuple(lines[-_TAIL_LINES:]),
        warnings=ws,
        died_mid_doc=state.died_mid_doc,
        runaway_output=state.runaway,
    )


def parse_log_file(
    path: str | Path | None,
    *,
    project_root: Path | None = None,
) -> ParsedLog:
    """从路径读 ``.log`` 解析；非正规文件返回 ``log_missing=True``。"""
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
