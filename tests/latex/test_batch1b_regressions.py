r"""Batch 1B 回归测试：cond / ctan_data / inputs / cursor / defcmd / decls / prose。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from conftest import text_of

from texlate.latex import parse_tex
from texlate.latex.argspec import compile_xparse
from texlate.latex.cursor import (
    BridgeCursor,
    SliceCursor,
    StreamCursor,
    _read_delimited,
    read_args,
    read_group,
    read_grouping,
)
from texlate.latex.gullet import ArgMismatch, Gullet
from texlate.latex.gullet.defcmd import _DefCmd
from texlate.latex.inputs import resolve_input, resolve_tex_input
from texlate.latex.mouth import Mouth
from texlate.latex.prose import is_translatable_cell
from texlate.latex.segmenter.tok import _ListSource
from texlate.latex.tables import REGISTRY, CmdFlags, EnvFlags

if TYPE_CHECKING:
    from pathlib import Path


def _expand(tex: str) -> tuple[str, Gullet]:
    g = Gullet(tex)
    return text_of(g.expand_all()), g


def test_cond_failed_eval_preserves_operands() -> None:
    r"""``_eval_if`` 求值失败返回 ``None`` 时必须回压全部已读操作数。"""
    out_x, _ = _expand(r"\ifx\foo\bar T\else F\fi")
    assert out_x == r"\ifx\foo\barT\elseF\fi"

    out_def, _ = _expand(r"\ifdefined\unk T\else F\fi")
    assert out_def == r"\ifdefined\unkT\elseF\fi"

    out_num, _ = _expand(r"\ifnum\cnt=1 T\else F\fi")
    assert out_num == r"\ifnum\cnt=1 T\elseF\fi"

    out_dim, _ = _expand(r"\ifdim 10pt>5pt T\else F\fi")
    assert out_dim == r"\ifdim10pt>5pt T\elseF\fi"


def test_ifcat_compares_token_kind() -> None:
    r"""``\ifcat`` 按 token kind 比较，不再误把非字母字符判等。"""
    out_diff, _ = _expand(r"\ifcat{[ YES\else NO\fi")
    assert out_diff == "NO"
    out_math, _ = _expand(r"\ifcat$# YES\else NO\fi")
    assert out_math == "NO"
    out_same, _ = _expand(r"\ifcat ab YES\else NO\fi")
    assert out_same == " YES"


def test_ifundefined_inside_iffalse_does_not_nest() -> None:
    r"""无 ``\fi`` 的三参 ``\ifundefined`` 在 ``\iffalse`` 内不得吞掉外层 ``\fi``。"""
    out, g = _expand(r"\iffalse \ifundefined{foo}{Y}{N} \else KEEP\fi TAIL")
    assert not any(w.kind == "if_unterminated" for w in g.warnings)
    assert "KEEP" in out
    assert "TAIL" in out

    out_alias, g_alias = _expand(
        r"\let\myif\ifundefined\iffalse \myif{foo}{Y}{N} \else KEEP\fi TAIL"
    )
    assert not any(w.kind == "if_unterminated" for w in g_alias.warnings)
    assert "KEEP" in out_alias
    assert "TAIL" in out_alias


def test_ctan_underscore_accent_verb_and_nicematrix() -> None:
    r"""修复 ``\_`` 吞字、重音 ``\^`` 分裂、``verb``/``lstinline`` 误项及 ``NiceMatrix`` 体角色。"""
    us = REGISTRY.lookup_cmd("_")
    assert us is not None
    assert CmdFlags.LITERAL in us.flags
    assert not us.spec

    hat = REGISTRY.lookup_cmd("^")
    assert hat is not None
    assert CmdFlags.LITERAL in hat.flags
    assert not hat.spec

    for cs in ("verb", "verb*", "lstinline"):
        assert REGISTRY.lookup_cmd(cs) is None

    for env in (
        "NiceMatrix",
        "pNiceMatrix",
        "bNiceMatrix",
        "BNiceMatrix",
        "vNiceMatrix",
        "VNiceMatrix",
        "NiceArrayWithDelims",
    ):
        e = REGISTRY.lookup_env(env)
        assert e is not None, env
        assert EnvFlags.MATH in e.flags, env
        assert e.body_role == "math", env

    doc = (
        "\\documentclass{article}\\begin{document}\n"
        "Testing identifier foo\\_bar inside a long enough English sentence.\n"
        "\\end{document}\n"
    )
    res = parse_tex(doc)
    assert "foo\\_bar" in res.ph_map.values()
    assert text_of(Gullet(r"foo\_bar").expand_all()) == r"foo\_bar"


def test_resolve_input_rejects_dir_and_fixes_basename_double_ext(
    tmp_path: Path,
) -> None:
    r"""``resolve_input`` 拒同名目录，且 ``allow_basename`` 不拼双后缀 ``.tex.tex``。"""
    sub = tmp_path / "sub"
    sub.mkdir()
    (tmp_path / "foo").mkdir()
    root2 = tmp_path / "root2"
    root2.mkdir()
    target = root2 / "foo.tex"
    target.write_text("REAL", encoding="utf-8")

    hit = resolve_input("foo", str(tmp_path), str(root2))
    assert hit == str(target.resolve())

    ch = root2 / "ch1.tex"
    ch.write_text("CH1", encoding="utf-8")
    hit2 = resolve_tex_input(
        "missing/ch1.tex",
        [root2],
        exts=(".tex", ".TEX"),
        allow_bare=True,
        allow_basename=True,
    )
    assert hit2 == ch.resolve()


def test_input_includestandalone_and_import_star(tmp_path: Path) -> None:
    r"""``\includestandalone*[opts]{f}`` 与 ``\import*{dir}{file}`` 正常解析。"""
    sa = tmp_path / "sa.tex"
    sa.write_text(
        "\\documentclass{article}\\begin{document}SA_OK\\end{document}",
        encoding="utf-8",
    )
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "part.tex").write_text("IMP_OK", encoding="utf-8")

    g = Gullet(
        r"\includestandalone*[width=0.5\textwidth]{sa} \import*{sub}{part}",
        root_dir=str(tmp_path),
    )
    out = text_of(g.expand_all())
    assert "SA_OK" in out
    assert "IMP_OK" in out
    assert not g.warnings


def test_cursor_strict_unclosed_and_real_rbrace_and_embel_rollback() -> None:
    r"""未闭 ``{``/``$`` 抛 ``ArgMismatch``，``read_delimited`` 保真 ``}``，``e`` 未闭 ``{`` 全回滚。"""
    toks_open = list(Mouth("{abc", 0))
    cur_open = SliceCursor(toks_open, ["{abc"])
    with pytest.raises(ArgMismatch):
        read_args(cur_open, compile_xparse("m"), strict=True)

    toks_math = list(Mouth("$x+1", 0))
    cur_math = SliceCursor(toks_math, ["$x+1"])
    with pytest.raises(ArgMismatch):
        read_args(cur_math, compile_xparse("m"), strict=True)

    toks_d = list(Mouth("{ab}:rest", 0))
    cur_d = SliceCursor(toks_d, ["{ab}:rest"])
    res_d = _read_delimited(cur_d, list(Mouth(":", 0)), strict=True)
    assert res_d is not None
    _inner, raw = res_d
    assert raw[3] is toks_d[3]
    assert raw[3].pos == toks_d[3].pos

    toks_e = list(Mouth("^{unclosed", 0))
    cur_e = SliceCursor(toks_e, ["^{unclosed"])
    res_e = read_args(cur_e, compile_xparse("e{^_}"), strict=False)
    assert res_e.args[0].present is False
    assert cur_e.peek(0) is toks_e[0]


def test_prefix_failure_preserves_prefix_and_empty_name_rejected() -> None:
    r"""前缀定义失败保留 ``\global``/``\long``，``\newcommand{{}}`` 不写空键。"""
    out_def, g_def = _expand(r"\global\long\def\bad{unterminated")
    assert out_def == r"\global\long\def\bad{unterminated"
    assert g_def.macros.lookup("bad") is None

    out_let, _ = _expand(r"\global\let 123")
    assert out_let == r"\global\let123"

    out_nif, g_nif = _expand(r"\global\newif\foo")
    assert out_nif == r"\global\newif\foo"
    assert sum(w.kind == "def_parse_fail" for w in g_nif.warnings) == 1

    _, g_empty = _expand(r"\newcommand{{foo}}{bar}")
    assert g_empty.macros.lookup("") is None
    assert any(w.kind == "def_parse_fail" for w in g_empty.warnings)


def test_fold_double_hashes_rejects_mixed_or_odd_ptext() -> None:
    r"""``ptext`` 仅全员 ``##`` 时折半；``body`` 奇数 ``#`` 按 ``(run+1)//2`` 保留余 ``#``。"""
    out_odd, g_odd = _expand(r"\def\bad###1{#1}")
    assert out_odd == r"\def\bad###1{#1}"
    assert g_odd.macros.lookup("bad") is None

    out_mix, g_mix = _expand(r"\def\mix#1##2{#1#2}")
    assert out_mix == r"\def\mix#1##2{#1#2}"
    assert g_mix.macros.lookup("mix") is None

    folded, did = _DefCmd._fold_double_hashes(list(Mouth("###1", -1)))  # noqa: SLF001
    assert did is True
    assert "".join(t.text for t in folded) == "##1"


def test_is_translatable_cell_blocks_digit_heavy_short_cells() -> None:
    r"""短数字密集格按 ``core.split()`` 拦截，正常散文格放行。"""
    assert is_translatable_cell("method1 baseline2 variant3 ablation4") is False
    assert is_translatable_cell("The proposed method achieves higher accuracy") is True


def test_batch2b_cursor_recording_and_strict_unsupported() -> None:
    r"""``skip_ws=False`` 失配不启录制、``BridgeCursor.finalize(abort=True)`` 释录制态、``strict`` 拒 ``n/v/b``。"""
    tail_fast = StreamCursor(_ListSource(list(Mouth("abc", 0))), ["abc"])
    assert read_group(tail_fast, brace=True) is None
    assert tail_fast._recording is False  # noqa: SLF001
    assert read_grouping(tail_fast, "[", "]", skip_ws=False) is None
    assert tail_fast._recording is False  # noqa: SLF001

    head = SliceCursor(list(Mouth("[a", 0)), ["[a", "] rest"])
    tail = StreamCursor(_ListSource(list(Mouth("] rest", 0))), ["[a", "] rest"])
    bridge = BridgeCursor(head, tail, origin_fid=0)
    assert bridge.next() is not None
    assert bridge.next() is not None
    assert bridge.next() is not None
    bridge.finalize(abort=True)
    assert tail._recording is False  # noqa: SLF001
    assert tail._undo == []  # noqa: SLF001

    for sig in ("n", "v", "b"):
        cur = SliceCursor(list(Mouth("{x}", 0)), ["{x}"])
        with pytest.raises(ArgMismatch):
            read_args(cur, compile_xparse(sig), strict=True)
