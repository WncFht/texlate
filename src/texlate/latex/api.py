r"""入口装配：``parse_tex`` / ``parse_file`` 与树扫描分流。"""

from __future__ import annotations

import errno
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import os
    from collections.abc import Callable

    from texlate.latex.model import ScanResult

from texlate.core.encoding import decode_tex
from texlate.core.fs import is_tar_disguised
from texlate.latex.gullet import Gullet
from texlate.latex.prose import file_has_prose
from texlate.latex.segmenter import parse_tex as _parse_tex
from texlate.latex.segmenter import scan_tex


def parse_tex(tex: str, *, front_matter: frozenset[str] = frozenset()) -> ScanResult:
    """单文件文本 → ``ScanResult``。"""
    return _parse_tex(tex, front_matter=front_matter)


def parse_file(
    path: str | os.PathLike[str],
    *,
    flatten: bool = True,
    top_dir: str | os.PathLike[str] | None = None,
    front_matter: frozenset[str] = frozenset(),
) -> ScanResult:
    r"""读盘并通过 ``Gullet`` 扫描；``flatten=True`` 按文件目录→root→top 内联 ``\\input``。"""
    main = Path(path).resolve()
    if not main.is_file():  # fifo/设备文件会悬挂 read_bytes
        raise OSError(errno.ENXIO, "not a regular file", str(main))
    blob = main.read_bytes()
    if is_tar_disguised(blob):
        raise OSError(errno.EINVAL, "tar archive disguised as .tex", str(main))
    tex = decode_tex(blob)
    if flatten:
        g = Gullet(
            root_dir=str(main.parent),
            top_dir=str(top_dir) if top_dir is not None else "",
        )
        # 路径预入 _seen 栈以断 \input{self} 自环
        g.push_source(tex, str(main))
    else:
        g = Gullet()
        g.push_source(tex)
    return scan_tex(g, front_matter=front_matter)


RTX_TEX_SUFFIX: Final = ".rtx.tex"
CODE_TEX_SUFFIX: Final = ".code.tex"
NAME_GATED_TEX_SUFFIXES: Final = (RTX_TEX_SUFFIX, CODE_TEX_SUFFIX)


@dataclass(slots=True)
class TexTreeScan:
    """``scan_tex_tree`` 分流结果。"""

    parsed: list[tuple[Path, str, ScanResult]] = field(default_factory=list)
    support: list[str] = field(default_factory=list)
    fault: list[tuple[str, Exception]] = field(default_factory=list)
    unreachable: list[str] = field(default_factory=list)


def scan_tex_tree(
    root: Path,
    *,
    main: Path | None = None,
    on_file: Callable[[Path], None] | None = None,
    supplement: Callable[[ScanResult], ScanResult] | None = None,
    front_matter: frozenset[str] = frozenset(),
) -> TexTreeScan:
    r"""枚举树内 ``.tex`` 并按 dotfile/后缀/散文门/解析故障分流。"""
    out = TexTreeScan()
    for f in sorted(
        (p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".tex"),
        key=lambda p: p.as_posix(),  # 固定字节序（Windows Path 大小写不敏感）
    ):
        if on_file is not None:
            on_file(f)
        lowered = f.name.lower()
        if lowered.startswith(".") or lowered.endswith(RTX_TEX_SUFFIX):
            continue
        rel = f.relative_to(root).as_posix()
        if lowered.endswith(CODE_TEX_SUFFIX):
            out.support.append(rel)
            continue
        try:
            res = parse_file(f, flatten=False, front_matter=front_matter)
        except Exception as exc:  # noqa: BLE001 -- 单文件解析崩不拖垮整树
            if isinstance(exc, OSError) and exc.errno == errno.EINVAL:
                # tar 伪装件（parse_file 判定）静默跳过，原样保留字节
                continue
            out.fault.append((rel, exc))
            continue
        if supplement is not None:
            res = supplement(res)
        if not file_has_prose(res.chunks):
            out.support.append(rel)
            continue
        out.parsed.append((f, rel, res))
    if main is not None:
        _drop_unreachable(out, root, main)
    return out


def _drop_unreachable(  # noqa: C901, PLR0912 -- fail-open 闸序平铺更易核对
    scan: TexTreeScan, root: Path, main: Path
) -> None:
    r"""按 ``main`` 的 ``\input`` 闭包裁剪 ``parsed``（不可证时 fail-open 全保留）。"""
    try:
        res = parse_file(main, flatten=True, top_dir=root)
    except Exception:  # noqa: BLE001 -- 闭包不可证时全量保留
        return
    if res.input_dyn:
        return  # 存在动态文件名输入，闭包不完备
    try:
        root_r = root.resolve()
        keep = {main.resolve().relative_to(root_r).as_posix()}
    except (OSError, RuntimeError, ValueError):
        return
    raw: list[str] = []
    for _pos, name in res.inputs:
        if Path(name).is_absolute():
            try:
                keep.add(Path(name).resolve().relative_to(root_r).as_posix())
            except (OSError, RuntimeError, ValueError):
                continue
        else:
            raw.append(name)
    for w in res.warnings:
        if w.kind != "missing_input":
            continue
        if w.path:
            raw.append(w.path)
    cand: set[str] = set()
    for n in raw:
        base = PurePosixPath(n.replace("\\", "/")).name
        if not base:
            continue
        # 不用 Path.suffix 判定：arXiv N.N_name 词干含点号
        cand.add(base)
        if not base.lower().endswith(".tex"):
            cand.add(base + ".tex")
    parsed: list[tuple[Path, str, ScanResult]] = []
    for f, rel, res_f in scan.parsed:
        if rel in keep or PurePosixPath(rel).name in cand:
            parsed.append((f, rel, res_f))
            continue
        scan.unreachable.append(rel)
        scan.support.append(rel)
    scan.parsed = parsed
