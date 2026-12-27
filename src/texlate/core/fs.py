r"""L0 文件系统与归档安全原语 —— 路径防御、数据/缓存根、原子落盘、有界解压与 tar 伪装闸。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final

from texlate.core.config import ENV_CACHE, ENV_DATA_DIR, env_raw

if TYPE_CHECKING:
    import tarfile
    import zipfile
    from collections.abc import Callable, Iterable

__all__ = [
    "_TAR_HEADER_LEN",
    "_tar_disguised",
    "_tar_header_ok",
    "atomic_json",
    "atomic_write",
    "bounded_zip_read",
    "cache_root",
    "copytree_asset_links",
    "data_root",
    "safe_extract",
    "safe_is_dir",
    "safe_is_file",
    "safe_rel",
    "safe_resolve",
    "set_data_dir",
    "sha256_file",
]


# ---------------------------------------------------------------- 路径防御
def safe_resolve(path: Path) -> Path | None:
    r"""``Path.resolve()`` 防御层：symlink loop/NUL/ENAMETOOLONG → ``None``。"""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _safe_pred(path: Path, op: Callable[[Path], bool]) -> bool:
    """``Path`` 谓词防御层单源：NUL ``ValueError`` + 非豁免 ``OSError`` → False。"""
    try:
        return op(path)
    except (OSError, ValueError):
        return False


def safe_is_file(path: Path) -> bool:
    """``Path.is_file()`` 防御层：NUL ``ValueError`` / ``OSError`` → False。"""
    return _safe_pred(path, Path.is_file)


def safe_is_dir(path: Path) -> bool:
    """``Path.is_dir()`` 防御层：NUL ``ValueError`` / ``OSError`` → False。"""
    return _safe_pred(path, Path.is_dir)


_DRIVE_PREFIX_RX: Final = re.compile(r"^[A-Za-z]:")


def safe_rel(name: str) -> PurePosixPath | None:
    """``name`` → ``PurePosixPath``; 空名/绝对路径/反斜杠/盘符/``..`` 段/NUL → ``None``。"""
    if not name or "\x00" in name or "\\" in name or _DRIVE_PREFIX_RX.match(name):
        return None
    rel = PurePosixPath(name)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    return rel


# ---------------------------------------------------------------- 数据与缓存根
def data_root() -> Path:
    """数据根：``TEXLATE_DATA_DIR`` > ``~/.texlate``——只定位不 mkdir。"""
    raw = env_raw(ENV_DATA_DIR)
    return Path(raw).expanduser() if raw else Path.home() / ".texlate"


def set_data_dir(path: Path) -> None:
    """``--data-dir`` → ``TEXLATE_DATA_DIR`` env 写（``data_root`` 读侧的写半）。"""
    os.environ[ENV_DATA_DIR] = str(path.expanduser())


def cache_root() -> Path:
    """统一缓存根：``$TEXLATE_CACHE`` > ``data_root() / "cache"``——只定位不 mkdir。"""
    raw = env_raw(ENV_CACHE)
    return Path(raw).expanduser() if raw else data_root() / "cache"


# ---------------------------------------------------------------- 文件摘要与不可变资源硬链
#: 严格不可变二进制/插图/字体扩展名白名单——绝不可纳入 .tex/.sty/.cls/.bib/.bst/.aux/.bbl/.def/.cfg
#: 或未知扩展名，防止后续原地 write_text() 污染 src-cache/ 或 base/。
_HARDLINK_ASSET_EXTS: Final[frozenset[str]] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".pdf",
        ".eps",
        ".ps",
        ".epsf",
        ".epsi",
        ".svg",
        ".tif",
        ".tiff",
        ".bmp",
        ".gif",
        ".webp",
        ".ttf",
        ".otf",
        ".pfb",
        ".woff",
        ".woff2",
    }
)


def sha256_file(path: Path) -> str:
    """流式计算文件 SHA-256 十六进制摘要（C 层 ``hashlib.file_digest``，避免整文件读入内存）。"""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def copytree_asset_links(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    *,
    symlinks: bool = False,
    ignore: Callable[[Any, list[str]], Iterable[str]] | None = None,
    dirs_exist_ok: bool = False,
) -> Path:
    """复制目录树：仅对 ``_HARDLINK_ASSET_EXTS`` 不可变资源尝试硬链，其余文件一律 ``shutil.copy2``。

    ``os.link`` 遇到跨文件系统（``EXDEV``）、硬链数上限（``EMLINK``）或权限受限（``EPERM``）等
    ``OSError`` 时无感回退至 ``shutil.copy2``。
    """

    def _copy_or_link(src_item: str, dst_item: str) -> str:
        src_p = Path(src_item)
        dst_p = Path(dst_item)
        if not src_p.is_symlink() and src_p.suffix.lower() in _HARDLINK_ASSET_EXTS:
            if dirs_exist_ok and dst_p.exists(follow_symlinks=False):
                with contextlib.suppress(OSError):
                    if src_p.samefile(dst_p):
                        return dst_item
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{dst_p.name}.", suffix=".linktmp", dir=dst_p.parent
                )
                os.close(fd)
                tmp_link = Path(tmp_name)
                try:
                    tmp_link.unlink()
                    try:
                        os.link(src_p, tmp_link)
                    except OSError:
                        shutil.copy2(src_p, tmp_link)
                    tmp_link.replace(dst_p)
                except BaseException:
                    tmp_link.unlink(missing_ok=True)
                    raise
                return dst_item
            try:
                os.link(src_p, dst_p)
            except OSError:
                return os.fspath(shutil.copy2(src_p, dst_p))
            else:
                return dst_item
        return os.fspath(shutil.copy2(src_p, dst_p))

    return Path(
        shutil.copytree(
            src,
            dst,
            symlinks=symlinks,
            ignore=ignore,
            copy_function=_copy_or_link,
            dirs_exist_ok=dirs_exist_ok,
        )
    )


# ---------------------------------------------------------------- 原子落盘
#: ``_replace_retry`` 尝试上限——读者持柄是微秒/毫秒级瞬态，~0.3s 预算足够。
_REPLACE_ATTEMPTS: Final = 60


def _replace_retry(src: Path, dst: Path) -> None:
    """``os.replace`` + win32 并发读柄抖动退避重试。"""
    for _ in range(_REPLACE_ATTEMPTS - 1):
        try:
            src.replace(dst)
        except PermissionError:
            time.sleep(0.005)
        else:
            return
    src.replace(dst)


def atomic_write(path: Path, data: bytes | str, *, mode: int | None = 0o600) -> None:
    """tmp+replace 原子落盘：mkstemp 随机后缀 tmp 名防同路径并发撞名，异常时清理临时文件避免残留。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        if isinstance(data, str):
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        if mode is not None:
            Path(tmp_name).chmod(mode)
        _replace_retry(Path(tmp_name), path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def atomic_json(path: Path, obj: object, *, compact: bool = False) -> None:
    """tmp+rename+0600 原子 JSON 落盘。tmp 名带随机后缀防同路径并发撞名；compact=True 省略缩进。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if compact:
                json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
            else:
                json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
        Path(tmp_name).chmod(0o600)
        _replace_retry(Path(tmp_name), path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- 归档安全原语
def bounded_zip_read(
    zf: zipfile.ZipFile,
    member: zipfile.ZipInfo | str,
    max_bytes: int,
) -> bytes:
    """有界读取 zip 成员：按 ``max_bytes + 1`` 截断防声明 size 谎报炸弹。

    实际解压字节数超过 ``max_bytes`` 抛 ``ValueError``；底层 zip/zlib/IO
    异常原样上抛供调用方按域映射。
    """
    info = zf.getinfo(member) if isinstance(member, str) else member
    if info.file_size > max_bytes:
        msg = (
            f"zip member {info.filename!r} declared size exceeds cap: "
            f"{info.file_size}B > {max_bytes}B"
        )
        raise ValueError(msg)
    with zf.open(info) as fp:
        blob = fp.read(max_bytes + 1)
    if len(blob) > max_bytes:
        msg = f"zip member {info.filename!r} inflated size exceeds cap: >{max_bytes}B"
        raise ValueError(msg)
    return blob


def _safe_tar_rel(raw_name: str) -> PurePosixPath | None:
    """校验 tar 成员相对路径：剥前导 ``./`` 后委托 ``safe_rel``。"""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        return None
    cleaned = raw_name
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned in (".", "/"):
        return None
    return safe_rel(cleaned)


def _extract_tar_member(  # noqa: PLR0913 -- 单成员安全解包参数面
    tf: tarfile.TarFile,
    m: tarfile.TarInfo,
    dest_root: Path,
    *,
    total: int,
    max_member_bytes: int,
    max_total_bytes: int,
) -> tuple[str, int] | None:
    """校验并解包单个 tar 常规文件成员，返回 ``(rel_posix, bytes_written)``。"""
    if not m.isfile():
        return None
    rel = _safe_tar_rel(m.name)
    if rel is None:
        msg = f"unsafe tar member name: {m.name!r}"
        raise ValueError(msg)
    if m.size > max_member_bytes:
        msg = f"tar member too large: {m.name!r} ({m.size}B > {max_member_bytes}B)"
        raise ValueError(msg)
    if total + m.size > max_total_bytes:
        msg = f"tar extract total exceeds {max_total_bytes}B"
        raise ValueError(msg)
    src = tf.extractfile(m)
    if src is None:
        return None
    data = src.read(max_member_bytes + 1)
    if len(data) > max_member_bytes:
        msg = f"tar member stream exceeds cap: {m.name!r}"
        raise ValueError(msg)
    if total + len(data) > max_total_bytes:
        msg = f"tar extract total exceeds {max_total_bytes}B"
        raise ValueError(msg)
    target = (dest_root / rel).resolve()
    if not target.is_relative_to(dest_root):
        msg = f"tar member escapes destination: {m.name!r}"
        raise ValueError(msg)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return rel.as_posix(), len(data)


def safe_extract(
    tf: tarfile.TarFile,
    dest: Path,
    *,
    max_members: int = 20_000,
    max_member_bytes: int = 64 * 1024 * 1024,
    max_total_bytes: int = 512 * 1024 * 1024,
) -> list[str]:
    """安全解压 tar 常规文件成员到 ``dest``，违背路径/上限约束整包回滚并抛 ``ValueError``。

    拒绝穿越路径/绝对路径/反斜杠/盘符/NUL、超限成员数与字节上限，忽略非常规文件
    （目录/符号链/硬链/设备节点不落盘）。
    """
    members = tf.getmembers()
    if len(members) > max_members:
        msg = f"tar archive exceeds max_members ({len(members)} > {max_members})"
        raise ValueError(msg)
    dest_root = dest.resolve()
    landed: list[str] = []
    total = 0
    try:
        for m in members:
            res = _extract_tar_member(
                tf,
                m,
                dest_root,
                total=total,
                max_member_bytes=max_member_bytes,
                max_total_bytes=max_total_bytes,
            )
            if res is not None:
                rel_str, nbytes = res
                total += nbytes
                landed.append(rel_str)
    except BaseException:
        for rel_str in landed:
            with contextlib.suppress(OSError):
                (dest_root / rel_str).unlink()
        raise
    return landed


# ---------------------------------------------------------------- tar 伪装闸
_TAR_SNIFF_WINDOW: Final = 65536
_TAR_MAGIC_OFF: Final = 257
_TAR_MAGIC: Final = b"ustar"
_TAR_MAGIC_LEN: Final = 8
_TAR_MAGIC_FIELDS: Final = frozenset({b"ustar\x0000", b"ustar  \x00"})
_TAR_CHKSUM_OFF: Final = 148
_TAR_CHKSUM_LEN: Final = 8
_TAR_HEADER_LEN: Final = 512


def _tar_header_ok(head: bytes, start: int) -> bool:
    """Tar 头校验：name 首字节非 NUL + 魔数 + 版本域全宽 + 512B 校验和。"""
    if head[start] == 0:
        return False
    magic = head[start + _TAR_MAGIC_OFF : start + _TAR_MAGIC_OFF + _TAR_MAGIC_LEN]
    if magic not in _TAR_MAGIC_FIELDS:
        return False
    blk = head[start : start + _TAR_HEADER_LEN]
    if len(blk) < _TAR_HEADER_LEN:
        return False
    field = blk[_TAR_CHKSUM_OFF : _TAR_CHKSUM_OFF + _TAR_CHKSUM_LEN]
    digits = field.split(b"\x00")[0].strip()
    if not digits or any(c not in b"01234567" for c in digits):
        return False
    return int(digits, 8) == (
        sum(blk[:_TAR_CHKSUM_OFF])
        + _TAR_CHKSUM_LEN * 0x20
        + sum(blk[_TAR_CHKSUM_OFF + _TAR_CHKSUM_LEN :])
    )


def _tar_disguised(blob: bytes) -> bool:
    """Tar 伪装件判定：探测窗内 ``ustar`` 回推 ``_TAR_MAGIC_OFF`` 双校验。"""
    head = blob[: _TAR_SNIFF_WINDOW + _TAR_HEADER_LEN]
    pos = head.find(_TAR_MAGIC)
    while pos != -1:
        start = pos - _TAR_MAGIC_OFF
        if start >= 0 and _tar_header_ok(head, start):
            return True
        pos = head.find(_TAR_MAGIC, pos + 1)
    return False
