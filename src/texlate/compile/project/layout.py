r"""共享版式与 ``geomap v2`` ``\pdfsavepos`` 锚点导言注入。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, TypedDict

from texlate.compile.contracts import group_end, visible_tex
from texlate.compile.project.graph import MAIN_TEX_SUFFIXES, ProjectGraph
from texlate.compile.project.preamble import Anchor, PreamblePatcher
from texlate.compile.project.prepare import iter_project_files, read_tex_safe
from texlate.core.texscan import ENV_TOKEN_RX, needs_seam_space
from texlate.core.text import apply_edits
from texlate.latex.chars import ws_skip
from texlate.latex.tables import REGISTRY, EnvFlags

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "ANCHOR_PREAMBLE",
    "GEOMAP_POS_FILE",
    "OVERFLOW_MITIGATION",
    "THEOREM_ANCHOR_SHIM",
    "apply_shared_layout",
    "demote_wrapfloats",
    "demote_wrapfloats_text",
    "float_wrapfloats",
    "float_wrapfloats_text",
    "inject_anchor_preamble",
    "inject_shared_preamble",
]

GEOMAP_POS_FILE: Final = "texlate-geomap.pos"

ANCHOR_PREAMBLE: Final[str] = r"""
% texlate: geomap v2 \pdfsavepos sidecar
\makeatletter
\newcount\@tlx@pp
\@tlx@pp=1\relax
\@ifundefined{AddToHook}{}{%
  \AddToHook{shipout/after}{\global\advance\@tlx@pp\@ne}}%
\def\@tlx@s@stk{}%
\def\@tlx@spush#1{\xdef\@tlx@s@stk{{#1}\@tlx@s@stk}}%
\def\@tlx@spop#1#2\@nil{\gdef\@tlx@s@stk{#2}\def\@tlx@sid{#1}}%
\ifdefined\pdfsavepos
  \def\@tlx@savepos{\pdfsavepos}%
  \def\@tlx@lastx{\the\pdflastxpos}%
  \def\@tlx@lasty{\the\pdflastypos}%
\else\ifdefined\savepos
  \def\@tlx@savepos{\savepos}%
  \def\@tlx@lastx{\the\lastxpos}%
  \def\@tlx@lasty{\the\lastypos}%
\else
  \let\@tlx@savepos\relax
\fi\fi
\ifdefined\pdfhorigin
  \def\@tlx@horig{\pdfhorigin}%
\else\ifdefined\horigin
  \def\@tlx@horig{\horigin}%
\else
  \def\@tlx@horig{1in}%
\fi\fi
\def\@tlx@bl{\ifdim\baselineskip>\z@\number\baselineskip\else\number\normalbaselineskip\fi}%
\def\@tlx@tw{\ifdefined\textwidth\number\textwidth\else 0\fi}%
\def\@tlx@lm{\number\dimexpr\@tlx@horig+\hoffset+\ifdefined\oddsidemargin\expandafter\ifx\csname if@twoside\endcsname\iftrue\ifodd\c@page\oddsidemargin\else\evensidemargin\fi\else\oddsidemargin\fi\else\z@\fi\relax}%
\ifx\@tlx@savepos\relax
  \def\@tlx@wpos#1#2{}%
\else
  \newwrite\@tlx@pos
  \immediate\openout\@tlx@pos=texlate-geomap.pos\relax
  \def\@tlx@wpos#1#2{%
    \@tlx@savepos
    \begingroup
    \edef\@tlx@x{\endgroup
      \write\@tlx@pos{#1 #2 \noexpand\the\noexpand\@tlx@pp\space \noexpand\@tlx@lastx\space \noexpand\@tlx@lasty\space \@tlx@bl\space \number\hsize\space \@tlx@tw\space \noexpand\@tlx@lm\space \ifhmode 1\else 0\fi}}%
    \@tlx@x}%
\fi
\def\@tlx@wse#1{\@tlx@wpos{SE}{#1}}%
\protected\def\TlxMB#1{%
  \ifmmode\else\@tlx@wpos{MB}{#1}\fi
}
\protected\def\TlxME#1{%
  \ifmmode\else\@tlx@wpos{ME}{#1}\fi
}
\protected\def\TlxDE#1{%
  \ifmmode\else\ifhmode\par\fi\@tlx@wpos{ME}{#1}\fi
}
\protected\def\TlxDM#1{%
  \expandafter\ifx\csname ifmeasuring@\endcsname\iftrue\else\@tlx@wpos{DM}{#1}\fi
}
\protected\def\@tlxs@start#1{%
  \ifmmode\else
    \@tlx@spush{#1}%
    \@tlx@wpos{SB}{#1}%
  \fi
}
\protected\def\TlxSB#1{%
  \ifvmode
    \@ifundefined{AddToHookNext}{}{\AddToHookNext{para/begin}{\@tlxs@start{#1}}}%
  \else
    \@tlxs@start{#1}%
  \fi
}
\protected\def\TlxSE#1{%
  \ifmmode\else
    \def\@tlx@sid{#1}%
    \ifx\@tlx@sid\@empty
      \ifx\@tlx@s@stk\@empty\else
        \expandafter\@tlx@spop\@tlx@s@stk\@nil
      \fi
    \else
      \ifx\@tlx@s@stk\@empty\else
        \expandafter\@tlx@spop\@tlx@s@stk\@nil
        \def\@tlx@sid{#1}%
      \fi
    \fi
    \ifx\@tlx@sid\@empty\else
      \expandafter\@tlx@wse\expandafter{\@tlx@sid}%
    \fi
  \fi
}
\AtBeginDocument{%
  \@ifundefined{pdfstringdefDisableCommands}{}{%
    \pdfstringdefDisableCommands{\let\TlxSB\@gobble\let\TlxSE\@gobble\let\TlxMB\@gobble\let\TlxME\@gobble\let\TlxDE\@gobble\let\TlxDM\@gobble}}%
}
\makeatother
"""

OVERFLOW_MITIGATION: Final[str] = r"""
% texlate: emergencystretch for unbreakable zh+math paragraphs
\AtBeginDocument{\ifdim\emergencystretch<1.5em\emergencystretch=1.5em\fi}%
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

_SHARED_SENTINEL: Final = "TeXlateSharedLayout"
_ANCHOR_SENTINEL: Final = "TeXlateAnchorPreamble"
_ANCHOR_COMMENT_MARKER: Final = "% texlate: geomap v2"


def _is_xetex_family(engine_family: str) -> bool:
    """判断引擎族或引擎名是否属于 XeTeX/XeLaTeX 路径。"""
    return engine_family in {"xelatex", "xetex"}


def inject_anchor_preamble(root: Path, main_rel: str) -> dict[str, object]:
    r"""向主文件（或一跳 ``\input`` 前导子件）幂等注入 ``geomap v2`` 安全锚点宏。"""
    patcher = PreamblePatcher(ProjectGraph(root, root / main_rel))
    pr = patcher.inject_preamble(
        ANCHOR_PREAMBLE,
        anchor=Anchor.AFTER_DOCCLASS,
        sentinel=_ANCHOR_SENTINEL,
        extra_markers=(_ANCHOR_COMMENT_MARKER,),
    )
    out: dict[str, object] = {"status": pr.status}
    if pr.applied and pr.target_rel is not None:
        out["target"] = pr.target_rel
    return out


def inject_shared_preamble(
    root: Path,
    main: str,
    *,
    overflow: bool = True,
    theorem_anchor: bool = True,
) -> dict[str, object]:
    r"""向主文件（或一跳 ``\input`` preamble）注入共享前导增强块（幂等）。"""
    parts = [
        blk
        for enabled, blk in (
            (theorem_anchor, THEOREM_ANCHOR_SHIM),
            (overflow, OVERFLOW_MITIGATION),
        )
        if enabled
    ]
    if not parts:
        return {"status": "skipped"}
    patcher = PreamblePatcher(ProjectGraph(root, root / main))
    extra = ("TeXlate@thmtwin",) if theorem_anchor else ()
    pr = patcher.inject_preamble(
        "".join(parts),
        anchor=Anchor.BEFORE_DOCUMENT,
        sentinel=_SHARED_SENTINEL,
        extra_markers=extra,
    )
    out: dict[str, object] = {"status": pr.status}
    if pr.applied and pr.target_rel is not None:
        out.update(
            {
                "target": pr.target_rel,
                "overflow": overflow,
                "theorem_anchor": theorem_anchor,
            }
        )
    return out


_WRAP_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{("
    + "|".join(
        re.escape(e)
        for e in sorted(REGISTRY.envs_with(EnvFlags.WRAP_FLOAT), key=len, reverse=True)
    )
    + r")\}"
)
_WRAP_CAPTYPE: Final = {"wrapfigure": "figure", "wraptable": "table"}
_ZERO_DIM_RX: Final = re.compile(r"0*(?:\.0*)?\s*[a-z]{0,2}", re.IGNORECASE)


def _wrap_args(
    vis: str, pos: int, kind: str
) -> tuple[int, str | None, str | None] | None:
    captype = None
    if kind.rstrip("*") == "wrapfloat":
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


class _WrapRec(TypedDict):
    name: str
    begin_end: int
    begin_start: int
    captype: str | None
    width: str | None


def _pop_to(stack: list[str], pending: dict[int, _WrapRec], name: str) -> None:
    while stack and stack[-1] != name:
        stack.pop()
        pending.pop(len(stack), None)
    if stack:
        stack.pop()
        pending.pop(len(stack), None)


def _neg_space_spans(vis: str, lo: int, hi: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"\\(?:vspace|hspace)\*?", vis[lo:hi]):
        i = ws_skip(vis, lo + m.end())
        if i >= hi or vis[i] != "{":
            continue
        end = group_end(vis, i)
        if end > hi:
            continue
        if vis[i + 1 : end - 1].lstrip().startswith("-"):
            spans.append((lo + m.start(), end))
    spans.extend(
        (lo + m.start(), lo + m.end())
        for m in re.finditer(
            r"\\vskip\s*-(?:\s*[0-9.]+\s*[a-z]{2}|\s*\\[a-zA-Z@]+)", vis[lo:hi]
        )
    )
    spans.sort()
    return spans


def _neg_space_edits(
    tex: str, vis: str, lo: int, hi: int
) -> list[tuple[int, int, str]]:
    r"""清理降级浮体内的负间距命令；删除后退化为空白的行改写为 ``%`` 防触发 ``\par``。"""
    spans = _neg_space_spans(vis, lo, hi)
    if not spans:
        return []
    edits: list[tuple[int, int, str]] = []
    i, n = 0, len(spans)
    while i < n:
        g_lo = tex.rfind("\n", 0, spans[i][0]) + 1
        nl = tex.find("\n", max(spans[i][0], spans[i][1] - 1))
        g_hi = len(tex) if nl == -1 else nl + 1
        j = i + 1
        while j < n and spans[j][0] < g_hi:
            nl = tex.find("\n", max(spans[j][0], spans[j][1] - 1))
            g_hi = len(tex) if nl == -1 else nl + 1
            j += 1

        parts: list[str] = []
        cur = g_lo
        for s, e in spans[i:j]:
            parts.append(tex[cur:s])
            kept_nl = "".join(ch for ch in tex[s:e] if ch in "\r\n")
            if not kept_nl and needs_seam_space("".join(parts), tex[e:g_hi]):
                parts.append(" ")
            else:
                parts.append(kept_nl)
            cur = e
        parts.append(tex[cur:g_hi])

        orig_lines = tex[g_lo:g_hi].split("\n")
        erased_lines = "".join(parts).split("\n")
        out_lines = [
            f"%{'\r' if erased.endswith('\r') else ''}"
            if erased != orig and not erased.strip(" \t\r")
            else erased
            for orig, erased in zip(orig_lines, erased_lines, strict=True)
        ]
        out = "\n".join(out_lines)

        e_lo, e_hi = max(g_lo, lo), min(g_hi, hi)
        lead, trail = e_lo - g_lo, g_hi - e_hi
        edits.append((e_lo, e_hi, out[lead : len(out) - trail if trail else len(out)]))
        i = j
    return edits


def _demote_pair(rec: _WrapRec) -> tuple[str, str]:
    name = rec["name"]
    star = "*" if name.endswith("*") else ""
    captype = rec["captype"] or _WRAP_CAPTYPE.get(name.rstrip("*"), "figure")
    env = captype + star
    place = "[!tb]" if star else "[!htb]"
    width = rec["width"]
    if width and not _ZERO_DIM_RX.fullmatch(width):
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
    pending: dict[int, _WrapRec] = {}
    n_demoted = 0
    for m in ENV_TOKEN_RX.finditer(vis):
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
            b_start = rec["begin_start"]
            b_end = rec["begin_end"]
            edits.append((b_start, b_end, begin_repl))
            edits.append((m.start(), m.end(), end_repl))
            edits.extend(_neg_space_edits(tex, vis, b_end, m.start()))
            n_demoted += 1
        elif name in stack:
            _pop_to(stack, pending, name)
    if not edits:
        return tex, 0
    return apply_edits(tex, edits, preserve_lines=True), n_demoted


_WRAP_STATIC_PLACEMENTS: Final = frozenset({"r", "l", "i", "o"})


def float_wrapfloats_text(tex: str) -> tuple[str, int]:
    r"""将 ``wrapfigure``/``wraptable``/``wrapfloat`` 小写定位升为大写浮动定位。"""
    vis = visible_tex(tex)
    edits: list[tuple[int, int, str]] = []
    for m in ENV_TOKEN_RX.finditer(vis):
        if m.group(1) != "begin" or not _WRAP_BEGIN_RX.fullmatch(m.group(0)):
            continue
        name = m.group(2)
        i = ws_skip(vis, m.end())
        if name.rstrip("*") == "wrapfloat":
            if i >= len(vis) or vis[i] != "{":
                continue
            i = ws_skip(vis, group_end(vis, i))
        if i < len(vis) and vis[i] == "[":
            i = ws_skip(vis, group_end(vis, i))
        if i >= len(vis) or vis[i] != "{":
            continue
        end = group_end(vis, i)
        inner = vis[i + 1 : end - 1]
        stripped = inner.strip()
        if stripped in _WRAP_STATIC_PLACEMENTS and tex[i + 1 : end - 1] == inner:
            edits.append((i + 1, end - 1, inner.replace(stripped, stripped.upper(), 1)))
    if not edits:
        return tex, 0
    return apply_edits(tex, edits, preserve_lines=True), len(edits)


def float_wrapfloats(root: Path) -> int:
    """全树将 ``wrapfigure``/``wraptable``/``wrapfloat`` 小写定位升为大写浮动（用于 pdfTeX/hjfy）。"""
    n = 0
    for path in iter_project_files(root, MAIN_TEX_SUFFIXES):
        text = read_tex_safe(path)
        if text is None:
            continue
        new_text, k = float_wrapfloats_text(text)
        if new_text != text:
            try:
                path.write_text(new_text, encoding="utf-8", newline="")
            except OSError:
                continue
            n += k
    return n


def demote_wrapfloats(root: Path) -> int:
    """全树将 wrapfigure/wraptable/wrapfloat 降级为普通浮体 + 清理负间距（仅 XeLaTeX）。"""
    n = 0
    for path in iter_project_files(root, MAIN_TEX_SUFFIXES):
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


def apply_shared_layout(
    root: Path,
    main_rel: str,
    *,
    expect_cjk: bool = True,
    engine_family: str = "hjfy-pdflatex",
    seq_marks: bool = False,
) -> dict[str, object]:
    r"""按引擎族注入最小侵入版式与可选锚点导言。"""
    info: dict[str, object] = {}
    if seq_marks:
        info["anchor_preamble"] = inject_anchor_preamble(root, main_rel)
    if not expect_cjk:
        info["preamble"] = {"status": "skipped"}
        return info

    is_xetex = _is_xetex_family(engine_family)
    info["preamble"] = inject_shared_preamble(
        root,
        main_rel,
        overflow=True,
        theorem_anchor=is_xetex,
    )
    if is_xetex:
        info["wrapfloats_demoted"] = demote_wrapfloats(root)
    else:
        info["wrapfloats_floated"] = float_wrapfloats(root)
    return info
