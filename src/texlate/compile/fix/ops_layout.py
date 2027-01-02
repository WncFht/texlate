r"""循环修复算子：版面溢出、浮体队列与表格宽度适配（``compile/fix/ops_layout.py``）。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from texlate.compile.contracts import group_end, visible_tex
from texlate.compile.fix.helpers import (
    _NOT_APPLIED,
    _res,
    source_contains,
)
from texlate.compile.project.preamble import Anchor
from texlate.core.text import apply_edits
from texlate.latex.model import ws_skip
from texlate.latex.tables import REGISTRY, EnvFlags

if TYPE_CHECKING:
    from texlate.compile.engine.base import Engine
    from texlate.compile.fix.types import FixActionResult, FixContext

__all__ = [
    "FLOAT_SIZING",
    "bib_para_loosen",
    "float_big_h_demote",
    "float_oversize_fit",
    "float_unprocessed_relax",
    "para_loosen_overfull",
    "relax_float_specs_text",
    "tabular_overfull_fit",
    "url_literal_break",
]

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

_SAFE_GRAPHICX_LOAD: Final = "\\makeatletter\\@ifpackageloaded{graphicx}{}{\\RequirePackage{graphicx}}\\makeatother\n"
_ENV_TOKEN_RX: Final = re.compile(r"\\(begin|end)\s*\{([^}\s]+)\}")
_FLOAT_P_ENVS: Final = REGISTRY.envs_with(EnvFlags.FLOAT_P)
_FLOAT_OVERSIZE_ENVS: Final = frozenset(
    e.rstrip("*")
    for e in (
        _FLOAT_P_ENVS
        | frozenset({"lstlisting", "tcolorbox", "tableorg", "deluxetable"})
    )
)
_FLOAT_OVERSIZE_RX: Final = re.compile(
    r"\\begin\s*\{(?:"
    + "|".join(sorted(re.escape(e) for e in _FLOAT_OVERSIZE_ENVS))
    + r")\*?\}"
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


def _inject_before_doc(
    ctx: FixContext, block: str, *, sentinel: str
) -> tuple[bool, str]:
    pr = ctx.patcher.inject_preamble(
        block,
        anchor=Anchor.BEFORE_DOCUMENT,
        sentinel=sentinel,
        allow_subfile_fallback=False,
        tag_sentinel=True,
    )
    return pr.applied, (f"injected {sentinel}" if pr.applied else "")


# ================================================================ H. 版面溢出与浮体被动兜底
def para_loosen_overfull(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""严重 overfull → 非收紧式放宽 ``\emergencystretch`` 至 ``3em``。"""
    _ = (eng, payload)
    ok, detail = _inject_before_doc(
        ctx,
        "% texlate: loosen paragraphs\n"
        "\\AtBeginDocument{\\ifdim\\emergencystretch<3em\\emergencystretch=3em\\fi}\n",
        sentinel="TeXlateParaLoosen",
    )
    return _res(ok, detail)


def float_unprocessed_relax(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""日志明确报 ``Too many unprocessed floats`` / ``Float(s) lost`` 时被动放宽浮体 spec 补 ``p``。"""
    _ = (eng, payload)
    total = 0
    touched: list[str] = []
    for f in ctx.tex_files((".tex", ".ltx")):
        text = ctx.read(f)
        if not text:
            continue
        new_text, count = relax_float_specs_text(text)
        if count > 0 and new_text != text:
            ctx.write(f, new_text)
            total += count
            try:
                touched.append(f.relative_to(ctx.wdir).as_posix())
            except ValueError:
                touched.append(f.name)
    return _res(total > 0, f"relaxed {total} float specs in {', '.join(touched)}")


def _demote_float_h_text(tex: str) -> tuple[str, int]:
    """单文件将 ``[H]`` 浮体位置说明符降级为 ``[htbp]``（豁免键值等非 spec 可选组）。"""
    vis = visible_tex(tex)
    edits: list[tuple[int, int, str]] = []
    for m in _ENV_TOKEN_RX.finditer(vis):
        if m.group(1) != "begin" or m.group(2).rstrip("*") not in _FLOAT_P_ENVS:
            continue
        i = ws_skip(vis, m.end())
        if i >= len(vis) or vis[i] != "[":
            continue
        end = group_end(vis, i)
        if end > len(vis) or vis[end - 1] != "]":
            continue
        s = vis[i + 1 : end - 1].strip()
        if not s or set(s) - _FLOAT_SPEC_CHARS or "H" not in s:
            continue
        edits.append((i, end, "[htbp]"))
    if not edits:
        return tex, 0
    return apply_edits(tex, edits), len(edits)


def float_big_h_demote(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``[H]`` 强制浮体过大 → 降级为 ``[htbp]``。"""
    _ = (eng, payload)
    total = 0
    touched: list[str] = []
    for f in ctx.tex_files((".tex", ".ltx")):
        text = ctx.read(f)
        if not text:
            continue
        new_text, count = _demote_float_h_text(text)
        if count > 0 and new_text != text:
            ctx.write(f, new_text)
            total += count
            try:
                touched.append(f.relative_to(ctx.wdir).as_posix())
            except ValueError:
                touched.append(f.name)
    return _res(total > 0, f"demoted {total} [H] floats in {', '.join(touched)}")


def float_oversize_fit(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""日志明确报 ``Float too large`` 时被动注入按 ``\hsize`` 感知的浮体缩放补丁。"""
    _ = (eng, payload)
    if not source_contains(ctx, _FLOAT_OVERSIZE_RX, exts=(".tex", ".ltx")):
        return _NOT_APPLIED
    ok, detail = _inject_before_doc(ctx, FLOAT_SIZING, sentinel="TeXlateFloatFit")
    return _res(ok, detail)


_RESIZEBOX_RX: Final = re.compile(r"\\resizebox\*?(?![a-zA-Z@])")
_RESIZEBOX_ARGC: Final = 3


def _resizebox_body_spans(vis: str, lo: int, hi: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for m in _RESIZEBOX_RX.finditer(vis, lo, hi):
        cur = m.end()
        body: tuple[int, int] | None = None
        for idx in range(_RESIZEBOX_ARGC):
            cur = ws_skip(vis, cur)
            if cur >= hi or vis[cur] != "{":
                body = None
                break
            end = group_end(vis, cur)
            if end > hi:
                body = None
                break
            if idx == _RESIZEBOX_ARGC - 1:
                body = (cur + 1, end - 1)
            cur = end
        if body is not None:
            spans.append(body)
    return spans


def _table_tab_edits(
    t: str, vis: str, table_start: int, table_end: int, tabs: list[tuple[int, int]]
) -> list[tuple[int, int, str]]:
    rspans = _resizebox_body_spans(vis, table_start, table_end)
    return [
        (
            ts,
            te,
            "\\resizebox{\\ifdim\\width>\\linewidth\\linewidth\\else\\width\\fi}{!}{%\n"
            + t[ts:te]
            + "}",
        )
        for ts, te in tabs
        if not any(rs <= ts and te <= re_ for rs, re_ in rspans)
    ]


def _tabular_overfull_edits(t: str, vis: str) -> list[tuple[int, int, str]]:
    stack: list[tuple[str, int]] = []
    pending_tabs: dict[int, list[tuple[int, int]]] = {}
    edits: list[tuple[int, int, str]] = []
    for m in _ENV_TOKEN_RX.finditer(vis):
        tag, name = m.group(1), m.group(2)
        if tag == "begin":
            stack.append((name, m.start()))
            continue
        match_idx = next(
            (idx for idx in range(len(stack) - 1, -1, -1) if stack[idx][0] == name),
            None,
        )
        if match_idx is None:
            continue
        for k in range(len(stack) - 1, match_idx, -1):
            pending_tabs.pop(k, None)
        env_name, env_start = stack[match_idx]
        del stack[match_idx:]
        if env_name == "tabular" and not any(en == "tabular" for en, _ in stack):
            table_idx = next(
                (
                    idx
                    for idx in range(len(stack) - 1, -1, -1)
                    if stack[idx][0] in ("table", "table*")
                ),
                None,
            )
            if table_idx is not None:
                pending_tabs.setdefault(table_idx, []).append((env_start, m.end()))
        elif env_name in ("table", "table*") and (
            tabs := pending_tabs.pop(match_idx, None)
        ):
            edits.extend(_table_tab_edits(t, vis, env_start, m.end(), tabs))
    return edits


def tabular_overfull_fit(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""浮体表格溢出 → ``\resizebox`` shrink-only 缩至 ``\linewidth``（按栏宽感知、零 ``graphicx`` 冲突）。"""
    _ = (eng, payload)
    total = 0
    for f in ctx.tex_files((".tex", ".ltx")):
        t = ctx.read(f)
        if t is None:
            continue
        edits = _tabular_overfull_edits(t, ctx.graph.visible(f))
        if edits:
            ctx.write(f, apply_edits(t, edits))
            total += len(edits)
    if total:
        _inject_before_doc(ctx, _SAFE_GRAPHICX_LOAD, sentinel="TeXlateTabFitGfx")
    return _res(total > 0, f"fitted {total} tabulars")


def url_literal_break(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """裸 URL 撑破版心 → 放宽 ``url`` 断点。"""
    _ = (eng, payload)
    if not source_contains(ctx, re.compile(r"https?://|\\url\s*\{|\\href\s*\{")):
        return _NOT_APPLIED
    block = (
        "% texlate: url breaks\n\\AtBeginDocument{\\ifdefined\\UrlBreaks"
        "\\def\\UrlBreaks{\\do\\/\\do-\\do.\\do_\\do=\\do?\\do&\\do\\%}\\fi"
        "\\ifdefined\\Urlmuskip\\Urlmuskip=0mu plus 1mu\\fi}\n"
    )
    ok, detail = _inject_before_doc(ctx, block, sentinel="TeXlateUrlBreak")
    return _res(ok, detail)


def bib_para_loosen(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""参考文献段溢出 → ``thebibliography`` 局部 ``\sloppy``。"""
    _ = (eng, payload)
    if not source_contains(
        ctx,
        re.compile(r"\\begin\s*\{thebibliography\}|\\bibliography\s*\{"),
        masked=False,
    ):
        return _NOT_APPLIED
    block = (
        "% texlate: loosen bibliography\n\\AddToHook{env/thebibliography/begin}"
        "{\\sloppy\\emergencystretch=2em\\relax}\n"
    )
    ok, detail = _inject_before_doc(ctx, block, sentinel="TeXlateBibLoosen")
    return _res(ok, detail)
