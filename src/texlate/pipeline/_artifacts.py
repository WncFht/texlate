"""TeX revision materialization and artifact packaging helpers.

Extracted from ``pipeline.tex``: splicing translated chunks into ``zh/``,
compiling ``en.pdf`` from immutable ``base/``, packaging ``zh-src.zip``,
generating ``dual.json``/``seqpos.json``, and fallback ``md.zip``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import zipfile
from typing import TYPE_CHECKING, Any

from texlate.compile.align import build_alignment, seqpos_for_build
from texlate.compile.fixloop import run_fixloop
from texlate.compile.judge import log_died_mid_doc, paired_slot_diff
from texlate.core.fs import atomic_json
from texlate.core.texlog import log_text_of, parse_comp_log
from texlate.latex.placeholder import PH_RX
from texlate.latex.reconstruct import (
    AnchorStyle,
    reconstruct,
    reconstruct_with_spans,
    seq_mark_issues,
    splice_emit_issues,
    strip_seq_marks,
)
from texlate.pipeline.config import (
    SENTINELS,
    PipelineCallbacks,
    chunk_db_id,
    dual_chunk_row,
    md_member_name,
    pdf_pages,
    zh_slot,
)
from texlate.pipeline.logfix import err_signatures
from texlate.xlat.pipeline import chunk_to_in

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from texlate.compile.engine import CompRes, Engine
    from texlate.latex.model import ScanResult

log = logging.getLogger(__name__)


def _check_cancelled(cb: PipelineCallbacks) -> None:
    if cb.cancelled():
        raise asyncio.CancelledError


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _en_died(res: CompRes) -> bool:
    return bool(res.has_pdf) and (
        bool(log_died_mid_doc(log_text_of(res)))
        or res.killed_signal is not None
        or bool(res.timed_out)
    )


def _scrub_imbalanced_marks(rel: str, suffix: str, blob: bytes) -> bytes:
    if suffix != ".tex" or b"TLXC" not in blob:
        return blob
    text = blob.decode("utf-8", errors="replace")
    issues = seq_mark_issues(text)
    if not issues:
        return blob
    log.warning("seq marks imbalanced in %s (%s); stripped", rel, "; ".join(issues))
    return strip_seq_marks(text).encode("utf-8")


def ph_frag_map_for_scans(scans: Mapping[str, ScanResult]) -> dict[str, dict[str, str]]:
    """Build ``chunk_db_id -> ph_fragments`` across parsed ``scans``."""
    frag_of: dict[str, dict[str, str]] = {}
    for rel, res in scans.items():
        for c in res.chunks:
            cid = chunk_db_id(rel, c.span.start, c.span.end)
            ci = chunk_to_in(c, chunk_id=cid, ph_map=res.ph_map)
            if ci.ph_fragments:
                frag_of[cid] = ci.ph_fragments
    return frag_of


def splice_zh_tree(  # noqa: PLR0913
    base_dir: Path,
    zh_dir: Path,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    *,
    mark_style: AnchorStyle = "pdfliteral",
    seq_marks: bool = True,
    callbacks: PipelineCallbacks | None = None,
) -> tuple[int, int, dict[int, dict[int, tuple[int, int]]]]:
    """Copy immutable ``base/`` -> ``zh_dir`` and splice translated chunks with engine anchors."""
    cb = callbacks or PipelineCallbacks()
    _check_cancelled(cb)
    if zh_dir.exists():
        shutil.rmtree(zh_dir)
    shutil.copytree(base_dir, zh_dir)

    n_files = 0
    leftover_ph = 0
    spans_by_fidx: dict[int, dict[int, tuple[int, int]]] = {}
    seq0 = 0
    for fidx, (rel, res) in enumerate(scans.items()):
        _check_cancelled(cb)
        cur0 = seq0
        seq0 += len(res.chunks)
        by_int: dict[int, str] = {}
        for c in res.chunks:
            cid = chunk_db_id(rel, c.span.start, c.span.end)
            zh = translations.get(cid)
            if zh is not None:
                by_int[c.id] = zh
        if not by_int:
            continue
        out, spans = reconstruct_with_spans(
            res,
            by_int,
            mark_seq0=cur0 if seq_marks else None,
            mark_moving=seq_marks,
            mark_style=mark_style,
        )
        if seq_marks and (issues := seq_mark_issues(out)):
            cb.log(f"seqmarks {rel} 失衡({'; '.join(issues)})——剥锚降级")
            out = strip_seq_marks(out)
            spans = {}
        if notes := paired_slot_diff(res.vtex, out, rel):
            cb.log(f"slotdiff {rel}: {'; '.join(notes)}")
        if emit_notes := splice_emit_issues(res.vtex, out, by_int, rel):
            msg = f"splice_emit {rel}: {'; '.join(emit_notes)}"
            cb.log(msg)
            cb.warning("splice_emit", msg)
        (zh_dir / rel).write_text(out, encoding="utf-8", newline="")
        spans_by_fidx[fidx] = spans
        leftover_ph += len(PH_RX.findall(out))
        n_files += 1
    cb.log(f"splice: {n_files} files rewritten (style={mark_style})")
    return n_files, leftover_ph, spans_by_fidx


def compile_en_pdf(  # noqa: C901, PLR0913, PLR0917 -- explicit build paths
    base_dir: Path,
    en_work: Path,
    out_en_pdf: Path,
    main_rel: str,
    eng: Engine,
    scans: Mapping[str, ScanResult],
    *,
    seq_marks: bool,
    timeout: float,
    fixloop_on: bool,
    callbacks: PipelineCallbacks,
    probe_fn: Callable[..., Any],
    deps_index: Any = None,  # noqa: ANN401
) -> tuple[Path | None, set[str]]:
    """Compile ``en.pdf`` from immutable ``base/`` with engine-specific identity anchors."""
    _check_cancelled(callbacks)
    if en_work.exists():
        shutil.rmtree(en_work)
    shutil.copytree(base_dir, en_work)

    if seq_marks and scans:
        seq0 = 0
        n_marked = 0
        for rel, res in scans.items():
            cur0 = seq0
            seq0 += len(res.chunks)
            if not res.chunks:
                continue
            en_mark_style: AnchorStyle = (
                "xdvipdfmx"
                if getattr(eng, "mark_style", "pdfliteral") == "xdvipdfmx"
                else "pdfliteral"
            )
            try:
                out = reconstruct(
                    res,
                    None,
                    mark_seq0=cur0,
                    mark_moving=True,
                    mark_style=en_mark_style,
                )
            except Exception as e:  # noqa: BLE001
                callbacks.log(f"seqmarks-en {rel} 注锚异常({e})——原样编译")
                continue
            if issues := seq_mark_issues(out):
                callbacks.log(f"seqmarks-en {rel} 失衡({'; '.join(issues)})——剥锚降级")
                out = strip_seq_marks(out)
            (en_work / rel).write_text(out, encoding="utf-8", newline="")
            n_marked += 1
        callbacks.log(f"seqmarks-en: {n_marked} files marked")

    probe_rep = probe_fn(
        en_work,
        main_rel,
        callbacks,
        engine_name=getattr(eng, "name", ""),
        deps_index=deps_index,
    )
    probe_flags = [str(f) for f in (probe_rep.flags if probe_rep else [])]
    res = eng.compile(
        en_work,
        main_rel,
        timeout=timeout,
        sandbox=True,
        flags=probe_flags or None,
        should_cancel=callbacks.should_cancel,
    )
    _check_cancelled(callbacks)
    en_sigs = err_signatures(res)
    if (not res.has_pdf or _en_died(res)) and fixloop_on:
        fl = run_fixloop(
            en_work,
            eng,
            main_rel=main_rel,
            src_dir=base_dir,
            expect_cjk=False,
            compile_timeout=timeout,
            should_cancel=callbacks.should_cancel,
        )
        if fl.res is not None:
            res = fl.res
    if res.has_pdf and res.pdf is not None:
        shutil.copyfile(res.pdf, out_en_pdf)
        if _en_died(res):
            callbacks.warning(
                "en_compile",
                "原文编译中途死亡，en.pdf 为截断残件（fixloop 未救回）",
            )
        return out_en_pdf, en_sigs
    fe = parse_comp_log(res).first_error
    err_msg = (fe.head if fe is not None else "") or res.stdout_tail[:120]
    callbacks.warning("en_compile", f"原文编译未出 pdf（{err_msg}）")
    return None, en_sigs


def zip_zh_sources(
    zh_dir: Path, zip_path: Path, *, should_cancel: Callable[[], bool] | None = None
) -> Path:
    """Package ``zh_dir`` into ``zh-src.zip`` (excluding sentinels and aux build dirs)."""
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(zh_dir.rglob("*"), key=lambda p: p.as_posix()):
            if should_cancel is not None and should_cancel():
                raise asyncio.CancelledError
            if not f.is_file() or f.is_symlink():
                continue
            rel = f.relative_to(zh_dir)
            if f.name in SENTINELS or (
                len(rel.parts) > 1 and rel.parts[0].startswith("_")
            ):
                continue
            blob = _scrub_imbalanced_marks(
                rel.as_posix(), f.suffix.lower(), f.read_bytes()
            )
            zf.writestr(rel.as_posix(), blob)
    return zip_path


def build_dual_and_seqpos(  # noqa: PLR0913
    build_dir: Path,
    *,
    en_pdf: Path | None,
    zh_pdf: Path | None,
    chunk_rows: Sequence[Mapping[str, Any]],
    scans: Mapping[str, ScanResult],
    zh_dir: Path,
    callbacks: PipelineCallbacks,
) -> tuple[Path, Path | None]:
    """Write ``dual.json`` and precompute ``seqpos.json`` inside ``build_dir``."""
    doc: dict[str, Any] = {"version": 1, "documents": {}, "chunks": []}
    if en_pdf is not None and en_pdf.is_file():
        doc["documents"]["original"] = {
            "version": _file_sha256(en_pdf),
            "pages": pdf_pages(en_pdf),
        }
    if zh_pdf is not None and zh_pdf.is_file():
        doc["documents"]["translated"] = {
            "version": _file_sha256(zh_pdf),
            "pages": pdf_pages(zh_pdf),
        }
    doc["alignment"] = (
        build_alignment(en_pdf, zh_pdf)
        if en_pdf is not None
        and en_pdf.is_file()
        and zh_pdf is not None
        and zh_pdf.is_file()
        else {"kind": "pages"}
    )
    frag_of = ph_frag_map_for_scans(scans) if scans else {}
    for r in chunk_rows:
        ch = dual_chunk_row(r)
        ph = frag_of.get(str(r["chunk_id"]))
        if ph:
            ch["ph"] = ph
        doc["chunks"].append(ch)
    dual_path = build_dir / "dual.json"
    atomic_json(dual_path, doc)

    seqpos_path = build_dir / "seqpos.json"
    seqpos_out: Path | None = None
    if (
        en_pdf is not None
        and en_pdf.is_file()
        and zh_pdf is not None
        and zh_pdf.is_file()
    ):
        try:
            sp = seqpos_for_build(
                en_pdf,
                zh_pdf,
                dual_path,
                seqpos_path,
                dual=doc,
                source_root=zh_dir,
            )
            if sp is not None and seqpos_path.is_file():
                seqpos_out = seqpos_path
        except Exception as e:  # noqa: BLE001
            callbacks.log(f"seqpos precompute failed: {e}")
    return dual_path, seqpos_out


def build_md_zip(
    build_dir: Path, chunk_rows: Sequence[Mapping[str, Any]]
) -> Path | None:
    """Build fallback ``md.zip`` when no ``zh.pdf`` was produced."""
    if not chunk_rows or not any(zh_slot(r) for r in chunk_rows):
        return None
    by_file: dict[str, list[Mapping[str, Any]]] = {}
    for r in chunk_rows:
        by_file.setdefault(str(r["src_file"]), []).append(r)
    seen: set[str] = set()
    md_path = build_dir / "md.zip"
    with zipfile.ZipFile(md_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for src_file in sorted(by_file):
            parts = [
                f"<!-- chunk:{r['seq']} kind:{r['kind']} -->\n\n"
                f"{r['src_text']}\n\n---\n\n"
                f"{zh_slot(r)}\n"
                for r in sorted(by_file[src_file], key=lambda x: int(x["seq"]))
            ]
            zf.writestr(md_member_name(src_file, seen), "\n".join(parts))
    return md_path


__all__ = [
    "build_dual_and_seqpos",
    "build_md_zip",
    "compile_en_pdf",
    "ph_frag_map_for_scans",
    "splice_zh_tree",
    "zip_zh_sources",
]
