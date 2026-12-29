r"""日志配置单源（L0）——CLI/server 共用：``texlate`` logger handler、级别/env、secret scrub。"""

from __future__ import annotations

import contextlib
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console
from rich.logging import RichHandler

from texlate.core.config import ENV_LOG, ENV_LOG_FILE, env_opt, env_str
from texlate.core.text import SECRET_LOG_PATTERNS, SECRET_PATTERNS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

__all__ = [
    "ENV_LOG",
    "ENV_LOG_FILE",
    "SECRET_LOG_PATTERNS",
    "SECRET_PATTERNS",
    "RedactFilter",
    "configure_logging",
    "configure_server_logging",
    "install_log_scrub",
    "level_from_flags",
    "scrub",
]

_LEVEL_NAMES: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}

_MANAGED_ATTR = "_texlate_managed"
_LOG_FILE_MAX_BYTES = 4 * 1024 * 1024
_LOG_FILE_BACKUPS = 3


#: ``install_log_scrub`` 额外覆盖的具名 logger（uvicorn 系自带 handler，
#: propagate 链上各自独立判定；texlate 根包 logger 本身无 handler，
#: 挂上挡本源直写）。
_LOG_NAMES = ("texlate", "uvicorn", "uvicorn.error", "uvicorn.access")


def scrub(text: str, api_key: str = "", *, strict: bool = False) -> str:
    """显式 key 值 + 已知 secret 形态抹除（``strict=True`` 走严档表，默认宽档日志表）。"""
    out = text
    if api_key:
        out = out.replace(api_key, "***")
    patterns = SECRET_PATTERNS if strict else SECRET_LOG_PATTERNS
    for rx in patterns:
        out = rx.sub("***", out)
    return out


class RedactFilter(logging.Filter):
    """日志脱敏（第二道防线，防三方库把请求体打进 traceback）。"""

    def __init__(self, key_provider: Callable[[], Iterable[str]] | None = None) -> None:
        """key_provider: ``() -> Iterable[str]``，None 时只抹正则形态。"""
        super().__init__()
        self._key_provider = key_provider

    def _keys(self) -> list[str]:
        if callable(self._key_provider):
            try:
                return [k for k in self._key_provider() if k]
            except Exception:  # noqa: BLE001 -- 过滤器绝不能炸掉日志调用
                return []
        return []

    def _scrub(self, text: str) -> str:
        out = text
        for key in self._keys():
            out = out.replace(key, "***")
        return scrub(out)

    def filter(self, record: logging.LogRecord) -> bool:
        """命中 secret 形态时改写 msg 并清空 args（避免二次格式化还原）。"""
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 -- 同上，filter 不炸
            return True
        clean = self._scrub(msg)
        if clean != msg:
            record.msg = clean
            record.args = ()
        if record.exc_info:
            with contextlib.suppress(Exception):
                record.exc_text = self._scrub(
                    logging.Formatter().formatException(record.exc_info)
                )
        if record.stack_info:
            record.stack_info = self._scrub(record.stack_info)
        return True


def _resolve_level(level: str | int | None, default: int) -> int:
    """级别三来源：显式参 > ``TEXLATE_LOG`` env > ``default``。"""
    raw: str | int | None = level
    if raw is None:
        env = env_str(ENV_LOG)
        raw = env or default
    if isinstance(raw, int):
        return raw
    name = str(raw).strip().lower()
    if name in ("off", "none"):
        return logging.CRITICAL + 1
    return _LEVEL_NAMES.get(name, default)


def level_from_flags(verbose: int, quiet: int) -> int:
    """CLI ``-v/-q`` count 旗标 → 级别：-v INFO、-vv+ DEBUG、-q ERROR、-qq CRITICAL。"""
    if quiet >= 2:  # noqa: PLR2004
        return logging.CRITICAL
    if quiet:
        return logging.ERROR
    if verbose >= 2:  # noqa: PLR2004
        return logging.DEBUG
    if verbose:
        return logging.INFO
    return logging.WARNING


def _file_from_env(default: Path | None) -> Path | None:
    """``TEXLATE_LOG_FILE`` → 文件路径三态：未设/空 → ``default``；``off`` → None；其余 → 路径。"""
    raw = env_opt(ENV_LOG_FILE)
    if raw is None or not raw:
        return default
    if raw.lower() == "off":
        return None
    return Path(raw).expanduser()


def configure_logging(
    level: str | int | None = None,
    *,
    default: int = logging.WARNING,
    file: Path | str | None = None,
    console: Console | None = None,
    key_provider: Callable[[], Iterable[str]] | None = None,
) -> logging.Logger:
    """``texlate`` 顶层 logger 装 handler（幂等——重入先摘本函数装的件）。"""
    lg = logging.getLogger("texlate")
    lvl = _resolve_level(level, default)
    lg.setLevel(lvl)
    for h in [h for h in lg.handlers if getattr(h, _MANAGED_ATTR, False)]:
        lg.removeHandler(h)
        h.close()
    if lvl > logging.CRITICAL:
        return lg

    filt = RedactFilter(key_provider)
    sh = RichHandler(
        console=console or Console(stderr=True),
        level=lvl,
        markup=False,
        rich_tracebacks=True,
        show_path=False,
    )
    sh.setFormatter(logging.Formatter("%(message)s"))
    setattr(sh, _MANAGED_ATTR, True)
    sh.addFilter(filt)
    lg.addHandler(sh)

    if file is not None:
        fp = Path(file).expanduser()
        try:
            fp.parent.mkdir(parents=True, exist_ok=True)
            fh = RotatingFileHandler(
                fp,
                maxBytes=_LOG_FILE_MAX_BYTES,
                backupCount=_LOG_FILE_BACKUPS,
                encoding="utf-8",
            )
        except OSError as e:
            lg.warning("日志文件不可用 %s: %s——仅 stderr", fp, e)
        else:
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
            )
            setattr(fh, _MANAGED_ATTR, True)
            fh.addFilter(filt)
            lg.addHandler(fh)
    return lg


def configure_server_logging(data_dir: Path) -> Path | None:
    """Server 入口日志装配：stderr（default INFO）+ ``<data_dir>/logs/texlate.log`` 轮转文件。"""
    file = _file_from_env(data_dir / "logs" / "texlate.log")
    configure_logging(default=logging.INFO, file=file)
    return file


def install_log_scrub(
    key_provider: Callable[[], Iterable[str]] | None = None,
) -> RedactFilter:
    """把 :class:`RedactFilter` 挂到 root logger 与其全部现有 handler。

    语义坑：logger 级 filter 只在记录「本源」logger 上判定，传播链上
    每个 handler 独立判定——所以 root logger 本体（拦直接
    ``logging.warning(...)`` 的本源记录）+ root handlers（拦
    ``texlate.*``/三方传播上来的记录）+ uvicorn 系私有 handler 都要挂。
    重复调用先卸旧 filter 再挂新的（key_provider 轮换/多次装配幂等）。
    须在 uvicorn log config 就绪后调用（app lifespan 起点）。
    """
    filt = RedactFilter(key_provider)
    loggers = [logging.getLogger(), *(logging.getLogger(n) for n in _LOG_NAMES)]
    for lg in loggers:
        # 快照后再卸——removeFilter 原地改 filters，边遍历边删会跳过后邻旧件
        for old in [f for f in lg.filters if isinstance(f, RedactFilter)]:
            lg.removeFilter(old)
        lg.addFilter(filt)
        for h in lg.handlers:
            for old in [f for f in h.filters if isinstance(f, RedactFilter)]:
                h.removeFilter(old)
            h.addFilter(filt)
    return filt
