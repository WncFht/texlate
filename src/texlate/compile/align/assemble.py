"""双侧位置合成与句级几何缓存装配（``geomap v2`` 主路径 + 单调插值兜底）。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.compile.align.fallback import interpolate_seqpos
from texlate.compile.align.geomap import (
    GEOMAP_VERSION,
    PairedPos,
    assemble_geomap_v2,
    geomap_meta_name,
    load_paired_pos,
    load_pdf_page_dims,
    pos_covers_chunks,
    seqpos_from_pos,
)
from texlate.core.fs import atomic_json, sha256_file

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from typing import Any

log = logging.getLogger(__name__)

_CACHE = "seqpos.json"
_SENTMAP = "sentmap.json"
SEQPOS_CACHE_VERSION: Final = 10


@dataclass(slots=True)
class BuildAlignResult:
    """``align_for_build`` 单次对位产物：``seqpos`` + 可选 ``sentmap.json`` 路径与哈希。"""

    seqpos: dict[str, Any]
    sentmap_sha256: str | None = None
    sentmap_path: Path | None = None


def _sha256_file(path: Path) -> str:
    """流式计算文件 sha256 十六进制摘要；不可读返回空串。"""
    try:
        return sha256_file(path)
    except OSError:
        return ""


def _load_dual_dict(
    dual_path: Path, dual: dict[str, Any] | None
) -> dict[str, Any] | None:
    if dual is not None:
        return dual
    try:
        loaded = json.loads(dual_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def read_sentmap_state(path: Path) -> tuple[str | None, bool]:
    """单次读字节计算 ``sentmap.json`` 的 ``(sha256, is_v2)``，消除重复读盘与 TOCTOU。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return None, False
    sha = hashlib.sha256(raw).hexdigest()
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return sha, False
    return sha, isinstance(doc, dict) and doc.get("v") == GEOMAP_VERSION


def _read_align_cache(
    cache_path: Path,
    sentmap_path: Path,
    fingerprint: dict[str, Any],
    *,
    verify_sentmap_sha: bool = True,
) -> BuildAlignResult | None:
    try:
        if not cache_path.is_file():
            return None
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(cached, dict)
        or cached.get("fingerprint") != fingerprint
        or not isinstance(cached.get("seqpos"), dict)
    ):
        return None
    sm_sha = cached.get("sentmap_sha256")
    if not (isinstance(sm_sha, str) and sm_sha):
        return BuildAlignResult(seqpos=cached["seqpos"])
    # 校验 sentmap.json 实体文件存在；热路径跳过全量摘要重算，/sentmap 与懒算路径保持单次读校验
    if verify_sentmap_sha:
        cur_sha, is_v2 = read_sentmap_state(sentmap_path)
        valid = cur_sha == sm_sha and is_v2
    else:
        valid = sentmap_path.is_file()
    if not valid:
        return None
    return BuildAlignResult(
        seqpos=cached["seqpos"],
        sentmap_sha256=sm_sha,
        sentmap_path=sentmap_path,
    )


def _build_fingerprint(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    *,
    loaded_dual: dict[str, Any] | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> dict[str, Any]:
    """构造 ``seqpos.json`` 缓存指纹；``known_shas`` 非空时跳过重复磁盘哈希。"""
    k_en, k_zh, k_dual = known_shas if known_shas is not None else (None, None, None)
    en_sha = k_en if isinstance(k_en, str) and k_en else _sha256_file(en_pdf)
    zh_sha = k_zh if isinstance(k_zh, str) and k_zh else _sha256_file(zh_pdf)
    if isinstance(k_dual, str) and k_dual:
        dual_sha = k_dual
    elif dual_path.is_file():
        dual_sha = _sha256_file(dual_path)
    elif loaded_dual is not None:
        dual_sha = hashlib.sha256(
            json.dumps(loaded_dual, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
    else:
        dual_sha = ""
    return {
        "v": SEQPOS_CACHE_VERSION,
        "en_sha256": en_sha,
        "zh_sha256": zh_sha,
        "dual_sha256": dual_sha,
    }


def read_align_cache_fast(  # noqa: PLR0913 -- 与 align_for_build 保持一致的显式路径与指纹参数
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    dual: dict[str, Any] | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> BuildAlignResult | None:
    """仅校验指纹与 ``sentmap.json`` 存在性，跳过对位计算与全量 ``sentmap`` 摘要流式校验。"""
    if not (cache_path.is_file() and en_pdf.is_file() and zh_pdf.is_file()):
        return None
    loaded_dual = _load_dual_dict(dual_path, dual)
    chunks = loaded_dual.get("chunks") if loaded_dual is not None else None
    if loaded_dual is None or not isinstance(chunks, list) or not chunks:
        return None
    fingerprint = _build_fingerprint(
        en_pdf, zh_pdf, dual_path, loaded_dual=loaded_dual, known_shas=known_shas
    )
    if not (
        fingerprint["en_sha256"]
        and fingerprint["zh_sha256"]
        and fingerprint["dual_sha256"]
    ):
        return None
    return _read_align_cache(
        cache_path,
        cache_path.with_name(_SENTMAP),
        fingerprint,
        verify_sentmap_sha=False,
    )


def sentmap_absent_in_fresh_cache(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> bool:
    """``seqpos.json`` 指纹匹配且明确标记 ``sentmap_absent``（无 ``.pos`` 降级构建）时返回 ``True``。"""
    try:
        if not cache_path.is_file():
            return False
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(cached, dict) or not isinstance(cached.get("seqpos"), dict):
        return False
    if cached.get("sentmap_sha256") or not cached.get("sentmap_absent"):
        return False
    fp = _build_fingerprint(en_pdf, zh_pdf, dual_path, known_shas=known_shas)
    if not (fp["en_sha256"] and fp["zh_sha256"] and fp["dual_sha256"]):
        return False
    return cached.get("fingerprint") == fp


def _write_align_cache(
    cache_path: Path,
    sentmap_path: Path,
    fingerprint: dict[str, Any],
    seqpos: dict[str, Any],
    sentmap: dict[str, Any] | None,
) -> BuildAlignResult:
    sentmap_sha: str | None = None
    out_sm_path: Path | None = None
    if sentmap is not None:
        try:
            atomic_json(sentmap_path, sentmap, compact=True)
            sha = _sha256_file(sentmap_path)
            if sha:
                sentmap_sha = sha
                out_sm_path = sentmap_path
        except OSError as exc:
            log.debug("sentmap: cache write failed: %s", exc)
    else:
        with contextlib.suppress(OSError):
            sentmap_path.unlink(missing_ok=True)

    cache_payload: dict[str, Any] = {
        "v": SEQPOS_CACHE_VERSION,
        "fingerprint": fingerprint,
        "seqpos": seqpos,
    }
    if sentmap_sha:
        cache_payload["sentmap_sha256"] = sentmap_sha
    elif sentmap is None:
        cache_payload["sentmap_absent"] = True
    try:
        atomic_json(cache_path, cache_payload, compact=True)
    except OSError as exc:
        log.debug("seqpos: cache write failed: %s", exc)
    return BuildAlignResult(
        seqpos=seqpos,
        sentmap_sha256=sentmap_sha,
        sentmap_path=out_sm_path,
    )


def _doc_pages(loaded_dual: Mapping[str, Any], key: str, pdf_path: Path) -> int:
    docs = loaded_dual.get("documents")
    if isinstance(docs, Mapping):
        entry = docs.get(key)
        if isinstance(entry, Mapping):
            raw = entry.get("pages")
            if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
                return raw
    dims = load_pdf_page_dims(pdf_path)
    return max(dims) if dims else 0


def align_for_build(  # noqa: PLR0913 -- 指纹校验与双产物落盘参数显式传入
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    dual: dict[str, Any] | None = None,
    source_root: Path | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
    math_entries: Sequence[tuple[int, int, str, int, str]] | None = None,
    sent_groups_by_seq: Mapping[int, Sequence[Sequence[int]]] | None = None,
    en_atoms_override: Mapping[int, Sequence[tuple[int, int, int]]] | None = None,
) -> BuildAlignResult | None:
    """懒算并缓存 ``seqpos.json`` 与 ``sentmap.json`` ``v=2``（``.pos`` 主路径 + 单调插值兜底）。"""
    _ = source_root
    loaded_dual = _load_dual_dict(dual_path, dual)
    chunks = loaded_dual.get("chunks") if loaded_dual is not None else None
    if (
        loaded_dual is None
        or not isinstance(chunks, list)
        or not chunks
        or not en_pdf.is_file()
        or not zh_pdf.is_file()
    ):
        return None
    fingerprint = _build_fingerprint(
        en_pdf, zh_pdf, dual_path, loaded_dual=loaded_dual, known_shas=known_shas
    )
    sentmap_path = cache_path.with_name(_SENTMAP)
    if (hit := _read_align_cache(cache_path, sentmap_path, fingerprint)) is not None:
        return hit
    al = loaded_dual.get("alignment")
    pairs = (
        al.get("pairs")
        if isinstance(al, dict) and isinstance(al.get("pairs"), list)
        else ()
    )
    en_pos = en_pdf.with_suffix(".pos")
    zh_pos = zh_pdf.with_suffix(".pos")
    try:
        paired = (
            load_paired_pos(
                en_pdf,
                zh_pdf,
                en_pos,
                zh_pos,
                cache_path.with_name(geomap_meta_name()),
                math_entries=math_entries,
                sent_groups_by_seq=sent_groups_by_seq,
                en_atoms_override=en_atoms_override,
            )
            if en_pos.is_file() or zh_pos.is_file()
            else PairedPos()
        )
        en_pages = _doc_pages(loaded_dual, "original", en_pdf)
        zh_pages = _doc_pages(loaded_dual, "translated", zh_pdf)
        partial = (
            seqpos_from_pos(paired.en_sents, paired.zh_sents, chunks)
            if paired.has_samples
            else {}
        )
        partial_en = {int(k): v["o"] for k, v in partial.items() if "o" in v}
        partial_zh = {int(k): v["t"] for k, v in partial.items() if "t" in v}
        seqpos = interpolate_seqpos(
            chunks,
            en_pages=en_pages,
            zh_pages=zh_pages,
            partial_en=partial_en,
            partial_zh=partial_zh,
            landmark_pairs=pairs,
        )
        if (
            pos_covers_chunks(paired.en_sents, paired.zh_sents, chunks)
            or paired.has_samples
        ):
            sentmap: dict[str, Any] | None = assemble_geomap_v2(
                paired,
                en_sha=str(fingerprint["en_sha256"]),
                zh_sha=str(fingerprint["zh_sha256"]),
                dual_sha=str(fingerprint["dual_sha256"]),
                chunks=chunks,
            )
        else:
            sentmap = None
    except Exception as exc:  # noqa: BLE001 -- 对位失败降级不炸 reader
        log.warning("seqpos: compute failed for %s: %s", cache_path.parent.name, exc)
        return None
    return _write_align_cache(
        cache_path,
        sentmap_path,
        fingerprint,
        seqpos,
        sentmap,
    )
