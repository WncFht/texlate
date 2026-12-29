"""BYOK 凭证决议簇 —— header/env 两级回落 + 租户指纹（§4.3）。

``api_key`` 入口优先级（高→低）：请求头 ``X-Texlate-*`` > 环境变量
（渠道 ``key_env`` 专名先于泛用 provider env）；``base_url``/``model``/
``dialect`` 走 header > env > 缺省——env 是操作员逃生舱，不落盘即可
整端覆盖（``resolve_auth`` docstring 同口径）。settings.json 自渠道
改造起退出凭据面——落盘配置唯一事实源是 ``channels.json``。key 只进
内存任务对象，绝不进 tasks/files/日志；``tenant`` 用
``sha256(key+server_salt)[:12]`` 指纹隔离（单机模式恒 ``local``）。
"""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from texlate.channels.routing import RoutedChannel
    from texlate.channels.store import ChannelStore

from texlate.channels.routing import select_exact_route
from texlate.channels.validate import (
    validate_base_url,
    validate_dialect,
    validate_model,
)
from texlate.core.config import (
    ENV_BASE_URL,
    ENV_DIALECT,
    ENV_MODEL,
    env_raw,
)
from texlate.server.settings import server_mode
from texlate.xlat.client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    env_key_for_url,
)

SALT_FILE = "server_salt"


def env_key_for(base_url: str) -> str:
    """按 provider 映射读 env key——委托 ``xlat.client.env_key_for_url`` 单源。"""
    return env_key_for_url(base_url)


def env_base_url() -> str:
    """``TEXLATE_BASE_URL`` env 兜底（未配置返回空）。。"""
    return env_raw(ENV_BASE_URL)


def env_model() -> str:
    r"""``TEXLATE_MODEL`` env 兜底——非空值过 ``validate_model``。

    与 ``header_model`` 臂同闸：控制字符（``\n`` 等）原样透传会进
    任务行/事件载荷构成日志注入面，env 是操作员配置面，错配即早炸。
    """
    v = env_raw(ENV_MODEL)
    return validate_model(v) if v else ""


def env_dialect() -> str:
    """``TEXLATE_DIALECT`` env 兜底——非空值过 ``validate_dialect``（同 env_model 口径）。"""
    v = env_raw(ENV_DIALECT)
    return validate_dialect(v) if v else ""


@dataclass(frozen=True, slots=True)
class _ByokField:
    """BYOK 单字段决议知识单源——请求头/env 两面同源。

    ``env`` 读件签名 ``(base_url) -> str``——入参是已决议端点（仅
    ``api_key`` 的 provider 兜底链消费；其余字段的 env 与端点无关，入参
    忽略）。``validate=None`` 仅 ``api_key``：key 是自由形，任何形态都
    原样透传不校验。
    """

    attr: str  # ``AuthContext`` 属性名
    header: str  # ``X-Texlate-*`` 请求头名（小写——starlette Headers 大小写不敏感）
    env: Callable[[str], str]
    validate: Callable[[str], str] | None
    default: str


#: BYOK 字段表——deps 请求头读取、``resolve_auth`` 逐项回落、app CORS
#: ``allow_headers`` 全部由本表派生；字段增删只改这里。
BYOK_FIELDS: tuple[_ByokField, ...] = (
    _ByokField("api_key", "x-texlate-key", env_key_for, None, ""),
    _ByokField(
        "base_url",
        "x-texlate-base-url",
        lambda _url: env_base_url(),
        validate_base_url,
        DEFAULT_BASE_URL,
    ),
    _ByokField(
        "model",
        "x-texlate-model",
        lambda _url: env_model(),
        validate_model,
        DEFAULT_MODEL,
    ),
    _ByokField(
        "dialect",
        "x-texlate-dialect",
        lambda _url: env_dialect(),
        validate_dialect,
        "auto",
    ),
)

#: ``BYOK_FIELDS`` 按 ``attr`` 的索引——``resolve_auth`` 逐字段取 spec。
_BYOK_SPEC = {spec.attr: spec for spec in BYOK_FIELDS}


#: ``server_salt`` 首调序列化（进程内）；跨进程由 ``O_EXCL`` 原子创建兜。
_SALT_LOCK = threading.Lock()


def server_salt(root: Path) -> str:
    """租户指纹盐：``server_salt`` 文件 0600，首跑生成。

    空/全空白文件视为未初始化——空盐下 ``tenant_for`` 退成裸
    ``sha256(key)``，已知 key 可预计算租户指纹，弱化隔离意义。
    首调并发按「O_CREAT|O_EXCL 独占创建、负方重读落盘值」裁决——
    读 - 缺 - 写竞态下各写各盐会让先返回者手里盐与落盘盐分叉，其租户
    指纹重启后不可解析。
    """
    path = root / SALT_FILE
    try:
        salt = path.read_text(encoding="utf-8").strip()
    except OSError:
        salt = ""
    if salt:
        return salt
    new_salt = secrets.token_hex(16)
    with _SALT_LOCK:
        # 生成耗熵不持锁；锁内重读——等待期他线程可能已写妥
        try:
            salt = path.read_text(encoding="utf-8").strip()
        except OSError:
            salt = ""
        if salt:
            return salt
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # 他进程胜方 open→write 之间文件短暂为空：自旋等写入落地；
            # 预存空白文件（无人写）自旋穷尽后由本进程覆盖重建
            for _ in range(100):
                time.sleep(0.005)
                try:
                    salt = path.read_text(encoding="utf-8").strip()
                except OSError:
                    salt = ""
                if salt:
                    return salt
            path.write_text(new_salt, encoding="utf-8", newline="")
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new_salt)
        path.chmod(0o600)
        return new_salt


@dataclass(frozen=True, slots=True)
class AuthContext:
    """解析单次请求的有效凭据（仅驻留内存，随任务生命周期释放）。

    ``source`` 取值 ``header | channel | env | none``，记录在任务行 ``auth_source``，
    用于服务重启恢复时将 ``header`` 来源任务转为 ``needs_auth``。
    ``channel_id`` 标识渠道路由命中的渠道 ID，供执行器冷却记账、并发限流与回退链路使用；
    为空表示非渠道路径。
    """

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    dialect: str = "auto"
    source: str = "none"
    tenant: str = "local"
    channel_id: str = ""
    pinned: RoutedChannel | None = field(default=None, repr=False)
    settings: dict[str, Any] = field(default_factory=dict)


def _resolve_field(
    spec: _ByokField,
    header_value: str,
    base_url: str = "",
) -> str:
    """非 key 字段两级回落：header > env > 缺省（逐项独立）。

    env 值统一再过一遍 ``spec.validate``——``env_base_url`` 裸读不自校验；
    ``env_model``/``env_dialect`` 已自校验，``validate_*`` 幂等重跑无副作用。
    """
    assert spec.validate is not None  # noqa: S101 -- api_key 走独立分支，表内保证非空
    if header_value:
        return spec.validate(header_value)
    env = spec.env(base_url)
    if env:
        return spec.validate(env)
    return spec.default


def tenant_for(api_key: str, *, mode: str, salt: str) -> str:
    """租户指纹：local 模式恒 ``local``；server 模式 ``k_+sha256(key+salt)[:12]``。

    key 不入库、指纹入库（§4.3）；server 模式无 key 请求归入匿名桶。
    """
    if mode != "server":
        return "local"
    return "k_" + hashlib.sha256((api_key + salt).encode()).hexdigest()[:12]


def resolve_auth(  # noqa: PLR0913 -- 凭据四级阶梯逐级一支 + header 四槽/headers/mode/salt/key_env 钩即决议面
    settings: dict[str, Any],
    *,
    header_key: str = "",
    header_base_url: str = "",
    header_model: str = "",
    header_dialect: str = "",
    headers: Mapping[str, str] | None = None,
    mode: str = "local",
    salt: str = "",
    key_env_lookup: Callable[[str], str] | None = None,
) -> AuthContext:
    """逐项独立回落：``api_key`` 走 header > 渠道 ``key_env`` > provider env；其余字段走 header > env > 缺省。

    ``auth_source`` 由 key 的来源决定（key 才是重启续跑的关键物）；
    header key 校验失败后不落 env 兜底——显式覆盖语义。
    server 形态例外：无 header key 时 key 不回落 env——匿名
    桶永不携带部署方凭据（匿名 mutation 由 app 中间件 401 挡死，读面
    也绝不外借 key）。
    跨端点隔离：若请求头显式指定 ``header_base_url`` 但未携带 key，则环境变量中的
    凭据仅在命中同一环境变量端点时生效，否则保持匿名，防止将部署方 key 导向任意外部端点。
    ``headers`` 是请求头面（deps 直传 ``request.headers``）——查名按
    ``BYOK_FIELDS`` 单源；给定时覆盖全部 ``header_*`` kwarg，kwarg 面
    保留给单字段直调/测试。``key_env_lookup`` 是 channels.json
    ``key_env_for`` 查名钩（deps/runner 注入）——命中渠道的端点
    其 env 名引用的值进 env 层，排在泛用 provider env 之前。
    ``settings`` 只随 ``AuthContext.settings`` 透传下游任务策略键——
    BYOK 决议不读它。
    """
    if headers is not None:
        header_in = {
            spec.attr: str(headers.get(spec.header) or "") for spec in BYOK_FIELDS
        }
    else:
        header_in = {
            "api_key": header_key,
            "base_url": header_base_url,
            "model": header_model,
            "dialect": header_dialect,
        }
    url_spec = _BYOK_SPEC["base_url"]
    base_url = _resolve_field(url_spec, header_in["base_url"])
    env_url = url_spec.env("")
    model = _resolve_field(_BYOK_SPEC["model"], header_in["model"], base_url)
    dialect = _resolve_field(_BYOK_SPEC["dialect"], header_in["dialect"], base_url)

    key_spec = _BYOK_SPEC["api_key"]
    if header_in["api_key"]:
        api_key, source = header_in["api_key"], "header"
    elif mode == "server":
        api_key, source = "", "none"
    else:
        # 跨端点隔离：请求头显式指定了其他端点却未带 key 时，不回灌环境变量凭据。
        try:
            env_norm = validate_base_url(env_url) if env_url else ""
        except ValueError:
            # 畸形 TEXLATE_BASE_URL 只意味 env 槽不匹配——不升格为请求级 400
            env_norm = ""
        env_ok = not header_in["base_url"] or (bool(env_norm) and base_url == env_norm)
        api_key, source = "", "none"
        if key_env_lookup is not None:
            # 渠道专属 key_env 已与渠道注册的端点绑定，不受跨端点隔离限制，
            # 且优先级高于通用 provider 环境变量。
            env_name = key_env_lookup(base_url)
            if env_name:
                api_key = env_raw(env_name)
                if api_key:
                    source = "env"
        if not api_key and env_ok:
            api_key = key_spec.env(base_url)
            if api_key:
                source = "env"

    return AuthContext(
        api_key=api_key,
        base_url=base_url,
        model=model,
        dialect=dialect,
        source=source,
        tenant=tenant_for(api_key, mode=mode, salt=salt),
        settings=settings,
    )


def routed_auth(
    routed: RoutedChannel,
    *,
    settings: dict[str, Any] | None = None,
    mode: str = "local",
    salt: str = "",
    pinned: bool = False,
) -> AuthContext:
    """将渠道路由结果转换为 ``AuthContext``（``TEXLATE_DIALECT`` 优先于渠道 protocol）。"""
    ch = routed.channel
    key = routed.api_key
    src = routed.key_source
    source = {
        "channel": "channel",
        "provider_env": "env",
        "none": "none",
    }.get(src, "env" if src.startswith("env:") else src)
    return AuthContext(
        api_key=key,
        base_url=ch.base_url,
        model=routed.wire_model,
        dialect=str(env_dialect() or ch.protocol or "auto"),
        source=source,
        tenant=tenant_for(key, mode=mode, salt=salt),
        channel_id=ch.id,
        # 本机 Agent 也要记住原渠道，重启和单段重译时不能跟随新的默认渠道。
        pinned=routed if pinned or ch.preset == "local-agent" else None,
        settings=settings or {},
    )


def pinned_auth(
    channels: ChannelStore,
    channel_id: object,
    model: str,
    *,
    headers: Mapping[str, str] | None = None,
    settings: dict[str, Any] | None = None,
) -> AuthContext:
    """建任务及恢复时绑定同一渠道与线上模型，禁止凭据或端点覆盖。"""
    if (
        server_mode() != "local"
        or (headers and any(spec.header in headers for spec in BYOK_FIELDS))
        or env_base_url()
        or env_model()
        or env_dialect()
    ):
        msg = "仅本地模式可指定渠道，且不能同时使用 BYOK 或环境变量覆盖端点、模型或协议"
        raise ValueError(msg)
    route = (
        select_exact_route(channels.load().channels, channel_id, model)
        if isinstance(channel_id, str)
        else None
    )
    if route is None:
        msg = "请选择已启用的渠道和该渠道的线上模型"
        raise ValueError(msg)
    return routed_auth(route, settings=settings, pinned=True)
