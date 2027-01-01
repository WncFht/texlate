r"""高频老期刊类/退役包轻量替身字典。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from texlate.compile.fix.helpers import (
    install_via_engine,
    safe_wdir_target,
)
from texlate.compile.fix.types import FixActionResult, FixContext
from texlate.compile.project.preamble import Anchor
from texlate.compile.project.prepare import JUNK_FILE_STUBS

if TYPE_CHECKING:
    from texlate.compile.engine.base import Engine

__all__ = [
    "JOURNAL_CS_POLYFILL",
    "LEGACY_JOURNAL_SHIMS",
    "LegacyShim",
    "legacy_journal_shim",
]

_NOT_APPLIED: Final = FixActionResult(applied=False)


@dataclass(frozen=True, slots=True)
class LegacyShim:
    """单个老期刊类/宏包按需替身声明。"""

    needs: tuple[str, ...] = ()
    loads: str | None = None
    body: str = ""


#: 15 族最高频 arXiv 老期刊类/退役包替身
LEGACY_JOURNAL_SHIMS: Final[dict[str, LegacyShim]] = {
    # 1. Elsevier 老类家族 -> elsarticle
    "elsart.cls": LegacyShim(needs=("elsarticle.cls",), loads="elsarticle"),
    "elsart1p.cls": LegacyShim(needs=("elsarticle.cls",), loads="elsarticle"),
    "elsart3p.cls": LegacyShim(needs=("elsarticle.cls",), loads="elsarticle"),
    "elsart5p.cls": LegacyShim(needs=("elsarticle.cls",), loads="elsarticle"),
    # 2. APS REVTeX 4/4.1 家族 -> revtex4-2
    "revtex4.cls": LegacyShim(needs=("revtex4-2.cls",), loads="revtex4-2"),
    "revtex4-1.cls": LegacyShim(needs=("revtex4-2.cls",), loads="revtex4-2"),
    "prl.cls": LegacyShim(needs=("revtex4-2.cls",), loads="revtex4-2"),
    # 3. ACM 老会议模板 -> acmart
    "sig-alternate.cls": LegacyShim(needs=("acmart.cls",), loads="acmart"),
    "sig-alternate-05-2015.cls": LegacyShim(needs=("acmart.cls",), loads="acmart"),
    # 4. AAS 天文模板家族 -> aastex631
    "aastex6.cls": LegacyShim(needs=("aastex631.cls",), loads="aastex631"),
    "aastex61.cls": LegacyShim(needs=("aastex631.cls",), loads="aastex631"),
    "aastex63.cls": LegacyShim(needs=("aastex631.cls",), loads="aastex631"),
    # 5. Springer 老模板 -> article
    "svjour.cls": LegacyShim(loads="article"),
    "svjour2.cls": LegacyShim(loads="article"),
    # 6. 皇家天文学会 -> mnras
    "mn2e.cls": LegacyShim(needs=("mnras.cls",), loads="mnras"),
    # 7. SIAM 老模板 -> article + amsmath/amsthm
    "siamltex.cls": LegacyShim(
        body=(
            "\\NeedsTeXFormat{LaTeX2e}\n"
            "\\ProvidesClass{siamltex}\n"
            "\\LoadClassWithOptions{article}\n"
            "\\RequirePackage{amsmath,amssymb,amsthm}\n"
        )
    ),
    # 8. KOMA-Script 退役页眉包 -> scrlayer-scrpage
    "scrpage2.sty": LegacyShim(
        needs=("scrlayer-scrpage.sty",), loads="scrlayer-scrpage"
    ),
    # 9. 老行距包 -> setspace
    "doublespace.sty": LegacyShim(needs=("setspace.sty",), loads="setspace"),
    # 10. 老 PS 插图宏 -> epsfig
    "psfig.tex": LegacyShim(needs=("epsfig.sty",), body="\\RequirePackage{epsfig}\n"),
    # 11. 老 AMS 符号包别名 -> amssymb
    "amssym.sty": LegacyShim(needs=("amssymb.sty",), loads="amssymb"),
    "amssymbols.sty": LegacyShim(needs=("amssymb.sty",), loads="amssymb"),
    # 12-15. 常见兼容空壳
    "aipcheck.tex": LegacyShim(body=JUNK_FILE_STUBS["aipcheck.tex"]),
    "slashbox.sty": LegacyShim(
        needs=("diagbox.sty",),
        body="\\RequirePackage{diagbox}\\let\\slashbox\\diagbox\n",
    ),
    "widetext.sty": LegacyShim(body="\\newenvironment{widetext}{}{}\n"),
    "graphicx.tex": LegacyShim(
        needs=("graphicx.sty",), body="\\RequirePackage{graphicx}\n"
    ),
}

#: 高频天文/物理期刊未定义宏轻量 ``\providecommand`` 替身
JOURNAL_CS_POLYFILL: Final[dict[str, str]] = {
    "scii": r"{\sc ii}",
    "sciii": r"{\sc iii}",
    "ha": r"H$\alpha$",
    "hb": r"H$\beta$",
    "arcsec": r"''",
    "farcs": r".\hbox{$''$}",
    "acknowledgements": r"\section*{Acknowledgements}",
    "ptlandscape": r"",
    "texttwelveudash": r"\textemdash",
}


def _render_shim(name: str, shim: LegacyShim) -> str:
    if shim.body:
        return shim.body
    stem = Path(name).stem
    if name.endswith(".cls"):
        return (
            "\\NeedsTeXFormat{LaTeX2e}\n"
            f"\\ProvidesClass{{{stem}}}[texlate legacy shim]\n"
            f"\\LoadClassWithOptions{{{shim.loads}}}\n"
        )
    return (
        "\\NeedsTeXFormat{LaTeX2e}\n"
        f"\\ProvidesPackage{{{stem}}}[texlate legacy shim]\n"
        f"\\RequirePackageWithOptions{{{shim.loads}}}\n"
    )


def legacy_journal_shim(
    ctx: FixContext, eng: Engine, payload: str | None
) -> FixActionResult:
    """按需写入老期刊 ``.cls/.sty/.tex`` 替身或 ``JOURNAL_CS_POLYFILL`` 宏。"""
    if not payload:
        return _NOT_APPLIED
    if ctx.err_cat == "undefined_cs":
        key = payload.lstrip("\\")
        defn = JOURNAL_CS_POLYFILL.get(key)
        if defn is None:
            return _NOT_APPLIED
        sentinel = f"TeXlateShimCS:{key}"
        pr = ctx.patcher.inject_preamble(
            f"\\providecommand{{\\{key}}}{{{defn}}}\n",
            anchor=Anchor.BEFORE_DOCUMENT,
            sentinel=sentinel,
            allow_subfile_fallback=False,
            tag_sentinel=True,
        )
        return FixActionResult(
            applied=pr.applied,
            detail=f"injected {sentinel}" if pr.applied else "",
        )

    shim = LEGACY_JOURNAL_SHIMS.get(payload)
    if shim is None:
        return _NOT_APPLIED
    for dep in shim.needs:
        if eng.probe_file(dep) is None:
            install_via_engine(ctx, eng, (dep,))
    dest = safe_wdir_target(ctx.main_path().parent, payload) or safe_wdir_target(
        ctx.wdir, payload
    )
    if dest is None or dest.exists():
        return _NOT_APPLIED
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(_render_shim(payload, shim), encoding="utf-8")
    ctx.modified_files.add(dest)
    return FixActionResult(applied=True, detail=f"wrote legacy shim {payload}")
