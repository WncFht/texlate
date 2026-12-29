r"""极简两态静态引擎路由（``compile/engine/route.py``）。

- 显式指定 ``prefer in ("hjfy-pdflatex", "xelatex")``：首选指定引擎，另一引擎作兜底；
- 仅扫描主文档依赖闭包（经 ``main_rel`` 或 ``find_main_tex`` 解析的可达 ``\input``/
  ``\include`` 与实际加载的本地 ``.cls``/``.sty``），并在扫描前剥离引擎条件分支
  （``\ifxetex``/``\ifluatex``/``\ifXeTeX``/``\ifLuaTeX``/``\ifPDFTeX``/``\ifpdftex``/
  ``\sys_if_engine_*`` 等）：
  - 命中无条件 ``UNICODE_ENGINE_PKG_RX``（``fontspec``/``unicode-math``/``xeCJK``/
    ``polyglossia``/``xunicode``/``xltxtra``/``\set*font``）→ ``("xelatex",)``；
  - 其余默认 ``("hjfy-pdflatex", "xelatex")``（``hjfy_enabled=False`` 时退回
    ``("xelatex",)``），罕见动态/嵌套 ``.sty`` 报错由 G2 Gate 零重译切回 ``xelatex``。
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.engine.hjfy import HjfyPdflatexEngine
from texlate.compile.engine.xelatex import InjectRejectError, XelatexEngine
from texlate.compile.project.docseams import find_docclass_ends
from texlate.compile.project.layout import apply_shared_layout, inject_anchor_preamble
from texlate.compile.project.mainfile import (
    _MAIN_TEX_SUFFIXES,
    _resolve_input,
    find_main_tex,
)
from texlate.compile.project.mask import group_end, visible_tex
from texlate.compile.project.prepare import iter_project_files, read_tex_safe
from texlate.core.fs import safe_is_file, safe_resolve
from texlate.core.texscan import clean_decl_name, iter_input_args

if TYPE_CHECKING:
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

_ROUTE_FILE_CAP: Final = 512

#: expl3 引擎条件宏（``\sys_if_engine_xetex:T`` / ``:TF`` / ``:F`` 等）。
_EXPL3_ENGINE_IF_RX: Final = re.compile(
    r"\\(?:sys_if_engine_(?P<eng1>xetex|luatex|pdftex)"
    r"|(?P<eng2>xetex|luatex|pdftex)_if_engine)"
    r"(?::(?P<branch>TF|T|F))?(?![A-Za-z_:@])"
)

#: 经典 TeX 引擎条件起手（含 ``\ifxetex`` / ``\ifPDFTeX`` / ``\ifdefined\XeTeXversion`` 等）。
_TEX_ENGINE_IF_RX: Final = re.compile(
    r"\\(?:"
    r"(?P<non_pdf>ifxetex|ifXeTeX|ifluatex|ifLuaTeX|iftutex|ifTUTeX"
    r"|ifxetexorluatex|ifXeTeXorLuaTeX)\b"
    r"|(?P<pdf>ifpdftex|ifPDFTeX|ifpdf)\b"
    r"|(?P<def_non_pdf>ifdefined|ifdef)\s*\\(?:XeTeXrevision|XeTeXversion|luatexversion|directlua)\b"
    r"|(?P<cs_non_pdf>ifcsname)\s*(?:XeTeXrevision|XeTeXversion|luatexversion|directlua)\s*\\endcsname\b"
    r"|(?P<ifx_pdf>ifx)\s*\\(?:XeTeXrevision|XeTeXversion|luatexversion|directlua)\s*\\undefined\b"
    r")"
)

#: 声明前缀：紧贴在 ``\if*`` 前时不视为条件分支起手（避免 ``\newif\ifxetex`` 误判）。
_IF_DECL_PREFIX_RX: Final = re.compile(
    r"\\(?:newif|def|edef|gdef|xdef|let|newcommand|renewcommand|providecommand)\s*\*?\s*$"
)

#: 条件嵌套扫描 token（仅匹配条件开关与 ``\else``/``\fi``，含裸 TeX 原语 ``\if``）。
_COND_TOK_RX: Final = re.compile(r"\\(if[A-Za-z@]*|else|fi)(?![A-Za-z@])")
_NON_COND_IF_CS: Final = frozenset(
    {
        "iff",
        "ifthenelse",
        "ifboolexpr",
        "iftoggle",
        "ifbool",
        "ifstrequal",
        "ifstrempty",
        "ifcsdef",
        "ifundef",
        "ifdef",
        "ifdefstring",
        "ifdefempty",
        "ifdefvoid",
        "ifnumcomp",
        "ifdimcomp",
        "ifblank",
        "ifnotblank",
        "ifempty",
        "ifcsvoid",
        "ifdefequal",
        "ifcsstring",
        "ifcsequal",
        "ifdefmacro",
        "ifcsdim",
        "ifdefstrequal",
        "ifdimgreater",
        "ifdimless",
        "ifnumgreater",
        "ifnumless",
        "ifnumequal",
        "ifnumodd",
    }
)

#: 本地宏包/文档类依赖提取正则。
_LOCAL_DEP_RX: Final = re.compile(
    r"\\(?P<cmd>documentclass|LoadClass|LoadClassWithOptions"
    r"|usepackage|RequirePackage|RequirePackageWithOptions)\*?"
    r"\s*(?:\[[^\]]*\])?\s*\{(?P<names>[^{}]+)\}"
)


def _read_braced_arg(text: str, idx: int) -> tuple[str, int] | None:
    """跳过空白读取一个平衡花括号参数，返回 ``(内文, 闭界后位置)``。"""
    n = len(text)
    j = idx
    while j < n and text[j].isspace():
        j += 1
    if j >= n or text[j] != "{":
        return None
    end = group_end(text, j)
    if end <= j + 1 or end > n:
        return None
    return text[j + 1 : end - 1], end


def _strip_expl3_engine_ifs(text: str) -> str:
    """按 pdfTeX 求值语义剥离 expl3 引擎条件宏的非 pdfTeX 分支。"""
    out: list[str] = []
    pos = 0
    while (m := _EXPL3_ENGINE_IF_RX.search(text, pos)) is not None:
        out.append(text[pos : m.start()])
        eng = m.group("eng1") or m.group("eng2")
        branch = m.group("branch") or "T"
        is_pdftex = eng == "pdftex"
        first = _read_braced_arg(text, m.end())
        if first is None:
            out.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        arg1, end1 = first
        if branch == "TF":
            second = _read_braced_arg(text, end1)
            if second is None:
                kept = arg1 if is_pdftex else ""
                pos = end1
            else:
                kept = arg1 if is_pdftex else second[0]
                pos = second[1]
        else:
            keep = is_pdftex if branch == "T" else not is_pdftex
            kept = arg1 if keep else ""
            pos = end1
        if kept:
            out.append(_strip_expl3_engine_ifs(kept))
    out.append(text[pos:])
    return "".join(out)


def _match_tex_cond_bounds(
    text: str, start: int
) -> tuple[int | None, int | None, int | None]:
    r"""从条件起手后扫描嵌套 ``\if*``/``\else``/``\fi``，返回 ``(else_start, else_end, fi_start)``。"""
    depth = 1
    else_start: int | None = None
    else_end: int | None = None
    for tm in _COND_TOK_RX.finditer(text, start):
        tok = tm.group(1)
        if tok == "else":
            if depth == 1 and else_start is None:
                else_start, else_end = tm.start(), tm.end()
        elif tok == "fi":
            depth -= 1
            if depth == 0:
                return else_start, else_end, tm.start()
        elif tok not in _NON_COND_IF_CS and not _IF_DECL_PREFIX_RX.search(
            text[max(0, tm.start() - 32) : tm.start()]
        ):
            depth += 1
    return None, None, None


def _strip_tex_engine_ifs(text: str) -> str:
    """按 pdfTeX 求值语义剥离经典 TeX 引擎条件分支（支持嵌套）。"""
    out: list[str] = []
    pos = 0
    while True:
        m = _TEX_ENGINE_IF_RX.search(text, pos)
        if m is None:
            out.append(text[pos:])
            return "".join(out)
        if _IF_DECL_PREFIX_RX.search(text[max(0, m.start() - 32) : m.start()]):
            out.append(text[pos : m.end()])
            pos = m.end()
            continue
        else_s, else_e, fi_s = _match_tex_cond_bounds(text, m.end())
        if fi_s is None:
            out.append(text[pos : m.end()])
            pos = m.end()
            continue
        out.append(text[pos : m.start()])
        keep_then = bool(m.group("pdf") or m.group("ifx_pdf"))
        if keep_then:
            kept = text[m.end() : else_s if else_s is not None else fi_s]
        else:
            kept = text[else_e:fi_s] if else_e is not None else ""
        if kept:
            out.append(_strip_tex_engine_ifs(kept))
        pos = fi_s + 3  # 跳过 ``\fi``


def _strip_engine_conditionals(vis: str) -> str:
    """在遮蔽视图上剥离非 pdfTeX 引擎条件分支（经典 TeX + expl3）。"""
    return _strip_tex_engine_ifs(_strip_expl3_engine_ifs(vis))


def _resolve_local_dep(root: Path, decl_dir: Path, name: str, ext: str) -> Path | None:
    r"""将本地 ``\documentclass``/``\usepackage`` 名称解析为工程内 ``.cls``/``.sty``。"""
    clean = clean_decl_name(name)
    if clean is None:
        return None
    fname = clean if Path(clean).suffix else f"{clean}{ext}"
    for base in (decl_dir, root):
        cand = safe_resolve(base / fname)
        if cand is not None and safe_is_file(cand) and cand.is_relative_to(root):
            return cand
    return None


def _collect_file_deps(resolved_root: Path, cur: Path, vis: str) -> list[Path]:
    r"""收集单个文件在去引擎条件后的本地 ``\input`` 与 ``.cls``/``.sty`` 依赖。"""
    deps: list[Path] = [
        tgt
        for _im, arg in iter_input_args(vis)
        if arg is not None and (tgt := _resolve_input(resolved_root, cur.parent, arg))
    ]
    for dm in _LOCAL_DEP_RX.finditer(vis):
        cmd = dm.group("cmd")
        ext = (
            ".cls"
            if cmd in ("documentclass", "LoadClass", "LoadClassWithOptions")
            else ".sty"
        )
        deps.extend(
            tgt
            for raw_name in dm.group("names").split(",")
            if (tgt := _resolve_local_dep(resolved_root, cur.parent, raw_name, ext))
        )
    return deps


def _scan_closure_for_unicode_pkg(
    root: Path, main_path: Path
) -> tuple[str, str] | None:
    """沿主文档可达依赖闭包扫描无条件 Unicode 宏包，命中返回 ``(rel, token)``。"""
    resolved_root = root.resolve()
    start = safe_resolve(main_path)
    if (
        start is None
        or not safe_is_file(start)
        or not start.is_relative_to(resolved_root)
    ):
        return None
    seen: set[Path] = {start}
    queue: deque[Path] = deque([start])
    while queue and len(seen) <= _ROUTE_FILE_CAP:
        cur = queue.popleft()
        raw = read_tex_safe(cur)
        if raw is None:
            continue
        vis = _strip_engine_conditionals(visible_tex(raw))
        m = UNICODE_ENGINE_PKG_RX.search(vis)
        if m is not None:
            return cur.relative_to(resolved_root).as_posix(), m.group(0).strip()[:60]
        for tgt in _collect_file_deps(resolved_root, cur, vis):
            if tgt not in seen:
                seen.add(tgt)
                queue.append(tgt)
    return None


def _find_unicode_hit(root: Path, main_rel: str | None) -> tuple[str, str] | None:
    """定位主文档并扫描无条件 Unicode 宏包；无主文档时仅退回扫描 ``.tex``/``.ltx`` 片段。"""
    main_path: Path | None = None
    if main_rel:
        cand = root / main_rel
        if cand.is_file():
            main_path = cand
    if main_path is None:
        main_path = find_main_tex(root)
    if main_path is not None:
        return _scan_closure_for_unicode_pkg(root, main_path)
    for path in sorted(iter_project_files(root, set(_MAIN_TEX_SUFFIXES))):
        text = read_tex_safe(path)
        if text is None:
            continue
        m = UNICODE_ENGINE_PKG_RX.search(_strip_engine_conditionals(visible_tex(text)))
        if m is not None:
            return path.relative_to(root).as_posix(), m.group(0).strip()[:60]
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
    """极简两态静态路由：仅看主文档可达闭包与无条件 Unicode 宏包，其余默认 ``hjfy-pdflatex`` 优先。"""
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
    main_text = read_tex_safe(root / main_rel)
    if main_text is not None:
        hits = find_docclass_ends(main_text)
        if hits and all(cmd == "documentstyle" for _pos, _ln, cmd in hits):
            raise InjectRejectError(reason="latex209")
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
