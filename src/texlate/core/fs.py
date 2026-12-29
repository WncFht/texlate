r"""L0 文件系统与归档安全原语 —— 路径防御、数据/缓存根、原子落盘、有界解压与 tar 伪装闸。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final

from texlate.core.config import ENV_CACHE, ENV_DATA_DIR, env_raw

if TYPE_CHECKING:
    import zipfile
    from collections.abc import Callable, Iterable

__all__ = [
    "ZipCapError",
    "atomic_json",
    "atomic_write",
    "bounded_zip_read",
    "cache_root",
    "copytree_asset_links",
    "data_root",
    "is_tar_disguised",
    "quarantine_file",
    "safe_filename",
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
_CTRL_RX: Final = re.compile(r"[\x00-\x1f\x7f]")
_SURROGATE_RX: Final = re.compile(r"[\ud800-\udfff]")
_SAFE_FILENAME_RX: Final = re.compile(r"[^A-Za-z0-9_.+-]")


def _is_dot_run(seg: str) -> bool:
    """``..`` 段及其 Windows 归一化同族（``".. "`` / ``"..."``）。"""
    dots = seg.replace(" ", "")
    return dots.startswith("..") and not dots.strip(".")


def safe_rel(
    name: str,
    *,
    strip_dot_prefix: bool = False,
    reject_ctrl: bool = False,
    reject_surrogates: bool = False,
    reject_dot_runs: bool = False,
) -> PurePosixPath | None:
    """``name`` → ``PurePosixPath``; 空名/绝对路径/反斜杠/盘符/``..`` 段/NUL → ``None``。

    可选参数按需收紧：``strip_dot_prefix`` 剥除 ``.``/空段且空结果返回 ``None``；
    ``reject_ctrl`` 拒绝 ASCII 控制字符与 DEL；``reject_surrogates`` 拒绝代理区码点；
    ``reject_dot_runs`` 拒绝 ``..``/``...``/``".. "`` 穿越变体段。
    """
    if (
        not name
        or "\x00" in name
        or "\\" in name
        or _DRIVE_PREFIX_RX.match(name)
        or (reject_ctrl and _CTRL_RX.search(name))
        or (reject_surrogates and _SURROGATE_RX.search(name))
        or (reject_dot_runs and any(_is_dot_run(seg) for seg in name.split("/")))
    ):
        return None
    rel = PurePosixPath(name)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    if strip_dot_prefix:
        parts = [p for p in rel.parts if p not in ("", ".")]
        return PurePosixPath(*parts) if parts else None
    return rel


def safe_filename(name: str, *, strip_dirs: bool = True) -> str:
    """将文件名或标识收口为 ASCII 安全串（默认剥目录，非白名单字符替换为 ``_``）。"""
    base = PurePosixPath(name.replace("\\", "/")).name if strip_dirs else name
    return _SAFE_FILENAME_RX.sub("_", base)


def quarantine_file(path: Path) -> Path | None:
    """将损坏文件重命名隔离为 ``<stem>-invalid-<8hex><suffix>`` 并返回新路径；``OSError`` 返回 ``None``。"""
    bad = path.with_name(f"{path.stem}-invalid-{secrets.token_hex(4)}{path.suffix}")
    try:
        path.rename(bad)
    except OSError:
        return None
    return bad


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


def _link_or_copy(src_p: Path, dst_p: Path) -> str:
    """优先硬链 ``src_p`` 到 ``dst_p``，跨盘/权限等 ``OSError`` 回退 ``shutil.copy2``。"""
    try:
        os.link(src_p, dst_p)
    except OSError:
        return os.fspath(shutil.copy2(src_p, dst_p))
    return os.fspath(dst_p)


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
                    _link_or_copy(src_p, tmp_link)
                    tmp_link.replace(dst_p)
                except BaseException:
                    tmp_link.unlink(missing_ok=True)
                    raise
                return dst_item
            return _link_or_copy(src_p, dst_p)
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
    payload = (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        if compact
        else json.dumps(obj, ensure_ascii=False, indent=2)
    )
    atomic_write(path, payload + "\n", mode=0o600)


# ---------------------------------------------------------------- 归档安全原语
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
    """有界读取 zip 成员：按 ``max_bytes + 1`` 截断防声明 size 谎报炸弹。

    实际解压字节数超过 ``max_bytes`` 抛 ``ZipCapError``（``ValueError`` 子类）；
    底层 zip/zlib/IO 异常原样上抛供调用方按域映射。
    """
    info = zf.getinfo(member) if isinstance(member, str) else member
    if info.file_size > max_bytes:
        msg = (
            f"zip member {info.filename!r} declared size exceeds cap: "
            f"{info.file_size}B > {max_bytes}B"
        )
        raise ZipCapError(msg, reason="declared_size")
    with zf.open(info) as fp:
        blob = fp.read(max_bytes + 1)
    if len(blob) > max_bytes:
        msg = f"zip member {info.filename!r} inflated size exceeds cap: >{max_bytes}B"
        raise ZipCapError(msg, reason="inflated_size")
    return blob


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


def is_tar_disguised(blob: bytes) -> bool:
    """Tar 伪装件判定：探测窗内 ``ustar`` 回推 ``_TAR_MAGIC_OFF`` 双校验。"""
    head = blob[: _TAR_SNIFF_WINDOW + _TAR_HEADER_LEN]
    pos = head.find(_TAR_MAGIC)
    while pos != -1:
        start = pos - _TAR_MAGIC_OFF
        if start >= 0 and _tar_header_ok(head, start):
            return True
        pos = head.find(_TAR_MAGIC, pos + 1)
    return False
