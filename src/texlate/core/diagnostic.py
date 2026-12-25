r"""红线信号单源注册表（L0）：同一概念的多层拼写在此并列登记。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "ENGINE_RED_LINES",
    "LOGATTR_REDLINE_CLASSES",
    "LOGATTR_WARNING_RULES",
    "REDLINES",
    "REDLINES_BY_ID",
    "RULES_WARNINGS",
    "LayerSpec",
    "RedLine",
    "name_pattern",
]

_MISSCHAR_WINDOW: Final = (
    r"(?:(?!Missing character|in font )[^\n]){0,90}?"
    r"(?:\n(?:(?!Missing character|in font )[^\n]){0,90}?)?"
)
_MISSCHAR_GATE: Final = (
    r"Missing character:(?!" + _MISSCHAR_WINDOW + r"in font nullfont)"
)
_MISSCHAR_NULLFONT_PROBE: Final = (
    r"Missing character:(?=" + _MISSCHAR_WINDOW + r"in font nullfont)"
)


@dataclass(frozen=True, slots=True)
class LayerSpec:
    """某消费层对一条红线概念的发射名与检索模式。"""

    name: str
    pattern: str | None = None


@dataclass(frozen=True, slots=True)
class RedLine:
    """一条红线概念的全层登记。"""

    id: str
    engine: LayerSpec | None = None
    rules: LayerSpec | None = None
    logattr: LayerSpec | None = None
    logattr_redline: bool = False
    judge: LayerSpec | None = None
    concept_only: bool = False


REDLINES: Final[tuple[RedLine, ...]] = (
    RedLine(
        id="invalid_utf8",
        engine=LayerSpec("invalid_utf8", r"Invalid UTF-8 byte|replaced by U\+FFFD"),
        rules=LayerSpec(
            "invalid_utf8",
            r"Invalid UTF-8 byte|Missing character.*U\+FFFD|replaced by U\+FFFD",
        ),
        logattr=LayerSpec("invalid_utf8", r"Invalid UTF-8 byte|replaced by U\+FFFD"),
        logattr_redline=True,
    ),
    RedLine(
        id="fffd_glyph",
        engine=LayerSpec("fffd_glyph", _MISSCHAR_GATE + r'[^\n]*\((?:"|U\+)FFFD\)'),
        logattr=LayerSpec("fffd_glyph"),
        logattr_redline=True,
    ),
    RedLine(
        id="missing_char",
        engine=LayerSpec("missing_chars", _MISSCHAR_GATE),
        rules=LayerSpec("missing_char", _MISSCHAR_GATE),
        logattr=LayerSpec("missing_glyph", r"Missing character:"),
        logattr_redline=True,
        judge=LayerSpec("missing_character", _MISSCHAR_GATE),
    ),
    RedLine(
        id="missing_char_nullfont",
        logattr=LayerSpec("missing_glyph_nullfont", _MISSCHAR_NULLFONT_PROBE),
        judge=LayerSpec("missing_character_nullfont", _MISSCHAR_NULLFONT_PROBE),
    ),
    RedLine(
        id="missing_char_sweep",
        judge=LayerSpec("missing_character_sweep"),
    ),
    RedLine(
        id="missing_glyph_cjk",
        logattr=LayerSpec("missing_glyph_cjk"),
        logattr_redline=True,
    ),
    RedLine(
        id="missing_graphic",
        engine=LayerSpec(
            "missing_graphic",
            r"File `[^']+\.(?:pdf|png|jpg|jpeg|eps|mps|bb)' not found"
            r"|Cannot determine size of graphic|Unknown graphics extension",
        ),
        rules=LayerSpec(
            "missing_graphic",
            r"File `[^']+\.(eps|png|jpg|pdf)' not found|cannot (find|open) image",
        ),
        logattr=LayerSpec(
            "file_not_found",
            r"File `[^']+' not found|cannot (?:find|open)|Could not locate",
        ),
        logattr_redline=True,
    ),
    RedLine(
        id="degraded_file",
        engine=LayerSpec("degraded_file", r"^!.*(?:File|package)[^\n]*not found"),
        rules=LayerSpec("tectonic_degrade", r"^!+ .*not found"),
    ),
    RedLine(
        id="overfull_hbox",
        rules=LayerSpec("overfull_hbox", r"Overfull \\hbox"),
    ),
    RedLine(
        id="float_too_large",
        rules=LayerSpec("float_too_large", r"Float too large for page"),
    ),
    RedLine(
        id="undef_ref_warn",
        rules=LayerSpec(
            "undef_ref_warn",
            r"LaTeX Warning: (Reference|Citation|Label).{0,80}undefined"
            r"|There were undefined references",
        ),
    ),
    RedLine(
        id="bbl_version",
        rules=LayerSpec("bbl_version", r"is wrong format version"),
    ),
    RedLine(
        id="overfull_vbox",
        rules=LayerSpec("overfull_vbox", r"Overfull \\vbox"),
    ),
    RedLine(
        id="restatable_loss",
        judge=LayerSpec(
            "thm_restate_loaded",
            r"thm-restate\.sty|Package: thm-restate\b",
        ),
    ),
    RedLine(
        id="upstream_asset_absent",
        concept_only=True,
    ),
    RedLine(
        id="perpage_fnsymbol_firstpass",
        concept_only=True,
    ),
    RedLine(
        id="latex209_class_absent",
        concept_only=True,
    ),
)

REDLINES_BY_ID: Final[dict[str, RedLine]] = {r.id: r for r in REDLINES}


def name_pattern(spec: LayerSpec | None) -> tuple[str, str]:
    """层 spec 窄化为 ``(name, pattern)``——pattern 缺失属登记错误。"""
    if spec is None or spec.pattern is None:
        msg = "redline layer spec lacks pattern"
        raise ValueError(msg)
    return spec.name, spec.pattern


ENGINE_RED_LINES: Final[tuple[tuple[str, str], ...]] = tuple(
    name_pattern(r.engine) for r in REDLINES if r.engine is not None
)

RULES_WARNINGS: Final[tuple[tuple[str, str], ...]] = tuple(
    name_pattern(r.rules) for r in REDLINES if r.rules is not None
)

LOGATTR_REDLINE_CLASSES: Final[frozenset[str]] = frozenset(
    r.logattr.name for r in REDLINES if r.logattr is not None and r.logattr_redline
)

LOGATTR_WARNING_RULES: Final[dict[str, tuple[str, str]]] = {
    r.id: name_pattern(r.logattr)
    for r in REDLINES
    if r.logattr is not None and r.logattr.pattern is not None
}
