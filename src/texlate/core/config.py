r"""L0 环境配置与开关单源 —— ``TEXLATE_*`` env 名表、读取器、白名单透传与时间戳。"""

from __future__ import annotations

import math
import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Any

__all__ = [
    "DEFAULT_BIND_HOST",
    "DEFAULT_BIND_PORT",
    "ENV_API_KEY",
    "ENV_AUTO_GLOSSARY",
    "ENV_BABELDOC_TIMEOUT",
    "ENV_BASE_URL",
    "ENV_CACHE",
    "ENV_CACHE_DIR",
    "ENV_CACHE_SCOPE",
    "ENV_COMPILE_TIMEOUT",
    "ENV_DATA_DIR",
    "ENV_DIALECT",
    "ENV_ENV_JUDGE",
    "ENV_FIXLOOP_LLM",
    "ENV_FRONT_MATTER",
    "ENV_GATEWAY_KEY",
    "ENV_LOG",
    "ENV_LOG_FILE",
    "ENV_MODE",
    "ENV_MODEL",
    "ENV_NODE",
    "ENV_NO_BWRAP",
    "ENV_NO_DOWNLOAD",
    "ENV_NO_FIXLOOP",
    "ENV_NO_LOGFIX",
    "ENV_NO_RESID_SWEEP",
    "ENV_NO_SEQ_MARKS",
    "ENV_OFFLINE",
    "ENV_SHARE_DIR",
    "ENV_SPA_DIR",
    "ENV_STREAM_FALLBACK",
    "ENV_TEX_BUNDLE",
    "ENV_TLMGR_CACHE",
    "ENV_TLNET",
    "ENV_TRANSLATOR",
    "ENV_TS_NODE_PATH",
    "ENV_TS_WORKER",
    "_ENV_KEEP_PREFIXES",
    "_FALSE_WORDS",
    "_TRUE_WORDS",
    "env_flag",
    "env_float",
    "env_opt",
    "env_raw",
    "env_str",
    "env_switch",
    "filtered_env",
    "opt_switch",
    "translator_mode",
    "utc_now",
]

# ------------------------------------------------------------------ env 名表
ENV_API_KEY: Final = "TEXLATE_API_KEY"
ENV_AUTO_GLOSSARY: Final = "TEXLATE_AUTO_GLOSSARY"
ENV_BABELDOC_TIMEOUT: Final = "TEXLATE_BABELDOC_TIMEOUT"
ENV_BASE_URL: Final = "TEXLATE_BASE_URL"
ENV_CACHE: Final = "TEXLATE_CACHE"
ENV_CACHE_DIR: Final = "TEXLATE_CACHE_DIR"
ENV_CACHE_SCOPE: Final = "TEXLATE_CACHE_SCOPE"
ENV_COMPILE_TIMEOUT: Final = "TEXLATE_COMPILE_TIMEOUT"
ENV_DATA_DIR: Final = "TEXLATE_DATA_DIR"
ENV_DIALECT: Final = "TEXLATE_DIALECT"
ENV_ENV_JUDGE: Final = "TEXLATE_ENV_JUDGE"
ENV_FIXLOOP_LLM: Final = "TEXLATE_FIXLOOP_LLM"
ENV_FRONT_MATTER: Final = "TEXLATE_FRONT_MATTER"
ENV_GATEWAY_KEY: Final = "TEXLATE_GATEWAY_KEY"
ENV_LOG: Final = "TEXLATE_LOG"
ENV_LOG_FILE: Final = "TEXLATE_LOG_FILE"
ENV_MODE: Final = "TEXLATE_MODE"
ENV_MODEL: Final = "TEXLATE_MODEL"
ENV_NO_BWRAP: Final = "TEXLATE_NO_BWRAP"
ENV_NO_DOWNLOAD: Final = "TEXLATE_NO_DOWNLOAD"
ENV_NO_FIXLOOP: Final = "TEXLATE_NO_FIXLOOP"
ENV_NO_LOGFIX: Final = "TEXLATE_NO_LOGFIX"
ENV_NO_RESID_SWEEP: Final = "TEXLATE_NO_RESID_SWEEP"
ENV_NO_SEQ_MARKS: Final = "TEXLATE_NO_SEQ_MARKS"
ENV_NODE: Final = "TEXLATE_NODE"
ENV_OFFLINE: Final = "TEXLATE_OFFLINE"
ENV_SHARE_DIR: Final = "TEXLATE_SHARE_DIR"
ENV_SPA_DIR: Final = "TEXLATE_SPA_DIR"
ENV_STREAM_FALLBACK: Final = "TEXLATE_STREAM_FALLBACK"
ENV_TEX_BUNDLE: Final = "TEXLATE_TEX_BUNDLE"
ENV_TLMGR_CACHE: Final = "TEXLATE_TLMGR_CACHE"
ENV_TLNET: Final = "TEXLATE_TLNET"
ENV_TRANSLATOR: Final = "TEXLATE_TRANSLATOR"
ENV_TS_NODE_PATH: Final = "TEXLATE_TS_NODE_PATH"
ENV_TS_WORKER: Final = "TEXLATE_TS_WORKER"

# ------------------------------------------------------------------ env 读取
_TRUE_WORDS: Final = frozenset({"1", "true", "yes", "on"})
_FALSE_WORDS: Final = frozenset({"0", "false", "no", "off"})

#: 编译子进程白名单保留的 env 前缀（TeX/kpathsea + hjfy-pdflatex 配置面）。
_ENV_KEEP_PREFIXES: Final[tuple[str, ...]] = (
    "TEXMF",
    "TEXINPUTS",
    "TEXFORMATS",
    "BIBINPUTS",
    "BSTINPUTS",
    "TFMFONTS",
    "VFFONTS",
    "T1FONTS",
    "TTFONTS",
    "OPENTYPEFONTS",
    "TEXFONTMAPS",
    "ENCFONTS",
    "XDVIFONTS",
    "HJFY_",
)


def env_flag(name: str, *, default: bool) -> bool:
    """读布尔 env：``1/true/yes/on``（strip+lower 后）为真；未设置取 ``default``。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_WORDS


def env_switch(name: str, *, explicit: bool | None, default: bool) -> bool:
    """三态开关归一：显式参数优先，``None`` 才读 ``env_flag``。"""
    return explicit if explicit is not None else env_flag(name, default=default)


def opt_switch(
    options: Mapping[str, Any] | None,
    key: str,
    env_on: Callable[[], bool],
    *,
    explicit: bool | None = None,
) -> bool:
    """「``explicit`` > ``options[key]`` > ``env_on()``」三层开关决议单源。"""
    if explicit is not None:
        return explicit
    if options is not None:
        v = options.get(key)
        if v is not None:
            if isinstance(v, bool):
                return v
            return str(v).strip().lower() not in _FALSE_WORDS
    return env_on()


def env_float(name: str, default: float) -> float:
    """读浮点 env：strip 后 ``float()`` 解析；未设置/解析失败/nan/inf 一律回 ``default``。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        v = float(raw.strip())
    except ValueError:
        return default
    return v if math.isfinite(v) else default


def env_str(name: str) -> str:
    """读字符串 env：strip+lower 归一返回；未设置返 ``""``。"""
    return os.environ.get(name, "").strip().lower()


def env_raw(name: str) -> str:
    """读字符串 env：strip 归一但**不** lower；未设置返 ``""``。"""
    return os.environ.get(name, "").strip()


def env_opt(name: str) -> str | None:
    """读字符串 env：未设置 → ``None``；已设置 → strip 后原样（空串保留）。"""
    raw = os.environ.get(name)
    return raw.strip() if raw is not None else None


def translator_mode() -> str:
    """``TEXLATE_TRANSLATOR`` 归一读取：``env_str`` 口径，未设/置空 → ``""``。"""
    return env_str(ENV_TRANSLATOR)


# ------------------------------------------------------------ 派生共享件

#: local 形态缺省绑定面——``cli.web``/``server.__main__`` 两入口同值。
DEFAULT_BIND_HOST: Final = "127.0.0.1"
DEFAULT_BIND_PORT: Final = 8765


def utc_now() -> str:
    """UTC 秒级时间戳，canonical Z 形（``2026-09-21T12:34:56Z``）。"""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def filtered_env(
    exact: set[str] | frozenset[str],
    prefixes: tuple[str, ...] = _ENV_KEEP_PREFIXES,
    forced: dict[str, str] | None = None,
) -> dict[str, str]:
    """子进程 env 白名单透传：``exact`` 名集 ∪ ``prefixes`` 前缀命中 + ``forced`` 尾写覆盖。"""
    env = {k: v for k, v in os.environ.items() if k in exact or k.startswith(prefixes)}
    if forced:
        env.update(forced)
    return env
