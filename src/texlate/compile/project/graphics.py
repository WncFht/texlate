r"""Ghostscript EPS/PS → PDF 预转换与引用后缀剥除。"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Final

from texlate.compile.contracts import PS_CONVERT_EXTS, visible_tex
from texlate.compile.project.transcode import (
    PS_GRAPHIC_SUFFIXES,
    iter_project_files,
    read_tex_safe,
)
from texlate.core.fs import safe_is_file, safe_resolve
from texlate.core.sandbox import child_env, find_tool, run_process
from texlate.core.text import apply_edits

log = logging.getLogger(__name__)

__all__ = ["preconvert_eps_ps"]

_INCGFX_PS_RX: Final = re.compile(
    r"\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)*\{([^{}\n]+?\.(?:eps|ps|epsf|epsi))\}",
    re.IGNORECASE,
)


def _convert_ps_to_pdf(
    gs: str,
    root: Path,
    item: tuple[Path, Path, Path],
    *,
    env: dict[str, str],
    timeout_per_file: float,
) -> tuple[bool, str | None, Path]:
    src, dst, dst_key = item
    fd, tmp_name = tempfile.mkstemp(
        dir=src.parent, prefix=f".{src.stem}.", suffix=".pdf.tmp"
    )
    os.close(fd)
    tmp_pdf = Path(tmp_name)
    moved = False
    try:
        rc, _out_s, _sec, to = run_process(
            [
                gs,
                "-dSAFER",
                "-dBATCH",
                "-dNOPAUSE",
                "-dEPSCrop",
                "-sDEVICE=pdfwrite",
                f"-sOutputFile={tmp_pdf}",
                str(src),
            ],
            cwd=src.parent,
            env=env,
            timeout=timeout_per_file,
        )
        if rc == 0 and not to and tmp_pdf.is_file() and tmp_pdf.stat().st_size > 0:
            tmp_pdf.replace(dst)
            moved = True
            return True, None, dst_key
        return False, src.relative_to(root).as_posix(), dst_key
    except OSError:
        return False, src.relative_to(root).as_posix(), dst_key
    finally:
        if not moved:
            with contextlib.suppress(OSError):
                tmp_pdf.unlink(missing_ok=True)


def _collect_ps_candidates(
    root: Path,
) -> tuple[list[tuple[Path, Path, Path]], set[Path]]:
    """按目标 ``.pdf`` 去重收集待转换 EPS/PS 清单与已存在 PDF 集合。"""
    converted_stems: set[Path] = set()
    seen_dsts: set[Path] = set()
    candidates: list[tuple[Path, Path, Path]] = []
    for src in sorted(iter_project_files(root, PS_CONVERT_EXTS)):
        dst = src.with_suffix(".pdf")
        dst_key = dst.resolve()
        # 按目标 .pdf 去重，防止同目录 fig.eps + fig.ps 并发竞争写同一输出
        if dst_key in seen_dsts:
            continue
        seen_dsts.add(dst_key)
        if dst.is_file() and dst.stat().st_size > 0:
            converted_stems.add(dst_key)
            continue
        candidates.append((src, dst, dst_key))
    return candidates, converted_stems


def _matches_converted_pdf(
    root_res: Path,
    bases: tuple[Path, Path],
    ref_path: Path,
    converted_pdfs: set[Path],
) -> bool:
    if (
        ref_path.is_absolute()
        or ".." in ref_path.parts
        or ref_path.suffix.lower() not in PS_GRAPHIC_SUFFIXES
    ):
        return False
    for base_dir in bases:
        cand = safe_resolve((base_dir / ref_path).with_suffix(".pdf"))
        if (
            cand is not None
            and cand.is_relative_to(root_res)
            and safe_is_file(cand)
            and cand in converted_pdfs
        ):
            return True
    return False


def _strip_converted_ps_exts(root: Path, converted_pdfs: set[Path]) -> int:
    if not converted_pdfs:
        return 0
    root_res = safe_resolve(root)
    if root_res is None:
        return 0
    rewritten = 0
    for tex_path in iter_project_files(root, {".tex", ".ltx", ".sty"}):
        text = read_tex_safe(tex_path)
        if text is None:
            continue
        vis = visible_tex(text)
        bases = (tex_path.parent, root)
        edits = [
            (m.start(1), m.end(1), raw_ref[: -len(ref_path.suffix)])
            for m in _INCGFX_PS_RX.finditer(vis)
            for raw_ref in (text[m.start(1) : m.end(1)],)
            for ref_path in (Path(raw_ref),)
            if _matches_converted_pdf(root_res, bases, ref_path, converted_pdfs)
        ]
        if edits:
            new_text = apply_edits(text, edits, preserve_lines=True)
            if new_text != text:
                with contextlib.suppress(OSError):
                    tex_path.write_text(new_text, encoding="utf-8", newline="")
                    rewritten += len(edits)
    return rewritten


def preconvert_eps_ps(
    root: Path,
    *,
    env: dict[str, str] | None = None,
    timeout_per_file: float = 30.0,
) -> dict[str, object]:
    """沙箱外用宿主机 Ghostscript 预转工程内 ``.eps/.ps/.epsf/.epsi`` → 同目录 ``.pdf``。"""
    gs = find_tool("gs")
    if gs is None:
        log.warning("Ghostscript (gs) 缺席，跳过 EPS/PS 预转换")
        return {
            "skipped": "no_gs",
            "converted": 0,
            "failed": [],
            "rewritten_refs": 0,
        }
    candidates, converted_stems = _collect_ps_candidates(root)
    gs_env = child_env({"buf_size": "8000000"}) if env is None else env

    def _run(item: tuple[Path, Path, Path]) -> tuple[bool, str | None, Path]:
        return _convert_ps_to_pdf(
            gs, root, item, env=gs_env, timeout_per_file=timeout_per_file
        )

    if len(candidates) <= 1:
        results = [_run(item) for item in candidates]
    else:
        max_workers = min(4, os.cpu_count() or 2)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(_run, candidates))

    converted = 0
    failed: list[str] = []
    for ok, err_rel, dst_key in results:
        if ok:
            converted += 1
            converted_stems.add(dst_key)
        elif err_rel is not None:
            failed.append(err_rel)

    rewritten_refs = _strip_converted_ps_exts(root, converted_stems)
    return {
        "converted": converted,
        "failed": failed,
        "rewritten_refs": rewritten_refs,
    }
