"""``channels.json``（v2 格式）原子持久化存储。

提供 mtime+size 缓存、深拷贝 ``ChannelsFile`` 返回、损坏文件隔离、
凭据互斥合并、``last_probe`` 继承、默认渠道初始化与路由解析。
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from texlate.channels.routing import Cooldowns, RoutedChannel, select_route
from texlate.channels.schema import (
    CHANNELS_FILE,
    MAX_CHANNELS,
    SCHEMA_VERSION,
    ChannelInput,
    ChannelRecord,
    ChannelsFile,
    ProbeReport,
    RouteConfig,
    check_key_env,
    default_channel,
    key_fingerprint,
)
from texlate.channels.validate import validate_model
from texlate.core.config import env_raw
from texlate.core.fs import atomic_json
from texlate.xlat.client import normalize_base_url

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)


def _quarantine(path: Path, why: str, *args: object) -> None:
    """将损坏的配置文件重命名隔离为 ``*-invalid-<rand>`` 并记录告警。"""
    bad = path.with_name(f"{path.stem}-invalid-{secrets.token_hex(4)}{path.suffix}")
    path.rename(bad)
    log.warning(why, *args, bad.name)


def _load_channel_tolerant(raw: object) -> ChannelRecord | None:
    """容错解析单条渠道记录：严重损坏时丢弃该条而不影响其余渠道。

    手改文件若同时写入 ``api_key`` 与 ``key_env``，优先保留环境变量引用；
    非法 ``key_env`` 或损坏 ``last_probe`` 降级清空。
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
        return ChannelRecord.model_validate(cleaned)
    except ValidationError:
        return None


def _load_route_tolerant(raw: object, channels: Sequence[ChannelRecord]) -> RouteConfig:
    """容错解析路由配置：不存在的渠道回退为 ``auto``，非法模型名清空。"""
    if isinstance(raw, RouteConfig):
        cid = raw.channel_id
        raw_model = raw.model
    elif isinstance(raw, Mapping):
        cid = str(raw.get("channel_id") or "auto")
        raw_model = str(raw.get("model") or "")
    else:
        return RouteConfig()
    if cid != "auto" and all(c.id != cid for c in channels):
        cid = "auto"
    try:
        model = validate_model(raw_model) if raw_model.strip() else ""
    except ValueError:
        model = ""
    return RouteConfig(channel_id=cid, model=model)


def _dedupe_ids(channels: list[ChannelRecord]) -> list[ChannelRecord]:
    """按渠道 id 去重（保留先出现的条目）并截断至最大数量。"""
    seen: set[str] = set()
    out: list[ChannelRecord] = []
    for ch in channels:
        if ch.id in seen:
            continue
        seen.add(ch.id)
        out.append(ch)
    return out[:MAX_CHANNELS]


def _normalize_for_save(
    raw: object, existing_by_id: dict[str, ChannelRecord]
) -> ChannelRecord:
    """写入路径严格归一化：校验字段、生成 id、合并凭据并继承有效 ``last_probe``。"""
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

    old_key = existing.api_key if existing else ""
    old_env = existing.key_env if existing else ""
    if inp.clear_credentials:
        api_key = ""
        key_env = ""
    else:
        api_key = inp.api_key or old_key
        key_env = inp.key_env or old_env
        if inp.key_env:
            api_key = ""
        if inp.api_key:
            key_env = ""

    last_probe: ProbeReport | None = None
    if (
        existing is not None
        and existing.last_probe is not None
        and inp.base_url == existing.base_url
        and inp.protocol == existing.protocol
        and inp.models == existing.models
        and existing.last_probe.key_fp == key_fingerprint(api_key or env_raw(key_env))
    ):
        last_probe = existing.last_probe.model_copy(deep=True)

    return ChannelRecord(
        id=pid,
        name=inp.name,
        preset=inp.preset,
        base_url=inp.base_url,
        protocol=inp.protocol,
        models=[m.model_copy() for m in inp.models],
        priority=inp.priority,
        max_concurrency=inp.max_concurrency,
        enabled=inp.enabled,
        api_key=api_key,
        key_env=key_env,
        last_probe=last_probe,
    )


class ChannelStore:
    """``channels.json``（v2，0600 原子写入）持久化与路由查询存储。"""

    def __init__(self, root: Path) -> None:
        """``root`` 为应用数据目录。"""
        self.root = root
        self.path = root / CHANNELS_FILE
        self._save_lock = threading.Lock()
        self._load_cache: tuple[tuple[int, int] | None, ChannelsFile] | None = None
        self._load_lock = threading.Lock()

    def load(self) -> ChannelsFile:
        """读取 ``channels.json`` 并返回深拷贝的强类型 ``ChannelsFile``。

        文件不存在返回空配置；JSON 损坏时隔离文件并返回空配置；版本号不匹配时
        告警并返回空配置；单条损坏渠道丢弃不影响其余条目。
        """
        try:
            st = self.path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        with self._load_lock:
            if self._load_cache is not None and self._load_cache[0] == sig:
                return self._load_cache[1].model_copy(deep=True)
            data = self._load_v2() if sig is not None else ChannelsFile()
            self._load_cache = (sig, data)
            return data.model_copy(deep=True)

    def _load_v2(self) -> ChannelsFile:
        """读取并容错解析 v2 ``channels.json``。"""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            RecursionError,
        ) as e:
            _quarantine(self.path, "channels.json 损坏（%s）→ quarantined as %s", e)
            return ChannelsFile()
        if not isinstance(raw, dict) or raw.get("version") != SCHEMA_VERSION:
            log.warning(
                "channels.json version 非法（%s）→ 按空表处理",
                raw.get("version") if isinstance(raw, dict) else type(raw).__name__,
            )
            return ChannelsFile()
        items = raw.get("channels")
        items = items if isinstance(items, list) else []
        channels = _dedupe_ids(
            [c for c in (_load_channel_tolerant(i) for i in items) if c is not None]
        )
        route = _load_route_tolerant(raw.get("route"), channels)
        return ChannelsFile(version=SCHEMA_VERSION, channels=channels, route=route)

    def save(
        self,
        channels: Sequence[object],
        route: RouteConfig | Mapping[str, Any] | None = None,
    ) -> ChannelsFile:
        """整表替换写入：严格校验 → 0600 原子写盘 → 返回归一化后的 ``ChannelsFile``。"""
        with self._save_lock:
            return self._save(channels, route)

    def update_route(self, route: RouteConfig | Mapping[str, Any]) -> ChannelsFile:
        """加锁原子更新路由选择，保持渠道列表与凭据不变。"""
        with self._save_lock:
            cur = self.load()
            return self._save(cur.channels, route)

    def _save(
        self,
        channels: object,
        route: RouteConfig | Mapping[str, Any] | None = None,
    ) -> ChannelsFile:
        """``save`` 临界区实现（调用方须持有 ``_save_lock``）。"""
        if not isinstance(channels, Sequence) or isinstance(channels, (str, bytes)):
            msg = "channels 须为 list"
            raise TypeError(msg)
        if len(channels) > MAX_CHANNELS:
            msg = f"channels 至多 {MAX_CHANNELS} 条"
            raise ValueError(msg)
        cur = self.load()
        existing = {p.id: p for p in cur.channels}
        out: list[ChannelRecord] = []
        seen: set[str] = set()
        for raw in channels:
            c = _normalize_for_save(raw, existing)
            if c.id in seen:
                msg = f"channel id 重复：{c.id}"
                raise ValueError(msg)
            seen.add(c.id)
            out.append(c)
        if route is None:
            route_out = _load_route_tolerant(cur.route, out)
        else:
            route_out = self._check_route(route, out)
        model = ChannelsFile(version=SCHEMA_VERSION, channels=out, route=route_out)
        payload = model.model_dump()
        try:
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as e:
            msg = "channels 含不可编码字符"
            raise ValueError(msg) from e
        atomic_json(self.path, payload)
        with self._load_lock:
            self._load_cache = None
        return model.model_copy(deep=True)

    @staticmethod
    def _check_route(raw: object, channels: Sequence[ChannelRecord]) -> RouteConfig:
        """写入路径严格校验路由配置。"""
        if isinstance(raw, RouteConfig):
            cfg = raw
        elif isinstance(raw, Mapping):
            cfg = RouteConfig.model_validate(raw)
        else:
            msg = "route 须为 object"
            raise TypeError(msg)
        if cfg.channel_id != "auto" and all(c.id != cfg.channel_id for c in channels):
            msg = f"route.channel_id 指向不存在的渠道：{cfg.channel_id}"
            raise ValueError(msg)
        return cfg

    def record_probe(
        self,
        channel_id: str,
        report: ProbeReport | Mapping[str, Any],
        *,
        expected: ChannelRecord | None = None,
    ) -> bool:
        """只将结果合并到探测开始时的配置。模型清单刷新不更新旧模型的测试时间。"""
        rep = (
            report.model_copy(deep=True)
            if isinstance(report, ProbeReport)
            else ProbeReport.model_validate(report)
        )
        with self._save_lock:
            data = self.load()
            hit = next((c for c in data.channels if c.id == channel_id), None)
            if hit is None or (
                expected is not None
                and hit.model_dump(exclude={"last_probe"})
                != expected.model_dump(exclude={"last_probe"})
            ):
                return False
            for result in rep.models.values():
                # 试译文本只给发起测试的用户看，历史记录只保存判定与延迟。
                result.sample = ""
                if not result.at:
                    result.at = rep.at
            old = hit.last_probe
            if old is not None and old.key_fp == rep.key_fp:
                merged = dict(old.models)
                merged.update(rep.models)
                rep = rep.model_copy(update={"models": merged})
            hit.last_probe = rep
            atomic_json(self.path, data.model_dump())
            with self._load_lock:
                self._load_cache = None
            return True

    def bootstrap(self) -> bool:
        """确保 ``channels.json`` 存在：缺失时写入默认网关渠道，已存在则不修改。"""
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
        """按归一化 ``base_url`` 查找渠道登记的 ``key_env`` 变量名。"""
        target = normalize_base_url(base_url)
        for c in self.load().channels:
            if normalize_base_url(c.base_url) == target:
                return c.key_env
        return ""

    def resolve_route(
        self, *, active_cooldowns: Cooldowns | None = None
    ) -> RoutedChannel | None:
        """按当前落盘配置与冷却状态选择生效渠道与模型；无可用候选时返回 ``None``。"""
        if not self.path.exists():
            return None
        data = self.load()
        if active_cooldowns is None:
            from texlate import channels as _pkg  # noqa: PLC0415

            active_cooldowns = _pkg.cooldowns
        return select_route(
            data.channels, data.route, active_cooldowns=active_cooldowns
        )
