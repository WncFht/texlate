r"""TeX Live 引擎包探测与按需安装 Mixin（自 ``compile/engine/base.py`` 拆出）。"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.engine._cache import (
    load_search_cache,
    save_search_cache,
    tlmgr_search_cache_path,
)
from texlate.compile.filemap import (
    DENYLIST_PLATFORM_SUFFIXES,
    DENYLIST_PREFIXES,
    FILEMAP_OVERRIDES,
)
from texlate.core.config import env_raw
from texlate.core.fs import safe_is_file
from texlate.core.sandbox import find_tool, run_process

if TYPE_CHECKING:
    from collections.abc import Iterator

log = logging.getLogger(__name__)

_PROBE_MEMO_MAX: Final = 4096

__all__ = ["_TeXLivePkgMixin"]


class _TeXLivePkgMixin:
    """``_TeXLiveBase`` 的 kpsewhich 探测、filemap 反查与 tlmgr/CTAN 按需安装面。"""

    if TYPE_CHECKING:
        texmfhome: Path | None
        repository: str | None
        _probe_cache: dict[tuple[str, str, str], str | None]
        _search_cache: dict[str, list[str]] | None
        _usertree_inited: bool

        def _env(self, extra: dict[str, str] | None = None) -> dict[str, str]: ...
        def _usertree_env(self) -> dict[str, str]: ...

    def probe_file(self, fname: str, *, cwd: Path | None = None) -> str | None:
        """经本地目录与 ``kpsewhich`` 探测文件可解析路径（带进程内 memo）。"""
        if "\x00" in fname:
            return None
        base = cwd if cwd is not None else Path.cwd()
        if safe_is_file(cand := base / fname):
            return str(cand)
        key = (fname, str(self.texmfhome), env_raw("TEXMFHOME"))
        if key in self._probe_cache:
            return self._probe_cache[key]
        hit = self._probe_tree(fname, base)
        if len(self._probe_cache) >= _PROBE_MEMO_MAX:
            self._probe_cache.clear()
        self._probe_cache[key] = hit
        return hit

    def _probe_tree(self, fname: str, base: Path) -> str | None:
        tool = find_tool("kpsewhich")
        if tool is None:
            return None
        rc, out, _, to = run_process(
            [tool, fname],
            cwd=base if base.is_dir() else Path(base.anchor or os.sep),
            env=self._env(None),
            timeout=15,
        )
        if to or rc != 0 or not out.strip():
            return None
        return out.strip().splitlines()[0]

    def _search_cache_map(self) -> dict[str, list[str]]:
        if self._search_cache is None:
            self._search_cache = load_search_cache()
        return self._search_cache

    def _filemap_index(self, fname: str) -> list[str] | None:
        from texlate.compile.ctan import MIRROR, TlpdbIndex  # noqa: PLC0415

        try:
            idx = TlpdbIndex.ensure(mirror=self.repository or MIRROR)
        except Exception:  # noqa: BLE001
            return None
        return idx.query(fname)

    def filemap(self, fname: str) -> list[str]:
        """``FILEMAP_OVERRIDES`` 优先（``None`` 屏蔽毒件）→ ``TlpdbIndex`` → ``tlmgr``。"""
        if "\x00" in fname:
            return []
        base = Path(fname.replace("\\", "/")).name
        if base in FILEMAP_OVERRIDES:
            override = FILEMAP_OVERRIDES[base]
            return [override] if override else []
        cache = self._search_cache_map()
        key = "/" + fname
        if key in cache:
            return cache[key]
        pkgs = self._filemap_index(fname)
        if pkgs is not None:
            cache[key] = pkgs
            return pkgs
        pkgs = self._filemap_tlmgr(fname)
        cache[key] = pkgs
        if pkgs:
            save_search_cache(cache)
        return pkgs

    def _filemap_tlmgr(self, fname: str) -> list[str]:
        tool = find_tool("tlmgr")
        if tool is None:
            return []
        rc, out, _, to = run_process(
            [tool, "search", "--global", "--file", "/" + fname],
            cwd=Path.cwd(),
            env=self._usertree_env(),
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

    @contextlib.contextmanager
    def _install_lock(self) -> Iterator[None]:
        base = (
            Path(self.texmfhome) if self.texmfhome else tlmgr_search_cache_path().parent
        )
        try:
            base.mkdir(parents=True, exist_ok=True)
            import fcntl  # noqa: PLC0415
        except (OSError, ImportError):
            yield
            return
        with (base / ".texlate-install.lock").open("a+b") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def install_file(self, fname: str, *, font_related: bool = False) -> bool:
        """``tlmgr --usermode install`` + CTAN overlay + doc-only 搬迁兜底。"""
        if self.probe_file(fname):
            return True
        pkgs = self.filemap(fname)
        if not pkgs:
            return False
        tool = find_tool("tlmgr")
        if tool is None:
            return False
        env = self._usertree_env()
        home = env.get("TEXMFHOME")
        with self._install_lock():
            if self.probe_file(fname):
                return True
            if (
                home
                and not self._usertree_inited
                and not (Path(home) / "tlpkg" / "texlive.tlpdb").exists()
            ):
                rc_i, _, _, to_i = run_process(
                    [tool, "--usermode", "init-usertree"],
                    cwd=Path.cwd(),
                    env=env,
                    timeout=60,
                )
                self._usertree_inited = rc_i == 0 and not to_i
            argv = [tool, "--usermode"]
            if self.repository:
                argv += ["--repository", self.repository]
            argv += ["install", *pkgs]
            rc, _, _, to = run_process(argv, cwd=Path.cwd(), env=env, timeout=300)
        self._probe_cache.clear()
        if to or rc != 0:
            return False
        if font_related:
            self.rebuild_fontmaps()
        return self._post_install_verify(fname, pkgs, home)

    def _post_install_verify(
        self, fname: str, pkgs: list[str], home: str | None
    ) -> bool:
        if self.probe_file(fname) is not None:
            return True
        if not home:
            return False
        dest = Path(home)
        if self._fetch_into_usertree(fname, pkgs, dest):
            return True
        return self._relocate_doc_only(fname, dest)

    def _relocate_doc_only(self, fname: str, home: Path) -> bool:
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
            # 修复原 install.py 缺 env 实参 Bug
            run_process(
                [tool, str(root)],
                cwd=Path.cwd(),
                env=self._usertree_env(),
                timeout=60,
            )
        self._probe_cache.clear()
        return self.probe_file(fname) is not None

    def _fetch_into_usertree(self, fname: str, pkgs: list[str], dest: Path) -> bool:
        from texlate.compile.ctan import MIRROR, fetch_package  # noqa: PLC0415

        for pkg in pkgs:
            try:
                fetch_package(
                    pkg,
                    dest,
                    mirror=self.repository or MIRROR,
                    overlay="tree",
                )
            except Exception as e:  # noqa: BLE001
                log.debug("usertree fetch %s skipped: %r", pkg, e)
            self._probe_cache.clear()
            if self.probe_file(fname) is not None:
                return True
        return False

    def rebuild_fontmaps(self) -> bool:
        """``updmap-user`` 重建用户级字体映射。"""
        tool = find_tool("updmap-user") or find_tool("updmap")
        if tool is None:
            return False
        args = [tool] if tool.endswith("updmap-user") else [tool, "--user"]
        rc, _, _, to = run_process(
            args, cwd=Path.cwd(), env=self._usertree_env(), timeout=120
        )
        self._probe_cache.clear()
        return rc == 0 and not to
