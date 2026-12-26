r"""循环修复算子：文件发现、宏包安装、编码修复与损坏中间文件清理（``compile/fixops/ops_fs.py``）。"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.filemap import BABEL_FILE_ALIASES
from texlate.compile.fixops._helpers import (
    install_via_engine,
    safe_wdir_target,
)
from texlate.compile.fixops.types import FixActionResult, FixContext
from texlate.compile.mask import visible_tex
from texlate.compile.prepare import INTERMEDIATE_SUFFIXES, iter_project_files
from texlate.core.encoding import decode_tex

if TYPE_CHECKING:
    from texlate.compile.engine.base import Engine

_NOT_APPLIED: Final = FixActionResult(applied=False)
_SUPPORT_EXTS: Final = frozenset(
    {".sty", ".cls", ".bst", ".def", ".clo", ".cfg", ".fd"}
)
_GENERATED_EXTS: Final = frozenset(
    {
        ".aux",
        ".toc",
        ".lof",
        ".lot",
        ".loa",
        ".out",
        ".ind",
        ".gls",
        ".glo",
        ".nls",
        ".acr",
        ".brf",
        ".pytxcode",
        ".tdo",
        ".mtc",
        ".maf",
        ".thm",
        ".sout",
    }
)


def _res(ok: bool, detail: str = "", *, needs_pass: bool = False) -> FixActionResult:  # noqa: FBT001
    return FixActionResult(applied=ok, detail=detail, needs_pass=needs_pass)


def _ok(detail: str = "", *, needs_pass: bool = False) -> FixActionResult:
    return FixActionResult(applied=True, detail=detail, needs_pass=needs_pass)


def _cwd(ctx: FixContext) -> Path:
    return ctx.main_path().parent


def _find_by_name(ctx: FixContext, name: str, *, casefold: bool = False) -> list[Path]:
    key = name.casefold() if casefold else name
    out: list[Path] = []
    for p in iter_project_files(ctx.wdir, None):
        pn = p.name.casefold() if casefold else p.name
        if pn == key:
            out.append(p)
    return out


def _copy_into(ctx: FixContext, src: Path, rel: str) -> bool:
    dest = safe_wdir_target(_cwd(ctx), rel) or safe_wdir_target(ctx.wdir, rel)
    if dest is None or dest.exists():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    ctx.modified_files.add(dest)
    return True


# ================================================================ C. 文件发现与包安装
def main_wrapper_promote(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""主文件缺 ``\end{document}``（``no legal \end found``）→ 补齐收尾。"""
    _ = (eng, payload)
    if "no legal" not in ctx.err_head and "no legal" not in ctx.err_ctx:
        return _NOT_APPLIED
    mp = ctx.main_path()
    text = ctx.read(mp)
    if text is None:
        return _NOT_APPLIED
    vis = visible_tex(text)
    if r"\begin{document}" not in vis.replace(" ", "") or re.search(
        r"\\end\s*\{document\}", vis
    ):
        return _NOT_APPLIED
    ctx.write(mp, text.rstrip("\n") + "\n\\end{document}\n")
    return _ok("appended missing \\end{document}")


def fileset_relocate(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """缺失文件在工程别处有唯一同名件 → 复制到期望相对路径。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    name = Path(payload.replace("\\", "/")).name
    cands = [p for p in _find_by_name(ctx, name) if p != (_cwd(ctx) / payload)]
    if len(cands) != 1:
        return _NOT_APPLIED
    if _copy_into(ctx, cands[0], payload):
        return _ok(f"relocated {cands[0].relative_to(ctx.wdir)} -> {payload}")
    return _NOT_APPLIED


_PGF_OR_TIKZ_LIB_RX: Final = re.compile(r"(?:tikz|pgf)\s+library", re.IGNORECASE)


def tikz_library_install(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``did not find the tikz library 'X'`` → 安装 ``tikzlibraryX.code.tex``。"""
    if not payload or "tikz library" not in (ctx.err_head + ctx.err_ctx).lower():
        return _NOT_APPLIED
    return install_via_engine(ctx, eng, (f"tikzlibrary{payload}.code.tex",))


def pgf_library_install(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """TikZ/PGF 库缺失时安装 ``pgflibraryX.code.tex``。"""
    if not payload or not _PGF_OR_TIKZ_LIB_RX.search(ctx.err_head + ctx.err_ctx):
        return _NOT_APPLIED
    return install_via_engine(ctx, eng, (f"pgflibrary{payload}.code.tex",))


def doc_absent_stub(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """缺失的是编译期生成件（``.toc``/``.ind``/``.gls`` 等）→ 写空 stub。"""
    _ = eng
    if not payload or Path(payload).suffix.lower() not in _GENERATED_EXTS:
        return _NOT_APPLIED
    dest = safe_wdir_target(_cwd(ctx), payload)
    if dest is None or dest.exists():
        return _NOT_APPLIED
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("", encoding="utf-8")
    ctx.modified_files.add(dest)
    return _ok(f"stubbed generated file {payload}", needs_pass=True)


def install_file(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    """缺失 TeX 文件 → 经 ``eng.install_file`` 安装所属 TeX Live 包。"""
    if not payload:
        return _NOT_APPLIED
    cands = [payload]
    if not Path(payload).suffix:
        cands += [f"{payload}.sty", f"{payload}.tex", f"{payload}.cls"]
    return install_via_engine(ctx, eng, cands)


def babel_lang_ldf_install(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """Babel 未知语言选项 → 按别名表 + ``{lang}.ldf``/``{lang}b.ldf`` 安装。"""
    if not payload:
        return _NOT_APPLIED
    lang = payload.strip()
    cands = [*BABEL_FILE_ALIASES.get(lang.lower(), ()), f"{lang}.ldf", f"{lang}b.ldf"]
    return install_via_engine(ctx, eng, cands)


def install_tfm(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    """缺失 TFM 字体 → 安装 ``{payload}.tfm`` 所属包并重建字体映射。"""
    if not payload:
        return _NOT_APPLIED
    return install_via_engine(ctx, eng, (f"{payload}.tfm",), font_related=True)


# ================================================================ E. 编码与坏中间件
def _recode_non_utf8(ctx: FixContext) -> FixActionResult:
    fixed: list[str] = []
    for p in iter_project_files(ctx.wdir, {".tex", ".sty", ".cls", ".bib", ".ltx"}):
        try:
            blob = p.read_bytes()
            blob.decode("utf-8")
        except UnicodeDecodeError:
            ctx.write(p, decode_tex(blob))
            fixed.append(p.name)
        except OSError:
            continue
    return _res(bool(fixed), f"recoded to utf-8: {', '.join(fixed[:8])}")


def non_utf8_source(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``Invalid UTF-8 byte`` 红线 → 非 UTF-8 源转码。"""
    _ = (eng, payload)
    return _recode_non_utf8(ctx)


def invalid_char_recode(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``Text line contains an invalid character`` → 非 UTF-8 源转码。"""
    _ = (eng, payload)
    return _recode_non_utf8(ctx)


def _purge(ctx: FixContext, exts: frozenset[str]) -> list[str]:
    gone: list[str] = []
    for p in iter_project_files(ctx.wdir, exts):
        try:
            p.unlink()
        except OSError:
            continue
        gone.append(p.name)
    return gone


def aux_purge_regen(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """截断/损坏 ``.aux`` 族中间件 → 清理并请求补趟重生。"""
    _ = (eng, payload)
    frames = list(ctx.last_log.site_frames(inclusive=True)) if ctx.last_log else []
    hit = (
        ctx.err_cat == "aux_scan_eof"
        or ".aux" in ctx.err_ctx
        or any(Path(f).suffix.lower() in INTERMEDIATE_SUFFIXES for f in frames)
    )
    if not hit:
        return _NOT_APPLIED
    gone = _purge(ctx, INTERMEDIATE_SUFFIXES)
    return _res(
        bool(gone), f"purged intermediates: {', '.join(gone[:8])}", needs_pass=True
    )
