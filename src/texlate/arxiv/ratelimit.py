r"""arXiv 请求限速：按 host pacing、按 ``(host, path-class)`` 断路器与日预算（状态用墙钟，单写者）。"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from texlate.core.fs import atomic_write

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

GAP_SECONDS: Final = 3.05
DAILY_BUDGET: Final = 180
PARK_BASE_SECONDS: Final = 1800.0
PARK_MAX_SECONDS: Final = 7200.0
BREAKER_STRIKES: Final = 2
_PARK_JITTER_HI: Final = 1.25
#: 防止异常大的 ``park_step`` 导致 ``2 ** step`` 溢出。
_PARK_STEP_MAX: Final = 60

_CONTENT_PATH_RE: Final = re.compile(
    r"^/(?:src|pdf|abs|html|e-print|list|rss|catchup|refs|cits|format)(?:/|$)"
)


def _clamp_finite(v: float, upper: float) -> float:
    """落盘时间戳 → 合法域：非有限按 0（未记录/未 park），超上限钳到上限。"""
    return min(v, upper) if math.isfinite(v) else 0.0


def path_class(path: str) -> str:
    """URL path → 限流路径类（实测 429 按路径不按 host）。"""
    if path.startswith("/api/") or path == "/api":
        return "api"
    if path.startswith("/oai"):
        return "oai"
    if _CONTENT_PATH_RE.match(path):
        return "content"
    return "other"


def jitter(seed: str, span: float = 0.2) -> float:
    """确定性 ±span jitter（sha256 取流，不用 random）。"""
    h = hashlib.sha256(seed.encode()).digest()
    frac = int.from_bytes(h[:4], "big") / 0xFFFFFFFF
    return 1.0 - span + 2 * span * frac


class ParkedError(Exception):
    """该 (host, path-class) 在 park 窗口内。"""

    def __init__(self, host: str, klass: str, until: float) -> None:
        """记录 park 归属与截止时间。"""
        self.host = host
        self.klass = klass
        self.until = until
        super().__init__(f"{host}/{klass} parked until {until:.0f}")


class BudgetExhaustedError(Exception):
    """当日请求预算耗尽——转批量渠道或次日再来。"""

    def __init__(self, day: str, used: int, budget: int) -> None:
        """记录当日用量与预算。"""
        self.day = day
        self.used = used
        self.budget = budget
        super().__init__(f"daily budget exhausted: {used}/{budget} on {day}")


@dataclass(frozen=True, slots=True)
class RatePolicy:
    """限速参数集（默认值即 docs/spec/arxiv-source.md 校准值）。"""

    gap: float = GAP_SECONDS
    daily_budget: int = DAILY_BUDGET
    park_base: float = PARK_BASE_SECONDS
    park_max: float = PARK_MAX_SECONDS


@dataclass(slots=True)
class _Bucket:
    last_ts: float = 0.0
    consec_429: int = 0
    park_until: float = 0.0
    park_step: int = 0


class RateLimiter:
    """限速 + 断路器 + 日预算。状态 JSON 落盘可恢复。"""

    def __init__(
        self,
        state_path: Path | str | None = None,
        *,
        policy: RatePolicy | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """state_path 为 None 时纯内存（不落盘）。"""
        self.state_path = Path(state_path) if state_path else None
        self.policy = policy or RatePolicy()
        self._now = clock
        self._sleep = sleep
        self._buckets: dict[str, _Bucket] = {}
        self._day = ""
        self._requests_today = 0
        self._load()

    # ---- 状态持久化 ----

    def _key(self, host: str, klass: str) -> str:
        return f"{host}|{klass}"

    def _load(self) -> None:
        if not self.state_path or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            day = str(data.get("day", ""))
            n = max(int(data.get("requests_today", 0)), 0)
            if n > self.policy.daily_budget:
                # 钳回预算保持 fail-closed，避免异常巨值继续落盘。
                log.warning(
                    "ratelimit requests_today=%d over daily budget %d, clamped",
                    n,
                    self.policy.daily_budget,
                )
                n = self.policy.daily_budget
            now = self._now()
            buckets = {
                key: _Bucket(
                    # 钳回合法域，避免腐坏状态导致 OverflowError 或永久 park。
                    last_ts=_clamp_finite(float(b.get("last_ts", 0.0)), now),
                    consec_429=max(int(b.get("consec_429", 0)), 0),
                    park_until=_clamp_finite(
                        float(b.get("park_until", 0.0)),
                        now + self.policy.park_max * _PARK_JITTER_HI,
                    ),
                    park_step=min(max(int(b.get("park_step", 0)), 0), _PARK_STEP_MAX),
                )
                for key, b in data.get("buckets", {}).items()
            }
        except (
            OSError,
            json.JSONDecodeError,
            TypeError,
            ValueError,
            OverflowError,
            AttributeError,
        ) as e:
            # 状态损坏（非 JSON 或字段类型错）→ 干净起步，不拦请求路径
            log.warning(
                "ratelimit state corrupt, starting clean: %s (%s)", self.state_path, e
            )
            return
        self._day = day
        self._requests_today = n
        self._buckets = buckets

    def _save(self) -> None:
        if not self.state_path:
            return
        data = {
            "day": self._day,
            "requests_today": self._requests_today,
            "buckets": {
                k: {
                    "last_ts": b.last_ts,
                    "consec_429": b.consec_429,
                    "park_until": b.park_until,
                    "park_step": b.park_step,
                }
                for k, b in self._buckets.items()
            },
        }
        atomic_write(self.state_path, json.dumps(data))

    def _rollover(self) -> None:
        today = time.strftime("%Y-%m-%d", time.gmtime(self._now()))
        if self._day != today:
            self._day = today
            self._requests_today = 0

    # ---- 主接口 ----

    @property
    def requests_today(self) -> int:
        """当日已记请求数。"""
        self._rollover()
        return self._requests_today

    def parked_until(self, url: str) -> float:
        """该 URL 所在 (host,path) 桶的 park 截止时间（0 = 未 park/已过期）。"""
        parts = urlsplit(url)
        b = self._buckets.get(self._key(parts.netloc, path_class(parts.path)))
        return b.park_until if b and b.park_until > self._now() else 0.0

    def acquire(self, url: str) -> None:
        """发请求前调用：限速等待 + park/预算检查。计一次请求。"""
        parts = urlsplit(url)
        host, klass = parts.netloc, path_class(parts.path)
        key = self._key(host, klass)
        b = self._buckets.setdefault(key, _Bucket())
        now = self._now()
        if b.park_until > now:
            raise ParkedError(host, klass, b.park_until)
        self._rollover()
        if self._requests_today >= self.policy.daily_budget:
            raise BudgetExhaustedError(
                self._day, self._requests_today, self.policy.daily_budget
            )
        # pacing：每 host 全局间隔（跨 path-class 合并计时）
        host_last = max(
            (x.last_ts for k, x in self._buckets.items() if k.startswith(host + "|")),
            default=0.0,
        )
        wait = host_last + self.policy.gap - now
        if wait > 0:
            self._sleep(wait)
            now = self._now()
        b.last_ts = now
        self._requests_today += 1
        self._save()

    def report(self, url: str, status: int) -> None:
        """请求返回后调用：维护 429/406 断路器计数。"""
        parts = urlsplit(url)
        key = self._key(parts.netloc, path_class(parts.path))
        b = self._buckets.setdefault(key, _Bucket())
        if status in (
            HTTPStatus.TOO_MANY_REQUESTS,
            HTTPStatus.NOT_ACCEPTABLE,
            HTTPStatus.FORBIDDEN,
        ):
            # 429=限流，406=IP 配额窗，403=机器人检测封禁（均按路径 park）。
            b.consec_429 += 1
            if b.consec_429 >= BREAKER_STRIKES:
                dur = min(
                    self.policy.park_base * (2 ** min(b.park_step, _PARK_STEP_MAX)),
                    self.policy.park_max,
                )
                dur *= jitter(key + str(self._now()))
                b.park_until = self._now() + dur
                b.park_step += 1
        elif (
            HTTPStatus.OK <= status < HTTPStatus.BAD_REQUEST
            or status == HTTPStatus.NOT_FOUND
        ):
            # 成功/确定性 404 都证明窗口已过
            b.consec_429 = 0
            b.park_step = 0
            b.park_until = 0.0
        self._save()
