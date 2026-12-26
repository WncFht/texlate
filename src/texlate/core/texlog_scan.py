r"""L0 TeX ``.log`` 底层词法扫描与事件流原语（``core/texlog_scan.py``）。

提供文件栈追踪、错误/警告行正则、失控输出检测、缺失字符扫描、单行事件流
``iter_log_events`` 及 ``log_text_of``，供 ``core/texlog.py`` 与编译层复用。
"""

from __future__ import annotations

import os
import re
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Final, Protocol

from texlate.core.fs import safe_resolve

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
    "LogEvent",
    "_LogTextSource",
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
    "patch_graphic_top",
    "producer_tag",
    "update_file_stack",
]

# ================================================================ 常量
CTX_LINES: Final = 8
CTX_FOLLOW: Final = 8
PRE_LINES: Final = 4
POST_LINES: Final = 6
TAIL_LINES: Final = 30
EOF_POP_WINDOW: Final = 16
MAX_STORED_ERRORS: Final = 200
MAX_WARN_SAMPLES: Final = 5
MAX_ATTR_ERRORS: Final = 50

TEX_FILE_EXTS: Final[frozenset[str]] = frozenset(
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
PS_GRAPHIC_EXTS: Final[frozenset[str]] = frozenset(
    {".eps", ".epsf", ".epsi", ".ps", ".mps"}
)
DOS_EPS_MAGIC: Final[bytes] = b"\xc5\xd0\xd3\xc6"

_OPEN_TOKEN_RX: Final = re.compile(r"[^\s(){}]+")
_FILE_EXT_RX: Final = re.compile(r"[a-z][a-z0-9_]{0,9}")
_MISS_CHAR_RX: Final = re.compile(r"Missing character: There is no ([()])(?=[ (]|$)")


# ================================================================ 文件栈原语
def looks_like_input_file(token: str) -> bool:
    """``(`` 后 token 是否文件名形——不限 tex 系扩展名。"""
    base = token.rsplit("/", 1)[-1]
    if "." not in base:
        return False
    ext = base.rsplit(".", 1)[-1].lower()
    if ext in TEX_FILE_EXTS:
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
        frozenset(m.start(1) for m in _MISS_CHAR_RX.finditer(ln))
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


def file_stack_at(
    lines: list[str], stop: int, popped: list[str | None] | None = None
) -> list[str]:
    """重放 ``lines[:stop]`` 的文件栈，取 stop 行处仍打开的文件名序列。"""
    stack: list[str | None] = []
    for ln in lines[:stop]:
        update_file_stack(ln, stack, popped)
        patch_graphic_top(ln, stack)
    return [s for s in stack if s]


# ================================================================ 产生者归因
_SYS_TREE_RX: Final = re.compile(r"[^/]*texmf[^/]*/")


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
            and (len(token) > 255 or len(os.fsencode(token)) > 255)  # noqa: PLR2004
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


def producer_tag(
    inner: str | None, root: Path | None, cache: dict[str, bool]
) -> str | None:
    """警告产生者三支判定——工程件 → ``None``；系统件 → 文件名 tag。"""
    if is_dos_eps(inner, root, cache):
        return f"{Path(inner).name if inner else '?'}(dos-eps)"
    if is_project_file(inner, root):
        return None
    return Path(inner).name if inner else "?"


# ================================================================ 错误行与驱动词法
ERR_FNAME = r"[^()\s:]+\.[A-Za-z0-9_-]{1,10}"
ERR_FILELINE_RE = re.compile(r"^" + ERR_FNAME + r":\d+: \S")
ERR_FILELINE_ROW_RE = re.compile(r"^(" + ERR_FNAME + r"):(\d+): (\S[^\n]*)$")
WARN_MSG_SRC = r"(?:LaTeX|Package|Class)\b[^\n]*?\bWarning\b"
FATAL_TRAILER_SRC = r"==>"
_NONERR_MSG_SRC = r"(?:" + WARN_MSG_SRC + r"|" + FATAL_TRAILER_SRC + r")"
NONERR_MSG_RE = re.compile(r"^" + _NONERR_MSG_SRC)
NONERR_FILELINE_RE = re.compile(r"^" + ERR_FNAME + r":\d+:\s*" + _NONERR_MSG_SRC)
ERR_BANG_RE = re.compile(r"^!")
DRIVER_FATAL_RE = re.compile(r"(?m)^\s*(\w+:\s*fatal:[^\n]*)$")

L_NUM_SRC = r"l\.(\d+)"
L_NUM_ROW_SRC = r"l\.\d+"
L_NUM_RE = re.compile(r"^" + L_NUM_SRC)


def driver_fatal_line(text: str) -> str | None:
    """``text`` 里首个驱动 fatal 行（strip + ≤300 字符）；无则 ``None``。"""
    m = DRIVER_FATAL_RE.search(text)
    return m.group(1).strip()[:300] if m else None


# ================================================================ Runaway 判据
#: ``Overfull \vbox ... while \output is active`` —— 输出例程死循环标记。
_RUNAWAY_VBOX_RX: Final = re.compile(r"Overfull \\vbox[^\n]*while \\output is active")
_RUNAWAY_VBOX_MIN: Final = 30
_RUNAWAY_PAGE_RX: Final = re.compile(r"\[\d+\]")
_RUNAWAY_PAGE_MAX: Final = 10_000
_RUNAWAY_VBOX_DENSITY: Final = 4


def is_runaway_output(text: str) -> bool:
    """Log 输出例程暴走判据——与 ``sandbox._RunawaySentry`` 活哨同语义双分支。"""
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


# ================================================================ 缺字扫掠豁免
_MISSCHAR_MSG_RX: Final = re.compile(
    r"Missing character:\s*There is no (?P<what>.+?)"
    r"(?:\s*\((?P<cp>U\+[0-9A-Fa-f]+|\"[0-9A-Fa-f]+)\))?\s*in font\s+(?P<font>[^\s!;]+)"
)
_MISSCHAR_WRAP_RX: Final = re.compile(
    r"(There is no)\s*\n(\s*\((?:U\+|\")[0-9A-Fa-f]+\))"
)
_CARET_HEX_RX: Final = re.compile(r"\^{2,3}([0-9a-fA-F]{2,4})")
_CARET_NAME_RX: Final = re.compile(r"\^{2}(.)", re.DOTALL)
_SWEEP_RUN_MIN: Final = 25


def _misschar_cp(what: str, cp: str | None) -> int | None:
    """``(U+XXXX)``/``("XXXX)``/``^^X`` 名/``^^xx``/裸字符 → 码位；不可判 → None。"""
    if cp:
        return int(cp[2:] if cp.startswith("U+") else cp[1:], 16)
    w = what.strip()
    if m := _CARET_NAME_RX.fullmatch(w):
        o = ord(m.group(1))
        return o - 64 if o >= 64 else o + 64  # noqa: PLR2004
    if m := _CARET_HEX_RX.fullmatch(w):
        return int(m.group(1), 16)
    if len(w) == 1:
        return ord(w)
    return None


def misschar_sweep_hits(log_text: str) -> int:
    """``Missing character`` 命中中属 C0 测量扫掠标记的消息数（门控豁免量）。"""
    text = _MISSCHAR_WRAP_RX.sub(r"\1 \2", log_text)
    seqs: dict[str, list[int]] = {}
    for m in _MISSCHAR_MSG_RX.finditer(text):
        font = m.group("font").rstrip(".,;")
        if font == "nullfont":
            continue
        cp = _misschar_cp(m.group("what"), m.group("cp"))
        if cp is not None and (cp < 0x20 or cp == 0x7F):  # noqa: PLR2004
            seqs.setdefault(font, []).append(cp)
    hits = 0
    for cps in seqs.values():
        run = 0
        prev = -1
        for cp in cps:
            if cp > prev:
                run += 1
            else:
                if run >= _SWEEP_RUN_MIN:
                    hits += run
                run = 1
            prev = cp
        if run >= _SWEEP_RUN_MIN:
            hits += run
    return hits


def _mc_parse_log(log: str) -> dict[int, tuple[str, str]]:
    """``Missing character`` 行 → {码位：(原字面，字体名)} 去重; nullfont 滤除。"""
    seen: dict[int, tuple[str, str]] = {}
    text = _MISSCHAR_WRAP_RX.sub(r"\1 \2", log)
    for m in _MISSCHAR_MSG_RX.finditer(text):
        font = m.group("font").rstrip(".,;")
        if font == "nullfont":
            continue
        cp = _misschar_cp(m.group("what"), m.group("cp"))
        if cp is not None and cp not in seen:
            seen[cp] = (m.group("what"), font)
    return seen


# ================================================================ 单遍事件流
@dataclass(frozen=True, slots=True)
class ErrHit:
    """``match_error_line`` 命中结果——头行 + ``file:line:`` 形可选捕获。"""

    head: str
    tex_file: str | None = None
    tex_line: int | None = None


def match_error_line(ln: str) -> ErrHit | None:
    """错误行判定单源——``^!`` 或 ``file:line:`` 非 Warning/``==>`` 复述形。"""
    if ERR_BANG_RE.match(ln):
        return ErrHit(head=ln.strip())
    if m := ERR_FILELINE_ROW_RE.match(ln):
        if NONERR_MSG_RE.match(m.group(3)):
            return None
        return ErrHit(head=ln.strip(), tex_file=m.group(1), tex_line=int(m.group(2)))
    return None


@dataclass(frozen=True, slots=True)
class LogEvent:
    """``iter_log_events`` 逐行事件——栈快照/本行弹栈/inner 顶帧/错误命中。"""

    i: int
    line: str
    stack: tuple[str | None, ...]
    popped: tuple[str | None, ...]
    inner: str | None
    err: ErrHit | None


def iter_log_events(lines: Iterable[str]) -> Iterator[LogEvent]:
    """单遍扫 ``lines`` 发 ``LogEvent``——栈走查/错误判定在本层各做一次。"""
    stack: list[str | None] = []
    for i, ln in enumerate(lines):
        popped: list[str | None] = []
        update_file_stack(ln, stack, popped)
        patch_graphic_top(ln, stack)
        yield LogEvent(
            i=i,
            line=ln,
            stack=tuple(stack),
            popped=tuple(popped),
            inner=next((s for s in reversed(stack) if s), None),
            err=match_error_line(ln),
        )


# ================================================================ log 全文提取
class _LogTextSource(Protocol):
    """``log_text_of`` / ``parse_comp_log`` 的输入面。"""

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
