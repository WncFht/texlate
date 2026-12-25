"""Fix-overlay snapshot, diff capture, and deterministic replay for TeX revisions.

Extracted from ``pipeline.tex`` to keep revision build orchestration separate
from patch-overlay persistence.
"""

from __future__ import annotations

import contextlib
import difflib
import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.core.fs import atomic_json
from texlate.pipeline.config import FIX_OVERLAY_EXTS, SENTINELS

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_TEX_PATCH_EXTS: Final[frozenset[str]] = frozenset({".tex", ".ltx", ".latex"})


def snapshot_sources(root: Path) -> dict[str, bytes]:
    """Read eligible TeX/support files under ``root`` into a ``{rel: bytes}`` map."""
    snap: dict[str, bytes] = {}
    for f in sorted(root.rglob("*"), key=lambda p: p.as_posix()):
        if not f.is_file() or f.is_symlink():
            continue
        rel = f.relative_to(root)
        if (len(rel.parts) > 1 and rel.parts[0].startswith("_")) or f.name in SENTINELS:
            continue
        if f.suffix.lower() not in FIX_OVERLAY_EXTS:
            continue
        with contextlib.suppress(OSError):
            snap[rel.as_posix()] = f.read_bytes()
    return snap


def _compute_text_hunks(before: str, after: str) -> list[dict[str, str]]:
    """Compute minimal verbatim ``(old, new)`` replacement hunks with context lines."""
    b_lines = before.splitlines(keepends=True)
    a_lines = after.splitlines(keepends=True)
    sm = difflib.SequenceMatcher(None, b_lines, a_lines, autojunk=False)
    hunks: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        ctx_lo = max(0, i1 - 1)
        ctx_hi = min(len(b_lines), i2 + 1)
        old_blk = "".join(b_lines[ctx_lo:ctx_hi])
        new_blk = (
            "".join(b_lines[ctx_lo:i1])
            + "".join(a_lines[j1:j2])
            + "".join(b_lines[i2:ctx_hi])
        )
        if old_blk and old_blk != new_blk:
            hunks.append({"old": old_blk, "new": new_blk})
    return hunks


def capture_fix_overlay(  # noqa: PLR0913 -- full overlay metadata
    pre_snapshot: Mapping[str, bytes],
    post_dir: Path,
    overlay_dir: Path,
    *,
    engine: str,
    engine_flags: Sequence[str] = (),
    actions: Sequence[dict[str, Any]] = (),
    explicit_rels: Sequence[str] = (),
) -> Path:
    """Diff ``post_dir`` against ``pre_snapshot`` and persist replayable ``fix-overlay/``."""
    post_snapshot = snapshot_sources(post_dir)
    added: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    patches: dict[str, list[dict[str, str]]] = {}

    files_root = overlay_dir / "files"
    if overlay_dir.exists():
        shutil.rmtree(overlay_dir)
    overlay_dir.mkdir(parents=True, exist_ok=True)

    candidate_rels = sorted(set(post_snapshot) | set(explicit_rels))
    for rel in candidate_rels:
        post_blob = post_snapshot.get(rel)
        if post_blob is None:
            p = post_dir / rel
            if p.is_file():
                post_blob = p.read_bytes()
            else:
                continue
        pre_blob = pre_snapshot.get(rel)
        if pre_blob is None:
            added.append(rel)
            dst = files_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(post_blob)
        elif post_blob != pre_blob:
            modified.append(rel)
            dst = files_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(post_blob)
            if Path(rel).suffix.lower() in _TEX_PATCH_EXTS:
                hunks = _compute_text_hunks(
                    pre_blob.decode("utf-8", errors="replace"),
                    post_blob.decode("utf-8", errors="replace"),
                )
                if hunks:
                    patches[rel] = hunks

    deleted = [rel for rel in sorted(pre_snapshot) if rel not in post_snapshot]

    manifest = {
        "version": 1,
        "engine": engine,
        "engine_flags": list(engine_flags),
        "added_files": added,
        "modified_files": modified,
        "deleted_files": deleted,
        "actions": list(actions),
    }
    atomic_json(overlay_dir / "manifest.json", manifest)
    if patches:
        atomic_json(overlay_dir / "patches.json", patches)
    return overlay_dir


def apply_fix_overlay(  # noqa: C901, PLR0912, PLR0915 -- deterministic replay stages
    overlay_dir: Path,
    target_dir: Path,
    *,
    spliced_rels: set[str] | None = None,
) -> dict[str, Any]:
    """Replay a captured ``fix-overlay/`` onto a fresh revision's ``zh/`` directory.

    - ``added_files`` are copied verbatim.
    - ``deleted_files`` are removed.
    - ``modified_files`` NOT in ``spliced_rels`` are copied verbatim.
    - ``modified_files`` IN ``spliced_rels`` replay non-overlapping text hunks from
      ``patches.json`` so newly retranslated chunks are preserved while preamble/macro
      fixes survive intact.
    """
    mpath = overlay_dir / "manifest.json"
    if not mpath.is_file():
        return {"applied_files": [], "applied_hunks": 0, "engine_flags": []}
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"applied_files": [], "applied_hunks": 0, "engine_flags": []}
    if not isinstance(manifest, dict):
        return {"applied_files": [], "applied_hunks": 0, "engine_flags": []}

    patches: dict[str, list[dict[str, str]]] = {}
    ppath = overlay_dir / "patches.json"
    if ppath.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            raw_p = json.loads(ppath.read_text(encoding="utf-8"))
            if isinstance(raw_p, dict):
                patches = raw_p

    files_root = overlay_dir / "files"
    target_r = target_dir.resolve()
    spliced = spliced_rels or set()
    applied_files: list[str] = []
    applied_hunks = 0

    def _safe_target(rel: str) -> Path | None:
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            return None
        cand = (target_dir / rel).resolve()
        return cand if cand.is_relative_to(target_r) else None

    for rel in manifest.get("deleted_files") or []:
        tgt = _safe_target(str(rel))
        if tgt is not None:
            tgt.unlink(missing_ok=True)

    for rel in manifest.get("added_files") or []:
        src = files_root / str(rel)
        tgt = _safe_target(str(rel))
        if src.is_file() and tgt is not None:
            tgt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, tgt)
            applied_files.append(str(rel))

    for rel_raw in manifest.get("modified_files") or []:
        rel = str(rel_raw)
        src = files_root / rel
        tgt = _safe_target(rel)
        if not src.is_file() or tgt is None:
            continue
        if rel not in spliced:
            tgt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, tgt)
            applied_files.append(rel)
            continue
        hunks = patches.get(rel) or []
        if not hunks or not tgt.is_file():
            continue
        text = tgt.read_text(encoding="utf-8", errors="replace")
        changed = False
        for h in hunks:
            old_blk = str(h.get("old") or "")
            new_blk = str(h.get("new") or "")
            if old_blk and text.count(old_blk) == 1:
                text = text.replace(old_blk, new_blk, 1)
                applied_hunks += 1
                changed = True
        if changed:
            tgt.write_text(text, encoding="utf-8", newline="")
            applied_files.append(rel)

    return {
        "applied_files": applied_files,
        "applied_hunks": applied_hunks,
        "engine_flags": list(manifest.get("engine_flags") or []),
    }


__all__ = [
    "apply_fix_overlay",
    "capture_fix_overlay",
    "snapshot_sources",
]
