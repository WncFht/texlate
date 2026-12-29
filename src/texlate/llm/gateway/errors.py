"""HTTP/协议层错误分类学、状态码映射与传输异常包装。"""

from __future__ import annotations

import json
import ssl

import httpx

from texlate.core.text import SECRET_PATTERNS as _SECRET_PATTERNS
from texlate.core.text import scrub

HTTP_OK = 200
HTTP_BAD_REQUEST = 400
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_PAYMENT_REQUIRED = 402
HTTP_NOT_FOUND = 404
HTTP_TOO_MANY_REQUESTS = 429
RETRYABLE_4XX = frozenset({408, 409, 425})
SERVER_ERROR_MIN = 500
MAX_RETRY_AFTER_S = 60.0


class XlatError(Exception):
    """xlat 层异常基类。"""


class ChatError(XlatError):
    """HTTP/协议层错误。`status` 为 HTTP 码（传输层错误为 -1），`retryable` 供退避判定。"""

    def __init__(  # noqa: PLR0913 -- HTTP/协议层错误携带状态码/重试/用量元数据
        self,
        message: str,
        *,
        status: int = -1,
        retryable: bool = False,
        retry_after: float | None = None,
        max_tries: int | None = None,
        usage: object = None,
        model: str = "",
    ) -> None:
        """构造 HTTP/协议层错误（``status=-1`` 表传输层错误；``usage`` 供先记账后抛错）。"""
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.max_tries = max_tries
        self.usage = usage
        self.model = model


class AuthError(ChatError):
    """401/403 认证失败——重试无意义。"""


class BillingError(ChatError):
    """402 余额不足——重试无意义。"""


class EndpointNotFoundError(ChatError):
    """404 地址/模型错——重试无意义（清单≠可用须换模型）。"""


class ClientRejectedError(ChatError):
    """其余 4xx——请求本身被拒，重试无意义。"""


class ContentFilterError(ChatError):
    """上游内容过滤拒答；``retryable=True`` 且 ``max_tries=1`` 以触发换模或拆单而不盲目同模重试。"""

    def __init__(
        self,
        message: str,
        *,
        status: int = HTTP_OK,
        usage: object = None,
        model: str = "",
    ) -> None:
        """过滤拒答：retryable + 总尝试数封顶 1（切模型分支内消化，不同模重试）。"""
        super().__init__(
            message,
            status=status,
            retryable=True,
            max_tries=1,
            usage=usage,
            model=model,
        )


class RetryableHTTPError(ChatError):
    """408/409/425/429/5xx——可重试（429 用 `3^attempt`、下限 5s；Retry-After 从其值）。"""


class LengthTruncatedError(ChatError):
    """``finish_reason=="length"`` 截断；``max_tries=1`` 直接交由上层拆批或二分。"""

    def __init__(
        self,
        message: str,
        *,
        partial_content: str = "",
        usage: object = None,
        model: str = "",
    ) -> None:
        """截断错误：携带已收到的部分正文与已计费 token 用量。"""
        super().__init__(
            message,
            status=HTTP_OK,
            retryable=True,
            max_tries=1,
            usage=usage,
            model=model,
        )
        self.partial_content = partial_content


class EmptyContentError(ChatError):
    """HTTP 200 但正文为空；``retryable=True`` 且 ``max_tries=2``。"""

    def __init__(
        self,
        message: str,
        *,
        usage: object = None,
        model: str = "",
    ) -> None:
        """空响应：retryable + 总尝试数封顶 2 + 可选用量。"""
        super().__init__(
            message,
            status=HTTP_OK,
            retryable=True,
            max_tries=2,
            usage=usage,
            model=model,
        )


class MalformedResponseError(ChatError):
    """HTTP 200 但响应体非协议形态；``retryable=True`` 且 ``max_tries=2``。"""

    def __init__(self, message: str) -> None:
        """畸形 200 响应：retryable + 总尝试数封顶 2。"""
        super().__init__(message, status=HTTP_OK, retryable=True, max_tries=2)


def _retry_after(headers: httpx.Headers) -> float | None:
    """解析 Retry-After 头（仅接受 ≤60s 的 ASCII 十进制秒数，否则返回 ``None``）。"""
    raw = headers.get("retry-after")
    if not raw:
        return None
    raw = raw.strip()
    # str.isdigit 含 Unicode 上标数字，float() 无法解析
    if raw.isascii() and raw.isdigit():
        secs = float(raw)
        return secs if secs <= MAX_RETRY_AFTER_S else None
    return None


def _body_retry_after(body: str) -> float | None:
    """从错误 JSON ``error.retry_after`` 读取秒数（429 时优先于响应头）。"""
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError, RecursionError):
        return None
    err = data.get("error") if isinstance(data, dict) else None
    raw = err.get("retry_after") if isinstance(err, dict) else None
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        secs = float(raw)
        return secs if 0 <= secs <= MAX_RETRY_AFTER_S else None
    return None


def classify_status(
    status: int, redacted_body: str, headers: httpx.Headers
) -> ChatError:
    """将 HTTP 状态码映射为 ``ChatError`` 子类；``redacted_body`` 须已按 api_key 脱敏。"""
    msg = f"HTTP {status}: {scrub(redacted_body, strict=True)[:300]}"
    if status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN):
        return AuthError(msg, status=status)
    if status == HTTP_PAYMENT_REQUIRED:
        return BillingError(msg, status=status)
    if status == HTTP_NOT_FOUND:
        return EndpointNotFoundError(msg, status=status)
    if (
        status == HTTP_TOO_MANY_REQUESTS
        or status in RETRYABLE_4XX
        or status >= SERVER_ERROR_MIN
    ):
        retry_after = _retry_after(headers)
        if status == HTTP_TOO_MANY_REQUESTS:
            retry_after = _body_retry_after(redacted_body) or retry_after
        return RetryableHTTPError(
            msg, status=status, retryable=True, retry_after=retry_after
        )
    if status == HTTP_BAD_REQUEST and "content_filter" in redacted_body:
        return ContentFilterError(msg, status=status)
    return ClientRejectedError(msg, status=status)


def is_transient_provider_error(e: BaseException) -> bool:
    """判定是否为可降级单块重试的瞬时 provider/传输错误（排除 401/402/403/404 与非重试 4xx）。"""
    if isinstance(e, TimeoutError):
        return True
    if not isinstance(e, ChatError):
        return False
    if isinstance(
        e,
        (
            AuthError,
            BillingError,
            EndpointNotFoundError,
            ClientRejectedError,
            ContentFilterError,
            LengthTruncatedError,
            EmptyContentError,
            MalformedResponseError,
        ),
    ):
        return False
    if e.status in (
        HTTP_BAD_REQUEST,
        HTTP_UNAUTHORIZED,
        HTTP_FORBIDDEN,
        HTTP_PAYMENT_REQUIRED,
        HTTP_NOT_FOUND,
    ):
        return False
    return e.retryable


def _raise_for_finish(
    finish: str,
    content: str,
    *,
    detail: str = "",
    usage: object = None,
    model: str = "",
) -> None:
    """对 ``length`` / ``content_filter`` / 空正文早抛并挂载 ``usage`` 与 ``model``。"""
    suffix = f" [{detail}]" if detail else ""
    if finish == "length" and not content:
        msg = (
            "finish_reason=length with empty content "
            f"(reasoning model burned the whole budget?){suffix}"
        )
        raise LengthTruncatedError(msg, usage=usage, model=model)
    if finish == "length":
        msg = f"finish_reason=length: output truncated{suffix}"
        raise LengthTruncatedError(
            msg, partial_content=content, usage=usage, model=model
        )
    if finish == "content_filter":
        msg = (
            f"finish_reason=content_filter: provider filtered request/response{suffix}"
        )
        raise ContentFilterError(msg, usage=usage, model=model)
    if not content.strip():
        msg = f"empty content in response{suffix}"
        raise EmptyContentError(msg, usage=usage, model=model)


#: 转口保留模块属性名供单测检查覆盖率
_ = _SECRET_PATTERNS

_TRANSPORT_ERRORS = (
    httpx.InvalidURL,
    httpx.TransportError,
    httpx.DecodingError,
    ssl.SSLError,
)


def _transport_error(e: Exception) -> ChatError:
    """HTTP 传输族异常 → ChatError 分类：``httpx.InvalidURL``→``ChatError``（非重试），其余→``RetryableHTTPError``。"""
    if isinstance(e, httpx.InvalidURL):
        return ChatError(f"invalid request URL: {e}")
    return RetryableHTTPError(
        f"transport error: {type(e).__name__} {e}".rstrip(), retryable=True
    )
