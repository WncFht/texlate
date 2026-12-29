"""Model capability and wire-text adapters isolating single-segment protocols (e.g. Hy-MT3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from texlate.llm.protocol import hymt

if TYPE_CHECKING:
    from collections.abc import Callable


class PrepareTextFn(Protocol):
    """Prepare a segment for model input, returning ``(user_text, temp_tag_table)``."""

    def __call__(
        self, source: str, target: str, *, retry: bool
    ) -> tuple[str, dict[str, str]]:
        """Encode ``source`` for ``target`` language, returning ``(user_text, table)``."""
        ...


def _identity_prepare(
    source: str, target: str, *, retry: bool
) -> tuple[str, dict[str, str]]:
    _ = target, retry
    return source, {}


def _identity_restore(text: str, _table: dict[str, str]) -> str | None:
    return text


@dataclass(frozen=True, slots=True)
class ModelAdapter:
    """Capability flags and wire-text hooks for a translation model family."""

    name: str
    supports_system: bool = True
    supports_batch: bool = True
    supports_sent_groups: bool = True
    supports_slots: bool = True
    allow_fallback: bool = True
    prepare_text: PrepareTextFn = _identity_prepare
    restore_text: Callable[[str, dict[str, str]], str | None] = _identity_restore
    fixed_temperature: float | None = None
    fixed_extra: tuple[tuple[str, Any], ...] = ()
    max_tokens_cap: int | None = None


DEFAULT_ADAPTER = ModelAdapter(name="default")
NO_FALLBACK_ADAPTER = ModelAdapter(name="no_fallback", allow_fallback=False)
HYMT_ADAPTER = ModelAdapter(
    name="hymt",
    supports_system=False,
    supports_batch=False,
    supports_sent_groups=False,
    supports_slots=False,
    allow_fallback=False,
    prepare_text=hymt.encode,
    restore_text=hymt.decode,
    fixed_temperature=0.0,
    fixed_extra=(("seed", 7),),
    max_tokens_cap=2048,
)

_NO_FALLBACK_LEAVES = frozenset({"deepseek-v4.1-flash", "deepseek-v4-flash"})


def adapter_for(model: str) -> ModelAdapter:
    """Return the capability adapter for ``model`` (empty/unknown → ``DEFAULT_ADAPTER``)."""
    if model and hymt.is_hymt(model):
        return HYMT_ADAPTER
    if model and model.rsplit("/", 1)[-1].lower() in _NO_FALLBACK_LEAVES:
        return NO_FALLBACK_ADAPTER
    return DEFAULT_ADAPTER


__all__ = [
    "DEFAULT_ADAPTER",
    "HYMT_ADAPTER",
    "NO_FALLBACK_ADAPTER",
    "ModelAdapter",
    "PrepareTextFn",
    "adapter_for",
]
