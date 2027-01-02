r"""显示数学后置标点清理、混配括号修复、``PhType.DMATH`` 与提示词规范单测。"""

from __future__ import annotations

from texlate.latex import parse_tex, reconstruct
from texlate.latex.dmath import build_dmath_meta
from texlate.latex.model import PhType
from texlate.latex.reconstruct import (
    reconstruct_with_spans,
    splice_emit_issues,
    validate_result,
)
from texlate.latex.reconstruct.core import _apply_pending_dmath, _push_with_dmath
from texlate.latex.reconstruct.fix import (
    cjk_mixed_paren_fix,
    cjk_punct_macro_break_fix,
)
from texlate.llm.protocol import placeholders, prompts

_DOC = "\\documentclass{article}\n\\begin{document}\n%s\n\\end{document}\n"


def _dmath_fix_pair(dmath_body: str, after: str) -> str:
    """用扫描期 ``build_dmath_meta`` + 运行期 ``_apply_pending_dmath`` 验证单个 DMATH 邻接标点。"""
    meta = build_dmath_meta(dmath_body)
    if meta.is_subequations:
        return dmath_body + after
    tail_off = (
        len(dmath_body) - meta.punct_insert_pos if meta.punct_insert_pos >= 0 else -1
    )
    prev, _sp, nxt, _nxt_sp, _consumed = _apply_pending_dmath(
        dmath_body, {}, (meta, tail_off), after
    )
    return prev + nxt


# ---------------------------------------------------------------- build_dmath_meta + 原地邻接标点


class TestPostDisplayMathPunctFix:
    """显示数学闭合符后孤立标点的原地修复（分支 A 删重复 + 分支 B 折入）。"""

    def test_duplicate_punct_env_and_brackets(self) -> None:
        cases = [
            (
                "\\begin{equation}x=1.\\end{equation}",
                "。学习率为正。",
                "\\begin{equation}x=1.\\end{equation}学习率为正。",
            ),
            (
                "\\begin{equation*}x=1,\\end{equation*}",
                "，其中 $x>0$。",
                "\\begin{equation*}x=1,\\end{equation*}其中 $x>0$。",
            ),
            (
                "\\begin{align}a&=b;\\end{align}",
                "；同理可得。",
                "\\begin{align}a&=b;\\end{align}同理可得。",
            ),
            (
                "\\begin{gather}a=b:\\end{gather}",
                "：如下。",
                "\\begin{gather}a=b:\\end{gather}如下。",
            ),
            (
                "\\[ x = 1. \\]",
                " 。后续内容。",
                "\\[ x = 1. \\]后续内容。",
            ),
            (
                "$$ x = 1, $$",
                "，其中 $x$ 为实数。",
                "$$ x = 1, $$其中 $x$ 为实数。",
            ),
        ]
        for body, after, want in cases:
            assert _dmath_fix_pair(body, after) == want

    def test_duplicate_punct_inner_wrappers(self) -> None:
        cases = [
            (
                "\\begin{equation}\n\\begin{aligned}\nx&=1.\n\\end{aligned}\n\\end{equation}",
                "。显式界如下。",
            ),
            (
                "\\begin{equation}\n\\begin{split}\nx&=1,\n\\end{split}\n\\end{equation}",
                "，其中 $x>0$。",
            ),
            (
                "\\begin{equation}\n\\begin{gathered}\nx=1.\n\\end{gathered}\n\\end{equation}",
                "。结论成立。",
            ),
            (
                "\\begin{equation}\n\\begin{cases}1&x>0\\\\0&x\\le0.\\end{cases}\n\\end{equation}",
                "。注。",
            ),
            (
                "\\begin{equation}\n\\begin{dcases}1&x>0,\\end{dcases}\n\\end{equation}",
                "，于是。",
            ),
            (
                "\\begin{equation}\n\\begin{rcases}a=1.\\end{rcases}\n\\end{equation}",
                "。完毕。",
            ),
        ]
        for body, after in cases:
            assert _dmath_fix_pair(body, after) == body + after[1:]

    def test_duplicate_punct_trailing_metadata_and_comment(self) -> None:
        body = (
            "\\begin{equation}\n"
            "x = 1. % trailing comment.\n"
            "\\label{eq:one}\\tag*{($\\star$)}\\nonumber\\notag\\\\[4pt]\\quad\\qquad\\,\\;\\:\\!~\\hspace{1em}\\hfill\\phantom{a}\n"
            "\\end{equation}"
        )
        assert _dmath_fix_pair(body, "。\n后续。") == body + "\n后续。"

    def test_duplicate_punct_text_wrapper(self) -> None:
        b1 = "\\begin{equation}x = 1\\text{, }\\label{eq:t}\\end{equation}"
        assert _dmath_fix_pair(b1, "，其中 $x$。") == b1 + "其中 $x$。"
        b2 = "\\begin{equation}x = 1\\mbox{.}\\end{equation}"
        assert _dmath_fix_pair(b2, "。结束。") == b2 + "结束。"

    def test_branch_b_fold_punct_into_math(self) -> None:
        assert (
            _dmath_fix_pair("\\[ R_t \\to R_t^* \\]", "，则结论成立。")
            == "\\[ R_t \\to R_t^*, \\]则结论成立。"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}\nx = 1 % note\n\\label{eq:b}\n\\end{equation}",
                "。后续。",
            )
            == "\\begin{equation}\nx = 1. % note\n\\label{eq:b}\n\\end{equation}后续。"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}\n\\begin{aligned}\nx &= 1\n\\end{aligned}\n\\end{equation}",
                "；因此。",
            )
            == "\\begin{equation}\n\\begin{aligned}\nx &= 1;\n\\end{aligned}\n\\end{equation}因此。"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}\n\\begin{cases}1&x>0\\end{cases}\n\\end{equation}",
                "。结论。",
            )
            == "\\begin{equation}\n\\begin{cases}1&x>0\\end{cases}.\n\\end{equation}结论。"
        )
        keep_colon = "\\[ x = 1 \\]"
        assert (
            _dmath_fix_pair(keep_colon, "：定义如下。") == keep_colon + "：定义如下。"
        )

    def test_safety_boundaries(self) -> None:
        # 端到端：双 $$ 相邻
        src = _DOC % "Alpha paragraph words $$x = 1$$ $$y = 2$$ beta words here."
        res = parse_tex(src)
        c0 = res.chunks[0]
        p1, p2 = [p for p in c0.placeholders if p.startswith("[[DMATH_")]
        assert reconstruct(res, {c0.id: f"甲 {p1}。{p2} 乙"}).count("$$x = 1.$$") == 1
        # 不跨空行 \n\n
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1.\\end{equation}", "\n\n。新段。")
            == "\\begin{equation}x = 1.\\end{equation}\n\n。新段。"
        )
        # 省略号不动
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1.\\end{equation}", "... 省略。")
            == "\\begin{equation}x = 1.\\end{equation}... 省略。"
        )
        # subequations 容器跳过
        sub_eq = "\\begin{subequations}\\begin{align}x=1\\end{align}\\end{subequations}"
        assert _dmath_fix_pair(sub_eq, "。后续。") == sub_eq + "。后续。"
        # 换行保留
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1.\\end{equation}", "\n  。后续。")
            == "\\begin{equation}x = 1.\\end{equation}\n后续。"
        )
        # 跨 \TlxSE{} 的 3 段后继流：跳过 \TlxSE{} 后继续剥除重复句号
        dbody = "\\begin{equation}x = 1.\\end{equation}"
        dmeta = build_dmath_meta(dbody)
        segs: list[str] = []
        sps: list[dict[int, tuple[int, int]]] = []
        pend, pidx = _push_with_dmath(
            segs, sps, None, -1, dbody, {}, (dmeta, len(dbody) - dmeta.punct_insert_pos)
        )
        pend, pidx = _push_with_dmath(segs, sps, pend, pidx, r"\TlxSE{}", {}, None)
        _push_with_dmath(segs, sps, pend, pidx, "。后续。", {}, None)
        assert "".join(segs) == dbody + r"\TlxSE{}后续。"
        # 注释与 verbatim 体内不动（端到端）
        cmt = (
            _DOC
            % "% \\begin{equation}x=1.\\end{equation}。comment\nBody text long enough."
        )
        assert reconstruct(parse_tex(cmt)) == cmt
        verb = (
            _DOC
            % "\\begin{verbatim}\\begin{equation}x=1.\\end{equation}。\\end{verbatim}\nBody text long enough."
        )
        assert reconstruct(parse_tex(verb)) == verb

    def test_control_space_before_end_not_fused(self) -> None:
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1\\ \\end{equation}", "。后续")
            == "\\begin{equation}x = 1.\\ \\end{equation}后续"
        )
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1\\ \\end{equation}", ", where")
            == "\\begin{equation}x = 1,\\ \\end{equation} where"
        )
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1\\\t\\end{equation}", "。后续")
            == "\\begin{equation}x = 1.\\\t\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1\\\n\\end{equation}", "。后续")
            == "\\begin{equation}x = 1.\\\n\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1\\\\\\end{equation}", "。后续")
            == "\\begin{equation}x = 1.\\\\\\end{equation}后续"
        )
        lone_meta = build_dmath_meta("\\begin{equation}x = 1\\\\end{equation}")
        assert lone_meta.punct_insert_pos == -1
        assert build_dmath_meta(r"\[x = 1\\]").punct_insert_pos == -1

    def test_right_null_delimiter_folds_punct(self) -> None:
        assert (
            _dmath_fix_pair(
                "\\begin{equation}f(x)=\\left\\{\\begin{array}{l}a\\\\b\\end{array}\\right.\\end{equation}",
                "。后续",
            )
            == "\\begin{equation}f(x)=\\left\\{\\begin{array}{l}a\\\\b\\end{array}\\right..\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}\\left. x \\right.\\end{equation}", "，其中"
            )
            == "\\begin{equation}\\left. x \\right.,\\end{equation}其中"
        )

    def test_escaped_spacing_inside_text_wrapper(self) -> None:
        assert (
            _dmath_fix_pair(
                "\\begin{equation}x = 1\\text{\\,}\\end{equation}", "。后续"
            )
            == "\\begin{equation}x = 1.\\text{\\,}\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}x = 1\\text{\\:}\\end{equation}", "。后续"
            )
            == "\\begin{equation}x = 1.\\text{\\:}\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}x = 1\\text{\\;}\\end{equation}", "。后续"
            )
            == "\\begin{equation}x = 1.\\text{\\;}\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}x = 1\\text{\\.}\\end{equation}", "。后续"
            )
            == "\\begin{equation}x = 1\\text{\\.}.\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}x = 1\\mathrm{.}\\end{equation}", "。后续"
            )
            == "\\begin{equation}x = 1\\mathrm{.}\\end{equation}后续"
        )

    def test_single_source_display_math_envs(self) -> None:
        assert (
            _dmath_fix_pair("\\begin{displaymath}x = 1.\\end{displaymath}", "。后续")
            == "\\begin{displaymath}x = 1.\\end{displaymath}后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{IEEEeqnarray}{rCl}x &=& 1.\\end{IEEEeqnarray}", "。后续"
            )
            == "\\begin{IEEEeqnarray}{rCl}x &=& 1.\\end{IEEEeqnarray}后续"
        )
        assert (
            _dmath_fix_pair("\\begin{dmath}x = 1.\\end{dmath}", "。后续")
            == "\\begin{dmath}x = 1.\\end{dmath}后续"
        )

    def test_idempotency_consecutive_punct_and_minor_guards(self) -> None:
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1.\\end{equation}", "。。后续")
            == "\\begin{equation}x = 1.\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair("\\begin{equation}x = 1\\end{equation}", ".,后续")
            == "\\begin{equation}x = 1.\\end{equation}后续"
        )
        for ell in (".. 省略", "... 省略", "，... 省略"):
            assert (
                _dmath_fix_pair("\\begin{equation}x = 1.\\end{equation}", ell)
                == "\\begin{equation}x = 1.\\end{equation}" + ell
            )
        assert (
            _dmath_fix_pair("$$a \\\\[4pt] b.$$", "。后续") == "$$a \\\\[4pt] b.$$后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}x = 1. \\\\ [4pt]\\end{equation}", "。后续"
            )
            == "\\begin{equation}x = 1. \\\\ [4pt]\\end{equation}后续"
        )
        assert (
            _dmath_fix_pair(
                "\\begin{equation}x = 1. \\\\* [4pt]\\end{equation}", "。后续"
            )
            == "\\begin{equation}x = 1. \\\\* [4pt]\\end{equation}后续"
        )

    def test_cross_chunk_dmath_punct_lookahead(self) -> None:
        """真实跨 ``Chunk`` 邻接前瞻：chunk 0 末尾 DMATH 与 chunk 1 开头标点 + span 同步左移。"""
        from texlate.latex.gullet import ScopeMacroTable  # noqa: PLC0415
        from texlate.latex.model import (  # noqa: PLC0415
            Chunk,
            Piece,
            PieceKind,
            ScanResult,
            Span,
        )

        dbody = "\\begin{equation}x = 1.\\end{equation}"
        res = ScanResult(
            protected_tex="[[CHUNK_0]][[CHUNK_1]]",
            vtex=f"Intro {dbody}Next words here.",
            pieces=[
                Piece(PieceKind.CHUNK_REF, Span(0, 10), "[[CHUNK_0]]"),
                Piece(PieceKind.CHUNK_REF, Span(10, 20), "[[CHUNK_1]]"),
            ],
            chunks=[
                Chunk(
                    0,
                    "Intro [[DMATH_1]]",
                    "para",
                    Span(0, 10),
                    placeholders=["[[DMATH_1]]"],
                ),
                Chunk(1, "Next words here.", "para", Span(10, 20)),
            ],
            ph_map={"[[DMATH_1]]": dbody},
            macros=ScopeMacroTable(),
            ph_meta={"[[DMATH_1]]": build_dmath_meta(dbody)},
        )
        zh, spans = reconstruct_with_spans(
            res, {0: "考虑 [[DMATH_1]]", 1: "。接着推导。"}
        )
        assert zh == f"考虑 {dbody}接着推导。"
        assert zh[spans[1][0] : spans[1][1]] == "接着推导。"


# ---------------------------------------------------------------- cjk_mixed_paren_fix


class TestCjkMixedParenFix:
    """短 ASCII 标签混配括号修复（严格豁免嵌套与数学/注释）。"""

    def test_fixes_mixed_short_ascii_labels(self) -> None:
        assert cjk_mixed_paren_fix("(a）不同学习率下") == "(a)不同学习率下"
        assert cjk_mixed_paren_fix("见（i)和(ii）") == "见(i)和(ii)"
        assert cjk_mixed_paren_fix("结果 (1–3）显示") == "结果 (1–3)显示"
        assert cjk_mixed_paren_fix("（Fig. 1a)如下") == "(Fig. 1a)如下"

    def test_preserves_valid_nested_and_protected(self) -> None:
        samples = [
            "见（图 1(b)）所示。",
            "（\\mbox{\\cref{fig:a}(\\subref{fig:b})}）",
            "行内公式 $f(x）=1$ 不改。",
            r"\begin{equation}\text{f(x）}=1\end{equation}",
            "% 注释里 (a）不改\n正文。",
            "\\begin{verbatim}(a）\\end{verbatim}",
            "全角（中文）与（b–c）不动。",
        ]
        for s in samples:
            assert cjk_mixed_paren_fix(s) == s


# ---------------------------------------------------------------- emit & reconstruct


class TestReconstructAndEmitIntegration:
    """reconstruct 与 splice_emit_issues 双侧对称性验证。"""

    def test_splice_emit_issues_no_false_positive_after_dmath_punct_strip(self) -> None:
        src = (
            _DOC
            % "Consider\n\\begin{equation}x = 1.\\end{equation}\nNext we derive the bound."
        )
        res = parse_tex(src)
        assert res.chunks
        cid = res.chunks[0].id
        trans = {cid: "考虑[[DMATH_1]]。接着我们推导这一界限。"}
        zh = reconstruct(res, trans)
        assert "\\end{equation}接着我们推导这一界限。" in zh
        issues = splice_emit_issues(src, zh, trans, "main.tex")
        assert issues == []

    def test_reconstruct_identity_untouched(self) -> None:
        # 无译文（identity）路径逐字节保持原样
        src = _DOC % "\\begin{equation}x = 1.\\end{equation}。后续文字。\n(a）标签。"
        res = parse_tex(src)
        assert reconstruct(res) == src

    def test_reconstruct_with_spans_applies_fixes(self) -> None:
        src = _DOC % "See\n\\begin{equation}x = 1.\\end{equation}\nNext words (a) item."
        res = parse_tex(src)
        cid = res.chunks[0].id
        trans = {cid: "见[[DMATH_1]]。下述 (a）条目说明。"}
        zh, spans = reconstruct_with_spans(res, trans)
        assert "\\end{equation}下述 (a)条目说明。" in zh
        assert cid in spans


# ---------------------------------------------------------------- PhType.DMATH


class TestPhTypeDmath:
    """``PhType.DMATH`` 拆分与下游消费兼容性验证。"""

    def test_display_vs_inline_emission(self) -> None:
        body = (
            "Inline $x+1$ and \\(y+2\\), then "
            "\\begin{equation}a=1\\end{equation} and "
            "\\begin{align*}b&=2\\end{align*} and "
            "\\[c=3\\] and $$d=4$$ end."
        )
        src = _DOC % body
        res = parse_tex(src)
        assert validate_result(res) == []
        assert reconstruct(res) == src

        inline_vals = {v for k, v in res.ph_map.items() if k.startswith("[[MATH_")}
        disp_vals = {v for k, v in res.ph_map.items() if k.startswith("[[DMATH_")}
        assert inline_vals == {"$x+1$", "\\(y+2\\)"}
        assert disp_vals == {
            "\\begin{equation}a=1\\end{equation}",
            "\\begin{align*}b&=2\\end{align*}",
            "\\[c=3\\]",
            "$$d=4$$",
        }
        assert PhType.DMATH.name == "DMATH"
        # 显示数学占位符仍留在 chunk run 中，不触发硬切
        assert any(
            "[[DMATH_" in c.content and "Inline" in c.content for c in res.chunks
        )

    def test_group_scan_display_vs_inline(self) -> None:
        body = (
            "\\newcommand{\\mm}{inline $x$ and \\(y\\) disp \\[z\\] dd $$w$$}\n"
            "Text \\mm tail words here."
        )
        src = _DOC % body
        res = parse_tex(src)
        assert reconstruct(res) == src
        assert any(
            k.startswith("[[MATH_") and v == "$x$" for k, v in res.ph_map.items()
        )
        assert any(
            k.startswith("[[MATH_") and v == "\\(y\\)" for k, v in res.ph_map.items()
        )
        assert any(
            k.startswith("[[DMATH_") and v == "\\[z\\]" for k, v in res.ph_map.items()
        )
        assert any(
            k.startswith("[[DMATH_") and v == "$$w$$" for k, v in res.ph_map.items()
        )

    def test_xlat_placeholder_helpers_support_dmath(self) -> None:
        assert placeholders.is_placeholder_only("[[DMATH_1]]")
        assert placeholders.is_placeholder_only("  [[DMATH_1]] [[MATH_2]]  ")
        d = placeholders.diff("见 [[DMATH_1]]", "见 [[DMATH_1]]")
        assert d.ok
        d_miss = placeholders.diff("见 [[DMATH_1]]", "见公式")
        assert d_miss.missing == ["[[DMATH_1]]"]


# ---------------------------------------------------------------- prompts P2


class TestPromptRulesP2:
    """提示词版本号与 LaTeX/prose 域隔离验证。"""

    def test_prompt_version_and_latex_rules(self) -> None:
        assert prompts.PROMPT_VERSION == "xlat-prompt-2026-1228-sentgroups"
        latex_prefix = prompts.build_paper_prefix(prompt_domain="latex")
        assert "[[DMATH_n]]" in latex_prefix.system
        assert "NEVER append" in latex_prefix.system
        assert "(a）" in latex_prefix.system
        assert "（a)" in latex_prefix.system

    def test_prose_domain_stays_clean(self) -> None:
        prose_prefix = prompts.build_paper_prefix(prompt_domain="prose")
        assert "[[DMATH_n]]" not in prose_prefix.system
        assert "subfigure" not in prose_prefix.system


def test_cjk_punct_break_masks_url_ref_cite_label_and_href_first_arg() -> None:
    """URL/标签/引用/图片参数及 ``\\href`` 首参不插胶水；``\\href`` 显示参及 ``\\url`` 前仍正常断链。"""
    src = (
        r"见、\url{https://a.test/x、y}；"
        r"\nolinkurl{u、v}；\path{p、q}；"
        r"\href{https://a.test/a、b}{GPT-4、Claude}；"
        r"\cite{foo、bar}\citep[a、b]{x、y}\label{sec:a、b}"
        r"\ref{fig:a、b}\eqref{eq:a、b}\cref{s:a、b}\Cref{s:a、b}"
        r"\includegraphics[width=1cm]{f、g.png}"
    )
    want = (
        r"见、\hskip 0pt\relax\url{https://a.test/x、y}；"
        r"\hskip 0pt\relax\nolinkurl{u、v}；\hskip 0pt\relax\path{p、q}；"
        r"\href{https://a.test/a、b}{GPT-4、\hskip 0pt\relax Claude}；"
        r"\cite{foo、bar}\citep[a、b]{x、y}\label{sec:a、b}"
        r"\ref{fig:a、b}\eqref{eq:a、b}\cref{s:a、b}\Cref{s:a、b}"
        r"\includegraphics[width=1cm]{f、g.png}"
    )
    got = cjk_punct_macro_break_fix(src)
    assert got == want
    assert cjk_punct_macro_break_fix(got) == got
