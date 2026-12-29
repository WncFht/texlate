r"""4 条常青 Precheck 阶段规则（``compile/fix/precheck.py``）。"""

from __future__ import annotations

import io
import re
import tarfile
from typing import TYPE_CHECKING, Final

from texlate.compile.fix.helpers import rewrite_tree, safe_wdir_target
from texlate.compile.fix.slotrev import revert_file_slots
from texlate.compile.fix.types import FixActionResult, FixContext, FixRule
from texlate.compile.project.mask import visible_tex
from texlate.compile.project.prepare import iter_project_files
from texlate.core.texscan import BEGIN_DOC_RX, END_DOC_RX
from texlate.core.text import CJK_RX, apply_edits

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.compile.engine.base import Engine

__all__ = [
    "PRECHECK_RULES",
    "build_directive_harvest",
    "slot_arg_revert",
    "subfile_docclass_strip",
    "tar_blob_extract",
]

_NOT_APPLIED: Final = FixActionResult(applied=False)
_TAR_MAGIC_OFFSET: Final = 257
_TAR_MAX_MEMBERS: Final = 256
_TAR_MAX_MEMBER_BYTES: Final = 20 * 1024 * 1024
_TAR_MAX_TOTAL_BYTES: Final = 100 * 1024 * 1024
_DIRECTIVE_RX: Final = re.compile(
    r"(?im)^[ \t]*%+\s*(?:arara:|!\s*TEX\s+(?:program|TS-program|root|encoding|spellcheck)\b)[^\n]*"
)
_DOCCLASS_RX: Final = re.compile(r"\\documentclass\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}")


def _is_tar_blob(p: Path) -> bool:
    try:
        with p.open("rb") as fh:
            hdr = fh.read(512)
    except OSError:
        return False
    return (
        len(hdr) >= _TAR_MAGIC_OFFSET + 5
        and hdr[_TAR_MAGIC_OFFSET : _TAR_MAGIC_OFFSET + 5] == b"ustar"
    )


def _extract_tar_safely(
    blob: Path,
    wdir: Path,
    *,
    max_members: int = _TAR_MAX_MEMBERS,
    max_member_bytes: int = _TAR_MAX_MEMBER_BYTES,
    max_total_bytes: int = _TAR_MAX_TOTAL_BYTES,
) -> int:
    count = 0
    total_bytes = 0
    try:
        if blob.stat().st_size > max_total_bytes:
            return 0
        data = blob.read_bytes()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
            for member in tf.getmembers():
                if count >= max_members:
                    break
                if (
                    not member.isfile()
                    or member.size < 0
                    or member.size > max_member_bytes
                ):
                    continue
                if total_bytes + member.size > max_total_bytes:
                    break
                dest = safe_wdir_target(wdir, member.name)
                if dest is None or dest.exists():
                    continue
                src = tf.extractfile(member)
                if src is None:
                    continue
                cap = min(max_member_bytes, max_total_bytes - total_bytes)
                chunk = src.read(cap + 1)
                if len(chunk) > cap:
                    break
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(chunk)
                total_bytes += len(chunk)
                count += 1
    except (OSError, tarfile.TarError):
        return count
    return count


def tar_blob_extract(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """解包 arXiv 工作目录内误落为扩展名缺失/嵌套的 tar 包。"""
    _ = (eng, payload)
    extracted = 0
    for p in sorted(iter_project_files(ctx.wdir, None)):
        if p.suffix.lower() in {
            ".tex",
            ".pdf",
            ".png",
            ".jpg",
            ".jpeg",
            ".eps",
            ".bib",
        }:
            continue
        if _is_tar_blob(p):
            extracted += _extract_tar_safely(p, ctx.wdir)
    if extracted:
        ctx.invalidate()
        return FixActionResult(applied=True, detail=f"extracted {extracted} files")
    return _NOT_APPLIED


def _strip_subfile_docclass(text: str) -> str | None:
    vis = visible_tex(text)
    m_cls = _DOCCLASS_RX.search(vis)
    m_bgn = BEGIN_DOC_RX.search(vis)
    if m_cls is None or m_bgn is None:
        return None
    edits: list[tuple[int, int, str]] = [
        (m_cls.start(), m_bgn.end(), "% texlate: stripped subfile preamble\n")
    ]
    m_end = END_DOC_RX.search(vis, m_bgn.end())
    if m_end is not None:
        edits.append((m_end.start(), m_end.end(), "% texlate: stripped subfile end\n"))
    return apply_edits(text, edits)


def subfile_docclass_strip(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""被主文件 ``\input``/``\include`` 的子 ``.tex`` 若自带 ``\documentclass`` 则剥头尾。"""
    _ = (eng, payload)
    main = ctx.main_path().resolve()
    main_text = ctx.read(ctx.main_path()) or ""
    vis_main = visible_tex(main_text)
    if not re.search(r"\\(?:input|include|subfile)\s*\{", vis_main):
        return _NOT_APPLIED
    touched: list[str] = []
    for f in ctx.tex_files((".tex",)):
        if f.resolve() == main:
            continue
        rel_stem = f.relative_to(ctx.wdir).with_suffix("").as_posix()
        name_stem = f.stem
        if rel_stem not in vis_main and name_stem not in vis_main:
            continue
        t = ctx.read(f)
        if not t:
            continue
        new_t = _strip_subfile_docclass(t)
        if new_t is not None and new_t != t:
            ctx.write(f, new_t)
            touched.append(f.relative_to(ctx.wdir).as_posix())
    if touched:
        return FixActionResult(
            applied=True, detail=f"stripped subfile wrapper in {', '.join(touched[:5])}"
        )
    return _NOT_APPLIED


def slot_arg_revert(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """译文机位实参被误译为 CJK 时，对照只读 ``src_dir`` 逐站复原。"""
    _ = (eng, payload)
    if ctx.src_dir is None or not ctx.src_dir.is_dir():
        return _NOT_APPLIED
    total = 0
    touched: list[str] = []
    for f in ctx.tex_files((".tex", ".ltx")):
        zh = ctx.read(f)
        if not zh or CJK_RX.search(zh) is None:
            continue
        try:
            rel = f.relative_to(ctx.wdir)
        except ValueError:
            continue
        src_p = ctx.src_dir / rel
        if not src_p.is_file():
            continue
        src = src_p.read_text(encoding="utf-8", errors="replace")
        new_zh, n = revert_file_slots(src, zh)
        if n > 0 and new_zh != zh:
            ctx.write(f, new_zh)
            total += n
            touched.append(rel.as_posix())
    if total:
        return FixActionResult(
            applied=True,
            detail=f"reverted {total} machine slots in {', '.join(touched[:5])}",
        )
    return _NOT_APPLIED


def build_directive_harvest(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """采集并注释干扰自动引擎路由的 ``% !TEX`` / ``% arara:`` 魔法注释。"""
    _ = (eng, payload)
    n, files = rewrite_tree(
        ctx,
        _DIRECTIVE_RX,
        lambda m: "% texlate-harvested: " + m.group(0).lstrip("% \t"),
        exts=(".tex",),
        masked=False,
    )
    if n:
        ctx.advisories.append(
            f"harvested {n} build directives in {', '.join(files[:4])}"
        )
        return FixActionResult(applied=True, detail=f"harvested {n} directives")
    return _NOT_APPLIED


PRECHECK_RULES: Final[tuple[FixRule, ...]] = (
    FixRule(
        id="tar_blob_extract",
        phase="precheck",
        order=-1.0,
        categories=frozenset(),
        fn=tar_blob_extract,
    ),
    FixRule(
        id="subfile_docclass_strip",
        phase="precheck",
        order=-0.7,
        categories=frozenset(),
        fn=subfile_docclass_strip,
    ),
    FixRule(
        id="slot_arg_revert",
        phase="precheck",
        order=-0.4,
        categories=frozenset(),
        fn=slot_arg_revert,
    ),
    FixRule(
        id="build_directive_harvest",
        phase="precheck",
        order=5.0,
        categories=frozenset(),
        fn=build_directive_harvest,
    ),
)
