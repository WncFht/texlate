r"""编译层跨子包共享的叶节点契约、常量与文本遮盖原语。

零依赖 ``texlate.compile.*`` 任意子包，作为 ``compile/`` 有向无环子包依赖图的底层根。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol

from texlate.core.texscan import _NL_RX, mask_comments, mask_tex
from texlate.core.text import apply_edits as _apply_edits
from texlate.latex.chars import match_brace

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "DOS_EPS_MAGIC",
    "DRIVER_FATAL_RE",
    "PS_CONVERT_EXTS",
    "PS_GRAPHIC_EXTS",
    "TEX_SOURCE_SUFFIXES",
    "UNICODE_ENGINE_PKG_RX",
    "CompRes",
    "ParsedLogLike",
    "apply_edits",
    "driver_fatal_line",
    "driver_fatal_of",
    "group_end",
    "reference_stamp",
    "visible_tex",
    "without_comments",
]

TEX_SOURCE_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".tex", ".sty", ".cls", ".cfg", ".def", ".clo", ".fd", ".ltx"}
)

PS_GRAPHIC_EXTS: Final[frozenset[str]] = frozenset(
    {".eps", ".epsf", ".epsi", ".ps", ".mps"}
)
PS_CONVERT_EXTS: Final[frozenset[str]] = PS_GRAPHIC_EXTS - {".mps"}
DOS_EPS_MAGIC: Final[bytes] = b"\xc5\xd0\xd3\xc6"

DRIVER_FATAL_RE: Final = re.compile(r"(?m)^\s*(\w+:\s*fatal:[^\n]*)$")

UNICODE_ENGINE_PKG_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage|LoadClass)\s*(?:\[[^\]]*\])?\s*"
    r"\{[^}]*\b(?:fontspec|unicode-math|xeCJK|polyglossia|xunicode|xltxtra|luatexja)\b"
    r"|\\set(?:main|sans|mono|CJK\w*)font\b"
)


class ParsedLogLike(Protocol):
    """``ParsedLog`` 最小结构协议，供 ``CompRes`` 解耦日志解析实现。"""

    n_errors: int


def _output_time(path: Path) -> int:
    try:
        if path.is_file() and not path.is_symlink():
            return path.stat().st_mtime_ns
    except OSError:
        return 0
    return 0


def reference_stamp(pdf: Path) -> tuple[int, int]:
    """返回 ``(pdf, aux)`` 的 mtime_ns 双元组，供校验 ``CompRes.parsed_log`` 新鲜度。"""
    return _output_time(pdf), _output_time(pdf.with_suffix(".aux"))


@dataclass(slots=True)
class CompRes:
    """单次编译结果（唯一事实载体，内嵌单遍 ``ParsedLog``）。"""

    engine: str
    ok: bool = False
    workdir: Path | None = None
    pdf: Path | None = None
    pdf_bytes: int = 0
    log_path: Path | None = None
    log_text: str = ""
    parsed_log: ParsedLogLike | None = None
    log_truncated: bool = False
    input_truncated: bool = False
    timed_out: bool = False
    sentry_reason: str | None = None
    seconds: float = 0.0
    passes: int = 0
    rc: int | None = None
    killed_signal: int | None = None
    bib_ran: list[str] = field(default_factory=list)
    stdout_tail: str = ""
    deps: list[str] | None = None
    sandbox_mode: str = "off"
    flags_applied: list[str] = field(default_factory=list)
    flags_dropped: list[str] = field(default_factory=list)
    # 仅在最后一趟同时改写 pdf 与 aux 时记录
    reference_stamp: tuple[int, int] | None = None

    def reference_aux(self) -> Path | None:
        """若最终 PDF 或主辅助文件已被覆盖，放弃本次引用证据。"""
        if (
            self.pdf
            and self.reference_stamp
            and self.reference_stamp == reference_stamp(self.pdf)
        ):
            return self.pdf.with_suffix(".aux")
        return None

    @property
    def has_pdf(self) -> bool:
        """是否产出非空 PDF。"""
        return self.pdf is not None and self.pdf_bytes > 0


def driver_fatal_line(text: str) -> str | None:
    """``text`` 里首个驱动 fatal 行（strip + ≤300 字符）；无则 ``None``。"""
    m = DRIVER_FATAL_RE.search(text)
    return m.group(1).strip()[:300] if m else None


def driver_fatal_of(res: CompRes) -> str | None:
    """从 ``CompRes.stdout_tail`` 检测下游驱动致命中止行（失败相才计）。"""
    line = driver_fatal_line(res.stdout_tail or "")
    if line is None:
        return None
    if res.killed_signal is not None:
        return line
    if res.rc is not None and res.rc != 0:
        return line
    if not res.has_pdf:
        return line
    return None


def without_comments(text: str) -> str:
    r"""等长剥除行内 ``%`` 注释（不处理 verbatim 环境）。"""
    return mask_comments(text)


def visible_tex(text: str, *, mask_comment_environments: bool = True) -> str:
    r"""返回注释与逐字环境的等长空格遮盖视图（保持行号与 offset）。"""
    return mask_tex(text, mask_dead=mask_comment_environments)


def group_end(s: str, pos: int) -> int:
    r"""返回 ``s[pos]`` 处 ``{``/``[`` 配对闭符后一位；未配对返回 ``len(s)``。"""
    if pos >= len(s) or s[pos] not in "[{":
        return pos
    e = match_brace(s, pos, openers="[{", nest="{", eol=_NL_RX)
    return len(s) if e is None else e


def apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    """逆序回放 `(start, end, replacement)` 编辑列表；删除类编辑补回换行保行号。"""
    return _apply_edits(text, edits, preserve_lines=True)
