r"""极简两态静态引擎路由（``compile/engine/route.py``）。

- 显式指定 ``prefer in ("hjfy-pdflatex", "xelatex")``：首选指定引擎，另一引擎作兜底；
- 扫描全树 ``.tex/.ltx/.sty/.cls``（``visible_tex`` 遮蔽视图）：
  - 命中 ``UNICODE_ENGINE_PKG_RX``（``fontspec``/``unicode-math``/``xeCJK``/
    ``polyglossia``/``xunicode``/``xltxtra``/``\set*font``）→ ``("xelatex",)``；
  - 其余默认 ``("hjfy-pdflatex", "xelatex")``（``hjfy_enabled=False`` 时退回
    ``("xelatex",)``）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from texlate.compile._docseams import find_docclass_ends
from texlate.compile.engine.hjfy import HjfyPdflatexEngine
from texlate.compile.engine.xelatex import InjectRejectError, XelatexEngine
from texlate.compile.layout import apply_shared_layout, inject_anchor_preamble
from texlate.compile.mask import visible_tex
from texlate.compile.prepare import iter_project_files, read_tex_safe

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.compile.engine.base import Engine

__all__ = [
    "ENGINE_NAMES",
    "UNICODE_ENGINE_PKG_RX",
    "RouteDecision",
    "engine_for",
    "prepare_build",
    "route_project",
]

ENGINE_NAMES: Final[tuple[str, ...]] = ("auto", "hjfy-pdflatex", "xelatex")

UNICODE_ENGINE_PKG_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage|LoadClass)\s*(?:\[[^\]]*\])?\s*"
    r"\{[^}]*\b(?:fontspec|unicode-math|xeCJK|polyglossia|xunicode|xltxtra|luatexja)\b"
    r"|\\set(?:main|sans|mono|CJK\w*)font\b"
)

_ROUTE_SUFFIXES: Final = frozenset({".tex", ".ltx", ".sty", ".cls"})


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """静态引擎路由结论。"""

    engines: tuple[str, ...]
    reasons: tuple[str, ...] = ()
    requires_xetex: bool = False
    reject: str | None = None


def route_project(
    root: Path,
    *,
    prefer: str = "auto",
    hjfy_enabled: bool = True,
) -> RouteDecision:
    """极简两态静态路由：原生 Unicode 宏包走 ``xelatex``，其余默认 ``hjfy-pdflatex`` 优先。"""
    if prefer not in ENGINE_NAMES:
        msg = f"unsupported engine preference: {prefer!r} (expected one of {sorted(ENGINE_NAMES)})"
        raise ValueError(msg)
    if prefer == "xelatex":
        return RouteDecision(
            engines=("xelatex", "hjfy-pdflatex") if hjfy_enabled else ("xelatex",),
            reasons=("explicit prefer=xelatex",),
        )
    if prefer == "hjfy-pdflatex":
        return RouteDecision(
            engines=("hjfy-pdflatex", "xelatex"),
            reasons=("explicit prefer=hjfy-pdflatex",),
        )

    hit_file: str | None = None
    hit_tok: str | None = None
    for path in sorted(iter_project_files(root, _ROUTE_SUFFIXES)):
        text = read_tex_safe(path)
        if text is None:
            continue
        m = UNICODE_ENGINE_PKG_RX.search(visible_tex(text))
        if m is not None:
            hit_file = path.relative_to(root).as_posix()
            hit_tok = m.group(0).strip()[:60]
            break

    if hit_file is not None:
        return RouteDecision(
            engines=("xelatex",),
            reasons=(f"{hit_file} requires XeTeX/Unicode ({hit_tok})",),
            requires_xetex=True,
        )
    if hjfy_enabled:
        return RouteDecision(
            engines=("hjfy-pdflatex", "xelatex"),
            reasons=("default primary hjfy-pdflatex with xelatex fallback",),
        )
    return RouteDecision(
        engines=("xelatex",),
        reasons=("hjfy disabled; using xelatex",),
    )


def engine_for(name: str, **kwargs: Any) -> Engine:  # noqa: ANN401 -- 透传引擎构造旋钮
    """按引擎名构造实例；未知引擎名直接抛 ``ValueError``。"""
    if name == "hjfy-pdflatex":
        return HjfyPdflatexEngine(**kwargs)
    if name == "xelatex":
        return XelatexEngine(**kwargs)
    valid = [e for e in ENGINE_NAMES if e != "auto"]
    msg = f"unsupported engine: {name!r} (expected one of {valid})"
    raise ValueError(msg)


def prepare_build(  # noqa: PLR0913 -- 构建准备总入口独立开关面
    root: Path,
    main_rel: str,
    engine_name: str = "hjfy-pdflatex",
    *,
    expect_cjk: bool = True,
    apply_layout: bool = True,
    seq_marks: bool = False,
) -> dict[str, object]:
    """统一构建期准备入口：校验不可升级 LaTeX 2.09 + 引擎专属 ``prepare`` + 共享布局与锚点导言注入。"""
    main_text = read_tex_safe(root / main_rel)
    if main_text is not None:
        hits = find_docclass_ends(main_text)
        if hits and all(cmd == "documentstyle" for _pos, _ln, cmd in hits):
            raise InjectRejectError(reason="latex209")
    eng = engine_for(engine_name)
    out: dict[str, object] = {"engine": engine_name}
    out["prepare"] = eng.prepare(root, main_rel, expect_cjk=expect_cjk)
    if apply_layout:
        out["layout"] = apply_shared_layout(
            root,
            main_rel,
            expect_cjk=expect_cjk,
            engine_family=eng.family,
            seq_marks=seq_marks,
        )
    elif seq_marks:
        out["anchor_preamble"] = inject_anchor_preamble(root, main_rel)
    return out
