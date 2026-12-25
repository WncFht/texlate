r"""全引擎共享版式增强层（Clean-Slate ``compile/layout.py``）。

完全引擎无关（零 ``\XeTeXversion`` / ``\Umathcode`` 依赖），供
``hjfy-pdflatex`` 与 ``xelatex`` 100% 共享，仅作用于构建目录：

- ``OVERFLOW_MITIGATION``：``\emergencystretch=1.5em`` 段落级溢出缓解；
- ``FLOAT_RELAX``：只松不紧放宽 ``\topfraction`` 等 6 个浮体参数；
- ``THEOREM_ANCHOR_SHIM``：共享计数器 theorem 双 named-dest 锚点补丁；
- ``FLOAT_SIZING``：``\@endfloatbox`` shrink-only 缩进版心；
- ``demote_wrapfloats``：wrapfigure/wraptable/wrapfloat 降级为普通浮体；
- ``relax_float_specs``：浮体可选 spec 缺 ``p`` 时补 ``p``；
- ``inject_layout_marks``：发射侧 ``\pdfsavepos`` 版面真值标记；
- ``apply_shared_layout``：总编排入口。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from texlate.compile._docseams import (
    _sentinel_wrap,
    _splice_after_seams,
    _splice_before_document,
    find_docclass_ends,
)
from texlate.compile.mainfile import _MAIN_TEX_SUFFIXES, _resolve_input
from texlate.compile.marks import inject_layout_marks
from texlate.compile.mask import apply_edits, group_end, visible_tex
from texlate.compile.prepare import iter_project_files, read_tex_safe
from texlate.core.fs import safe_resolve
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    DOCCLASS_RX,
    INPUT_BARE_RX,
    INPUT_BRACED_RX,
    clean_decl_name,
    iter_depth0,
)
from texlate.latex.model import ws_skip

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "FLOAT_RELAX",
    "FLOAT_SIZING",
    "OVERFLOW_MITIGATION",
    "THEOREM_ANCHOR_SHIM",
    "apply_shared_layout",
    "demote_wrapfloats",
    "demote_wrapfloats_text",
    "inject_float_sizing",
    "inject_layout_marks",
    "inject_shared_preamble",
    "relax_float_specs",
    "relax_float_specs_text",
]

OVERFLOW_MITIGATION: Final[str] = r"""
% texlate: emergencystretch for unbreakable zh+math paragraphs
\AtBeginDocument{\emergencystretch=1.5em\relax}%
"""

FLOAT_RELAX: Final[str] = r"""
% texlate: loosen float fractions only where tighter (CJK-tall floats)
\AtBeginDocument{%
\ifdim\topfraction pt<.9pt\relax\renewcommand\topfraction{.9}\fi
\ifdim\bottomfraction pt<.8pt\relax\renewcommand\bottomfraction{.8}\fi
\ifdim\textfraction pt>.1pt\relax\renewcommand\textfraction{.1}\fi
\ifdim\floatpagefraction pt>.25pt\relax\renewcommand\floatpagefraction{.25}\fi
\ifdim\dbltopfraction pt<.9pt\relax\renewcommand\dbltopfraction{.9}\fi
\ifdim\dblfloatpagefraction pt>.25pt\relax\renewcommand\dblfloatpagefraction{.25}\fi
}
"""

THEOREM_ANCHOR_SHIM: Final[str] = r"""
% texlate: twin named-dest for shared-counter theorems
\makeatletter
\def\TeXlate@thmtwin{%
  \@ifundefined{MakeLinkTarget}{}{%
  \@ifundefined{@currentcounter}{}{%
  \@ifundefined{theH\@currentcounter}{}{%
    \ifx\@currenvir\@currentcounter
      \@ifundefined{alias@ctr@\@currenvir}{}{%
        \edef\TeXlate@twin{\csname alias@ctr@\@currenvir\endcsname}%
        \TeXlate@emit}%
    \else
      \@ifundefined{the\@currenvir}{}{%
        \let\TeXlate@twin\@currenvir
        \TeXlate@emit}%
    \fi}}}%
}%
\def\TeXlate@emit{%
  \begingroup
  \let\TeXlate@save\@currentHref
  \edef\TeXlate@name{\TeXlate@twin.\csname theH\@currentcounter\endcsname}%
  \MakeLinkTarget*{\TeXlate@name}%
  \global\let\@currentHref\TeXlate@save
  \endgroup}%
\AddToHook{cmd/@begintheorem/before}{\TeXlate@thmtwin}%
\AddToHook{cmd/@opargbegintheorem/before}{\TeXlate@thmtwin}%
\makeatother
"""

FLOAT_SIZING: Final[str] = r"""% texlate: fit complete oversized float boxes v2
\RequirePackage{graphicx}
\begingroup
\makeatletter
\AtBeginDocument{%
\let\texlate@endfloatbox\@endfloatbox
\def\@endfloatbox{%
\texlate@endfloatbox
\expandafter\ifx\csname @captype\endcsname\relax\else
\ifdim\wd\@currbox>\textwidth
\typeout{TeXlate-Float-Fit: \@captype\space \csname the\@captype\endcsname; width \the\wd\@currbox; limit \the\textwidth}%
\global\setbox\@currbox=\vbox{\resizebox{\textwidth}{!}{\box\@currbox}}%
\fi
\ifdim\dimexpr\ht\@currbox+\dp\@currbox\relax>\textheight
\edef\texlate@floatwidth{\the\wd\@currbox}%
\edef\texlate@floatheight{\the\dimexpr\textheight-\baselineskip\relax}%
\ifdim\texlate@floatheight>0pt
\typeout{TeXlate-Float-Fit: \@captype\space \csname the\@captype\endcsname; height \the\dimexpr\ht\@currbox+\dp\@currbox\relax; limit \texlate@floatheight}%
\global\setbox\@currbox=\vbox{\hbox to\texlate@floatwidth{\hfil\resizebox*{!}{\texlate@floatheight}{\box\@currbox}\hfil}}%
\fi\fi\fi}%
}
\endgroup
"""

_SHARED_SENTINEL: Final = "TeXlateSharedLayout"
_INPUT_HOP_CAP: Final = 64


def _inject_block_on_text(text: str, block: str, sentinel: str) -> str:
    r"""在 ``\begin{document}`` 前（或 ``\documentclass`` 缝后）幂等注入块。"""
    if sentinel in text or block.strip() in text:
        return text
    vis = visible_tex(text)
    if next(iter_depth0(BEGIN_DOC_RX, vis), None) is not None:
        return _splice_before_document(text, block, sentinel=sentinel)
    hits = find_docclass_ends(text)
    if not hits:
        return text
    payload = _sentinel_wrap(block, sentinel, what=sentinel) if len(hits) > 1 else block
    return _splice_after_seams(text, hits, payload)


def _first_hop_preamble(root: Path, main_path: Path, main_text: str) -> Path | None:
    r"""主文件无 ``\documentclass``/``\begin{document}`` 时，查一跳 ``\input`` 找前导子件。"""
    rroot = safe_resolve(root)
    mpath = safe_resolve(main_path)
    if rroot is None or mpath is None:
        return None
    vis = visible_tex(main_text)
    bd_pos = [m.start() for m in iter_depth0(BEGIN_DOC_RX, vis)]
    before = min(bd_pos) if bd_pos else None
    seen = 0
    for m in sorted(
        (*INPUT_BRACED_RX.finditer(vis), *INPUT_BARE_RX.finditer(vis)),
        key=lambda x: x.start(),
    ):
        if (m.groupdict().get("verb") or "input") != "input":
            continue
        if before is not None and m.start() > before:
            break
        name = clean_decl_name(m["arg"])
        if name is None:
            continue
        tgt = _resolve_input(rroot, mpath.parent, name)
        if tgt is None:
            continue
        seen += 1
        sub = read_tex_safe(tgt)
        if sub is not None and find_docclass_ends(sub):
            return tgt
        if seen >= _INPUT_HOP_CAP:
            break
    return None


def _resolve_preamble_target(
    root: Path, main_path: Path, text: str, block: str
) -> tuple[str, Path | None, str]:
    r"""定位共享前导注入目标（主文件优先，无缝时查一跳 ``\input`` 前导子件）。"""
    new_text = _inject_block_on_text(text, block, _SHARED_SENTINEL)
    if new_text != text:
        return "ready", main_path, new_text
    hop = _first_hop_preamble(root, main_path, text)
    if hop is None:
        return "no-seam", None, text
    sub = read_tex_safe(hop)
    if sub is None:
        return "no-seam", None, text
    new_sub = _inject_block_on_text(sub, block, _SHARED_SENTINEL)
    if new_sub == sub:
        return "already", None, text
    return "ready", hop, new_sub


def inject_shared_preamble(
    root: Path,
    main: str,
    *,
    overflow: bool = True,
    float_relax: bool = True,
    theorem_anchor: bool = True,
) -> dict[str, object]:
    r"""向主文件（及一跳 ``\input`` preamble）注入共享前导增强块（幂等）。"""
    parts = [
        blk
        for enabled, blk in (
            (theorem_anchor, THEOREM_ANCHOR_SHIM),
            (overflow, OVERFLOW_MITIGATION),
            (float_relax, FLOAT_RELAX),
        )
        if enabled
    ]
    if not parts:
        return {"status": "skipped"}
    main_path = root / main
    text = read_tex_safe(main_path)
    if text is None:
        return {"status": "unreadable"}
    if _SHARED_SENTINEL in text or (theorem_anchor and "TeXlate@thmtwin" in text):
        return {"status": "already"}
    status, target, new_text = _resolve_preamble_target(
        root, main_path, text, "".join(parts)
    )
    if status != "ready" or target is None:
        return {"status": status}
    try:
        target.write_text(new_text, encoding="utf-8", newline="")
    except OSError:
        return {"status": "write-failed"}
    return {
        "status": "injected",
        "target": target.relative_to(root).as_posix(),
        "overflow": overflow,
        "float_relax": float_relax,
        "theorem_anchor": theorem_anchor,
    }


def _float_sized(text: str) -> str:
    vis = visible_tex(text)
    if FLOAT_SIZING.strip() in text or "texlate@endfloatbox" in text:
        return text
    if not DOCCLASS_RX.search(vis):
        return text
    if next(iter_depth0(BEGIN_DOC_RX, vis), None) is not None:
        return _splice_before_document(text, FLOAT_SIZING, sentinel="TeXlateFloatFit")
    hits = find_docclass_ends(text)
    if not hits:
        return text
    block = (
        _sentinel_wrap(FLOAT_SIZING, "TeXlateFloatFit", what="float sizing")
        if len(hits) > 1
        else FLOAT_SIZING
    )
    return _splice_after_seams(text, hits, block)


def inject_float_sizing(root: Path) -> int:
    """仅在工程含浮体环境时注入 ``FLOAT_SIZING``，返回注入文件数。"""
    sources: dict[Path, str] = {}
    for path in iter_project_files(root, _MAIN_TEX_SUFFIXES):
        text = read_tex_safe(path)
        if text is not None:
            sources[path] = text
    if not any(
        re.search(
            r"\\begin\s*\{(?:figure|table|algorithm|algocf|listing|lstlisting"
            r"|tcolorbox|tableorg|deluxetable|sidewaystable|sidewaysfigure)\*?\}",
            visible_tex(text),
        )
        for text in sources.values()
    ):
        return 0
    n = 0
    for path, text in sources.items():
        new_text = _float_sized(text)
        if new_text != text:
            try:
                path.write_text(new_text, encoding="utf-8", newline="")
            except OSError:
                continue
            n += 1
    return n


_WRAP_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(wrapfigure\*?|wraptable\*?|wrapfloat)\}"
)
_ENV_TOKEN_RX: Final = re.compile(r"\\(begin|end)\s*\{([^}\s]+)\}")
_WRAP_CAPTYPE: Final = {"wrapfigure": "figure", "wraptable": "table"}
_ZERO_DIM_RX: Final = re.compile(r"0*(?:\.0*)?\s*[a-z]{0,2}", re.IGNORECASE)


def _wrap_args(
    vis: str, pos: int, kind: str
) -> tuple[int, str | None, str | None] | None:
    captype = None
    if kind == "wrapfloat":
        i = ws_skip(vis, pos)
        if i >= len(vis) or vis[i] != "{":
            return None
        end = group_end(vis, i)
        captype = vis[i + 1 : end - 1].strip() or None
        pos = end
    pos_seen = False
    i = pos
    while i < len(vis):
        i = ws_skip(vis, i)
        c = vis[i] if i < len(vis) else ""
        if c == "[":
            i = group_end(vis, i)
            continue
        if c == "{":
            end = group_end(vis, i)
            if pos_seen:
                return end, captype, vis[i + 1 : end - 1].strip()
            pos_seen = True
            i = end
            continue
        break
    return None


def _pop_to(stack: list[str], pending: dict[int, dict[str, object]], name: str) -> None:
    while stack and stack[-1] != name:
        stack.pop()
        pending.pop(len(stack), None)
    if stack:
        stack.pop()
        pending.pop(len(stack), None)


def _neg_space_edits(vis: str, lo: int, hi: int) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for m in re.finditer(r"\\(?:vspace|hspace)\*?", vis[lo:hi]):
        i = ws_skip(vis, lo + m.end())
        if i >= hi or vis[i] != "{":
            continue
        end = group_end(vis, i)
        if end > hi:
            continue
        if vis[i + 1 : end - 1].lstrip().startswith("-"):
            out.append((lo + m.start(), end, ""))
    out.extend(
        (lo + m.start(), lo + m.end(), "")
        for m in re.finditer(
            r"\\vskip\s*-(?:\s*[0-9.]+\s*[a-z]{2}|\s*\\[a-zA-Z@]+)", vis[lo:hi]
        )
    )
    return out


def _demote_pair(rec: dict[str, object]) -> tuple[str, str]:
    name = str(rec["name"])
    star = "*" if name.endswith("*") else ""
    captype = str(rec["captype"] or _WRAP_CAPTYPE.get(name.rstrip("*"), "figure"))
    env = captype + star
    place = "[!tb]" if star else "[!htb]"
    width = rec.get("width")
    if isinstance(width, str) and width and not _ZERO_DIM_RX.fullmatch(width):
        return (
            f"\\begin{{{env}}}{place}\\centering\\begin{{minipage}}{{{width}}}",
            f"\\end{{minipage}}\\end{{{env}}}",
        )
    return f"\\begin{{{env}}}{place}\\centering", f"\\end{{{env}}}"


def demote_wrapfloats_text(tex: str) -> tuple[str, int]:
    """单文件降级：wrapfigure/wraptable/wrapfloat → 同名普通浮体环境。"""
    vis = visible_tex(tex)
    edits: list[tuple[int, int, str]] = []
    stack: list[str] = []
    pending: dict[int, dict[str, object]] = {}
    n_demoted = 0
    for m in _ENV_TOKEN_RX.finditer(vis):
        tag, name = m.group(1), m.group(2)
        if tag == "begin":
            wm = _WRAP_BEGIN_RX.fullmatch(m.group(0))
            if wm and (not stack or stack[-1] == "document"):
                args = _wrap_args(vis, m.end(), name)
                if args is not None:
                    pending[len(stack)] = {
                        "name": name,
                        "begin_end": args[0],
                        "begin_start": m.start(),
                        "captype": args[1],
                        "width": args[2],
                    }
            stack.append(name)
            continue
        if stack and stack[-1] == name:
            stack.pop()
            rec = pending.pop(len(stack), None)
            if rec is None:
                continue
            begin_repl, end_repl = _demote_pair(rec)
            b_start = int(rec["begin_start"])  # type: ignore[arg-type]
            b_end = int(rec["begin_end"])  # type: ignore[arg-type]
            edits.append((b_start, b_end, begin_repl))
            edits.append((m.start(), m.end(), end_repl))
            edits.extend(_neg_space_edits(vis, b_end, m.start()))
            n_demoted += 1
        elif name in stack:
            _pop_to(stack, pending, name)
    if not edits:
        return tex, 0
    return apply_edits(tex, edits), n_demoted


_demote_wrapfloats_text = demote_wrapfloats_text


def demote_wrapfloats(root: Path) -> int:
    """全树将 wrapfigure/wraptable/wrapfloat 降级为普通浮体 + 清理负间距。"""
    n = 0
    for path in iter_project_files(root, _MAIN_TEX_SUFFIXES):
        text = read_tex_safe(path)
        if text is None:
            continue
        new_text, k = demote_wrapfloats_text(text)
        if new_text != text:
            try:
                path.write_text(new_text, encoding="utf-8", newline="")
            except OSError:
                continue
            n += k
    return n


_FLOAT_P_ENVS: Final = frozenset(
    {
        "figure",
        "figure*",
        "table",
        "table*",
        "algorithm",
        "algocf",
        "listing",
        "sidewaysfigure",
        "sidewaystable",
    }
)
_FLOAT_SPEC_CHARS: Final = frozenset("!htbpH ")


def relax_float_specs_text(tex: str) -> tuple[str, int]:
    r"""单文件浮体 spec 缺 ``p`` 时补 ``p``（豁免 ``[H]`` 与非 spec 可选组）。"""
    vis = visible_tex(tex)
    edits: list[tuple[int, int, str]] = []
    for m in _ENV_TOKEN_RX.finditer(vis):
        if m.group(1) != "begin" or m.group(2) not in _FLOAT_P_ENVS:
            continue
        i = ws_skip(vis, m.end())
        if i >= len(vis) or vis[i] != "[":
            continue
        end = group_end(vis, i)
        spec = vis[i + 1 : end - 1]
        s = spec.strip()
        if not s or set(s) - _FLOAT_SPEC_CHARS or "p" in s or "H" in s:
            continue
        if not set(s) - {"!"}:
            continue
        edits.append((end - 1, end - 1, "p"))
    if not edits:
        return tex, 0
    return apply_edits(tex, edits), len(edits)


_relax_float_specs_text = relax_float_specs_text


def relax_float_specs(root: Path) -> int:
    """全树浮体环境可选 spec 缺 ``p`` 时补 ``p``（排在 ``demote_wrapfloats`` 之后）。"""
    n = 0
    for path in iter_project_files(root, _MAIN_TEX_SUFFIXES):
        text = read_tex_safe(path)
        if text is None:
            continue
        new_text, k = relax_float_specs_text(text)
        if new_text != text:
            try:
                path.write_text(new_text, encoding="utf-8", newline="")
            except OSError:
                continue
            n += k
    return n


def apply_shared_layout(  # noqa: PLR0913 -- 版式总入口独立开关面
    root: Path,
    main: str,
    *,
    expect_cjk: bool = True,
    float_sizing: bool = True,
    demote_wrap: bool = True,
    float_p: bool = True,
    layout_marks: bool = False,
) -> dict[str, object]:
    """全引擎共享版式总入口（在构建目录物化后统一调用）。"""
    info: dict[str, object] = {
        "preamble": inject_shared_preamble(
            root,
            main,
            overflow=expect_cjk,
            float_relax=expect_cjk,
            theorem_anchor=True,
        )
    }
    if expect_cjk and demote_wrap:
        info["wrapfloats_demoted"] = demote_wrapfloats(root)
    if expect_cjk and float_p:
        info["float_spec_p"] = relax_float_specs(root)
    if expect_cjk and float_sizing:
        info["float_sizing"] = inject_float_sizing(root)
    if layout_marks:
        info["layout_marks"] = inject_layout_marks(root)
    return info
