r"""声明依赖静态探针 + ``compiled_dependencies`` 权威集差分（Clean-Slate）。

- ``target_probe``：编译前扫主文件 preamble 的 ``\usepackage``/``\documentclass``/
  ``\input`` 声明依赖，区分 ``local`` / ``tl_pkg`` / ``missing`` 并提取
  ``-shell-escape`` 等构建旗标与诊断注记；
- ``deps_diff`` / ``dep_seen``：差分 ``CompRes.deps``（``.fls`` 权威集）与期望集。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

from texlate.compile.engine.route import UNICODE_ENGINE_PKG_RX
from texlate.compile.latex209 import _KERNEL_OPTS
from texlate.compile.mask import visible_tex
from texlate.compile.prepare import iter_project_files
from texlate.core.encoding import decode_tex
from texlate.core.fs import _tar_disguised, safe_is_file, safe_resolve
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    DECL_TAIL,
    INPUT_BARE_RX,
    INPUT_BRACED_RX,
    clean_decl_name,
    dead_tail_view,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from texlate.compile.ctan import TlpdbIndex

__all__ = [
    "DepProbe",
    "DepsDiff",
    "ProbeReport",
    "dep_seen",
    "deps_diff",
    "target_probe",
]

_PKG_RE: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}"
)
_CLS_RE: Final = re.compile(r"\\(documentclass|documentstyle|LoadClass)" + DECL_TAIL)
_PREVENT_RE: Final = re.compile(r"\\PreventPackageFromLoading\*?\s*\{([^}]+)\}")
_SWP_RE: Final = re.compile(r"TCIDATA|multibyte Version:|\\input\s*\{?\s*tcilatex")
_INTERACTIVE_RE: Final = re.compile(r"\\typein\b|\\read\s*-1\b")
_PSFILE_SPECIAL_RE: Final = re.compile(r"\\special\s*\{\s*psfile\b")
_MINTED_FROZEN_RE: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*\[[^\]]*\bfrozencache\b[^\]]*\]\s*\{[^}]*\bminted\b"
)


@dataclass(frozen=True, slots=True)
class DepProbe:
    """单条声明依赖的解析结果。"""

    name: str
    kind: str  # "package" | "class" | "input"
    fname: str
    resolved: str  # "local" | "tl_pkg" | "missing"
    detail: str
    declared_in: str


@dataclass(slots=True)
class ProbeReport:
    """``target_probe`` 产物：依赖解析表 + 静态输入图 + 路由建议 + 诊断注记。"""

    deps: list[DepProbe] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    tl_packages: list[str] = field(default_factory=list)
    prefer_engine: str | None = None
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    index_available: bool = True


@dataclass(slots=True)
class _ScanCtx:
    root: Path
    cwd: Path
    index: TlpdbIndex | None
    rep: ProbeReport
    declared: set[tuple[str, str]] = field(default_factory=set)
    missing_recorded: set[tuple[str, str]] = field(default_factory=set)
    blob_parts: list[str] = field(default_factory=list)
    latex209: bool = False
    prevented: set[str] = field(default_factory=set)
    docstyle_opts: list[str] = field(default_factory=list)
    swp: bool = False
    interactive: int = 0
    psfile: int = 0


def _load_index() -> TlpdbIndex | None:
    from texlate.compile.ctan import TlpdbIndex  # noqa: PLC0415

    try:
        return TlpdbIndex.ensure()
    except Exception:  # noqa: BLE001
        return None


def _find_local(root: Path, cwd: Path, fname: str) -> Path | None:
    cand = safe_resolve(cwd / fname)
    if cand is not None and safe_is_file(cand) and cand.is_relative_to(root):
        return cand
    return None


def _resolve_dep(
    root: Path, cwd: Path, name: str, kind: str, index: TlpdbIndex | None
) -> tuple[str, str, str]:
    ext = {"package": ".sty", "class": ".cls", "input": ".tex"}[kind]
    if kind == "input":
        fname = name if Path(name).suffix else name + ext
    else:
        fname = name if name.lower().endswith(ext) else name + ext
    local = _find_local(root, cwd, fname)
    if local is not None:
        return fname, "local", local.relative_to(root).as_posix()
    if index is not None and (kind == "input" or "/" not in name):
        pkgs = index.query(PurePosixPath(fname).name)
        if pkgs:
            return fname, "tl_pkg", pkgs[0]
    return fname, "missing", ""


def _record_dep(
    ctx: _ScanCtx, rel: str, name: str, kind: str, *, optional: bool = False
) -> DepProbe:
    fname, resolved, detail = _resolve_dep(ctx.root, ctx.cwd, name, kind, ctx.index)
    probe = DepProbe(
        name=name,
        kind=kind,
        fname=fname,
        resolved=resolved,
        detail=detail,
        declared_in=rel,
    )
    blocked = kind == "package" and name in ctx.prevented
    if (kind, fname) in ctx.declared:
        if (
            resolved == "missing"
            and not optional
            and not blocked
            and (kind, fname) not in ctx.missing_recorded
        ):
            ctx.missing_recorded.add((kind, fname))
            ctx.rep.missing.append(fname)
            ctx.rep.missing.sort()
        return probe
    ctx.declared.add((kind, fname))
    ctx.rep.deps.append(probe)
    if resolved == "missing" and not optional and not blocked:
        ctx.missing_recorded.add((kind, fname))
        ctx.rep.missing.append(fname)
        ctx.rep.missing.sort()
    elif resolved == "tl_pkg" and not blocked and detail not in ctx.rep.tl_packages:
        ctx.rep.tl_packages.append(detail)
        ctx.rep.tl_packages.sort()
    return probe


def _record_input(
    ctx: _ScanCtx, rel: str, name: str, queue: list[Path], *, optional: bool = False
) -> None:
    probe = _record_dep(ctx, rel, name, "input", optional=optional)
    if probe.resolved == "local" and probe.fname.lower().endswith(".tex"):
        queued = safe_resolve(ctx.root / probe.detail)
        if queued is not None:
            queue.append(queued)


def _scan_inputs(ctx: _ScanCtx, live: str, rel: str, queue: list[Path]) -> None:
    for match in INPUT_BRACED_RX.finditer(live):
        name = clean_decl_name(match["arg"])
        if name is not None:
            _record_input(
                ctx, rel, name, queue, optional=match["verb"] == "InputIfFileExists"
            )
    for match in INPUT_BARE_RX.finditer(live):
        name = clean_decl_name(match["arg"])
        if name is not None:
            _record_input(ctx, rel, name, queue)


def _harvest_prevented(ctx: _ScanCtx, preamble: str) -> None:
    for match in _PREVENT_RE.finditer(preamble):
        for raw_name in match.group(1).split(","):
            pname = clean_decl_name(raw_name)
            if pname is not None:
                ctx.prevented.add(pname)


def _scan_docstyle_opts(ctx: _ScanCtx, rel: str, optspan: str | None) -> None:
    for raw_opt in (optspan or "").split(","):
        opt = clean_decl_name(raw_opt)
        if opt is not None and opt not in _KERNEL_OPTS:
            _record_dep(ctx, rel, opt, "package")
            if opt not in ctx.docstyle_opts:
                ctx.docstyle_opts.append(opt)


def _scan_file(ctx: _ScanCtx, tex: Path, rel: str, queue: list[Path]) -> None:
    try:
        blob = tex.read_bytes()
    except OSError:
        ctx.rep.notes.append(f"{rel} 读取失败——跳过声明扫描")
        return
    if _tar_disguised(blob):
        ctx.rep.notes.append(f"{rel} 是 tar 伪装件——跳过声明扫描")
        return
    raw_text = decode_tex(blob)
    if not ctx.swp and _SWP_RE.search(raw_text):
        ctx.swp = True
    vis = visible_tex(raw_text)
    ctx.blob_parts.append(vis)
    ctx.interactive += len(_INTERACTIVE_RE.findall(vis))
    ctx.psfile += len(_PSFILE_SPECIAL_RE.findall(vis))
    m = BEGIN_DOC_RX.search(vis)
    preamble = vis[: m.start()] if m is not None else vis
    live = dead_tail_view(vis)
    _harvest_prevented(ctx, preamble)
    for match in _PKG_RE.finditer(preamble):
        for raw in match.group(1).split(","):
            name = clean_decl_name(raw)
            if name is not None:
                _record_dep(ctx, rel, name, "package")
    for match in _CLS_RE.finditer(preamble):
        name = clean_decl_name(match.group(3))
        if name is not None:
            _record_dep(ctx, rel, name, "class")
        if match.group(1) == "documentstyle":
            ctx.latex209 = True
            _scan_docstyle_opts(ctx, rel, match.group(2))
    _scan_inputs(ctx, live, rel, queue)


def _append_diag_notes(ctx: _ScanCtx) -> None:
    rep = ctx.rep
    if ctx.latex209:
        rep.notes.append("\\documentstyle → latex209_suspect")
    if ctx.docstyle_opts:
        rep.notes.append("docstyle_opts: " + ", ".join(ctx.docstyle_opts))
    if ctx.prevented:
        rep.notes.append(
            "PreventPackageFromLoading: " + ", ".join(sorted(ctx.prevented))
        )
    if ctx.swp:
        rep.notes.append("SWP/SW 源指纹（TCIDATA/tcilatex）")
    if ctx.interactive:
        rep.notes.append(f"终端交互读原语 \\typein/\\read-1 ×{ctx.interactive}")
    if ctx.psfile:
        rep.notes.append(f"dvips-only \\special{{psfile}} ×{ctx.psfile}")
    if next(iter_project_files(ctx.root, {".mf"}), None) is not None:
        rep.notes.append("包内含 .mf METAFONT 源")


def _apply_signals(ctx: _ScanCtx) -> None:
    rep = ctx.rep
    blob = "\n".join(ctx.blob_parts)
    if UNICODE_ENGINE_PKG_RX.search(blob):
        rep.prefer_engine = "xelatex"
        rep.notes.append("Unicode 宏包依赖 → prefer_engine=xelatex")
    for dep in rep.deps:
        if dep.kind == "package" and dep.name in ctx.prevented:
            continue
        base = dep.name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if base == "minted" and not _MINTED_FROZEN_RE.search(blob):
            if "-shell-escape" not in rep.flags:
                rep.flags.append("-shell-escape")
            note = "minted → 需 -shell-escape（pygments \\write18）"
            if note not in rep.notes:
                rep.notes.append(note)
    _append_diag_notes(ctx)
    if not rep.index_available:
        rep.notes.append("tlpdb 索引不可用——missing 集含未证实项")
    if rep.missing:
        rep.notes.append("missing: " + ", ".join(rep.missing))


def target_probe(
    work_dir: Path | str, main_rel: str, deps_index: TlpdbIndex | None = None
) -> ProbeReport:
    """静态解析声明依赖 → ``ProbeReport``。"""
    index = deps_index if deps_index is not None else _load_index()
    rep = ProbeReport(index_available=index is not None)
    root = safe_resolve(Path(work_dir))
    main = safe_resolve(root / main_rel) if root is not None else None
    if (
        root is None
        or main is None
        or not safe_is_file(main)
        or not main.is_relative_to(root)
    ):
        rep.notes.append(f"main {main_rel} 不存在或越出 work_dir——空探针")
        return rep
    ctx = _ScanCtx(root=root, cwd=main.parent, index=index, rep=rep)
    queue = [main]
    visited: set[Path] = set()
    while queue:
        tex = queue.pop(0)
        if tex in visited or not safe_is_file(tex) or not tex.is_relative_to(root):
            continue
        visited.add(tex)
        rel = tex.relative_to(root).as_posix()
        rep.inputs.append(rel)
        _scan_file(ctx, tex, rel, queue)
    _apply_signals(ctx)
    return rep


def _norm_dep(p: str) -> str:
    return PurePosixPath(p.replace("\\", "/")).as_posix()


def _dep_match(recorded: frozenset[str], fname: str) -> bool:
    norm = _norm_dep(fname)
    if norm in recorded:
        return True
    base = norm.rsplit("/", 1)[-1]
    return any(r.rsplit("/", 1)[-1] == base for r in recorded)


@dataclass(frozen=True, slots=True)
class DepsDiff:
    """``deps_diff`` 产物：expected 声明集 vs recorded 权威输入集。"""

    authoritative: bool
    expected: frozenset[str]
    recorded: frozenset[str]

    @property
    def seen(self) -> list[str]:
        """期望 ∩ 权威。"""
        return sorted(self.expected & self.recorded)

    @property
    def unseen(self) -> list[str]:
        """期望 - 权威。"""
        return sorted(self.expected - self.recorded)

    @property
    def extra(self) -> list[str]:
        """权威 - 期望。"""
        return sorted(self.recorded - self.expected)

    def saw(self, fname: str) -> bool | None:
        """判 ``fname`` 是否被权威集记录；无记录集 → ``None``。"""
        if not self.authoritative:
            return None
        return _dep_match(self.recorded, fname)


def deps_diff(expected: Iterable[str], recorded: Iterable[str] | None) -> DepsDiff:
    """差分 expected 声明集 vs ``res.deps`` 权威输入集 → ``DepsDiff``。"""
    exp = frozenset(_norm_dep(p) for p in expected)
    if recorded is None:
        return DepsDiff(authoritative=False, expected=exp, recorded=frozenset())
    rec = frozenset(_norm_dep(p) for p in recorded)
    return DepsDiff(authoritative=True, expected=exp, recorded=rec)


def dep_seen(recorded: Iterable[str] | None, fname: str) -> bool | None:
    """判 ``recorded`` 是否记录过 ``fname``；记录缺席 → ``None``。"""
    if recorded is None:
        return None
    return _dep_match(frozenset(_norm_dep(p) for p in recorded), fname)
