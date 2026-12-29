r"""修复规则共用纯工具函数（``compile/fix/helpers.py``）。"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Final

from texlate.compile.fix.types import FixActionResult, FixContext
from texlate.compile.project.mask import visible_tex
from texlate.compile.project.prepare import iter_project_files
from texlate.core.fs import safe_rel
from texlate.core.sandbox import _apply_sandbox, child_env, find_tool, run_process
from texlate.core.texscan import BEGIN_DOC_RX
from texlate.core.text import apply_edits

if TYPE_CHECKING:
    import re
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

    from texlate.compile.engine.base import Engine

__all__ = [
    "_NOT_APPLIED",
    "_SUPPORT_EXTS",
    "_copy_into",
    "_cwd",
    "_find_by_name",
    "_ok",
    "_purge",
    "_res",
    "inject_before_doc",
    "install_via_engine",
    "live_matches",
    "rewrite_tree",
    "run_tool_in_wdir",
    "safe_wdir_target",
    "source_contains",
]

_NOT_APPLIED: Final = FixActionResult(applied=False)
_SUPPORT_EXTS: Final = frozenset(
    {".sty", ".cls", ".bst", ".def", ".clo", ".cfg", ".fd"}
)


def _res(ok: bool, detail: str = "", *, needs_pass: bool = False) -> FixActionResult:  # noqa: FBT001 -- 规则结果紧凑构造助手
    return FixActionResult(applied=ok, detail=detail, needs_pass=needs_pass)


def _ok(detail: str = "", *, needs_pass: bool = False) -> FixActionResult:
    return FixActionResult(applied=True, detail=detail, needs_pass=needs_pass)


def _cwd(ctx: FixContext) -> Path:
    return ctx.main_path().parent


def _find_by_name(ctx: FixContext, name: str, *, casefold: bool = False) -> list[Path]:
    key = name.casefold() if casefold else name
    out: list[Path] = []
    for p in iter_project_files(ctx.wdir, None):
        pn = p.name.casefold() if casefold else p.name
        if pn == key:
            out.append(p)
    return out


def _copy_into(ctx: FixContext, src: Path, rel: str) -> bool:
    dest = safe_wdir_target(_cwd(ctx), rel) or safe_wdir_target(ctx.wdir, rel)
    if dest is None or dest.exists():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    ctx.modified_files.add(dest)
    return True


def _purge(ctx: FixContext, exts: frozenset[str]) -> list[str]:
    gone: list[str] = []
    for p in iter_project_files(ctx.wdir, exts):
        try:
            p.unlink()
        except OSError:
            continue
        gone.append(p.name)
    return gone


def safe_wdir_target(base: Path, raw_rel: str) -> Path | None:
    """将相对路径解析到 ``base`` 内，防目录穿越、反斜杠/盘符与软链逃逸。"""
    rel = safe_rel(raw_rel)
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
            new = m.expand(repl) if isinstance(repl, str) else repl(m)
            orig = t[m.start() : m.end()]
            if new != orig:
                edits.append((m.start(), m.end(), new))
        if not edits:
            continue
        ctx.write(f, apply_edits(t, edits))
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
    m = BEGIN_DOC_RX.search(vis)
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
        if not eng.install_file(name, font_related=font_related):
            continue
        if name not in ctx.installed:
            ctx.installed.append(name)
        still_present = eng.probe_file(name) is not None
        detail = f"installed {name}" + ("" if still_present else " (unprobed)")
        return FixActionResult(applied=True, detail=detail, needs_pass=True)
    return _NOT_APPLIED


def run_tool_in_wdir(  # noqa: PLR0913 -- 工具执行上下文参数面
    ctx: FixContext,
    cmd: Sequence[str],
    *,
    timeout: float = 60.0,
    cwd: Path | None = None,
    sandbox: bool = False,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str, bool]:
    """在工作目录下安全执行外部辅助工具（``biber``/``gs`` 等），按需启用沙箱。"""
    exe = find_tool(cmd[0])
    if exe is None:
        return -1, "", False
    run_cwd = cwd or ctx.wdir
    env = child_env(extra_env)
    argv = [exe, *cmd[1:]]
    if sandbox:
        argv, _mode = _apply_sandbox(
            argv,
            root=ctx.wdir,
            out=run_cwd,
            env=env,
            enabled=True,
            allow_net=False,
        )
    rc, out, _sec, timed_out = run_process(
        argv,
        cwd=run_cwd,
        env=env,
        timeout=timeout,
    )
    return (rc if rc is not None else -1), out, bool(timed_out)
