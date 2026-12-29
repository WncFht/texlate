"""随候选 PDF 保存精简索引，预编译目录清理后仍可核对原文。"""

from __future__ import annotations

import json
import logging
import shutil
from typing import TYPE_CHECKING

from texlate.compile.align.references import read_labels
from texlate.compile.project.layout import GEOMAP_POS_FILE
from texlate.core.fs import atomic_json, sha256_file

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.compile.engine import CompRes

log = logging.getLogger(__name__)
_MAX_INDEX = 16 << 20


def pdf_labels(pdf: Path, digest: str) -> dict[str, str]:
    """缺少同版索引时保留本侧 PDF 链接。"""
    path = pdf.with_suffix(".refs.json")
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_INDEX:
            return {}
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("pdf_sha256") != digest:
            return {}
        labels = record.get("labels")
        if isinstance(labels, dict) and all(
            isinstance(k, str) and isinstance(v, str) for k, v in labels.items()
        ):
            return labels
    except (OSError, ValueError, RecursionError):
        log.debug("reference index unreadable: %s", path, exc_info=True)
    return {}


def linearize_pdf(path: Path) -> None:
    """将新编译 PDF 无损重写为 Linearized（Fast Web View）格式；失败保留原文件。"""
    tmp = path.with_name(f".{path.name}.linearize.tmp")
    try:
        import pikepdf  # noqa: PLC0415 -- 仅新产物落盘时按需导入

        with pikepdf.open(path) as pdf:
            pdf.save(
                tmp,
                linearize=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
                compress_streams=True,
            )
        tmp.replace(path)
    except Exception:
        log.warning("pdf linearization skipped: %s", path, exc_info=True)
        tmp.unlink(missing_ok=True)


def copy_build_pdf(source: Path, target: Path, result: CompRes | None = None) -> None:
    """复制验收后的 PDF。只随编译结果读取 aux，复用 PDF 时只读已绑定的索引。"""
    shutil.copyfile(source, target)
    index = target.with_suffix(".refs.json")
    index.unlink(missing_ok=True)
    pos_dst = target.with_suffix(".pos")
    pos_dst.unlink(missing_ok=True)
    try:
        if result is None:
            pos_src = source.with_suffix(".pos")
            if pos_src.is_file() and not pos_src.is_symlink():
                shutil.copyfile(pos_src, pos_dst)
            digest = sha256_file(target)
            labels = pdf_labels(source, digest)
        else:
            pos_src = result.pdf.with_name(GEOMAP_POS_FILE) if result.pdf else None
            if (
                pos_src is not None
                and source == result.pdf
                and pos_src.is_file()
                and not pos_src.is_symlink()
            ):
                shutil.copyfile(pos_src, pos_dst)
            if result.pdf is not None and source == result.pdf:
                linearize_pdf(target)
            aux = result.reference_aux()
            if aux is None or source != result.pdf:
                return
            labels = read_labels(aux)
            digest = sha256_file(target)
        if labels:
            atomic_json(index, {"pdf_sha256": digest, "labels": labels}, compact=True)
    except (OSError, ValueError):
        log.warning("reference index unavailable: %s", target, exc_info=True)
