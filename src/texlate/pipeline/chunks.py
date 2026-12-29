"""L2 分块标识、状态投影、源码树扫描与打包辅助（``pipeline/chunks.py``）。"""

from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from texlate.compile.project.mainfile import find_main_tex
from texlate.core.models import ChunkIn
from texlate.latex.api import scan_tex_tree
from texlate.llm.protocol import placeholders, prompts

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from texlate.latex.model import Chunk, ScanResult
    from texlate.llm.types import ChunkResult


def chunk_to_in(
    c: Chunk, *, chunk_id: str | None = None, ph_map: dict[str, str] | None = None
) -> ChunkIn:
    """``Chunk`` → ``ChunkIn`` 唯一适配点（context → kind 走 ``normalize_kind``）。

    ``chunk_id`` 缺省 ``str(c.id)``；多文件编排时调用方给命名空间 id
    （如 ``f"{file_idx}:{c.id}"``）。``ph_map`` 给 ScanResult.ph_map 时按
    块内出现的 token 裁出 ``ph_fragments``，武装抄回修复分支。
    """
    frags: dict[str, str] | None = None
    if ph_map is not None:
        toks = c.placeholders or placeholders.TYPED_PH_RX.findall(c.content)
        frags = {ph: ph_map[ph] for ph in toks if ph in ph_map}
    return ChunkIn(
        chunk_id=chunk_id if chunk_id is not None else str(c.id),
        content=c.content,
        kind=prompts.normalize_kind(c.context),
        ph_fragments=frags,
    )


def chunk_db_id(src_file: str, byte_start: int, byte_end: int) -> str:
    """由 ``src_file:byte_start:byte_end`` 生成稳定的 24 位十六进制分块 ID。"""
    return hashlib.sha256(f"{src_file}:{byte_start}:{byte_end}".encode()).hexdigest()[
        :24
    ]


def delivered(status: str, translation: object) -> bool:
    """判定 XlatPipeline 结果是否已交付有效译文（``ok``/``partial`` 且非空）。"""
    return (
        status in ("ok", "partial")
        and isinstance(translation, str)
        and bool(translation)
    )


def delivered_db(status: str, translation: object) -> bool:
    """判定数据库分块行是否已交付有效译文（``status == 'ok'`` 且非空）。"""
    return status == "ok" and isinstance(translation, str) and bool(translation)


def zh_slot(row: Mapping[str, Any]) -> str:
    """从分块行提取可交付译文，非 ok 或非字符串返回空串。"""
    t = row.get("translation")
    return (
        t
        if delivered_db(str(row.get("status") or ""), t) and isinstance(t, str)
        else ""
    )


def chunk_error_code(rec: ChunkResult) -> str | None:
    """将 ``ChunkResult`` 的失败状态映射为规范错误码。"""
    if rec.error_kind in ("auth", "provider", "crash"):
        return {
            "auth": "provider_auth",
            "provider": "provider_error",
            "crash": "internal",
        }[rec.error_kind]
    if rec.fell_back:
        if "placeholder" in rec.skip_reason:
            return "placeholder_mismatch"
        return "validate"
    if rec.status == "fault":
        return "validate" if rec.error_kind == "validate" else "provider_error"
    return None


def dual_chunk_row(r: Mapping[str, Any]) -> dict[str, Any]:
    """将分块行字典投影为 ``dual.json`` 的 ``chunks[]`` 条目格式。"""
    return {
        "seq": r["seq"],
        "chunk_id": r["chunk_id"],
        "src_file": r["src_file"],
        "en": r["src_text"],
        "zh": zh_slot(r),
        "kind": r["kind"],
        "status": str(r["status"]),
    }


def scan_tree(
    root: Path,
    *,
    front_matter: frozenset[str] = frozenset(),
    main: Path | None = None,
) -> tuple[list[tuple[Path, ScanResult]], list[ChunkIn], list[str], list[str]]:
    """调用 ``latex.api.scan_tex_tree`` 扫描 ``.tex`` 工程，返回 ``(scans, chunks, fault, support)``。"""
    if main is None:
        main = find_main_tex(root)
    tree = scan_tex_tree(root, main=main, front_matter=front_matter)
    scans: list[tuple[Path, ScanResult]] = []
    chunks: list[ChunkIn] = []
    for f, _rel, res in tree.parsed:
        idx = len(scans)
        scans.append((f, res))
        chunks.extend(
            chunk_to_in(c, chunk_id=f"{idx}:{c.id}", ph_map=res.ph_map)
            for c in res.chunks
        )
    return scans, chunks, [rel for rel, _exc in tree.fault], tree.support


def pdf_pages(pdf: Path) -> int:
    """使用 pypdf 统计 PDF 页数（读取失败或缺失时返回 0）。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415

        return len(PdfReader(str(pdf)).pages)
    except Exception:  # noqa: BLE001
        return 0


def md_member_name(src_file: str, seen: set[str]) -> str:
    """将 TeX 源文件路径规范化为安全且唯一的 ``.md`` 压缩包成员名。"""
    parts = [
        p
        for p in PurePosixPath(src_file.replace("\\", "/")).parts
        if p not in ("", ".", "..") and not p.endswith(":")
    ]
    name = "/".join(parts) or "document"
    name = re.sub(r"\.(?:tex|ltx|latex|txt)$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"[^A-Za-z0-9_./+-]", "_", name).strip("/") or "document"
    cand, n = name + ".md", 1
    while cand in seen:
        n += 1
        cand = f"{name}~{n}.md"
    seen.add(cand)
    return cand


__all__ = [
    "chunk_db_id",
    "chunk_error_code",
    "chunk_to_in",
    "delivered",
    "delivered_db",
    "dual_chunk_row",
    "md_member_name",
    "pdf_pages",
    "scan_tree",
    "zh_slot",
]
