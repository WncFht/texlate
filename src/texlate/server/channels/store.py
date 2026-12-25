"""``channels.json``（v2 纯净格式）原子持久化 store。

仅支持 v2 契约 ``{"version": 2, "channels": [...], "route": {...}}``（0600 原子
落盘），彻底清除 v1 ``endpoints.json`` / ``connections.json`` / ``settings.json``
BYOK 历史迁移代码。

提供 mtime+size 缓存、深拷贝出参、损坏文件 quarantine 隔离、凭据互斥合并、
``last_probe`` 服务端独占继承、全新安装默认网关播种（``bootstrap``）与路由决议。
"""

from __future__ import annotations

import copy
import json
import logging
import secrets
import threading
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from texlate.core.config import env_raw
from texlate.core.fs import atomic_json
from texlate.server.channels.routing import Cooldowns, select_route
from texlate.server.channels.schema import (
    CHANNELS_FILE,
    MAX_CHANNELS,
    SCHEMA_VERSION,
    ChannelInput,
    ChannelRecord,
    ProbeReport,
    RouteConfig,
    check_key_env,
    default_channel,
    key_fingerprint,
)
from texlate.server.validate import validate_model
from texlate.xlat.client import normalize_base_url

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)


def _quarantine(path: Path, why: str, *args: object) -> None:
    """损坏文件改名隔离：``*-invalid-<rand>`` 兄弟名 + warn，不删。"""
    bad = path.with_name(f"{path.stem}-invalid-{secrets.token_hex(4)}{path.suffix}")
    path.rename(bad)
    log.warning(why, *args, bad.name)


def _empty_payload() -> dict[str, Any]:
    """空 v2 文件载荷。"""
    return {
        "version": SCHEMA_VERSION,
        "channels": [],
        "route": {"channel_id": "auto", "model": ""},
    }


def _load_channel_tolerant(raw: object) -> dict[str, Any] | None:
    """读径容错归一：单条损坏渠道丢弃（返回 ``None``），不炸穿整表。

    手改文件若同时写 ``api_key`` 与 ``key_env``，优先保留不落盘的 ``key_env``；
    非法 ``key_env`` 或损坏 ``last_probe`` 在读径降级清空而非整条丢弃。
    """
    if not isinstance(raw, Mapping):
        return None
    cleaned = dict(raw)
    api_key = cleaned.get("api_key")
    cleaned["api_key"] = api_key if isinstance(api_key, str) else ""
    try:
        cleaned["key_env"] = check_key_env(cleaned.get("key_env"))
    except ValueError:
        cleaned["key_env"] = ""
    if cleaned["api_key"] and cleaned["key_env"]:
        # 手改文件撞互斥 → env 引用优先（不落盘更安全）
        cleaned["api_key"] = ""
    cleaned["enabled"] = bool(cleaned.get("enabled", True))
    raw_probe = cleaned.get("last_probe")
    if isinstance(raw_probe, Mapping):
        try:
            ProbeReport.model_validate(raw_probe)
        except ValidationError:
            cleaned["last_probe"] = None
    else:
        cleaned["last_probe"] = None
    try:
        rec = ChannelRecord.model_validate(cleaned)
    except ValidationError:
        return None
    return rec.model_dump()


def _load_route_tolerant(raw: object, channels: list[dict[str, Any]]) -> dict[str, str]:
    """读径容错解析 ``route``：不存在的渠道回落 ``auto``，非法模型名清空。"""
    if not isinstance(raw, Mapping):
        return {"channel_id": "auto", "model": ""}
    cid = str(raw.get("channel_id") or "auto")
    if cid != "auto" and all(c["id"] != cid for c in channels):
        cid = "auto"
    raw_model = str(raw.get("model") or "")
    try:
        model = validate_model(raw_model) if raw_model.strip() else ""
    except ValueError:
        model = ""
    return {"channel_id": cid, "model": model}


def _dedupe_ids(channels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """读径 id 去重（先见赢）+ 数量封顶。"""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for ch in channels:
        cid = str(ch["id"])
        if cid in seen:
            continue
        seen.add(cid)
        out.append(ch)
    return out[:MAX_CHANNELS]


def _normalize_for_save(
    raw: object, existing_by_id: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """写径严格归一：Pydantic 校验 + id 生成 + 凭据互斥保留合并 + ``last_probe`` 继承。"""
    if isinstance(raw, ChannelInput):
        inp = raw
    elif isinstance(raw, Mapping):
        inp = ChannelInput.model_validate(raw)
    else:
        msg = "channel 须为 object"
        raise TypeError(msg)

    pid = inp.id
    existing = existing_by_id.get(pid) if pid else None
    if not pid:
        while True:
            pid = f"ch-{secrets.token_hex(4)}"
            if pid not in existing_by_id:
                break

    old_key = str(existing.get("api_key") or "") if existing else ""
    old_env = str(existing.get("key_env") or "") if existing else ""
    if inp.clear_credentials:
        api_key = ""
        key_env = ""
    else:
        api_key = inp.api_key or old_key
        key_env = inp.key_env or old_env
        if inp.key_env:
            api_key = ""  # 显式 key_env 切换凭据形态，清空存量 inline key
        if inp.api_key:
            key_env = ""  # 显式 api_key 切换凭据形态，清空存量 env 引用

    models_dump = [m.model_dump() for m in inp.models]
    channel: dict[str, Any] = {
        "id": pid,
        "name": inp.name,
        "preset": inp.preset,
        "base_url": inp.base_url,
        "protocol": inp.protocol,
        "models": models_dump,
        "priority": inp.priority,
        "max_concurrency": inp.max_concurrency,
        "enabled": inp.enabled,
        "api_key": api_key,
        "key_env": key_env,
        "last_probe": None,
    }
    last = existing.get("last_probe") if existing else None
    if (
        existing is not None
        and isinstance(last, dict)
        and inp.base_url == existing.get("base_url")
        and inp.protocol == existing.get("protocol")
        and models_dump == existing.get("models")
        and last.get("key_fp") == key_fingerprint(api_key or env_raw(key_env))
    ):
        channel["last_probe"] = last
    return channel


class ChannelStore:
    """``channels.json``（v2，0600 原子落盘）持久化与路由查询 store。"""

    def __init__(self, root: Path) -> None:
        """``root`` 为应用数据目录（与 ``settings.json`` 同根）。"""
        self.root = root
        self.path = root / CHANNELS_FILE
        self._save_lock = threading.Lock()
        self._load_cache: tuple[tuple[int, int] | None, dict[str, Any]] | None = None
        self._load_lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        """读取 ``channels.json`` → ``{"version": 2, "channels": [...], "route": {...}}``（深拷贝）。

        文件缺席 → 空表；JSON 损坏 → quarantine 隔离 + 空表；version 不匹配 →
        warn 保留原文件 + 空表；坏成员逐条丢弃。
        """
        try:
            st = self.path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        with self._load_lock:
            if self._load_cache is not None and self._load_cache[0] == sig:
                return copy.deepcopy(self._load_cache[1])
            data = self._load_v2() if sig is not None else _empty_payload()
            self._load_cache = (sig, data)
            return copy.deepcopy(data)

    def _load_v2(self) -> dict[str, Any]:
        """读取并容错解析 v2 ``channels.json``。"""
        data = _empty_payload()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            RecursionError,
        ) as e:
            _quarantine(self.path, "channels.json 损坏（%s）→ quarantined as %s", e)
            return data
        if not isinstance(raw, dict) or raw.get("version") != SCHEMA_VERSION:
            log.warning(
                "channels.json version 非法（%s）→ 按空表处理",
                raw.get("version") if isinstance(raw, dict) else type(raw).__name__,
            )
            return data
        items = raw.get("channels")
        items = items if isinstance(items, list) else []
        channels = _dedupe_ids(
            [c for c in (_load_channel_tolerant(i) for i in items) if c is not None]
        )
        data["channels"] = channels
        data["route"] = _load_route_tolerant(raw.get("route"), channels)
        return data

    def save(
        self,
        channels: Sequence[object],
        route: RouteConfig | Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """整表替换写（PUT 语义）：严格校验 → 0600 原子写 → 返回深拷贝归一化载荷。"""
        with self._save_lock:
            return self._save(channels, route)

    def update_route(self, route: RouteConfig | Mapping[str, Any]) -> dict[str, Any]:
        """持 ``_save_lock`` 原子更新路由选择，渠道列表与凭据保持不动（防 TOCTOU）。"""
        with self._save_lock:
            cur = self.load()
            return self._save(cur["channels"], route)

    def _save(
        self,
        channels: object,
        route: RouteConfig | Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``save`` 临界区本体（``bootstrap`` 持锁复用）。"""
        if not isinstance(channels, Sequence) or isinstance(channels, (str, bytes)):
            msg = "channels 须为 list"
            raise TypeError(msg)
        if len(channels) > MAX_CHANNELS:
            msg = f"channels 至多 {MAX_CHANNELS} 条"
            raise ValueError(msg)
        cur = self.load()
        existing = {p["id"]: p for p in cur["channels"]}
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in channels:
            c = _normalize_for_save(raw, existing)
            if c["id"] in seen:
                msg = f"channel id 重复：{c['id']}"
                raise ValueError(msg)
            seen.add(c["id"])
            out.append(c)
        if route is None:
            route_out = _load_route_tolerant(cur.get("route"), out)
        else:
            route_out = self._check_route(route, out)
        # UTF-8 预探雷：避免不可编码代理项在原子写盘中途报错
        try:
            json.dumps(out, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as e:
            msg = "channels 含不可编码字符"
            raise ValueError(msg) from e
        payload: dict[str, Any] = {
            "version": SCHEMA_VERSION,
            "channels": out,
            "route": route_out,
        }
        atomic_json(self.path, payload)
        with self._load_lock:
            self._load_cache = None
        return copy.deepcopy(payload)

    @staticmethod
    def _check_route(raw: object, channels: list[dict[str, Any]]) -> dict[str, str]:
        """写径严格校验 ``route``：``channel_id`` 须为 ``auto`` 或现存渠道 id。"""
        if isinstance(raw, RouteConfig):
            cfg = raw
        elif isinstance(raw, Mapping):
            cfg = RouteConfig.model_validate(raw)
        else:
            msg = "route 须为 object"
            raise TypeError(msg)
        if cfg.channel_id != "auto" and all(
            c["id"] != cfg.channel_id for c in channels
        ):
            msg = f"route.channel_id 指向不存在的渠道：{cfg.channel_id}"
            raise ValueError(msg)
        return cfg.model_dump()

    def record_probe(
        self, channel_id: str, report: ProbeReport | Mapping[str, Any]
    ) -> None:
        """将探针报告钉回指定渠道的 ``last_probe``（同 ``key_fp`` 按模型名 merge）。"""
        report_dict = (
            report.model_dump()
            if isinstance(report, ProbeReport)
            else ProbeReport.model_validate(report).model_dump()
        )
        with self._save_lock:
            data = self.load()
            hit = next((c for c in data["channels"] if c["id"] == channel_id), None)
            if hit is None:
                return
            old = hit.get("last_probe")
            if (
                isinstance(old, dict)
                and isinstance(old.get("models"), dict)
                and old.get("key_fp") == report_dict.get("key_fp")
            ):
                merged = dict(old["models"])
                merged.update(report_dict.get("models") or {})
                report_dict = {**report_dict, "models": merged}
            hit["last_probe"] = report_dict
            atomic_json(self.path, data)
            with self._load_lock:
                self._load_cache = None

    def bootstrap(self) -> bool:
        """确保 ``channels.json`` 就位：缺席时播种默认内建网关渠道；已存在则 no-op。"""
        if self.path.exists():
            return False
        with self._save_lock:
            if self.path.exists():
                return False
            try:
                self._save([default_channel()], route=RouteConfig())
            except (OSError, TypeError, ValueError):
                log.exception("channels.json 初始化播种失败——按空表继续")
                return False
            return True

    def key_env_for(self, base_url: str) -> str:
        """按归一 ``base_url`` 查找渠道登记的 ``key_env`` 变量名（不受 ``enabled`` 限制）。"""
        target = normalize_base_url(base_url)
        for c in self.load()["channels"]:
            if normalize_base_url(str(c.get("base_url") or "")) == target:
                return str(c.get("key_env") or "")
        return ""

    def resolve_route(
        self, *, active_cooldowns: Cooldowns | None = None
    ) -> dict[str, Any] | None:
        """按当前落盘配置与冷却状态决议生效渠道与线上模型名；无可用渠道 → ``None``。"""
        if not self.path.exists():
            return None
        data = self.load()
        if active_cooldowns is None:
            # 读取包级当前 ``cooldowns`` 绑定，兼容测试 monkeypatch ``channels.cooldowns``
            from texlate.server import channels as _pkg  # noqa: PLC0415

            active_cooldowns = _pkg.cooldowns
        return select_route(
            data["channels"], data["route"], active_cooldowns=active_cooldowns
        )
