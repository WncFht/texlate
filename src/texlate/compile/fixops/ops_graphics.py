r"""循环修复算子：图形资源路径、格式转换与 PDF 资产清洗（``compile/fixops/ops_graphics.py``）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.fixops._helpers import (
    rewrite_tree,
    run_tool_in_wdir,
)
from texlate.compile.fixops.ops_fs import (
    _NOT_APPLIED,
    _copy_into,
    _find_by_name,
    _ok,
    _res,
)
from texlate.compile.prepare import iter_project_files
from texlate.core.sandbox import find_tool

if TYPE_CHECKING:
    from texlate.compile.engine.base import Engine
    from texlate.compile.fixops.types import FixActionResult, FixContext

_GRAPHIC_EXTS: Final = (
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".eps",
    ".ps",
    ".epsf",
    ".epsi",
)
_PS_EXTS: Final = frozenset({".eps", ".ps", ".epsf", ".epsi"})
_INCGFX_RX: Final = re.compile(
    r"(\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)*)\{([^{}\n]+)\}"
)


# ================================================================ D. 图形资源
def eps_converted_alias(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """树内有 ``X-eps-converted-to.pdf`` → 落位为缺失图 ``X.pdf``。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    stem = Path(payload.replace("\\", "/")).with_suffix("")
    for p in iter_project_files(ctx.wdir, {".pdf"}):
        if p.name == f"{stem.name}-eps-converted-to.pdf":
            rel = stem.with_suffix(".pdf").as_posix()
            if _copy_into(ctx, p, rel):
                return _ok(f"aliased {p.name} -> {rel}")
    return _NOT_APPLIED


def _strip_graphic_ext(ctx: FixContext, stem_name: str, exts: frozenset[str]) -> int:
    def _repl(m: re.Match[str]) -> str:
        ref = m.group(2)
        p = Path(ref)
        if p.stem == stem_name and p.suffix.lower() in exts:
            return f"{m.group(1)}{{{ref[: -len(p.suffix)]}}}"
        return m.group(0)

    n, _files = rewrite_tree(ctx, _INCGFX_RX, _repl, exts=(".tex", ".ltx", ".sty"))
    return n


def graphic_ext_relax(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""``X.eps`` 缺失但同名 ``.pdf/.png/.jpg`` 在场 → 去掉 ``\includegraphics`` 后缀。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    p = Path(payload.replace("\\", "/"))
    if p.suffix.lower() not in _PS_EXTS:
        return _NOT_APPLIED
    sib = [
        q
        for q in iter_project_files(ctx.wdir, {".pdf", ".png", ".jpg", ".jpeg"})
        if q.stem == p.stem
    ]
    if not sib:
        return _NOT_APPLIED
    n = _strip_graphic_ext(ctx, p.stem, _PS_EXTS)
    return _res(n > 0, f"relaxed {n} graphic ext refs for {p.stem}")


def eps_to_pdf(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    """``ps_image`` → 宿主机 ``gs`` 预转 EPS/PS 为 PDF 并剥引用后缀。"""
    _ = (eng, payload)
    from texlate.compile.engine.hjfy import HjfyPdflatexEngine  # noqa: PLC0415

    info = HjfyPdflatexEngine().preconvert_eps_ps(ctx.wdir)
    raw_conv = info.get("converted", 0)
    raw_refs = info.get("rewritten_refs", 0)
    conv = raw_conv if isinstance(raw_conv, int) else 0
    refs = raw_refs if isinstance(raw_refs, int) else 0
    ctx.invalidate()
    return _res(conv + refs > 0, f"gs converted {conv}, rewrote {refs} refs")


def graphic_case_link(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """缺失图形存在仅大小写不同的同名件 → 复制为期望文件名。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    p = Path(payload.replace("\\", "/"))
    names = [p.name] if p.suffix else [p.name + e for e in _GRAPHIC_EXTS]
    for name in names:
        hits = [q for q in _find_by_name(ctx, name, casefold=True) if q.name != name]
        if len(hits) == 1:
            rel = (
                (p.parent / name).as_posix()
                if p.suffix
                else (p.parent / (p.name + hits[0].suffix)).as_posix()
            )
            if _copy_into(ctx, hits[0], rel):
                return _ok(f"case-linked {hits[0].name} -> {rel}")
    return _NOT_APPLIED


def graphic_missing_placeholder(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""无真图可救 → 把 ``\includegraphics{X}`` 改写为占位框保出页。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    target = Path(payload.replace("\\", "/"))

    def _repl(m: re.Match[str]) -> str:
        ref = Path(m.group(2).strip())
        same = ref.as_posix() == target.as_posix() or (
            ref.with_suffix("").as_posix() == target.with_suffix("").as_posix()
        )
        if not same:
            return m.group(0)
        return (
            r"\fbox{\parbox{0.5\linewidth}{\centering\small missing figure: "
            r"\texttt{\detokenize{" + ref.as_posix() + "}}}}"
        )

    n, _files = rewrite_tree(ctx, _INCGFX_RX, _repl, exts=(".tex", ".ltx"))
    return _res(n > 0, f"placeholder for {n} refs to {payload}")


def raster_pdf_rename(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``.pdf`` 实为 PNG/JPEG 魔数 → 改名真扩展名并剥引用后缀。"""
    _ = (eng, payload)
    renamed: list[str] = []
    for p in iter_project_files(ctx.wdir, {".pdf"}):
        if p.stem == ctx.main_path().stem:
            continue
        try:
            head = p.read_bytes()[:8]
        except OSError:
            continue
        ext = (
            ".png"
            if head.startswith(b"\x89PNG")
            else (".jpg" if head.startswith(b"\xff\xd8\xff") else None)
        )
        if ext is None or p.with_suffix(ext).exists():
            continue
        p.rename(p.with_suffix(ext))
        _strip_graphic_ext(ctx, p.stem, frozenset({".pdf"}))
        renamed.append(p.name)
    return _res(bool(renamed), f"renamed raster pdfs: {', '.join(renamed)}")


def pdf_asset_sanitize(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``pdf_link_obj(): passed invalid object`` → ``gs`` 重蒸馏工程内 PDF 插图。"""
    _ = (eng, payload)
    if "invalid object" not in ctx.err_head + ctx.err_ctx or find_tool("gs") is None:
        return _NOT_APPLIED
    fixed = 0
    for p in sorted(iter_project_files(ctx.wdir, {".pdf"}))[:50]:
        if p.stem == ctx.main_path().stem:
            continue
        tmp = p.with_name(f".{p.stem}.sanitized.pdf")
        rc, _out, to = run_tool_in_wdir(
            ctx,
            [
                "gs",
                "-dSAFER",
                "-dBATCH",
                "-dNOPAUSE",
                "-sDEVICE=pdfwrite",
                f"-sOutputFile={tmp}",
                str(p),
            ],
            timeout=30.0,
        )
        if rc == 0 and not to and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(p)
            fixed += 1
        else:
            tmp.unlink(missing_ok=True)
    return _res(fixed > 0, f"re-distilled {fixed} pdf assets")
