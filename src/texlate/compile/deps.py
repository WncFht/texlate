"""依赖记录解析：TeX Live ``-recorder`` 产出的 ``.fls`` 权威输入集。

``hjfy-pdflatex`` 与 ``xelatex`` 同属 TeX Live 生态，统一通过 ``-recorder``
产出 ``{stem}.fls``。``compiled_dependencies`` 提取工程根目录内实际被编译器
读取的 TeX 输入文件集。
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["compiled_dependencies"]

_TEX_DEP_EXTS = frozenset(
    {".tex", ".sty", ".cls", ".cfg", ".def", ".clo", ".fd", ".ltx"}
)


def compiled_dependencies(
    root: Path, main: str, out: Path, engine: str = "hjfy-pdflatex"
) -> list[str] | None:
    """解析 ``{stem}.fls`` 的 ``INPUT`` 行 → 工程内实际读取的相对路径列表。"""
    _ = engine
    root = root.resolve()
    cwd = (root / main).parent
    record = out.resolve() / (Path(main).stem + ".fls")
    if not record.is_file():
        return None
    try:
        lines = record.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    names = [ln[6:] for ln in lines if ln.startswith("INPUT ")]
    if not names:
        return None
    files: set[str] = set()
    for name in names:
        path = Path(name)
        cand = path if path.is_absolute() else (cwd / path)
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if (
            resolved.is_relative_to(root)
            and resolved.is_file()
            and resolved.suffix.lower() in _TEX_DEP_EXTS
        ):
            files.add(resolved.relative_to(root).as_posix())
    if Path(main).as_posix() not in files:
        return None
    return sorted(files)
