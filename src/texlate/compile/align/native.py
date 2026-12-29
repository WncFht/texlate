"""compile.align.native — 原生 ``tlxs.*`` 命名目标热路径（零 ``pymupdf`` 依赖）。

仅通过 ``pypdf`` ``named_destinations`` 推导 ``seqpos`` 与覆盖判定，完全避免
PyMuPDF ``rawdict``、字符流扫描与 ``sentmap`` 构建。
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.align.landmarks import _dest_page, _dest_yfrac, _page_height
from texlate.core.sent_split import PROSE_KINDS, TLXS_SEQ_STRIDE

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "TLXS_NAME_PREFIX",
    "_has_native_tlxs",
    "_native_tlxs_covered",
    "_read_pdf_tlxs",
    "_seqpos_from_tlxs",
    "pdf_has_native_tlxs",
]

log = logging.getLogger(__name__)

TLXS_NAME_PREFIX: Final = "tlxs."
_CROP_TOL: Final = 0.5


def _page_width(page: Any) -> float | None:  # noqa: ANN401 -- pypdf PageObject 懒载
    """单页 mediabox 宽度；畸形或非正值返回 ``None``。"""
    try:
        w = float(page.mediabox.width)
    except Exception:  # noqa: BLE001 -- 单页 mediabox 损坏仅省略 x 坐标
        return None
    return w if math.isfinite(w) and w > 0 else None


def _dest_xfrac(dest: Any, width: float | None, mb_left: float = 0.0) -> float | None:  # noqa: ANN401 -- pypdf Destination 懒载
    """``/Left`` → 归一化横坐标 ``0..1``；缺省或畸形返回 ``None``。"""
    if width is None:
        return None
    try:
        left = dest.get("/Left")
        if left is None:
            return None
        x = (float(left) - mb_left) / width
    except Exception:  # noqa: BLE001 -- 畸形 /Left 仅省略 x 坐标，不作废锚点
        return None
    if not math.isfinite(x):
        return None
    return round(min(1.0, max(0.0, x)), 5)


def _page_dims(page: Any) -> tuple[float, float | None, float, float, bool]:  # noqa: ANN401 -- pypdf PageObject 懒载
    """提取单页 ``(height, width, mb_left, mb_bottom, unrotated_uncropped)``。"""
    try:
        mb = page.mediabox
        mb_left = float(mb.left)
        mb_bottom = float(mb.bottom)
        if not math.isfinite(mb_left):
            mb_left = 0.0
        if not math.isfinite(mb_bottom):
            mb_bottom = 0.0
        rot = int(getattr(page, "rotation", 0) or 0) % 360
        cb = getattr(page, "cropbox", None)
        uncropped = cb is None or (
            abs(float(cb.left) - mb_left) < _CROP_TOL
            and abs(float(cb.bottom) - mb_bottom) < _CROP_TOL
            and abs(float(cb.right) - float(mb.right)) < _CROP_TOL
            and abs(float(cb.top) - float(mb.top)) < _CROP_TOL
        )
        clean_box = rot == 0 and uncropped
    except Exception:  # noqa: BLE001 -- 畸形页面盒保守回退启发式对位
        return _page_height(page), _page_width(page), 0.0, 0.0, False
    return _page_height(page), _page_width(page), mb_left, mb_bottom, clean_box


def _tlxs_entry_pos(
    reader: Any,  # noqa: ANN401 -- pypdf PdfReader 懒载
    dest: Any,  # noqa: ANN401 -- pypdf Destination 懒载
    pages: Any,  # noqa: ANN401 -- pypdf PageList 懒载
    dims: dict[int, tuple[float, float | None, float, float, bool]],
) -> tuple[dict[str, Any] | None, bool]:
    """解析单条 ``tlxs.<id>`` 目标 → ``(pos | None, clean_box)``。"""
    try:
        page_idx = _dest_page(reader, dest)
        if page_idx is None or not (0 <= page_idx < len(pages)):
            return None, True
        h, w, mb_left, mb_bottom, clean_box = dims.setdefault(
            page_idx, _page_dims(pages[page_idx])
        )
        if not clean_box:
            return None, False
        yfrac = _dest_yfrac(dest, h, mb_bottom)
        pos: dict[str, Any] = {
            "page": page_idx + 1,
            "fraction": round(1.0 - yfrac, 5) if yfrac is not None else 0.0,
        }
        x = _dest_xfrac(dest, w, mb_left)
        if x is not None:
            pos["x"] = x
    except Exception as exc:  # noqa: BLE001 -- 单条畸形目标跳过，不作废整份 PDF
        log.debug("tlxs dest parse failed: %s", exc)
        return None, True
    return pos, True


def _read_pdf_tlxs(pdf_path: Path) -> dict[int, dict[str, Any]]:
    """使用 ``pypdf`` 单次读取 PDF 原生 ``tlxs.<id>`` 命名目标坐标 ``{tid: Pos}``。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415 -- 重依赖惰性加载

        reader = PdfReader(str(pdf_path))
    except Exception:  # noqa: BLE001 -- 缺依赖或探测失败保守回退启发式对位
        return {}
    out: dict[int, dict[str, Any]] = {}
    pfx_len = len(TLXS_NAME_PREFIX)
    try:
        named = reader.named_destinations
        if not isinstance(named, dict):
            return {}
        pages = reader.pages
        dims: dict[int, tuple[float, float | None, float, float, bool]] = {}
        for name, dest in named.items():
            if not isinstance(name, str) or not name.startswith(TLXS_NAME_PREFIX):
                continue
            suffix = name[pfx_len:]
            if not (suffix.isascii() and suffix.isdigit()):
                continue
            pos, clean_box = _tlxs_entry_pos(reader, dest, pages, dims)
            if not clean_box:
                return {}
            if pos is not None:
                out[int(suffix)] = pos
    except Exception:  # noqa: BLE001 -- /Names 树畸形时保守回退启发式对位
        return {}
    finally:
        try:
            reader.close()
        except Exception as exc:  # noqa: BLE001 -- close 失败不掩已提取锚点
            log.debug("PdfReader close failed for %s: %s", pdf_path, exc)
    return out


def pdf_has_native_tlxs(pdf_path: Path) -> bool:
    """检查单个 PDF 是否包含原生 ``tlxs.<id>`` 命名目标（零 ``pymupdf`` 依赖）。"""
    return bool(_read_pdf_tlxs(pdf_path))


def _native_tlxs_covered(
    en_dests: dict[int, dict[str, Any]],
    zh_dests: dict[int, dict[str, Any]],
    chunks: list[dict[str, Any]],
) -> bool:
    """已读取的双侧 ``tlxs.<id>`` 共享目标是否覆盖 ≥50% 已译散文块。"""
    if not en_dests or not zh_dests:
        return False
    shared = en_dests.keys() & zh_dests.keys()
    if not shared:
        return False
    prose_seqs = {
        int(c["seq"])
        for c in chunks
        if isinstance(c.get("seq"), int)
        and c.get("zh")
        and str(c.get("kind") or "para") in PROSE_KINDS
    }
    if not prose_seqs:
        return False
    covered_seqs = {tid // TLXS_SEQ_STRIDE for tid in shared}
    return len(covered_seqs & prose_seqs) * 2 >= len(prose_seqs)


def _has_native_tlxs(
    en_pdf: Path,
    zh_pdf: Path,
    chunks: list[dict[str, Any]],
) -> bool:
    """双侧 PDF 含共享 ``tlxs.<id>`` 目标且覆盖 ≥50% 已译散文块时返回 ``True``。"""
    en_dests = _read_pdf_tlxs(en_pdf)
    if not en_dests:
        return False
    return _native_tlxs_covered(en_dests, _read_pdf_tlxs(zh_pdf), chunks)


def _first_tlxs_by_seq(dests: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """按 ``seq = tid // TLXS_SEQ_STRIDE`` 归并，取各块首个句锚（最小 ``tid``）。"""
    by_seq: dict[int, tuple[int, dict[str, Any]]] = {}
    for tid, pos in dests.items():
        seq = tid // TLXS_SEQ_STRIDE
        prev = by_seq.get(seq)
        if prev is None or tid < prev[0]:
            by_seq[seq] = (tid, pos)
    return {seq: pos for seq, (_tid, pos) in by_seq.items()}


def _seqpos_from_tlxs(
    en_dests: dict[int, dict[str, Any]],
    zh_dests: dict[int, dict[str, Any]],
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """直接从双侧原生 ``tlxs.<id>`` 命名目标构造 ``seqpos`` 映射（零字符流解析）。"""
    en_by_seq = _first_tlxs_by_seq(en_dests)
    zh_by_seq = _first_tlxs_by_seq(zh_dests)
    valid_seqs = {
        int(c["seq"])
        for c in chunks
        if isinstance(c.get("seq"), int) and (c.get("en") or c.get("zh"))
    }
    out: dict[str, Any] = {}
    for seq in sorted((en_by_seq.keys() | zh_by_seq.keys()) & valid_seqs):
        entry: dict[str, Any] = {}
        if seq in en_by_seq:
            entry["o"] = en_by_seq[seq]
        if seq in zh_by_seq:
            entry["t"] = zh_by_seq[seq]
        if entry:
            out[str(seq)] = entry
    return out
