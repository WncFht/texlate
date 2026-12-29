"""``[[TYPE_n]]`` 占位符签发与正则。"""

from __future__ import annotations

import re

from texlate.core.models import (  # noqa: F401 -- re-export
    PH_RX,
    PhIssuer,
)
from texlate.latex.model import PhType

CHUNK_RX = re.compile(r"\[\[CHUNK_(\d+)\]\]")


class PlaceholderIssuer(PhIssuer):
    r"""接受 ``PhType`` 枚举的占位符签发器。"""

    def new(
        self,
        typ: PhType | str,
        body: str,
        ph_map: dict[str, str],
        reserved: set[str] | frozenset[str] | None = None,
    ) -> str:
        """签发 ``[[TYPE_n]]`` 并避让 ``reserved`` 字面集合。"""
        return super().new(
            typ.name if isinstance(typ, PhType) else typ, body, ph_map, reserved
        )
