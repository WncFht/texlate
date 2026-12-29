r"""``\input`` 族共享辅助：路径解析、tar 伪装闸、document 壳剥离与标签区提取。

供 ``gullet/input.py`` 在 token 流内解析外部文件使用。
"""

from __future__ import annotations

import errno
import re
from pathlib import Path

from texlate.core.fs import is_tar_disguised
from texlate.core.texscan import BEGIN_DOC_RX, END_DOC_RX, mask_tex


def strip_doc_shell(tex: str) -> str:
    r"""剥 ``\documentclass…\begin{document}`` / ``\end{document}`` 壳（subfile/standalone）。

    找不到 ``\begin{document}`` → 原样返回；只有壳标记残缺时尽力取正文。
    壳标记查找跑 ``mask_tex`` 视图——注释/逐字里的假 ``\begin{document}``
    （arXiv 子文件常见注释掉的备用壳）不参与定位。
    """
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
    r"""``\input`` 查找序唯一实现：including 目录 → 根目录 → paper topdir → basename 补 ``.tex``。

    ``top_dir`` 是论文顶层目录兜底（深位 root 文件按 e-print 根的相对路径
    ``\input``）；空串/None 不作根（``Path("")`` 会按 cwd 解析，同为泄漏面）。

    ``openin_any`` 等价闸：候选的 **real path** 必须落在已解析
    根集（file_dir/root_dir/top_dir）内——``..``/绝对路径逃逸出界、根内
    symlink 指出界一律按 miss，永不进 ``read_bytes``（敌意 e-print 经
    ``\input`` 读本机文件 = 外泄面）。

    扩展名序：``fname`` 无扩展名 → 先 ``.tex``/``.TEX`` 补全再
    裸名（TeX 对无扩展名 ``\input`` 追加 ``.tex``——裸名垃圾文件不得
    压过 ``foo.tex``）；带显式扩展名 → 原样查找不追加。
    """
    roots: list[Path] = []
    for d in (file_dir, root_dir, top_dir):
        if not d:
            continue
        try:
            r = Path(d).resolve()
        except (OSError, RuntimeError, ValueError):  # symlink 环/NUL → 该根出局
            continue
        if r not in roots:
            roots.append(r)

    def _hit(p: Path) -> str | None:
        """``p`` resolve 后存在且 real path 落在任一根内 → 解析后绝对路径。

        存在性判在 resolved 形上——``resolve`` 对缺席中间目录做词法 ``..``
        消解（``sub/../x`` 里 sub 缺席时也归并出 ``x``），与 TeX 开件语义
        对齐（symlink 环/NUL 按 miss——字节扫描可递 NUL 名，
        ``ValueError`` 一并收）。
        """
        try:
            rp = p.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if rp.exists() and any(rp.is_relative_to(r) for r in roots):
            return str(rp)
        return None

    # 阶段序：各根 × 候选名（含 .tex 补全）→ 各根 × basename 补 .tex。
    # 历史第三段「各根 × 裸名」恒被首段候选覆盖，不再单开。
    # 「有无扩展名」判据 = 尾段字母起头——``Path.suffix`` 把词干点号误当
    # 扩展名（arXiv ``N.N_name`` 命名族 ``2.1.10_CC`` → ``.10_CC``），漏补
    # .tex 即漏解；``.tex`` 独认则
    # ``defs.sty`` 显式扩展名被追加的 ``defs.sty.tex`` 影子压过。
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
        # tar 伪装件——成员字节经 decode_tex（永不抛）解出假散文，内联进
        # 展平输出即污染翻译面；按 OSError 走 missing_input 非展开退回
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
