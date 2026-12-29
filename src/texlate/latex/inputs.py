r"""``\input`` 族路径解析、tar 伪装闸、document 壳剥离与标签区提取。"""

from __future__ import annotations

import errno
import re
from pathlib import Path

from texlate.core.fs import is_tar_disguised
from texlate.core.texscan import BEGIN_DOC_RX, END_DOC_RX, mask_tex


def strip_doc_shell(tex: str) -> str:
    r"""剥离 ``\begin{document}``/``\end{document}`` 外壳（用 ``mask_tex`` 忽略注释与逐字）。"""
    masked = mask_tex(tex)
    b = BEGIN_DOC_RX.search(masked)
    if not b:
        return tex
    body = tex[b.end() :]
    e = END_DOC_RX.search(mask_tex(body))
    return body[: e.start()] if e else body


def resolve_input(
    fname: str, file_dir: str, root_dir: str, *, top_dir: str | None = None
) -> str | None:
    r"""按 file_dir→root_dir→top_dir→basename 补 ``.tex`` 查找，拒绝逃逸出根集的路径。"""
    roots: list[Path] = []
    for d in (file_dir, root_dir, top_dir):
        if not d:
            continue
        try:
            r = Path(d).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if r not in roots:
            roots.append(r)

    def _hit(p: Path) -> str | None:
        try:
            rp = p.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if rp.exists() and any(rp.is_relative_to(r) for r in roots):
            return str(rp)
        return None

    # 扩展名按尾段非数字起头判定，避免误切 arXiv N.N_name 词干点号
    sfx = Path(fname).suffix
    names = (
        [fname]
        if sfx and not sfx[1:2].isdigit()
        else [fname + ".tex", fname + ".TEX", fname]
    )
    stem = Path(fname).name
    paths = [r / n for r in roots for n in names]
    paths += [r / (stem + ext) for r in roots for ext in (".tex", ".TEX")]
    for p in paths:
        hit = _hit(p)
        if hit is not None:
            return hit
    return None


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
