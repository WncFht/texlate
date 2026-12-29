r"""显示数学后置标点清理、混配括号修复、``PhType.DMATH`` 与提示词规范单测。"""

from __future__ import annotations

from texlate.latex import parse_tex, reconstruct
from texlate.latex.model import PhType
from texlate.latex.reconstruct import (
    cjk_mixed_paren_fix,
    post_display_math_punct_fix,
    reconstruct_with_spans,
    splice_emit_issues,
    validate_result,
)
from texlate.latex.reconstruct.fix import _scan_dmath_tail
from texlate.llm.protocol import placeholders, prompts

_DOC = "\\documentclass{article}\n\\begin{document}\n%s\n\\end{document}\n"


# ---------------------------------------------------------------- post_display_math_punct_fix


class TestPostDisplayMathPunctFix:
    """显示数学闭合符后孤立标点的确定性修复（分支 A 删重复 + 分支 B 折入）。"""

    def test_duplicate_punct_env_and_brackets(self) -> None:
        cases = [
            (
                "\\begin{equation}x=1.\\end{equation}。学习率为正。",
                "\\begin{equation}x=1.\\end{equation}学习率为正。",
            ),
            (
                "\\begin{equation*}x=1,\\end{equation*}，其中 $x>0$。",
                "\\begin{equation*}x=1,\\end{equation*}其中 $x>0$。",
            ),
            (
                "\\begin{align}a&=b;\\end{align}；同理可得。",
                "\\begin{align}a&=b;\\end{align}同理可得。",
            ),
            (
                "\\begin{gather}a=b:\\end{gather}：如下。",
                "\\begin{gather}a=b:\\end{gather}如下。",
            ),
            (
                "\\[ x = 1. \\] 。后续内容。",
                "\\[ x = 1. \\]后续内容。",
            ),
            (
                "$$ x = 1, $$，其中 $x$ 为实数。",
                "$$ x = 1, $$其中 $x$ 为实数。",
            ),
        ]
        for src, want in cases:
            assert post_display_math_punct_fix(src) == want

    def test_duplicate_punct_inner_wrappers(self) -> None:
        cases = [
            (
                "\\begin{equation}\n\\begin{aligned}\nx&=1.\n\\end{aligned}\n\\end{equation}。显式界如下。",
                "\\begin{equation}\n\\begin{aligned}\nx&=1.\n\\end{aligned}\n\\end{equation}显式界如下。",
            ),
            (
                "\\begin{equation}\n\\begin{split}\nx&=1,\n\\end{split}\n\\end{equation}，其中 $x>0$。",
                "\\begin{equation}\n\\begin{split}\nx&=1,\n\\end{split}\n\\end{equation}其中 $x>0$。",
            ),
            (
                "\\begin{equation}\n\\begin{gathered}\nx=1.\n\\end{gathered}\n\\end{equation}。结论成立。",
                "\\begin{equation}\n\\begin{gathered}\nx=1.\n\\end{gathered}\n\\end{equation}结论成立。",
            ),
            (
                "\\begin{equation}\n\\begin{cases}1&x>0\\\\0&x\\le0.\\end{cases}\n\\end{equation}。注。",
                "\\begin{equation}\n\\begin{cases}1&x>0\\\\0&x\\le0.\\end{cases}\n\\end{equation}注。",
            ),
            (
                "\\begin{equation}\n\\begin{dcases}1&x>0,\\end{dcases}\n\\end{equation}，于是。",
                "\\begin{equation}\n\\begin{dcases}1&x>0,\\end{dcases}\n\\end{equation}于是。",
            ),
            (
                "\\begin{equation}\n\\begin{rcases}a=1.\\end{rcases}\n\\end{equation}。完毕。",
                "\\begin{equation}\n\\begin{rcases}a=1.\\end{rcases}\n\\end{equation}完毕。",
            ),
        ]
        for src, want in cases:
            assert post_display_math_punct_fix(src) == want

    def test_duplicate_punct_trailing_metadata_and_comment(self) -> None:
        src = (
            "\\begin{equation}\n"
            "x = 1. % trailing comment.\n"
            "\\label{eq:one}\\tag*{($\\star$)}\\nonumber\\notag\\\\[4pt]\\quad\\qquad\\,\\;\\:\\!~\\hspace{1em}\\hfill\\phantom{a}\n"
            "\\end{equation}。\n"
            "后续。"
        )
        want = src.replace("\\end{equation}。\n", "\\end{equation}\n")
        assert post_display_math_punct_fix(src) == want

    def test_duplicate_punct_text_wrapper(self) -> None:
        src = "\\begin{equation}x = 1\\text{, }\\label{eq:t}\\end{equation}，其中 $x$。"
        want = "\\begin{equation}x = 1\\text{, }\\label{eq:t}\\end{equation}其中 $x$。"
        assert post_display_math_punct_fix(src) == want

        src2 = "\\begin{equation}x = 1\\mbox{.}\\end{equation}。结束。"
        want2 = "\\begin{equation}x = 1\\mbox{.}\\end{equation}结束。"
        assert post_display_math_punct_fix(src2) == want2

    def test_branch_b_fold_punct_into_math(self) -> None:
        assert (
            post_display_math_punct_fix("\\[ R_t \\to R_t^* \\]，则结论成立。")
            == "\\[ R_t \\to R_t^*, \\]则结论成立。"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}\nx = 1 % note\n\\label{eq:b}\n\\end{equation}。后续。"
            )
            == "\\begin{equation}\nx = 1. % note\n\\label{eq:b}\n\\end{equation}后续。"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}\n\\begin{aligned}\nx &= 1\n\\end{aligned}\n\\end{equation}；因此。"
            )
            == "\\begin{equation}\n\\begin{aligned}\nx &= 1;\n\\end{aligned}\n\\end{equation}因此。"
        )
        # cases 外层包装：分支 B 插在 \end{cases} 之后而非条件单元内
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}\n\\begin{cases}1&x>0\\end{cases}\n\\end{equation}。结论。"
            )
            == "\\begin{equation}\n\\begin{cases}1&x>0\\end{cases}.\n\\end{equation}结论。"
        )
        # ：与 、 不盲目折入数学体
        keep_colon = "\\[ x = 1 \\]：定义如下。"
        assert post_display_math_punct_fix(keep_colon) == keep_colon

    def test_safety_boundaries(self) -> None:
        # 开 $$ 绝不当作闭 $$ 处理
        dd_open = "$$x = 1$$。$$y = 2$$"
        assert post_display_math_punct_fix(dd_open) == "$$x = 1.$$ $$y = 2$$".replace(
            ".$$ $$", ".$$$$"
        )
        # 不跨空行 \n\n
        blank = "\\begin{equation}x = 1.\\end{equation}\n\n。新段。"
        assert post_display_math_punct_fix(blank) == blank
        # 省略号不动
        ell = "\\begin{equation}x = 1.\\end{equation}... 省略。"
        assert post_display_math_punct_fix(ell) == ell
        # 注释与 verbatim 体内不动
        cmt = "% \\begin{equation}x=1.\\end{equation}。comment\n正文。"
        assert post_display_math_punct_fix(cmt) == cmt
        verb = "\\begin{verbatim}\\begin{equation}x=1.\\end{equation}。\\end{verbatim}"
        assert post_display_math_punct_fix(verb) == verb
        # \TLXCE{} 紧跟标点
        tlx = "\\begin{equation}x = 1.\\end{equation}。\\TLXCE{}"
        assert (
            post_display_math_punct_fix(tlx)
            == "\\begin{equation}x = 1.\\end{equation}\\TLXCE{}"
        )
        # 换行保留
        nl = "\\begin{equation}x = 1.\\end{equation}\n  。后续。"
        assert (
            post_display_math_punct_fix(nl)
            == "\\begin{equation}x = 1.\\end{equation}\n后续。"
        )
        # \\[4pt] 换行可选参数不误开显示数学
        lb = "a \\\\[4pt] b \\] 。文本。"
        assert post_display_math_punct_fix(lb) == lb

    def test_control_space_before_end_not_fused(self) -> None:
        # Blocker #1：\ / \<tab> / \<nl> 控制空格前插入标点，绝不把 \ 与 . 融合成 \.
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\ \\end{equation}。后续"
            )
            == "\\begin{equation}x = 1.\\ \\end{equation}后续"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\ \\end{equation}, where"
            )
            == "\\begin{equation}x = 1,\\ \\end{equation} where"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\\t\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1.\\\t\\end{equation}后续"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\\n\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1.\\\n\\end{equation}后续"
        )
        # \\ 换行符前折入标点；孤立尾随反斜杠（防守分支）直接放弃，绝不融合 \.
        bare = "\\begin{equation}x = 1\\\\\\end{equation}。后续"
        assert (
            post_display_math_punct_fix(bare)
            == "\\begin{equation}x = 1.\\\\\\end{equation}后续"
        )
        lone_body = "x = 1\\"
        assert _scan_dmath_tail(lone_body, lone_body, 0, len(lone_body)) == (None, 0)

    def test_right_null_delimiter_folds_punct(self) -> None:
        # Major #1：\right. 是不可见空定界符而非句号，分支 B 应折入标点
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}f(x)=\\left\\{\\begin{array}{l}a\\\\b\\end{array}\\right.\\end{equation}。后续"
            )
            == "\\begin{equation}f(x)=\\left\\{\\begin{array}{l}a\\\\b\\end{array}\\right..\\end{equation}后续"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}\\left. x \\right.\\end{equation}，其中"
            )
            == "\\begin{equation}\\left. x \\right.,\\end{equation}其中"
        )

    def test_escaped_spacing_inside_text_wrapper(self) -> None:
        # Major #2：\text{\,} / \text{\:} / \text{\;} 是间距命令而非标点
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\text{\\,}\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1.\\text{\\,}\\end{equation}后续"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\text{\\:}\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1.\\text{\\:}\\end{equation}后续"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\text{\\;}\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1.\\text{\\;}\\end{equation}后续"
        )
        # 转义句号 \text{\.} 不是标点，不应误判为重复
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\text{\\.}\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1\\text{\\.}.\\end{equation}后续"
        )
        # \mathrm{.} 也识别为文本包裹标点
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1\\mathrm{.}\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1\\mathrm{.}\\end{equation}后续"
        )

    def test_single_source_display_math_envs(self) -> None:
        # Major #3：覆盖 DISPLAY_MATH_ENVS 扩展环境
        assert (
            post_display_math_punct_fix(
                "\\begin{displaymath}x = 1.\\end{displaymath}。后续"
            )
            == "\\begin{displaymath}x = 1.\\end{displaymath}后续"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{IEEEeqnarray}{rCl}x &=& 1.\\end{IEEEeqnarray}。后续"
            )
            == "\\begin{IEEEeqnarray}{rCl}x &=& 1.\\end{IEEEeqnarray}后续"
        )
        assert (
            post_display_math_punct_fix("\\begin{dmath}x = 1.\\end{dmath}。后续")
            == "\\begin{dmath}x = 1.\\end{dmath}后续"
        )

    def test_idempotency_consecutive_punct_and_minor_guards(self) -> None:
        # Minor #1：连续标点单次消费，严格幂等
        dup = "\\begin{equation}x = 1.\\end{equation}。。后续"
        once_dup = post_display_math_punct_fix(dup)
        assert once_dup == "\\begin{equation}x = 1.\\end{equation}后续"
        assert post_display_math_punct_fix(once_dup) == once_dup

        fold = "\\begin{equation}x = 1\\end{equation}.,后续"
        once_fold = post_display_math_punct_fix(fold)
        assert once_fold == "\\begin{equation}x = 1.\\end{equation}后续"
        assert post_display_math_punct_fix(once_fold) == once_fold

        # 省略号（含前导标点）不被吞掉
        for ell in (
            "\\begin{equation}x = 1.\\end{equation}.. 省略",
            "\\begin{equation}x = 1.\\end{equation}... 省略",
            "\\begin{equation}x = 1.\\end{equation}，... 省略",
        ):
            assert post_display_math_punct_fix(ell) == ell

        # Minor #3：$$...$$ 内部的 \[4pt] 不破坏配对栈
        assert post_display_math_punct_fix("$$a \\\\[4pt] b.$$。后续") == (
            "$$a \\\\[4pt] b.$$后续"
        )

        # Minor #4：\\ 与 [opt] 间允许空白间距
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1. \\\\ [4pt]\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1. \\\\ [4pt]\\end{equation}后续"
        )
        assert (
            post_display_math_punct_fix(
                "\\begin{equation}x = 1. \\\\* [4pt]\\end{equation}。后续"
            )
            == "\\begin{equation}x = 1. \\\\* [4pt]\\end{equation}后续"
        )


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
