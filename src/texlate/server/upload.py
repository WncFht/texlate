"""上传物 unpack/sniff 安全件。"""

from __future__ import annotations

import gzip
import io
import re
import tarfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from texlate.arxiv.sniff import (
    GZIP_MAGIC,
    MAX_INFLATED,
    PDF_MAGIC,
    BlobKind,
    SniffError,
    SniffResult,
    sniff,
)
from texlate.arxiv.unpack import (
    MAX_FILE_BYTES,
    UnpackError,
    _unique_rename,
)
from texlate.core.fs import safe_filename
from texlate.server.settings import (
    INFLATED_CAP,
    MAX_FILES,
)

_BAD_ZIP_NAME = re.compile(r"^(?:[a-zA-Z]:|/|\\)")
_ZIP_CHUNK_BYTES = 64 * 1024


def _open_zip_target(target: Path, rel_s: str) -> tuple[BinaryIO | None, str | None]:
    """在写入前再次拒绝符号链接目标，避免跟随已存在的链接覆写外部文件。"""
    if target.is_symlink():
        return None, f"reject_dir_clash:{rel_s}"
    try:
        return target.open("wb"), None
    except OSError:
        return None, f"reject_io:{rel_s}"


def _zip_member_stream_write(  # noqa: C901, PLR0913 -- 流式解压、限额校验与落盘原子收口
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    dest: Path,
    rel_s: str,
    *,
    file_cap: int,
    total_remaining: int,
) -> tuple[int, str | None]:
    """按 64KB 流式解压并按真实字节限额（不信任头部 ``info.file_size``），防 zip-bomb。"""
    t_parts = PurePosixPath(rel_s).parts
    target = dest.joinpath(*t_parts)
    try:
        clash = (
            target.is_dir()
            or target.is_symlink()
            or any(
                (p := dest.joinpath(*t_parts[:i])).is_file() or p.is_symlink()
                for i in range(1, len(t_parts))
            )
        )
        if clash:
            return 0, f"reject_dir_clash:{rel_s}"
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0, f"reject_io:{rel_s}"

    try:
        src = zf.open(info)
    except (
        zipfile.BadZipFile,
        NotImplementedError,
        RuntimeError,
        OSError,
    ) as e:
        msg = f"bad member {info.filename}: {e}"
        raise UnpackError(msg) from e

    written = 0
    limit = min(file_cap, total_remaining)
    overflow_msg: str | None = None
    try:
        with src:
            out_fh, open_err = _open_zip_target(target, rel_s)
            if out_fh is None:
                return 0, open_err
            with out_fh:
                while True:
                    to_read = min(_ZIP_CHUNK_BYTES, max(1, limit - written + 1))
                    try:
                        chunk = src.read(to_read)
                    except (
                        zipfile.BadZipFile,
                        NotImplementedError,
                        RuntimeError,
                        OSError,
                    ) as e:
                        msg = f"bad member {info.filename}: {e}"
                        raise UnpackError(msg) from e
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > file_cap:
                        overflow_msg = (
                            f"zip member exceeds max file size ({file_cap}B):"
                            f" {info.filename}"
                        )
                        break
                    if written > total_remaining:
                        overflow_msg = (
                            f"zip inflated size exceeds cap ({INFLATED_CAP}B)"
                        )
                        break
                    try:
                        out_fh.write(chunk)
                    except OSError:
                        target.unlink(missing_ok=True)
                        return 0, f"reject_io:{rel_s}"
    except BaseException:
        target.unlink(missing_ok=True)
        raise

    if overflow_msg is not None:
        target.unlink(missing_ok=True)
        raise UnpackError(overflow_msg)
    return written, None


def _unpack_zip_zf(zf: zipfile.ZipFile, dest: Path) -> list[str]:
    """对已打开的 ``ZipFile`` 执行流式安全解包。"""
    warnings: list[str] = []
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES:
        msg = f"too_many_files:{len(infos)}"
        raise UnpackError(msg)
    total = 0
    seen: dict[str, str] = {}
    dest.mkdir(parents=True, exist_ok=True)
    for info in infos:
        rel = PurePosixPath(info.filename)
        parts = [p for p in rel.parts if p not in ("", ".")]
        if _BAD_ZIP_NAME.match(info.filename) or any(p == ".." for p in parts):
            warnings.append(f"reject:{info.filename}")
            continue
        rel_s = PurePosixPath(*parts).as_posix()
        low = rel_s.lower()
        if low in seen and seen[low] != rel_s:
            new_rel = _unique_rename(rel_s, seen)
            warnings.append(f"casefold_rename:{rel_s}->{new_rel}")
            rel_s, low = new_rel, new_rel.lower()
        elif low in seen:
            warnings.append(f"dup_member_overwrite:{rel_s}")
        seen[low] = rel_s
        written, w = _zip_member_stream_write(
            zf,
            info,
            dest,
            rel_s,
            file_cap=MAX_FILE_BYTES,
            total_remaining=INFLATED_CAP - total,
        )
        if w:
            warnings.append(w)
        else:
            total += written
    return warnings


def unpack_zip(data: bytes, dest: Path) -> list[str]:
    """流式安全解包 zip，拦截路径逃逸、超量文件与真实解压字节超限。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        msg = f"corrupt zip: {e}"
        raise UnpackError(msg) from e
    with zf:
        return _unpack_zip_zf(zf, dest)


def unpack_zip_path(path: Path, dest: Path) -> list[str]:
    """直接从磁盘路径流式解包 zip（避免把 80MB 上传包整体读入内存）。"""
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        msg = f"corrupt zip: {e}"
        raise UnpackError(msg) from e
    with zf:
        return _unpack_zip_zf(zf, dest)


def _zip_kind_from_zf(zf: zipfile.ZipFile) -> str:
    """对已打开的 ``ZipFile`` 细分 docx/epub/upload_tex。"""
    names = set(zf.namelist())
    if "word/document.xml" in names:
        return "docx"
    head = b""
    if "mimetype" in names:
        try:
            with zf.open("mimetype") as fp:
                head = fp.read(64).strip()
        except (KeyError, RuntimeError, NotImplementedError, OSError):
            head = b""  # 加密/坏成员退回 upload_tex 交解包处报错
    if head == b"application/epub+zip" or "META-INF/container.xml" in names:
        return "epub"
    return "upload_tex"


def _zip_kind(data: bytes) -> str:
    """PK 容器细分：docx/epub/upload_tex（坏 zip 交解包处报错）。"""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return _zip_kind_from_zf(zf)
    except zipfile.BadZipFile:
        pass  # 坏 zip 交给 upload_tex 路在解包处报错
    return "upload_tex"


def _zip_kind_path(path: Path) -> str:
    """直接从磁盘路径细分 PK 容器（避免 80MB 整读进内存）。"""
    try:
        with zipfile.ZipFile(path) as zf:
            return _zip_kind_from_zf(zf)
    except zipfile.BadZipFile:
        pass
    return "upload_tex"


def _is_all_zero_nonempty(path: Path) -> bool:
    """流式判定文件是否非空且全零（零成员空 tar 兼容）。"""
    saw_any = False
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                return saw_any
            saw_any = True
            if chunk.count(0) != len(chunk):
                return False


def _is_tar_path(path: Path) -> bool:
    """流式判定磁盘文件是否为 tar 流（与 ``arxiv.sniff._is_tar`` 同口径）。"""
    if _is_all_zero_nonempty(path):
        return True
    try:
        with tarfile.open(name=path, mode="r:"):
            return True
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return False


def _validate_gzip_path(path: Path, *, max_inflated: int = MAX_INFLATED) -> bool:
    """流式校验 gzip 流完整性；超 ``max_inflated`` 即停并视为 gzip（交解包层拒）。"""
    total = 0
    try:
        with gzip.GzipFile(filename=path, mode="rb") as gz:
            while True:
                chunk = gz.read(1 << 20)
                if not chunk:
                    return True
                total += len(chunk)
                if total > max_inflated:
                    return True
    except (OSError, EOFError, zlib.error):
        return False


def _classify_upload(data: bytes, filename: str) -> tuple[str, SniffResult | None]:
    r"""按魔数与内容将上传载荷分类为 ``(类别, SniffResult | None)``。"""
    if data[:4] == b"%PDF":
        return "pdf", None
    if data[:4] == b"PK\x03\x04":
        return "zip", None
    try:
        s = sniff(data)
    except SniffError:
        return "unknown", None
    if s.kind in (BlobKind.TAR, BlobKind.SINGLE):
        return s.kind.value, s
    text = filename.lower().endswith((".tex", ".ltx", ".latex", ".txt"))
    return ("text", None) if text or _looks_text(data) else ("unknown", None)


def sniff_upload(data: bytes, filename: str) -> str:
    """上传魔数路由：``upload_pdf|upload_tex|docx|epub|unknown``。"""
    kind, _s = _classify_upload(data, filename)
    if kind == "pdf":
        return "upload_pdf"
    if kind == "zip":
        return _zip_kind(data)
    return "unknown" if kind == "unknown" else "upload_tex"


def sniff_upload_path(path: Path, filename: str) -> str:
    """流式磁盘路径版上传魔数路由（避免 80MB 上传包整体读入内存）。"""
    with path.open("rb") as fh:
        head = fh.read(65536)
    if head[:4] == PDF_MAGIC:
        return "upload_pdf"
    if head[:4] == b"PK\x03\x04":
        return _zip_kind_path(path)
    if head[:2] == GZIP_MAGIC:
        return "upload_tex" if _validate_gzip_path(path) else "unknown"
    if _is_tar_path(path):
        return "upload_tex"
    text = filename.lower().endswith((".tex", ".ltx", ".latex", ".txt"))
    return "upload_tex" if text or _looks_text(head) else "unknown"


def _looks_text(data: bytes) -> bool:
    """前 64KB 无 NUL 且可 UTF-8 解码（NUL 合法于 UTF-8，需显式拦截二进制）。"""
    head = data[:65536]
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _safe_name(name: str) -> str:
    """上传文件名 → 安全落盘名（剥目录、滤怪字符，空则 main.tex）。"""
    base = safe_filename(name)
    if not base or not base.lower().endswith((".tex", ".ltx", ".latex", ".txt")):
        base = (base or "main") + ".tex"
    return base
