r"""38 条常青 Loop 阶段修复规则（Clean-Slate ``compile/fixops/loop.py``，0 YAML）。

每条规则是 5–30 行强类型纯函数 ``(ctx, eng, payload) -> FixActionResult``，
由 ``compile/fixloop.py`` 按 ``(category, payload)`` + ``order`` 派发，每轮至多成功
应用 1 条以保归因清晰。分组：

- C 文件发现与包安装（9 条）；D 图形资源（7 条）；E 编码与坏中间件（3 条）；
- F 宏包选项冲突与常用语法（9 条）；G 书目与支持文件恢复（5 条）；
- H 版面溢出兜底（5 条）。
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.filemap import BABEL_FILE_ALIASES
from texlate.compile.fixops._helpers import (
    inject_before_doc,
    install_via_engine,
    live_matches,
    rewrite_tree,
    run_tool_in_wdir,
    safe_wdir_target,
    source_contains,
    splice_edits,
)
from texlate.compile.fixops.shims import legacy_journal_shim
from texlate.compile.fixops.types import FixActionResult, FixContext, FixRule
from texlate.compile.mask import visible_tex
from texlate.compile.prepare import INTERMEDIATE_SUFFIXES, iter_project_files
from texlate.core.encoding import decode_tex
from texlate.core.sandbox import find_tool

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.compile.engine.base import Engine

__all__ = ["LOOP_RULES"]

_NOT_APPLIED: Final = FixActionResult(applied=False)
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
_USE_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*(?P<opts>\[(?P<opts_inner>[^\]]*)\])?"
    r"\s*\{(?P<names>[^{}]*)\}"
)
_INCGFX_RX: Final = re.compile(
    r"(\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)*)\{([^{}\n]+)\}"
)
_DRIVER_OPT_TOKENS: Final = frozenset(
    {"dvips", "dvipdfm", "dvipdfmx", "pdftex", "xetex", "luatex", "vtex", "dvisvgm"}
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


def tikz_library_install(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``did not find the tikz library 'X'`` → 安装 ``tikzlibraryX.code.tex``。"""
    if not payload or "tikz library" not in ctx.err_head + ctx.err_ctx:
        return _NOT_APPLIED
    return install_via_engine(ctx, eng, (f"tikzlibrary{payload}.code.tex",))


def pgf_library_install(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """Tikz 库缺失时兜底安装同名 ``pgflibraryX.code.tex``。"""
    if not payload or "tikz library" not in ctx.err_head + ctx.err_ctx:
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


# ================================================================ F. 宏包选项冲突与常用语法
def already_def_newcmd_renew(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""``Command \X already defined`` → 源中 ``\newcommand{\X}`` 改 ``\renewcommand``。"""
    _ = eng
    if not payload or "Theorem style" in ctx.err_head:
        return _NOT_APPLIED
    cs = re.escape(payload.lstrip("\\"))
    rx = re.compile(r"\\newcommand(\*?\s*\{?\\" + cs + r"(?![A-Za-z@])\}?)")
    n, files = rewrite_tree(ctx, rx, r"\\renewcommand\1")
    return _res(n > 0, f"renewcommand \\{payload} in {', '.join(files)}")


def option_clash_merge(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""同包多次 ``\usepackage`` → 选项合并到首处、注释后续装载。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    changed = 0
    for f in ctx.tex_files((".tex", ".sty", ".cls")):
        t = ctx.read(f)
        if t is None:
            continue
        hits = [
            m
            for m in live_matches(_USE_RX, t)
            if payload in [x.strip() for x in m["names"].split(",")]
        ]
        if len(hits) < 2:  # noqa: PLR2004
            continue
        merged = ",".join(
            dict.fromkeys(
                o.strip()
                for h in hits
                for o in (h["opts_inner"] or "").split(",")
                if o.strip()
            )
        )
        first = hits[0]
        m0 = t[first.start() : first.end()]
        brace = m0.rfind("{")
        head = m0[: m0.find("[")] if first["opts"] else m0[:brace]
        first_new = f"{head.rstrip()}[{merged}]{m0[brace:]}" if merged else m0
        edits = [(first.start(), first.end(), first_new)]
        edits.extend(
            (
                h.start(),
                h.end(),
                "% texlate: merged into earlier load: "
                + t[h.start() : h.end()].replace("\n", " "),
            )
            for h in hits[1:]
        )
        ctx.write(f, splice_edits(t, edits))
        changed += 1
    return _res(
        changed > 0, f"merged \\usepackage{{{payload}}} options in {changed} files"
    )


def option_clash_loadopt_strip(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """冲突包装载点剥除驱动类选项（``dvips``/``pdftex``/``xetex`` 等）。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED

    def _repl(m: re.Match[str]) -> str:
        names = [x.strip() for x in m["names"].split(",")]
        if payload not in names or not m["opts"]:
            return m.group(0)
        kept = [
            o
            for o in m["opts_inner"].split(",")
            if o.strip().lower() not in _DRIVER_OPT_TOKENS
        ]
        if len(kept) == len(m["opts_inner"].split(",")):
            return m.group(0)
        g = m.group(0)
        return g.replace(m["opts"], f"[{','.join(kept)}]" if kept else "", 1)

    n, files = rewrite_tree(ctx, _USE_RX, _repl, exts=(".tex", ".sty", ".cls"))
    return _res(n > 0, f"stripped driver opts of {payload} in {', '.join(files)}")


def option_clash_passopts(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""将 ``\usepackage[opts]{pkg}`` 选项提升为 ``\documentclass`` 前的 ``\PassOptionsToPackage``。"""
    _ = eng
    if not payload:
        return _NOT_APPLIED
    hoisted: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        names = [x.strip() for x in m["names"].split(",")]
        if names != [payload] or not m["opts_inner"]:
            return m.group(0)
        hoisted.append(m["opts_inner"].strip())
        return m.group(0).replace(m["opts"], "", 1)

    n, _files = rewrite_tree(ctx, _USE_RX, _repl, exts=(".tex",))
    if not n:
        return _NOT_APPLIED
    mp = ctx.main_path()
    text = ctx.read(mp) or ""
    opts = ",".join(
        dict.fromkeys(o for h in hoisted for o in h.split(",") if o.strip())
    )
    ctx.write(mp, f"\\PassOptionsToPackage{{{opts}}}{{{payload}}}\n" + text)
    return _ok(f"hoisted [{opts}] for {payload} to PassOptionsToPackage")


def minted_frozencache(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """Minted 冻结缓存错配 → 剥 ``frozencache`` 并请求 ``-shell-escape``。"""
    _ = (eng, payload)
    if find_tool("latexminted") is None and find_tool("pygmentize") is None:
        return _NOT_APPLIED
    rx = re.compile(
        r"(\\usepackage\s*\[[^\]]*?)\bfrozencache\b\s*,?\s*([^\]]*\]\s*\{minted\})"
    )
    n, _files = rewrite_tree(ctx, rx, r"\1\2")
    added = "-shell-escape" not in ctx.engine_flags
    if added:
        ctx.engine_flags.append("-shell-escape")
    return _res(
        n > 0 or added, f"minted: stripped frozencache x{n}, shell-escape requested"
    )


def option_clash_geometry_hoist(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""``\usepackage[opts]{geometry}`` → ``\usepackage{geometry}\geometry{opts}``。"""
    _ = eng
    if payload != "geometry":
        return _NOT_APPLIED
    rx = re.compile(r"\\usepackage\s*\[([^\]]+)\]\s*\{geometry\}")
    n, files = rewrite_tree(ctx, rx, r"\\usepackage{geometry}\\geometry{\1}")
    return _res(n > 0, f"geometry options hoisted in {', '.join(files)}")


_PARA_ENDED_RX: Final = re.compile(
    r"Paragraph ended before \\([A-Za-z@]+) was complete"
)


def para_longize(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    r"""``Paragraph ended before \X was complete`` → 用户宏改为 ``\long`` 可跨段。"""
    _ = (eng, payload)
    m = _PARA_ENDED_RX.search(ctx.err_head + "\n" + ctx.err_ctx)
    if m is None:
        return _NOT_APPLIED
    cs = re.escape(m.group(1))
    n1, _ = rewrite_tree(
        ctx,
        re.compile(
            r"\\(newcommand|renewcommand|providecommand)\*(\s*\{?\\"
            + cs
            + r"(?![A-Za-z@]))"
        ),
        r"\\\1\2",
    )
    n2, _ = rewrite_tree(
        ctx,
        re.compile(r"(?<!\\long)\\def\\" + cs + r"(?![A-Za-z@])"),
        r"\\long\\def\\" + m.group(1),
    )
    return _res(n1 + n2 > 0, f"longized \\{m.group(1)} ({n1 + n2} defs)")


def big_fullwidth_delim_fix(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``Missing delimiter`` 且源含全角括号定界符 → 转半角。"""
    _ = (eng, payload)
    if "Missing delimiter" not in ctx.err_head:
        return _NOT_APPLIED
    n1, _ = rewrite_tree(
        ctx, re.compile(r"(\\(?:[bB]igg?[lrm]?|left|right|middle)\s*)（"), r"\1("
    )
    n2, _ = rewrite_tree(
        ctx, re.compile(r"(\\(?:[bB]igg?[lrm]?|left|right|middle)\s*)）"), r"\1)"
    )
    return _res(n1 + n2 > 0, f"fullwidth delimiters fixed x{n1 + n2}")


def cite_natbib_clash_retire(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""``natbib`` 与 ``cite`` 同时加载引发 ``\@citex`` 冲突 → 退役 ``cite``。"""
    _ = (eng, payload)
    if "@citex" not in ctx.err_head + ctx.err_ctx:
        return _NOT_APPLIED
    if not source_contains(
        ctx, re.compile(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{[^}]*\bnatbib\b")
    ):
        return _NOT_APPLIED
    rx = re.compile(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{cite\}")
    n, _ = rewrite_tree(
        ctx, rx, lambda m: "% texlate: retired (natbib clash) " + m.group(0)
    )
    return _res(n > 0, "retired \\usepackage{cite}")


# ================================================================ G. 书目与支持文件恢复
def restore_support_from_src(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """错误站点指向被意外改动的支持件（``.sty/.cls/...``）→ 从只读 ``base/`` 恢复。"""
    _ = (eng, payload)
    if ctx.src_dir is None or ctx.last_log is None:
        return _NOT_APPLIED
    restored: list[str] = []
    for frame in ctx.last_log.site_frames(inclusive=True):
        p = Path(frame)
        if p.suffix.lower() not in _SUPPORT_EXTS:
            continue
        cur = p if p.is_absolute() else (_cwd(ctx) / p)
        try:
            rel = cur.resolve().relative_to(ctx.wdir.resolve())
        except (OSError, ValueError):
            continue
        src = ctx.src_dir / rel
        if src.is_file() and cur.is_file() and src.read_bytes() != cur.read_bytes():
            shutil.copyfile(src, cur)
            ctx.invalidate(cur)
            restored.append(rel.as_posix())
    return _res(bool(restored), f"restored from base: {', '.join(restored)}")


def _run_biber_all(ctx: FixContext) -> FixActionResult:
    if find_tool("biber") is None:
        return _NOT_APPLIED
    done: list[str] = []
    for bcf in sorted(iter_project_files(ctx.wdir, {".bcf"})):
        stem = bcf.relative_to(ctx.wdir).with_suffix("").as_posix()
        rc, _out, to = run_tool_in_wdir(ctx, ["biber", stem], timeout=60.0)
        if rc == 0 and not to:
            done.append(bcf.name)
    return _res(bool(done), f"biber regenerated: {', '.join(done)}", needs_pass=True)


def bbl_regen(ctx: FixContext, eng: Engine, payload: str | None) -> FixActionResult:
    """书目宏未定义且 ``.bcf`` 在场 → ``biber`` 重生 ``.bbl``。"""
    _ = (eng, payload)
    return _run_biber_all(ctx)


def bbl_version_regen(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``.bbl`` 版本过旧 → ``biber`` 重生。"""
    _ = (eng, payload)
    return _run_biber_all(ctx)


def cite_undef_aux_purge(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """未定义引用残存 → 清 ``.aux/.blg``（有 ``.bib`` 时连 ``.bbl``）并补趟。"""
    _ = (eng, payload)
    exts = {".aux", ".blg"}
    if next(iter_project_files(ctx.wdir, {".bib"}), None) is not None:
        exts.add(".bbl")
    gone = _purge(ctx, frozenset(exts))
    return _res(bool(gone), f"purged {', '.join(gone[:8])}", needs_pass=True)


def bib_backend_biber_swap(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """Biblatex ``backend=bibtex`` 遇 UTF-8 书目 → 改 ``backend=biber``。"""
    _ = (eng, payload)
    if find_tool("biber") is None:
        return _NOT_APPLIED
    n, files = rewrite_tree(
        ctx, re.compile(r"backend\s*=\s*bibtex8?\b"), "backend=biber"
    )
    return _res(
        n > 0, f"biblatex backend -> biber in {', '.join(files)}", needs_pass=True
    )


# ================================================================ H. 版面溢出兜底
def para_loosen_overfull(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""严重 overfull → 全局放宽 ``\emergencystretch``。"""
    _ = (eng, payload)
    ok, detail = inject_before_doc(
        ctx,
        "% texlate: loosen paragraphs\n\\AtBeginDocument{\\emergencystretch=3em\\relax}\n",
        sentinel="TeXlateParaLoosen",
    )
    return _res(ok, detail)


def float_big_h_demote(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """``[H]`` 强制浮体过大 → 降级为 ``[htbp]``。"""
    _ = (eng, payload)
    rx = re.compile(
        r"(\\begin\s*\{(?:figure|table|algorithm|listing)\*?\})\s*\[[^\]]*H[^\]]*\]"
    )
    n, files = rewrite_tree(ctx, rx, r"\1[htbp]", exts=(".tex", ".ltx"))
    return _res(n > 0, f"demoted {n} [H] floats in {', '.join(files)}")


_TABLE_ENV_RX: Final = re.compile(
    r"\\begin\s*\{table\*?\}.*?\\end\s*\{table\*?\}", re.DOTALL
)
_TABULAR_RX: Final = re.compile(
    r"\\begin\s*\{tabular\}.*?\\end\s*\{tabular\}", re.DOTALL
)


def tabular_overfull_fit(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""浮体表格溢出 → ``\resizebox`` shrink-only 缩至 ``\linewidth``。"""
    _ = (eng, payload)
    total = 0
    for f in ctx.tex_files((".tex", ".ltx")):
        t = ctx.read(f)
        if t is None:
            continue
        vis = visible_tex(t)
        edits: list[tuple[int, int, str]] = []
        for tm in _TABLE_ENV_RX.finditer(vis):
            sub = _TABULAR_RX.search(vis, tm.start(), tm.end())
            if sub is None or r"\begin{tabular}" in vis[sub.start() + 15 : sub.end()]:
                continue
            if "resizebox" in vis[max(tm.start(), sub.start() - 80) : sub.start()]:
                continue
            body = t[sub.start() : sub.end()]
            edits.append(
                (
                    sub.start(),
                    sub.end(),
                    "\\resizebox{\\ifdim\\width>\\linewidth\\linewidth\\else\\width\\fi}{!}{%\n"
                    + body
                    + "}",
                )
            )
        if edits:
            ctx.write(f, splice_edits(t, edits))
            total += len(edits)
    if total:
        inject_before_doc(ctx, "\\usepackage{graphicx}\n", sentinel="TeXlateTabFitGfx")
    return _res(total > 0, f"fitted {total} tabulars")


def url_literal_break(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """裸 URL 撑破版心 → 放宽 ``url`` 断点。"""
    _ = (eng, payload)
    if not source_contains(ctx, re.compile(r"https?://|\\url\s*\{|\\href\s*\{")):
        return _NOT_APPLIED
    block = (
        "% texlate: url breaks\n\\AtBeginDocument{\\ifdefined\\UrlBreaks"
        "\\def\\UrlBreaks{\\do\\/\\do-\\do.\\do_\\do=\\do?\\do&\\do\\%}\\fi"
        "\\ifdefined\\Urlmuskip\\Urlmuskip=0mu plus 1mu\\fi}\n"
    )
    ok, detail = inject_before_doc(ctx, block, sentinel="TeXlateUrlBreak")
    return _res(ok, detail)


def bib_para_loosen(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    r"""参考文献段溢出 → ``thebibliography`` 局部 ``\sloppy``。"""
    _ = (eng, payload)
    if not source_contains(
        ctx,
        re.compile(r"\\begin\s*\{thebibliography\}|\\bibliography\s*\{"),
        masked=False,
    ):
        return _NOT_APPLIED
    block = (
        "% texlate: loosen bibliography\n\\AddToHook{env/thebibliography/begin}"
        "{\\sloppy\\emergencystretch=2em\\relax}\n"
    )
    ok, detail = inject_before_doc(ctx, block, sentinel="TeXlateBibLoosen")
    return _res(ok, detail)


def _rule(
    rid: str,
    order: float,
    cats: tuple[str, ...],
    fn: Callable[[FixContext, Engine, str | None], FixActionResult],
    *,
    payload: bool = False,
) -> FixRule:
    return FixRule(
        id=rid,
        phase="loop",
        order=order,
        categories=frozenset(cats),
        requires_payload=payload,
        fn=fn,
    )


_MF: Final = ("missing_file",)
_MG: Final = ("missing_file", "missing_graphic")

LOOP_RULES: Final[tuple[FixRule, ...]] = tuple(
    sorted(
        (
            # C. 文件发现与包安装
            _rule(
                "main_wrapper_promote",
                8.5,
                ("emergency", "early_eof", "other"),
                main_wrapper_promote,
            ),
            _rule("fileset_relocate", 9.0, _MG, fileset_relocate, payload=True),
            _rule("tikz_library_install", 9.1, _MF, tikz_library_install, payload=True),
            _rule("pgf_library_install", 9.2, _MF, pgf_library_install, payload=True),
            _rule("doc_absent_stub", 9.5, _MF, doc_absent_stub, payload=True),
            _rule("install_file", 10.0, _MF, install_file, payload=True),
            _rule(
                "babel_lang_ldf_install",
                11.0,
                ("babel_opt",),
                babel_lang_ldf_install,
                payload=True,
            ),
            _rule("install_tfm", 20.0, ("missing_tfm",), install_tfm, payload=True),
            _rule(
                "legacy_journal_shim",
                25.0,
                ("missing_file", "undefined_cs"),
                legacy_journal_shim,
                payload=True,
            ),
            # D. 图形资源
            _rule(
                "eps_converted_alias",
                8.6,
                (*_MG, "ps_image"),
                eps_converted_alias,
                payload=True,
            ),
            _rule("graphic_ext_relax", 14.0, _MG, graphic_ext_relax, payload=True),
            _rule("eps_to_pdf", 15.0, ("ps_image",), eps_to_pdf),
            _rule("graphic_case_link", 17.0, _MG, graphic_case_link, payload=True),
            _rule(
                "graphic_missing_placeholder",
                17.6,
                ("missing_graphic",),
                graphic_missing_placeholder,
                payload=True,
            ),
            _rule("raster_pdf_rename", 17.7, (*_MG, "other"), raster_pdf_rename),
            _rule(
                "pdf_asset_sanitize",
                18.5,
                ("other", "driver_fatal"),
                pdf_asset_sanitize,
            ),
            # E. 编码与坏中间件
            _rule("non_utf8_source", 95.0, ("warn_utf8",), non_utf8_source),
            _rule(
                "aux_purge_regen",
                96.0,
                ("aux_scan_eof", "runaway_scan", "undefined_cs"),
                aux_purge_regen,
            ),
            _rule("invalid_char_recode", 97.0, ("invalid_char",), invalid_char_recode),
            # F. 宏包选项冲突与常用语法
            _rule(
                "already_def_newcmd_renew",
                111.0,
                ("already_def",),
                already_def_newcmd_renew,
                payload=True,
            ),
            _rule(
                "option_clash_merge",
                120.0,
                ("option_clash",),
                option_clash_merge,
                payload=True,
            ),
            _rule(
                "option_clash_loadopt_strip",
                121.0,
                ("option_clash",),
                option_clash_loadopt_strip,
                payload=True,
            ),
            _rule(
                "option_clash_passopts",
                122.0,
                ("option_clash",),
                option_clash_passopts,
                payload=True,
            ),
            _rule("minted_frozencache", 130.0, ("minted_froz",), minted_frozencache),
            _rule(
                "option_clash_geometry_hoist",
                186.0,
                ("option_clash",),
                option_clash_geometry_hoist,
                payload=True,
            ),
            _rule("para_longize", 194.0, ("syntax",), para_longize),
            _rule(
                "big_fullwidth_delim_fix", 199.76, ("syntax",), big_fullwidth_delim_fix
            ),
            _rule(
                "cite_natbib_clash_retire",
                203.0,
                ("syntax", "other", "early_eof"),
                cite_natbib_clash_retire,
            ),
            # G. 书目与支持文件恢复
            _rule("restore_support_from_src", 154.0, (), restore_support_from_src),
            _rule("bbl_regen", 158.0, ("undefined_cs",), bbl_regen, payload=True),
            _rule("bbl_version_regen", 158.5, ("warn_bbl_version",), bbl_version_regen),
            _rule(
                "cite_undef_aux_purge", 159.0, ("warn_undef_ref",), cite_undef_aux_purge
            ),
            _rule(
                "bib_backend_biber_swap", 195.5, ("warn_utf8",), bib_backend_biber_swap
            ),
            # H. 版面溢出兜底
            _rule(
                "para_loosen_overfull", 210.0, ("warn_overfull",), para_loosen_overfull
            ),
            _rule("float_big_h_demote", 211.0, ("warn_float_big",), float_big_h_demote),
            _rule(
                "tabular_overfull_fit", 212.0, ("warn_overfull",), tabular_overfull_fit
            ),
            _rule("url_literal_break", 217.0, ("warn_overfull",), url_literal_break),
            _rule("bib_para_loosen", 218.0, ("warn_overfull",), bib_para_loosen),
        ),
        key=lambda r: r.order,
    )
)
