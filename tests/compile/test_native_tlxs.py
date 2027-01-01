"""原生 PDF 句级跳转架构（``tlxs.<id>``）后端单元测试。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from texlate.compile.align import assemble
from texlate.compile.project.layout import ANCHOR_PREAMBLE, inject_anchor_preamble
from texlate.core.models import ChunkIn
from texlate.latex.api import parse_tex
from texlate.latex.reconstruct import (
    MAX_TLXS_GROUPS,
    TLXS_OPEN_RX,
    apply_tlxs_marks,
    compute_tlxs_groups,
    reconstruct,
    seq_mark_issues,
    strip_seq_marks,
    tlxs_id,
)
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.mock import MockTranslator
from texlate.llm.protocol import prompts
from texlate.llm.protocol.sent_groups import (
    annotate_source_sentences,
    parse_sentence_groups,
    strip_sentence_markers,
    valid_sent_groups,
)
from texlate.llm.types import ChunkResult, PipelineConfig
from texlate.llm.validate import pair_feedback
from texlate.pipeline.config import PipelineCallbacks, RunConfig, chunk_db_id
from texlate.pipeline.tex.artifacts import _scrub_imbalanced_marks
from texlate.pipeline.tex.compile import build_candidate_once
from texlate.pipeline.tex.logfix import alogfix_round, retranslate_hits
from texlate.pipeline.tex.retranslate import retranslate_chunk
from texlate.pipeline.tex.revise import compile_and_align_revision
from texlate.pipeline.tex.revision import (
    load_revision,
    plan_rows,
    same_rows,
    save_revision,
)
from texlate.server.runner.state import (
    DBStateBridge,
    NullSegmentCache,
    WorkingChunks,
    flush_chunk_updates,
)
from texlate.server.store import Store

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------- 句标注入与解析


class TestSentGroups:
    """``annotate_source_sentences`` 与 ``parse_sentence_groups`` 全分支验证。"""

    @pytest.mark.parametrize("kind", ["para", "abstract", "caption", "env_text"])
    def test_annotate_prose_multi_sentence(self, kind: str) -> None:
        src = "First sentence here. Second sentence follows."
        ann, spans = annotate_source_sentences(src, kind)
        assert len(spans) == 2  # noqa: PLR2004
        assert ann == "⟨1⟩First sentence here. ⟨2⟩Second sentence follows."

    @pytest.mark.parametrize("kind", ["section_title", "table_text"])
    def test_annotate_skips_non_prose(self, kind: str) -> None:
        src = "First sentence. Second sentence."
        ann, spans = annotate_source_sentences(src, kind)
        assert ann == src
        assert spans == []

    def test_annotate_skips_single_sentence_literal_and_over_cap(self) -> None:
        single = "Only one sentence here."
        assert annotate_source_sentences(single, "para") == (single, [])

        literal = "Use ⟨1⟩ here. And another sentence."
        assert annotate_source_sentences(literal, "para") == (literal, [])

        huge = " ".join(f"Sentence {i}." for i in range(1005))
        assert annotate_source_sentences(huge, "para") == (huge, [])

    def test_parse_1_to_1_and_offsets(self) -> None:
        src = "First sentence. Second sentence."
        _ann, spans = annotate_source_sentences(src, "para")
        clean, groups = parse_sentence_groups(src, "⟨1⟩第一句。 ⟨2⟩第二句。", spans)
        assert clean == "第一句。 第二句。"
        assert groups is not None
        assert len(groups) == 2  # noqa: PLR2004
        assert [src[a:b] for a, b, _c, _d in groups] == [
            "First sentence.",
            "Second sentence.",
        ]
        assert [clean[c:d] for _a, _b, c, d in groups] == ["第一句。", "第二句。"]

    def test_parse_n_to_1_merge(self) -> None:
        src = "One. Two. Three."
        _ann, spans = annotate_source_sentences(src, "para")
        clean, groups = parse_sentence_groups(src, "⟨1-2⟩一和二合并。⟨3⟩三。", spans)
        assert clean == "一和二合并。三。"
        assert groups is not None
        assert [src[a:b] for a, b, _c, _d in groups] == ["One. Two.", "Three."]
        assert [clean[c:d] for _a, _b, c, d in groups] == ["一和二合并。", "三。"]

    def test_parse_1_to_n_repeated_marker(self) -> None:
        src = "Long first sentence. Second sentence."
        _ann, spans = annotate_source_sentences(src, "para")
        clean, groups = parse_sentence_groups(
            src, "⟨1⟩第一前半。⟨1⟩第一后半。⟨2⟩第二句。", spans
        )
        assert clean == "第一前半。第一后半。第二句。"
        assert groups is not None
        assert len(groups) == 2  # noqa: PLR2004
        assert clean[groups[0][2] : groups[0][3]] == "第一前半。第一后半。"
        assert clean[groups[1][2] : groups[1][3]] == "第二句。"

    def test_parse_placeholder_mismatch_falls_back_cleanly(self) -> None:
        src = "See [[MATH_1]] here. Then [[CITE_2]] holds."
        _ann, spans = annotate_source_sentences(src, "para")
        # 句间交换占位符 → 整块合法但逐组不守恒 → 剥标并回退 None
        clean, groups = parse_sentence_groups(
            src, "⟨1⟩见 [[CITE_2]]。⟨2⟩随后 [[MATH_1]] 成立。", spans
        )
        assert "⟨" not in clean
        assert clean == "见 [[CITE_2]]。随后 [[MATH_1]] 成立。"
        assert groups is None

    @pytest.mark.parametrize(
        "raw_zh",
        [
            "没有句标的译文。",
            "多余前缀 ⟨1⟩第一句。⟨2⟩第二句。",
            "⟨1⟩缺少第二句。",
            "⟨2⟩乱序。⟨1⟩前面。",
            "⟨1⟩跳号。⟨3⟩越界。",
            "⟨1⟩第一句。⟨2⟩   ",
        ],
    )
    def test_parse_invalid_or_absent_markers_never_fail(self, raw_zh: str) -> None:
        src = "First sentence. Second sentence."
        _ann, spans = annotate_source_sentences(src, "para")
        clean, groups = parse_sentence_groups(src, raw_zh, spans)
        assert groups is None
        assert strip_sentence_markers(raw_zh) == clean
        assert "⟨" not in clean

    def test_valid_sent_groups_enforces_monotonicity(self) -> None:
        assert valid_sent_groups([[0, 5, 0, 2], [6, 12, 3, 7]]) is True
        assert valid_sent_groups([[10, 20, 0, 5], [5, 15, 5, 10]]) is False
        assert valid_sent_groups([[0, 5, 5, 10], [5, 10, 0, 5]]) is False
        assert valid_sent_groups([[0, 5, 0, 2], [4, 10, 2, 6]]) is False

    def test_parse_preserves_literal_angle_bracket_when_unannotated(self) -> None:
        src = "Inner product ⟨1⟩ stays literal."
        clean, groups = parse_sentence_groups(src, "内积 ⟨1⟩ 保持原样。", [])
        assert clean == "内积 ⟨1⟩ 保持原样。"
        assert groups is None


# ---------------------------------------------------------------- 导言区宏与约束


class TestAnchorPreamble:
    """``ANCHOR_PREAMBLE`` 原生 ``tlxs`` 宏与 ``prompts`` 规则验证。"""

    def test_preamble_contains_exact_tlxs_contract(self) -> None:
        assert r"\pdfdest name{tlxs.#1} xyz\relax" in ANCHOR_PREAMBLE
        assert (
            r"\pdfstartlink attr{/F 3 /Border[0 0 0] /TLXS #1}"
            r"user{/Subtype /Link /Dest (tlxs.#1)}%" in ANCHOR_PREAMBLE
        )
        assert r"\ifdefined\pdfdest" in ANCHOR_PREAMBLE
        assert r"\ifdefined\pdfstartlink" in ANCHOR_PREAMBLE
        assert r"\protected\def\TlxSB#1{%" in ANCHOR_PREAMBLE
        assert r"\protected\def\TlxSE#1{%" in ANCHOR_PREAMBLE
        assert (
            r"\@ifundefined{AddToHookNext}{}{\AddToHookNext{para/begin}{\@tlxs@start{#1}}}%"
            in ANCHOR_PREAMBLE
        )
        assert (
            r"\let\TLXCB\@gobble\let\TLXCE\@gobble\let\TlxSB\@gobble\let\TlxSE\@gobble"
            in ANCHOR_PREAMBLE
        )

    def test_prompt_rule_only_in_latex_domain(self) -> None:
        latex_sys = prompts.build_paper_prefix(prompt_domain="latex").system
        prose_sys = prompts.build_paper_prefix(prompt_domain="prose").system
        assert "⟨1⟩" in latex_sys
        assert "⟨1-2⟩" in latex_sys
        assert "⟨1⟩" not in prose_sys


# ---------------------------------------------------------------- \TlxSB/\TlxSE 注入


class TestTlxsInjection:
    """双侧对称 ``tlxs.<id>`` 注标、花括号平衡合并、移动参数避让与失衡剥离。"""

    def test_matching_ids_and_leavevmode_on_en_and_zh(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\section{Introduction}\n\n"
            "First sentence here. Second sentence follows.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        para = next(c for c in res.chunks if c.context == "para")
        zh = "第一句在这里。 第二句紧随其后。"
        sg = [[0, 20, 0, 7], [21, 45, 8, 16]]
        en_out = reconstruct(
            res,
            None,
            mark_seq0=10,
            sent_groups={para.id: sg},
            tlxs_translations={para.id: zh},
        )
        zh_out = reconstruct(
            res,
            {para.id: zh},
            mark_seq0=10,
            sent_groups={para.id: sg},
        )
        en_ids = [int(x) for x in TLXS_OPEN_RX.findall(en_out)]
        zh_ids = [int(x) for x in TLXS_OPEN_RX.findall(zh_out)]
        expected_seq = 10 + para.id
        assert en_ids == zh_ids == [tlxs_id(expected_seq, 1), tlxs_id(expected_seq, 2)]
        assert all(i >= 1 and i // 1000 == expected_seq for i in en_ids)
        assert seq_mark_issues(en_out) == []
        assert seq_mark_issues(zh_out) == []
        # 段落起手即使被 \TlxSB 包裹，外层 \TLXCB 仍须前置 \leavevmode 确保 hmode
        assert f"\\leavevmode\\TLXCB{{{50000 + expected_seq}}}\\TlxSB" in en_out
        assert f"\\leavevmode\\TLXCB{{{50000 + expected_seq}}}\\TlxSB" in zh_out
        # 剥离后逐字节还原原文 / 译文
        assert strip_seq_marks(en_out) == tex
        assert strip_seq_marks(zh_out).endswith(f"{zh}\n\\end{{document}}\n")

    def test_strict_sentence_level_gating_no_multi_sentence_fallback(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence here. Second sentence follows.\n\n"
            "Only one sentence here.\n\n"
            "Alpha sentence. Beta sentence.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        zh_multi = "第一句。第二句。"
        zh_single = "只有一句。"
        zh_sg = "甲句。乙句。"
        sg_map = {2: [[0, 15, 0, 3], [16, 30, 3, 6]]}
        trans = {0: zh_multi, 1: zh_single, 2: zh_sg}
        en_out = reconstruct(
            res,
            None,
            mark_seq0=3,
            sent_groups=sg_map,
            tlxs_translations=trans,
        )
        zh_out = reconstruct(res, trans, mark_seq0=3, sent_groups=sg_map)
        # chunk 0 多句但缺 sent_groups → 单组回退 3001；chunk 1 单句 → 4001；chunk 2 显式双句 → 双组 5001/5002
        assert TLXS_OPEN_RX.findall(en_out) == ["3001", "4001", "5001", "5002"]
        assert TLXS_OPEN_RX.findall(zh_out) == ["3001", "4001", "5001", "5002"]
        # sent_groups 为空字典时仍为全部安全散文块发射单组 tlxs 锚点（杜绝伪降级零 SB）
        assert TLXS_OPEN_RX.findall(
            reconstruct(res, trans, mark_seq0=3, sent_groups={})
        ) == ["3001", "4001", "5001"]

    def test_brace_imbalanced_groups_merge_symmetrically(self) -> None:
        en = r"\textbf{First. Second.} Third."
        zh = "第一。第二。第三。"
        sg = [[0, 14, 0, 3], [15, 23, 3, 6], [24, 30, 6, 9]]
        groups = compute_tlxs_groups(en, zh, sg, 5, lambda s: s, lambda s: s)
        assert len(groups) == 2  # noqa: PLR2004
        assert groups[0] == (5001, 0, 23, 0, 6)
        assert groups[1] == (5002, 24, 30, 6, 9)
        assert apply_tlxs_marks(en, groups, side="en") == (
            r"\TlxSB{5001}\textbf{First. Second.}\TlxSE{} \TlxSB{5002}Third.\TlxSE{}"
        )

    def test_negative_brace_depth_inside_group_rejected(self) -> None:
        en = "a} {b."
        zh = "甲。乙。"
        assert (
            compute_tlxs_groups(en, zh, [[0, 6, 0, 4]], 2, lambda s: s, lambda s: s)
            == []
        )

    def test_max_groups_capped_to_999(self) -> None:
        en = "a " * 1005
        zh = "中 " * 1005
        sg = [[2 * i, 2 * i + 1, 2 * i, 2 * i + 1] for i in range(1005)]
        groups = compute_tlxs_groups(en, zh, sg, 7, lambda s: s, lambda s: s)
        assert len(groups) == MAX_TLXS_GROUPS
        assert groups[0][0] == 7001  # noqa: PLR2004
        assert groups[-1][0] == 7999  # noqa: PLR2004
        assert all(g[0] // 1000 == 7 for g in groups)  # noqa: PLR2004

    def test_unicode_math_fix_preserves_tlxs_wrapper(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "Alpha equals x. Beta equals y.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        zh = "参数 α 等于 x。参数 β 等于 y。"
        # "参数 α 等于 x。" 为 10 字符（含空格与句号）
        sg = [[0, 15, 0, 10], [16, 30, 10, 20]]
        out = reconstruct(res, {0: zh}, mark_seq0=1, sent_groups={0: sg})
        assert r"\TlxSB{1001}参数 $\alpha$ 等于 x。\TlxSE{}" in out
        assert r"\TlxSB{1002}参数 $\beta$ 等于 y。\TlxSE{}" in out
        assert seq_mark_issues(out) == []

    def test_moving_and_tabular_contexts_skipped(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\title{Sample Title Here}\n"
            "\\begin{document}\n"
            "\\section{Heading One}\n"
            "\\begin{tabular}{ll}\n"
            "Cell text & More text \\\\\n"
            "\\end{tabular}\n\n"
            "Safe sentence one. Safe sentence two.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex, front_matter=frozenset({"title"}))
        para = next(c for c in res.chunks if c.content.startswith("Safe sentence"))
        trans = {c.id: "译文一。译文二。" for c in res.chunks}
        sg = {para.id: [[0, 18, 0, 4], [19, 37, 4, 8]]}
        out = reconstruct(res, trans, mark_seq0=0, sent_groups=sg)
        assert TLXS_OPEN_RX.findall(out) == [
            str(tlxs_id(para.id, 1)),
            str(tlxs_id(para.id, 2)),
        ]

    def test_internal_par_and_blank_line_rejected(self) -> None:
        assert (
            compute_tlxs_groups(
                r"First \par Second.",
                "第一。第二。",
                [[0, 18, 0, 6]],
                1,
                lambda s: s,
                lambda s: s,
            )
            == []
        )
        assert (
            compute_tlxs_groups(
                "First.\n\nSecond.",
                "第一。第二。",
                [[0, 15, 0, 6]],
                1,
                lambda s: s,
                lambda s: s,
            )
            == []
        )
        # \paragraph 与注释中的 \par 不误杀
        ok_macro = compute_tlxs_groups(
            r"First \paragraph{Title} body.",
            "标题 正文。",
            [[0, 29, 0, 6]],
            1,
            lambda s: s,
            lambda s: s,
        )
        assert len(ok_macro) == 1
        ok_cmt = compute_tlxs_groups(
            "Hello % \\par\nworld.",
            "你好 世界。",
            [[0, 19, 0, 6]],
            1,
            lambda s: s,
            lambda s: s,
        )
        assert len(ok_cmt) == 1
        # 展示数学与块环境会切出水平列表，必须拒标以免 \pdfendlink 失配
        for en_bad in (
            r"We define \[x = 1\] as above.",
            r"We define $$x = 1$$ as above.",
            r"We have \begin{equation}x=1\end{equation} here.",
        ):
            assert (
                compute_tlxs_groups(
                    en_bad,
                    "我们定义如下。",
                    [[0, len(en_bad), 0, 7]],
                    1,
                    lambda s: s,
                    lambda s: s,
                )
                == []
            )

    def test_item_optional_arg_skipped_for_tlxs(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\begin{description}\n"
            "\\item[First Method] First sentence. Second sentence.\n"
            "\\end{description}\n\n"
            "Safe sentence one here. Safe sentence two here.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        item_c = next(c for c in res.chunks if c.content.lstrip().startswith("["))
        para_c = next(c for c in res.chunks if c.content.startswith("Safe sentence"))
        trans = {
            item_c.id: "[方法一] 第一句。第二句。",
            para_c.id: "安全一。安全二。",
        }
        sg = {
            item_c.id: [[0, len(item_c.content), 0, 13]],
            para_c.id: [[0, 23, 0, 4], [24, len(para_c.content), 4, 8]],
        }
        out = reconstruct(res, trans, mark_seq0=0, sent_groups=sg)
        assert "\\item\\TlxSB" not in out
        assert "\\TlxSB{" in out
        assert TLXS_OPEN_RX.findall(out) == [
            str(tlxs_id(para_c.id, 1)),
            str(tlxs_id(para_c.id, 2)),
        ]

    def test_scrub_and_seq_mark_issues_handle_tlxs(self) -> None:
        bad = r"\TlxSB{1001}文本 \TlxSB{1001}重复"
        issues = seq_mark_issues(bad)
        assert "tlxs_b=2 tlxs_e=0" in issues
        assert "dup_tlxs=1001" in issues
        cleaned = _scrub_imbalanced_marks("main.tex", ".tex", bad.encode("utf-8"))
        assert cleaned.decode("utf-8") == "文本 重复"

    def test_inject_anchor_preamble_idempotent(self, tmp_path: Path) -> None:
        main = tmp_path / "main.tex"
        main.write_text(
            "\\documentclass{article}\n\\begin{document}\nHi.\n\\end{document}\n",
            encoding="utf-8",
        )
        r1 = inject_anchor_preamble(tmp_path, "main.tex")
        r2 = inject_anchor_preamble(tmp_path, "main.tex")
        assert r1["status"] == "injected"
        assert r2["status"] == "already"
        assert r"\TlxSB" in main.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 修订持久化


class TestRevisionSentGroups:
    """``revision.json`` 句组字段往返与旧版 3 元组向后兼容。"""

    def test_save_load_roundtrip_and_backward_compat(self, tmp_path: Path) -> None:
        base = tmp_path / "base"
        base.mkdir()
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence here. Second sentence follows.\n"
            "\\end{document}\n"
        )
        (base / "main.tex").write_text(tex, encoding="utf-8")
        scans = {"main.tex": parse_tex(tex)}

        # 1) 无 sent_groups → 保持 3 元组落盘
        rows_plain = plan_rows(scans)
        rows_plain[0].update(status="ok", translation="第一句。第二句。")
        b_plain = tmp_path / "b_plain"
        b_plain.mkdir()
        save_revision(
            b_plain,
            scans,
            rows_plain,
            base_dir=base,
            main_rel="main.tex",
            target_lang="zh-CN",
            prefix=None,
            parent_build_dir=None,
        )
        doc_plain = json.loads((b_plain / "revision.json").read_text(encoding="utf-8"))
        assert len(doc_plain["content"]["chunks"][0]) == 3  # noqa: PLR2004
        loaded_plain, _ = load_revision(
            b_plain, scans, base_dir=base, main_rel="main.tex", target_lang="zh-CN"
        )
        assert "sent_groups" not in loaded_plain[0]

        # 2) 有 sent_groups → 4 元组落盘并精确还原
        sg = [[0, 20, 0, 4], [21, 45, 4, 8]]
        rows_sg = plan_rows(scans)
        rows_sg[0].update(status="ok", translation="第一句。第二句。", sent_groups=sg)
        assert not same_rows(rows_sg, rows_plain)
        b_sg = tmp_path / "b_sg"
        b_sg.mkdir()
        save_revision(
            b_sg,
            scans,
            rows_sg,
            base_dir=base,
            main_rel="main.tex",
            target_lang="zh-CN",
            prefix=None,
            parent_build_dir=None,
        )
        doc_sg = json.loads((b_sg / "revision.json").read_text(encoding="utf-8"))
        assert len(doc_sg["content"]["chunks"][0]) == 4  # noqa: PLR2004
        assert doc_sg["content"]["chunks"][0][3] == sg
        loaded_sg, _ = load_revision(
            b_sg, scans, base_dir=base, main_rel="main.tex", target_lang="zh-CN"
        )
        assert loaded_sg[0]["sent_groups"] == sg

    def test_chunk_record_roundtrip_and_omits_when_none(self) -> None:
        rec_none = ChunkResult(chunk_id="c0", source="a", translation="甲")
        assert "sent_groups" not in rec_none.as_dict()
        rec_sg = ChunkResult(
            chunk_id="c1",
            source="One. Two.",
            translation="一。二。",
            sent_groups=[[0, 4, 0, 2], [5, 9, 2, 4]],
        )
        restored = ChunkResult.from_dict(rec_sg.as_dict())
        assert restored.sent_groups == [[0, 4, 0, 2], [5, 9, 2, 4]]


# ---------------------------------------------------------------- 翻译管线集成


class TestPipelineSentGroups:
    """``XlatPipeline`` 单块/批译透传与掉标回退验证。"""

    def test_mock_translator_preserves_markers_in_single_and_batch(self) -> None:
        pipe = XlatPipeline(
            MockTranslator(),
            config=PipelineConfig(concurrency=1),
            validator=pair_feedback,
        )
        chunks = [
            ChunkIn("c0", "First sentence here. Second sentence follows.", "para"),
            ChunkIn("c1", "Third sentence here. Fourth sentence follows.", "para"),
        ]
        results = asyncio.run(pipe.run(chunks))
        for res in results:
            assert res.status == "ok"
            assert "⟨" not in res.translation
            assert res.sent_groups is not None
            assert len(res.sent_groups) == 2  # noqa: PLR2004

    def test_dropped_markers_still_succeed_with_none_groups(self) -> None:
        class DropMarkersTranslator:
            async def translate(self, **_kw: object) -> str:
                return "第一句话在这里。第二句话在这里。"

        pipe = XlatPipeline(
            DropMarkersTranslator(),  # type: ignore[arg-type]
            config=PipelineConfig(concurrency=1),
            validator=pair_feedback,
        )
        [res] = asyncio.run(
            pipe.run([ChunkIn("c0", "First sentence here. Second sentence here.")])
        )
        assert res.status == "ok"
        assert res.translation == "第一句话在这里。第二句话在这里。"
        assert res.sent_groups is None

    def test_one_chunk_reconcile_mutation_clears_sent_groups(self) -> None:
        pipe = XlatPipeline(
            MockTranslator(),
            config=PipelineConfig(concurrency=1),
            validator=pair_feedback,
            reconcile_fn=lambda _c, zh: zh + "！",
        )
        res = asyncio.run(
            pipe._one_chunk(  # noqa: SLF001
                ChunkIn("c0", "First sentence here. Second sentence follows.", "para")
            )
        )
        assert res.status == "ok"
        assert res.translation.endswith("！")
        assert res.sent_groups is None


# ---------------------------------------------------------------- SQLite 与失效链


class TestServerStoreAndInvalidation:
    """SQLite ``chunks.sent_groups`` 往返与各修订路径失效保护。"""

    def test_sqlite_sent_groups_roundtrip(self, tmp_path: Path) -> None:
        db = tmp_path / "texlate.db"
        store = Store(db)
        store.open()
        try:
            cols = {r[1] for r in store.conn.execute("PRAGMA table_info(chunks)")}
            assert "sent_groups" in cols
            tid = store.create_task(
                task_id="t_0123456789abcdef",
                kind="upload",
                target_lang="zh-CN",
                model="m",
            )["id"]
            sg = [[0, 10, 0, 4], [11, 20, 4, 8]]
            base_row = {
                "seq": 0,
                "chunk_id": "c0",
                "src_file": "main.tex",
                "byte_start": 0,
                "byte_end": 20,
                "kind": "para",
                "src_text": "One two 3. Four five.",
                "sent_groups": sg,
            }
            store.chunks.insert_chunks(tid, [base_row])
            assert store.all_chunks(tid)[0]["sent_groups"] == sg

            # flush_chunk_updates + DBStateBridge.load 往返
            bridge = DBStateBridge(store, tid)
            sg2 = [[0, 10, 0, 3], [11, 20, 3, 7]]
            bridge.record(
                ChunkResult(
                    chunk_id="c0",
                    source=base_row["src_text"],
                    translation="一二。四五六。",
                    status="ok",
                    sent_groups=sg2,
                )
            )
            flush_chunk_updates(
                store, tid, bridge, NullSegmentCache(), {"c0": "pending"}
            )
            assert store.all_chunks(tid)[0]["sent_groups"] == sg2
            done, recs = DBStateBridge(store, tid).load()
            assert "c0" in done
            assert recs["c0"].sent_groups == sg2

            # WorkingChunks.apply 在更新译文未带 sent_groups 时自动清旧偏移
            wc = WorkingChunks([{**base_row, "sent_groups": sg2}])
            wc.apply([("c0", {"translation": "新译文。"})])
            assert "sent_groups" not in wc.by_id["c0"]

            # restore_translations 原文变更时清除 sent_groups；未变更时保留
            same_parsed = [{k: v for k, v in base_row.items() if k != "sent_groups"}]
            store.chunks.restore_translations(same_parsed, store.all_chunks(tid))
            assert same_parsed[0]["sent_groups"] == sg2

            diff_parsed = [
                {
                    **{k: v for k, v in base_row.items() if k != "sent_groups"},
                    "src_text": "Changed source text.",
                }
            ]
            store.chunks.restore_translations(diff_parsed, store.all_chunks(tid))
            assert "sent_groups" not in diff_parsed[0]

            # replace_revision 持久化 sent_groups
            store.chunks.replace_revision(
                tid,
                [
                    {
                        **base_row,
                        "status": "ok",
                        "translation": "甲。乙。",
                        "sent_groups": sg,
                    }
                ],
            )
            assert store.all_chunks(tid)[0]["sent_groups"] == sg
        finally:
            store.close()

    def test_resid_sweep_invalidates_mutated_sent_groups(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from texlate.pipeline.tex import revise as tex_revision  # noqa: PLC0415

        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence. Second sentence.\n\n"
            "Third sentence. Fourth sentence.\n"
            "\\end{document}\n"
        )
        base = tmp_path / "base"
        base.mkdir()
        (base / "main.tex").write_text(tex, encoding="utf-8")
        scans = {"main.tex": parse_tex(tex)}
        rows = plan_rows(scans)
        sg0 = [[0, 15, 0, 4], [16, 32, 4, 8]]
        sg1 = [[0, 15, 0, 4], [16, 32, 4, 8]]
        rows[0].update(status="ok", translation="第一句。第二句。", sent_groups=sg0)
        rows[1].update(status="ok", translation="第三句。第四句。", sent_groups=sg1)
        cid0, cid1 = rows[0]["chunk_id"], rows[1]["chunk_id"]

        async def _fake_sweep(
            *_a: object, **_k: object
        ) -> tuple[dict[str, str], dict[str, int]]:
            return {cid0: "第一句改。第二句改。"}, {
                "spans": 1,
                "replaced": 1,
                "kept_en": 0,
            }

        captured: dict[str, object] = {}

        async def _fake_build_rev(**kwargs: object) -> object:
            captured["rows"] = kwargs["chunk_rows"]
            return object()

        monkeypatch.setattr(tex_revision, "sweep_chunks", _fake_sweep)
        monkeypatch.setattr(tex_revision, "build_revision", _fake_build_rev)

        asyncio.run(
            compile_and_align_revision(
                base_dir=base,
                work_dir=tmp_path,
                rev=1,
                main_rel="main.tex",
                scans=scans,
                translations={cid0: "第一句。第二句。", cid1: "第三句。第四句。"},
                chunk_rows=rows,
                config=RunConfig(work_dir=tmp_path, resid_sweep=True, logfix_on=False),
                translator=object(),  # type: ignore[arg-type]
            )
        )
        out_rows = captured["rows"]
        assert isinstance(out_rows, list)
        assert "sent_groups" not in out_rows[0]
        assert out_rows[1]["sent_groups"] == sg1

    def test_logfix_clears_sent_groups_on_retranslate_and_revert(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from texlate.compile.engine.base import CompRes  # noqa: PLC0415
        from texlate.compile.log.judge import Verdict  # noqa: PLC0415
        from texlate.pipeline.tex import logfix  # noqa: PLC0415

        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence. Second sentence.\n"
            "\\end{document}\n"
        )
        p = tmp_path / "main.tex"
        p.write_text(tex, encoding="utf-8")
        res = parse_tex(tex)
        cid0 = chunk_db_id("main.tex", res.chunks[0].span.start, res.chunks[0].span.end)

        class _Pipe:
            async def retranslate_chunk(self, ci: ChunkIn, _fb: str) -> ChunkResult:
                return ChunkResult(ci.chunk_id, ci.content, "新译文。", "para", "ok")

        trans = {cid0: "第一句。第二句。"}
        chunk_ins = {cid0: ChunkIn(cid0, res.chunks[0].content, "para")}
        sg = {cid0: [[0, 15, 0, 4], [16, 32, 4, 8]]}
        asyncio.run(
            retranslate_hits(
                {cid0: {"file": "main.tex", "line": 3, "head": "x"}},
                translations=trans,
                chunk_ins=chunk_ins,
                pipe=_Pipe(),  # type: ignore[arg-type]
                cap=5,
                sent_groups=sg,
            )
        )
        assert cid0 not in sg

        # alogfix_round 顽固块回退也清 sent_groups
        sg = {cid0: [[0, 15, 0, 4], [16, 32, 4, 8]]}
        calls = 0

        def _fake_loc(
            *_a: object, **_k: object
        ) -> tuple[dict[str, dict[str, object]], int]:
            return {cid0: {"file": "main.tex", "line": 3, "head": "x"}}, 1

        async def _fake_retr(*_a: object, **_k: object) -> dict[str, object]:
            return {
                "retranslated": [cid0],
                "reverted_rules": [],
                "kept_transport_err": [],
                "over_cap": [],
                "_changed": {cid0},
                "_adopted": {cid0},
            }

        monkeypatch.setattr(logfix, "attr_localize", _fake_loc)
        monkeypatch.setattr(logfix, "retranslate_hits", _fake_retr)
        monkeypatch.setattr(logfix, "prepare_build", lambda *_a, **_k: {})

        def _fake_recompile() -> tuple[CompRes, Verdict]:
            nonlocal calls
            calls += 1
            return (
                CompRes(engine="hjfy-pdflatex", workdir=tmp_path, rc=1),
                Verdict(status="fail", category="compile", n_errors=1),
            )

        asyncio.run(
            alogfix_round(
                scans={"main.tex": res},
                translations=trans,
                chunk_ins=chunk_ins,
                pipe=_Pipe(),  # type: ignore[arg-type]
                work=tmp_path,
                main_rel="main.tex",
                res=CompRes(engine="hjfy-pdflatex", workdir=tmp_path, rc=1),
                cap=5,
                recompile=_fake_recompile,
                sent_groups=sg,
                seq_marks=True,
            )
        )
        assert cid0 not in sg

    def test_build_candidate_once_reuses_en_prefetch_without_recompile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from texlate.compile.engine.base import CompRes  # noqa: PLC0415
        from texlate.pipeline.tex import compile as tex_compile  # noqa: PLC0415

        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence here. Second sentence follows.\n"
            "\\end{document}\n"
        )
        base = tmp_path / "base"
        base.mkdir()
        (base / "main.tex").write_text(tex, encoding="utf-8")
        scans = {"main.tex": parse_tex(tex)}
        rows = plan_rows(scans)
        cid = rows[0]["chunk_id"]
        sg = [[0, 20, 0, 4], [21, 45, 4, 8]]
        rows[0].update(status="ok", translation="第一句。第二句。", sent_groups=sg)

        pref_en = tmp_path / "prefetch_en.pdf"
        _make_pdf(pref_en, "First sentence here. Second sentence follows.")

        class _FakeEng:
            name = "hjfy-pdflatex"

            def compile(self, workdir: Path, main: str, **_kw: object) -> CompRes:
                del main
                pdf = workdir / "main.pdf"
                _make_pdf(pdf, "ok")
                return CompRes(
                    engine="hjfy-pdflatex",
                    ok=True,
                    workdir=workdir,
                    rc=0,
                    pdf=pdf,
                    pdf_bytes=pdf.stat().st_size,
                )

        def _forbid_compile_en(*_a: object, **_k: object) -> tuple[Path, set[str]]:
            msg = "en.pdf must reuse en_prefetch_task without recompiling"
            raise AssertionError(msg)

        async def _prefetch() -> tuple[Path, set[str]]:
            return pref_en, {"baseline_sig"}

        monkeypatch.setattr(tex_compile, "compile_en_pdf", _forbid_compile_en)

        async def _run() -> tex_compile.CandidateBuildOutcome:
            task = asyncio.create_task(_prefetch())
            return await build_candidate_once(
                base_dir=base,
                build_dir=tmp_path / "build",
                engine_name="hjfy-pdflatex",
                main_rel="main.tex",
                scans=scans,
                translations={cid: "第一句。第二句。"},
                chunk_rows=rows,
                config=RunConfig(
                    work_dir=tmp_path,
                    seq_marks=True,
                    fixloop_on=False,
                    logfix_on=False,
                    engine_factory=lambda _n: _FakeEng(),  # type: ignore[arg-type]
                ),
                callbacks=PipelineCallbacks(),
                policy=tex_compile.RepairPolicy(fixloop=False, logfix=False),
                en_prefetch_task=task,
            )

        out = asyncio.run(_run())
        assert out.en_pdf == tmp_path / "build" / "en.pdf"
        assert out.en_pdf.is_file()
        assert out.en_err_sigs == {"baseline_sig"}

    def test_retranslate_clears_target_sent_groups_and_reuses_en_pdf(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from texlate.compile.engine.base import CompRes  # noqa: PLC0415
        from texlate.pipeline.tex import compile as tex_compile  # noqa: PLC0415

        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence here. Second sentence follows.\n\n"
            "Third sentence here. Fourth sentence follows.\n"
            "\\end{document}\n"
        )
        base = tmp_path / "base"
        base.mkdir()
        (base / "main.tex").write_text(tex, encoding="utf-8")
        prior = tmp_path / "prior"
        prior.mkdir()
        _make_pdf(prior / "en.pdf", "en")
        scans = {"main.tex": parse_tex(tex)}
        rows = plan_rows(scans)
        sg0 = [[0, 20, 0, 4], [21, 45, 4, 8]]
        sg1 = [[0, 20, 0, 4], [21, 45, 4, 8]]
        rows[0].update(status="ok", translation="第一句。第二句。", sent_groups=sg0)
        rows[1].update(status="ok", translation="第三句。第四句。", sent_groups=sg1)
        cid0, cid1 = rows[0]["chunk_id"], rows[1]["chunk_id"]
        save_revision(
            prior,
            scans,
            rows,
            base_dir=base,
            main_rel="main.tex",
            target_lang="zh-CN",
            prefix=None,
            parent_build_dir=None,
        )

        class _FakeEng:
            name = "hjfy-pdflatex"

            def compile(self, workdir: Path, main: str, **_kw: object) -> CompRes:
                del main
                pdf = workdir / "main.pdf"
                _make_pdf(pdf, "ok")
                return CompRes(
                    engine="hjfy-pdflatex",
                    ok=True,
                    workdir=workdir,
                    rc=0,
                    pdf=pdf,
                    pdf_bytes=pdf.stat().st_size,
                )

        class _Tr:
            async def translate(self, **_kw: object) -> str:
                return "重译第一句。重译第二句。"

        def _forbid_compile_en(*_a: object, **_k: object) -> tuple[Path, set[str]]:
            msg = "retranslate must never recompile en.pdf"
            raise AssertionError(msg)

        from texlate.compile.log.judge import Verdict  # noqa: PLC0415

        monkeypatch.setattr(tex_compile, "compile_en_pdf", _forbid_compile_en)
        monkeypatch.setattr(
            tex_compile,
            "judge",
            lambda *_a, **_k: Verdict(status="clean", category="ok", n_errors=0),
        )
        res = asyncio.run(
            retranslate_chunk(
                work_dir=tmp_path,
                base_dir=base,
                main_rel="main.tex",
                target_seq=0,
                chunk_rows=rows,
                translations={cid0: "第一句。第二句。", cid1: "第三句。第四句。"},
                published_rev=1,
                engine_name="hjfy-pdflatex",
                translator=_Tr(),  # type: ignore[arg-type]
                config=RunConfig(
                    work_dir=tmp_path,
                    seq_marks=True,
                    engine_factory=lambda _n: _FakeEng(),  # type: ignore[arg-type]
                ),
                prior_build_dir=prior,
                scans=scans,
            )
        )
        assert res.ok is True
        assert "sent_groups" not in res.effective_rows[0]
        assert res.effective_rows[1]["sent_groups"] == sg1
        assert res.artifacts is not None
        assert res.artifacts.en_pdf is not None
        assert res.artifacts.en_pdf.is_file()


# ---------------------------------------------------------------- assemble.py 跳过 sentmap


def _make_pdf(path: Path, text: str, *, dest_name: str | None = None) -> None:
    """使用 PyMuPDF 生成最小单页 PDF，可选写入 named destination。"""
    pymupdf = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), text, fontsize=11)
    if dest_name is not None:
        # 经底对象写入 /Names /Dests 树（与 pdfTeX \pdfdest name{tlxs.*} xyz 等价）
        cat = doc.pdf_catalog()
        dest_obj = doc.get_new_xref()
        doc.update_object(dest_obj, f"[{page.xref} 0 R /XYZ 72 742 null]")
        names_obj = doc.get_new_xref()
        doc.update_object(
            names_obj, f"<</Dests <</Names [({dest_name}) {dest_obj} 0 R]>>>>"
        )
        doc.xref_set_key(cat, "Names", f"{names_obj} 0 R")
    doc.save(str(path))
    doc.close()


class TestAssembleNativeTlxs:
    """双侧 PDF 含 ``tlxs.*`` named destination 时跳过启发式 ``sentmap.json``。"""

    def test_align_skips_sentmap_and_char_stream_when_both_pdfs_have_native_tlxs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys  # noqa: PLC0415

        en_pdf = tmp_path / "en.pdf"
        zh_pdf = tmp_path / "zh.pdf"
        _make_pdf(en_pdf, "First sentence. Second sentence.", dest_name="tlxs.1")
        _make_pdf(zh_pdf, "First sentence. Second sentence.", dest_name="tlxs.1")
        dual = {
            "version": 1,
            "chunks": [
                {
                    "seq": 0,
                    "chunk_id": "c0",
                    "src_file": "main.tex",
                    "en": "First sentence. Second sentence.",
                    "zh": "First sentence. Second sentence.",
                    "kind": "para",
                    "status": "ok",
                }
            ],
        }
        # 阻断 pymupdf 导入仍须探测成功并完成 seqpos 推导
        monkeypatch.setitem(sys.modules, "pymupdf", None)
        assert assemble.pdf_has_native_tlxs(en_pdf) is True
        assert assemble._has_native_tlxs(en_pdf, zh_pdf, dual["chunks"]) is True  # noqa: SLF001

        def _boom(*_a: object, **_k: object) -> None:
            msg = "char_stream/build_sentmap must be skipped for native tlxs PDFs"
            raise AssertionError(msg)

        monkeypatch.setattr(assemble, "_char_stream", _boom)
        monkeypatch.setattr(assemble, "build_sentmap", _boom)
        dual_path = tmp_path / "dual.json"
        dual_path.write_text(json.dumps(dual), encoding="utf-8")
        cache_path = tmp_path / "seqpos.json"
        res = assemble.align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
        assert res is not None
        assert res.sentmap_path is None
        assert res.sentmap_sha256 is None
        # _make_pdf 在 595x842 页上以 /XYZ 72 742 写入 tlxs.1
        expected = {
            "page": 1,
            "fraction": round(1.0 - 742 / 842, 5),
            "x": round(72 / 595, 5),
        }
        assert res.seqpos == {"0": {"o": expected, "t": expected}}
        assert cache_path.is_file()
        assert not (tmp_path / "sentmap.json").exists()

        # 缓存命中仍保持 sentmap 为 None 且 seqpos 一致
        res_cached = assemble.align_for_build(
            en_pdf, zh_pdf, dual_path, cache_path, dual=dual
        )
        assert res_cached is not None
        assert res_cached.seqpos == res.seqpos
        assert res_cached.sentmap_path is None
        assert res_cached.sentmap_sha256 is None

    def test_seqpos_from_tlxs_picks_first_sentence_per_seq(self) -> None:
        chunks = [
            {"seq": 0, "en": "a", "zh": "甲"},
            {"seq": 2, "en": "b", "zh": "乙"},
            {"seq": 5, "en": "", "zh": ""},
        ]
        en_dests = {
            2: {"page": 1, "fraction": 0.4, "x": 0.1},
            1: {"page": 1, "fraction": 0.2, "x": 0.1},
            2001: {"page": 2, "fraction": 0.1, "x": 0.1},
            5001: {"page": 3, "fraction": 0.1, "x": 0.1},
        }
        zh_dests = {
            1: {"page": 1, "fraction": 0.25, "x": 0.12},
            2002: {"page": 2, "fraction": 0.3, "x": 0.12},
            2001: {"page": 2, "fraction": 0.15, "x": 0.12},
        }
        assert assemble._seqpos_from_tlxs(en_dests, zh_dests, chunks) == {  # noqa: SLF001
            "0": {"o": en_dests[1], "t": zh_dests[1]},
            "2": {"o": en_dests[2001], "t": zh_dests[2001]},
        }

    def test_build_dual_and_seqpos_passes_known_shas(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from texlate.pipeline.tex import artifacts  # noqa: PLC0415

        en_pdf = tmp_path / "en.pdf"
        zh_pdf = tmp_path / "zh.pdf"
        _make_pdf(en_pdf, "En.", dest_name="tlxs.1")
        _make_pdf(zh_pdf, "Zh.", dest_name="tlxs.1")
        seen: dict[str, object] = {}

        def _spy_align(*_a: object, **kwargs: object) -> None:
            seen["known_shas"] = kwargs.get("known_shas")

        monkeypatch.setattr(artifacts, "align_for_build", _spy_align)
        monkeypatch.setattr(
            artifacts, "build_alignment", lambda *_a, **_k: {"kind": "pages"}
        )
        monkeypatch.setattr(artifacts, "pdf_labels", lambda *_a, **_k: [])
        artifacts.build_dual_and_seqpos(
            tmp_path,
            en_pdf=en_pdf,
            zh_pdf=zh_pdf,
            chunk_rows=[],
            scans={},
            zh_dir=tmp_path,
            callbacks=PipelineCallbacks(),
        )
        known = seen["known_shas"]
        assert isinstance(known, tuple)
        assert len(known) == 3  # noqa: PLR2004
        assert isinstance(known[0], str)
        assert len(known[0]) == 64  # noqa: PLR2004
        assert isinstance(known[1], str)
        assert len(known[1]) == 64  # noqa: PLR2004
        assert known[2] is None

    def test_align_keeps_sentmap_when_only_one_pdf_has_native_tlxs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        en_pdf = tmp_path / "en.pdf"
        zh_pdf = tmp_path / "zh.pdf"
        _make_pdf(en_pdf, "First sentence. Second sentence.", dest_name=None)
        _make_pdf(zh_pdf, "First sentence. Second sentence.", dest_name="tlxs.1")
        dual = {
            "version": 1,
            "chunks": [
                {
                    "seq": 0,
                    "chunk_id": "c0",
                    "src_file": "main.tex",
                    "en": "First sentence. Second sentence.",
                    "zh": "First sentence. Second sentence.",
                    "kind": "para",
                    "status": "ok",
                }
            ],
        }
        assert assemble._has_native_tlxs(en_pdf, zh_pdf, dual["chunks"]) is False  # noqa: SLF001

        calls = 0

        def _fake_sentmap(*_a: object, **_k: object) -> dict[str, object]:
            nonlocal calls
            calls += 1
            return {"version": 1, "chunks": {}}

        monkeypatch.setattr(assemble, "build_sentmap", _fake_sentmap)
        dual_path = tmp_path / "dual.json"
        dual_path.write_text(json.dumps(dual), encoding="utf-8")
        cache_path = tmp_path / "seqpos.json"
        res = assemble.align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
        assert res is not None
        assert calls == 1
        assert res.sentmap_path == tmp_path / "sentmap.json"
        assert res.sentmap_sha256 is not None

    def test_align_requires_meaningful_tlxs_coverage(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        en_pdf = tmp_path / "en.pdf"
        zh_pdf = tmp_path / "zh.pdf"
        _make_pdf(en_pdf, "First sentence.", dest_name="tlxs.1")
        _make_pdf(zh_pdf, "First sentence.", dest_name="tlxs.1")
        chunks = [
            {
                "seq": i,
                "chunk_id": f"c{i}",
                "src_file": "main.tex",
                "en": f"Sentence {i}.",
                "zh": f"第{i}句。",
                "kind": "para",
                "status": "ok",
            }
            for i in range(10)
        ]
        assert assemble._has_native_tlxs(en_pdf, zh_pdf, chunks) is False  # noqa: SLF001

        calls = 0

        def _fake_sentmap(*_a: object, **_k: object) -> dict[str, object]:
            nonlocal calls
            calls += 1
            return {"version": 1, "chunks": {}}

        monkeypatch.setattr(assemble, "build_sentmap", _fake_sentmap)
        dual = {"version": 1, "chunks": chunks}
        dual_path = tmp_path / "dual.json"
        dual_path.write_text(json.dumps(dual), encoding="utf-8")
        res = assemble.align_for_build(
            en_pdf, zh_pdf, dual_path, tmp_path / "seqpos.json", dual=dual
        )
        assert res is not None
        assert calls == 1
        assert res.sentmap_path == tmp_path / "sentmap.json"


class TestResolveChunkTlxsGroups:
    """``resolve_chunk_tlxs_groups`` 单源一致性：堵住无 ``sent_groups`` 与回退块伪降级。"""

    def test_single_group_fallback_and_non_prose_guard(self) -> None:
        from texlate.latex.reconstruct import resolve_chunk_tlxs_groups  # noqa: PLC0415

        en = "First sentence here. Second sentence follows."
        zh = "第一句。第二句。"
        # 无 sent_groups 的多句散文块 → 确定性整块单组
        assert resolve_chunk_tlxs_groups(
            en, zh, "para", None, 4, lambda s: s, lambda s: s
        ) == [(4001, 0, len(en), 0, len(zh))]
        # 显式 sent_groups → 保持多组
        sg = [[0, 20, 0, 4], [21, len(en), 4, len(zh)]]
        assert resolve_chunk_tlxs_groups(
            en, zh, "para", sg, 4, lambda s: s, lambda s: s
        ) == [(4001, 0, 20, 0, 4), (4002, 21, len(en), 4, len(zh))]
        # 非散文上下文 / 空译文 → 拒绝打标
        assert (
            resolve_chunk_tlxs_groups(
                en, zh, "section", sg, 4, lambda s: s, lambda s: s
            )
            == []
        )
        assert (
            resolve_chunk_tlxs_groups(
                en, zh, "table_text", sg, 4, lambda s: s, lambda s: s
            )
            == []
        )
        assert (
            resolve_chunk_tlxs_groups(en, "", "para", None, 4, lambda s: s, lambda s: s)
            == []
        )

    def test_fallback_orig_emits_dense_en_atomic_ids(self) -> None:
        from texlate.latex.reconstruct import (  # noqa: PLC0415
            compute_en_atomic_groups,
            resolve_chunk_tlxs_groups,
        )

        # 花括号平衡，但第 2 句含展示数学 \[...\] 触发 _safe_span -> None
        en = r"Alpha sentence. Middle \[x=1\] sentence. Omega sentence."
        atoms = compute_en_atomic_groups(en, "para", 7, lambda s: s)
        groups = resolve_chunk_tlxs_groups(en, None, "para", None, 7, lambda s: s)
        assert len(atoms) == 2  # noqa: PLR2004
        assert [a[0] for a in atoms] == [7001, 7002]
        assert len(groups) == 2  # noqa: PLR2004
        assert [g[0] for g in groups] == [7001, 7002]
        assert [en[g[1] : g[2]] for g in groups] == [
            "Alpha sentence.",
            "Omega sentence.",
        ]
        assert all(g[1] == g[3] and g[2] == g[4] for g in groups)

        clean_en = "Alpha sentence. \\emph{Beta}. Omega sentence."
        clean_groups = resolve_chunk_tlxs_groups(
            clean_en, None, "para", None, 7, lambda s: s
        )
        assert len(clean_groups) == 3  # noqa: PLR2004
        assert [g[0] for g in clean_groups] == [7001, 7002, 7003]
        assert all(g[1] == g[3] and g[2] == g[4] for g in clean_groups)

    def test_build_tlxs_sent_groups_empty_ok_and_nested_chunk_sync(self) -> None:
        from texlate.latex.gullet import ScopeMacroTable  # noqa: PLC0415
        from texlate.latex.model import Chunk, Piece, PieceKind, ScanResult, Span  # noqa: PLC0415
        from texlate.pipeline.config import chunk_db_id  # noqa: PLC0415
        from texlate.pipeline.tex.artifacts import _build_tlxs_sent_groups  # noqa: PLC0415

        # 1) status=="ok" 但 translation=="" 与 core.py 同口径按原文回退发射原子 SB/SE
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence here is long enough.\n\n"
            "Fallback alpha. Fallback beta.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        zh0 = "第一句。"
        zh_out = reconstruct(res, {0: zh0}, mark_seq0=10)
        rows = [
            {
                "seq": 10,
                "chunk_id": chunk_db_id(
                    "main.tex", res.chunks[0].span.start, res.chunks[0].span.end
                ),
                "src_file": "main.tex",
                "src_text": res.chunks[0].content,
                "translation": zh0,
                "status": "ok",
            },
            {
                "seq": 11,
                "chunk_id": chunk_db_id(
                    "main.tex", res.chunks[1].span.start, res.chunks[1].span.end
                ),
                "src_file": "main.tex",
                "src_text": res.chunks[1].content,
                "translation": "",
                "status": "ok",
            },
        ]
        sg_by_seq = _build_tlxs_sent_groups(rows, {}, scans={"main.tex": res})
        expected_sids = [
            str(seq * 1000 + i)
            for seq, gs in sorted(sg_by_seq.items())
            for i in range(1, len(gs) + 1)
        ]
        assert expected_sids == ["10001", "11001", "11002"]
        assert TLXS_OPEN_RX.findall(zh_out) == expected_sids

        # 2) 嵌套 [[CHUNK_1]] 展开含 \begin{equation} 时，_build_tlxs_sent_groups 用 _Expander 同步拒标
        c0 = Chunk(
            id=0,
            content="Outer [[CHUNK_1]] end.",
            context="para",
            span=Span(0, 22),
        )
        c1 = Chunk(
            id=1,
            content=r"\begin{equation}x=1\end{equation}",
            context="para",
            span=Span(23, 56),
        )
        nested_res = ScanResult(
            protected_tex="[[CHUNK_0]]",
            vtex="[[CHUNK_0]]",
            pieces=[Piece(PieceKind.CHUNK_REF, Span(0, 11), "[[CHUNK_0]]")],
            chunks=[c0, c1],
            ph_map={},
            macros=ScopeMacroTable(),
            ph_reserved=set(),
        )
        nested_zh = {0: "外层 [[CHUNK_1]] 完。"}
        nested_out = reconstruct(nested_res, nested_zh, mark_seq0=0)
        nested_rows = [
            {
                "seq": 0,
                "chunk_id": chunk_db_id("main.tex", 0, 22),
                "src_file": "main.tex",
                "src_text": c0.content,
                "translation": nested_zh[0],
                "status": "ok",
                "sent_groups": [[0, len(c0.content), 0, len(nested_zh[0])]],
            },
            {
                "seq": 1,
                "chunk_id": chunk_db_id("main.tex", 23, 56),
                "src_file": "main.tex",
                "src_text": c1.content,
                "translation": "",
                "status": "fallback_orig",
            },
        ]
        nested_sg = _build_tlxs_sent_groups(
            nested_rows, {}, scans={"main.tex": nested_res}
        )
        assert nested_sg == {}
        assert "\\TlxSB{" not in nested_out

    def test_zh_pos_and_artifacts_are_100pct_same_source(self) -> None:
        from texlate.pipeline.config import chunk_db_id  # noqa: PLC0415
        from texlate.pipeline.tex.artifacts import _build_tlxs_sent_groups  # noqa: PLC0415

        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence here. Second sentence follows.\n\n"
            "Fallback alpha. Fallback beta.\n\n"
            "Third alpha. Third beta.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        zh0 = "第一句。第二句。"
        zh2 = "甲句。乙句。"
        sg2 = [[0, 12, 0, 3], [13, 24, 3, 6]]
        # 模拟不支持 sent_groups 的块 0（或被 logfix 清掉）、原文回退块 1、带 sent_groups 的块 2
        trans = {0: zh0, 2: zh2}
        zh_out = reconstruct(res, trans, mark_seq0=10, sent_groups={2: sg2})
        rows = []
        for idx, c in enumerate(res.chunks):
            cid = chunk_db_id("main.tex", c.span.start, c.span.end)
            if idx == 0:
                rows.append(
                    {
                        "seq": 10 + idx,
                        "chunk_id": cid,
                        "src_file": "main.tex",
                        "src_text": c.content,
                        "translation": zh0,
                        "status": "ok",
                    }
                )
            elif idx == 1:
                rows.append(
                    {
                        "seq": 10 + idx,
                        "chunk_id": cid,
                        "src_file": "main.tex",
                        "src_text": c.content,
                        "translation": "",
                        "status": "fallback_orig",
                    }
                )
            else:
                rows.append(
                    {
                        "seq": 10 + idx,
                        "chunk_id": cid,
                        "src_file": "main.tex",
                        "src_text": c.content,
                        "translation": zh2,
                        "status": "ok",
                        "sent_groups": sg2,
                    }
                )
        sg_by_seq = _build_tlxs_sent_groups(rows, {}, scans={"main.tex": res})
        expected_sids = [
            str(seq * 1000 + i)
            for seq, gs in sorted(sg_by_seq.items())
            for i in range(1, len(gs) + 1)
        ]
        assert TLXS_OPEN_RX.findall(zh_out) == expected_sids
        assert expected_sids == ["10001", "11001", "11002", "12001", "12002"]

        # 全文件零 sent_groups（非 sent_groups 模型）同样 100% 同源产出 SB/SE
        zh_no_sg = reconstruct(res, trans, mark_seq0=10, sent_groups=None)
        rows_no_sg = [{k: v for k, v in r.items() if k != "sent_groups"} for r in rows]
        sg_no_sg = _build_tlxs_sent_groups(rows_no_sg, {}, scans={"main.tex": res})
        expected_no_sg = [
            str(seq * 1000 + i)
            for seq, gs in sorted(sg_no_sg.items())
            for i in range(1, len(gs) + 1)
        ]
        assert TLXS_OPEN_RX.findall(zh_no_sg) == expected_no_sg
        assert expected_no_sg == ["10001", "11001", "11002", "12001"]
