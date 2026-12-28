r"""编译修复循环规则注册表（``compile/fixops/loop.py``）。

聚合 41 条按 ``(category, payload)`` 与 ``order`` 派发的修复规则，具体算子实现按领域拆分在：
``ops_fs``（文件发现/宏包安装/编码与中间件）、``ops_graphics``（图形资源）、
``ops_pkg``（宏包冲突与常见语法）、``ops_bib``（书目与支持文件）与 ``ops_layout``（版面溢出）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from texlate.compile.fixops.ops_bib import (
    bbl_regen,
    bbl_version_regen,
    bib_backend_biber_swap,
    cite_undef_aux_purge,
    restore_support_from_src,
)
from texlate.compile.fixops.ops_fs import (
    aux_purge_regen,
    babel_lang_ldf_install,
    doc_absent_stub,
    fileset_relocate,
    install_file,
    install_tfm,
    invalid_char_recode,
    main_wrapper_promote,
    non_utf8_source,
    pgf_library_install,
    tikz_library_install,
)
from texlate.compile.fixops.ops_graphics import (
    eps_converted_alias,
    eps_to_pdf,
    graphic_case_link,
    graphic_ext_relax,
    graphic_missing_placeholder,
    pdf_asset_sanitize,
    raster_pdf_rename,
)
from texlate.compile.fixops.ops_layout import (
    bib_para_loosen,
    float_big_h_demote,
    float_oversize_fit,
    float_unprocessed_relax,
    para_loosen_overfull,
    tabular_overfull_fit,
    url_literal_break,
)
from texlate.compile.fixops.ops_pkg import (
    already_def_newcmd_renew,
    big_fullwidth_delim_fix,
    cite_natbib_clash_retire,
    minted_frozencache,
    option_clash_geometry_hoist,
    option_clash_loadopt_strip,
    option_clash_merge,
    option_clash_passopts,
    para_longize,
    soul_cjk_shim,
)
from texlate.compile.fixops.shims import legacy_journal_shim
from texlate.compile.fixops.types import FixActionResult, FixContext, FixRule

if TYPE_CHECKING:
    from collections.abc import Callable

    from texlate.compile.engine.base import Engine

__all__ = ["LOOP_RULES"]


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
            _rule("soul_cjk_shim", 198.0, ("soul_err",), soul_cjk_shim),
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
            _rule(
                "restore_support_from_src",
                154.0,
                (),
                restore_support_from_src,
            ),
            _rule("bbl_regen", 158.0, ("undefined_cs",), bbl_regen, payload=True),
            _rule("bbl_version_regen", 158.5, ("warn_bbl_version",), bbl_version_regen),
            _rule(
                "cite_undef_aux_purge", 159.0, ("warn_undef_ref",), cite_undef_aux_purge
            ),
            _rule(
                "bib_backend_biber_swap", 195.5, ("warn_utf8",), bib_backend_biber_swap
            ),
            # H. 版面溢出与浮体被动兜底
            _rule(
                "para_loosen_overfull", 210.0, ("warn_overfull",), para_loosen_overfull
            ),
            _rule(
                "float_unprocessed_relax",
                210.5,
                ("float_unprocessed",),
                float_unprocessed_relax,
            ),
            _rule("float_big_h_demote", 211.0, ("warn_float_big",), float_big_h_demote),
            _rule(
                "float_oversize_fit",
                211.5,
                ("warn_float_big",),
                float_oversize_fit,
            ),
            _rule(
                "tabular_overfull_fit", 212.0, ("warn_overfull",), tabular_overfull_fit
            ),
            _rule("url_literal_break", 217.0, ("warn_overfull",), url_literal_break),
            _rule("bib_para_loosen", 218.0, ("warn_overfull",), bib_para_loosen),
        ),
        key=lambda r: r.order,
    )
)
