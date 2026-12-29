r"""LaTeX 2.09 选项分派与随源 ``ds@`` 桥接路由。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from texlate.compile.latex209.tables import (
    _DS_AT_RE,
    _GLOB_SAFE_RE,
    _INCOMPAT_PKGS,
    _KERNEL_OPTS,
    _PKG_OPTS,
)
from texlate.compile.project.mask import visible_tex
from texlate.core.encoding import decode_tex
from texlate.core.fs import is_tar_disguised

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.compile.latex209.tables import _ClassSpec


def _split_opts(optspan: str | None) -> list[str]:
    if not optspan:
        return []
    compact = "".join(c for c in optspan if not c.isspace())
    return [o for o in compact.split(",") if o]


def _ships_style(root: Path | None, name: str) -> bool:
    if root is None or ".." in name or not _GLOB_SAFE_RE.fullmatch(name):
        return False
    return any(root.rglob(f"{name}.sty"))


def _uses_ds_at(root: Path | None, cls: str) -> bool:
    if root is None or ".." in cls or not _GLOB_SAFE_RE.fullmatch(cls):
        return False
    for cand in root.rglob(f"{cls}.*"):
        if cand.suffix not in {".sty", ".cls"}:
            continue
        try:
            blob = cand.read_bytes()
        except OSError:
            continue
        if is_tar_disguised(blob):
            continue
        if _DS_AT_RE.search(visible_tex(decode_tex(blob))):
            return True
    return False


def _style209_path(root: Path | None, cls: str) -> str | None:
    if root is None or ".." in cls or not _GLOB_SAFE_RE.fullmatch(cls):
        return None
    for cand in sorted(
        (c for c in root.rglob(f"{cls}.sty") if c.is_file()),
        key=lambda c: (len(c.relative_to(root).parts), str(c)),
    ):
        try:
            blob = cand.read_bytes()
        except OSError:
            continue
        if is_tar_disguised(blob):
            continue
        return cand.relative_to(root).as_posix()
    return None


def _ds_at_bridge(cls: str, sty_rel: str, opts: list[str]) -> str:
    safe_opts = [o for o in opts if _GLOB_SAFE_RE.fullmatch(o)]
    bare = f"\\input{{{cls}.sty}}"
    if sty_rel == f"{cls}.sty":
        load = bare
    else:
        rel = f"\\input{{{sty_rel}}}"
        load = (
            f"\\IfFileExists{{{cls}.sty}}{{{bare}}}"
            f"{{\\IfFileExists{{{sty_rel}}}{{{rel}}}{{{bare}}}}}"
        )
    return (
        "% texlate: LaTeX 2.09 ds@ bridge —— 随源 documentstyle 当 2e 样式装载\n"
        "\\makeatletter\n"
        "\\def\\@options{\\@for\\@tempa:="
        + ",".join(safe_opts)
        + "\\do{\\@ifundefined{ds@\\@tempa}"
        "{\\IfFileExists{\\@tempa.sty}{\\input{\\@tempa.sty}}{}}"
        "{\\@nameuse{ds@\\@tempa}}}\\gdef\\@options{}}\n"
        # 须同时放开 \@ifdefinable 与自恢复体 \@rc@ifdefinable
        "\\let\\@ifdefinable@orig\\@ifdefinable\n"
        "\\let\\@rc@ifdefinable@orig\\@rc@ifdefinable\n"
        "\\def\\@ifdefinable#1#2{#2}\\def\\@rc@ifdefinable#1#2{#2}\n"
        + load
        + "\n\\@options\n"
        "\\let\\@ifdefinable\\@ifdefinable@orig\n"
        "\\let\\@rc@ifdefinable\\@rc@ifdefinable@orig\n"
        "\\makeatother"
    )


def _route_opts(
    opts: list[str], spec: _ClassSpec | None, root: Path | None, target: str
) -> tuple[list[str], list[str], list[str], list[str]]:
    incompat = _INCOMPAT_PKGS.get(target, frozenset())
    cls_opts: list[str] = []
    pkg_opts: list[str] = []
    shipped: list[str] = []
    stripped: list[str] = []
    for opt in opts:
        o = spec.rename.get(opt, opt) if spec is not None else opt
        if o in incompat:
            stripped.append(o)
        elif o in _KERNEL_OPTS or (spec is not None and o in spec.options):
            cls_opts.append(o)
        elif o in _PKG_OPTS or _ships_style(root, o):
            pkg_opts.append(o)
            if o not in _PKG_OPTS:
                shipped.append(o)
        else:
            cls_opts.append(o)
    return cls_opts, pkg_opts, shipped, stripped
