"""tlpdb 离线索引、tlnet 拉包与 cwd 平铺遮蔽。"""

from __future__ import annotations

import contextlib
import io
import json
import lzma
import os
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from texlate.core.archive import read_http_capped
from texlate.core.fs import cache_root, safe_rel

__all__ = [
    "DEFAULT_CAPS",
    "DEFAULT_DOWNLOAD_CAP",
    "DEFAULT_INFLATED_CAP",
    "DEFAULT_MEMBERS_CAP",
    "DEFAULT_MEMBER_CAP",
    "DEFAULT_TOTAL_CAP",
    "INDEX_EXTS",
    "MIRROR",
    "OVERLAY_EXTS",
    "TLPDB_RELPATH",
    "CtanFetchError",
    "FetchCaps",
    "Fetcher",
    "TlpdbIndex",
    "default_cache_dir",
    "fetch_package",
    "fetch_tlpdb",
]

MIRROR = "https://mirror.ctan.org/systems/texlive/tlnet"
TLPDB_RELPATH = "tlpkg/texlive.tlpdb.xz"

# .tex/.rtx 仅索引不平铺，避免同名遮蔽工程源文件
INDEX_EXTS = {
    ".sty",
    ".cls",
    ".def",
    ".fd",
    ".tfm",
    ".pfb",
    ".enc",
    ".map",
    ".cfg",
    ".clo",
    ".vf",
    ".ofm",
    ".ovp",
    ".tex",
    ".rtx",
}
_RUNFILES_ONLY_EXTS = {".tex", ".rtx"}
OVERLAY_EXTS = INDEX_EXTS - {".pfb", ".tex", ".rtx"}
_TAR_PREFIXES = ("texmf-dist/", "texmf/", "tex/")
_TLPDB_FILE_SECTIONS = {"runfiles", "docfiles", "srcfiles"}

Fetcher = Callable[[str], bytes]


class CtanFetchError(Exception):
    """远端包校验失败（路径穿越、超限或流损坏）。"""


DEFAULT_DOWNLOAD_CAP: Final = 128 * 1024 * 1024
DEFAULT_INFLATED_CAP: Final = 512 * 1024 * 1024
DEFAULT_MEMBER_CAP: Final = 64 * 1024 * 1024
DEFAULT_TOTAL_CAP: Final = 512 * 1024 * 1024
DEFAULT_MEMBERS_CAP: Final = 20_000


@dataclass(frozen=True, slots=True)
class FetchCaps:
    """远端包下载、解压与落盘上限。"""

    max_download: int = DEFAULT_DOWNLOAD_CAP
    max_inflated: int = DEFAULT_INFLATED_CAP
    max_members: int = DEFAULT_MEMBERS_CAP
    max_member_bytes: int = DEFAULT_MEMBER_CAP
    max_total_bytes: int = DEFAULT_TOTAL_CAP


DEFAULT_CAPS: Final = FetchCaps()


def default_cache_dir() -> Path:
    """返回默认缓存目录（``$TEXLATE_CACHE`` 优先）。"""
    return cache_root()


def _http_get(url: str, *, cap: int = DEFAULT_DOWNLOAD_CAP) -> bytes:
    import httpx  # noqa: PLC0415 -- 避免纯索引路径导入网络栈

    with httpx.stream("GET", url, timeout=60.0, follow_redirects=True) as resp:
        resp.raise_for_status()
        data = read_http_capped(resp, cap)
        if data is None:
            msg = f"download exceeds {cap} bytes: {url}"
            raise CtanFetchError(msg)
        return data


def _fetch_capped(url: str, fetcher: Fetcher | None, cap: int) -> bytes:
    """拉取并对注入 fetcher 的返回值同样套下载上限。"""
    raw = fetcher(url) if fetcher else _http_get(url, cap=cap)
    if len(raw) > cap:
        msg = f"download exceeds {cap} bytes: {url}"
        raise CtanFetchError(msg)
    return raw


def _decompress_xz(raw: bytes, cap: int) -> bytes:
    """有上限的 xz 解压；超 cap / 截断 / 损坏 → CtanFetchError。"""
    dec = lzma.LZMADecompressor()
    try:
        out = dec.decompress(raw, max_length=cap + 1)
    except lzma.LZMAError as e:
        msg = f"corrupt xz stream: {e}"
        raise CtanFetchError(msg) from e
    if len(out) > cap:
        msg = f"xz inflated exceeds {cap} bytes"
        raise CtanFetchError(msg)
    if not dec.eof:
        msg = "truncated xz stream"
        raise CtanFetchError(msg)
    return out


def _norm_member_name(name: str) -> str | None:
    """Tar 成员名 → 包内相对 posix 路径；非法形态返回 None。"""
    rel = safe_rel(name, strip_dot_prefix=True)
    return rel.as_posix() if rel is not None else None


class TlpdbIndex:
    """file basename → [TL 包] 离线索引 (texlive.tlpdb 解析产物)。"""

    def __init__(
        self, table: dict[str, list[str]], overrides: dict[str, Any] | None = None
    ) -> None:
        """table=basename→[pkg]; overrides 手工映射 (null=已知噪声)。"""
        self.table = table
        self.overrides = overrides or {}

    @classmethod
    def from_tlpdb(cls, path: Path) -> TlpdbIndex:
        """解析 ``texlive.tlpdb`` 文本构建 basename 索引。"""
        table: dict[str, list[str]] = {}
        pkg: str | None = None
        section: str | None = None
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("name "):
                    pkg = line.split(None, 1)[1].strip()
                    section = None
                    continue
                if pkg is None:
                    continue
                if line.startswith(" "):
                    if section is None:
                        continue
                    relpath = line.strip().split(" ", 1)[0]
                    relpath = relpath.removeprefix("RELOC/")
                    base = relpath.rsplit("/", 1)[-1]
                    stem, dot, ext = base.rpartition(".")
                    if not (stem and dot):
                        continue
                    lext = f".{ext.lower()}"
                    if lext not in INDEX_EXTS or (
                        lext in _RUNFILES_ONLY_EXTS and section != "runfiles"
                    ):
                        continue
                    lst = table.setdefault(base, [])
                    if pkg not in lst:
                        lst.append(pkg)
                    continue
                if not line.strip():
                    continue
                key = line.split(None, 1)[0]
                section = key if key in _TLPDB_FILE_SECTIONS else None
        return cls(table)

    @classmethod
    def load(cls, cache_dir: Path | None = None) -> TlpdbIndex:
        """读缓存 ``filemap.json``; 不存在 → FileNotFoundError (走 ensure)。"""
        p = (cache_dir or default_cache_dir()) / "filemap.json"
        return cls(json.loads(p.read_text(encoding="utf-8")))

    def save(self, cache_dir: Path | None = None) -> Path:
        """写 ``filemap.json`` (sort_keys 稳定 + tmp→rename 原子落盘); 返回路径。"""
        d = cache_dir or default_cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / "filemap.json"
        _atomic_write_bytes(
            p,
            json.dumps(self.table, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )
        return p

    @classmethod
    def ensure(
        cls,
        cache_dir: Path | None = None,
        *,
        mirror: str = MIRROR,
        fetcher: Fetcher | None = None,
        caps: FetchCaps = DEFAULT_CAPS,
    ) -> TlpdbIndex:
        """有缓存读缓存; 否则拉 tlpdb.xz → 解析 → 存 filemap.json。"""
        try:
            return cls.load(cache_dir)
        except (OSError, json.JSONDecodeError):
            pass
        d = cache_dir or default_cache_dir()
        tlpdb_path = fetch_tlpdb(mirror, d, fetcher=fetcher, caps=caps)
        idx = cls.from_tlpdb(tlpdb_path)
        idx.save(d)
        return idx

    def query(self, basename: str) -> list[str]:
        """Basename → 候选包名; overrides 显式 null = 已知噪声 → []。"""
        if basename in self.overrides:
            v = self.overrides[basename]
            return [v] if isinstance(v, str) else []
        hits = self.table.get(basename, [])
        stem = basename.rsplit(".", 1)[0]
        # 与 stem 同名包优先
        return sorted(hits, key=lambda p: (p != stem, p))

    def suggest(self, stem: str, limit: int = 5) -> list[str]:
        """索引查不到时的 advisory 候选：包名前缀匹配。"""
        all_pkgs = {x for pkgs in self.table.values() for x in pkgs}
        return sorted(p for p in all_pkgs if p.startswith(stem))[:limit]


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    """同目录唯一临时文件原子落盘（并发写互不踩踏，失败自动清理）。"""
    fd, tmp_name = tempfile.mkstemp(
        dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        tmp.replace(dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def fetch_tlpdb(
    mirror: str,
    dest_dir: Path,
    *,
    fetcher: Fetcher | None = None,
    caps: FetchCaps = DEFAULT_CAPS,
) -> Path:
    """下载解压 ``texlive.tlpdb.xz`` 并原子落盘。"""
    raw = _fetch_capped(f"{mirror}/{TLPDB_RELPATH}", fetcher, caps.max_download)
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / "texlive.tlpdb"
    _atomic_write_bytes(out, _decompress_xz(raw, caps.max_inflated))
    return out


def _overlay_members(
    tf: tarfile.TarFile, dest: Path, *, overlay: str, caps: FetchCaps
) -> list[str]:
    # 先全量校验并暂存，拒收即零写入、绝不误删目标目录已有同名文件
    members = tf.getmembers()
    if len(members) > caps.max_members:
        msg = f"too_many_members:{len(members)}"
        raise CtanFetchError(msg)
    staged: list[tuple[str, bytes]] = []
    total = 0
    for m in members:
        if not m.isfile():
            continue
        rel = _member_relpath(m.name, overlay)
        if rel is None:
            continue
        _check_member_caps(m, total, caps)
        src = tf.extractfile(m)
        if src is None:
            continue
        data = src.read()
        total += len(data)
        staged.append((rel, data))
    landed: list[str] = []
    for rel, data in staged:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(target, data)
        landed.append(rel)
    return landed


def _member_relpath(raw_name: str, overlay: str) -> str | None:
    """成员名 → 落地相对路径；非法名抛 CtanFetchError，非目标成员返回 None。"""
    name = _norm_member_name(raw_name)
    if name is None:
        msg = f"unsafe member name: {raw_name!r}"
        raise CtanFetchError(msg)
    for pre in _TAR_PREFIXES:
        if name.startswith(pre):
            name = name[len(pre) :]
            break
    if overlay == "flat":
        if Path(name).suffix.lower() not in OVERLAY_EXTS:
            return None
        return Path(name).name  # basename 平铺
    return name or None


def _check_member_caps(m: tarfile.TarInfo, total: int, caps: FetchCaps) -> None:
    """单成员/总量上限检查；超限抛 CtanFetchError。"""
    if m.size > caps.max_member_bytes:
        msg = f"member too large: {m.name!r}:{m.size}"
        raise CtanFetchError(msg)
    if total + m.size > caps.max_total_bytes:
        msg = f"extract total exceeds {caps.max_total_bytes} bytes"
        raise CtanFetchError(msg)


def fetch_package(  # noqa: PLR0913 -- 镜像/落盘/注入依赖显式签名
    pkg: str,
    dest_dir: Path,
    *,
    mirror: str = MIRROR,
    overlay: str = "flat",
    fetcher: Fetcher | None = None,
    caps: FetchCaps = DEFAULT_CAPS,
) -> list[str]:
    """``archive/<pkg>.tar.xz`` → 解包投放; 返回落盘文件相对路径表。"""
    raw = _fetch_capped(f"{mirror}/archive/{pkg}.tar.xz", fetcher, caps.max_download)
    payload = _decompress_xz(raw, caps.max_inflated)
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as tf:
            return _overlay_members(tf, dest_dir, overlay=overlay, caps=caps)
    except tarfile.TarError as e:
        msg = f"not a tar stream: {e}"
        raise CtanFetchError(msg) from e
