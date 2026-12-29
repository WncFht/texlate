"""构建私有的译文快照。重扫后核对来源和保护对象，无须保存扫描器内部对象。"""

from __future__ import annotations

import hashlib
import json
import stat
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from texlate.core.fs import atomic_json, sha256_file
from texlate.core.sent_split import normalize_sent_groups
from texlate.llm.protocol.prompts import PaperPromptPrefix, normalize_kind
from texlate.pipeline.config import FIX_OVERLAY_EXTS, chunk_db_id, zh_slot

_PLAIN_ENTRY_LEN = 3
_SG_ENTRY_LEN = 4

if TYPE_CHECKING:
    import os
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from texlate.latex.model import ScanResult


class RevisionMismatchError(ValueError):
    """旧稿无法与当前输入一一对应。"""


def _digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def plan_rows(scans: Mapping[str, ScanResult]) -> list[dict[str, Any]]:
    """主译和重放按同一规则投影分块。"""
    rows: list[dict[str, Any]] = []
    for rel, res in scans.items():
        for c in res.chunks:
            cid = chunk_db_id(rel, c.span.start, c.span.end)
            rows.append(
                {
                    "seq": len(rows),
                    "chunk_id": cid,
                    "src_file": rel,
                    "byte_start": c.span.start,
                    "byte_end": c.span.end,
                    "kind": normalize_kind(c.context),
                    "src_text": c.content,
                    "status": "pending",
                    "translation": None,
                }
            )
    return rows


def _plan(scans: Mapping[str, ScanResult]) -> str:
    # 保留文件顺序和保护对象的角色、原值、所在块，不能只比旧 chunk_id。
    return _digest(
        [
            (
                rel,
                _digest(scan.vtex),
                scan.ph_map,
                [
                    (c.span.start, c.span.end, c.content, c.context, c.env)
                    for c in scan.chunks
                ],
            )
            for rel, scan in scans.items()
        ]
    )


_INPUT_EXTS = FIX_OVERLAY_EXTS | {
    ".csv",
    ".dat",
    ".tsv",
    ".txt",
    ".json",
    ".tikz",
    ".pgf",
    ".eps",
    ".pdf",
    ".svg",
    ".png",
    ".jpeg",
    ".jpg",
    ".mps",
    ".pdf_tex",
}


_SUPPORT_HASH_CACHE_MAX = 4096
_SUPPORT_HASH_CACHE: OrderedDict[tuple[str, int, int, int, int], str] = OrderedDict()
_SUPPORT_HASH_LOCK = threading.Lock()


def _cached_sha256_file(path: Path, st: os.stat_result | None = None) -> str:
    """按 ``(path, dev, ino, size, mtime_ns)`` 缓存文件 SHA-256，避免重复哈希未变资源。"""
    cur = st if st is not None else path.stat()
    key = (str(path), cur.st_dev, cur.st_ino, cur.st_size, cur.st_mtime_ns)
    with _SUPPORT_HASH_LOCK:
        hit = _SUPPORT_HASH_CACHE.get(key)
        if hit is not None:
            _SUPPORT_HASH_CACHE.move_to_end(key)
            return hit
    digest = sha256_file(path)
    with _SUPPORT_HASH_LOCK:
        _SUPPORT_HASH_CACHE[key] = digest
        _SUPPORT_HASH_CACHE.move_to_end(key)
        while len(_SUPPORT_HASH_CACHE) > _SUPPORT_HASH_CACHE_MAX:
            _SUPPORT_HASH_CACHE.popitem(last=False)
    return digest


def _support_digest(base_dir: Path, scans: Mapping[str, ScanResult]) -> str:
    """补足扫描计划未覆盖的宏、公式和参考文献等输入，只读取 base 下的源文件。"""
    entries: dict[str, str] = {}
    rev_path = base_dir / "revision.json"
    for path in base_dir.rglob("*"):
        if path.suffix.lower() not in _INPUT_EXTS or path == rev_path:
            continue
        rel = path.relative_to(base_dir).as_posix()
        if rel in scans:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        entries[rel] = _cached_sha256_file(path, st)
    return _digest(entries)


def _values(rows: Sequence[Mapping[str, Any]]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for r in rows:
        sg = normalize_sent_groups(r.get("sent_groups"))
        base = [r["chunk_id"], r["status"], zh_slot(r)]
        out.append([*base, sg] if sg is not None else base)
    return out


def save_revision(  # noqa: PLR0913 -- 显式传入修订快照元数据
    build_dir: Path,
    scans: Mapping[str, ScanResult],
    rows: Sequence[Mapping[str, Any]],
    *,
    base_dir: Path,
    main_rel: str,
    target_lang: str,
    prefix: PaperPromptPrefix | None,
    parent_build_dir: Path | None,
) -> str:
    """只落盘用于离线重放的字段。构建引擎、发布号与父版本不参与内容摘要。"""
    content = {
        "version": 1,
        "main": main_rel,
        "target_lang": target_lang,
        "plan": _plan(scans),
        "support": _support_digest(base_dir, scans),
        "chunks": _values(rows),
        "prefix": prefix.to_dict() if prefix else None,
    }
    identity = _digest(content)
    parent = None
    if parent_build_dir and (parent_build_dir / "revision.json").is_file():
        previous = _read(parent_build_dir)
        parent = previous["parent"] if identity == previous["id"] else previous["id"]
    atomic_json(
        build_dir / "revision.json",
        {"id": identity, "parent": parent, "content": content},
        compact=True,
    )
    return identity


def _read(build_dir: Path) -> dict[str, Any]:
    try:
        doc = json.loads((build_dir / "revision.json").read_text(encoding="utf-8"))
        if (
            isinstance(doc, dict)
            and isinstance(doc.get("content"), dict)
            and doc.get("id") == _digest(doc["content"])
            and "parent" in doc
        ):
            return doc
    except (OSError, ValueError) as exc:
        msg = "译文修订缺失或损坏"
        raise RevisionMismatchError(msg) from exc
    msg = "译文内容摘要不一致"
    raise RevisionMismatchError(msg)


def matches_scan(build_dir: Path, scans: Mapping[str, ScanResult]) -> bool:
    """旧稿可能使用未保护程序片段的扫描计划。只有完整摘要匹配才沿用。"""
    try:
        return _read(build_dir)["content"].get("plan") == _plan(scans)
    except RevisionMismatchError:
        return False


def load_revision(
    build_dir: Path,
    scans: Mapping[str, ScanResult],
    *,
    base_dir: Path,
    main_rel: str,
    target_lang: str,
) -> tuple[list[dict[str, Any]], PaperPromptPrefix | None]:
    """读取并校验修订清单（入口、目标语言、扫描计划与支持文件须全一致）。"""
    content = _read(build_dir)["content"]
    if (
        content.get("version") != 1
        or content.get("main") != main_rel
        or content.get("target_lang") != target_lang
        or content.get("plan") != _plan(scans)
        or content.get("support") != _support_digest(base_dir, scans)
    ):
        msg = "译文修订与当前入口、目标语言、扫描计划或支持文件不一致"
        raise RevisionMismatchError(msg)
    rows = plan_rows(scans)
    try:
        for row, entry in zip(rows, content["chunks"], strict=True):
            if len(entry) == _PLAIN_ENTRY_LEN:
                cid, status, text = entry
                raw_sg = None
            elif len(entry) == _SG_ENTRY_LEN:
                cid, status, text, raw_sg = entry
            else:
                msg = "译块条目格式无效"
                raise RevisionMismatchError(msg)
            if (
                cid != row["chunk_id"]
                or status not in {"ok", "failed", "fallback_orig"}
                or not isinstance(text, str)
                or bool(text) != (status == "ok")
            ):
                msg = "译块未完整交付或不匹配"
                raise RevisionMismatchError(msg)
            row.update(status=status, translation=text or row["src_text"])
            if raw_sg is not None:
                sent_groups = normalize_sent_groups(raw_sg)
                if sent_groups is None:
                    msg = "译块句组格式无效"
                    raise RevisionMismatchError(msg)
                row["sent_groups"] = sent_groups
        prefix = (
            PaperPromptPrefix.from_dict(content["prefix"])
            if content["prefix"] is not None
            else None
        )
    except (TypeError, KeyError, ValueError) as exc:
        msg = "译文修订内容不完整"
        raise RevisionMismatchError(msg) from exc
    return rows, prefix


def same_rows(
    rows: Sequence[Mapping[str, Any]],
    previous: Sequence[Mapping[str, Any]],
    *,
    replacing_seq: int | None = None,
) -> bool:
    """核对每个区间和译文。只允许待改译的目标块忽略旧的交付状态。"""
    if len(rows) != len(previous):
        return False
    keys = ("seq", "chunk_id", "src_file", "byte_start", "byte_end", "kind", "src_text")
    for seq, (new, old) in enumerate(zip(rows, previous, strict=True)):
        if any(new[key] != old[key] for key in keys):
            return False
        if seq != replacing_seq and (
            new["status"] != old["status"]
            or zh_slot(new) != zh_slot(old)
            or new.get("sent_groups") != old.get("sent_groups")
        ):
            return False
    return True
