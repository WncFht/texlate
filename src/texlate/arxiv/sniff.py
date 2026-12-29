r"""e-print 线缆格式判别（魔数优先）与 ``pdf_wrapper`` 源码壳检测。"""

from __future__ import annotations

import gzip
import io
import re
import tarfile
import zlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from texlate.core.texscan import (
    BEGIN_DOC_RX,
    END_DOC_RX,
    mask_tex,
)

#: TeX 主文件扩展名（含 ``.ltx``/``.latex``）
TEX_EXT: Final = (".tex", ".ltx", ".latex")

GZIP_MAGIC: Final = b"\x1f\x8b"
PDF_MAGIC: Final = b"%PDF"

#: 解包规格上限（docs/spec/arxiv-source.md）：解压总量 ≤512MB。
MAX_INFLATED: Final = 512 * 1024 * 1024
#: pdf_wrapper 正文含量阈值：剥 preamble 后可见文本 <2KB。
WRAPPER_TEXT_CAP: Final = 2048


class BlobKind(StrEnum):
    """e-print 线缆格式。"""

    TAR = "tar"
    SINGLE = "single_gz"
    PDF = "pdf"
    UNKNOWN = "unknown"


class SniffError(Exception):
    """gzip 封装损坏等无法判别的错误。"""


@dataclass(frozen=True, slots=True)
class SniffResult:
    """魔数判别结果。

    ``payload`` 是 gunzip 后的字节（tar / single_gz 两态）；``oversized``
    为 True 时解压流超过 MAX_INFLATED，payload 置 None，由 unpack 层拒绝。
    """

    kind: BlobKind
    payload: bytes | None
    raw_size: int
    inflated_size: int | None = None
    oversized: bool = False


def _gunzip(blob: bytes, cap: int) -> tuple[bytes | None, int, bool]:
    """有上限的 gunzip。返回 (payload, inflated_size, oversized)。"""
    out = io.BytesIO()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as gz:
            while True:
                chunk = gz.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                if out.tell() > cap:
                    return None, out.tell(), True
    except (OSError, EOFError, zlib.error) as e:
        msg = f"corrupt gzip stream: {e}"
        raise SniffError(msg) from e
    data = out.getvalue()
    return data, len(data), False


def _is_tar(payload: bytes) -> bool:
    """用 ``tarfile.open(mode="r:")`` 试开判别 tar 流（全零非空流视作空 tar）。"""
    if payload and payload.count(0) == len(payload):
        return True
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:"):
            return True
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return False


def sniff(blob: bytes, *, max_inflated: int = MAX_INFLATED) -> SniffResult:
    """判别 e-print 原始字节格式。tar/single_gz 顺带返回解压后字节。"""
    if blob[:4] == PDF_MAGIC:
        return SniffResult(kind=BlobKind.PDF, payload=None, raw_size=len(blob))
    if blob[:2] == GZIP_MAGIC:
        payload, inflated, oversized = _gunzip(blob, max_inflated)
        if oversized or payload is None:
            return SniffResult(
                kind=BlobKind.TAR,  # 种类未定，先按 gzip 记；oversized 为拒绝信号
                payload=None,
                raw_size=len(blob),
                inflated_size=inflated,
                oversized=True,
            )
        kind = BlobKind.TAR if _is_tar(payload) else BlobKind.SINGLE
        return SniffResult(
            kind=kind, payload=payload, raw_size=len(blob), inflated_size=inflated
        )
    if _is_tar(blob):
        # 未压缩 tar：历史上存在，免费兼容
        return SniffResult(
            kind=BlobKind.TAR, payload=blob, raw_size=len(blob), inflated_size=len(blob)
        )
    return SniffResult(kind=BlobKind.UNKNOWN, payload=None, raw_size=len(blob))


# ---------------------------------------------------------------------------
# pdf_wrapper 源码壳检测（第四态）


@dataclass(frozen=True, slots=True)
class WrapperVerdict:
    r"""pdf_wrapper 判定结果。

    ``is_wrapper`` = 有 includepdf 类命令 ∧ section==0 ∧ 可见文本 <2KB。
    ``is_stub`` 放宽 includepdf 要求——正文退化的其他形态也标出。
    """

    is_wrapper: bool
    is_stub: bool
    has_includepdf: bool
    n_sections: int
    body_text_bytes: int
    matched: list[str] = field(default_factory=list)


_INCLUDEPDF_RE: Final = re.compile(r"\\includepdf\w*")
#: 须放行 ``[short]`` 可选参，避免漏计 section 误判 wrapper。
_SECTION_RE: Final = re.compile(
    r"\\(?:part|chapter|section|subsection|subsubsection|paragraph|subparagraph)"
    r"\*?\s*(?:\[[^\]]*\])?\s*\{"
)
# 控制序列 + 参数括号 + 花括号整段剥掉，剩下的近似「可见文本」
_COMMAND_RE: Final = re.compile(
    r"\\[a-zA-Z@]+\*?\s*(\[[^\]]*\])?\s*(\{[^{}]*\})?|\\[\\{}$&%#_^~]|\\."
)
_BRACE_RE: Final = re.compile(r"[{}]")


def _body_text(source: str) -> str:
    m = BEGIN_DOC_RX.search(source)
    if not m:
        return ""
    end = END_DOC_RX.search(source, m.end())
    return source[m.end() : end.start() if end else len(source)]


def _visible_text(body: str) -> str:
    """剥命令/括号/注释后剩下的近似可见文本。"""
    text = _COMMAND_RE.sub(" ", body)
    text = _BRACE_RE.sub(" ", text)
    return " ".join(text.split())


def check_pdf_wrapper(
    source: str, *, text_cap: int = WRAPPER_TEXT_CAP, pre_stripped: bool = False
) -> WrapperVerdict:
    r"""检测 ``\includepdf`` 包装壳（``pre_stripped=True`` 跳过重复遮盖）。"""
    stripped = source if pre_stripped else mask_tex(source, keep_verbatim=True)
    body = _body_text(stripped)
    includepdf_hits = _INCLUDEPDF_RE.findall(body)
    n_sections = len(_SECTION_RE.findall(body))
    text_bytes = len(_visible_text(body).encode("utf-8", "replace"))
    is_stub = n_sections == 0 and text_bytes < text_cap
    return WrapperVerdict(
        is_wrapper=bool(includepdf_hits) and is_stub,
        is_stub=is_stub,
        has_includepdf=bool(includepdf_hits),
        n_sections=n_sections,
        body_text_bytes=text_bytes,
        matched=sorted(set(includepdf_hits)),
    )
