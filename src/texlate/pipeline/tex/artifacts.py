"""TeX 修订版物化与产物打包（``zh/``、``en.pdf``、``zh-src.zip``、``dual.json``、``seqpos.json``、``md.zip``）。"""

from __future__ import annotations

import asyncio
import logging
import shutil
import zipfile
from typing import TYPE_CHECKING, Any

from texlate.compile.align import (
    POS_EN_ATOMIC_HEADER,
    align_for_build,
    build_alignment,
)
from texlate.compile.bib import build_bib_json
from texlate.compile.fix.fixloop import run_fixloop
from texlate.compile.log.texlog import log_text_of, parse_comp_log
from texlate.compile.project.layout import inject_anchor_preamble
from texlate.compile.project.slot_audit import paired_slot_diff
from texlate.core.fs import atomic_json, copytree_asset_links, sha256_file
from texlate.core.models import normalize_kind
from texlate.latex.placeholder import PH_RX
from texlate.latex.reconstruct import (
    collect_math_marks,
    make_snippet_expander,
    reconstruct_doc,
    resolve_chunk_tlxs_groups,
    seq_mark_issues,
    splice_emit_issues,
    strip_seq_marks,
)
from texlate.latex.reconstruct.sent_mark import (
    compute_en_atomic_groups,
    expand_ph_map,
)
from texlate.pipeline.config import (
    SENTINELS,
    BuildArtifacts,
    PipelineCallbacks,
    chunk_db_id,
    dual_chunk_row,
    md_member_name,
    pdf_pages,
    zh_slot,
)
from texlate.pipeline.tex.base import (
    build_math_cache,
    collect_chunk_trans_and_sg,
    ph_frag_map_for_scans,
)
from texlate.pipeline.tex.candidate import candidate_write, publish_candidate
from texlate.pipeline.tex.logfix import err_signatures
from texlate.pipeline.tex.pdf_refs import copy_build_pdf, pdf_labels
from texlate.pipeline.tex.revision import save_revision

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from texlate.compile.engine import CompRes, Engine
    from texlate.latex.model import ScanResult
    from texlate.llm.protocol.prompts import PaperPromptPrefix

log = logging.getLogger(__name__)


def _en_died(res: CompRes) -> bool:
    return bool(res.has_pdf) and (
        bool(parse_comp_log(res).died_mid_doc)
        or res.killed_signal is not None
        or bool(res.timed_out)
    )


def _scrub_imbalanced_marks(rel: str, suffix: str, blob: bytes) -> bytes:
    if suffix != ".tex" or (b"TlxS" not in blob and b"TlxM" not in blob):
        return blob
    text = blob.decode("utf-8", errors="replace")
    issues = seq_mark_issues(text)
    if not issues:
        return blob
    log.warning("seq marks imbalanced in %s (%s); stripped", rel, "; ".join(issues))
    return strip_seq_marks(text).encode("utf-8")


def _resolve_math_map(
    rel: str,
    res: ScanResult,
    start: tuple[int, int] | None,
    file_math_maps: Mapping[str, Mapping[tuple[int, str], int]] | None,
    fallback_maps: Mapping[str, Mapping[tuple[int, str], int]],
) -> Mapping[tuple[int, str], int] | None:
    if start is None:
        return None
    if file_math_maps and rel in file_math_maps:
        return file_math_maps[rel]
    if rel in fallback_maps:
        return fallback_maps[rel]
    return collect_math_marks(res, mark_seq0=start[0], start_id=start[1])[1]


def splice_zh_tree(  # noqa: PLR0913 -- 显式传入拼接路径与开关
    base_dir: Path,
    zh_dir: Path,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    *,
    seq_marks: bool = True,
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None = None,
    file_math_starts: Mapping[str, tuple[int, int]] | None = None,
    file_math_maps: Mapping[str, Mapping[tuple[int, str], int]] | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> tuple[int, int, dict[str, dict[str, tuple[int, int]]]]:
    """复制不可变 ``base/`` 至 ``zh_dir``，按引擎无关安全锚点将译文拼接回源码。"""
    cb = callbacks or PipelineCallbacks()
    cb.check_cancelled()
    if zh_dir.exists():
        shutil.rmtree(zh_dir)
    copytree_asset_links(base_dir, zh_dir)

    math_maps: dict[str, dict[tuple[int, str], int]] = {}
    starts = (
        (file_math_starts or build_math_cache(scans, math_maps_out=math_maps)[0])
        if seq_marks
        else {}
    )
    n_files = 0
    leftover_ph = 0
    spans_by_file: dict[str, dict[str, tuple[int, int]]] = {}
    for rel, res in scans.items():
        cb.check_cancelled()
        cur0, _cur_mid = starts[rel] if seq_marks else (None, None)
        by_int, sg_by_int = collect_chunk_trans_and_sg(
            rel, res, translations, sent_groups
        )
        if not by_int:
            continue
        rec = reconstruct_doc(
            res,
            by_int,
            mark_seq0=cur0,
            math_map=_resolve_math_map(
                rel,
                res,
                starts[rel] if seq_marks else None,
                file_math_maps,
                math_maps,
            )
            if seq_marks
            else None,
            mark_moving=False,
            sent_groups=(sg_by_int or None) if seq_marks else None,
        )
        out, spans = rec.text, rec.chunk_spans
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
        cid_of = {c.id: chunk_db_id(rel, c.span.start, c.span.end) for c in res.chunks}
        spans_by_file[rel] = {
            cid_of[int_id]: sp for int_id, sp in spans.items() if int_id in cid_of
        }
        leftover_ph += len(PH_RX.findall(out))
        n_files += 1
    cb.log(f"splice: {n_files} files rewritten")
    return n_files, leftover_ph, spans_by_file


def _write_en_atomic_pos_header(out_en_pdf: Path) -> None:
    pos_path = out_en_pdf.with_suffix(".pos")
    if not pos_path.is_file():
        return
    raw_pos = pos_path.read_text(encoding="utf-8", errors="replace")
    if not raw_pos.startswith(POS_EN_ATOMIC_HEADER):
        pos_path.write_text(
            f"{POS_EN_ATOMIC_HEADER}\n{raw_pos}",
            encoding="utf-8",
            newline="",
        )


def compile_en_pdf(  # noqa: C901, PLR0913, PLR0917 -- 显式传入各构建路径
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
    deps_index: Any = None,  # noqa: ANN401 -- deps_index 透传底层探针，无静态协议依赖
    file_math_starts: Mapping[str, tuple[int, int]] | None = None,
    file_math_maps: Mapping[str, Mapping[tuple[int, str], int]] | None = None,
) -> tuple[Path | None, set[str]]:
    """基于不可变 ``base/`` 注入确定性按句单标与公式标并编译原文 ``en.pdf``（零译文依赖）。"""
    callbacks.check_cancelled()
    if en_work.exists():
        shutil.rmtree(en_work)
    copytree_asset_links(base_dir, en_work)

    if seq_marks and scans:
        math_maps: dict[str, dict[tuple[int, str], int]] = {}
        starts = file_math_starts or build_math_cache(scans, math_maps_out=math_maps)[0]
        n_marked = 0
        for rel, res in scans.items():
            if not res.chunks:
                continue
            cur0, _cur_mid = starts[rel]
            cur_map = _resolve_math_map(
                rel, res, starts[rel], file_math_maps, math_maps
            )
            try:
                out = reconstruct_doc(
                    res,
                    None,
                    mark_seq0=cur0,
                    math_map=cur_map,
                    mark_moving=False,
                    en_atomic_tlxs=True,
                    record_spans=False,
                ).text
            except Exception as e:  # noqa: BLE001 -- 单文件注锚失败降级原样编译，不阻断 en.pdf
                callbacks.log(f"seqmarks-en {rel} 注锚异常({e})——原样编译")
                continue
            if issues := seq_mark_issues(out):
                callbacks.log(f"seqmarks-en {rel} 失衡({'; '.join(issues)})——剥锚降级")
                out = strip_seq_marks(out)
            (en_work / rel).write_text(out, encoding="utf-8", newline="")
            n_marked += 1
        callbacks.log(f"seqmarks-en: {n_marked} files marked")
    if seq_marks:
        anchor_info = inject_anchor_preamble(en_work, main_rel)
        callbacks.log(f"seqmarks-en preamble: {anchor_info}")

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
    callbacks.check_cancelled()
    en_sigs = err_signatures(res)
    if (not res.has_pdf or _en_died(res)) and fixloop_on:
        fl = run_fixloop(
            en_work,
            eng,
            main_rel=main_rel,
            src_dir=base_dir,
            compile_timeout=timeout,
            should_cancel=callbacks.should_cancel,
        )
        if fl.res is not None:
            res = fl.res
    if _en_died(res):
        callbacks.warning("en_compile", "原文编译中断，已排除不完整的 PDF")
        return None, en_sigs
    if res.has_pdf and res.pdf is not None:
        copy_build_pdf(res.pdf, out_en_pdf, res)
        if seq_marks:
            _write_en_atomic_pos_header(out_en_pdf)
        return out_en_pdf, en_sigs
    fe = parse_comp_log(res).first_error
    err_msg = (fe.head if fe is not None else "") or res.stdout_tail[:120]
    callbacks.warning("en_compile", f"原文编译未出 pdf（{err_msg}）")
    return None, en_sigs


def zip_zh_sources(
    zh_dir: Path, zip_path: Path, *, should_cancel: Callable[[], bool] | None = None
) -> Path:
    """将 ``zh_dir`` 打包为 ``zh-src.zip``（跳过 .aux、哨兵文件与下划线辅助目录）。"""
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(zh_dir.rglob("*"), key=lambda p: p.as_posix()):
            if should_cancel is not None and should_cancel():
                raise asyncio.CancelledError
            if not f.is_file() or f.is_symlink():
                continue
            rel = f.relative_to(zh_dir)
            suffix = f.suffix.lower()
            if (
                suffix in (".aux", ".pos")
                or f.name in SENTINELS
                or (len(rel.parts) > 1 and rel.parts[0].startswith("_"))
            ):
                continue
            arcname = rel.as_posix()
            if suffix == ".tex":
                blob = _scrub_imbalanced_marks(arcname, suffix, f.read_bytes())
                zf.writestr(arcname, blob)
            else:
                zf.write(f, arcname)
    return zip_path


def _file_tlxs_expanders(
    rel: str,
    sres: ScanResult,
    zh_by_cid: Mapping[str, str],
    cache: dict[str, tuple[Callable[[str], str], Callable[[str], str] | None]],
    *,
    need_zh: bool,
) -> tuple[Callable[[str], str], Callable[[str], str] | None]:
    """按文件惰性缓存 ``make_snippet_expander``（``O(N)``，零私有导入）。"""
    en_fn, zh_fn = cache.get(rel, (None, None))
    if en_fn is None:
        en_fn = make_snippet_expander(sres)
    if need_zh and zh_fn is None:
        by_int, _ = collect_chunk_trans_and_sg(rel, sres, zh_by_cid, None)
        zh_fn = make_snippet_expander(sres, by_int)
    cache[rel] = (en_fn, zh_fn)
    return en_fn, (zh_fn if need_zh else None)


def _build_tlxs_sent_groups(
    chunk_rows: Sequence[Mapping[str, Any]],
    frag_of: Mapping[str, Mapping[str, str]],
    *,
    scans: Mapping[str, ScanResult] | None = None,
) -> dict[int, list[list[int]]]:
    """按与 ``core.py`` 同源的 ``resolve_chunk_tlxs_groups`` 计算安全句组偏移，保证 ``eo/zo`` 与 ``zh.pos`` ``sid`` 一一对应。"""
    zh_by_cid: dict[str, str] = {}
    files_with_ok: set[str] = set()
    for r in chunk_rows:
        if r.get("status") == "ok" and r.get("translation"):
            zh_by_cid[str(r["chunk_id"])] = str(r["translation"])
            files_with_ok.add(str(r.get("src_file") or ""))
    if not files_with_ok:
        return {}
    scan_map = scans or {}
    ctx_by_cid = {
        chunk_db_id(rel, c.span.start, c.span.end): (c.context or "")
        for rel, sres in scan_map.items()
        for c in sres.chunks
    }
    expander_cache: dict[
        str, tuple[Callable[[str], str], Callable[[str], str] | None]
    ] = {}
    out: dict[int, list[list[int]]] = {}
    for r in chunk_rows:
        rel = str(r.get("src_file") or "")
        seq_val = r.get("seq")
        if rel not in files_with_ok or not isinstance(seq_val, int):
            continue
        cid = str(r["chunk_id"])
        zh_s = zh_by_cid.get(cid)
        if rel in scan_map:
            expand_en, expand_zh = _file_tlxs_expanders(
                rel, scan_map[rel], zh_by_cid, expander_cache, need_zh=zh_s is not None
            )
        else:
            ph_map = frag_of.get(cid) or {}

            def _expand(seg: str, _ph: Mapping[str, str] = ph_map) -> str:
                return expand_ph_map(seg, _ph)

            expand_en, expand_zh = _expand, None if zh_s is None else _expand
        groups = resolve_chunk_tlxs_groups(
            str(r.get("src_text") or ""),
            zh_s,
            ctx_by_cid.get(cid, str(r.get("kind") or "para")),
            r.get("sent_groups"),
            seq_val,
            expand_en,
            expand_zh,
        )
        if groups:
            out[seq_val] = [[ea, eb, za, zb] for _sid, ea, eb, za, zb in groups]
    return out


def _build_en_atoms_override(
    chunk_rows: Sequence[Mapping[str, Any]],
    scans: Mapping[str, ScanResult],
) -> dict[int, list[tuple[int, int, int]]]:
    """仅为含嵌套 ``[[CHUNK_k]]`` 的极少数块持久化与 ``core.py`` 完全同源的原子句表。"""
    if not scans:
        return {}
    by_cid = {
        chunk_db_id(rel, c.span.start, c.span.end): (rel, sres, c)
        for rel, sres in scans.items()
        for c in sres.chunks
    }
    expanders: dict[str, Callable[[str], str]] = {}
    out: dict[int, list[tuple[int, int, int]]] = {}
    for r in chunk_rows:
        seq_val = r.get("seq")
        en_s = str(r.get("src_text") or "")
        if not isinstance(seq_val, int) or "[[CHUNK_" not in en_s:
            continue
        hit = by_cid.get(str(r["chunk_id"]))
        if hit is None:
            continue
        rel, sres, chunk = hit
        exp_fn = expanders.get(rel)
        if exp_fn is None:
            exp_fn = make_snippet_expander(sres)
            expanders[rel] = exp_fn
        atoms = compute_en_atomic_groups(
            en_s, normalize_kind(chunk.context), seq_val, exp_fn
        )
        if atoms:
            out[seq_val] = atoms
    return out


def build_dual_and_seqpos(  # noqa: PLR0913 -- 显式传入双语对齐构建参数
    build_dir: Path,
    *,
    en_pdf: Path | None,
    zh_pdf: Path | None,
    chunk_rows: Sequence[Mapping[str, Any]],
    scans: Mapping[str, ScanResult],
    zh_dir: Path,
    callbacks: PipelineCallbacks,
    math_entries: Sequence[tuple[int, int, str, int, str]] | None = None,
    ph_frag_map: Mapping[str, Mapping[str, str]] | None = None,
) -> tuple[Path, Path | None]:
    """在 ``build_dir`` 内生成 ``dual.json`` 并单遍预计算 ``seqpos.json`` 与 ``sentmap.json``。"""
    _ = zh_dir
    doc: dict[str, Any] = {"version": 1, "documents": {}, "chunks": []}
    en_sha: str | None = None
    zh_sha: str | None = None
    if en_pdf is not None and en_pdf.is_file():
        en_sha = sha256_file(en_pdf)
        doc["documents"]["original"] = {
            "version": en_sha,
            "pages": pdf_pages(en_pdf),
        }
    if zh_pdf is not None and zh_pdf.is_file():
        zh_sha = sha256_file(zh_pdf)
        doc["documents"]["translated"] = {
            "version": zh_sha,
            "pages": pdf_pages(zh_pdf),
        }
    doc["alignment"] = (
        build_alignment(
            en_pdf,
            zh_pdf,
            labels=(
                pdf_labels(en_pdf, str(doc["documents"]["original"]["version"])),
                pdf_labels(zh_pdf, str(doc["documents"]["translated"]["version"])),
            ),
        )
        if en_pdf is not None
        and en_pdf.is_file()
        and zh_pdf is not None
        and zh_pdf.is_file()
        else {"kind": "pages"}
    )
    frag_of = (
        ph_frag_map
        if ph_frag_map is not None
        else (ph_frag_map_for_scans(scans) if scans else {})
    )
    for r in chunk_rows:
        ch = dual_chunk_row(r)
        ph = frag_of.get(str(r["chunk_id"]))
        if ph:
            ch["ph"] = ph
        doc["chunks"].append(ch)
    dual_path = build_dir / "dual.json"
    atomic_json(dual_path, doc, compact=True)

    seqpos_path = build_dir / "seqpos.json"
    seqpos_out: Path | None = None
    if (
        en_pdf is not None
        and en_pdf.is_file()
        and zh_pdf is not None
        and zh_pdf.is_file()
    ):
        try:
            eff_maths = (
                math_entries
                if math_entries is not None
                else (build_math_cache(scans)[1] if scans else ())
            )
            sg_by_seq = _build_tlxs_sent_groups(chunk_rows, frag_of, scans=scans)
            atoms_override = _build_en_atoms_override(chunk_rows, scans)
            sp = align_for_build(
                en_pdf,
                zh_pdf,
                dual_path,
                seqpos_path,
                dual=doc,
                known_shas=(en_sha, zh_sha, None),
                math_entries=eff_maths or None,
                sent_groups_by_seq=sg_by_seq or None,
                en_atoms_override=atoms_override or None,
            )
            if sp is not None and seqpos_path.is_file():
                seqpos_out = seqpos_path
        except Exception as e:  # noqa: BLE001 -- seqpos 预计算失败不阻断产物发布
            callbacks.log(f"seqpos precompute failed: {e}")
    return dual_path, seqpos_out


def build_md_zip(
    build_dir: Path, chunk_rows: Sequence[Mapping[str, Any]]
) -> Path | None:
    """未产出 ``zh.pdf`` 时构建 Markdown 回退包 ``md.zip``。"""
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


async def package_and_publish(  # noqa: PLR0913 -- 修订版打包显式入参
    *,
    base_dir: Path,
    rev: int,
    engine: str,
    build_dir: Path,
    zh_dir: Path,
    en_pdf: Path | None,
    zh_pdf: Path | None,
    chunk_rows: Sequence[Mapping[str, Any]],
    scans: Mapping[str, ScanResult],
    callbacks: PipelineCallbacks,
    main_rel: str,
    target_lang: str,
    prefix: PaperPromptPrefix | None,
    parent_build_dir: Path | None = None,
    comp_res: CompRes | None = None,
    fix_overlay_dir: Path | None = None,
    math_entries: Sequence[tuple[int, int, str, int, str]] | None = None,
    ph_frag_map: Mapping[str, Mapping[str, str]] | None = None,
) -> BuildArtifacts:
    """打包、封存并发布单修订版产物（``zh-src.zip`` / ``compile.log`` / ``dual.json`` / ``seqpos.json`` / ``md.zip``）。"""
    await candidate_write(
        save_revision,
        build_dir,
        scans,
        chunk_rows,
        base_dir=base_dir,
        main_rel=main_rel,
        target_lang=target_lang,
        prefix=prefix,
        parent_build_dir=parent_build_dir,
    )
    zh_zip = await candidate_write(
        zip_zh_sources,
        zh_dir,
        build_dir / "zh-src.zip",
        should_cancel=callbacks.should_cancel,
    )
    compile_log: Path | None = None
    if comp_res is not None:
        compile_log = build_dir / "compile.log"
        compile_log.write_text(log_text_of(comp_res), encoding="utf-8", newline="")

    dual_path, seqpos_path = await candidate_write(
        build_dual_and_seqpos,
        build_dir,
        en_pdf=en_pdf,
        zh_pdf=zh_pdf,
        chunk_rows=chunk_rows,
        scans=scans,
        zh_dir=zh_dir,
        callbacks=callbacks,
        math_entries=math_entries,
        ph_frag_map=ph_frag_map,
    )
    try:
        await candidate_write(
            build_bib_json,
            build_dir / "bib.json",
            zh_dir=zh_dir,
            base_dir=base_dir,
            refs_json_paths=(
                build_dir / "zh.refs.json",
                build_dir / "en.refs.json",
            ),
            main_rel=main_rel,
        )
    except Exception as e:  # noqa: BLE001 -- 文献索引构建失败不阻断产物发布
        log.warning("bib.json build failed: %s", e)
    md_zip: Path | None = None
    if zh_pdf is None:
        md_zip = await candidate_write(build_md_zip, build_dir, chunk_rows)

    artifacts = BuildArtifacts(
        rev=rev,
        engine=engine,
        build_dir=build_dir,
        en_pdf=en_pdf,
        zh_pdf=zh_pdf,
        zh_src_zip=zh_zip,
        dual_json=dual_path,
        seqpos_json=seqpos_path,
        compile_log=compile_log,
        md_zip=md_zip,
        fix_overlay_dir=fix_overlay_dir,
    )
    publish_candidate(artifacts, callbacks)
    return artifacts


__all__ = [
    "build_dual_and_seqpos",
    "build_md_zip",
    "compile_en_pdf",
    "package_and_publish",
    "ph_frag_map_for_scans",
    "splice_zh_tree",
    "zip_zh_sources",
]
