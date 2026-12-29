r"""L0 编译沙箱与子进程 runner（合并原 ``compile/sandbox.py`` + ``compile/proc.py``）。

- 工具发现 ``find_tool``（``shutil.which`` + macOS 常见 TeX/brew 落点，零向上依赖）；
- env **白名单**（``_ENV_PASS_EXACT`` + ``_ENV_KEEP_PREFIXES`` 含 ``HJFY_``/``TEXFORMATS`` + ``_ENV_FORCED``）；
- macOS ``sandbox-exec`` + Linux ``bwrap``（支持 ``extra_read`` 只读挂入、``extra_rw`` 读写挂入、``cache_root()``）；
- 子进程执行件 ``run_process``（进程组隔离/单调钟排干环/超时 killpg/POSIX rlimits/``_RunawaySentry`` 活哨）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.core.config import (
    _ENV_KEEP_PREFIXES,
    ENV_NO_BWRAP,
    env_flag,
    filtered_env,
)
from texlate.core.fs import cache_root
from texlate.core.texlog import (
    _RUNAWAY_PAGE_MAX,
    _RUNAWAY_PAGE_RX,
    _RUNAWAY_VBOX_DENSITY,
    _RUNAWAY_VBOX_MIN,
    _RUNAWAY_VBOX_RX,
)

if sys.platform != "win32":
    import resource
else:
    resource = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

__all__ = [
    "_BWRAP_ENV_RO",
    "_BWRAP_ENV_RW",
    "_BWRAP_SYS_RO",
    "_ENV_FORCED",
    "_ENV_PASS_EXACT",
    "_ENV_PASS_PREFIX",
    "_RLIMIT_AS_BYTES",
    "_RLIMIT_CPU_FLOOR",
    "_RLIMIT_NOFILE",
    "_SENTRY_KEEP",
    "_RunawaySentry",
    "_apply_sandbox",
    "_bwrap_capable",
    "_bwrap_mounts",
    "_bwrap_wrap",
    "_cap_rlimit",
    "_kpathsea_dirs",
    "_rc_to_signal",
    "_texmfdist",
    "child_env",
    "find_tool",
    "isolated_bwrap_wrap",
    "prlimit_wrap",
    "run_process",
    "sandbox_wrap",
]


# ================================================================ 工具发现
def find_tool(name: str) -> str | None:
    """``shutil.which`` + macOS TeX 常见落点（``/Library/TeX/texbin``、brew 前缀）。"""
    found = shutil.which(name)
    if found:
        return found
    if sys.platform == "darwin":
        for base in ("/Library/TeX/texbin", "/opt/homebrew/bin", "/usr/local/bin"):
            p = Path(base) / name
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
    return None


# ================================================================ 子进程 runner
_RLIMIT_AS_BYTES = 4 * 1024**3
_RLIMIT_NOFILE = 1024
_RLIMIT_CPU_FLOOR = 600


def _cap_rlimit(what: int, cap: int) -> None:
    """把 *what* 软帽降到 ``cap``（已低于 cap 则不动）；hard 保持原值。"""
    try:
        soft, hard = resource.getrlimit(what)
    except (OSError, ValueError):
        return
    if soft == resource.RLIM_INFINITY or soft > cap:
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(what, (cap, hard))


def _rlimit_preexec(timeout: float) -> Callable[[], None] | None:
    """返回 Popen ``preexec_fn``：exec 前装 AS/NOFILE/CPU 软帽；非 POSIX → None。"""
    if resource is None:
        return None
    caps = {resource.RLIMIT_CPU: max(2 * int(timeout), _RLIMIT_CPU_FLOOR)}
    if hasattr(resource, "RLIMIT_AS"):
        caps[resource.RLIMIT_AS] = _RLIMIT_AS_BYTES
    if hasattr(resource, "RLIMIT_NOFILE"):
        caps[resource.RLIMIT_NOFILE] = _RLIMIT_NOFILE

    def _install() -> None:
        for what, cap in caps.items():
            _cap_rlimit(what, cap)

    return _install


_CANCEL_POLL_S = 0.5
_READ_CHUNK = 65536
_SENTRY_TAIL_CAP: Final = 65536
_SENTRY_KEEP: Final = 4096
_PAGE_MARK_RX: Final = re.compile(_RUNAWAY_PAGE_RX.pattern.encode())


class _RunawaySentry:
    r"""``\output`` 暴走活哨：drain 流片喂入、行界扫描，双分支越阈即报。"""

    def __init__(self) -> None:
        self._vbox_rx = re.compile(_RUNAWAY_VBOX_RX.pattern.encode())
        self._page_rx = _PAGE_MARK_RX
        self._vbox_min = _RUNAWAY_VBOX_MIN
        self._vbox_density = _RUNAWAY_VBOX_DENSITY
        self._page_max = _RUNAWAY_PAGE_MAX
        self._vbox_hits = 0
        self._page_marks = 0
        self._page_env = 0
        self._page_last = -1
        self._tail = b""
        self.tripped = False
        self.reason: str | None = None

    def feed(self, data: bytes) -> bool:
        """喂一片 stdout；vbox 密度/``[N]`` 页洪任一越阈返 True。"""
        if self.tripped:
            return True
        buf = self._tail + data
        cut = buf.rfind(b"\n")
        if cut >= 0:
            seg, tail = buf[:cut], buf[cut + 1 :]
        else:
            seg, tail = b"", buf
        if len(tail) > _SENTRY_TAIL_CAP:
            seg += tail[:-_SENTRY_KEEP]
            tail = tail[-_SENTRY_KEEP:]
        self._tail = tail
        if seg:
            self._scan(seg)
        return self.tripped

    def _scan(self, seg: bytes) -> None:
        self._vbox_hits += len(self._vbox_rx.findall(seg))
        for m in self._page_rx.finditer(seg):
            self._page_marks += 1
            n = int(m.group(0)[1:-1])
            if n >= self._page_last:
                self._page_env += 1
                self._page_last = n
                if self._page_env >= self._page_max:
                    break
        if self._page_env >= self._page_max:
            self.tripped = True
            self.reason = "page_flood"
        elif (
            self._vbox_hits >= self._vbox_min
            and self._vbox_hits > self._vbox_density * self._page_marks
        ):
            self.tripped = True
            self.reason = "vbox_flood"


def _drain_nonblocking(fd: int, chunks: list[bytes]) -> None:
    """子进程死透后非阻塞排干管道余量——孙进程握写端也不会再阻塞。"""
    try:
        os.set_blocking(fd, False)
    except OSError:
        return
    while True:
        try:
            data = os.read(fd, _READ_CHUNK)
        except (BlockingIOError, OSError):
            return
        if not data:
            return
        chunks.append(data)


def _pump_once(
    sel: selectors.BaseSelector, fd: int, wait_s: float
) -> tuple[bytes, bool]:
    """一轮 select+read：返回 ``(本轮数据，是否 EOF)``；EOF 顺手 unregister。"""
    buf = bytearray()
    eof = False
    for _key, _mask in sel.select(wait_s):
        try:
            data = os.read(fd, _READ_CHUNK)
        except OSError:
            data = b""
        if data:
            buf += data
        else:
            eof = True
            with contextlib.suppress(KeyError, ValueError, OSError):
                sel.unregister(fd)
    return bytes(buf), eof


def _drain_bounded(  # noqa: PLR0913, PLR0917 -- 排干环参数面集中声明
    proc: subprocess.Popen[bytes],
    cmd: list[str],
    timeout: float,
    out_cap: int,
    should_cancel: Callable[[], bool] | None = None,
    sentry: _RunawaySentry | None = None,
) -> bytes:
    """POSIX 主流排干环：单调钟 deadline + 子进程死透即收——替 ``communicate``。"""
    deadline = time.monotonic() + timeout
    if proc.stdout is None:
        return b""
    fd = proc.stdout.fileno()
    sel = selectors.DefaultSelector()
    chunks: list[bytes] = []
    total = 0
    headroom = max(4 * out_cap, _READ_CHUNK)
    eof = False
    try:
        sel.register(fd, selectors.EVENT_READ)
        while True:
            if should_cancel is not None and should_cancel():
                raise asyncio.CancelledError
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(cmd, timeout, output=b"".join(chunks))
            if eof:
                time.sleep(min(_CANCEL_POLL_S, left))
            else:
                data, eof = _pump_once(sel, fd, min(_CANCEL_POLL_S, left))
                if data:
                    chunks.append(data)
                    total += len(data)
                    if sentry is not None and sentry.feed(data):
                        raise subprocess.TimeoutExpired(
                            cmd, timeout, output=b"".join(chunks)
                        )
                    if total > headroom:
                        tail = b"".join(chunks)[-2 * out_cap :]
                        chunks = [tail]
                        total = len(tail)
            if proc.poll() is not None:
                break
    finally:
        sel.close()
    _drain_nonblocking(fd, chunks)
    return b"".join(chunks)


def _communicate_cancellable(
    proc: subprocess.Popen[bytes],
    cmd: list[str],
    timeout: float,
    should_cancel: Callable[[], bool] | None,
) -> bytes | None:
    """win32 降级分支：``_CANCEL_POLL_S`` 分片 communicate——单调钟 deadline。"""
    deadline = time.monotonic() + timeout
    while True:
        if should_cancel is not None and should_cancel():
            raise asyncio.CancelledError
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(cmd, timeout)
        try:
            out, _ = proc.communicate(timeout=min(_CANCEL_POLL_S, left))
        except subprocess.TimeoutExpired:
            continue
        return out


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """SIGKILL 整进程组；组杀失败退化为单进程 kill。"""
    try:
        if sys.platform != "win32":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()


def run_process(  # noqa: PLR0913 -- 子进程参数面集中声明
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    out_cap: int = 8 * 1024 * 1024,
    merge_stderr: bool = True,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[int | None, str, float, bool | str]:
    """同步跑子进程：进程组隔离 + 超时 killpg + 输出封顶 + POSIX rlimits。"""
    t0 = time.time()
    try:
        proc = subprocess.Popen(  # noqa: S603
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
            start_new_session=(sys.platform != "win32"),
            preexec_fn=_rlimit_preexec(timeout),  # noqa: PLW1509
        )
    except OSError as e:
        return None, f"exec failed: {e}", time.time() - t0, False
    timed_out: bool | str = False
    use_drain = sys.platform != "win32" and getattr(proc, "stdout", None) is not None
    sentry = _RunawaySentry() if use_drain else None
    try:
        if use_drain:
            out = _drain_bounded(proc, cmd, timeout, out_cap, should_cancel, sentry)
        elif should_cancel is None:
            out, _ = proc.communicate(timeout=timeout)
        else:
            out = _communicate_cancellable(proc, cmd, timeout, should_cancel)
    except subprocess.TimeoutExpired as e1:
        timed_out = sentry.reason if sentry is not None and sentry.reason else True
        prior = e1.output
        out = b"".join(prior) if isinstance(prior, list) else (prior or b"")
        _kill_tree(proc)
        try:
            if use_drain:
                out += _drain_bounded(proc, cmd, 30, out_cap)
            else:
                rest, _ = proc.communicate(timeout=30)
                out += rest or b""
        except subprocess.TimeoutExpired as e2:
            partial = e2.output
            out += b"".join(partial) if isinstance(partial, list) else (partial or b"")
    except BaseException:
        _kill_tree(proc)
        proc.wait()
        raise
    if out is None:
        out = b""
    return (
        proc.returncode,
        out[-out_cap:].decode("utf-8", errors="replace"),
        time.time() - t0,
        timed_out,
    )


# ================================================================ OS 沙箱策略面
_ENV_PASS_EXACT = {
    "HOME",
    "PATH",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "USER",
    "LOGNAME",
    "SOURCE_DATE_EPOCH",
}

#: 透传父进程的 env 前缀（单源 ``core.config._ENV_KEEP_PREFIXES``，含 ``HJFY_`` / ``TEXFORMATS``）。
_ENV_PASS_PREFIX: Final[tuple[str, ...]] = _ENV_KEEP_PREFIXES

_ENV_FORCED = {
    "openin_any": "p",
    "openout_any": "p",
    "shell_escape": "f",
    "max_print_line": "10000",
}


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """编译子进程环境：白名单透传（含 ``HJFY_*``）+ 安全阀覆盖 + 调用方增量。"""
    env = filtered_env(_ENV_PASS_EXACT, _ENV_PASS_PREFIX, _ENV_FORCED)
    if extra:
        env.update({k: v for k, v in extra.items() if k not in _ENV_FORCED})
    return env


def sandbox_wrap(  # noqa: PLR0913 -- 沙箱决策参数面
    cmd: list[str],
    *,
    root: Path,
    out: Path,
    extra_read: Sequence[Path | str] | None = None,
    extra_rw: Iterable[Path | str] = (),
    allow_net: bool = True,
) -> list[str]:
    """沙箱包裹命令（sandbox-exec，仅 macOS）；非 darwin / 无 sandbox-exec 原样返回。"""
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists():
        return cmd
    root = Path(root).resolve()
    out = Path(out).resolve()
    home = Path.home()
    read = [
        str(root),
        str(out),
        str(home / "Library/texmf"),
        str(home / "Library/texlive"),
        str(home / "texmf"),
        str(home / "Library/Fonts"),
        "/Library/Fonts",
        "/Library/TeX",
        "/System/Library/Fonts",
        "/usr/local",
        "/opt/homebrew",
        "/etc",
        "/private/etc",
        os.path.realpath(tempfile.gettempdir()),
        tempfile.gettempdir(),
        "/dev",
        *(str(Path(p).resolve()) for p in extra_rw),
        *(str(Path(p).resolve()) for p in (extra_read or ())),
    ]
    write = [
        str(root),
        str(out),
        str(home / "Library/texmf"),
        str(home / "Library/texlive"),
        os.path.realpath(tempfile.gettempdir()),
        tempfile.gettempdir(),
        "/dev",
        *(str(Path(p).resolve()) for p in extra_rw),
    ]

    def _paths(paths: list[str]) -> str:
        return " ".join(
            "(literal "
            + json.dumps(p, ensure_ascii=False)
            + ")"
            + "(subpath "
            + json.dumps(p, ensure_ascii=False)
            + ")"
            for p in paths
        )

    profile = (
        "(version 1)\n(allow default)\n(deny file-read* (subpath "
        + json.dumps(str(home), ensure_ascii=False)
        + "))\n(deny file-write*)\n"
        + ("(deny network*)\n" if not allow_net else "")
        + "(allow file-read-metadata (subpath "
        + json.dumps(str(home), ensure_ascii=False)
        + "))\n"
    )
    profile += "(allow file-read* " + _paths(read) + ")\n"
    profile += "(allow file-write* " + _paths(write) + ")\n"
    return ["/usr/bin/sandbox-exec", "-p", profile, *cmd]


# ================================================================ Linux bwrap
_BWRAP_SYS_RO: Final = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/opt",
    "/etc",
    "/var/cache/fontconfig",
)

_BWRAP_ENV_RW: Final = {
    "TEXMFHOME",
    "TEXMFVAR",
    "TEXMFCONFIG",
    "TEXMFSYSVAR",
    "TEXMFSYSCONFIG",
    "TMPDIR",
    "TEMP",
    "TMP",
}
_BWRAP_TMP_KEYS: Final = {"TMPDIR", "TEMP", "TMP"}
_BWRAP_ENV_RO: Final = {
    "TEXINPUTS",
    "TEXFORMATS",
    "BIBINPUTS",
    "BSTINPUTS",
    "TFMFONTS",
    "VFFONTS",
    "T1FONTS",
    "TTFONTS",
    "OPENTYPEFONTS",
    "TEXFONTMAPS",
    "ENCFONTS",
    "XDVIFONTS",
    "HJFY_CJK_FONT",
    "HJFY_CJK_BOLD_FONT",
    "HJFY_CJK_SERIF",
    "HJFY_CJK_SERIF_BOLD",
    "HJFY_CJK_SANS",
    "HJFY_CJK_SANS_BOLD",
    "HJFY_CJK_MONO",
    "HJFY_CJK_ITALIC",
}
_BWRAP_KPSE_RW: Final = ("TEXMFHOME", "TEXMFVAR", "TEXMFCONFIG")
_BWRAP_KPSE_RO: Final = (
    "TEXMFSYSVAR",
    "TEXMFSYSCONFIG",
    "TEXMFLOCAL",
    "TEXMFDIST",
    "TEXMFMAIN",
    "TEXMFINIT",
)
_KPATHSEA_ELEM_RX: Final = re.compile(r"[\s,{}" + re.escape(os.pathsep) + r"]+")
_SANDBOX_TMP: Final = "/tmp"  # noqa: S108


@lru_cache(maxsize=1)
def _texmfdist() -> str | None:
    """解 ``TEXMFDIST``（fontconfig conf 的 opentype 树锚点；无 → None）。"""
    try:
        proc = subprocess.run(
            ["kpsewhich", "-var-value", "TEXMFDIST"],  # noqa: S607
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    return out or None


def _kpathsea_list(value: str) -> list[str]:
    """拆 kpathsea 路径列表（系统路径分隔符/``,``/``{}`` 分隔，剥 ``!`` 与 ``//`` 尾）。"""
    out = []
    for elem in _KPATHSEA_ELEM_RX.split(value):
        p = elem.lstrip("!").removesuffix("//")
        if p and Path(p).is_absolute():
            out.append(p)
    return out


def _kpse_var(tool: str, var: str) -> str:
    """``kpsewhich -var-value <var>`` 单变量查询；任何失败返空串。"""
    try:
        rc, out, _, to = run_process(
            [tool, "-var-value", var], cwd=Path.cwd(), env=child_env(), timeout=15
        )
    except OSError:
        return ""
    return out if rc == 0 and not to else ""


@lru_cache(maxsize=1)
def _kpathsea_dirs() -> tuple[list[str], list[str]]:
    """问 kpathsea 各 texmf 树落点 → ``(rw, ro)``（进程内一次性探测）。"""
    tool = find_tool("kpsewhich")
    if tool is None:
        return [], []
    rw: list[str] = []
    ro: list[str] = []
    for var in _BWRAP_KPSE_RW:
        rw += _kpathsea_list(_kpse_var(tool, var))
    for var in _BWRAP_KPSE_RO:
        for p in _kpathsea_list(_kpse_var(tool, var)):
            (rw if os.access(p, os.W_OK) else ro).append(p)
    return rw, ro


def _bwrap_env_paths(env: dict[str, str]) -> tuple[list[str], list[str]]:
    """编译子进程 env 里的路径值 → ``(rw, ro)`` 挂载名单。"""
    rw: list[str] = []
    ro: list[str] = []
    for key, val in env.items():
        if not val:
            continue
        if key in _BWRAP_ENV_RW:
            if key not in _BWRAP_TMP_KEYS:
                rw += _kpathsea_list(val)
        elif key in _BWRAP_ENV_RO:
            ro += _kpathsea_list(val)
    return rw, ro


def _bwrap_mounts(  # noqa: PLR0913 -- 挂载面组装参数即签名
    binary: str,
    *,
    root: Path,
    out: Path,
    env: dict[str, str],
    extra_rw: Iterable[Path | str] = (),
    extra_read: Sequence[Path | str] = (),
) -> tuple[list[str], list[str]]:
    """汇总 ``(rw, ro)`` 挂载面——root/out 由调用方单独硬挂，不在返回值里。"""
    home = Path.home()
    rw: list[str] = [
        *(str(p) for p in sorted(home.glob(".texlive*"))),
        str(home / "texmf"),
        str(home / ".cache" / "fontconfig"),
        str(cache_root()),
        *(str(Path(p).resolve()) for p in extra_rw),
    ]
    ro: list[str] = [
        str(home / ".fonts"),
        str(home / ".local" / "share" / "fonts"),
        *(str(Path(p).resolve()) for p in extra_read),
    ]
    env_rw, env_ro = _bwrap_env_paths(env)
    kpse_rw, kpse_ro = _kpathsea_dirs()
    rw += env_rw + kpse_rw
    ro += env_ro + kpse_ro
    covered = [*_BWRAP_SYS_RO, str(root), str(out)]
    real = Path(binary).resolve()
    if not any(real.is_relative_to(p) for p in covered):
        anchor = real.parent.parent.parent
        if anchor in (Path("/"), home, home.parent):
            anchor = real
        if anchor not in (Path("/"), home, home.parent):
            ro.append(str(anchor))
    rw_set = set(rw)
    return sorted(set(rw)), sorted({p for p in ro if p not in rw_set})


@lru_cache(maxsize=1)
def _bwrap_capable() -> bool:
    """探测 bwrap 可用性：二进制在 + userns/pid/ipc/uts/net/cap-drop 全旗标可建。"""
    if env_flag(ENV_NO_BWRAP, default=False):
        return False
    tool = find_tool("bwrap")
    if tool is None:
        return False
    try:
        rc, _, _, to = run_process(
            [
                tool,
                "--die-with-parent",
                "--unshare-pid",
                "--unshare-ipc",
                "--unshare-uts",
                "--unshare-net",
                "--cap-drop",
                "ALL",
                "--ro-bind-try",
                "/",
                "/",
                "--",
                "/bin/true",
            ],
            cwd=Path.cwd(),
            env={},
            timeout=10,
        )
    except OSError:
        return False
    return rc == 0 and not to


def _bwrap_wrap(  # noqa: PLR0913 -- 挂载面组装参数即签名
    cmd: list[str],
    *,
    root: Path,
    out: Path,
    env: dict[str, str],
    allow_net: bool,
    extra_rw: Iterable[Path | str] = (),
    extra_read: Sequence[Path | str] = (),
) -> list[str] | None:
    """Linux 用 bwrap 复刻 sandbox-exec 语义；不可用返 ``None``（调用方直通）。"""
    if not _bwrap_capable():
        return None
    root = Path(root).resolve()
    out = Path(out).resolve()
    extra_rw_res = [Path(p).resolve() for p in extra_rw]
    extra_read_res = [Path(p).resolve() for p in extra_read]
    extra_read_strs = {str(p) for p in extra_read_res}
    tool = find_tool("bwrap")
    assert tool is not None  # noqa: S101 -- _bwrap_capable() 已验证 bwrap 可用
    rw, ro = _bwrap_mounts(
        cmd[0],
        root=root,
        out=out,
        env=env,
        extra_rw=extra_rw_res,
        extra_read=extra_read_res,
    )
    argv = [
        tool,
        "--die-with-parent",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--cap-drop",
        "ALL",
    ]
    if not allow_net:
        argv.append("--unshare-net")
    argv += [
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        _SANDBOX_TMP,
        "--dir",
        str(Path.home()),
    ]
    for prefix in _BWRAP_SYS_RO:
        argv += ["--ro-bind-try", prefix, prefix]
    for p in ro:
        flag = "--ro-bind" if p in extra_read_strs else "--ro-bind-try"
        argv += [flag, p, p]
    argv += ["--bind", str(root), str(root), "--bind", str(out), str(out)]
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg and Path(xdg).is_absolute() and not Path(xdg).is_relative_to(_SANDBOX_TMP):
        argv += ["--setenv", "XDG_CACHE_HOME", xdg]
    for key in _BWRAP_TMP_KEYS:
        if env.get(key):
            argv += ["--setenv", key, _SANDBOX_TMP]
    for p in rw:
        argv += ["--bind-try", p, p]
    argv += ["--", *cmd]
    return argv


def prlimit_wrap(
    cmd: list[str],
    *,
    as_bytes: int | None = None,
    fsize_bytes: int | None = None,
) -> list[str] | None:
    """用 ``prlimit`` 包裹命令施加 AS/FSIZE 软硬上限；无限制参数时原样返回，工具缺席返回 ``None``。"""
    flags: list[str] = []
    if as_bytes is not None:
        flags.append(f"--as={as_bytes}")
    if fsize_bytes is not None:
        flags.append(f"--fsize={fsize_bytes}")
    if not flags:
        return cmd
    tool = find_tool("prlimit")
    if tool is None:
        return None
    return [tool, *flags, "--", *cmd]


def isolated_bwrap_wrap(  # noqa: PLR0913 -- 隔离挂载面参数集中声明
    cmd: list[str],
    *,
    ro_binds: Sequence[tuple[Path | str, str]] = (),
    rw_binds: Sequence[tuple[Path | str, str]] = (),
    dirs: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    chdir: str | None = None,
    as_bytes: int | None = None,
    fsize_bytes: int | None = None,
) -> list[str] | None:
    """最小权限 Linux ``bwrap`` 隔离（``--unshare-all`` + ``--clearenv`` + 可选 ``prlimit``）；不可用返回 ``None``。"""
    if sys.platform != "linux" or not _bwrap_capable():
        return None
    bwrap = find_tool("bwrap")
    if bwrap is None:
        return None
    argv = [
        bwrap,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        _SANDBOX_TMP,
    ]
    for prefix in ("/usr", "/bin", "/lib", "/lib64"):
        argv += ["--ro-bind-try", prefix, prefix]
    for dst in dirs:
        argv += ["--dir", dst]
    for src, dst in ro_binds:
        argv += ["--ro-bind", str(Path(src).resolve()), dst]
    for src, dst in rw_binds:
        argv += ["--bind", str(Path(src).resolve()), dst]
    for key, val in (env or {}).items():
        argv += ["--setenv", key, val]
    if chdir is not None:
        argv += ["--chdir", chdir]
    argv += ["--", *cmd]
    return prlimit_wrap(argv, as_bytes=as_bytes, fsize_bytes=fsize_bytes)


def _apply_sandbox(  # noqa: PLR0913 -- 沙箱决策参数面
    cmd: list[str],
    *,
    root: Path,
    out: Path,
    env: dict[str, str],
    enabled: bool,
    allow_net: bool,
    extra_rw: Iterable[Path | str] = (),
    extra_read: Sequence[Path | str] = (),
) -> tuple[list[str], str]:
    """OS 沙箱分发 → ``(argv, mode)``，mode 落 ``CompRes.sandbox_mode``。"""
    if not enabled:
        return cmd, "off"
    wrapped = sandbox_wrap(
        cmd,
        root=root,
        out=out,
        extra_read=extra_read,
        extra_rw=extra_rw,
        allow_net=allow_net,
    )
    if wrapped is not cmd:
        return wrapped, "sandbox-exec"
    if sys.platform != "linux":
        return cmd, "env"
    bw = _bwrap_wrap(
        cmd,
        root=root,
        out=out,
        env=env,
        allow_net=allow_net,
        extra_rw=extra_rw,
        extra_read=extra_read,
    )
    if bw is None:
        return cmd, "env"
    return bw, "bwrap"


_WRAP_SIG_BASE: Final = 128
_WRAP_SIG_MAX: Final = 128 + 64


def _rc_to_signal(rc: int | None, sandbox_mode: str) -> int | None:
    """``run_process`` rc → 信号号（无则 None）。"""
    if rc is None:
        return None
    if rc < 0:
        return -rc
    if _WRAP_SIG_BASE < rc <= _WRAP_SIG_MAX and sandbox_mode in {
        "bwrap",
        "sandbox-exec",
    }:
        return rc - _WRAP_SIG_BASE
    return None
