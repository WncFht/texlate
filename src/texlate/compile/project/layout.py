r"""共享版式与 ``/TLXC`` 锚点导言注入。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, TypedDict

from texlate.compile.contracts import apply_edits, group_end, visible_tex
from texlate.compile.project.docseams import (
    _sentinel_wrap,
    _splice_after_seams,
    _splice_before_document,
    find_docclass_ends,
)
from texlate.compile.project.mainfile import _MAIN_TEX_SUFFIXES, _resolve_input
from texlate.compile.project.prepare import iter_project_files, read_tex_safe
from texlate.core.fs import safe_resolve
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    INPUT_BARE_RX,
    INPUT_BRACED_RX,
    clean_decl_name,
    iter_depth0,
)
from texlate.latex.model import ws_skip

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "ANCHOR_PREAMBLE",
    "FLOAT_SIZING",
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
    "relax_float_specs_text",
]

GEOMAP_POS_FILE: Final = "texlate-geomap.pos"

ANCHOR_PREAMBLE: Final[str] = r"""
% texlate: safe /TLXC marked-content anchors and geomap v2 \pdfsavepos sidecar
\makeatletter
\def\@tlx@stk{}%
\def\@tlx@push#1{\xdef\@tlx@stk{#1\@tlx@stk}}%
\def\@tlx@pop#1#2\@nil{%
  \gdef\@tlx@stk{#2}%
  \ifnum#1=\@ne
    \ifdefined\pdfliteral
      \pdfliteral page {EMC}%
    \else
      \special{pdf:code EMC}%
    \fi
  \fi
}%
\DeclareRobustCommand{\TLXCB}[1]{%
  \ifmmode
    \@tlx@push{0}%
  \else\ifhmode
    \@tlx@push{1}%
    \ifdefined\pdfliteral
      \pdfliteral page {/TLXC <</MCID #1>> BDC}%
    \else
      \special{pdf:code /TLXC <</MCID #1>> BDC}%
    \fi
  \else
    \@tlx@push{0}%
  \fi\fi}
\DeclareRobustCommand{\TLXCE}[1]{%
  \ifx\@tlx@stk\@empty\else
    \expandafter\@tlx@pop\@tlx@stk\@nil
  \fi}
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
    \ifdefined\pdfdest
      \ifdefined\pdfstartlink
        \pdfdest name{tlxs.#1} xyz\relax
        \pdfstartlink attr{/F 3 /Border[0 0 0] /TLXS #1}user{/Subtype /Link /Dest (tlxs.#1)}%
      \fi
    \fi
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
    \ifdefined\pdfendlink\pdfendlink\fi
  \fi
}
\AtBeginDocument{%
  \@ifundefined{pdfstringdefDisableCommands}{}{%
    \pdfstringdefDisableCommands{\let\TLXCB\@gobble\let\TLXCE\@gobble\let\TlxSB\@gobble\let\TlxSE\@gobble\let\TlxMB\@gobble\let\TlxME\@gobble\let\TlxDE\@gobble\let\TlxDM\@gobble}}%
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

FLOAT_SIZING: Final[str] = r"""% texlate: reactive fit for oversized float boxes v3
\makeatletter
\@ifpackageloaded{graphicx}{}{\RequirePackage{graphicx}}
\AtBeginDocument{%
\let\texlate@endfloatbox\@endfloatbox
\def\@endfloatbox{%
\xdef\texlate@maxw{\the\hsize}%
\texlate@endfloatbox
\ifdefined\resizebox
\expandafter\ifx\csname @captype\endcsname\relax\else
\ifdim\wd\@currbox>\texlate@maxw
\typeout{TeXlate-Float-Fit: \@captype\space \csname the\@captype\endcsname; width \the\wd\@currbox; limit \texlate@maxw}%
\global\setbox\@currbox=\vbox{\resizebox{\texlate@maxw}{!}{\box\@currbox}}%
\fi
\ifdim\dimexpr\ht\@currbox+\dp\@currbox\relax>\textheight
\edef\texlate@floatwidth{\the\wd\@currbox}%
\edef\texlate@floatheight{\the\dimexpr\textheight-\baselineskip\relax}%
\ifdim\texlate@floatheight>0pt
\typeout{TeXlate-Float-Fit: \@captype\space \csname the\@captype\endcsname; height \the\dimexpr\ht\@currbox+\dp\@currbox\relax; limit \texlate@floatheight}%
\global\setbox\@currbox=\vbox{\hbox to\texlate@floatwidth{\hfil\resizebox*{!}{\texlate@floatheight}{\box\@currbox}\hfil}}%
\fi\fi\fi\fi}%
}
\makeatother
"""

_SHARED_SENTINEL: Final = "TeXlateSharedLayout"
_ANCHOR_SENTINEL: Final = "TeXlateAnchorPreamble"
_ANCHOR_COMMENT_MARKER: Final = "% texlate: safe /TLXC"
_INPUT_HOP_CAP: Final = 64


def _is_xetex_family(engine_family: str) -> bool:
    """判断引擎族或引擎名是否属于 XeTeX/XeLaTeX 路径。"""
    return engine_family in {"xelatex", "xetex"}


def _splice_after_docclass(text: str, block: str, sentinel: str) -> str | None:
    hits = find_docclass_ends(text)
    if not hits:
        return None
    payload = _sentinel_wrap(block, sentinel, what=sentinel) if len(hits) > 1 else block
    return _splice_after_seams(text, hits, payload)


def _inject_block_on_text(
    text: str, block: str, sentinel: str, *, prefer_docclass: bool = False
) -> str:
    r"""在 ``\begin{document}`` 前（或 ``\documentclass`` 缝后）幂等注入块。"""
    if sentinel in text or block.strip() in text:
        return text
    vis = visible_tex(text)
    has_bd = next(iter_depth0(BEGIN_DOC_RX, vis), None) is not None
    if prefer_docclass:
        spliced = _splice_after_docclass(text, block, sentinel)
        if spliced is not None:
            return spliced
        return (
            _splice_before_document(text, block, sentinel=sentinel) if has_bd else text
        )
    if has_bd:
        return _splice_before_document(text, block, sentinel=sentinel)
    return _splice_after_docclass(text, block, sentinel) or text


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


def _resolve_preamble_target(  # noqa: PLR0913 -- 导言区注入定位参数
    root: Path,
    main_path: Path,
    text: str,
    block: str,
    *,
    sentinel: str,
    prefer_docclass: bool = False,
) -> tuple[str, Path | None, str]:
    r"""定位导言区注入目标（主文件优先，无缝时查一跳 ``\input`` 前导子件）。"""
    new_text = _inject_block_on_text(
        text, block, sentinel, prefer_docclass=prefer_docclass
    )
    if new_text != text:
        return "ready", main_path, new_text
    hop = _first_hop_preamble(root, main_path, text)
    if hop is None:
        return "no-seam", None, text
    sub = read_tex_safe(hop)
    if sub is None:
        return "no-seam", None, text
    new_sub = _inject_block_on_text(
        sub, block, sentinel, prefer_docclass=prefer_docclass
    )
    if new_sub == sub:
        return "already", None, text
    return "ready", hop, new_sub


def inject_anchor_preamble(root: Path, main_rel: str) -> dict[str, object]:
    r"""向主文件（或一跳 ``\input`` 前导子件）幂等注入 ``\TLXCB``/``\TLXCE`` 安全锚点宏。"""
    main_path = root / main_rel
    text = read_tex_safe(main_path)
    if text is None:
        return {"status": "unreadable"}
    if _ANCHOR_COMMENT_MARKER in text or _ANCHOR_SENTINEL in text:
        return {"status": "already"}
    status, target, new_text = _resolve_preamble_target(
        root,
        main_path,
        text,
        ANCHOR_PREAMBLE,
        sentinel=_ANCHOR_SENTINEL,
        prefer_docclass=True,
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
    }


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
    main_path = root / main
    text = read_tex_safe(main_path)
    if text is None:
        return {"status": "unreadable"}
    if _SHARED_SENTINEL in text or (theorem_anchor and "TeXlate@thmtwin" in text):
        return {"status": "already"}
    status, target, new_text = _resolve_preamble_target(
        root,
        main_path,
        text,
        "".join(parts),
        sentinel=_SHARED_SENTINEL,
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
        "theorem_anchor": theorem_anchor,
    }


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
            b_start = rec["begin_start"]
            b_end = rec["begin_end"]
            edits.append((b_start, b_end, begin_repl))
            edits.append((m.start(), m.end(), end_repl))
            edits.extend(_neg_space_edits(vis, b_end, m.start()))
            n_demoted += 1
        elif name in stack:
            _pop_to(stack, pending, name)
    if not edits:
        return tex, 0
    return apply_edits(tex, edits), n_demoted


_WRAP_STATIC_PLACEMENTS: Final = frozenset({"r", "l", "i", "o"})


def float_wrapfloats_text(tex: str) -> tuple[str, int]:
    r"""将 ``wrapfigure``/``wraptable``/``wrapfloat`` 小写定位升为大写浮动定位。"""
    vis = visible_tex(tex)
    edits: list[tuple[int, int, str]] = []
    for m in _ENV_TOKEN_RX.finditer(vis):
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
    return apply_edits(tex, edits), len(edits)


def float_wrapfloats(root: Path) -> int:
    """全树将 ``wrapfigure``/``wraptable``/``wrapfloat`` 小写定位升为大写浮动（用于 pdfTeX/hjfy）。"""
    n = 0
    for path in iter_project_files(root, _MAIN_TEX_SUFFIXES):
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
