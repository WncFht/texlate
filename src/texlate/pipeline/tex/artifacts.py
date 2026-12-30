"""TeX 修订版物化与产物打包（``zh/``、``en.pdf``、``zh-src.zip``、``dual.json``、``seqpos.json``、``md.zip``）。"""

from __future__ import annotations

import asyncio
import logging
import shutil
import zipfile
from typing import TYPE_CHECKING, Any

from texlate.compile.align import align_for_build, build_alignment
from texlate.compile.fix.fixloop import run_fixloop
from texlate.compile.log.judge import log_died_mid_doc, paired_slot_diff
from texlate.compile.log.texlog import log_text_of, parse_comp_log
from texlate.compile.project.layout import inject_anchor_preamble
from texlate.core.fs import atomic_json, copytree_asset_links, sha256_file
from texlate.latex.placeholder import PH_RX
from texlate.latex.reconstruct import (
    collect_math_marks,
    reconstruct,
    reconstruct_with_spans,
    seq_mark_issues,
    splice_emit_issues,
    strip_seq_marks,
)
from texlate.pipeline.chunks import chunk_to_in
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
from texlate.pipeline.tex.candidate import candidate_write, publish_candidate
from texlate.pipeline.tex.logfix import err_signatures
from texlate.pipeline.tex.pdf_refs import copy_build_pdf, pdf_labels
from texlate.pipeline.tex.revision import save_revision

if TYPE_CHECKING:
    import re
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from texlate.compile.engine import CompRes, Engine
    from texlate.latex.model import ScanResult
    from texlate.llm.protocol.prompts import PaperPromptPrefix

log = logging.getLogger(__name__)


def _en_died(res: CompRes) -> bool:
    return bool(res.has_pdf) and (
        bool(log_died_mid_doc(log_text_of(res)))
        or res.killed_signal is not None
        or bool(res.timed_out)
    )


def _scrub_imbalanced_marks(rel: str, suffix: str, blob: bytes) -> bytes:
    if suffix != ".tex" or (
        b"TLXC" not in blob and b"TlxS" not in blob and b"TlxM" not in blob
    ):
        return blob
    text = blob.decode("utf-8", errors="replace")
    issues = seq_mark_issues(text)
    if not issues:
        return blob
    log.warning("seq marks imbalanced in %s (%s); stripped", rel, "; ".join(issues))
    return strip_seq_marks(text).encode("utf-8")


def ph_frag_map_for_scans(scans: Mapping[str, ScanResult]) -> dict[str, dict[str, str]]:
    """为已解析的 ``scans`` 构建 ``chunk_db_id -> ph_fragments`` 映射。"""
    frag_of: dict[str, dict[str, str]] = {}
    for rel, res in scans.items():
        for c in res.chunks:
            cid = chunk_db_id(rel, c.span.start, c.span.end)
            ci = chunk_to_in(c, chunk_id=cid, ph_map=res.ph_map)
            if ci.ph_fragments:
                frag_of[cid] = ci.ph_fragments
    return frag_of


def _collect_chunk_trans_and_sg(
    rel: str,
    res: ScanResult,
    translations: Mapping[str, str] | None,
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None,
) -> tuple[dict[int, str], dict[int, Sequence[Sequence[int]] | None]]:
    by_int: dict[int, str] = {}
    sg_by_int: dict[int, Sequence[Sequence[int]] | None] = {}
    if translations is None:
        return by_int, sg_by_int
    for c in res.chunks:
        cid = chunk_db_id(rel, c.span.start, c.span.end)
        zh = translations.get(cid)
        if zh is not None:
            by_int[c.id] = zh
            if sent_groups is not None and cid in sent_groups:
                sg_by_int[c.id] = sent_groups[cid]
    return by_int, sg_by_int


def splice_zh_tree(  # noqa: PLR0913 -- 显式传入拼接路径与开关
    base_dir: Path,
    zh_dir: Path,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    *,
    seq_marks: bool = True,
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> tuple[int, int, dict[int, dict[int, tuple[int, int]]]]:
    """复制不可变 ``base/`` 至 ``zh_dir``，按引擎无关安全锚点将译文拼接回源码。"""
    cb = callbacks or PipelineCallbacks()
    cb.check_cancelled()
    if zh_dir.exists():
        shutil.rmtree(zh_dir)
    copytree_asset_links(base_dir, zh_dir)

    n_files = 0
    leftover_ph = 0
    spans_by_fidx: dict[int, dict[int, tuple[int, int]]] = {}
    seq0 = 0
    next_mid = 1
    for fidx, (rel, res) in enumerate(scans.items()):
        cb.check_cancelled()
        cur0 = seq0
        seq0 += len(res.chunks)
        cur_mid = next_mid
        _m_entries, _m_map, next_mid = collect_math_marks(
            res, mark_seq0=cur0, start_id=cur_mid
        )
        by_int, sg_by_int = _collect_chunk_trans_and_sg(
            rel, res, translations, sent_groups
        )
        if not by_int:
            continue
        out, spans = reconstruct_with_spans(
            res,
            by_int,
            mark_seq0=cur0 if seq_marks else None,
            mark_moving=False,
            sent_groups=(sg_by_int or None) if seq_marks else None,
            math_id_start=cur_mid if seq_marks else None,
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
    cb.log(f"splice: {n_files} files rewritten")
    return n_files, leftover_ph, spans_by_fidx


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
    translations: Mapping[str, str] | None = None,
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None = None,
) -> tuple[Path | None, set[str]]:
    """基于不可变 ``base/`` 注入引擎无关安全锚点并编译原文 ``en.pdf``。"""
    callbacks.check_cancelled()
    if en_work.exists():
        shutil.rmtree(en_work)
    copytree_asset_links(base_dir, en_work)

    if seq_marks and scans:
        seq0 = 0
        next_mid = 1
        n_marked = 0
        for rel, res in scans.items():
            cur0 = seq0
            seq0 += len(res.chunks)
            cur_mid = next_mid
            _m_entries, _m_map, next_mid = collect_math_marks(
                res, mark_seq0=cur0, start_id=cur_mid
            )
            if not res.chunks:
                continue
            zh_by_int, sg_by_int = _collect_chunk_trans_and_sg(
                rel, res, translations, sent_groups
            )
            try:
                out = reconstruct(
                    res,
                    None,
                    mark_seq0=cur0,
                    mark_moving=False,
                    sent_groups=sg_by_int or None,
                    tlxs_translations=zh_by_int if sg_by_int else None,
                    math_id_start=cur_mid,
                )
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


def _build_tlxs_sent_groups(
    chunk_rows: Sequence[Mapping[str, Any]],
    frag_of: Mapping[str, Mapping[str, str]],
) -> dict[int, list[list[int]]]:
    """按注标期同源规则计算安全句组偏移，保证 ``geomap v2`` 的 ``eo/zo`` 与 ``sid`` 对齐。"""
    from texlate.core.models import PH_RX  # noqa: PLC0415 -- 仅构图期按需展开占位符
    from texlate.latex.reconstruct.sent_mark import (  # noqa: PLC0415 -- 对齐注标期句组表
        compute_tlxs_groups,
    )

    out: dict[int, list[list[int]]] = {}
    for r in chunk_rows:
        seq_val = r.get("seq")
        if not isinstance(seq_val, int):
            continue
        en_s = str(r.get("src_text") or "")
        zh_s = str(r.get("translation") or "") if r.get("status") == "ok" else ""
        if not en_s or not zh_s:
            continue
        ph_map = frag_of.get(str(r["chunk_id"])) or {}

        def _expand(seg: str, _ph: Mapping[str, str] = ph_map) -> str:
            rem = len(_ph) * 2 + 16

            def _sub(text: str, seen: frozenset[str]) -> str:
                def _repl(m: re.Match[str]) -> str:
                    nonlocal rem
                    tok = m.group(0)
                    if rem <= 0 or tok in seen or tok not in _ph:
                        return tok
                    rem -= 1
                    return _sub(_ph[tok], seen | {tok})

                return PH_RX.sub(_repl, text)

            return _sub(seg, frozenset())

        groups = compute_tlxs_groups(
            en_s, zh_s, r.get("sent_groups"), seq_val, _expand, _expand
        )
        if groups:
            out[seq_val] = [[ea, eb, za, zb] for _sid, ea, eb, za, zb in groups]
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
) -> tuple[Path, Path | None]:
    """在 ``build_dir`` 内生成 ``dual.json`` 并单遍预计算 ``seqpos.json`` 与 ``sentmap.json``。"""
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
    frag_of = ph_frag_map_for_scans(scans) if scans else {}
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
            math_entries: list[tuple[int, int, str, int, str]] = []
            seq0 = 0
            next_mid = 1
            for res in scans.values():
                entries, _m_map, next_mid = collect_math_marks(
                    res, mark_seq0=seq0, start_id=next_mid
                )
                math_entries.extend(m.as_row() for m in entries)
                seq0 += len(res.chunks)
            sg_by_seq = _build_tlxs_sent_groups(chunk_rows, frag_of)
            sp = align_for_build(
                en_pdf,
                zh_pdf,
                dual_path,
                seqpos_path,
                dual=doc,
                source_root=zh_dir,
                known_shas=(en_sha, zh_sha, None),
                math_entries=math_entries or None,
                sent_groups_by_seq=sg_by_seq or None,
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
    )
    md_zip: Path | None = None
    if zh_pdf is None:
        md_zip = await candidate_write(build_md_zip, build_dir, chunk_rows)

    files_map: dict[str, Path] = {"zh_src_zip": zh_zip, "dual_json": dual_path}
    if en_pdf is not None:
        files_map["en_pdf"] = en_pdf
    if zh_pdf is not None:
        files_map["zh_pdf"] = zh_pdf
    if compile_log is not None:
        files_map["compile_log"] = compile_log
    if md_zip is not None:
        files_map["md_zip"] = md_zip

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
        files=files_map,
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
