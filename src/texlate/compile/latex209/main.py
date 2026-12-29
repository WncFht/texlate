r"""LaTeX 2.09 ``\documentstyle`` → LaTeX2e 升级编排。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from texlate.compile.latex209.math import _fix_math_209
from texlate.compile.latex209.route import (
    _ds_at_bridge,
    _route_opts,
    _split_opts,
    _style209_path,
    _uses_ds_at,
)
from texlate.compile.latex209.shim import (
    _MULTICOLS_SHIM,
    _PRE_CLASS_SHIM,
    _REVTEX209_SHIM,
    COMPAT_SHIM,
)
from texlate.compile.latex209.tables import (
    _CLASS_MAP,
    _DS_AT_CLASSES,
    _GLOB_SAFE_RE,
    _KERNEL_OPTS,
    _STD_CLASSES,
    _TOPSKIP_ASSIGN_RE,
)
from texlate.compile.project.mask import visible_tex
from texlate.core.sandbox import child_env, run_process
from texlate.core.texscan import (
    DOCSTYLE_DECL_RX,
    DOCSTYLE_RX,
    iter_depth0,
)

if TYPE_CHECKING:
    import re


def _target_resolvable(root: Path | None, target: str) -> bool:
    # kpsewhich 缺席/探测失败时 fail-open
    if (
        root is not None
        and _GLOB_SAFE_RE.fullmatch(target)
        and any(root.rglob(f"{target}.cls"))
    ):
        return True
    kpse = shutil.which("kpsewhich")
    if kpse is None:
        return True
    try:
        rc, out, _secs, timed_out = run_process(
            [kpse, "--", f"{target}.cls"],
            cwd=root if root is not None else Path.cwd(),
            env=child_env(),
            timeout=15.0,
            merge_stderr=False,
        )
    except OSError:
        return True
    if rc is None or timed_out:
        return True
    return rc == 0 and bool(out.strip())


def _drop_topskip_assigns(tex: str) -> tuple[str, int]:
    # 仅删语句首位的活赋值，保留 = \topskip / \ifdim\topskip 等读用
    vis = visible_tex(tex)
    hits = [
        m
        for m in iter_depth0(_TOPSKIP_ASSIGN_RE, vis)
        if not (prefix := vis[: m.start()].rstrip(" \t")) or prefix[-1] in "\n};"
    ]
    for m in reversed(hits):
        tex = tex[: m.start()] + tex[m.end() :]
    return tex, len(hits)


def _primary_docstyle(vis: str) -> re.Match[str] | None:
    return next(iter_depth0(DOCSTYLE_DECL_RX, vis), None)


def upgrade_209(  # noqa: C901, PLR0912 -- 守卫链与 shim 分派
    tex: str, *, root: Path | None = None
) -> tuple[str, dict]:
    r"""将首个深度 0 ``\documentstyle`` 升级为 LaTeX2e 形态并返回 ``(new_tex, info)``。"""
    vis = visible_tex(tex)
    m = _primary_docstyle(vis)
    if m is None:
        if next(iter_depth0(DOCSTYLE_RX, vis), None) is not None:
            return tex, {"status": "reject", "reason": "latex209_no_decl"}
        return tex, {"status": "no-docstyle"}
    cls = m.group(2).strip()
    if not cls:
        return tex, {"status": "no-docstyle"}
    sty_rel: str | None = None
    if cls not in _CLASS_MAP and cls not in _STD_CLASSES:
        sty_rel = _style209_path(root, cls)
    if sty_rel is None and (
        cls in _DS_AT_CLASSES
        or (
            cls not in _CLASS_MAP and cls not in _STD_CLASSES and _uses_ds_at(root, cls)
        )
    ):
        return tex, {
            "status": "reject",
            "reason": "latex209_ds_at",
            "class": cls,
        }
    opts = _split_opts(m.group(1))
    if sty_rel is not None:
        spec = None
        target = "article"
        cls_opts = [o for o in opts if o in _KERNEL_OPTS]
        pkg_opts: list[str] = []
        shipped: list[str] = []
        stripped: list[str] = []
    else:
        spec = _CLASS_MAP.get(cls)
        target = spec.target if spec is not None else cls
        if target != cls and not _target_resolvable(root, target):
            return tex, {
                "status": "reject",
                "reason": "latex209_no_target",
                "class": cls,
                "target": target,
            }
        cls_opts, pkg_opts, shipped, stripped = _route_opts(opts, spec, root, target)
    lines = [
        _PRE_CLASS_SHIM,
        f"\\documentclass[{','.join(cls_opts)}]{{{target}}}"
        if cls_opts
        else f"\\documentclass{{{target}}}",
        COMPAT_SHIM,
    ]
    if sty_rel is not None:
        lines.append(_ds_at_bridge(cls, sty_rel, opts))
    if target == "revtex4-2":
        lines.append(_REVTEX209_SHIM)
    if "multicol" in stripped:
        lines.append(_MULTICOLS_SHIM)
    if pkg_opts:
        # COMPAT_SHIM 须先于路由出的 \usepackage 加载
        lines.append("\\usepackage{" + ",".join(pkg_opts) + "}")
    new_tex = tex[: m.start()] + "\n".join(lines) + tex[m.end() :]
    vis2 = visible_tex(new_tex)
    for dm in reversed([*DOCSTYLE_RX.finditer(vis2)]):
        new_tex = new_tex[: dm.start()] + "\\documentclass" + new_tex[dm.end() :]
    dropped_topskip = 0
    if target == "revtex4-2":
        # ltxgrid 不容运行期改写 \topskip（会导致 \clearpage 死循环）
        new_tex, dropped_topskip = _drop_topskip_assigns(new_tex)
    new_tex, math_switch_fixed, math_cite_wrapped = _fix_math_209(new_tex)
    return new_tex, {
        "status": "converted",
        "orig": tex[m.start() : m.end()],
        "class": cls,
        "target": target,
        "ds_bridge": sty_rel is not None,
        "bridge_sty": sty_rel,
        "class_opts": cls_opts,
        "pkg_opts": pkg_opts,
        "shipped": shipped,
        "stripped": stripped,
        "topskip_dropped": dropped_topskip,
        "math_switch_fixed": math_switch_fixed,
        "math_cite_wrapped": math_cite_wrapped,
    }
