r"""3 条 ``hjfy-pdflatex -> xelatex`` 零重译快速退出 Gate（``compile/fixops/gates.py``）。"""

from __future__ import annotations

import re
import signal
from typing import TYPE_CHECKING, Final

from texlate.compile.fixops.types import FixActionResult, FixContext, FixRule

if TYPE_CHECKING:
    from texlate.compile.engine.base import CompRes, Engine
    from texlate.core.texlog import ParsedLog

__all__ = [
    "GATE_RULES",
    "hjfy_missing_glyph_fallback",
    "hjfy_sigsegv_fallback",
    "hjfy_unicode_pkg_fallback",
]

_CRASH_SIGNALS: Final[frozenset[int]] = frozenset(
    {
        int(signal.SIGSEGV),
        int(signal.SIGABRT),
        int(signal.SIGBUS),
    }
)
_UNICODE_PKG_RX: Final = re.compile(
    r"Fatal fontspec error|XeTeX is required|requires XeTeX or LuaTeX"
    r"|xeCJK\b|unicode-math\b|polyglossia\b|fontspec\.(?:sty|cfg)",
    re.IGNORECASE,
)
_LATEX_UNICODE_ERR_RX: Final = re.compile(
    r"Unicode character [^\n]+ not set up for use with LaTeX",
    re.IGNORECASE,
)
_NOT_APPLIED: Final = FixActionResult(applied=False)


def _last_res(ctx: FixContext) -> CompRes | None:
    return ctx._last_res  # noqa: SLF001


def hjfy_sigsegv_fallback(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """G1: ``pdftex`` 进程被 SIGSEGV/SIGABRT/SIGBUS 击杀 → 零重译切 ``xelatex``。"""
    _ = payload
    if eng.family != "pdftex":
        return _NOT_APPLIED
    res = _last_res(ctx)
    sig = res.killed_signal if res is not None else None
    if sig is not None and sig in _CRASH_SIGNALS:
        return FixActionResult(
            applied=True,
            fallback_engine="xelatex",
            detail=f"sig={sig}",
        )
    return _NOT_APPLIED


def hjfy_unicode_pkg_fallback(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """G2: 嵌套 ``.sty/.cls`` 引爆 ``fontspec``/``xeCJK``/``unicode-math`` → 切 ``xelatex``。"""
    _ = payload
    if eng.family != "pdftex":
        return _NOT_APPLIED
    pl = ctx.last_log
    hay = "\n".join(
        part
        for part in (
            ctx.err_head,
            ctx.err_ctx,
            pl.first_error.head if pl is not None and pl.first_error else "",
            "\n".join(e.head for e in pl.errors[:5]) if pl is not None else "",
        )
        if part
    )
    if _UNICODE_PKG_RX.search(hay):
        return FixActionResult(
            applied=True,
            fallback_engine="xelatex",
            detail="unicode_pkg",
        )
    return _NOT_APPLIED


def hjfy_missing_glyph_fallback(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """G3: 净增缺字红线（含字体槽已装载下的 CJK 缺字）或 ``not set up for use with LaTeX`` → 切 ``xelatex``。"""
    _ = payload
    if eng.family != "pdftex":
        return _NOT_APPLIED
    pl: ParsedLog | None = ctx.last_log
    if pl is not None:
        w = pl.warnings
        net_missing = max(0, w.misschar_gate - max(0, ctx.baseline_missing_chars))
        if net_missing > 0:
            resolve_fonts = getattr(eng, "resolve_cjk_fonts", None)
            fonts_loaded = (
                True if not callable(resolve_fonts) else bool(resolve_fonts())
            )
            if w.cjk_missing == 0 or fonts_loaded:
                return FixActionResult(
                    applied=True,
                    fallback_engine="xelatex",
                    detail=f"misschar_gate={w.misschar_gate}(net={net_missing},cjk={w.cjk_missing})",
                )
    if _LATEX_UNICODE_ERR_RX.search(ctx.err_head + "\n" + ctx.err_ctx):
        return FixActionResult(
            applied=True,
            fallback_engine="xelatex",
            detail="unicode_char_not_set_up",
        )
    return _NOT_APPLIED


GATE_RULES: Final[tuple[FixRule, ...]] = (
    FixRule(
        id="hjfy_sigsegv_fallback",
        phase="gate",
        order=-10.0,
        categories=frozenset(),
        engines=frozenset({"pdftex"}),
        fn=hjfy_sigsegv_fallback,
    ),
    FixRule(
        id="hjfy_unicode_pkg_fallback",
        phase="gate",
        order=-9.0,
        categories=frozenset(),
        engines=frozenset({"pdftex"}),
        fn=hjfy_unicode_pkg_fallback,
    ),
    FixRule(
        id="hjfy_missing_glyph_fallback",
        phase="gate",
        order=-8.0,
        categories=frozenset(),
        engines=frozenset({"pdftex"}),
        fn=hjfy_missing_glyph_fallback,
    ),
)
