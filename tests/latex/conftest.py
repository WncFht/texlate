"""``tests/latex/`` 局部 conftest：转导根 ``tests/conftest.py`` 符号，并隔离 Wave 1 阶段未接线的 ``pipeline`` 导入。"""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

_root_path = Path(__file__).resolve().parents[1] / "conftest.py"
_root_spec = importlib.util.spec_from_file_location(
    "_texlate_root_conftest", _root_path
)
if _root_spec is not None and _root_spec.loader is not None:
    _root_mod = importlib.util.module_from_spec(_root_spec)
    _root_spec.loader.exec_module(_root_mod)
    globals().update(
        {k: v for k, v in vars(_root_mod).items() if not k.startswith("__")}
    )


@pytest.fixture(autouse=True)
def _restore_log_filters() -> Iterator[None]:
    """覆盖根 ``tests/conftest.py`` 同名 teardown fixture，避免未接线 ``pipeline.logfix`` 阻断纯 latex 单测。"""
    yield
    try:
        from texlate.server.settings import RedactFilter  # noqa: PLC0415
    except ImportError:
        return
    root_logger = logging.getLogger()
    loggers = [
        root_logger,
        *(
            lg
            for lg in logging.Logger.manager.loggerDict.values()
            if isinstance(lg, logging.Logger)
        ),
    ]
    for lg in loggers:
        lg.filters[:] = [f for f in lg.filters if not isinstance(f, RedactFilter)]
        for handler in lg.handlers:
            handler.filters[:] = [
                f for f in handler.filters if not isinstance(f, RedactFilter)
            ]
