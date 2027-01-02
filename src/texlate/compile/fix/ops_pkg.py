r"""循环修复算子：宏包选项冲突与常见 TeX 语法修复（``compile/fix/ops_pkg.py``）。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from texlate.compile.fix.helpers import (
    _NOT_APPLIED,
    _ok,
    _res,
    live_matches,
    rewrite_tree,
    source_contains,
)
from texlate.compile.project.preamble import Anchor
from texlate.compile.project.prepare import DRIVER_OPT_TOKENS, rewrite_driver_options
from texlate.core.sandbox import find_tool
from texlate.core.text import apply_edits

if TYPE_CHECKING:
    from texlate.compile.engine.base import Engine
    from texlate.compile.fix.types import FixActionResult, FixContext

_USE_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*(?P<opts>\[(?P<opts_inner>[^\]]*)\])?"
    r"\s*\{(?P<names>[^{}]*)\}"
)


# ================================================================ F. 宏包选项冲突与常用语法
def already_def_newcmd_renew(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""``Command \X already defined`` → 源中 ``\newcommand{\X}`` 改 ``\renewcommand``。"""
    _ = eng
    if not payload or "Theorem style" in ctx.err_head:
        return _NOT_APPLIED
    cs = re.escape(payload.lstrip("\\"))
    rx = re.compile(r"\\newcommand(\*?\s*\{?\\" + cs + r"(?![A-Za-z@])\}?)")
    n, files = rewrite_tree(ctx, rx, r"\\renewcommand\1")
    return _res(n > 0, f"renewcommand \\{payload} in {', '.join(files)}")


def option_clash_merge(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""同包多次 ``\usepackage`` → 选项合并到首处、注释后续装载。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    changed = 0
    for f in ctx.tex_files((".tex", ".sty", ".cls")):
        t = ctx.read(f)
        if t is None:
            continue
        hits = [
            m
            for m in live_matches(_USE_RX, t)
            if [x.strip() for x in m["names"].split(",")] == [payload]
        ]
        if len(hits) < 2:  # noqa: PLR2004 -- 至少两处装载才需合并
            continue
        merged = ",".join(
            dict.fromkeys(
                o.strip()
                for h in hits
                for o in (h["opts_inner"] or "").split(",")
                if o.strip()
            )
        )
        first = hits[0]
        m0 = t[first.start() : first.end()]
        brace = m0.rfind("{")
        head = m0[: m0.find("[")] if first["opts"] else m0[:brace]
        first_new = f"{head.rstrip()}[{merged}]{m0[brace:]}" if merged else m0
        edits = [(first.start(), first.end(), first_new)]
        edits.extend(
            (
                h.start(),
                h.end(),
                "% texlate: merged into earlier load: "
                + t[h.start() : h.end()].replace("\r", " ").replace("\n", " ")
                + ("" if h.end() < len(t) and t[h.end()] in "\r\n" else "\n"),
            )
            for h in hits[1:]
        )
        ctx.write(f, apply_edits(t, edits))
        changed += 1
    return _res(
        changed > 0, f"merged \\usepackage{{{payload}}} options in {changed} files"
    )


def option_clash_loadopt_strip(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """冲突包装载点剥除驱动类选项（``dvips``/``pdftex``/``xetex`` 等）。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    target = frozenset({payload})
    total = 0
    touched: list[str] = []
    for f in ctx.tex_files((".tex", ".sty", ".cls")):
        t = ctx.read(f)
        if not t:
            continue
        new_t, n = rewrite_driver_options(
            t,
            drop=DRIVER_OPT_TOKENS,
            packages=target,
            include_documentclass=False,
            include_passoptions=False,
        )
        if n > 0:
            ctx.write(f, new_t)
            total += n
            try:
                touched.append(f.relative_to(ctx.wdir).as_posix())
            except ValueError:
                touched.append(f.name)
    return _res(total > 0, f"stripped driver opts of {payload} in {', '.join(touched)}")


def option_clash_passopts(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""将 ``\usepackage[opts]{pkg}`` 选项提升为 ``\documentclass`` 前的 ``\PassOptionsToPackage``。"""
    _ = eng
    if not payload or ctx.read(ctx.main_path()) is None:
        return _NOT_APPLIED
    hoisted: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        names = [x.strip() for x in m["names"].split(",")]
        if names != [payload] or not m["opts_inner"]:
            return m.group(0)
        hoisted.append(m["opts_inner"].strip())
        return m.group(0).replace(m["opts"], "", 1)

    n, _files = rewrite_tree(ctx, _USE_RX, _repl, exts=(".tex",))
    if not n:
        return _NOT_APPLIED
    opts = ",".join(
        dict.fromkeys(o for h in hoisted for o in h.split(",") if o.strip())
    )
    pr = ctx.patcher.inject_preamble(
        f"\\PassOptionsToPackage{{{opts}}}{{{payload}}}\n",
        anchor=Anchor.BEFORE_DOCCLASS,
        sentinel="",
        allow_subfile_fallback=False,
    )
    if pr.status in ("injected", "already"):
        return _ok(f"hoisted [{opts}] for {payload} to PassOptionsToPackage")
    return _NOT_APPLIED


def minted_frozencache(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """Minted 冻结缓存错配 → 剥 ``frozencache`` 并请求 ``-shell-escape``。"""
    _ = (eng, payload)
    if find_tool("latexminted") is None and find_tool("pygmentize") is None:
        return _NOT_APPLIED
    rx = re.compile(
        r"(\\usepackage\s*\[[^\]]*?)\bfrozencache(?:\s*=\s*[^,\]]*)?\s*,?\s*([^\]]*\]\s*\{minted\})"
    )
    n, _files = rewrite_tree(ctx, rx, r"\1\2")
    added = "-shell-escape" not in ctx.engine_flags
    if added:
        ctx.engine_flags.append("-shell-escape")
    return _res(
        n > 0 or added, f"minted: stripped frozencache x{n}, shell-escape requested"
    )


def option_clash_geometry_hoist(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""``\usepackage[opts]{geometry}`` → ``\usepackage{geometry}\geometry{opts}``。"""
    _ = eng
    if payload != "geometry":
        return _NOT_APPLIED
    rx = re.compile(r"\\usepackage\s*\[([^\]]+)\]\s*\{geometry\}")
    n, files = rewrite_tree(ctx, rx, r"\\usepackage{geometry}\\geometry{\1}")
    return _res(n > 0, f"geometry options hoisted in {', '.join(files)}")


_PARA_ENDED_RX: Final = re.compile(
    r"Paragraph ended before \\([A-Za-z@]+) was complete"
)


def para_longize(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    r"""``Paragraph ended before \X was complete`` → 用户宏改为 ``\long`` 可跨段。"""
    _ = (eng, payload)
    m = _PARA_ENDED_RX.search(ctx.err_head + "\n" + ctx.err_ctx)
    if m is None:
        return _NOT_APPLIED
    cs = re.escape(m.group(1))
    n1, _ = rewrite_tree(
        ctx,
        re.compile(
            r"\\(newcommand|renewcommand|providecommand)\*(\s*\{?\\"
            + cs
            + r"(?![A-Za-z@]))"
        ),
        r"\\\1\2",
    )
    n2, _ = rewrite_tree(
        ctx,
        re.compile(r"(?<!\\long)\\def\\" + cs + r"(?![A-Za-z@])"),
        r"\\long\\def\\" + m.group(1),
    )
    return _res(n1 + n2 > 0, f"longized \\{m.group(1)} ({n1 + n2} defs)")


def big_fullwidth_delim_fix(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``Missing delimiter`` 且源含全角括号定界符 → 转半角。"""
    _ = (eng, payload)
    if "Missing delimiter" not in ctx.err_head:
        return _NOT_APPLIED
    n1, _ = rewrite_tree(
        ctx, re.compile(r"(\\(?:[bB]igg?[lrm]?|left|right|middle)\s*)（"), r"\1("
    )
    n2, _ = rewrite_tree(
        ctx, re.compile(r"(\\(?:[bB]igg?[lrm]?|left|right|middle)\s*)）"), r"\1)"
    )
    return _res(n1 + n2 > 0, f"fullwidth delimiters fixed x{n1 + n2}")


def cite_natbib_clash_retire(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""``natbib`` 与 ``cite`` 同时加载引发 ``\@citex`` 冲突 → 退役 ``cite``。"""
    _ = (eng, payload)
    if "@citex" not in ctx.err_head + ctx.err_ctx:
        return _NOT_APPLIED
    if not source_contains(
        ctx, re.compile(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{[^}]*\bnatbib\b")
    ):
        return _NOT_APPLIED
    rx = re.compile(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{cite\}")

    def _retire(m: re.Match[str]) -> str:
        raw = m.group(0).replace("\r", " ").replace("\n", " ")
        eol = "" if m.end() < len(m.string) and m.string[m.end()] in "\r\n" else "\n"
        return f"% texlate: retired (natbib clash) {raw}{eol}"

    n, _ = rewrite_tree(ctx, rx, _retire)
    return _res(n > 0, "retired \\usepackage{cite}")


_SOUL_CJK_SHIM_SENTINEL: Final = "TeXlateSoulCjkShim"
_SOUL_CJK_SHIM_BLOCK: Final = r"""% texlate: passive soul CJK shim (avoids Reconstruction failed on UTF-8 CJK)
\makeatletter
\AtBeginDocument{%
  \@ifundefined{hl}{}{\DeclareRobustCommand{\hl}[1]{#1}}%
  \@ifundefined{ul}{}{\DeclareRobustCommand{\ul}[1]{#1}}%
  \@ifundefined{st}{}{\DeclareRobustCommand{\st}[1]{#1}}%
  \@ifundefined{so}{}{\DeclareRobustCommand{\so}[1]{#1}}%
}%
\makeatother
"""


def soul_cjk_shim(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    r"""被动兜底：仅在 ``soul_err`` 报错时重定义 ``\hl``/``\ul``/``\st``/``\so``，避免 CJK 触发 ``Reconstruction failed``。"""
    _ = (eng, payload)
    pr = ctx.patcher.inject_preamble(
        _SOUL_CJK_SHIM_BLOCK,
        anchor=Anchor.BEFORE_DOCUMENT,
        sentinel=_SOUL_CJK_SHIM_SENTINEL,
        allow_subfile_fallback=True,
        tag_sentinel=True,
    )
    if pr.applied:
        if pr.input_hop is not None and pr.target is not None:
            return _ok(f"injected {_SOUL_CJK_SHIM_SENTINEL} into {pr.target.name}")
        return _ok(f"injected {_SOUL_CJK_SHIM_SENTINEL}")
    return _NOT_APPLIED
