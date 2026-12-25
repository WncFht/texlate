r"""修复规则共用纯工具函数（Clean-Slate ``compile/fixops/_helpers.py``）。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.fixops.types import FixActionResult, FixContext
from texlate.compile.mask import visible_tex
from texlate.core.sandbox import child_env, find_tool, run_process

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from texlate.compile.engine.base import Engine

__all__ = [
    "inject_before_doc",
    "install_via_engine",
    "live_matches",
    "rewrite_tree",
    "run_tool_in_wdir",
    "safe_rel_path",
    "safe_wdir_target",
    "source_contains",
    "splice_edits",
]

_BEGIN_DOC_RX: Final = re.compile(r"\\begin\s*\{document\}")
_NOT_APPLIED: Final = FixActionResult(applied=False)


def safe_rel_path(raw: str) -> Path | None:
    """校验相对路径无 ``..`` / 绝对前缀 / NUL，安全则返回 ``Path``。"""
    if not raw or "\x00" in raw:
        return None
    norm = raw.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return None
    rel = Path(norm)
    if rel.is_absolute() or any(part == ".." for part in rel.parts):
        return None
    return rel


def safe_wdir_target(base: Path, raw_rel: str) -> Path | None:
    """将相对路径解析到 ``base`` 内，防目录穿越与软链逃逸。"""
    rel = safe_rel_path(raw_rel)
    if rel is None:
        return None
    try:
        root = base.resolve()
        cand = (root / rel).resolve()
        cand.relative_to(root)
    except (OSError, ValueError):
        return None
    return cand


def live_matches(
    rx: re.Pattern[str], text: str, *, masked: bool = True
) -> Iterator[re.Match[str]]:
    """在活代码视图（默认屏蔽注释与 verbatim）上枚举正则匹配。"""
    hay = visible_tex(text) if masked else text
    return rx.finditer(hay)


def splice_edits(text: str, edits: Sequence[tuple[int, int, str]]) -> str:
    """按非重叠 ``(start, end, repl)`` 切片倒序拼接修改（保未改字节原样）。"""
    if not edits:
        return text
    out = text
    for s, e, repl in sorted(edits, key=lambda x: x[0], reverse=True):
        out = out[:s] + repl + out[e:]
    return out


def rewrite_tree(
    ctx: FixContext,
    rx: re.Pattern[str],
    repl: str | Callable[[re.Match[str]], str],
    *,
    exts: tuple[str, ...] = (".tex", ".ltx", ".sty", ".cls"),
    masked: bool = True,
) -> tuple[int, list[str]]:
    """在工程源码树内按活代码视图批量正则替换，返回 ``(命中数, 被改相对路径)``。"""
    total = 0
    touched: list[str] = []
    for f in ctx.tex_files(exts):
        t = ctx.read(f)
        if not t:
            continue
        matches = list(live_matches(rx, t, masked=masked))
        if not matches:
            continue
        edits: list[tuple[int, int, str]] = []
        for m in matches:
            new = repl(m) if callable(repl) else m.expand(repl)
            orig = t[m.start() : m.end()]
            if new != orig:
                edits.append((m.start(), m.end(), new))
        if not edits:
            continue
        ctx.write(f, splice_edits(t, edits))
        total += len(edits)
        try:
            touched.append(f.relative_to(ctx.wdir).as_posix())
        except ValueError:
            touched.append(f.name)
    return total, touched


def source_contains(
    ctx: FixContext,
    rx: re.Pattern[str],
    *,
    exts: tuple[str, ...] = (".tex", ".ltx", ".sty", ".cls"),
    masked: bool = True,
) -> bool:
    """判断工程源码树内是否存在匹配。"""
    for f in ctx.tex_files(exts):
        t = ctx.read(f)
        if not t:
            continue
        hay = visible_tex(t) if masked else t
        if rx.search(hay) is not None:
            return True
    return False


def inject_before_doc(
    ctx: FixContext, block: str, *, sentinel: str
) -> tuple[bool, str]:
    r"""在主文件 ``\begin{document}`` 前幂等注入 ``block``。"""
    mp = ctx.main_path()
    text = ctx.read(mp)
    if text is None or sentinel in text:
        return False, ""
    vis = visible_tex(text)
    m = _BEGIN_DOC_RX.search(vis)
    if m is None:
        return False, ""
    tagged = f"% {sentinel}\n{block}" if sentinel not in block else block
    if not tagged.endswith("\n"):
        tagged += "\n"
    new_text = text[: m.start()] + tagged + text[m.start() :]
    ctx.write(mp, new_text)
    return True, f"injected {sentinel}"


def install_via_engine(
    ctx: FixContext,
    eng: Engine,
    candidates: Sequence[str],
    *,
    font_related: bool = False,
) -> FixActionResult:
    """经 ``eng.install_file`` 顺序尝试安装候选文件名，并用 ``probe_file`` 复核。"""
    for name in candidates:
        if not name:
            continue
        inst = eng.install_file(name)
        ok, pkg = inst if isinstance(inst, tuple) else (bool(inst), None)
        if not ok:
            continue
        if font_related:
            eng.rebuild_fontmaps()
        tag = pkg or name
        if tag not in ctx.installed:
            ctx.installed.append(tag)
        still_present = eng.probe_file(name) is not None
        detail = f"installed {tag} for {name}" + (
            "" if still_present else " (unprobed)"
        )
        return FixActionResult(applied=True, detail=detail, needs_pass=True)
    return _NOT_APPLIED


def run_tool_in_wdir(
    ctx: FixContext,
    cmd: Sequence[str],
    *,
    timeout: float = 60.0,
) -> tuple[int, str, bool]:
    """在 ``ctx.wdir`` 下安全执行外部辅助工具（``biber``/``gs`` 等）。"""
    exe = find_tool(cmd[0])
    if exe is None:
        return -1, "", False
    env = child_env(os.environ)
    env["openout_any"] = "p"
    env["openin_any"] = "p"
    r = run_process(
        [exe, *cmd[1:]],
        cwd=ctx.wdir,
        env=env,
        timeout=timeout,
    )
    out = (r.stdout or b"").decode("utf-8", errors="replace") + (
        r.stderr or b""
    ).decode("utf-8", errors="replace")
    return r.rc, out, r.timed_out
