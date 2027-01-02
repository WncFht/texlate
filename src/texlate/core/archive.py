"""L0 有界流与归档读取原语：字节流/HTTP 响应有界读、zip 上限读与三形态 ``BlobArchive``。"""

from __future__ import annotations

import contextlib
import logging
import tarfile
import zipfile
from pathlib import PurePosixPath
from typing import IO, TYPE_CHECKING, Any, Protocol, Self

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

log = logging.getLogger(__name__)

ARCHIVE_MEMBER_CAP = 16 << 20
ARCHIVE_TOTAL_CAP = 64 << 20

__all__ = [
    "ARCHIVE_MEMBER_CAP",
    "ARCHIVE_TOTAL_CAP",
    "BlobArchive",
    "ZipCapError",
    "bounded_zip_read",
    "norm_archive_rel",
    "read_http_capped",
    "read_stream_bounded",
]


class _ByteChunkResponse(Protocol):
    """Minimal structural protocol matching ``httpx.Response.iter_bytes``."""

    def iter_bytes(self, chunk_size: int | None = None) -> Iterator[bytes]: ...


def read_stream_bounded(
    stream: IO[bytes], cap: int, *, chunk_size: int = 65536
) -> bytes | None:
    """按块有界读取二进制流，累计超出 ``cap`` 字节立即中止并返回 ``None``。"""
    if cap < 0:
        return None
    chunks: list[bytes] = []
    seen = 0
    while True:
        to_read = min(chunk_size, max(1, cap - seen + 1))
        chunk = stream.read(to_read)
        if not chunk:
            break
        seen += len(chunk)
        if seen > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def read_http_capped(
    resp: _ByteChunkResponse,
    cap: int,
    *,
    chunk_size: int = 65536,
    on_progress: Callable[[int], None] | None = None,
) -> bytes | None:
    """按块有界读取 HTTP 响应体，累计超出 ``cap`` 字节立即中止并返回 ``None``。"""
    if cap < 0:
        return None
    chunks: list[bytes] = []
    seen = 0
    for chunk in resp.iter_bytes(chunk_size=chunk_size):
        if not chunk:
            continue
        seen += len(chunk)
        if seen > cap:
            return None
        chunks.append(chunk)
        if on_progress is not None:
            on_progress(seen)
    return b"".join(chunks)


class ZipCapError(ValueError):
    """zip 成员读取超出字节上限，携带结构化 ``reason``（``declared_size`` / ``inflated_size``）。"""

    def __init__(self, message: str, *, reason: str) -> None:
        """记录超限原因 ``reason`` 并透传错误消息。"""
        super().__init__(message)
        self.reason = reason


def bounded_zip_read(
    zf: zipfile.ZipFile,
    member: zipfile.ZipInfo | str,
    max_bytes: int,
) -> bytes:
    """按块有界读取 zip 成员，声明或解压大小超出 ``max_bytes`` 均抛 ``ZipCapError``。"""
    info = zf.getinfo(member) if isinstance(member, str) else member
    if info.file_size > max_bytes:
        msg = (
            f"zip member {info.filename!r} declared size exceeds cap: "
            f"{info.file_size}B > {max_bytes}B"
        )
        raise ZipCapError(msg, reason="declared_size")
    with zf.open(info) as fp:
        blob = read_stream_bounded(fp, max_bytes)
    if blob is None:
        msg = f"zip member {info.filename!r} inflated size exceeds cap: >{max_bytes}B"
        raise ZipCapError(msg, reason="inflated_size")
    return blob


def norm_archive_rel(name: str) -> str | None:
    """``src_file``/归档成员名 → posix 相对路径；``..``/绝对/控字/空 → ``None``。"""
    from texlate.core.fs import (  # noqa: PLC0415 -- 避免与 core.fs 重导出互引成环
        safe_rel,
    )

    rel = safe_rel(name, strip_dot_prefix=True, reject_ctrl=True)
    return rel.as_posix() if rel is not None else None


class BlobArchive:
    """磁盘归档 blob 有界读取器（tar → zip → 裸文本三形态探测）。"""

    def __init__(self, path: Path) -> None:
        """记录 blob 路径；句柄打开推迟至首次读取。"""
        self._path = path
        self._tf: tarfile.TarFile | None = None
        self._zf: zipfile.ZipFile | None = None
        self._raw_mode = False
        self._names: dict[str, Any] | None = None
        self._opened = False

    def close(self) -> None:
        """关闭已打开的 ``TarFile`` 或 ``ZipFile`` 归档句柄。"""
        if self._tf is not None:
            with contextlib.suppress(OSError):
                self._tf.close()
            self._tf = None
        if self._zf is not None:
            with contextlib.suppress(OSError):
                self._zf.close()
            self._zf = None

    def __enter__(self) -> Self:
        """进入上下文管理器并返回自身。"""
        return self

    def __exit__(self, *_exc: object) -> None:
        """退出上下文管理器并关闭底层归档句柄。"""
        self.close()

    def _ensure_open(self) -> None:
        if self._opened:
            return
        self._opened = True
        try:
            self._tf = tarfile.open(self._path, mode="r:*")  # noqa: SIM115 -- 句柄生命周期与 self 同寿
        except (OSError, tarfile.TarError):
            self._tf = None
        else:
            return
        try:
            self._zf = zipfile.ZipFile(self._path)
        except (OSError, zipfile.BadZipFile):
            self._zf = None
        else:
            return
        self._raw_mode = True

    def member(self, want: str, *, cap: int | None = None) -> bytes | None:
        """按归一化相对路径 ``want`` 有界读取成员字节；未命中/超限/坏包返回 ``None``。"""
        eff_cap = ARCHIVE_MEMBER_CAP if cap is None else cap
        self._ensure_open()
        if self._tf is not None:
            return self._member_tar(want, eff_cap)
        if self._zf is not None:
            return self._member_zip(want, eff_cap)
        if self._raw_mode and PurePosixPath(want).name == self._path.name:
            try:
                with self._path.open("rb") as fh:
                    return read_stream_bounded(fh, eff_cap)
            except OSError:
                return None
        return None

    def _member_tar(self, want: str, cap: int) -> bytes | None:
        tf = self._tf
        if tf is None:
            return None
        if self._names is None:
            names: dict[str, Any] = {}
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                rel = norm_archive_rel(m.name)
                if rel:
                    names.setdefault(rel, m)
            self._names = names
        m = self._names.get(want)
        if m is None:
            return None
        try:
            f = tf.extractfile(m)
        except (KeyError, OSError, tarfile.TarError):
            return None
        if f is None:
            return None
        try:
            with f:
                return read_stream_bounded(f, cap)
        except (OSError, tarfile.TarError):
            return None

    def _member_zip(self, want: str, cap: int) -> bytes | None:
        zf = self._zf
        if zf is None:
            return None
        if self._names is None:
            names: dict[str, Any] = {}
            for n in zf.namelist():
                rel = norm_archive_rel(n)
                if rel:
                    names.setdefault(rel, n)
            self._names = names
        name = self._names.get(want)
        if name is None:
            return None
        try:
            with zf.open(name) as fh:
                return read_stream_bounded(fh, cap)
        except (
            KeyError,
            OSError,
            RuntimeError,
            NotImplementedError,
            zipfile.BadZipFile,
        ):
            return None

    def _iter_tar_bytes(
        self, suffixes: tuple[str, ...], member_cap: int, total_cap: int
    ) -> Iterator[tuple[str, bytes]]:
        tf = self._tf
        if tf is None:
            return
        remaining = total_cap
        for m in tf.getmembers():
            if remaining <= 0:
                break
            if not m.isfile() or not m.name.lower().endswith(suffixes):
                continue
            try:
                f = tf.extractfile(m)
                if f is None:
                    continue
                with f:
                    raw = read_stream_bounded(f, min(member_cap, remaining))
            except Exception as e:  # noqa: BLE001 -- 坏成员跳过
                log.debug("archive tar member skip %s: %s", m.name, e)
                continue
            if raw is None:
                log.debug("archive tar member cap exceeded %s", m.name)
                continue
            remaining -= len(raw)
            yield m.name, raw

    def _iter_zip_bytes(
        self, suffixes: tuple[str, ...], member_cap: int, total_cap: int
    ) -> Iterator[tuple[str, bytes]]:
        zf = self._zf
        if zf is None:
            return
        remaining = total_cap
        for n in zf.namelist():
            if remaining <= 0:
                break
            if not n.lower().endswith(suffixes):
                continue
            try:
                with zf.open(n) as fh:
                    raw = read_stream_bounded(fh, min(member_cap, remaining))
            except Exception as e:  # noqa: BLE001 -- 坏成员跳过
                log.debug("archive zip member skip %s: %s", n, e)
                continue
            if raw is None:
                log.debug("archive zip member cap exceeded %s", n)
                continue
            remaining -= len(raw)
            yield n, raw

    def iter_bytes(
        self,
        suffixes: tuple[str, ...],
        *,
        member_cap: int | None = None,
        total_cap: int | None = None,
        raw_name: str | None = None,
    ) -> Iterator[tuple[str, bytes]]:
        """有界流式遍历归档内指定后缀成员并产出 ``(name, 原始字节)``。"""
        eff_member = ARCHIVE_MEMBER_CAP if member_cap is None else member_cap
        eff_total = ARCHIVE_TOTAL_CAP if total_cap is None else total_cap
        self._ensure_open()
        if self._tf is not None:
            yield from self._iter_tar_bytes(suffixes, eff_member, eff_total)
            return
        if self._zf is not None:
            yield from self._iter_zip_bytes(suffixes, eff_member, eff_total)
            return
        if self._raw_mode:
            with self._path.open("rb") as fh:
                raw = fh.read(eff_member)
            name = self._path.name if raw_name is None else raw_name
            yield name, raw

    def iter_texts(
        self,
        suffixes: tuple[str, ...],
        *,
        member_cap: int | None = None,
        total_cap: int | None = None,
        raw_name: str | None = None,
    ) -> Iterator[tuple[str, str]]:
        """有界流式遍历归档内指定后缀成员并解码为 ``(name, utf-8 文本)``。"""
        for name, raw in self.iter_bytes(
            suffixes,
            member_cap=member_cap,
            total_cap=total_cap,
            raw_name=raw_name,
        ):
            yield name, raw.decode("utf-8", "replace")
