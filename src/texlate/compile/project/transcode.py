r"""工程文件遍历、统一 UTF-8 转码与 PS/EPS 注释净化（``compile/project/transcode.py``）。

负责非源码支持文件的 UTF-8 转码、中间产物截尾清理、PS/EPS 注释净化与
``%%BoundingBox: (atend)`` 回填，以及符号链接安全的文件遍历原语。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.log.texlog import DOS_EPS_MAGIC, PS_GRAPHIC_EXTS
from texlate.compile.project.mask import TEX_SOURCE_SUFFIXES
from texlate.core.encoding import EncodingVerdict, decode_tex, decode_tex_with
from texlate.core.fs import is_tar_disguised

if TYPE_CHECKING:
    from collections.abc import Container, Iterator

__all__ = [
    "AUX_BIB_SUFFIXES",
    "BINARY_SUFFIXES",
    "INTERMEDIATE_SUFFIXES",
    "PS_GRAPHIC_SUFFIXES",
    "_record_verdict",
    "hidden_path",
    "iter_project_files",
    "read_tex_bytes",
    "read_tex_safe",
    "transcode_tree",
]

AUX_BIB_SUFFIXES: Final[frozenset[str]] = frozenset({".bib", ".bbl", ".bst"})
INTERMEDIATE_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".aux", ".out", ".toc", ".lof", ".lot", ".nav", ".snm", ".vrb", ".ent"}
)
PS_GRAPHIC_SUFFIXES: Final[frozenset[str]] = PS_GRAPHIC_EXTS
BINARY_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".tif",
        ".tiff",
        ".webp",
        ".bmp",
        ".jfif",
        ".jbig2",
        ".jb2",
        ".ico",
        ".icns",
        ".heic",
        ".avif",
        ".jp2",
        ".pdf",
        ".dvi",
        ".xdv",
        ".tfm",
        ".ofm",
        ".vf",
        ".pfb",
        ".pfa",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
        ".eot",
        ".pk",
        ".gf",
        ".gz",
        ".bz2",
        ".xz",
        ".zip",
        ".tar",
        ".7z",
        ".rar",
        ".lz4",
        ".zst",
        ".jar",
        ".class",
        ".pyc",
        ".pyo",
        ".o",
        ".so",
        ".a",
        ".dll",
        ".exe",
        ".dylib",
        ".mat",
        ".pickle",
        ".pkl",
        ".npy",
        ".npz",
        ".h5",
        ".hdf5",
        ".fits",
        ".sav",
        ".dta",
        ".parquet",
        ".feather",
        ".arrow",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".sobj",
        ".iwa",
        ".plist",
        ".wav",
        ".mp3",
        ".ogg",
        ".flac",
        ".mp4",
        ".avi",
        ".mov",
        ".mkv",
        ".webm",
        ".m4a",
        ".docx",
        ".xlsx",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
        ".iso",
        ".img",
        ".dmg",
    }
)

_PS_DATA_BEGIN_RX: Final = re.compile(
    rb"^[ \t]*%%Begin(?:Binary|Data|Document|Preview)\b"
)
_PS_DATA_END_RX: Final = re.compile(rb"^[ \t]*%%End(?:Binary|Data|Document|Preview)\b")
_BBOX_ATEND_RX: Final = re.compile(rb"^[ \t]*%%BoundingBox:[ \t]*\(atend\)[ \t\r]*$")
_BBOX_VALUE_RX: Final = re.compile(
    rb"^[ \t]*%%BoundingBox:[ \t]*"
    rb"((?:[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?[ \t]+){3}"
    rb"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)[ \t\r]*$"
)


# ================================================================ 树遍历与安全读件
def hidden_path(path: Path, root: Path) -> bool:
    """任一相对路径段以 ``.`` 开头（``.git``/``.dotfile``）→ 豁免。"""
    return any(part.startswith(".") for part in path.relative_to(root).parts)


def iter_project_files(
    root: Path,
    suffixes: Container[str] | None,
    *,
    skip_hidden: bool = True,
) -> Iterator[Path]:
    """工程内常规文件遍历（``os.walk(followlinks=False)`` 豁免符号链环）。"""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if skip_hidden:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        base = Path(dirpath)
        for name in filenames:
            path = base / name
            if path.is_symlink() or not path.is_file():
                continue
            if suffixes is not None and path.suffix.lower() not in suffixes:
                continue
            if skip_hidden and hidden_path(path, root):
                continue
            yield path


def read_tex_bytes(path: Path) -> bytes | None:
    """安全读文件原始字节；OSError 或 tar 伪装件返回 ``None``。"""
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    return None if is_tar_disguised(blob) else blob


def read_tex_safe(path: Path) -> str | None:
    """安全读并解码 TeX 文件文本；不可读或 tar 伪装件返回 ``None``。"""
    blob = read_tex_bytes(path)
    return None if blob is None else decode_tex(blob)


def _record_verdict(
    encodings: dict[str, dict[str, str | None]],
    root: Path,
    path: Path,
    verdict: EncodingVerdict,
) -> None:
    if verdict.basis != "strict-utf8" or verdict.note:
        encodings[path.relative_to(root).as_posix()] = {
            "encoding": verdict.encoding,
            "basis": verdict.basis,
            "declared": verdict.declared,
            "note": verdict.note,
        }


# ================================================================ 支持件转码与 PS 净化
def _trim_intermediate_tail(text: str) -> str | None:
    if not text or text.endswith("\n"):
        return text
    end = text.rfind("\n") + 1
    return text[:end] if end else None


def _sanitize_ps_comments(blob: bytes) -> bytes:
    if blob.startswith(DOS_EPS_MAGIC):
        return blob
    try:
        blob.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        return blob
    out: list[bytes] = []
    changed = False
    depth = 0
    for raw_line in blob.split(b"\n"):
        line = raw_line
        if _PS_DATA_BEGIN_RX.match(line):
            depth += 1
        elif _PS_DATA_END_RX.match(line):
            depth = max(0, depth - 1)
        elif depth == 0 and line.lstrip(b" \t").startswith(b"%"):
            try:
                line.decode("utf-8")
            except UnicodeDecodeError:
                trail = b"\r" if line.endswith(b"\r") else b""
                body = line[:-1] if trail else line
                new = decode_tex(body).encode("utf-8") + trail
                changed = changed or new != line
                line = new
        out.append(line)
    return b"\n".join(out) if changed else blob


def _resolve_atend_bbox(blob: bytes) -> bytes:
    if blob.startswith(DOS_EPS_MAGIC):
        return blob
    lines = blob.split(b"\n")
    atend_idx: int | None = None
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped:
            continue
        if stripped.startswith(b"%%EndComments") or not stripped.startswith(b"%"):
            break
        if _BBOX_ATEND_RX.match(line):
            atend_idx = i
            break
    if atend_idx is None:
        return blob
    values: bytes | None = None
    for line in lines:
        if match := _BBOX_VALUE_RX.match(line):
            values = match[1]
    if values is None:
        return blob
    out = lines[:]
    trailer_ws = out[atend_idx][len(out[atend_idx].rstrip(b" \t\r")) :]
    out[atend_idx] = b"%%BoundingBox: " + values + trailer_ws
    return b"\n".join(out)


def _transcode_intermediate(
    path: Path, text: str, rel: str, ledgers: dict[str, list[str]]
) -> bool:
    kept = _trim_intermediate_tail(text)
    if kept is None:
        try:
            path.unlink()
        except OSError:
            pass
        else:
            ledgers["purged_intermediates"].append(rel)
        return True
    if kept == text:
        return False
    try:
        path.write_text(kept, encoding="utf-8", newline="")
    except OSError:
        pass
    else:
        ledgers["trimmed_intermediates"].append(rel)
    return True


def _transcode_one(
    path: Path,
    suffix: str,
    encodings: dict[str, dict[str, str | None]],
    ledgers: dict[str, list[str]],
    root: Path,
) -> None:
    try:
        original = path.read_bytes()
    except OSError:
        return
    text, verdict = decode_tex_with(original)
    if b"\x00" in original and not verdict.encoding.startswith("utf-16"):
        return
    _record_verdict(encodings, root, path, verdict)
    rel = path.relative_to(root).as_posix()
    if suffix in INTERMEDIATE_SUFFIXES and _transcode_intermediate(
        path, text, rel, ledgers
    ):
        return
    if text.encode("utf-8") != original:
        try:
            path.write_text(text, encoding="utf-8", newline="")
        except OSError:
            pass
        else:
            aux_family = suffix in AUX_BIB_SUFFIXES or suffix in INTERMEDIATE_SUFFIXES
            ledgers["transcoded_aux" if aux_family else "transcoded_data"].append(rel)


def _process_ps_file(path: Path, rel: str, ledgers: dict[str, list[str]]) -> None:
    try:
        original = path.read_bytes()
    except OSError:
        return
    if original.startswith(DOS_EPS_MAGIC):
        ledgers["dos_eps_skipped"].append(rel)
        return
    resolved = _resolve_atend_bbox(original)
    sanitized = _sanitize_ps_comments(resolved)
    if sanitized == original:
        return
    try:
        path.write_bytes(sanitized)
    except OSError:
        return
    if resolved != original:
        ledgers["resolved_atend_bbox"].append(rel)
    if sanitized != resolved:
        ledgers["sanitized_ps_comments"].append(rel)


def transcode_tree(
    root: Path,
    encodings: dict[str, dict[str, str | None]] | None = None,
) -> dict[str, list[str]]:
    """非手术面支持件统一 UTF-8 转码、中间产物截尾整形、PS 注释净化。"""
    enc = encodings if encodings is not None else {}
    ledgers: dict[str, list[str]] = {
        "transcoded_aux": [],
        "transcoded_data": [],
        "sanitized_ps_comments": [],
        "resolved_atend_bbox": [],
        "trimmed_intermediates": [],
        "purged_intermediates": [],
        "dos_eps_skipped": [],
    }
    for path in iter_project_files(root, None):
        rel = path.relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if suffix in TEX_SOURCE_SUFFIXES or suffix in BINARY_SUFFIXES:
            continue
        if suffix in PS_GRAPHIC_SUFFIXES:
            _process_ps_file(path, rel, ledgers)
            continue
        _transcode_one(path, suffix, enc, ledgers, root)
    return {k: sorted(v) for k, v in ledgers.items() if v}
