r"""两态静态引擎路由（仅扫顶层 ``main`` + 保守条件守卫 + 运行时 Gate G2 秒切）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.contracts import UNICODE_ENGINE_PKG_RX, visible_tex
from texlate.compile.engine.hjfy import HjfyPdflatexEngine
from texlate.compile.engine.xelatex import InjectRejectError, XelatexEngine
from texlate.compile.project.graph import MAIN_TEX_SUFFIXES, ProjectGraph
from texlate.compile.project.layout import apply_shared_layout, inject_anchor_preamble
from texlate.compile.project.mainfile import find_main_tex
from texlate.compile.project.preamble import PreamblePatcher, find_docclass_ends
from texlate.compile.project.prepare import iter_project_files, read_tex_safe
from texlate.core.fs import safe_is_file, safe_resolve
from texlate.core.texscan import dead_tail_view

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.compile.engine.base import Engine

__all__ = [
    "ENGINE_NAMES",
    "UNICODE_ENGINE_PKG_RX",
    "RouteDecision",
    "detect_unicode_pkg",
    "engine_for",
    "prepare_build",
    "route_project",
]

ENGINE_NAMES: Final[tuple[str, ...]] = ("auto", "hjfy-pdflatex", "xelatex")

_ENGINE_COND_GUARD_RX: Final = re.compile(
    r"\\(?:if(?:xetex|XeTeX|luatex|LuaTeX|pdftex|PDFTeX|pdf|tutex|TUTeX"
    r"|xetexorluatex|XeTeXorLuaTeX)\b"
    r"|sys_if_engine_|(?:xetex|luatex|pdftex)_if_engine"
    r"|if(?:defined|csname)\s*\\?(?:XeTeX|luatex|directlua))"
)


def detect_unicode_pkg(vis: str) -> str | None:
    """在遮蔽视图上探测顶层无条件 Unicode 宏包；前置若存在引擎条件则保守交由运行时 Gate G2。"""
    live = dead_tail_view(vis)
    m = UNICODE_ENGINE_PKG_RX.search(live)
    if m is None:
        return None
    if _ENGINE_COND_GUARD_RX.search(live[: m.start()]):
        return None
    return m.group(0).strip()[:60]


def _checked_rel(resolved_root: Path, cand: Path) -> tuple[Path, str] | None:
    rp = safe_resolve(cand)
    if rp is None or not safe_is_file(rp) or not rp.is_relative_to(resolved_root):
        return None
    return rp, rp.relative_to(resolved_root).as_posix()


def _find_unicode_hit(root: Path, main_rel: str | None) -> tuple[str, str] | None:
    """仅扫校验边界内的顶层主文档，无主文档时回落扫 ``.tex/.ltx``。"""
    resolved_root = safe_resolve(root)
    if resolved_root is None:
        return None
    checked: tuple[Path, str] | None = None
    if main_rel:
        checked = _checked_rel(resolved_root, resolved_root / main_rel)
    if checked is None:
        main_path = find_main_tex(root)
        if main_path is not None:
            checked = _checked_rel(resolved_root, main_path)
    if checked is not None:
        rp, rel = checked
        raw = read_tex_safe(rp)
        tok = detect_unicode_pkg(visible_tex(raw)) if raw is not None else None
        return (rel, tok) if tok is not None else None
    for path in sorted(iter_project_files(root, set(MAIN_TEX_SUFFIXES))):
        item = _checked_rel(resolved_root, path)
        if item is None:
            continue
        raw = read_tex_safe(item[0])
        tok = detect_unicode_pkg(visible_tex(raw)) if raw is not None else None
        if tok is not None:
            return item[1], tok
    return None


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
    main_rel: str | None = None,
) -> RouteDecision:
    """极简两态静态路由：仅扫顶层主文档 Unicode 宏包，其余默认 ``hjfy-pdflatex`` 优先（运行时 Gate G2 秒切）。"""
    if prefer not in ENGINE_NAMES:
        msg = f"unsupported engine preference: {prefer!r} (expected one of {sorted(ENGINE_NAMES)})"
        raise ValueError(msg)
    if prefer == "xelatex":
        return RouteDecision(
            engines=("xelatex", "hjfy-pdflatex") if hjfy_enabled else ("xelatex",),
            reasons=("explicit prefer=xelatex",),
        )
    if prefer == "hjfy-pdflatex":
        if not hjfy_enabled:
            return RouteDecision(
                engines=("xelatex",),
                reasons=("hjfy disabled; falling back to xelatex",),
            )
        return RouteDecision(
            engines=("hjfy-pdflatex", "xelatex"),
            reasons=("explicit prefer=hjfy-pdflatex",),
        )

    hit = _find_unicode_hit(root, main_rel)
    if hit is not None:
        hit_file, hit_tok = hit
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


def _reject_if_latex209(root: Path, main_rel: str) -> None:
    main_path = root / main_rel
    graph = ProjectGraph(root, main_path)
    main_text = graph.read(main_path)
    if main_text is None:
        return
    hits = find_docclass_ends(main_text, vis=graph.visible(main_path))
    if hits:
        if all(cmd == "documentstyle" for _pos, _ln, cmd in hits):
            raise InjectRejectError(reason="latex209")
        return
    for hop, _pos in PreamblePatcher(graph).find_preamble_hops(main_path):
        sub = graph.read(hop)
        if sub is None:
            continue
        sub_hits = find_docclass_ends(sub, vis=graph.visible(hop))
        if not sub_hits:
            continue
        if all(cmd == "documentstyle" for _pos, _ln, cmd in sub_hits):
            raise InjectRejectError(reason="latex209")
        return


def prepare_build(  # noqa: PLR0913 -- 构建准备总入口独立开关面
    root: Path,
    main_rel: str,
    engine_name: str = "hjfy-pdflatex",
    *,
    expect_cjk: bool = True,
    apply_layout: bool = True,
    seq_marks: bool = False,
    target_lang: str | None = None,
) -> dict[str, object]:
    """统一构建期准备入口：校验不可升级 LaTeX 2.09 + 引擎专属 ``prepare`` + 共享布局与锚点导言注入。"""
    _reject_if_latex209(root, main_rel)
    eng_kwargs: dict[str, Any] = {}
    if engine_name == "hjfy-pdflatex" and target_lang is not None:
        eng_kwargs["target_lang"] = target_lang
    eng = engine_for(engine_name, **eng_kwargs)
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
