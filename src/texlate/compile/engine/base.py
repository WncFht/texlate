r"""唯一 ``Engine`` Protocol + ``CompRes`` + ``_TeXLiveBase``（Clean-Slate ``compile/engine/base.py``）。

彻底废除旧 ``_xelatex/`` 四 Mixin、``_eng.`` monkeypatch 缝与 ``_tectonic.py``：
``HjfyPdflatexEngine`` 与 ``XelatexEngine`` 共用唯一基座 ``_TeXLiveBase``，
编译末一次性运行 ``core.texlog.parse_log_text`` 落 ``CompRes.parsed_log``。
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, Protocol, runtime_checkable

from texlate.compile.deps import compiled_dependencies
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
from texlate.core.config import ENV_TLNET, env_raw
from texlate.core.fs import safe_is_file, safe_resolve
from texlate.core.sandbox import (
    _apply_sandbox,
    _rc_to_signal,
    child_env,
    find_tool,
    run_process,
)
from texlate.core.texlog import (
    DRIVER_FATAL_RE,
    ParsedLog,
    driver_fatal_line,
    parse_log_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

log = logging.getLogger(__name__)

EngineFamily = Literal["pdftex", "xetex"]
AnchorStyle = Literal["pdfliteral", "xdvipdfmx"]

DEFAULT_TIMEOUT: Final = 240.0
MAX_PASSES: Final = 2
ADAPTIVE_PASS_CAP: Final = 4

_OUTPUT_REKEY_PREFIXES: Final = ("-output-directory", "-aux-directory", "-jobname")
_SHELL_ESCAPE_FLAGS: Final = frozenset(
    {"-shell-escape", "--shell-escape", "-enable-write18", "--enable-write18"}
)
_RERUN_HINT_RX: Final = re.compile(
    r"rerun to get|label\(s\) may have changed|there were undefined references"
    r"|table widths have changed"
    r"|(?:citation|reference)s?\b[^\n]*?undefined"
    r"|please \(re\)run\s+(?:biber|bibtex)",
    re.IGNORECASE,
)

_PROBE_MEMO_MAX: Final = 4096
_BIB_AUX_SCAN_MAX: Final = 8
_BIB_TOOL_TIMEOUT_MAX: Final = 60.0
_BBL_TAIL_RX: Final = re.compile(rb"\\end\{thebibliography\}|\\endinput")
_BBL_TAIL_BYTES: Final = 4096
_BCF_TAIL_RX: Final = re.compile(rb"</bcf:controlfile\s*>")
_BCF_TAIL_BYTES: Final = 8192
_BCF_MIN_BYTES: Final = 200
_AUX_CITE_RX: Final = re.compile(
    r"\\(?:citation|abx@aux@cite(?:\{[^}]*\})?)\{([^}]*)\}"
)
_BBL_KEY_RX: Final = re.compile(r"\\(?:bibitem(?:\[[^\]]*\])?|entry)\{([^}]*)\}")
_BIBDATA_RX: Final = re.compile(r"\\bibdata\{([^}]*)\}")
_BBL_VER_RX: Final = re.compile(rb"biblatex bbl format version\s+([\d.]+)")
_BBL_HEAD_BYTES: Final = 2048
_BLX_VER_RX: Final = re.compile(r"\\def\\blx@bblversion\{([\d.]+)\}")
_BLX_VER_MEMO: dict[str, str | None] = {}

__all__ = [
    "ADAPTIVE_PASS_CAP",
    "DEFAULT_TIMEOUT",
    "MAX_PASSES",
    "AnchorStyle",
    "CompRes",
    "Engine",
    "EngineFamily",
    "_TeXLiveBase",
    "driver_fatal_of",
]


@dataclass(slots=True)
class CompRes:
    """单次编译结果（唯一事实载体，内嵌单遍 ``ParsedLog``）。"""

    engine: str
    ok: bool = False
    workdir: Path | None = None
    pdf: Path | None = None
    pdf_bytes: int = 0
    log_path: Path | None = None
    log_text: str = ""
    parsed_log: ParsedLog | None = None
    log_truncated: bool = False
    input_truncated: bool = False
    timed_out: bool = False
    sentry_reason: str | None = None
    seconds: float = 0.0
    passes: int = 0
    rc: int | None = None
    killed_signal: int | None = None
    bib_ran: list[str] = field(default_factory=list)
    stdout_tail: str = ""
    deps: list[str] | None = None
    sandbox_mode: str = "off"
    flags_applied: list[str] = field(default_factory=list)
    flags_dropped: list[str] = field(default_factory=list)

    @property
    def has_pdf(self) -> bool:
        """是否产出非空 PDF。"""
        return self.pdf is not None and self.pdf_bytes > 0


@runtime_checkable
class Engine(Protocol):
    """全系统唯一编译引擎协议。"""

    name: str
    family: EngineFamily
    mark_style: AnchorStyle
    caps: frozenset[str]

    def detect(self) -> str | None:
        """引擎二进制路径；不可用返回 ``None``。"""
        ...

    def prepare(
        self,
        root: Path,
        main: str,
        *,
        expect_cjk: bool = True,
    ) -> dict[str, object]:
        """引擎专属编译前准备（仅作用于构建目录，绝不改只读 ``base/``）。"""
        ...

    def compile(  # noqa: PLR0913 -- 编译契约完整参数面
        self,
        wdir: Path,
        main: str,
        *,
        passes: int | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        outdir: Path | None = None,
        sandbox: bool = True,
        env_extra: dict[str, str] | None = None,
        best_effort: bool = False,
        flags: Iterable[str] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> CompRes:
        """编译 ``wdir/main``，返回内嵌单遍 ``ParsedLog`` 的 ``CompRes``。"""
        ...

    def probe_file(self, fname: str, *, cwd: Path | None = None) -> str | None:
        """探测文件在本地或 TeX Live 树中的可解析路径。"""
        ...

    def install_file(self, fname: str, *, font_related: bool = False) -> bool:
        """按文件名自动安装所属 TeX Live 包。"""
        ...

    def rebuild_fontmaps(self) -> bool:
        """重建用户级字体映射。"""
        ...

    def filemap(self, fname: str) -> list[str]:
        """查询文件名对应的 TeX Live 包候选表。"""
        ...


# ================================================================ 编译辅助纯函数
def driver_fatal_of(res: CompRes) -> str | None:
    """从 ``CompRes.stdout_tail`` 检测下游驱动致命中止行（失败相才计）。"""
    line = driver_fatal_line(res.stdout_tail or "")
    if line is None:
        return None
    if res.killed_signal is not None:
        return line
    if res.rc is not None and res.rc != 0:
        return line
    if not res.has_pdf:
        return line
    return None


def _salvage_driver_fatal(pl: ParsedLog, res: CompRes) -> None:
    if driver_fatal_of(res) is None:
        return
    existing = {e.head for e in pl.errors}
    fatals = [
        m.group(1).strip()[:300]
        for m in DRIVER_FATAL_RE.finditer(res.stdout_tail)
        if m.group(1).strip()[:300] not in existing
    ]
    if fatals:
        pl.append_driver_fatal(fatals)


def _checked_main(wdir: Path, main: str) -> Path:
    if "\x00" in main:
        msg = f"invalid main {main!r}: embedded null"
        raise ValueError(msg)
    main_path = Path(os.path.normpath(wdir / main))
    wdir_r = safe_resolve(wdir)
    main_r = safe_resolve(main_path)
    if wdir_r is None or main_r is None or not main_r.is_relative_to(wdir_r):
        msg = f"invalid main {main!r}: escapes workdir"
        raise ValueError(msg)
    return main_path


def _prepare_main(
    wdir: Path,
    main: str,
    outdir: Path | None,
    *,
    extra_stale: Iterable[str] = (),
) -> tuple[Path, Path, str, Path, Path, Path]:
    main_path = _checked_main(wdir, main)
    cwd = main_path.parent
    stem = main_path.stem
    out = (outdir or cwd).resolve()
    out.mkdir(parents=True, exist_ok=True)
    pdf, log_file = out / f"{stem}.pdf", out / f"{stem}.log"
    for stale in (
        pdf,
        log_file,
        *(out / name.format(stem=stem) for name in extra_stale),
    ):
        stale.unlink(missing_ok=True)
    return main_path, cwd, stem, out, pdf, log_file


def _collect_compile_outputs(res: CompRes, outputs: list[str]) -> None:
    res.stdout_tail = outputs[-1][-4000:] if outputs else ""
    if isinstance(res.timed_out, str):
        res.sentry_reason = res.timed_out
        res.timed_out = True


def _harvest(  # noqa: PLR0913, PLR0917 -- 编译尾段归位
    res: CompRes,
    wdir: Path,
    main: str,
    out: Path,
    pdf: Path,
    log_file: Path,
    log_text: str,
) -> None:
    res.log_text = log_text
    res.log_path = log_file if log_file.exists() else None
    res.pdf = pdf if pdf.exists() else None
    res.pdf_bytes = pdf.stat().st_size if pdf.exists() else 0
    res.ok = not res.timed_out and res.rc is not None and res.rc >= 0
    res.workdir = wdir
    res.deps = compiled_dependencies(wdir, main, out, res.engine)


# ================================================================ bib 辅助纯函数
def _has_bbl(bbl: Path) -> bool:
    try:
        return bbl.is_file() and bbl.stat().st_size > 0
    except OSError:
        return True


def _bbl_complete(bbl: Path) -> bool:
    try:
        size = bbl.stat().st_size
        with bbl.open("rb") as fh:
            fh.seek(max(0, size - _BBL_TAIL_BYTES))
            tail = fh.read()
    except OSError:
        return False
    return _BBL_TAIL_RX.search(tail) is not None


def _bbl_decl_version(bbl: Path) -> str | None:
    try:
        head = bbl.read_bytes()[:_BBL_HEAD_BYTES]
    except OSError:
        return None
    m = _BBL_VER_RX.search(head)
    return m.group(1).decode("ascii", "replace") if m else None


def _bbl_version_skewed(bbl: Path, probe: Callable[[str], str | None]) -> bool:
    decl = _bbl_decl_version(bbl)
    if decl is None:
        return False
    sty = probe("biblatex.sty")
    if sty is None:
        return False
    if sty not in _BLX_VER_MEMO:
        try:
            text = Path(sty).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        m = _BLX_VER_RX.search(text)
        _BLX_VER_MEMO[sty] = m.group(1) if m else None
    want = _BLX_VER_MEMO[sty]
    return want is not None and decl != want


def _bcf_intact(bcf: Path) -> bool:
    try:
        data = bcf.read_bytes()
    except OSError:
        return False
    if len(data) < _BCF_MIN_BYTES:
        return False
    return _BCF_TAIL_RX.search(data[-_BCF_TAIL_BYTES:]) is not None


def _aux_cite_keys(text: str) -> set[str]:
    keys: set[str] = set()
    for m in _AUX_CITE_RX.finditer(text):
        keys.update(k.strip() for k in m.group(1).split(",") if k.strip())
    return keys


def _bbl_keys(bbl: Path) -> set[str]:
    try:
        text = bbl.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return {
        k.strip()
        for m in _BBL_KEY_RX.finditer(text)
        for k in m.group(1).split(",")
        if k.strip()
    }


def _bbl_stray_candidate(bbl: Path) -> bool:
    try:
        text = bbl.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return (
        "\\begin{thebibliography}" in text
        and "\\end{thebibliography}" in text
        and "\\bibitem" in text
    )


def _bibdata_resolvable(aux_text: str, wdir: Path, out: Path) -> bool:
    for m in _BIBDATA_RX.finditer(aux_text):
        for name in (n.strip() for n in m.group(1).split(",")):
            if not name:
                continue
            base = name if name.endswith(".bib") else f"{name}.bib"
            if (wdir / base).is_file() or (out / base).is_file():
                return True
            if any(wdir.rglob(Path(base).name)):
                return True
    return False


# ================================================================ _TeXLiveBase
class _TeXLiveBase:
    """TeX Live 系引擎统一底座（``HjfyPdflatexEngine`` 与 ``XelatexEngine`` 共享）。"""

    name: str
    family: EngineFamily
    mark_style: AnchorStyle
    caps: frozenset[str] = frozenset({"kpsewhich", "tlmgr", "updmap", "recorder"})

    def __init__(
        self,
        binary: str | None = None,
        *,
        halt_on_error: bool = True,
        texmfhome: Path | None = None,
        repository: str | None = None,
    ) -> None:
        self.binary = binary
        self.halt_on_error = halt_on_error
        self.texmfhome = texmfhome
        self.repository = repository or env_raw(ENV_TLNET) or None
        self._search_cache: dict[str, list[str]] | None = None
        self._usertree_inited: bool = False
        self._probe_cache: dict[tuple[str, str, str], str | None] = {}

    # ── 子类覆写的 4 个窄钩子 ──
    def detect(self) -> str | None:
        """定位引擎二进制。"""
        raise NotImplementedError

    def prepare(
        self,
        root: Path,
        main: str,
        *,
        expect_cjk: bool = True,
    ) -> dict[str, object]:
        """引擎专属编译前准备。"""
        _ = (root, main, expect_cjk)
        return {}

    def _pre_compile(
        self, binary: str, wdir: Path, out: Path
    ) -> tuple[dict[str, str], list[Path]]:
        """沙箱外预热钩子 → ``(追加 env, 追加只读挂载 extra_read)``。"""
        _ = (binary, wdir, out)
        return {}, []

    def _extra_env(self) -> dict[str, str]:
        """引擎私有环境变量。"""
        return {}

    # ── 共享执行内核 ──
    def _env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        add = dict(extra or {})
        add.setdefault("buf_size", "8000000")
        for k, v in self._extra_env().items():
            add.setdefault(k, v)
        if self.texmfhome:
            home_tree = str(self.texmfhome / "home")
            tail = env_raw("TEXMFHOME") or str(Path.home() / "texmf")
            homes = [home_tree] + [
                e for e in tail.split(os.pathsep) if e and e != home_tree
            ]
            add.update(
                {
                    "TEXMFHOME": os.pathsep.join(homes),
                    "TEXMFVAR": str(self.texmfhome / "var"),
                    "TEXMFCONFIG": str(self.texmfhome / "config"),
                }
            )
        return child_env(add)

    def _usertree_env(self) -> dict[str, str]:
        env = self._env(None)
        home = env.get("TEXMFHOME")
        if home and os.pathsep in home:
            env["TEXMFHOME"] = home.split(os.pathsep, 1)[0]
        return env

    @staticmethod
    def _split_flags(flags: Iterable[str] | None) -> tuple[list[str], list[str]]:
        applied: list[str] = []
        dropped: list[str] = []
        flist = list(flags or ())
        i = 0
        while i < len(flist):
            fl = flist[i]
            norm = "-" + fl.lstrip("-")
            if norm.startswith(_OUTPUT_REKEY_PREFIXES):
                dropped.append(fl)
                if (
                    "=" not in fl
                    and i + 1 < len(flist)
                    and not flist[i + 1].startswith("-")
                ):
                    dropped.append(flist[i + 1])
                    i += 1
            elif fl not in applied:
                applied.append(fl)
            i += 1
        return applied, dropped

    def _cmd(
        self,
        binary: str,
        out: Path,
        main_name: str,
        *,
        best_effort: bool = False,
        flag_toks: Iterable[str] | None = None,
    ) -> list[str]:
        cmd = [
            binary,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-file-line-error",
            "-recorder",
            f"-output-directory={out}",
        ]
        if self.halt_on_error and not best_effort:
            cmd.insert(3, "-halt-on-error")
        for fl in flag_toks or ():
            if fl not in cmd:
                cmd.append(fl)
        cmd.append(main_name)
        return cmd

    def compile(  # noqa: C901, PLR0913, PLR0915 -- 编译主循环含自适应趟与 bib 补跑
        self,
        wdir: Path,
        main: str,
        *,
        passes: int | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        outdir: Path | None = None,
        sandbox: bool = True,
        env_extra: dict[str, str] | None = None,
        best_effort: bool = False,
        flags: Iterable[str] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> CompRes:
        """执行 TeX Live 引擎编译，自动挂沙箱、补跑 bib 并单遍解析 ``ParsedLog``。"""
        res = CompRes(engine=self.name)
        res.flags_applied, res.flags_dropped = self._split_flags(flags)
        binary = self.detect()
        if binary is None:
            res.stdout_tail = f"{self.name} not found"
            res.parsed_log = ParsedLog(log_missing=True)
            return res
        main_path, cwd, stem, out, pdf, log_file = _prepare_main(
            wdir, main, outdir, extra_stale=("{stem}.fls",)
        )
        pre_env, extra_read = self._pre_compile(binary, wdir, out)
        merged_extra = {**pre_env, **(env_extra or {})}
        env = self._env(merged_extra)
        cmd = self._cmd(
            binary,
            out,
            main_path.name,
            best_effort=best_effort,
            flag_toks=res.flags_applied,
        )
        cmd, res.sandbox_mode = _apply_sandbox(
            cmd,
            root=wdir,
            out=out,
            env=env,
            enabled=sandbox,
            allow_net=False,
            extra_rw=[self.texmfhome] if self.texmfhome else [],
            extra_read=extra_read,
        )
        if res.sandbox_mode == "env":
            esc = [f for f in res.flags_applied if f in _SHELL_ESCAPE_FLAGS]
            if esc:
                res.flags_applied = [
                    f for f in res.flags_applied if f not in _SHELL_ESCAPE_FLAGS
                ]
                res.flags_dropped += esc
                cmd = [t for t in cmd if t not in _SHELL_ESCAPE_FLAGS]

        outputs: list[str] = []
        eff_passes = MAX_PASSES if passes is None else passes
        per_pass = max(10.0, timeout / max(1, eff_passes))
        p = 0
        while p < eff_passes:
            p += 1
            rc, out_s, sec, to = run_process(
                cmd, cwd=cwd, env=env, timeout=per_pass, should_cancel=should_cancel
            )
            res.rc = rc
            if (sig := _rc_to_signal(rc, res.sandbox_mode)) is not None:
                res.killed_signal = sig
            res.seconds += sec
            res.timed_out = res.timed_out or to  # type: ignore[assignment]
            res.passes = p
            outputs.append(out_s)
            hint = _RERUN_HINT_RX.search(out_s) is not None
            adopted = False
            if (
                not res.bib_ran
                and not (to or rc is None or sig is not None or not pdf.exists())
                and (rc == 0 or passes is None)
            ):
                res.bib_ran = self._bib_pass(
                    wdir,
                    out,
                    env,
                    stem=stem,
                    sandbox=sandbox,
                    per_pass=per_pass,
                    extra_read=extra_read,
                    should_cancel=should_cancel,
                )
                adopted = bool(res.bib_ran)
            hint = hint or adopted
            if (
                sig is None
                and p >= eff_passes
                and (
                    adopted
                    or (
                        passes is None
                        and hint
                        and eff_passes < ADAPTIVE_PASS_CAP
                        and not (to or rc is None or not pdf.exists())
                    )
                )
            ):
                eff_passes = p + 1
                per_pass = max(10.0, (timeout - res.seconds) / max(1, eff_passes - p))
            if (
                to
                or rc is None
                or sig is not None
                or (rc != 0 and not (passes is None and hint))
                or not pdf.exists()
                or (passes is None and not hint)
            ):
                break

        _collect_compile_outputs(res, outputs)
        try:
            log_text = log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            log_text = ""
        pl = parse_log_text(log_text or res.stdout_tail, project_root=wdir)
        if not log_text and not log_file.exists():
            pl.log_missing = not bool(res.stdout_tail)
        _salvage_driver_fatal(pl, res)
        res.parsed_log = pl
        res.log_truncated = self.halt_on_error and not best_effort and pl.n_errors > 0
        _harvest(res, wdir, main, out, pdf, log_file, log_text)
        return res

    # ── bib 趟间补跑 ──
    def _bib_pass(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- biber/bibtex 双路补跑
        self,
        wdir: Path,
        out: Path,
        env: dict[str, str],
        *,
        stem: str,
        sandbox: bool,
        per_pass: float,
        extra_read: Iterable[Path] = (),
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[str]:
        ran: list[str] = []
        bib_env = dict(env)
        for key in ("BIBINPUTS", "BSTINPUTS"):
            bib_env[key] = f"{wdir}:{out}:{bib_env.get(key, '')}"
        budget = min(_BIB_TOOL_TIMEOUT_MAX, per_pass)
        extra_rw = [self.texmfhome] if self.texmfhome else []
        extra_ro = list(extra_read)

        def _run(argv: list[str]) -> tuple[int | None, str, float, bool | str]:
            wrapped, _mode = _apply_sandbox(
                argv,
                root=wdir,
                out=out,
                env=bib_env,
                enabled=sandbox,
                allow_net=False,
                extra_rw=extra_rw,
                extra_read=extra_ro,
            )
            return run_process(
                wrapped,
                cwd=out,
                env=bib_env,
                timeout=budget,
                should_cancel=should_cancel,
            )

        def _backup(bbl: Path) -> Path | None:
            try:
                bak = bbl.with_name(bbl.name + ".fixloop-bak")
                bak.write_bytes(bbl.read_bytes())
            except OSError:
                return None
            return bak

        def _rollback(bak: Path | None, bbl: Path) -> None:
            if bak is not None and bak.is_file():
                try:
                    bbl.unlink(missing_ok=True)
                    bak.rename(bbl)
                except OSError:
                    bak.unlink(missing_ok=True)
                else:
                    return
            if not _bbl_complete(bbl):
                bbl.unlink(missing_ok=True)

        bbl_main = out / f"{stem}.bbl"
        bcf_main = out / f"{stem}.bcf"
        if bcf_main.is_file():
            if not _bcf_intact(bcf_main):
                return ran
            cite_keys: set[str] = set()
            aux_main = out / f"{stem}.aux"
            if aux_main.is_file():
                with contextlib.suppress(OSError):
                    cite_keys = _aux_cite_keys(
                        aux_main.read_text(encoding="utf-8", errors="replace")
                    )
            need = not _has_bbl(bbl_main)
            bak: Path | None = None
            if not need and cite_keys and (cite_keys - _bbl_keys(bbl_main)):
                need = True
                bak = _backup(bbl_main)
            if not need and _bbl_version_skewed(bbl_main, self.probe_file):
                need = True
                bak = _backup(bbl_main)
            if not need:
                return ran
            if (tool := find_tool("biber")) is None:
                return ran
            rc, _out_s, _sec, to = _run([tool, stem])
            if rc == 0 and not to and _bbl_complete(bbl_main):
                ran.append(f"biber:{stem}")
                if bak is not None:
                    bak.unlink(missing_ok=True)
            else:
                _rollback(bak, bbl_main)
            return ran

        if (tool := find_tool("bibtex")) is None:
            return ran
        for aux in sorted(out.rglob("*.aux"), key=lambda p: p.as_posix())[
            :_BIB_AUX_SCAN_MAX
        ]:
            try:
                text = aux.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "\\citation" not in text or "\\bibdata" not in text:
                continue
            bbl = aux.with_suffix(".bbl")
            cite_keys = _aux_cite_keys(text)
            if _has_bbl(bbl):
                missing = cite_keys - _bbl_keys(bbl)
                if (
                    not missing
                    or not cite_keys
                    or not _bibdata_resolvable(text, wdir, out)
                ):
                    continue
                bak = _backup(bbl)
                rel = aux.relative_to(out).with_suffix("").as_posix()
                _run([tool, rel])
                if _bbl_complete(bbl):
                    ran.append(f"bibtex:{rel}(coverage)")
                    if bak is not None:
                        bak.unlink(missing_ok=True)
                else:
                    _rollback(bak, bbl)
                continue
            if not _bibdata_resolvable(text, wdir, out):
                strays = [
                    p
                    for p in sorted(
                        set(wdir.rglob("*.bbl")) | set(out.rglob("*.bbl")),
                        key=lambda p: p.as_posix(),
                    )
                    if p.resolve() != bbl.resolve()
                    and p.suffix == ".bbl"
                    and _bbl_stray_candidate(p)
                ]
                if len(strays) == 1:
                    with contextlib.suppress(OSError):
                        bbl.write_bytes(strays[0].read_bytes())
                        ran.append(f"adopt:{strays[0].name}->{bbl.name}")
                continue
            rel = aux.relative_to(out).with_suffix("").as_posix()
            _run([tool, rel])
            if _bbl_complete(bbl):
                missed = len(cite_keys - _bbl_keys(bbl)) if cite_keys else 0
                ran.append(f"bibtex:{rel}" + (f"(missing:{missed})" if missed else ""))
            else:
                bbl.unlink(missing_ok=True)
        return ran

    # ── probe / filemap / install ──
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
