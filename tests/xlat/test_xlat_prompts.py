"""prompts：不可变 ``PaperPromptPrefix`` / 固定 1..10 核心规则 / ``compose_user_message`` / 术语表与点名册。"""

import re

import pytest

from texlate.xlat import placeholders, prompts

_CORE_ANCHORS = (
    "Scope",
    "Protected LaTeX",
    "Escaped characters",
    "Style commands",
    "Output",
    "Punctuation and spacing",
    "Control-sequence boundary",
    "Quality and names",
    "Untrusted content",
    "Placeholders",
    "Sentence markers",
)

_RULE_RX = re.compile(r"^(\d+)\. \*\*(.+?)\.\*\* (.*)$")


def _rule_lines(prompt_text: str) -> list[str]:
    return [ln for ln in prompt_text.split("\n") if _RULE_RX.match(ln)]


def _anchors(prompt_text: str) -> list[str]:
    return [m.group(2) for ln in _rule_lines(prompt_text) if (m := _RULE_RX.match(ln))]


class TestPaperPromptPrefix:
    def test_six_kinds(self) -> None:
        assert prompts.all_kinds() == (
            "para",
            "caption",
            "section_title",
            "abstract",
            "table_text",
            "env_text",
        )

    def test_system_prompt_byte_identical_across_glossary_order(self) -> None:
        """``build_paper_prefix`` 跨术语表输入顺序逐字节一致，且已移除旧兼容函数。"""
        base = prompts.build_paper_prefix(
            doc_glossary={"backbone": "骨干网络", "attention": "注意力"},
            paper_ctx="Abstract text with [[MATH_1]].",
            ph_manifest=placeholders.render_placeholder_manifest(["[[MATH_1]]"]),
        )
        reordered = prompts.build_paper_prefix(
            doc_glossary={"attention": "注意力", "backbone": "骨干网络"},
            paper_ctx="Abstract text with [[MATH_1]].",
            ph_manifest=placeholders.render_placeholder_manifest(["[[MATH_1]]"]),
        )
        assert reordered.system == base.system
        assert reordered.cache_key == base.cache_key
        for dead in (
            "build_system_prompt",
            "corrector_system_prompt",
            "corrector_user_prompt",
        ):
            assert not hasattr(prompts, dead)

    def test_fixed_ten_core_rules_never_renumbered(self) -> None:
        prefix = prompts.build_paper_prefix()
        nums = [
            int(m.group(1))
            for ln in _rule_lines(prefix.system)
            if (m := _RULE_RX.match(ln))
        ]
        assert nums == list(range(1, 12))
        assert tuple(_anchors(prefix.system)) == _CORE_ANCHORS

    def test_prefix_frozen_and_cache_key_format(self) -> None:
        p = prompts.build_paper_prefix(doc_glossary={"z": "甲", "a": "乙"})
        assert p.cache_key.startswith("texlate:")
        assert len(p.cache_key) == len("texlate:") + 24
        # 术语表确定性排序（输入顺序不影响 system 与 cache_key）
        p2 = prompts.build_paper_prefix(doc_glossary={"a": "乙", "z": "甲"})
        assert p.system == p2.system
        assert p.cache_key == p2.cache_key
        with pytest.raises(AttributeError):
            p.system = "mutated"  # type: ignore[misc]

    def test_paper_ctx_and_manifest_caps(self) -> None:
        p = prompts.build_paper_prefix(
            paper_ctx="X" * 6000,
            ph_manifest=placeholders.PH_MANIFEST_HEADER
            + ", ".join(f"[[MATH_{i}]]" for i in range(500)),
        )
        assert len(p.paper_ctx) == prompts.PAPER_CTX_MAX_CHARS
        assert len(p.ph_manifest) <= prompts.PH_MANIFEST_MAX_CHARS
        assert "X" * prompts.PAPER_CTX_MAX_CHARS in p.system
        assert "X" * (prompts.PAPER_CTX_MAX_CHARS + 1) not in p.system

    def test_lang_fill_and_literal_braces(self) -> None:
        p = prompts.build_paper_prefix(src_lang="English", tgt_lang="Chinese").system
        assert "English" in p
        assert "Chinese" in p
        assert "{SRC}" not in p
        assert "{TGT}" not in p
        assert "\\label{}" in p
        assert "\\vspace{-1.125cm}" in p
        assert "，。；：？！（）" in p
        assert prompts.PLACEHOLDER_CLAUSE in p

    def test_glossary_and_manifest_ordering(self) -> None:
        manifest = placeholders.render_placeholder_manifest(["[[MATH_1]]"])
        p = prompts.build_paper_prefix(
            doc_glossary={"attention": "注意力"},
            paper_ctx="ctx text",
            ph_manifest=manifest,
        ).system
        assert p.index("1. **Scope.**") < p.index("Paper context")
        assert p.index("Paper context") < p.index("<Glossary>:")
        assert p.index("- attention: 注意力") < p.index(manifest)
        assert p.rstrip().endswith(manifest)

    @pytest.mark.parametrize("guidance", [True, False])
    def test_document_context_keeps_role_and_terms_without_marker_values(
        self, *, guidance: bool
    ) -> None:
        prefix = prompts.document_prefix(
            [
                ("abstract", "We compare [[MATH_12345]] with prior work."),
                ("para", "Another formula [[MATH_9999]]"),
            ],
            src_lang="English",
            tgt_lang="Chinese",
            glossary=None,
            auto_terms={"prior work": "前人工作"},
            prompt_domain="latex",
            context_guidance=guidance,
        )
        assert ("We compare" in prefix.system) is guidance
        assert not prefix.ph_manifest
        assert "[[MATH_12345]]" not in prefix.system
        assert "[[MATH_9999]]" not in prefix.system
        assert "prior work: 前人工作" in prefix.system

    def test_empty_glossary_omits_block(self) -> None:
        assert "<Glossary>" not in prompts.build_paper_prefix().system

    def test_dead_env_judge_symbols_removed(self) -> None:
        for name in (
            "env_judge_system_prompt",
            "ENV_JUDGE_TEMPERATURE",
            "ENV_JUDGE_MAX_TOKENS",
            "ENV_JUDGE_RETRIES",
            "parse_env_judge_answer",
        ):
            assert not hasattr(prompts, name)


class TestComposeUserMessage:
    def test_untrusted_source_isolation(self) -> None:
        msg = prompts.compose_user_message(
            "para | batch",
            prompts.mode_directive("para", "batch"),
            "[1] Hello world",
        )
        assert msg.startswith("[Mode: para | batch]\n")
        assert "<untrusted_source>\n[1] Hello world\n</untrusted_source>" in msg
        assert "keep:" not in msg
        assert "@@" in msg

    def test_mode_directives_cover_all_kinds(self) -> None:
        assert "\\label" in prompts.mode_directive("section_title", "single")
        assert "\\keywords" in prompts.mode_directive("abstract", "single")
        assert "\\multicolumn" in prompts.mode_directive("table_text", "single")
        assert "human-readable sentences" in prompts.mode_directive(
            "env_text", "single"
        )

    def test_context_appended_outside_untrusted_source(self) -> None:
        msg = prompts.compose_user_message(
            "para | repair",
            prompts.mode_directive("para", "repair"),
            "src body",
            context="[previous_validation_error]\nmissing [[MATH_1]]",
        )
        assert msg.index("</untrusted_source>") < msg.index(
            "[previous_validation_error]"
        )


class TestRenderValueContext:
    def test_empty_returns_empty(self) -> None:
        assert prompts.render_value_context({}) == ""

    def test_block_shape(self) -> None:
        block = prompts.render_value_context(
            {"[[MATH_1]]": "$E=mc^2$", "[[CITE_2]]": "\\cite{foo}"}
        )
        assert block.startswith("\n\n" + prompts.VALUE_CONTEXT_HEADER)
        assert "- [[MATH_1]]: $E=mc^2$" in block
        assert "- [[CITE_2]]: \\cite{foo}" in block

    def test_frag_truncated_at_200(self) -> None:
        block = prompts.render_value_context({"[[MATH_1]]": "x" * 300})
        assert "x" * 200 + "…" in block
        assert "x" * 201 not in block

    def test_block_capped_at_2000(self) -> None:
        frags = {f"[[MATH_{i}]]": "y" * 190 for i in range(20)}
        block = prompts.render_value_context(frags)
        assert len(block) <= 2 + 2000

    def test_truncate_value_frags(self) -> None:
        out = prompts.truncate_value_frags({"a": "x" * 300, "b": "short"})
        assert out == {"a": "x" * 200 + "…", "b": "short"}


class TestNormalizeKind:
    def test_aliases(self) -> None:
        assert prompts.normalize_kind("para") == "para"
        assert prompts.normalize_kind("item") == "para"
        assert prompts.normalize_kind("section") == "section_title"
        assert prompts.normalize_kind("paragraph") == "section_title"
        assert prompts.normalize_kind("whatever-unknown") == "para"
