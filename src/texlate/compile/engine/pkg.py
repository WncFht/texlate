r"""TeX Live 包探测、filemap 反查与按需安装。"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.ctan import MIRROR, TlpdbIndex, fetch_package
from texlate.compile.project.filemap import (
    DENYLIST_PLATFORM_SUFFIXES,
    DENYLIST_PREFIXES,
    FILEMAP_OVERRIDES,
)
from texlate.core.config import ENV_TLMGR_CACHE, env_raw
from texlate.core.fs import safe_is_file
from texlate.core.sandbox import find_tool, run_process

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

log = logging.getLogger(__name__)

_PROBE_MEMO_MAX: Final = 4096

__all__ = [
    "filemap",
    "install_file",
    "load_search_cache",
    "probe_file",
    "rebuild_fontmaps",
    "save_search_cache",
    "tlmgr_search_cache_path",
]


def tlmgr_search_cache_path() -> Path:
    """定位 tlmgr file→pkg 搜索的跨进程落盘缓存位（fixloop 共用约定）。"""
    return Path(
        env_raw(ENV_TLMGR_CACHE)
        or str(Path.home() / ".cache" / "texlate" / "tlmgr-search-cache.json")
    )


def load_search_cache() -> dict[str, list[str]]:
    """读取 tlmgr 搜索缓存；过滤阴性空表与非法值型。"""
    try:
        raw = json.loads(tlmgr_search_cache_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if isinstance(v, list) and v and all(isinstance(e, str) for e in v)
    }


def save_search_cache(cache: dict[str, list[str]]) -> None:
    """写 tlmgr 搜索缓存（父目录自动建）。空命中不落盘——阴性不跨进程固化。"""
    p = tlmgr_search_cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({k: v for k, v in cache.items() if v}, indent=0, sort_keys=True),
        encoding="utf-8",
        newline="",
    )


def _probe_tree(fname: str, base: Path, env: dict[str, str]) -> str | None:
    tool = find_tool("kpsewhich")
    if tool is None:
        return None
    rc, out, _, to = run_process(
        [tool, fname],
        cwd=base if base.is_dir() else Path(base.anchor or os.sep),
        env=env,
        timeout=15,
    )
    if to or rc != 0 or not out.strip():
        return None
    return out.strip().splitlines()[0]


def probe_file(
    fname: str,
    *,
    cwd: Path | None,
    texmfhome: Path | None,
    probe_cache: dict[tuple[str, str, str], str | None],
    env_fn: Callable[[], dict[str, str]],
) -> str | None:
    """经本地目录与 ``kpsewhich`` 探测文件可解析路径（带进程内 memo）。"""
    if "\x00" in fname:
        return None
    base = cwd if cwd is not None else Path.cwd()
    if safe_is_file(cand := base / fname):
        return str(cand)
    key = (fname, str(texmfhome), env_raw("TEXMFHOME"))
    if key in probe_cache:
        return probe_cache[key]
    hit = _probe_tree(fname, base, env_fn())
    if len(probe_cache) >= _PROBE_MEMO_MAX:
        probe_cache.clear()
    probe_cache[key] = hit
    return hit


def _filemap_index(fname: str, repository: str | None) -> list[str] | None:
    try:
        idx = TlpdbIndex.ensure(mirror=repository or MIRROR)
    except Exception:  # noqa: BLE001 -- 索引异常时回退 tlmgr 在线查询
        return None
    return idx.query(fname)


def _filemap_tlmgr(fname: str, usertree_env: dict[str, str]) -> list[str]:
    tool = find_tool("tlmgr")
    if tool is None:
        return []
    rc, out, _, to = run_process(
        [tool, "search", "--global", "--file", "/" + fname],
        cwd=Path.cwd(),
        env=usertree_env,
        timeout=60,
    )
    pkgs: list[str] = []
    if not to and rc == 0:
        for ln in out.splitlines():
            m = re.match(r"^([\w.-]+):$", ln.strip())
            if not m:
                continue
            pkg = m.group(1)
            if "." in pkg and pkg.split(".")[-1] in DENYLIST_PLATFORM_SUFFIXES:
                continue
            if pkg.startswith(DENYLIST_PREFIXES):
                continue
            pkgs.append(pkg)
    return sorted(set(pkgs))


def filemap(
    fname: str,
    *,
    repository: str | None,
    search_cache: dict[str, list[str]],
    usertree_env_fn: Callable[[], dict[str, str]],
) -> list[str]:
    """``FILEMAP_OVERRIDES`` 优先（``None`` 屏蔽毒件）→ ``TlpdbIndex`` → ``tlmgr``。"""
    if "\x00" in fname:
        return []
    base = Path(fname.replace("\\", "/")).name
    if base in FILEMAP_OVERRIDES:
        override = FILEMAP_OVERRIDES[base]
        return [override] if override else []
    key = "/" + fname
    if key in search_cache:
        return search_cache[key]
    pkgs = _filemap_index(fname, repository)
    if pkgs is not None:
        search_cache[key] = pkgs
        return pkgs
    pkgs = _filemap_tlmgr(fname, usertree_env_fn())
    search_cache[key] = pkgs
    if pkgs:
        save_search_cache(search_cache)
    return pkgs


@contextlib.contextmanager
def _install_lock(texmfhome: Path | None) -> Iterator[None]:
    base = Path(texmfhome) if texmfhome else tlmgr_search_cache_path().parent
    try:
        base.mkdir(parents=True, exist_ok=True)
        import fcntl  # noqa: PLC0415 -- 仅 POSIX 可用
    except (OSError, ImportError):
        yield
        return
    with (base / ".texlate-install.lock").open("a+b") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@dataclass(frozen=True, slots=True)
class _InstallCtx:
    """安装与后验阶段共享的显式依赖集合（消除长参表）。"""

    repository: str | None
    usertree_env: dict[str, str]
    probe_cache: dict[tuple[str, str, str], str | None]
    probe_fn: Callable[[str], str | None]


def _fetch_into_usertree(
    ctx: _InstallCtx,
    fname: str,
    pkgs: list[str],
    dest: Path,
) -> bool:
    for pkg in pkgs:
        try:
            fetch_package(
                pkg,
                dest,
                mirror=ctx.repository or MIRROR,
                overlay="tree",
            )
        except Exception as e:  # noqa: BLE001 -- 单包拉取失败继续尝试其余候选
            log.debug("usertree fetch %s skipped: %r", pkg, e)
        ctx.probe_cache.clear()
        if ctx.probe_fn(fname) is not None:
            return True
    return False


def _relocate_doc_only(ctx: _InstallCtx, fname: str, home: Path) -> bool:
    base = Path(fname.replace("\\", "/")).name
    if not base or "\x00" in fname:
        return False
    try:
        root = home.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    doc = root / "doc"
    if not doc.is_dir():
        return False
    hits = [p for p in doc.rglob(base) if p.is_file()]
    if len(hits) != 1:
        return False
    dest = root / "tex" / "latex" / base
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(hits[0], dest)
    except OSError:
        return False
    if (root / "ls-R").is_file() and (tool := find_tool("mktexlsr")):
        run_process(
            [tool, str(root)],
            cwd=Path.cwd(),
            env=ctx.usertree_env,
            timeout=60,
        )
    ctx.probe_cache.clear()
    return ctx.probe_fn(fname) is not None


def _post_install_verify(
    ctx: _InstallCtx,
    fname: str,
    pkgs: list[str],
    home: str | None,
) -> bool:
    if ctx.probe_fn(fname) is not None:
        return True
    if not home:
        return False
    dest = Path(home)
    if _fetch_into_usertree(ctx, fname, pkgs, dest):
        return True
    return _relocate_doc_only(ctx, fname, dest)


def install_file(  # noqa: PLR0913 -- 显式传入引擎配置与回调，返回 (installed, usertree_inited)
    fname: str,
    *,
    font_related: bool,
    texmfhome: Path | None,
    repository: str | None,
    usertree_inited: bool,
    probe_cache: dict[tuple[str, str, str], str | None],
    probe_fn: Callable[[str], str | None],
    filemap_fn: Callable[[str], list[str]],
    usertree_env_fn: Callable[[], dict[str, str]],
    rebuild_fontmaps_fn: Callable[[], bool],
) -> tuple[bool, bool]:
    """``tlmgr --usermode install`` + CTAN overlay + doc-only 搬迁兜底。"""
    if probe_fn(fname):
        return True, usertree_inited
    pkgs = filemap_fn(fname)
    if not pkgs:
        return False, usertree_inited
    tool = find_tool("tlmgr")
    if tool is None:
        return False, usertree_inited
    env = usertree_env_fn()
    home = env.get("TEXMFHOME")
    inited = usertree_inited
    with _install_lock(texmfhome):
        if probe_fn(fname):
            return True, inited
        if (
            home
            and not inited
            and not (Path(home) / "tlpkg" / "texlive.tlpdb").exists()
        ):
            rc_i, _, _, to_i = run_process(
                [tool, "--usermode", "init-usertree"],
                cwd=Path.cwd(),
                env=env,
                timeout=60,
            )
            inited = rc_i == 0 and not to_i
        argv = [tool, "--usermode"]
        if repository:
            argv += ["--repository", repository]
        argv += ["install", *pkgs]
        rc, _, _, to = run_process(argv, cwd=Path.cwd(), env=env, timeout=300)
    probe_cache.clear()
    if to or rc != 0:
        return False, inited
    if font_related:
        rebuild_fontmaps_fn()
    ictx = _InstallCtx(
        repository=repository,
        usertree_env=env,
        probe_cache=probe_cache,
        probe_fn=probe_fn,
    )
    return _post_install_verify(ictx, fname, pkgs, home), inited


def rebuild_fontmaps(
    *,
    usertree_env_fn: Callable[[], dict[str, str]],
    probe_cache: dict[tuple[str, str, str], str | None],
) -> bool:
    """``updmap-user`` 重建用户级字体映射。"""
    tool = find_tool("updmap-user") or find_tool("updmap")
    if tool is None:
        return False
    args = [tool] if tool.endswith("updmap-user") else [tool, "--user"]
    rc, _, _, to = run_process(args, cwd=Path.cwd(), env=usertree_env_fn(), timeout=120)
    probe_cache.clear()
    return rc == 0 and not to
