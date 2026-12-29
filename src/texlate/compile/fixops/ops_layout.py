r"""循环修复算子：版面溢出、浮体队列与表格宽度适配（``compile/fixops/ops_layout.py``）。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from texlate.compile.fixops._helpers import (
    inject_before_doc,
    rewrite_tree,
    source_contains,
)
from texlate.compile.fixops.ops_fs import _NOT_APPLIED, _res
from texlate.compile.layout import FLOAT_SIZING, relax_float_specs_text
from texlate.compile.mask import visible_tex
from texlate.core.text import apply_edits

if TYPE_CHECKING:
    from texlate.compile.engine.base import Engine
    from texlate.compile.fixops.types import FixActionResult, FixContext

_SAFE_GRAPHICX_LOAD: Final = "\\makeatletter\\@ifpackageloaded{graphicx}{}{\\RequirePackage{graphicx}}\\makeatother\n"


# ================================================================ H. 版面溢出与浮体被动兜底
def para_loosen_overfull(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""严重 overfull → 非收紧式放宽 ``\emergencystretch`` 至 ``3em``。"""
    _ = (eng, payload)
    ok, detail = inject_before_doc(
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


def float_big_h_demote(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``[H]`` 强制浮体过大 → 降级为 ``[htbp]``。"""
    _ = (eng, payload)
    rx = re.compile(
        r"(\\begin\s*\{(?:figure|table|algorithm|listing)\*?\})\s*\[[^\]]*H[^\]]*\]"
    )
    n, files = rewrite_tree(ctx, rx, r"\1[htbp]", exts=(".tex", ".ltx"))
    return _res(n > 0, f"demoted {n} [H] floats in {', '.join(files)}")


def float_oversize_fit(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""日志明确报 ``Float too large`` 时被动注入按 ``\hsize`` 感知的浮体缩放补丁。"""
    _ = (eng, payload)
    if not source_contains(
        ctx,
        re.compile(
            r"\\begin\s*\{(?:figure|table|algorithm|algocf|listing|lstlisting"
            r"|tcolorbox|tableorg|deluxetable|sidewaystable|sidewaysfigure)\*?\}"
        ),
        exts=(".tex", ".ltx"),
    ):
        return _NOT_APPLIED
    ok, detail = inject_before_doc(ctx, FLOAT_SIZING, sentinel="TeXlateFloatFit")
    return _res(ok, detail)


_TABLE_ENV_RX: Final = re.compile(
    r"\\begin\s*\{table\*?\}.*?\\end\s*\{table\*?\}", re.DOTALL
)
_TABULAR_RX: Final = re.compile(
    r"\\begin\s*\{tabular\}.*?\\end\s*\{tabular\}", re.DOTALL
)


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
        vis = visible_tex(t)
        edits: list[tuple[int, int, str]] = []
        for tm in _TABLE_ENV_RX.finditer(vis):
            sub = _TABULAR_RX.search(vis, tm.start(), tm.end())
            if sub is None or r"\begin{tabular}" in vis[sub.start() + 15 : sub.end()]:
                continue
            if "resizebox" in vis[max(tm.start(), sub.start() - 80) : sub.start()]:
                continue
            body = t[sub.start() : sub.end()]
            edits.append(
                (
                    sub.start(),
                    sub.end(),
                    "\\resizebox{\\ifdim\\width>\\linewidth\\linewidth\\else\\width\\fi}{!}{%\n"
                    + body
                    + "}",
                )
            )
        if edits:
            ctx.write(f, apply_edits(t, edits))
            total += len(edits)
    if total:
        inject_before_doc(ctx, _SAFE_GRAPHICX_LOAD, sentinel="TeXlateTabFitGfx")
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
    ok, detail = inject_before_doc(ctx, block, sentinel="TeXlateUrlBreak")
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
    ok, detail = inject_before_doc(ctx, block, sentinel="TeXlateBibLoosen")
    return _res(ok, detail)
