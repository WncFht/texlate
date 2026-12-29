"""``export`` 网关臂 client 回收契约：``_export_translator`` 暴露 ``aclose``。

网关 ``ChatClient`` 自持 httpx 池绑在管线 loop 上，由调用方（``cli/export.py``）
在 ``finally`` 内 ``await translator.aclose()``；本文件钉死网关臂产的
translator 暴露 ``aclose`` 且委托 ``client.aclose``。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from texlate.cli.export import _export_translator
from texlate.llm.translator import GatewayTranslator

if TYPE_CHECKING:
    import pytest


def test_gateway_arm_translator_exposes_aclose(
    clean_env: pytest.MonkeyPatch,
) -> None:
    """网关臂 translator 暴露 ``aclose`` 且委托自持 client。"""
    clean_env.setenv("TEXLATE_API_KEY", "k-test")
    t = _export_translator(None, mock=False)
    assert isinstance(t, GatewayTranslator)
    aclose = getattr(t, "aclose", None)
    assert callable(aclose)
    seen: list[asyncio.AbstractEventLoop] = []

    async def _spy() -> None:
        seen.append(asyncio.get_running_loop())

    clean_env.setattr(t.client, "aclose", _spy)
    asyncio.run(aclose())
    assert len(seen) == 1  # aclose 真委托到 client.aclose
