r"""机位实参标识符白名单与 ``_is_ident`` 谓词。"""

from __future__ import annotations

import re

__all__ = [
    "_BROADCAST_KINDS",
    "_IDENT_KVNL_KINDS",
    "_IDENT_KVNL_RX",
    "_IDENT_LOOSE_KINDS",
    "_IDENT_LOOSE_RX",
    "_IDENT_SPEC_KINDS",
    "_IDENT_SPEC_PREFIX",
    "_IDENT_SPEC_RX",
    "_IDENT_STRICT_RX",
    "_KVNL_SHAPE_RX",
    "_is_ident",
]

_IDENT_STRICT_RX = re.compile(r"[A-Za-z0-9@._/:+*!,=~-]+")
_IDENT_LOOSE_RX = re.compile(r"[A-Za-z0-9@._/:+*!,=~ '()&-]+")
_IDENT_LOOSE_KINDS = frozenset({"font"})
_IDENT_SPEC_RX = re.compile(r"[\t\n\r -~]+")
_IDENT_SPEC_PREFIX = "colspec"
# 勿并入 _IDENT_KVNL_KINDS：pgtable 纯数值表不含 = , #
_IDENT_SPEC_KINDS = frozenset({"inferkv", "primgap", "pgtable"})
# 须含 [=,#] kv 形，防散文花括号组误匹配
_IDENT_KVNL_RX = re.compile(r"[\t\n\r -~]+")
_KVNL_SHAPE_RX = re.compile(r"[=,#]")
_IDENT_KVNL_KINDS = frozenset({"tcbopt"})
_BROADCAST_KINDS = frozenset({"primgap"})


def _is_ident(arg: str, kind: str) -> bool:
    if kind in _IDENT_KVNL_KINDS:
        return (
            _IDENT_KVNL_RX.fullmatch(arg) is not None
            and _KVNL_SHAPE_RX.search(arg) is not None
        )
    if kind.startswith(_IDENT_SPEC_PREFIX) or kind in _IDENT_SPEC_KINDS:
        return _IDENT_SPEC_RX.fullmatch(arg) is not None
    rx = _IDENT_LOOSE_RX if kind in _IDENT_LOOSE_KINDS else _IDENT_STRICT_RX
    return rx.fullmatch(arg) is not None
