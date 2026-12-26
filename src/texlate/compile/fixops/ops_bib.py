r"""循环修复算子：书目再生与随源支持文件恢复（``compile/fixops/ops_bib.py``）。"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from texlate.compile.fixops._helpers import (
    rewrite_tree,
    run_tool_in_wdir,
)
from texlate.compile.fixops.ops_fs import (
    _NOT_APPLIED,
    _SUPPORT_EXTS,
    _cwd,
    _purge,
    _res,
)
from texlate.compile.prepare import iter_project_files
from texlate.core.sandbox import child_env, find_tool

if TYPE_CHECKING:
    from texlate.compile.engine.base import Engine
    from texlate.compile.fixops.types import FixActionResult, FixContext


# ================================================================ G. 书目与支持文件恢复
def restore_support_from_src(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """错误站点指向被意外改动的支持件（``.sty/.cls/...``）→ 从只读 ``base/`` 恢复。"""
    _ = (eng, payload)
    if ctx.src_dir is None or ctx.last_log is None:
        return _NOT_APPLIED
    restored: list[str] = []
    for frame in ctx.last_log.site_frames(inclusive=True):
        p = Path(frame)
        if p.suffix.lower() not in _SUPPORT_EXTS:
            continue
        cur = p if p.is_absolute() else (_cwd(ctx) / p)
        try:
            rel = cur.resolve().relative_to(ctx.wdir.resolve())
        except (OSError, ValueError):
            continue
        src = ctx.src_dir / rel
        if src.is_file() and cur.is_file() and src.read_bytes() != cur.read_bytes():
            shutil.copyfile(src, cur)
            ctx.invalidate(cur)
            restored.append(rel.as_posix())
    return _res(bool(restored), f"restored from base: {', '.join(restored)}")


def _run_biber_all(ctx: FixContext) -> FixActionResult:
    if find_tool("biber") is None:
        return _NOT_APPLIED
    base_env = child_env()
    done: list[str] = []
    for bcf in sorted(iter_project_files(ctx.wdir, {".bcf"})):
        bcf_dir = bcf.parent
        extra_env = {
            key: os.pathsep.join((str(ctx.wdir), str(bcf_dir), base_env.get(key, "")))
            for key in ("BIBINPUTS", "BSTINPUTS")
        }
        rc, _out, to = run_tool_in_wdir(
            ctx,
            ["biber", bcf.stem],
            timeout=60.0,
            cwd=bcf_dir,
            sandbox=True,
            extra_env=extra_env,
        )
        if rc == 0 and not to:
            done.append(bcf.name)
    return _res(bool(done), f"biber regenerated: {', '.join(done)}", needs_pass=True)


def bbl_regen(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    """书目宏未定义且 ``.bcf`` 在场 → ``biber`` 重生 ``.bbl``。"""
    _ = (eng, payload)
    return _run_biber_all(ctx)


def bbl_version_regen(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``.bbl`` 版本过旧 → ``biber`` 重生。"""
    _ = (eng, payload)
    return _run_biber_all(ctx)


def cite_undef_aux_purge(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """未定义引用残存 → 清 ``.aux/.blg``（有 ``.bib`` 时连 ``.bbl``）并补趟。"""
    _ = (eng, payload)
    exts = {".aux", ".blg"}
    if next(iter_project_files(ctx.wdir, {".bib"}), None) is not None:
        exts.add(".bbl")
    gone = _purge(ctx, frozenset(exts))
    return _res(bool(gone), f"purged {', '.join(gone[:8])}", needs_pass=True)


def bib_backend_biber_swap(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """Biblatex ``backend=bibtex`` 遇 UTF-8 书目 → 改 ``backend=biber``。"""
    _ = (eng, payload)
    if find_tool("biber") is None:
        return _NOT_APPLIED
    n, files = rewrite_tree(
        ctx, re.compile(r"backend\s*=\s*bibtex8?\b"), "backend=biber"
    )
    return _res(
        n > 0, f"biblatex backend -> biber in {', '.join(files)}", needs_pass=True
    )
