r"""Wave 4.4 单测：``ArgSpecIR`` 语义、零阴影 ``REGISTRY``、``fallback_cmd`` 与消费者对齐。"""

from __future__ import annotations

import pytest

from texlate.latex import parse_tex
from texlate.latex.argspec import (
    ArgParam,
    ArgRole,
    ParamKind,
    SlotIdentKind,
    compile_tex_params,
    compile_xparse,
    split_embel_defaults,
)
from texlate.latex.gullet import Gullet
from texlate.latex.gullet import names as gullet_names
from texlate.latex.gullet.defcmd import _DefCmd
from texlate.latex.mouth import Mouth, Tok
from texlate.latex.reconstruct import mark as rec_mark
from texlate.latex.tables import (
    PROTECT_NAMES,
    REGISTRY,
    TRANSPARENT_HEAD_SPEC,
    TRANSPARENT_NAMES,
    CmdFlags,
    EnvFlags,
)
from texlate.latex.tables.builtins import (
    BUILTIN_CMDS,
    BUILTIN_ENVS,
    _merge_cmd,
    _merge_env,
)
from texlate.latex.tables.ctan_data import (
    CTAN_EMPTY_ENVS,
    CTAN_ENVS,
    CTAN_LITERALS,
    CTAN_MACROS,
    CTAN_ZERO_PROTECT,
)
from texlate.latex.tables.registry import (
    CmdEntry,
    EnvEntry,
    build_ctan_cmds,
    build_ctan_envs,
)


def _expand(tex: str) -> str:
    return "".join(
        f"\\{t.text}" if t.kind == "cs" else t.text for t in Gullet(tex).expand_all()
    )


def test_zero_shadow_and_schema_invariants() -> None:  # noqa: C901 -- 多表零阴影与字段守卫
    """``builtins`` 与 ``ctan_data`` 零重叠、无冗余字段、冲突 ``spec`` 必抛异常。"""
    b_cmds, b_envs = set(BUILTIN_CMDS), set(BUILTIN_ENVS)
    seen_lit: dict[str, str] = {}
    for pkg, names in CTAN_LITERALS.items():
        for name in names:
            assert name not in b_cmds, f"literal shadows builtin: {name!r}"
            assert name not in seen_lit, (
                f"dup literal {name!r}: {pkg} vs {seen_lit[name]}"
            )
            seen_lit[name] = pkg
    for name in CTAN_ZERO_PROTECT:
        assert name not in b_cmds
        assert name not in seen_lit
    for name, row in CTAN_MACROS.items():
        assert name not in b_cmds
        assert name not in seen_lit
        sig, roles = (row, ()) if isinstance(row, str) else row
        assert not sig.endswith(" "), f"trailing space in {name!r}: {sig!r}"
        if roles:
            assert len(compile_xparse(sig)) == len(roles)
    seen_env: set[str] = set()
    for names in CTAN_EMPTY_ENVS.values():
        for name in names:
            assert name not in b_envs
            assert name not in seen_env
            seen_env.add(name)
    for name, row in CTAN_ENVS.items():
        assert name not in b_envs
        assert name not in seen_env
        if isinstance(row, tuple) and len(row) == 3:  # noqa: PLR2004
            assert len(compile_xparse(row[0])) == len(row[1])
    for attr in ("policy", "package", "ph_type", "star_in_slot"):
        assert attr not in CmdEntry.__slots__
    for attr in ("policy", "package"):
        assert attr not in EnvEntry.__slots__
    assert not hasattr(CmdFlags, "NO_TEXT_HEAD")
    assert not hasattr(EnvFlags, "PROTECT_BODY")
    assert not hasattr(ArgParam, "long")

    # 守卫确实拒绝跨包重复字面与阴影条目
    with pytest.raises(ValueError, match="shadow cmd literal vs cmd literal"):
        build_ctan_cmds(
            {}, {"a": frozenset({"foo"}), "b": frozenset({"foo"})}, {}, frozenset()
        )
    dup_cmd = next(iter(CTAN_MACROS))
    with pytest.raises(ValueError, match="shadow cmd macro vs builtin"):
        build_ctan_cmds(
            {dup_cmd: BUILTIN_CMDS["section"]}, {}, CTAN_MACROS, frozenset()
        )
    dup_env = next(iter(CTAN_ENVS))
    with pytest.raises(ValueError, match="shadow env vs builtin"):
        build_ctan_envs({dup_env: BUILTIN_ENVS["tabular"]}, {}, CTAN_ENVS)
    cmds_tmp: dict[str, CmdEntry] = {}
    _merge_cmd(cmds_tmp, "x", CmdFlags.NONE, compile_xparse("m"))
    with pytest.raises(ValueError, match="conflicting cmd spec"):
        _merge_cmd(cmds_tmp, "x", CmdFlags.NONE, compile_xparse("om"))
    envs_tmp: dict[str, EnvEntry] = {}
    _merge_env(envs_tmp, "e", EnvFlags.NONE, compile_xparse("om"))
    with pytest.raises(ValueError, match="conflicting env spec"):
        _merge_env(envs_tmp, "e", EnvFlags.NONE, compile_xparse("mom"))


def test_registry_semantics_and_fallback_whitelist() -> None:
    """F6/F7/F8：核心表项语义正确、无污染、``fallback_cmd`` 遵循 4 行白名单。"""
    assert "footnotemark" not in TRANSPARENT_NAMES
    assert "footnotemark" in TRANSPARENT_HEAD_SPEC
    for name in TRANSPARENT_HEAD_SPEC:
        e = REGISTRY.lookup_cmd(name)
        assert e is not None
        assert (name in TRANSPARENT_NAMES) is (CmdFlags.TRANSPARENT in e.flags)

    # F6 签名与环境位标
    assert [p.kind.value for p in REGISTRY.lookup_env("array*").spec] == ["m", "o", "m"]  # type: ignore[union-attr]
    assert [p.kind.value for p in REGISTRY.lookup_env("NiceTabular*").spec] == [
        "m",
        "o",
        "m",
    ]  # type: ignore[union-attr]
    for env in (
        "Bmatrix*",
        "bmatrix*",
        "matrix*",
        "pmatrix*",
        "smallmatrix*",
        "vmatrix*",
    ):
        assert EnvFlags.MATH in REGISTRY.lookup_env(env).flags  # type: ignore[union-attr]
    assert [p.kind.value for p in REGISTRY.lookup_cmd("titleformat").spec] == list(
        "smommmmo"
    )  # type: ignore[union-attr]
    assert EnvFlags.COLSPEC not in REGISTRY.lookup_env("sidewaystable").flags  # type: ignore[union-attr]
    tab_star = REGISTRY.lookup_env("tabular*")
    assert tab_star is not None
    assert (tab_star.flags & (EnvFlags.PROTECTED | EnvFlags.ALIGN)) == (
        EnvFlags.PROTECTED | EnvFlags.ALIGN
    )
    for env in (
        "NiceArray",
        "pNiceArray",
        "bNiceArray",
        "BNiceArray",
        "vNiceArray",
        "VNiceArray",
    ):
        assert EnvFlags.MATH in REGISTRY.lookup_env(env).flags  # type: ignore[union-attr]
    assert REGISTRY.lookup_cmd("addcontentsline").spec[2].role is ArgRole.TEXT  # type: ignore[union-attr]
    assert REGISTRY.lookup_cmd("addtocontents").spec[1].role is ArgRole.TEXT  # type: ignore[union-attr]
    restatable_arg0 = REGISTRY.lookup_env("restatable").spec[0]  # type: ignore[union-attr]
    assert restatable_arg0.role is ArgRole.KEY
    assert restatable_arg0.ident_kind is None
    cref_flags = REGISTRY.lookup_cmd("Crefrange").flags  # type: ignore[union-attr]
    assert (cref_flags & (CmdFlags.REF | CmdFlags.NONTEXT_MARK)) == (
        CmdFlags.REF | CmdFlags.NONTEXT_MARK
    )
    assert EnvFlags.VERB_BODY not in REGISTRY.lookup_env("listing").flags  # type: ignore[union-attr]
    assert REGISTRY.envs_with(EnvFlags.VERB_BODY) <= REGISTRY.envs_with(
        EnvFlags.OPAQUE_BODY
    )
    for dropped in ("promptbox", "samplebox", "notationbox", "takeawaybox"):
        assert REGISTRY.lookup_env(dropped) is None
    assert REGISTRY.lookup_cmd("setkeys").spec[2].ident_kind is SlotIdentKind.STRICT  # type: ignore[union-attr]
    assert [p.kind.value for p in REGISTRY.lookup_cmd("newcolumntype").spec] == list(
        "moom"
    )  # type: ignore[union-attr]
    assert [p.kind.value for p in REGISTRY.lookup_env("xtabular").spec] == list("mm")  # type: ignore[union-attr]

    # F7 fallback_cmd 白名单与 CmdFlags.MATH 去污
    for denied in ("newtcolorbox", "addplot", "ul", "vbox", "def"):
        assert REGISTRY.fallback_cmd(denied) is None, f"should deny: {denied}"
    for allowed in ("bigbreak", "titlepage", "alpha", "textbf"):
        assert REGISTRY.fallback_cmd(allowed) is not None, f"should allow: {allowed}"
    math_cmds = REGISTRY.cmds_with(CmdFlags.MATH)
    for bad in ("cr", "And", "llap", "hhline", "textdiscount", "strut"):
        assert bad not in math_cmds, f"pollutant in MATH: {bad}"
    for arrow in ("xleftarrow", "xrightarrow"):
        e = REGISTRY.lookup_cmd(arrow)
        assert e is not None
        assert CmdFlags.MATH in e.flags
        assert [p.kind.value for p in e.spec] == ["o", "m"]

    # F8 mark.py / gullet/names.py 对齐
    assert rec_mark._mark_arg_spec("R") is None  # noqa: SLF001
    assert rec_mark._mark_arg_spec("r") == ("nontext",)  # noqa: SLF001
    assert rec_mark._mark_arg_spec("include") == ("opt", "nontext")  # noqa: SLF001
    assert "includeonly" in rec_mark._MARK_NONTEXT_CS  # noqa: SLF001
    assert "newtheorem" not in rec_mark._MARK_NONTEXT_CS  # noqa: SLF001
    assert "footnotemark" in gullet_names._BUILTINS  # noqa: SLF001
    assert "endcsname" not in gullet_names._EAGER_PRIMS  # noqa: SLF001


def test_compile_xparse_modifiers_and_strict_validation() -> None:
    """F2：``compile_xparse`` 保真并严格拒绝非法修饰符、空定界与悬空 ``+``/``!``。"""
    spec = compile_xparse(
        "+m g G{gd} l d < > O0 D<>{{a{b}}} r|| R(){rd} t+ s e{^ _} E{^_}{{x}{y}}",
        lex_defaults=True,
        strict=True,
    )
    assert [p.kind for p in spec] == [
        ParamKind.MAND,
        ParamKind.OPT_GROUP,
        ParamKind.OPT_GROUP,
        ParamKind.UNTIL_GROUP,
        ParamKind.DELIM_OPT,
        ParamKind.OPT,
        ParamKind.DELIM_OPT,
        ParamKind.DELIM_REQ,
        ParamKind.DELIM_REQ,
        ParamKind.TEST,
        ParamKind.STAR,
        ParamKind.EMBEL,
        ParamKind.EMBEL,
    ]
    assert (spec[4].open_ch, spec[4].close_ch) == ("<", ">")
    assert spec[5].default == "0"
    assert (spec[7].open_ch, spec[7].close_ch) == ("|", "|")
    assert spec[11].embel_chars == "^_"
    assert split_embel_defaults(spec[12].default or "", strict=True) == ("x", "y")
    assert compile_xparse("O\\relax", strict=True)[0].default == "\\relax"

    for bad in ("d<", "E{^_}", "e{}", "e{^^}", "u{}", "z", "x"):
        with pytest.raises(ValueError):  # noqa: PT011
            compile_xparse(bad, strict=True)
    with pytest.raises(ValueError, match="unclosed group"):
        split_embel_defaults("{a", strict=True)


def test_gullet_embel_delims_and_decl_rejections() -> None:
    """F2：``e``/``E`` 多槽独立、``r||`` 同字符定界、catcode-12 ``}`` 与声明期拒绝。"""
    out = _expand(
        "\\NewDocumentCommand{\\emdef}{m E{^ _}{{X}{Y}}}{pre #1(#2|#3) post}"
        "\\emdef{a}; \\emdef{b}^\\alpha; \\emdef{c}_1^2"
    )
    assert "pre a(X|Y) post" in out
    assert "pre b(\\alpha|Y) post" in out
    assert "pre c(2|1) post" in out

    assert "pre hi" in _expand("\\NewDocumentCommand{\\barp}{r||}{pre #1}\\barp|hi|")
    assert "pre hi" in _expand("\\NewDocumentCommand{\\angp}{d < >}{pre #1}\\angp<hi>")

    for bad_spec in ("v", "b", "n", "x"):
        g_bad = Gullet(f"\\NewDocumentCommand{{\\bad}}{{{bad_spec}}}{{#1}}")
        g_bad.expand_all()
        assert any(w.kind == "def_parse_fail" for w in g_bad.warnings), bad_spec

    # catcode-12 '}' 不得误闭合 g 参数组
    g_cat = Gullet("\\NewDocumentCommand{\\optg}{g}{[#1]}")
    g_cat.expand_all()
    toks = [
        Tok("lbrace", "{", (0, 0, 1)),
        Tok("other", "}", (0, 1, 2)),
        Tok("rbrace", "}", (0, 2, 3)),
    ]
    g_cat.unread(toks)
    res_g = g_cat._read_grouping(g_cat._trace, "{", "}")  # noqa: SLF001
    assert res_g is not None
    assert [t.text for t in res_g] == ["}"]


def test_tex_params_validation_and_hash_folding() -> None:
    r"""F3：``\def`` 参数顺序校验、``#{`` 强制 ``{`` 与连续 ``#`` 游程折半。"""
    tp = compile_tex_params(list(Mouth("#1:#2#{", -1)), has_brace=True)
    assert tp is not None
    assert [(p.kind, p.brace_after) for p in tp] == [
        (ParamKind.UNTIL, False),
        (ParamKind.UNTIL_GROUP, False),
    ]
    tp0 = compile_tex_params(list(Mouth("#{", -1)), has_brace=True)
    assert tp0 is not None
    assert [(p.kind, p.brace_after) for p in tp0] == [(ParamKind.LITERAL, True)]
    for bad in ("#2#1", "#0", "#1#3", "#1#{#2", "##"):
        assert compile_tex_params(list(Mouth(bad, -1)), has_brace=True) is None, bad

    assert "a:{x}" in _expand("\\def\\a#1:{#1:}\\a a:{x}")
    assert "pre p{x}" in _expand("\\def\\b#1#{pre #1}\\b p{x}")
    out_b_fail = _expand("\\def\\b#1#{pre #1}\\b px")
    assert "pre " not in out_b_fail
    assert "\\bpx" in out_b_fail

    assert "OK{z}" in _expand("\\def\\c#{OK}\\c{z}")
    out_c_fail = _expand("\\def\\c#{OK}\\c z")
    assert "OK" not in out_c_fail
    assert "\\cz" in out_c_fail

    folded_toks, did_fold = _DefCmd._fold_double_hashes(list(Mouth("####1", -1)))  # noqa: SLF001
    assert did_fold
    assert "".join(t.text for t in folded_toks) == "##1"
    out = _expand("\\def\\outer#1{\\def\\inner####1{pre #1/####1}\\inner{Q}}\\outer{P}")
    assert "pre P/Q" in out


def test_ctan_zero_protect_isolated_from_protect_names() -> None:
    """R1：``CTAN_ZERO_PROTECT`` 仅标 ``PROTECT_ZERO``，不污染 ``PROTECT_NAMES`` 或 ``_MARK_NONTEXT_CS``。"""
    assert "doublespacing" not in PROTECT_NAMES
    assert "bigbreak" not in PROTECT_NAMES
    assert REGISTRY.fallback_cmd("doublespacing") is not None
    assert REGISTRY.fallback_cmd("bigbreak") is not None
    assert "doublespacing" not in rec_mark._MARK_NONTEXT_CS  # noqa: SLF001
    assert "bigbreak" not in rec_mark._MARK_NONTEXT_CS  # noqa: SLF001

    doc = (
        "\\documentclass{article}\\begin{document}\n"
        "\\doublespacing {Hello world} \\bigbreak {Next paragraph}\n"
        "{\\doublespacing} Hello tail words.\n"
        "\\end{document}\n"
    )
    res = parse_tex(doc)
    joined = "\n".join(c.content for c in res.chunks)
    assert "Hello world" in joined
    assert "Next paragraph" in joined
    assert "Hello tail words." in joined
    assert not any(w.kind == "keyarg_unbound" for w in res.warnings)


def test_segmenter_pending_delims_and_opt_group() -> None:
    r"""R2：统一游标正确处理可选 ``g``（含嵌套花括、不误吞 ``[...]``）、必选 ``r()``/``r[)`` 与跨组 ``UNTIL_GROUP``。"""
    from texlate.latex.cursor import SliceCursor, read_args  # noqa: PLC0415

    sp_g = compile_xparse("g")
    cur_g = SliceCursor(list(Mouth("{a{b}} rest", 0)), ["{a{b}} rest"])
    res_g = read_args(cur_g, sp_g, strict=False)
    assert res_g.args[0].present is True
    assert "".join(t.text for t in res_g.args[0].toks) == "a{b}"

    cur_b = SliceCursor(list(Mouth("[Bracket] rest", 0)), ["[Bracket] rest"])
    res_b = read_args(cur_b, sp_g, strict=False)
    assert res_b.args[0].present is False

    doc = (
        "\\documentclass{article}\n"
        "\\NewDocumentCommand{\\optgrp}{g}{\\special{#1}}\n"
        "\\NewDocumentCommand{\\reqpair}{r()}{\\special{#1}}\n"
        "\\NewDocumentCommand{\\reqmix}{r[) m}{\\special{#1#2}}\n"
        "\\def\\ug#1#{\\special{#1}}\n"
        "\\begin{document}\n"
        "\\optgrp{a{b}} Keep one.\n"
        "\\optgrp[Bracket prose] Keep two.\n"
        "{\\optgrp{c{d}}} Keep one b.\n"
        "{\\optgrp[Bracket b]} Keep two b.\n"
        "\\reqpair{Stay r1} Keep r1.\n"
        "\\reqmix{Stay r2} Keep r2.\n"
        "{\\ug} prefix{group} Keep three.\n"
        "\\end{document}\n"
    )
    res = parse_tex(doc)
    macros = [v for k, v in res.ph_map.items() if k.startswith("[[MACRO_")]
    assert "\\optgrp{a{b}}" in macros
    assert "\\optgrp{c{d}}" in macros
    assert "\\reqpair" in macros
    assert "\\reqmix" in macros
    assert "\\ug} prefix{group}" in macros
    chunks = "\n".join(c.content for c in res.chunks)
    assert "a{b}" not in chunks
    assert "c{d}" not in chunks
    assert "Keep one." in chunks
    assert "Bracket prose" in chunks
    assert "Bracket b" in chunks
    assert "Stay r1" in chunks
    assert "Stay r2" in chunks
    assert "prefix" not in chunks
    assert "Keep three." in chunks


def test_tail_scan_dimexpr_and_glueexpr() -> None:
    r"""LL(1) ``scan_tex_tail`` 支持 ``\dimexpr``/``\glueexpr`` 含括号算术与可选 ``\relax``。"""
    from texlate.latex.segmenter.tail_scan import scan_tex_tail  # noqa: PLC0415

    cases = [
        (r"\dimexpr(\textwidth-2cm)/2\relax", "dimen"),
        (r"\glueexpr 1em plus 2pt minus 1pt\relax", "dimen"),
        (r"=\dimexpr 10pt + 2\baselineskip\relax", "assign"),
    ]
    for expr, kind in cases:
        assert scan_tex_tail(expr + " prose", 0, kind) == len(expr), expr

    doc = (
        "\\documentclass{article}\\begin{document}\n"
        "Before this expression sentence has enough words "
        "\\hskip\\dimexpr(\\textwidth-2cm)/2\\relax "
        "and \\vskip\\glueexpr 1em plus 2pt minus 1pt\\relax "
        "after prose sentence continues with enough words.\n"
        "\\end{document}\n"
    )
    res = parse_tex(doc)
    joined = "\n".join(c.content for c in res.chunks)
    assert "textwidth" not in joined
    assert "Before this expression" in joined
    assert "after prose sentence" in joined
