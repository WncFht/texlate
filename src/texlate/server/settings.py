"""本地设置存储层（``settings.json``），保存任务策略、并发、配额与外观配置。"""

from __future__ import annotations

import copy
import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

from texlate.compile.engine import DEFAULT_TIMEOUT
from texlate.core.config import (
    ENV_MODE,
    ENV_SHARE_DIR,
    env_raw,
    env_str,
)
from texlate.core.fs import atomic_json, data_root
from texlate.server.schemas.common import ENGINE_NAMES, TARGET_LANGS

log = logging.getLogger(__name__)

DEFAULT_TARGET_LANG = "zh-CN"

SETTINGS_FILE = "settings.json"

UPLOAD_CAP = 80 * 1024 * 1024
INFLATED_CAP = 300 * 1024 * 1024
MAX_FILES = 4000

ENGINES = ENGINE_NAMES

DEFAULT_COMPILE_TIMEOUT_S = DEFAULT_TIMEOUT
COMPILE_TIMEOUT_MAX_S = 86400.0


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


def _check_glossary_dir(value: object) -> str:
    """``glossary_dir`` 校验：空串放行（=仅 workdir 根）；否则须已存在的绝对目录。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    gdir = Path(raw).expanduser()
    if not gdir.is_absolute():
        msg = "glossary_dir 必须是绝对路径"
        raise ValueError(msg)
    if not gdir.is_dir():
        msg = f"glossary_dir 不存在或不是目录: {gdir}"
        raise ValueError(msg)
    return str(gdir)


def _parse_origin(value: object) -> str | None:
    """将 CORS origin 归一为小写 ``scheme://host[:port]``（匹配浏览器 Origin 序列化）；非法返 ``None``。"""
    o = str(value or "").strip().rstrip("/")
    if not o:
        return None
    try:
        o.encode("utf-8")
    except UnicodeEncodeError:
        return None
    try:
        u = urlsplit(o)
        port = u.port  # 惰性端口校验——``h:abc``/``h:99999`` 访问才炸
    except ValueError:
        return None
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or "@" in u.netloc  # 含 ``@host`` 空 userinfo 形
        or (port is None and u.netloc.endswith(":"))  # ``h:``——``@`` 上条已拒
        or u.query
        or u.fragment
        or u.path not in ("", "/")
    ):
        return None
    host = u.hostname
    if ":" in host:  # IPv6 字面量补回方括号
        host = f"[{host}]"
    # 浏览器 Origin 头省略默认端口，剥除 :80/:443 防静默失配
    if port == (80 if u.scheme == "http" else 443):
        port = None
    netloc = host if port is None else f"{host}:{port}"
    return f"{u.scheme}://{netloc}"


def _check_cors_origins(value: object) -> list[str]:
    """``cors_origins`` 校验：字符串数组逐项过 ``_parse_origin``，去重保序。"""
    if not isinstance(value, list) or not all(isinstance(o, str) for o in value):
        msg = "cors_origins 必须是字符串数组"
        raise ValueError(msg)
    out: list[str] = []
    for raw in value:
        o = _parse_origin(raw)
        if o is None:
            msg = f"invalid cors origin: {raw!r}（须 http(s)://host[:port]）"
            raise ValueError(msg)
        out.append(o)
    return list(dict.fromkeys(out))


def _check_concurrency(value: object) -> int:
    """``concurrency`` 校验：可转 int 并 clamp 1–16。"""
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        msg = "concurrency 须为可转 int 的值（clamp 1–16）"
        raise ValueError(msg)  # noqa: TRY004 -- settings write contract normalizes to ValueError
    try:
        return max(1, min(16, int(value)))
    except (TypeError, ValueError, OverflowError):
        msg = "concurrency 须为可转 int 的值（clamp 1–16）"
        raise ValueError(msg) from None


def _check_quota(value: object, name: str) -> int:
    """配额字段校验：非负 int（0=不限）。"""
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        msg = f"{name} 必须是非负整数"
        raise ValueError(msg)  # noqa: TRY004 -- settings write contract normalizes to ValueError
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        msg = f"{name} 必须是非负整数"
        raise ValueError(msg) from None
    if n < 0:
        msg = f"{name} 必须是非负整数"
        raise ValueError(msg)
    return n


def _check_compile_timeout(value: object) -> float:
    """``compile_timeout`` 校验：可转 float 秒数，clamp 1–86400。"""
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        msg = f"compile_timeout 须为可转数值的秒数（clamp 1–{COMPILE_TIMEOUT_MAX_S:g}）"
        raise ValueError(msg)  # noqa: TRY004 -- settings write contract normalizes to ValueError
    try:
        return max(1.0, min(COMPILE_TIMEOUT_MAX_S, float(value)))
    except (TypeError, ValueError, OverflowError):
        msg = f"compile_timeout 须为可转数值的秒数（clamp 1–{COMPILE_TIMEOUT_MAX_S:g}）"
        raise ValueError(msg) from None


def _check_enum(name: str, allowed: Collection[str]) -> Callable[[Any], Any]:
    """写入端枚举校验工厂：非白名单值抛出 ``ValueError``（与 ``_load_enum`` 对称）。"""

    def check(value: object) -> object:
        if value not in allowed:
            msg = f"{name} ∈ {sorted(allowed)}"
            raise ValueError(msg)
        return value

    return check


def _load_origins(value: object) -> list[str]:
    """``cors_origins`` 容错读：非法项记 warning 丢弃（手改文件不炸 load）。"""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for raw in value:
        o = _parse_origin(raw)
        if o is None:
            log.warning("settings.json cors_origins 非法项已丢弃: %r", raw)
        else:
            out.append(o)
    return list(dict.fromkeys(out))


def _load_str(value: object, default: str) -> str:
    """字符串容错读：含孤 surrogate（不可 UTF-8 编码）时回落默认以自愈 ``save()``。"""
    s = str(value or default)
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        return default
    return s


def _load_enum(value: object, allowed: Collection[str], default: str) -> str:
    """枚举字段容错读：文件被手动改为非白名单值时回退默认，避免对外返回非法值。"""
    s = _load_str(value, default)
    if s not in allowed:
        log.warning("settings.json 非法枚举值已回落默认: %r → %r", s, default)
        return default
    return s


def _load_quota(value: object) -> int:
    """配额字段容错读：非法/负值 → 0（不限）。"""
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _load_concurrency(value: object) -> int:
    """``concurrency`` 容错读：非法值回落 10，并 clamp 到 1–16。"""
    raw = value or 10
    if not isinstance(raw, (str, bytes, bytearray, int, float)):
        return 10
    try:
        return max(1, min(16, int(raw)))
    except (TypeError, ValueError, OverflowError):
        return 10


def _load_compile_timeout(value: object) -> float:
    """``compile_timeout`` 容错读：非法/越界 → ``DEFAULT_COMPILE_TIMEOUT_S``。"""
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return DEFAULT_COMPILE_TIMEOUT_S
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_COMPILE_TIMEOUT_S
    return v if 0.0 < v <= COMPILE_TIMEOUT_MAX_S else DEFAULT_COMPILE_TIMEOUT_S


def _load_bool(value: object, *, default: bool) -> bool:
    """布尔容错读：字符串按 falsy 集解析，避免 ``"false"``/``"0"`` 被误判为 ``True``。"""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)


@dataclass(frozen=True, slots=True)
class _FieldSpec:
    """``settings.json`` 单字段声明（读写容错与校验单源）。"""

    name: str
    scalar: type | None
    load: Callable[[Any], Any]
    check: Callable[[Any], Any] | None


_FIELD_SPECS: tuple[_FieldSpec, ...] = (
    _FieldSpec(
        "target_lang",
        str,
        lambda v: _load_enum(v, TARGET_LANGS, DEFAULT_TARGET_LANG),
        _check_enum("target_lang", TARGET_LANGS),
    ),
    _FieldSpec("glossary", str, lambda v: _load_str(v, ""), None),
    _FieldSpec("glossary_dir", str, lambda v: _load_str(v, ""), _check_glossary_dir),
    _FieldSpec("concurrency", None, _load_concurrency, _check_concurrency),
    _FieldSpec("compile_timeout", None, _load_compile_timeout, _check_compile_timeout),
    _FieldSpec(
        "engine",
        str,
        lambda v: _load_enum(v, ENGINES, "auto"),
        _check_enum("engine", ENGINES),
    ),
    _FieldSpec(
        "context_guidance",
        bool,
        lambda v: _load_bool(v, default=True),
        None,
    ),
    _FieldSpec("cors_origins", None, _load_origins, _check_cors_origins),
    _FieldSpec(
        "quota_max_tasks",
        None,
        _load_quota,
        lambda v: _check_quota(v, "quota_max_tasks"),
    ),
    _FieldSpec(
        "quota_max_bytes",
        None,
        _load_quota,
        lambda v: _check_quota(v, "quota_max_bytes"),
    ),
    _FieldSpec(
        "retention_days",
        None,
        _load_quota,
        lambda v: _check_quota(v, "retention_days"),
    ),
    _FieldSpec(
        "retention_max_gb",
        None,
        _load_quota,
        lambda v: _check_quota(v, "retention_max_gb"),
    ),
)

_FIELD_NAMES = tuple(spec.name for spec in _FIELD_SPECS)

#: 新增标量类型时须同步扩充
_SCALAR_LABEL: Final[dict[type, str]] = {str: "字符串", bool: "布尔值"}


def _normalize_updates(values: dict[str, Any]) -> None:
    """就地校验并归一化待写入字段（先标量类型检查，再运行 ``check``）。"""
    for spec in _FIELD_SPECS:
        if (
            spec.name in values
            and spec.scalar is not None
            and not isinstance(values[spec.name], spec.scalar)
        ):
            msg = f"{spec.name} 必须是{_SCALAR_LABEL[spec.scalar]}"
            raise ValueError(msg)
    for spec in _FIELD_SPECS:
        if spec.name in values and spec.check is not None:
            values[spec.name] = spec.check(values[spec.name])


class SettingsStore:
    """``settings.json``（0600 原子写）任务策略/外观键存储（带 mtime 缓存与深拷贝出参）。"""

    FIELDS = _FIELD_NAMES

    def __init__(self, root: Path) -> None:
        """Root = 数据目录（已 0700 建妥）。"""
        self.root = root
        self.path = root / SETTINGS_FILE
        #: 保护 to_thread 并发 PUT 的 load→merge→write 临界区
        self._save_lock = threading.Lock()
        #: (mtime_ns, size) 缓存；写后显式置 None 兜底粗粒度 mtime
        self._load_cache: tuple[tuple[int, int] | None, dict[str, Any]] | None = None
        self._load_lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        """读取 ``settings.json`` 并返回深拷贝（防调用方就地污染缓存）；缺失/损坏回落默认。"""
        try:
            st = self.path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None  # 文件缺席也按标记缓存——缺席是常态不是异常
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
                    # 捕 UnicodeDecodeError，防止手改 GBK 文件锁死 load()/save()
                    log.warning("settings.json 损坏（%s）→ 用默认值", e)
            out = self._normalize(data)
            self._load_cache = (sig, out)
            return copy.deepcopy(out)

    @staticmethod
    def _normalize(data: dict[str, Any]) -> dict[str, Any]:
        """原始 dict → 归一化 settings（容错读集中于此供 ``load`` 缓存）。"""
        return {spec.name: spec.load(data.get(spec.name)) for spec in _FIELD_SPECS}

    def save(self, updates: dict[str, Any]) -> dict[str, Any]:
        """合并更新 → 校验 → 0600 原子写。"""
        with self._save_lock:
            return self._save(updates)

    def _save(self, updates: dict[str, Any]) -> dict[str, Any]:
        """``save`` 临界区本体——调用方须已持 ``_save_lock``。"""
        old = self.load()
        # 未知键拦截（兜底非 API 直调）
        values = {k: v for k, v in updates.items() if k in self.FIELDS}
        _normalize_updates(values)
        merged = old | values
        # 预检 UTF-8 可编码性，避免 atomic_json 中途失败留下半写文件
        try:
            json.dumps(merged, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as e:
            msg = "settings 含不可编码字符"
            raise ValueError(msg) from e
        atomic_json(self.path, merged)
        self.path.chmod(0o600)
        with self._load_lock:
            self._load_cache = None  # 粗粒度 mtime 标记同值兜底——写后必失效
        return merged

    def public(self) -> dict[str, Any]:
        """出参形态 = 归一化全量（BYOK 键已不在 FIELDS——无可剥敏感项）。"""
        return self.load()
