r"""全仓唯一工程依赖图（``ProjectGraph``、``InputEdge``、``DepsDiff``）。"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final, Literal

from texlate.compile.project.transcode import read_tex_safe
from texlate.core.fs import safe_resolve
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    INPUT_BARE_RX,
    INPUT_BRACED_RX,
    TexMask,
    clean_decl_name,
    dead_tail_view,
    iter_depth0,
    mask_tex,
)
from texlate.latex.inputs import resolve_tex_input

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

__all__ = [
    "MAIN_TEX_SUFFIXES",
    "DepsDiff",
    "InputEdge",
    "ProjectGraph",
    "deps_diff",
]

MAIN_TEX_SUFFIXES: Final[tuple[str, ...]] = (".tex", ".ltx")
_TEX_INPUT_EXTS: Final[tuple[str, ...]] = (".tex", ".ltx", ".TEX")
_TEX_INPUT_SUFFIX_SET: Final[frozenset[str]] = frozenset({".tex", ".ltx"})
_MASS_FILE_CAP: Final = 1024
_VIRTUAL_MEMBER_CAP: Final = 256

# 须在 keep_verbatim 视图上抽取，以免抹除 filecontents 环境体
_FILECONTENTS_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(filecontents[^}\s]*)\}\s*(?:\[[^\]]*\])?\s*\{([^{}]+)\}"
)
_SUBFILE_RX: Final = re.compile(r"\\(?P<verb>subfile)\b\s*\{(?P<arg>[^}]+)\}")


def _norm_virtual_key(name: str) -> str | None:
    name = name.strip().strip('"').strip()
    if not name or name.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", name):
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _extract_filecontents(kept: str, out: dict[str, str]) -> None:
    for m in _FILECONTENTS_BEGIN_RX.finditer(kept):
        end = re.compile(r"\\end\{" + re.escape(m.group(1)) + r"\}").search(
            kept, m.end()
        )
        key = _norm_virtual_key(m.group(2))
        if key is not None and key not in out:
            out[key] = kept[m.end() : end.start() if end else len(kept)]
        if len(out) >= _VIRTUAL_MEMBER_CAP:
            break


def _norm_dep(p: str) -> str:
    return PurePosixPath(p.replace("\\", "/")).as_posix()


def _dep_match(recorded: frozenset[str], fname: str) -> bool:
    norm = _norm_dep(fname)
    if norm in recorded:
        return True
    if "/" not in norm:
        return any(r.rsplit("/", 1)[-1] == norm for r in recorded)
    return any(r.endswith("/" + norm) for r in recorded)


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
        return _dep_match(self.recorded, fname) if self.authoritative else None


def deps_diff(expected: Iterable[str], recorded: Iterable[str] | None) -> DepsDiff:
    """差分 expected 声明集 vs ``res.deps`` 权威输入集 → ``DepsDiff``。"""
    exp = frozenset(_norm_dep(p) for p in expected)
    if recorded is None:
        return DepsDiff(authoritative=False, expected=exp, recorded=frozenset())
    return DepsDiff(
        authoritative=True,
        expected=exp,
        recorded=frozenset(_norm_dep(p) for p in recorded),
    )


@dataclass(frozen=True, slots=True)
class InputEdge:
    r"""工程依赖图中的单条 ``\input`` 族引用边。"""

    raw_name: str
    cmd: str
    span: tuple[int, int]
    target: Path | None
    optional: bool = False


@dataclass(slots=True)
class ProjectGraph:
    r"""单源工程文件缓存、``TexMask`` 缓存与依赖闭包遍历器。"""

    root: Path
    main: Path | None = None
    _resolved_root: Path = field(init=False, repr=False)
    _raw_cache: dict[Path, str | None] = field(default_factory=dict, repr=False)
    _mask_cache: dict[Path, TexMask] = field(default_factory=dict, repr=False)
    _virtual: dict[Path, str] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        """规范化工程根路径与可选主文件路径。"""
        resolved = safe_resolve(self.root)
        self._resolved_root = resolved if resolved is not None else self.root.resolve()
        if self.main is not None and (m := safe_resolve(self.main)) is not None:
            self.main = m

    @property
    def resolved_root(self) -> Path:
        """规范化后的工程根路径。"""
        return self._resolved_root

    def _norm(self, path: Path) -> Path:
        return safe_resolve(path) or path

    def read(self, path: Path) -> str | None:
        """带缓存安全读取文本文件（优先磁盘真实件，仅缺失时回退 ``filecontents`` 虚拟体）。"""
        key = self._norm(path)
        if key in self._raw_cache:
            return self._raw_cache[key]
        text = read_tex_safe(key)
        if text is None:
            text = self._virtual.get(key)
        self._raw_cache[key] = text
        return text

    def mask(self, path: Path) -> TexMask | None:
        """返回文件对应的缓存 ``TexMask``（单遍注释/逐字/失活环境遮盖）。"""
        key = self._norm(path)
        if (cached := self._mask_cache.get(key)) is not None:
            return cached
        raw = self.read(key)
        if raw is None:
            return None
        tm = TexMask.build(raw)
        self._mask_cache[key] = tm
        return tm

    def visible(self, path: Path, *, strip_dead_tail: bool = False) -> str:
        """返回文件遮盖视图；文件不可读返回空串。"""
        tm = self.mask(path)
        if tm is None:
            return ""
        return dead_tail_view(tm.masked) if strip_dead_tail else tm.masked

    def put_text(self, path: Path, text: str) -> None:
        """同步写入内存缓存并失效该文件的旧 ``TexMask``。"""
        key = self._norm(path)
        self._raw_cache[key] = text
        self._mask_cache.pop(key, None)

    def invalidate(self, path: Path | None = None) -> None:
        """失效单个或全部文本与 ``TexMask`` 缓存。"""
        if path is None:
            self._raw_cache.clear()
            self._mask_cache.clear()
        else:
            key = self._norm(path)
            self._raw_cache.pop(key, None)
            self._mask_cache.pop(key, None)

    def load_filecontents(self, paths: Iterable[Path]) -> dict[Path, str]:
        """从候选源文件抽取 ``filecontents`` 虚拟成员（绝不覆盖磁盘真件缓存）。"""
        raw_map: dict[str, str] = {}
        for p in paths:
            raw = self.read(p)
            if raw is None or "filecontents" not in raw:
                continue
            _extract_filecontents(mask_tex(raw, keep_verbatim=True), raw_map)
            if len(raw_map) >= _VIRTUAL_MEMBER_CAP:
                break
        for key, body in raw_map.items():
            vpath = self._resolved_root / key
            self._virtual.setdefault(vpath, body)
            if self._raw_cache.get(vpath, "") is None:
                self._raw_cache.pop(vpath, None)
                self._mask_cache.pop(vpath, None)
        return self._virtual

    def _resolve_virtual(self, decl_dir: Path, name: str) -> Path | None:
        if not self._virtual:
            return None
        try:
            decl_rel = decl_dir.relative_to(self._resolved_root).as_posix()
        except ValueError:
            decl_rel = ""
        if decl_rel == ".":
            decl_rel = ""
        sfx = Path(name).suffix
        fnames = (
            [name]
            if sfx and not sfx[1:2].isdigit()
            else [name + ext for ext in MAIN_TEX_SUFFIXES]
        )
        for fname in fnames:
            if Path(fname).suffix.lower() not in _TEX_INPUT_SUFFIX_SET:
                continue
            for base in (decl_rel, ""):
                vpath = self._resolved_root / (f"{base}/{fname}" if base else fname)
                if vpath in self._virtual:
                    return vpath
        return None

    def _resolve_input_target(
        self,
        decl_dir: Path,
        name: str,
        *,
        search_dirs: Sequence[Path],
        include_virtual: bool,
    ) -> Path | None:
        tgt = resolve_tex_input(
            name,
            search_dirs,
            roots=(self._resolved_root,),
            exts=_TEX_INPUT_EXTS,
            require_file=True,
        )
        if tgt is not None:
            return tgt if tgt.suffix.lower() in _TEX_INPUT_SUFFIX_SET else None
        return self._resolve_virtual(decl_dir, name) if include_virtual else None

    def iter_refs(  # noqa: PLR0913 -- 单源边扫描接口覆盖 virtual/subfile/preamble
        self,
        path: Path,
        *,
        include_virtual: bool = True,
        include_subfiles: bool = False,
        preamble_only: bool = False,
        strip_dead_tail: bool = True,
        search_dirs: Sequence[Path] | None = None,
        vis_override: str | None = None,
    ) -> Iterator[InputEdge]:
        r"""按源码出现顺序枚举单个文件内的 ``\input`` 族引用边。"""
        src = self._norm(path)
        vis = (
            vis_override
            if vis_override is not None
            else self.visible(src, strip_dead_tail=strip_dead_tail)
        )
        if not vis:
            return
        if preamble_only:
            bd_match = next(iter_depth0(BEGIN_DOC_RX, vis), None)
            scan_view = vis[: bd_match.start()] if bd_match is not None else vis
        else:
            scan_view = vis
        dirs = (
            tuple(search_dirs)
            if search_dirs is not None
            else (src.parent, self._resolved_root)
        )
        input_matches = [
            *INPUT_BRACED_RX.finditer(scan_view),
            *INPUT_BARE_RX.finditer(scan_view),
        ]
        if include_subfiles:
            input_matches.extend(_SUBFILE_RX.finditer(scan_view))
        input_matches.sort(key=lambda m: m.start())
        for m in input_matches:
            name = clean_decl_name(m["arg"])
            if name is None:
                continue
            cmd = m.groupdict().get("verb") or "input"
            tgt = self._resolve_input_target(
                src.parent,
                name,
                search_dirs=dirs,
                include_virtual=include_virtual,
            )
            yield InputEdge(
                raw_name=name,
                cmd=cmd,
                span=m.span(),
                target=tgt,
                optional=cmd == "InputIfFileExists",
            )

    def iter_closure(  # noqa: PLR0913 -- 全仓唯一工程闭包遍历契约
        self,
        entry: Path | None = None,
        *,
        order: Literal["dfs", "bfs"] = "dfs",
        include_virtual: bool = True,
        include_subfiles: bool = False,
        strip_dead_tail: bool = True,
        cwd_only: bool = False,
        max_files: int = _MASS_FILE_CAP,
        vis_overrides: dict[Path, str] | None = None,
    ) -> Iterator[Path]:
        """从 ``entry``（默认 ``self.main``）按 DFS/BFS 遍历可达依赖闭包（首项为入口本身）。"""
        start = self._norm(entry) if entry is not None else self.main
        if start is None or not start.is_relative_to(self._resolved_root):
            return
        if start not in self._virtual and not start.is_file():
            return
        search_fixed = (start.parent,) if cwd_only else None
        seen: set[Path] = {start}
        work: deque[Path] = deque([start])
        while work:
            cur = work.pop() if order == "dfs" else work.popleft()
            yield cur
            vis_ov = vis_overrides.get(cur) if vis_overrides is not None else None
            targets: list[Path] = []
            for edge in self.iter_refs(
                cur,
                include_virtual=include_virtual,
                include_subfiles=include_subfiles,
                strip_dead_tail=strip_dead_tail,
                search_dirs=search_fixed,
                vis_override=vis_ov,
            ):
                if edge.target is None or edge.target in seen or len(seen) >= max_files:
                    continue
                seen.add(edge.target)
                targets.append(edge.target)
            work.extend(reversed(targets) if order == "dfs" else targets)
