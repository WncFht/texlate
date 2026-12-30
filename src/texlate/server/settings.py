"""本地设置存储层（``settings.json``），由 ``SettingsModel`` 提供单源校验与默认值。"""

from __future__ import annotations

import copy
import json
import logging
import threading
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from texlate.core.config import ENV_MODE, ENV_SHARE_DIR, env_raw, env_str
from texlate.core.fs import atomic_json, data_root
from texlate.server.schemas.settings import (
    COMPILE_TIMEOUT_MAX_S,
    DEFAULT_COMPILE_TIMEOUT_S,
    SETTINGS_FIELDS,
    SettingsModel,
)

log = logging.getLogger(__name__)

SETTINGS_FILE: Final = "settings.json"
UPLOAD_CAP: Final = 80 * 1024 * 1024
INFLATED_CAP: Final = 300 * 1024 * 1024
MAX_FILES: Final = 4000
_LOAD_CTX: Final[dict[str, bool]] = {"verify_glossary_dir": False, "tolerant": True}


def data_dir() -> Path:
    """数据目录：``TEXLATE_DATA_DIR`` > ``~/.texlate``；mkdir 0700。"""
    root = data_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def server_mode() -> str:
    """``TEXLATE_MODE``：``local``（默认）| ``server``（多租户部署形态）。"""
    return env_str(ENV_MODE) or "local"


def share_dir(root: Path | None = None) -> Path:
    """共享包发布目录：``TEXLATE_SHARE_DIR`` > ``<root>/share``（惰性建目录）。"""
    raw = env_raw(ENV_SHARE_DIR)
    if raw:
        return Path(raw).expanduser()
    return (root if root is not None else data_dir()) / "share"


def _format_validation_error(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
        for e in exc.errors()[:3]
    )


class SettingsStore:
    """``settings.json``（0600 原子写）存储，带 ``(mtime_ns, size)`` 缓存与深拷贝出参。"""

    FIELDS = SETTINGS_FIELDS

    def __init__(self, root: Path) -> None:
        """``root`` 为已建妥的数据目录。"""
        self.root = root
        self.path = root / SETTINGS_FILE
        self._save_lock = threading.Lock()
        self._load_cache: tuple[tuple[int, int] | None, dict[str, Any]] | None = None
        self._load_lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        """读取 ``settings.json`` 并返回深拷贝；缺失或字段损坏按字段回落默认值。"""
        try:
            st = self.path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        with self._load_lock:
            if self._load_cache is not None and self._load_cache[0] == sig:
                return copy.deepcopy(self._load_cache[1])
            data: dict[str, Any] = {}
            if sig is not None:
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        data = {k: raw[k] for k in self.FIELDS if k in raw}
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
                    log.warning("settings.json 损坏（%s）→ 用默认值", e)
            out = self._normalize(data)
            self._load_cache = (sig, out)
            return copy.deepcopy(out)

    @staticmethod
    def _normalize(data: dict[str, Any]) -> dict[str, Any]:
        """读盘归一化：优先整表快路径，校验失败再降级为逐字段容错回落。"""
        try:
            return SettingsModel.model_validate(data, context=_LOAD_CTX).model_dump()
        except ValidationError:
            defaults = SettingsModel().model_dump()
            for key, raw_val in data.items():
                try:
                    validated = SettingsModel.model_validate(
                        {key: raw_val}, context=_LOAD_CTX
                    )
                    defaults[key] = getattr(validated, key)
                except ValidationError:
                    log.warning(
                        "settings.json 字段 %s 非法值已回落默认: %r", key, raw_val
                    )
            return defaults

    def save(self, updates: dict[str, Any]) -> dict[str, Any]:
        """合并更新 → ``SettingsModel`` 严格校验 → 0600 原子写。"""
        with self._save_lock:
            old = self.load()
            values = {k: v for k, v in updates.items() if k in self.FIELDS}
            try:
                merged = SettingsModel.model_validate(
                    old | values,
                    context={"verify_glossary_dir": "glossary_dir" in values},
                ).model_dump()
            except ValidationError as e:
                raise ValueError(_format_validation_error(e)) from e
            atomic_json(self.path, merged)
            self.path.chmod(0o600)
            with self._load_lock:
                self._load_cache = None
            return merged


__all__ = [
    "COMPILE_TIMEOUT_MAX_S",
    "DEFAULT_COMPILE_TIMEOUT_S",
    "INFLATED_CAP",
    "MAX_FILES",
    "SETTINGS_FILE",
    "UPLOAD_CAP",
    "SettingsStore",
    "data_dir",
    "server_mode",
    "share_dir",
]
