"""Clean-Slate 编译引擎内核出口（静态导出，零 PEP 562 门面）。"""

from __future__ import annotations

from texlate.compile.engine.base import (
    ADAPTIVE_PASS_CAP,
    DEFAULT_TIMEOUT,
    MAX_PASSES,
    AnchorStyle,
    CompRes,
    Engine,
    EngineFamily,
    _TeXLiveBase,
    driver_fatal_of,
)
from texlate.compile.engine.hjfy import (
    HJFY_CJK_DEFAULT_SCALE,
    HJFY_ZH_LOCALIZATION,
    HjfyPdflatexEngine,
)
from texlate.compile.engine.route import (
    ENGINE_NAMES,
    UNICODE_ENGINE_PKG_RX,
    RouteDecision,
    engine_for,
    prepare_build,
    route_project,
)
from texlate.compile.engine.xelatex import (
    ACM_BASELINESTRETCH_GUARD,
    CJK_FIRST_USE_WARMUP,
    CJK_MATH_FALLBACK,
    CJK_PRESENT_RE,
    CTEX_LINE,
    PIXEL_COMPATIBILITY,
    TIE_ACCENT_FIX,
    XECJK_BLOCK,
    XETEX_EARLY_DEFS,
    InjectRejectError,
    XelatexEngine,
    inject_xetex_cjk,
)

__all__ = [
    "ACM_BASELINESTRETCH_GUARD",
    "ADAPTIVE_PASS_CAP",
    "CJK_FIRST_USE_WARMUP",
    "CJK_MATH_FALLBACK",
    "CJK_PRESENT_RE",
    "CTEX_LINE",
    "DEFAULT_TIMEOUT",
    "ENGINE_NAMES",
    "HJFY_CJK_DEFAULT_SCALE",
    "HJFY_ZH_LOCALIZATION",
    "MAX_PASSES",
    "PIXEL_COMPATIBILITY",
    "TIE_ACCENT_FIX",
    "UNICODE_ENGINE_PKG_RX",
    "XECJK_BLOCK",
    "XETEX_EARLY_DEFS",
    "AnchorStyle",
    "CompRes",
    "Engine",
    "EngineFamily",
    "HjfyPdflatexEngine",
    "InjectRejectError",
    "RouteDecision",
    "XelatexEngine",
    "_TeXLiveBase",
    "driver_fatal_of",
    "engine_for",
    "inject_xetex_cjk",
    "prepare_build",
    "route_project",
]
