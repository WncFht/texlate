r"""source-tier 钉版缓存（``{root}/{id}v{n}/``，staging + backup 原子换入）。"""

from __future__ import annotations

import json
import logging
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from texlate.core.fs import cache_root, safe_is_file, safe_resolve

log = logging.getLogger(__name__)


def default_cache_root() -> Path:
    """统一 source-tier 缓存根：``texlate.core.fs.cache_root() / "src"``。"""
    return cache_root() / "src"


_SAFE_GLOB_ID: re.Pattern[str] = re.compile(r"[A-Za-z0-9._/-]+")
_MAX_RESOLVED_VERSION: Final = 999_999


@dataclass(frozen=True, slots=True)
class CacheEntry:
    """一条 source-tier 缓存。"""

    arxiv_id: str
    resolved_version: int
    dir: Path
    meta: dict

    @property
    def raw_path(self) -> Path | None:
        """原始 blob 路径。"""
        rf = self.meta.get("raw_file")
        return self.dir / rf if rf else None

    @property
    def extracted_dir(self) -> Path:
        """过滤后树目录。"""
        return self.dir / "extracted"

    @property
    def etag(self) -> str:
        """落盘时的 etag（重验证凭据）。"""
        return str(self.meta.get("etag") or "")


class CacheError(Exception):
    """缓存层失败。"""


class SourceCache:
    """``{id}v{n}`` 钉版目录的存取与原子发布。"""

    def __init__(self, root: Path | str | None = None) -> None:
        """Root = source-tier 缓存根（缺省统一落 ``cache_root() / "src"``）。"""
        self.root = Path(root) if root is not None else default_cache_root()

    def entry_dir(self, arxiv_id: str, resolved_version: int) -> Path:
        """返回条目目录；越界、逃逸 ``root`` 或不可表示路径抛 ``CacheError``。"""
        if not 1 <= resolved_version <= _MAX_RESOLVED_VERSION:
            msg = f"resolved_version out of range: {resolved_version}"
            raise CacheError(msg)
        d = self.root / f"{arxiv_id}v{resolved_version}"
        resolved = safe_resolve(d)
        root_resolved = safe_resolve(self.root)
        if resolved is None or root_resolved is None:
            msg = f"arxiv_id not path-representable: {arxiv_id!r}"
            raise CacheError(msg)
        if not resolved.is_relative_to(root_resolved):
            msg = f"arxiv_id escapes cache root: {arxiv_id!r}"
            raise CacheError(msg)
        return d

    def find_versions(self, arxiv_id: str) -> list[int]:
        """返回已缓存版本号（升序）；含 glob 元字符、前导 ``/`` 或 ``..`` 时返回空集。"""
        if (
            not _SAFE_GLOB_ID.fullmatch(arxiv_id)
            or arxiv_id.startswith("/")
            or ".." in arxiv_id.split("/")
        ):
            return []
        return sorted(
            int(p.name.rsplit("v", 1)[-1])
            for p in self.root.glob(f"{arxiv_id}v*")
            if p.is_dir() and p.name.rsplit("v", 1)[-1].isdigit()
        )

    def get(self, arxiv_id: str, resolved_version: int) -> CacheEntry | None:
        """按钉版读条目；meta.json 缺失/损坏/非对象视为未命中。"""
        d = self.entry_dir(arxiv_id, resolved_version)
        meta_p = d / "meta.json"
        if not safe_is_file(meta_p):
            return None
        try:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            # 损坏条目按未命中处理（重取会覆盖），但留痕——静默重下会烧日预算。
            # ValueError 涵盖 JSONDecodeError 与非 UTF-8 的 UnicodeDecodeError。
            log.warning("cache meta unreadable, treating as miss: %s (%s)", meta_p, e)
            return None
        if not isinstance(meta, dict):
            log.warning("cache meta not an object, treating as miss: %s", meta_p)
            return None
        return CacheEntry(arxiv_id, resolved_version, d, meta)

    def get_latest(self, arxiv_id: str) -> CacheEntry | None:
        """无版本钉时取已缓存最高版本（仅离线兜底，不等价于远端最新）。"""
        versions = self.find_versions(arxiv_id)
        for v in reversed(versions):
            e = self.get(arxiv_id, v)
            if e is not None:
                return e
        return None

    def stage(self) -> Path:
        """新建 staging 目录（调用方负责填充后 commit / 失败后 cleanup）。"""
        self.root.mkdir(parents=True, exist_ok=True)
        staging = self.root / f".staging-{uuid.uuid4().hex[:12]}"
        staging.mkdir()
        return staging

    def commit(self, staging: Path, arxiv_id: str, resolved_version: int) -> CacheEntry:
        """Staging → 目标目录原子换入。meta.json 必须已写好。"""
        meta_p = staging / "meta.json"
        if not safe_is_file(meta_p):
            msg = f"staging missing meta.json: {staging}"
            raise CacheError(msg)
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            msg = f"staging meta.json not an object: {staging}"
            raise CacheError(msg)
        dest = self.entry_dir(arxiv_id, resolved_version)
        dest.parent.mkdir(parents=True, exist_ok=True)
        backup: Path | None = None
        if dest.exists():
            backup = self.root / f".old-{uuid.uuid4().hex[:12]}"
            dest.rename(backup)
        try:
            staging.rename(dest)
        except OSError:
            if backup is not None:
                backup.rename(dest)  # 回滚
            raise
        if backup is not None:
            # 备份可能是散文件，rmtree 对非目录静默失败会留残渣。
            if backup.is_dir() and not backup.is_symlink():
                shutil.rmtree(backup, ignore_errors=True)
            else:
                backup.unlink(missing_ok=True)
        return CacheEntry(arxiv_id, resolved_version, dest, meta)

    @staticmethod
    def cleanup(staging: Path) -> None:
        """清理 staging / 回滚残留目录。"""
        shutil.rmtree(staging, ignore_errors=True)
