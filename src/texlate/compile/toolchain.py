"""便携编译工具链托管分发（``hjfy-pdflatex`` 等）。"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import logging
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

import httpx

from texlate.core.archive import read_http_capped
from texlate.core.config import ENV_NO_DOWNLOAD, env_flag
from texlate.core.fs import data_root
from texlate.core.sandbox import find_tool

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

__all__ = [
    "ENV_HJFY_PDFLATEX_BIN",
    "HJFY_PDFLATEX_SPEC",
    "INSTALL_ERRORS",
    "MANAGED_TOOLS",
    "DownloadDisabledError",
    "InstallOutcome",
    "ToolSpec",
    "asset_for",
    "download_allowed",
    "ensure_hjfy_pdflatex",
    "ensure_or_upgrade_tool",
    "ensure_tool",
    "find_managed",
    "find_tool",
    "has_prebuilt_asset",
    "install_tool",
    "installed_version",
    "is_outdated_version",
    "platform_key",
    "probe_pymupdf",
    "probe_tex_packages",
    "reset_tex_packages_cache",
    "resolve_tool",
    "tools_dir",
]

ENV_HJFY_PDFLATEX_BIN: Final = "HJFY_PDFLATEX_BIN"
_DOWNLOAD_CAP: Final = 150 * 1024 * 1024
_TIMEOUT: Final = httpx.Timeout(90.0, connect=15.0)
_SEMVER_RX: Final = re.compile(r"\b(\d+\.\d+\.\d+)\b")
INSTALL_ERRORS: Final = (
    OSError,
    RuntimeError,
    tarfile.TarError,
    zipfile.BadZipFile,
    httpx.HTTPError,
)
_TOOL_LOCKS: dict[str, threading.Lock] = {}
_TOOL_LOCKS_GUARD = threading.Lock()
_TEX_PACKAGES_OK = False


class DownloadDisabledError(RuntimeError):
    """自动下载被 ``TEXLATE_NO_DOWNLOAD`` 或 ``CI`` 禁用时抛出。"""


@dataclass(frozen=True, slots=True)
class InstallOutcome:
    """``ensure_or_upgrade_tool`` 单飞安装/探测结果。"""

    path: Path
    version: str
    status: Literal["installed", "upgraded", "up_to_date", "system"]


def _tool_lock(name: str) -> threading.Lock:
    with _TOOL_LOCKS_GUARD:
        lock = _TOOL_LOCKS.get(name)
        if lock is None:
            lock = threading.Lock()
            _TOOL_LOCKS[name] = lock
        return lock


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """托管二进制规格描述（平台矩阵 + sha256 唯一信任锚）。"""

    name: str
    version: str
    assets: dict[tuple[str, str], tuple[str, str]]
    url_template: str
    env_override: str | None = None


HJFY_PDFLATEX_SPEC: Final = ToolSpec(
    name="hjfy-pdflatex",
    version="0.1.4",
    assets={
        ("Linux", "x86_64"): (
            "hjfy-pdflatex-v0.1.4-linux-x86_64.tar.gz",
            "380a6d9d807efb4b82103db8a69fae79009c95739d1cc48c28f01d82f860ad42",
        ),
        ("Linux", "arm64"): (
            "hjfy-pdflatex-v0.1.4-linux-aarch64.tar.gz",
            "dee337b571ab21a674dab626d08f27fe37db03740db0d726dcafc90eeddc0428",
        ),
        ("Darwin", "arm64"): (
            "hjfy-pdflatex-v0.1.4-macos-aarch64.tar.gz",
            "b36606d7750be4cbc38bb5afd77840bf68a354ee20af7d1115b9045145dc0d63",
        ),
        ("Darwin", "x86_64"): (
            "hjfy-pdflatex-v0.1.4-macos-x86_64.tar.gz",
            "89d00723373184d37a3c4497660dcefae9b39cc1b6371dbda833ed5efcc9ee04",
        ),
    },
    url_template=(
        "https://github.com/nwind/hjfy-pdflatex/releases/download/v{version}/{filename}"
    ),
    env_override=ENV_HJFY_PDFLATEX_BIN,
)

MANAGED_TOOLS: Final[dict[str, ToolSpec]] = {
    HJFY_PDFLATEX_SPEC.name: HJFY_PDFLATEX_SPEC,
}


def tools_dir() -> Path:
    """托管二进制目录 ``<data>/tools``（只定位不 mkdir）。"""
    return data_root() / "tools"


def download_allowed() -> bool:
    """自动下载开关：``TEXLATE_NO_DOWNLOAD`` 显式优先；``CI`` 真值默认关。"""
    if os.environ.get(ENV_NO_DOWNLOAD) is not None:
        return not env_flag(ENV_NO_DOWNLOAD, default=False)
    return not env_flag("CI", default=False)


def _norm_arch(machine: str) -> str:
    return {"amd64": "x86_64", "aarch64": "arm64"}.get(machine.lower(), machine.lower())


def has_prebuilt_asset(
    spec: ToolSpec,
    system: str | None = None,
    machine: str | None = None,
) -> bool:
    """检查当前或指定平台是否存在受支持的预置工具资产。"""
    sys_name = system or platform.system()
    arch = _norm_arch(machine or platform.machine())
    return (sys_name, arch) in spec.assets


def asset_for(
    spec: ToolSpec,
    system: str | None = None,
    machine: str | None = None,
) -> tuple[str, str, str]:
    """``ToolSpec`` + 平台 → ``(url, sha256, binary_name)``。"""
    sys_name = system or platform.system()
    arch = _norm_arch(machine or platform.machine())
    try:
        filename, digest = spec.assets[(sys_name, arch)]
    except KeyError:
        msg = f"无预置工具 {spec.name} ({sys_name}/{arch})；请手动安装并加入 PATH"
        raise RuntimeError(msg) from None
    url = spec.url_template.format(version=spec.version, filename=filename)
    binary_name = f"{spec.name}.exe" if sys_name == "Windows" else spec.name
    return url, digest, binary_name


def _fetch(
    url: str,
    client: httpx.Client,
    tool_name: str,
    *,
    progress: Callable[[int, int | None], None] | None = None,
) -> bytes:
    with client.stream("GET", url) as resp:
        resp.raise_for_status()
        raw_len = resp.headers.get("content-length", "")
        total = int(raw_len) if raw_len.isdigit() else None
        on_prog = (lambda done: progress(done, total)) if progress is not None else None
        data = read_http_capped(resp, _DOWNLOAD_CAP, on_progress=on_prog)
        if data is None:
            msg = f"{tool_name} 归档超限（>{_DOWNLOAD_CAP}B），拒绝安装"
            raise RuntimeError(msg)
        return data


def _extract_binary(archive: bytes, binary_name: str, tool_name: str) -> bytes:
    if zipfile.is_zipfile(io.BytesIO(archive)):
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            names = [
                n
                for n in zf.namelist()
                if not n.endswith("/") and Path(n).name == binary_name
            ]
            if len(names) != 1:
                msg = f"{tool_name} zip 布局异常（单文件成员数 != 1），拒绝安装"
                raise RuntimeError(msg)
            return zf.read(names[0])
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tf:
        members = [
            m
            for m in tf.getmembers()
            if m.isfile() and Path(m.name).name == binary_name
        ]
        if len(members) != 1:
            msg = f"{tool_name} tar 布局异常（单文件成员数 != 1），拒绝安装"
            raise RuntimeError(msg)
        member_file = tf.extractfile(members[0])
        if member_file is None:
            msg = f"{tool_name} tar 成员不可读，拒绝安装"
            raise RuntimeError(msg)
        return member_file.read()


def install_tool(  # noqa: PLR0913 -- 可选目标目录、平台覆写、客户端与进度回调
    spec: ToolSpec,
    dest_dir: Path | None = None,
    *,
    system: str | None = None,
    machine: str | None = None,
    client: httpx.Client | None = None,
    progress: Callable[[int, int | None], None] | None = None,
) -> Path:
    """下载 → sha256 强制校验 → 单文件提取 → ``--version`` 自检 → 原子落位。"""
    url, expected, binary_name = asset_for(spec, system=system, machine=machine)
    if not expected:
        msg = f"{spec.name} 未配置发布 sha256 校验值，拒绝未校验下载"
        raise RuntimeError(msg)
    http = client or httpx.Client(timeout=_TIMEOUT, follow_redirects=True)
    try:
        archive = _fetch(url, http, spec.name, progress=progress)
    finally:
        if client is None:
            http.close()
    if hashlib.sha256(archive).hexdigest() != expected:
        msg = f"{spec.name} sha256 校验失败——未安装任何文件"
        raise RuntimeError(msg)
    data = _extract_binary(archive, binary_name, spec.name)
    if dest_dir is None:
        root = data_root()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest = root / "tools"
    else:
        dest = dest_dir
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / binary_name
    fd, tmp_name = tempfile.mkstemp(
        dir=dest, prefix=binary_name + ".", suffix=".download"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        tmp.chmod(0o755)
        _verify_smoke(tmp, spec.name)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def find_managed(name: str) -> str | None:
    """托管目录 ``<data>/tools/<name>`` 已落位件；缺席返回 ``None``。"""
    fname = name + (".exe" if sys.platform == "win32" else "")
    p = tools_dir() / fname
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    return None


def resolve_tool(name: str) -> str | None:
    """解析顺序：spec 环境变量覆写 → 系统 PATH/落点 → 托管目录（不触网）。"""
    spec = MANAGED_TOOLS.get(name)
    if spec is not None and spec.env_override:
        override = (os.environ.get(spec.env_override) or "").strip()
        if override:
            p = Path(override)
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
    return find_tool(name) or find_managed(name)


def installed_version(binary: Path | str, spec: ToolSpec | None = None) -> str:
    """执行 ``--version`` 并仅从首行按工具名锚点提取三段版本号（避免误抓 pdfTeX/kpathsea）。"""
    try:
        r = subprocess.run(  # noqa: S603 -- 执行已解析的本地工具二进制
            [str(binary), "--version"],
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if r.returncode != 0:
        return ""
    tool_name = (
        spec.name if spec is not None else Path(binary).name.removesuffix(".exe")
    )
    pattern = re.compile(
        rf"\b{re.escape(tool_name)}[^\d\n]*v?(\d+\.\d+\.\d+)\b", re.IGNORECASE
    )
    for blob in (r.stdout, r.stderr):
        for line in blob.decode("utf-8", "replace").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            m = pattern.search(stripped)
            return m.group(1) if m else ""
    return ""


def is_outdated_version(current: str, target: str) -> bool:
    """比较三段语义化版本号；无法解析任一侧时返回 ``False``。"""
    m_cur = _SEMVER_RX.fullmatch(current.strip())
    m_tgt = _SEMVER_RX.fullmatch(target.strip())
    if not m_cur or not m_tgt:
        return False
    cur_t = tuple(int(p) for p in m_cur.group(1).split("."))
    tgt_t = tuple(int(p) for p in m_tgt.group(1).split("."))
    return cur_t < tgt_t


def _smoke(binary: Path) -> bool:
    try:
        r = subprocess.run(  # noqa: S603 -- 执行经 sha256 校验的本地二进制
            [str(binary), "--version"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _verify_smoke(binary: Path, tool_name: str) -> None:
    if not _smoke(binary):
        msg = f"{tool_name} 自检（--version）失败：不可执行"
        raise RuntimeError(msg)


def ensure_or_upgrade_tool(  # noqa: PLR0913 -- 可选目标目录、强装、升级开关、平台与进度回调
    spec: ToolSpec,
    *,
    dest_dir: Path | None = None,
    force: bool = False,
    upgrade: bool = True,
    system: str | None = None,
    machine: str | None = None,
    client: httpx.Client | None = None,
    progress: Callable[[int, int | None], None] | None = None,
) -> InstallOutcome:
    """带 per-tool 锁的单飞探测、安装或升级（锁内二次检查避免并发重复下载）。"""
    with _tool_lock(spec.name):
        was_outdated = False
        if dest_dir is not None:
            fname = spec.name + (".exe" if sys.platform == "win32" else "")
            candidate = dest_dir / fname
            if candidate.is_file() and not force:
                cur = installed_version(candidate, spec)
                if not upgrade or not is_outdated_version(cur, spec.version):
                    return InstallOutcome(candidate, cur, "up_to_date")
                was_outdated = True
        else:
            existing = resolve_tool(spec.name)
            if existing is not None and not force:
                managed = find_managed(spec.name)
                cur = installed_version(existing, spec)
                if existing != managed:
                    return InstallOutcome(Path(existing), cur, "system")
                if not upgrade or not is_outdated_version(cur, spec.version):
                    return InstallOutcome(Path(existing), cur, "up_to_date")
                was_outdated = True
        if not download_allowed():
            msg = "自动下载已关闭（TEXLATE_NO_DOWNLOAD / CI）"
            raise DownloadDisabledError(msg)
        path = install_tool(
            spec,
            dest_dir=dest_dir,
            system=system,
            machine=machine,
            client=client,
            progress=progress,
        )
        return InstallOutcome(
            path, spec.version, "upgraded" if was_outdated else "installed"
        )


def ensure_tool(
    spec: ToolSpec,
    *,
    system: str | None = None,
    machine: str | None = None,
    client: httpx.Client | None = None,
) -> str | None:
    """解析工具；仅缺席且允许下载时自动安装（已有旧版托管件离线仍直接复用）。"""
    try:
        outcome = ensure_or_upgrade_tool(
            spec, upgrade=False, system=system, machine=machine, client=client
        )
    except DownloadDisabledError:
        return None
    except INSTALL_ERRORS as e:
        log.warning("%s 自动安装失败：%s", spec.name, e)
        return None
    if outcome.status in ("installed", "upgraded"):
        log.info("%s %s 已安装至 %s", spec.name, outcome.version, outcome.path)
    return str(outcome.path)


def platform_key() -> str:
    """将当前运行平台归一为 ``linux`` / ``darwin`` / ``windows``。"""
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform == "win32":
        return "windows"
    return "linux"


def reset_tex_packages_cache() -> None:
    """清空 ``probe_tex_packages`` 的正向缓存（供测试重置）。"""
    global _TEX_PACKAGES_OK  # noqa: PLW0603 -- 进程级单向正向缓存
    _TEX_PACKAGES_OK = False


def probe_tex_packages() -> bool:
    """探测基础 TeX 宏包（``article.cls`` 与 ``amsmath.sty``）；仅缓存 ``True`` 结果。"""
    global _TEX_PACKAGES_OK  # noqa: PLW0603 -- 装完 TeX 后重检须立即生效
    if _TEX_PACKAGES_OK:
        return True
    kp = find_tool("kpsewhich")
    if kp is None:
        return False
    try:
        r = subprocess.run(  # noqa: S603 -- 执行 find_tool 解析的 kpsewhich
            [kp, "article.cls", "amsmath.sty"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    lines = [
        ln for ln in r.stdout.decode("utf-8", "replace").splitlines() if ln.strip()
    ]
    ok = r.returncode == 0 and len(lines) >= 2  # noqa: PLR2004 -- 两项必检宏包
    if ok:
        _TEX_PACKAGES_OK = True
    return ok


@lru_cache(maxsize=1)
def probe_pymupdf() -> bool:
    """进程内缓存探测可选依赖 ``pymupdf``（``fitz``）是否已安装。"""
    return importlib.util.find_spec("fitz") is not None


def ensure_hjfy_pdflatex(
    *,
    system: str | None = None,
    machine: str | None = None,
    client: httpx.Client | None = None,
) -> str | None:
    """解析或按需安装 ``hjfy-pdflatex``。"""
    return ensure_tool(
        HJFY_PDFLATEX_SPEC, system=system, machine=machine, client=client
    )
