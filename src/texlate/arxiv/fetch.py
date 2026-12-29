r"""在线获取线缆层：HEAD 预检、条件 GET 与镜像故障转移（勿设 ``Accept-Encoding: identity``，会触发 arXiv WAF 406）。"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import time
from dataclasses import dataclass, field, replace
from enum import StrEnum
from http import HTTPStatus
from typing import TYPE_CHECKING, Final, Self

import httpx

from texlate import __version__
from texlate.arxiv.id import (  # noqa: F401 -- 保持 arxiv.fetch 既有导入面兼容
    ARXIV_ID_FIND_RX,
    CanonError,
    CanonId,
    canon,
    normalize_arxiv_id,
    req_base_ver,
    try_canon,
    valid_id,
)
from texlate.arxiv.ratelimit import ParkedError, RateLimiter, jitter
from texlate.arxiv.sniff import SniffError, SniffResult, sniff

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.arxiv.cache import CacheEntry

log = logging.getLogger(__name__)

ARXIV_HOST: Final = "arxiv.org"
EXPORT_HOST: Final = "export.arxiv.org"
DEFAULT_HOSTS: Final = (ARXIV_HOST, EXPORT_HOST)
DEFAULT_UA: Final = (
    f"texlate/{__version__} (+https://github.com/wncfht/texlate; "
    "mailto:research@texlate.dev)"
)
DL_CAP: Final = 150 * 1024 * 1024
RETRY_DELAYS: Final = (10.0, 30.0, 90.0)
#: 超出上限视同不可兑现（直接终止重试，避免 sleep 数天级巨值）。
MAX_RETRY_AFTER_S: Final = 300.0
TRANSIENT_STATUS: Final = frozenset(
    {
        HTTPStatus.NOT_ACCEPTABLE,  # 406 IP 配额窗
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)


class FetchStatus(StrEnum):
    """单次 GET 的线缆结果。"""

    OK = "ok"
    NOT_MODIFIED = "not_modified"
    NOT_FOUND = "not_found"
    TOO_LARGE = "too_large"
    PARKED = "parked"
    ERROR = "error"


class AcquireStatus(StrEnum):
    """端到端取源结果（对齐 docs/spec/arxiv-source.md 状态机失败终态）。"""

    OK = "ok"
    HIT = "cache_hit"
    NOT_FOUND = "not_found"
    PDF_ONLY = "pdf_only"
    UNKNOWN_FORMAT = "unknown_format"
    UNPACK_ERROR = "unpack_error"
    TOO_LARGE = "too_large"
    PARKED = "parked"
    BUDGET = "budget_exhausted"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class HeadInfo:
    """``HEAD /src/{id}`` 预检结果：resolved 版本 + 格式提示 + etag + 大小。"""

    http_status: int
    url: str
    cd_filename: str = ""
    resolved_version: int | None = None
    kind_hint: str = ""  # "tar.gz" | "gz" | "pdf" | ""
    etag: str = ""
    last_modified: str = ""
    content_length: int | None = None
    too_large: bool = False


@dataclass(slots=True)
class SrcResult:
    """GET e-print 结果。"""

    status: FetchStatus
    head: HeadInfo
    body: bytes | None = None
    sniffed: SniffResult | None = None
    attempts: int = 1
    detail: str = ""


@dataclass(slots=True)
class AcquireResult:
    """acquire_source 结果：缓存条目 + 过程信息。"""

    status: AcquireStatus
    arxiv_id: str
    resolved_version: int | None = None
    entry: CacheEntry | None = None
    head: HeadInfo | None = None
    warnings: list[str] = field(default_factory=list)
    detail: str = ""


#: ``get_src`` 内置 HEAD 请求分支失败时的占位 HeadInfo——无线缆响应可记，status=0 哨兵
_NO_HEAD: Final = HeadInfo(http_status=0, url="")


# ---------------------------------------------------------------- canon 响应头正则
# ID 规范化函数来自 ``texlate.arxiv.id``，本模块保留静态重导出以兼容调用方。

_CD_FN_RE: Final = re.compile(r'filename="?([^";]+)')
_CD_VER_RE: Final = re.compile(
    r"[vV](\d+)\.(tar\.gz|gz|pdf)$", re.IGNORECASE | re.ASCII
)


def _cd_filename(headers: httpx.Headers) -> str:
    m = _CD_FN_RE.search(headers.get("content-disposition", ""))
    return m.group(1) if m else ""


def _safe_int(digits: str) -> int | None:
    """数字串 → int；``int()`` 不可解析的 wire 异常（位数超限/unicode 数字）归 None。"""
    try:
        return int(digits)
    except ValueError:
        return None


def _parse_head(resp: httpx.Response, url: str, pinned: int | None) -> HeadInfo:
    cd = _cd_filename(resp.headers)
    ver: int | None = pinned
    hint = ""
    m = _CD_VER_RE.search(cd)
    if m:
        parsed = _safe_int(m.group(1))
        ver = parsed if parsed is not None else pinned
        hint = m.group(2).lower()
    elif cd.lower().endswith(".pdf"):
        hint = "pdf"
    cl = resp.headers.get("content-length")
    content_length = _safe_int(cl) if cl and cl.isdigit() else None
    return HeadInfo(
        http_status=resp.status_code,
        url=url,
        cd_filename=cd,
        resolved_version=ver,
        kind_hint=hint,
        etag=resp.headers.get("etag", ""),
        last_modified=resp.headers.get("last-modified", ""),
        content_length=content_length,
        too_large=content_length is not None and content_length > DL_CAP,
    )


def _src_url(host: str, arxiv_id: str, version: int | None) -> str:
    suffix = f"v{version}" if version else ""
    return f"https://{host}/src/{arxiv_id}{suffix}"


def _retry_delay(url: str, attempt: int, resp: httpx.Response | None) -> float:
    delay = RETRY_DELAYS[attempt - 1] * jitter(f"{url}#{attempt}")
    ra = resp.headers.get("retry-after") if resp is not None else None
    if ra:
        with contextlib.suppress(ValueError):
            secs = float(ra)
            if secs > MAX_RETRY_AFTER_S:
                # nan 比较恒 False，仍回落原 delay。
                return math.inf
            delay = max(delay, secs)
    return delay


def _make_client(*, trust_env: bool) -> httpx.Client:
    """Fetcher 默认 client 构型；``trust_env=False`` 即绕 env 代理的直连路径。"""
    return httpx.Client(
        headers={"User-Agent": DEFAULT_UA, "Accept": "*/*"},
        timeout=httpx.Timeout(connect=10.0, read=90.0, write=30.0, pool=10.0),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        trust_env=trust_env,
    )


def _env_proxy_set() -> bool:
    """环境变量中存在正向代理且未被 ``no_proxy=*`` 全豁免。"""
    if not any(
        os.environ.get(k)
        for k in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
    ):
        return False
    noproxy = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    return "*" not in {p.strip() for p in noproxy.split(",")}


class Fetcher:
    """带限速纪律的 arXiv 客户端。所有请求过 limiter（pacing+ 断路器 + 预算）。"""

    def __init__(
        self,
        limiter: RateLimiter | None = None,
        *,
        client: httpx.Client | None = None,
        hosts: tuple[str, ...] = DEFAULT_HOSTS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """注入 limiter/client（测试用 MockTransport）与重试 sleep。"""
        self.limiter = limiter or RateLimiter()
        self.hosts = hosts
        self._sleep = sleep
        self._owns_client = client is None
        self.client = client or _make_client(trust_env=True)
        self._direct_client: httpx.Client | None = None
        self._attempts = len(RETRY_DELAYS) + 1

    def close(self) -> None:
        """幂等关闭当前 client（含注入件）与惰性直连 client。"""
        self.client.close()
        if self._direct_client is not None and self._direct_client is not self.client:
            self._direct_client.close()

    def _open_direct(self) -> httpx.Client | None:
        """惰性直连路径：env 有代理且 client 是内建（注入件不参与）才开。"""
        if self._direct_client is None and self._owns_client and _env_proxy_set():
            self._direct_client = _make_client(trust_env=False)
        return self._direct_client

    def __enter__(self) -> Self:
        """进上下文返回自身——``with Fetcher() as f`` 出块自动 ``close()``。"""
        return self

    def __exit__(self, *_exc: object) -> None:
        """出上下文关连接池。"""
        self.close()

    # ---- 底层 ----

    def _request_once(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        *,
        client: httpx.Client | None = None,
    ) -> httpx.Response:
        c = self.client if client is None else client
        self.limiter.acquire(url)
        resp = c.request(method, url, headers=headers)
        self.limiter.report(url, resp.status_code)
        return resp

    def _retry[T](
        self,
        url: str,
        label: str,
        fn: Callable[[], tuple[httpx.Response, T | None]],
        *,
        attempts: int | None = None,
    ) -> tuple[httpx.Response, T | None]:
        """退避重试驱动：仅重试瞬时失败；确定性错误、Parked 与 Budget 直接上抛。"""
        last_exc: Exception | None = None
        last_resp: httpx.Response | None = None
        for attempt in range(self._attempts if attempts is None else attempts):
            if attempt:
                delay = _retry_delay(url, attempt, last_resp)
                if not math.isfinite(delay):
                    break
                why = (
                    f"HTTP {last_resp.status_code}"
                    if last_resp is not None
                    else (str(last_exc) or type(last_exc).__name__)
                )
                log.warning(
                    "%s %s failed (%s) → retry %d/%d in %.0fs",
                    label,
                    url,
                    why,
                    attempt,
                    len(RETRY_DELAYS),
                    delay,
                )
                self._sleep(delay)
            try:
                resp, result = fn()
            except (httpx.TransportError, OSError) as e:
                last_exc = e
                last_resp = None
                continue
            if result is not None:
                return resp, result
            last_resp = resp
            last_exc = None
        if last_resp is not None:
            return last_resp, None
        msg = f"transport failed after retries: {last_exc}"
        raise httpx.TransportError(msg) from last_exc

    def _request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        *,
        client: httpx.Client | None = None,
        attempts: int | None = None,
    ) -> httpx.Response:
        """单 URL 请求 + 退避重试（Parked/Budget 与确定性 RequestError 直接上抛）。"""

        def once() -> tuple[httpx.Response, httpx.Response | None]:
            resp = self._request_once(method, url, headers, client=client)
            if resp.status_code in TRANSIENT_STATUS:
                return resp, None
            return resp, resp

        resp, _done = self._retry(url, method, once, attempts=attempts)
        return resp

    def _request_get_body(
        self,
        url: str,
        headers: dict[str, str],
        *,
        client: httpx.Client | None = None,
        attempts: int | None = None,
    ) -> tuple[httpx.Response, bytes]:
        """流式 GET 并在 ``DL_CAP + 1`` 字节截断；非 200 或重试耗尽返回 ``b""``。"""
        c = self.client if client is None else client

        def once() -> tuple[httpx.Response, bytes | None]:
            self.limiter.acquire(url)
            with c.stream("GET", url, headers=headers) as resp:
                self.limiter.report(url, resp.status_code)
                if resp.status_code in TRANSIENT_STATUS:
                    return resp, None
                if resp.status_code != HTTPStatus.OK:
                    return resp, b""
                return resp, _read_capped(resp)

        resp, body = self._retry(url, "GET", once, attempts=attempts)
        return resp, b"" if body is None else body

    def _across_hosts[T](
        self,
        fn: Callable[[str, httpx.Client, int], T],
        *,
        client: httpx.Client | None = None,
        attempts: int | None = None,
    ) -> T:
        """按 hosts 序尝试（跳过 park）；全传输失败且存在 env 代理时切直连重探一轮。"""
        active_client = self.client if client is None else client
        active_attempts = self._attempts if attempts is None else attempts
        first_park: ParkedError | None = None
        last_err: Exception | None = None
        for host in self.hosts:
            try:
                return fn(host, active_client, active_attempts)
            except ParkedError as e:
                if first_park is None:
                    first_park = e
            except (httpx.RequestError, OSError) as e:
                last_err = e
        if (
            last_err is not None
            and first_park is None
            and (direct := self._open_direct()) is not None
            and active_client is not direct
        ):
            log.warning("all hosts transport-failed → direct retry (bypass env proxy)")
            result = self._across_hosts(fn, client=direct, attempts=1)
            # 直连探通后粘住并关闭旧代理池。
            old_client = self.client
            self.client = direct
            if self._owns_client and old_client is not direct:
                old_client.close()
            return result
        if last_err is not None and first_park is None:
            raise last_err
        if first_park is not None:
            raise first_park
        msg = f"all hosts failed: {last_err}"
        raise httpx.TransportError(msg)

    # ---- 对外 ----

    def head_src(self, arxiv_id: str, version: int | None = None) -> HeadInfo:
        """HEAD 预检（一次请求 = hasSrc + 版本 + 三态格式预检）。"""
        base, ver = req_base_ver(arxiv_id, version)
        resp = self._across_hosts(
            lambda host, client, attempts: self._request(
                "HEAD",
                _src_url(host, base, ver),
                {},
                client=client,
                attempts=attempts,
            )
        )
        return _parse_head(resp, str(resp.url), ver)

    def get_url(
        self, url: str, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        """GET 绝对 URL（同一限速/退避纪律）——export api / oai 元数据端点用。"""
        return self._request("GET", url, headers or {})

    def head_path(self, path: str) -> httpx.Response:
        """HEAD 同 path 按 ``hosts`` 序跨镜像尝试——/html/、/pdf/ 降级探测用。"""
        return self._across_hosts(
            lambda host, client, attempts: self._request(
                "HEAD",
                f"https://{host}{path}",
                {},
                client=client,
                attempts=attempts,
            )
        )

    def get_path(self, path: str) -> httpx.Response:
        """GET 同 path 按 ``hosts`` 序跨镜像尝试——/html/ 降级链取页用。"""
        return self._across_hosts(
            lambda host, client, attempts: self._request(
                "GET",
                f"https://{host}{path}",
                {},
                client=client,
                attempts=attempts,
            )
        )

    def get_src(
        self,
        arxiv_id: str,
        version: int | None = None,
        *,
        head: HeadInfo | None = None,
        etag: str = "",
        last_modified: str = "",
    ) -> SrcResult:
        """执行 HEAD 预检与条件 GET，并用魔数判别包体格式（``BudgetExhaustedError`` 原样上抛）。"""
        base, ver = req_base_ver(arxiv_id, version)
        if head is None:
            try:
                head = self.head_src(base, ver)
            except ParkedError as e:
                return SrcResult(FetchStatus.PARKED, _NO_HEAD, detail=str(e))
            except (httpx.RequestError, OSError) as e:
                return SrcResult(FetchStatus.ERROR, _NO_HEAD, detail=str(e))
        early = _head_gate(head)
        if early is not None:
            return early
        cond: dict[str, str] = {}
        if etag:
            cond["If-None-Match"] = etag
        if last_modified:
            cond["If-Modified-Since"] = last_modified
        try:
            resp, body = self._across_hosts(
                lambda host, client, attempts: self._request_get_body(
                    _src_url(host, base, ver),
                    cond,
                    client=client,
                    attempts=attempts,
                )
            )
        except ParkedError as e:
            return SrcResult(FetchStatus.PARKED, head, detail=str(e))
        except (httpx.RequestError, OSError) as e:
            return SrcResult(FetchStatus.ERROR, head, detail=str(e))
        return _body_result(resp, head, body)


def _head_gate(head: HeadInfo) -> SrcResult | None:
    """HEAD 裁决：404/异常/超限 → 提前结束；None = 放行 GET。"""
    if head.http_status == HTTPStatus.NOT_FOUND:
        return SrcResult(FetchStatus.NOT_FOUND, head)
    if head.http_status >= HTTPStatus.BAD_REQUEST:
        return SrcResult(FetchStatus.ERROR, head, detail=f"head:{head.http_status}")
    if head.too_large:
        return SrcResult(FetchStatus.TOO_LARGE, head)
    return None


def _read_capped(resp: httpx.Response) -> bytes:
    """流式收 body，``DL_CAP``+1B 即断——恶意超大响应不整量进内存。"""
    buf = bytearray()
    for chunk in resp.iter_bytes(chunk_size=65536):
        buf += chunk
        if len(buf) > DL_CAP:
            return bytes(buf[: DL_CAP + 1])
    return bytes(buf)


def _body_result(resp: httpx.Response, head: HeadInfo, body: bytes) -> SrcResult:
    """GET 响应 → SrcResult（304/404/200 + 魔数判别）。body 已截到 cap+1。"""
    early = {
        HTTPStatus.NOT_MODIFIED: FetchStatus.NOT_MODIFIED,
        HTTPStatus.NOT_FOUND: FetchStatus.NOT_FOUND,
    }.get(resp.status_code)
    if early is not None:
        return SrcResult(early, head)
    if resp.status_code != HTTPStatus.OK:
        return SrcResult(FetchStatus.ERROR, head, detail=f"get:{resp.status_code}")
    if len(body) > DL_CAP:
        return SrcResult(FetchStatus.TOO_LARGE, head)
    refreshed = _refresh_head(resp, head)
    if refreshed is None:
        return SrcResult(
            FetchStatus.ERROR, head, body=body, detail="malformed_cd_version"
        )
    head = refreshed
    try:
        sniffed = sniff(body)
    except SniffError as e:
        return SrcResult(FetchStatus.ERROR, head, body=body, detail=str(e))
    return SrcResult(FetchStatus.OK, head, body=body, sniffed=sniffed)


def _refresh_head(resp: httpx.Response, head: HeadInfo) -> HeadInfo | None:
    """以 GET 响应头刷新版本与验证头；版本标记非法时返回 ``None``。"""
    cd = _cd_filename(resp.headers)
    m = _CD_VER_RE.search(cd)
    new_ver = head.resolved_version
    if m:
        new_ver = _safe_int(m.group(1))
        if new_ver is None:
            return None
    return replace(
        head,
        cd_filename=cd or head.cd_filename,
        resolved_version=new_ver,
        etag=resp.headers.get("etag", head.etag),
        last_modified=resp.headers.get("last-modified", head.last_modified),
    )
