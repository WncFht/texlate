r"""e-print 线缆格式判别与 pdf_wrapper 源码壳检测（docs/spec/arxiv-source.md）。

判别顺序（魔数优先，content-disposition 只作预检提示）::

    bytes[0:2] == 1f 8b   → gzip 封装
      └ gunzip → tarfile 试开成功 → tar 多文件
                 否则             → 单文件 .tex 本体
    bytes[0:4] == "%PDF"  → PDF 直投（无源码 → sidecar）
    其他                  → 遗留格式告警（实测已绝迹，95% 上界 <1.6%）

另补一条 docs 未写的廉价分支：裸 blob 能开 tar 流 → 未压缩 tar
（arXiv 历史上出现过未压缩 tar 提交）。

第四态 ``pdf_wrapper``：源码包合法、有 ``\documentclass``，但正文是
``\includepdf``/``\pdfpages`` 壳（1412.6980v9 实证）。hasSrc 之外加正文
含量检测：剥 preamble 后 section==0 ∧ 文本 <2KB → 判 wrapper，走降级链。
"""

from __future__ import annotations

import gzip
import io
import re
import tarfile
import zlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from texlate.arxiv._texutil import strip_comments
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    END_DOC_RX,
)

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
    """判定 payload 是否 tar 流——``tarfile`` 试开裁决而非 ustar 魔数硬分。

    魔数命中只说明 offset 257 有 ``ustar`` 字面：单文件 .tex 正文撞字面
    曾误判 TAR 致合法 e-print 整包拒收；零成员空 tar 全零无魔数曾落
    SINGLE 臂写成幻影 ``{stem}.tex``。真值 = ``unpack_tar`` 同口径
    ``mode="r:"`` 能否开流——与解包端判定天然一致（v7 无魔数 tar 同获
    覆盖）。全零非空 payload 先分流 TAR：零成员包无头可验，且新版
    tarfile 对全零流直接 ReadError——走 unpack 空树不落幻影文件。
    """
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

    ``is_wrapper`` = 有 includepdf 类命令 ∧ section==0 ∧ 可见文本 <2KB
    （1412.6980v9 校准：298B 源码、正文仅一条 ``\\includepdf``）。
    ``is_stub`` 放宽 includepdf 要求——正文退化的其他形态也标出。
    """

    is_wrapper: bool
    is_stub: bool
    has_includepdf: bool
    n_sections: int
    body_text_bytes: int
    matched: list[str] = field(default_factory=list)


# \includepdf / \includepdfmerge / \includepdfset（pdfpages 宏包）
_INCLUDEPDF_RE: Final = re.compile(r"\\includepdf\w*")
#: 可选 ``[short]`` 实参须放行——``\section[s]{l}`` 漏计曾低估 n_sections
#: 致 includepdf+ 可选参 section 的真文档成 is_stub/is_wrapper 假阳。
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
    r"""检测 includepdf 包装壳。``source`` 为主文件全文（未剥注释亦可）。

    ``pre_stripped=True`` 表示 ``source`` 已是 ``strip_comments`` 输出
    （如 ``locate`` 的 ``FileNode.stripped`` 视图）——跳过内部重复剥离；
    剥除是幂等变换，两口径结果一致。
    """
    stripped = source if pre_stripped else strip_comments(source)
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
