r"""``\input`` 族路径解析、tar 伪装闸、document 壳剥离与标签区提取。"""

from __future__ import annotations

import errno
import re
from pathlib import Path
from typing import TYPE_CHECKING

from texlate.core.fs import is_tar_disguised, safe_is_file, safe_resolve
from texlate.core.texscan import BEGIN_DOC_RX, END_DOC_RX, mask_tex

if TYPE_CHECKING:
    from collections.abc import Sequence


def strip_doc_shell(tex: str) -> str:
    r"""剥离 ``\begin{document}``/``\end{document}`` 外壳（用 ``mask_tex`` 忽略注释与逐字）。"""
    masked = mask_tex(tex)
    b = BEGIN_DOC_RX.search(masked)
    if not b:
        return tex
    body = tex[b.end() :]
    e = END_DOC_RX.search(mask_tex(body))
    return body[: e.start()] if e else body


def _resolve_dirs(dirs: Sequence[Path | str]) -> list[Path]:
    out: list[Path] = []
    for d in dirs:
        if not d:
            continue
        r = safe_resolve(Path(d))
        if r is not None and r not in out:
            out.append(r)
    return out


def resolve_tex_input(  # noqa: PLR0913 -- 通用 TeX 路径解析参数面
    fname: str,
    search_dirs: Sequence[Path | str],
    *,
    roots: Sequence[Path | str] | None = None,
    exts: Sequence[str] = (".tex", ".ltx", ".TEX"),
    allow_bare: bool = False,
    allow_basename: bool = False,
    require_file: bool = True,
) -> Path | None:
    r"""在 ``search_dirs`` 内按扩展名解析 TeX 引用，拒绝逃逸出 ``roots`` 的路径。"""
    if not fname or not fname.strip():
        return None
    resolved_dirs = _resolve_dirs(search_dirs)
    resolved_roots = resolved_dirs if roots is None else _resolve_dirs(roots)
    if not resolved_dirs or not resolved_roots:
        return None

    # 扩展名按尾段非数字起头判定，避免误切 arXiv N.N_name 词干点号
    sfx = Path(fname).suffix
    if sfx and not sfx[1:2].isdigit():
        names = [fname]
    else:
        names = [fname + ext for ext in exts]
        if allow_bare:
            names.append(fname)
    paths = [d / n for d in resolved_dirs for n in names]
    if allow_basename:
        stem = Path(fname).name
        paths += [d / (stem + ext) for d in resolved_dirs for ext in exts]
    for p in paths:
        rp = safe_resolve(p)
        if rp is None:
            continue
        ok = safe_is_file(rp) if require_file else rp.exists()
        if ok and any(rp.is_relative_to(r) for r in resolved_roots):
            return rp
    return None


def resolve_input(
    fname: str, file_dir: str, root_dir: str, *, top_dir: str | None = None
) -> str | None:
    r"""按 file_dir→root_dir→top_dir→basename 补 ``.tex`` 查找，拒绝逃逸出根集的路径。"""
    dirs = [d for d in (file_dir, root_dir, top_dir) if d]
    hit = resolve_tex_input(
        fname,
        dirs,
        exts=(".tex", ".TEX"),
        allow_bare=True,
        allow_basename=True,
        require_file=False,
    )
    return str(hit) if hit is not None else None


def read_input_blob(path: str) -> bytes:
    r"""``\input`` 目标字节读取 + tar 伪装闸。"""
    blob = Path(path).read_bytes()
    if is_tar_disguised(blob):
        raise OSError(errno.EINVAL, "tar archive disguised as tex", path)
    return blob


def extract_tag_region(tex: str, tag: str) -> str | None:
    r"""``\CatchFileBetweenTags`` 的标签区提取：``%<*tag>`` … ``%</tag>``。"""
    start_rx = re.compile(r"%\s*<\*?" + re.escape(tag) + r">")
    end_rx = re.compile(r"%\s*</" + re.escape(tag) + r">")
    s = start_rx.search(tex)
    if not s:
        return None
    e = end_rx.search(tex, s.end())
    return tex[s.end() : e.start() if e else len(tex)]
