r"""LaTeX 2.09 ``\documentstyle`` → LaTeX2e ``\documentclass`` 极简升级器。"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

from texlate.compile.contracts import visible_tex
from texlate.core.sandbox import child_env, run_process
from texlate.core.texscan import DOCSTYLE_DECL_RX, DOCSTYLE_RX, iter_depth0

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["COMPAT_SHIM", "KERNEL_OPTS", "upgrade_209"]

_GLOB_SAFE_RE: Final = re.compile(r"[A-Za-z0-9_.+-]+")
KERNEL_OPTS: Final[frozenset[str]] = frozenset(
    {
        "10pt",
        "11pt",
        "12pt",
        "letterpaper",
        "legalpaper",
        "executivepaper",
        "a4paper",
        "a5paper",
        "b5paper",
        "landscape",
        "oneside",
        "twoside",
        "onecolumn",
        "twocolumn",
        "draft",
        "final",
        "fleqn",
        "leqno",
        "titlepage",
        "notitlepage",
        "openany",
        "openright",
        "openbib",
        "clock",
        "slide",
    }
)


class _ClassSpec(NamedTuple):
    target: str
    options: frozenset[str] = frozenset()
    rename: Mapping[str, str] = {}


_CLASS_MAP: Final[dict[str, _ClassSpec]] = {
    "revtex": _ClassSpec(
        "revtex4-2",
        options=frozenset({"preprint", "showkeys"}),
        rename={"tighten": "tightenlines", "floats": "floatfix"},
    ),
    "mn": _ClassSpec("mnras"),
    "jpsj": _ClassSpec("jpsj2"),
    "elsart": _ClassSpec("elsarticle"),
}
_PKG_OPTS: Final[frozenset[str]] = frozenset(
    {
        "epsf",
        "epsfig",
        "psfig",
        "graphicx",
        "graphics",
        "color",
        "pstricks",
        "rotate",
        "amsmath",
        "amstex",
        "amssym",
        "amssymb",
        "amsfonts",
        "amsthm",
        "natbib",
        "cite",
        "mcite",
        "multicol",
        "array",
        "tabularx",
        "multirow",
        "verbatim",
        "subfigure",
        "longtable",
        "float",
        "url",
        "ifthen",
        "calc",
        "latexsym",
        "showkeys",
        "fullpage",
        "times",
        "mathptm",
        "mathptmx",
        "rotating",
        "a4wide",
    }
)
_INCOMPAT_PKGS: Final[dict[str, frozenset[str]]] = {
    "revtex4-2": frozenset({"cite", "mcite", "multicol"}),
}
_DS_AT_CLASSES: Final[frozenset[str]] = frozenset({"ias", "jaa", "julie"})

COMPAT_SHIM: Final[str] = r"""% texlate: LaTeX 2.09 compatibility shim
\usepackage{latexsym}
\providecommand{\vruleheight}{\vrule height}
\providecommand{\tightenlines}{}
\ifx\footheight\undefined\newlength{\footheight}\fi
\makeatletter
\@ifundefined{rm}{\DeclareOldFontCommand{\rm}{\normalfont\rmfamily}{\mathrm}}{}
\@ifundefined{sf}{\DeclareOldFontCommand{\sf}{\normalfont\sffamily}{\mathsf}}{}
\@ifundefined{tt}{\DeclareOldFontCommand{\tt}{\normalfont\ttfamily}{\mathtt}}{}
\@ifundefined{bf}{\DeclareOldFontCommand{\bf}{\normalfont\bfseries}{\mathbf}}{}
\@ifundefined{it}{\DeclareOldFontCommand{\it}{\normalfont\itshape}{\mathit}}{}
\@ifundefined{sl}{\DeclareOldFontCommand{\sl}{\normalfont\slshape}{\@nomath\sl}}{}
\@ifundefined{sc}{\DeclareOldFontCommand{\sc}{\normalfont\scshape}{\@nomath\sc}}{}
\@ifundefined{cal}{\DeclareSymbolFontAlphabet{\cal}{symbols}}{}
\makeatother"""

_PRE_CLASS_SHIM: Final[str] = r"""% texlate: LaTeX 2.09 kernel registers (pre-class)
\makeatletter
\@ifundefined{@maxsep}{\newdimen\@maxsep}{}
\@ifundefined{@dblmaxsep}{\newdimen\@dblmaxsep}{}
\makeatother"""

_MULTICOLS_SHIM: Final[
    str
] = r"""% texlate: multicol incompatible with target class — env passthrough
\makeatletter
\ifx\multicols\@undefined
\newenvironment{multicols}[1]{}{}
\newenvironment{multicols*}[1]{}{}
\fi
\makeatother"""

_REVTEX209_SHIM: Final[str] = (
    "% texlate: revtex 2.09 surface polyfill (revtex4-2 deletes the 209 surface)\n"
    "\\makeatletter\n"
    "\\@ifundefined{frontmatter@init}{}{\\frontmatter@init\\let\\frontmatter@init\\relax}\n"
    "\\providecommand{\\twocolumn}[1][]{#1}\n"
    "\\@ifundefined{@makecol}"
    "{\\def\\@makecol{\\setbox\\@outputbox\\vbox{\\unvbox\\@cclv}}}{}\n"
    "\\AtBeginDocument{\\long\\def\\pacs#1{\\par\\noindent\\textbf{PACS:} #1\\par}}\n"
    "\\providecommand{\\wideabs}[1]{#1}\n"
    "\\@ifundefined{abstract}{\\def\\abstract{\\par}}{}\n"
    "\\@ifundefined{endabstract}{\\def\\endabstract{\\par}}{}\n"
    "\\@ifundefined{frontmatter@maketitle}{}{\\appdef\\frontmatter@maketitle{\\@ifundefined{abstract}{\\gdef\\abstract{\\par}}{}\\@ifundefined{endabstract}{\\gdef\\endabstract{\\par}}{}}}\n"
    "\\@ifundefined{maketitle}{}{\\appdef\\maketitle{\\@ifundefined{abstract}{\\gdef\\abstract{\\par}}{}\\@ifundefined{endabstract}{\\gdef\\endabstract{\\par}}{}}}\n"
    "\\makeatother"
)


def _split_opts(optspan: str | None) -> list[str]:
    if not optspan:
        return []
    return [o for o in "".join(c for c in optspan if not c.isspace()).split(",") if o]


def _ships_style(root: Path | None, name: str) -> bool:
    return (
        root is not None
        and ".." not in name
        and _GLOB_SAFE_RE.fullmatch(name) is not None
        and any(root.rglob(f"{name}.sty"))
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
        elif o in KERNEL_OPTS or (spec is not None and o in spec.options):
            cls_opts.append(o)
        elif o in _PKG_OPTS or _ships_style(root, o):
            pkg_opts.append(o)
            if o not in _PKG_OPTS:
                shipped.append(o)
        else:
            cls_opts.append(o)
    return cls_opts, pkg_opts, shipped, stripped


def _target_resolvable(root: Path | None, target: str) -> bool:
    # kpsewhich 缺席/探测失败时 fail-open
    if (
        root is not None
        and ".." not in target
        and _GLOB_SAFE_RE.fullmatch(target) is not None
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


def upgrade_209(tex: str, *, root: Path | None = None) -> tuple[str, dict]:
    r"""将首个深度 0 ``\documentstyle`` 升级为 LaTeX2e 形态并返回 ``(new_tex, info)``。"""
    vis = visible_tex(tex)
    m = next(iter_depth0(DOCSTYLE_DECL_RX, vis), None)
    if m is None:
        if next(iter_depth0(DOCSTYLE_RX, vis), None) is not None:
            return tex, {"status": "reject", "reason": "latex209_no_decl"}
        return tex, {"status": "no-docstyle"}
    cls = m.group(2).strip()
    if not cls:
        return tex, {"status": "no-docstyle"}
    if cls in _DS_AT_CLASSES:
        return tex, {"status": "reject", "reason": "latex209_ds_at", "class": cls}
    spec = _CLASS_MAP.get(cls)
    target = spec.target if spec is not None else cls
    if target != cls and not _target_resolvable(root, target):
        return tex, {
            "status": "reject",
            "reason": "latex209_no_target",
            "class": cls,
            "target": target,
        }
    cls_opts, pkg_opts, shipped, stripped = _route_opts(
        _split_opts(m.group(1)), spec, root, target
    )
    lines = [
        _PRE_CLASS_SHIM,
        f"\\documentclass[{','.join(cls_opts)}]{{{target}}}"
        if cls_opts
        else f"\\documentclass{{{target}}}",
        COMPAT_SHIM,
    ]
    if target == "revtex4-2":
        lines.append(_REVTEX209_SHIM)
    if "multicol" in stripped:
        lines.append(_MULTICOLS_SHIM)
    if pkg_opts:
        lines.append("\\usepackage{" + ",".join(pkg_opts) + "}")
    new_tex = tex[: m.start()] + "\n".join(lines) + tex[m.end() :]
    for dm in reversed([*DOCSTYLE_RX.finditer(visible_tex(new_tex))]):
        new_tex = new_tex[: dm.start()] + "\\documentclass" + new_tex[dm.end() :]
    return new_tex, {
        "status": "converted",
        "orig": tex[m.start() : m.end()],
        "class": cls,
        "target": target,
        "class_opts": cls_opts,
        "pkg_opts": pkg_opts,
        "shipped": shipped,
        "stripped": stripped,
    }
