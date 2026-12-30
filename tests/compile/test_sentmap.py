"""零 LLM 三阶段句级对位与连续密铺（``texlate.compile.align.sentmap``）单元测试。"""

from __future__ import annotations

import json
from array import array
from typing import TYPE_CHECKING

from texlate.compile.align import assemble
from texlate.compile.align import match as match_mod
from texlate.compile.align.assemble import _read_align_cache
from texlate.compile.align.bead_snap import (
    _find_anchor_pos,
    _gap_split_bead_span,
    _sentence_anchor,
    _snap_cuts_to_geom,
    _tile_chunk_beads,
)
from texlate.compile.align.match import _match_side
from texlate.compile.align.sent_split import _maybe_subsplit_enum, sentence_groups
from texlate.compile.align.sentmap import (
    SENTMAP_VERSION,
    _next_non_float_bound,
    _refine_and_holes,
    _refine_chunk_span,
    align_chunk_sentences,
    build_sentmap,
    split_en_source,
    split_zh_source,
)
from texlate.compile.align.stream import (
    CharStream,
    CharStreamGeom,
    LineGeom,
    RawChar,
    _char_stream,
    _filter_chrome_lines,
    _mark_text_geom,
)
from texlate.core.fs import sha256_file

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _en_texts(text: str, kind: str = "para") -> list[str]:
    return [text[a:b] for a, b in split_en_source(text, kind)]


def _zh_texts(text: str, kind: str = "para") -> list[str]:
    return [text[a:b] for a, b in split_zh_source(text, kind)]


def _fake_geom(
    lines_spec: list[tuple[int, float, float, str]],
) -> tuple[str, CharStreamGeom]:
    """根据 ``(page, y0, y1, text)`` 构造等宽合成 ``CharStreamGeom``（仅保留 alnum 小写）。"""
    chars_out: list[str] = []
    geom_lines: list[LineGeom] = []
    norm_line: array[int] = array("I")
    norm_idx: array[int] = array("I")
    for pg, y0, y1, txt in lines_spec:
        lid = len(geom_lines)
        raw_chars: list[RawChar] = []
        step = 0.8 / max(1, len(txt))
        for i, ch in enumerate(txt):
            x0 = 0.1 + i * step
            x1 = x0 + step * 0.9
            raw_chars.append(RawChar(ch, x0, y0, x1, y1))
            if ch.isalnum():
                chars_out.append(ch.lower())
                norm_line.append(lid)
                norm_idx.append(i)
        geom_lines.append(LineGeom(pg, y0, y1, raw_chars))
    return "".join(chars_out), CharStreamGeom(geom_lines, norm_line, norm_idx)


class TestStage1Split:
    def test_en_bold_runin_and_macro_after_punct(self) -> None:
        src = (
            r"\textbf{Overview.} We study alignment ([[REF_784]]).[[MACRO_785]] "
            r"Results confirm Eq. 3.14 holds for e.g. transformers."
        )
        sents = _en_texts(src)
        assert sents == [
            r"\textbf{Overview.}",
            r"We study alignment ([[REF_784]]).",
            r"[[MACRO_785]] Results confirm Eq. 3.14 holds for e.g. transformers.",
        ]

    def test_zh_bold_runin_and_macro_after_punct(self) -> None:
        src = r"\textbf{概述。}我们研究对齐（[[REF_784]]）。[[MACRO_785]]结果如 Fig. 2 所示。"
        sents = _zh_texts(src)
        assert sents == [
            r"\textbf{概述。}",
            r"我们研究对齐（[[REF_784]]）。",
            r"[[MACRO_785]]结果如 Fig. 2 所示。",
        ]

    def test_heading_caption_table_and_bibitem_single_bead(self) -> None:
        assert len(split_en_source("1. Intro. Background.", "section_title")) == 1
        assert len(split_zh_source("1. 引言。背景。", "table_text")) == 1
        assert len(split_en_source("[[BIB_1]] A. Smith. Title. 2024.", "para")) == 1


class TestStage2Align:
    def test_fast_path_1_to_1_and_placeholder_conflict_dp(self) -> None:
        en_ok = ["First [[MATH_1]] sentence.", "Second [[CITE_2]] sentence."]
        zh_ok = ["第一句 [[MATH_1]]。", "第二句 [[CITE_2]]。"]
        assert align_chunk_sentences(en_ok, zh_ok) == [
            ((0, 1), (0, 1)),
            ((1, 2), (1, 2)),
        ]

        # 句数不同：DP 依据占位符 ID 精确合并 2:1
        en_split = [
            "Intro part [[MATH_1]].",
            "Continuation [[CITE_2]].",
            "Closing [[REF_3]].",
        ]
        zh_merged = [
            "前半 [[MATH_1]] 与后半 [[CITE_2]] 合并。",
            "收尾 [[REF_3]]。",
        ]
        assert align_chunk_sentences(en_split, zh_merged) == [
            ((0, 2), (0, 1)),
            ((2, 3), (1, 2)),
        ]

        en, zh = " ".join(en_split), " ".join(zh_merged)
        assert [(en[a:b], zh[c:d]) for (a, b), (c, d) in sentence_groups(en, zh)] == [
            (" ".join(en_split[:2]), zh_merged[0]),
            (en_split[2], zh_merged[1]),
        ]

        # 同句数但占位符跨句错位：放弃 1:1 快路，走 DP
        en_conf = ["A [[MATH_1]]", "B", "C [[REF_2]]"]
        zh_conf = ["甲", "乙 [[MATH_1]]", "丙 [[REF_2]]"]
        aligned = align_chunk_sentences(en_conf, zh_conf)
        # 末句 [[REF_2]] 必须独立对齐，前两句可合并以匹配 [[MATH_1]]
        assert aligned[-1] == ((2, 3), (2, 3))

    def test_groups_without_pages_or_counterpart(self) -> None:
        assert sentence_groups("", "  ") == []
        assert sentence_groups("", "甲。乙。") == [
            ((0, 0), (0, 2)),
            ((0, 0), (2, 4)),
        ]
        assert sentence_groups("  Intro. Next.", "", "section_title") == [
            ((2, 14), (0, 0))
        ]

    def test_long_enumeration_strict_parity_subsplit(self) -> None:
        en = (
            "Our framework provides several key properties across all benchmark tasks "
            "evaluated in this extensive empirical study including "
            "(i) fast convergence under noisy stochastic optimization schedules, "
            "(ii) strong generalization to out-of-distribution test domains, and "
            "(iii) compact memory footprints suitable for deployment on edge hardware."
        )
        zh = (
            "我们的框架在本次广泛实证研究评估的所有基准任务上均具备多项关键性质，包括"
            "(i) 在噪声随机优化调度下实现快速收敛，"
            "(ii) 对分布外测试领域具有强大的泛化能力，以及"
            "(iii) 紧凑的内存占用适合部署在边缘硬件设备上。"
        )
        sub = _maybe_subsplit_enum(en, (0, len(en)), zh, (0, len(zh)))
        assert sub is not None
        assert sentence_groups(en, zh) == sub
        assert len(sub) == 4  # noqa: PLR2004

        # 序列不一致时严格放弃子句拆分
        zh_bad = zh.replace("(ii)", "(2)")
        assert _maybe_subsplit_enum(en, (0, len(en)), zh_bad, (0, len(zh_bad))) is None


class TestStage3BuildSentmap:
    def test_babeldoc_empty_chunks_returns_none(self) -> None:
        s, g = _fake_geom([(1, 0.1, 0.12, "Hello world.")])
        assert build_sentmap([], s, g, {}, s, g, {}) is None
        assert (
            build_sentmap(
                [{"seq": 0, "en": "Hello.", "zh": "你好。"}],
                s,
                None,
                {},
                s,
                None,
                {},
            )
            is None
        )

    def test_exclusion_hole_for_cross_page_caption(self) -> None:
        en_text = "Alpha start sentence. Omega end sentence."
        zh_text = "甲开始句子。乙结束句子。"
        cap_en = "Figure 1 floating caption."
        cap_zh = "图1浮动图题。"

        en_stream, en_geom = _fake_geom(
            [
                (1, 0.80, 0.82, "Alpha start sentence."),
                (2, 0.15, 0.17, cap_en),
                (2, 0.25, 0.27, "Omega end sentence."),
            ]
        )
        zh_stream, zh_geom = _fake_geom(
            [
                (1, 0.80, 0.82, "甲开始句子。"),
                (2, 0.15, 0.17, cap_zh),
                (2, 0.25, 0.27, "乙结束句子。"),
            ]
        )
        chunks = [
            {"seq": 10, "kind": "para", "en": en_text, "zh": zh_text},
            {"seq": 11, "kind": "caption", "en": cap_en, "zh": cap_zh},
        ]
        sm = build_sentmap(
            chunks,
            en_stream,
            en_geom,
            {
                10: (0, len(en_stream)),
                11: (
                    en_stream.index("figure1"),
                    en_stream.index("figure1") + len("figure1floatingcaption"),
                ),
            },
            zh_stream,
            zh_geom,
            {
                10: (0, len(zh_stream)),
                11: (
                    zh_stream.index("图1"),
                    zh_stream.index("图1") + len("图1浮动图题"),
                ),
            },
        )
        assert sm is not None
        assert sm["v"] == SENTMAP_VERSION
        seq10_beads = [b for b in sm["beads"] if b["s"] == 10]  # noqa: PLR2004
        assert len(seq10_beads) == 2  # noqa: PLR2004
        # 挖空后 seq=10 绝不能包含浮动图题所在纵带 (1500..1700)
        for bead in seq10_beads:
            for rect in bead["e"] + bead["z"]:
                if rect[0] == 2:  # noqa: PLR2004
                    assert rect[2] >= 2400  # noqa: PLR2004

    def test_dmath_guard_and_trailing_punct_and_prose_clamp(self) -> None:
        # 构造含极端高上标字形的单行，验证纵高钳位在 prose_y0 ± 0.25*prose_h
        raw_chars = [
            RawChar("A", 0.10, 0.50, 0.12, 0.52),
            RawChar("b", 0.12, 0.50, 0.14, 0.52),
            RawChar(
                "^", 0.14, 0.20, 0.16, 0.52
            ),  # 极端拉高的异常字形（非 alnum，夹在句中）
            RawChar("c", 0.16, 0.50, 0.18, 0.52),
            RawChar(".", 0.18, 0.51, 0.19, 0.52),
            RawChar("”", 0.19, 0.50, 0.20, 0.52),
        ]
        lg = LineGeom(1, 0.50, 0.52, raw_chars)
        en_geom = CharStreamGeom([lg], array("I", [0, 0, 0]), array("I", [0, 1, 3]))
        en_stream = "abc"
        # 含 [[DMATH_1]] 的正文只取非公式子段
        chunks = [
            {
                "seq": 0,
                "kind": "para",
                "en": "Abc [[DMATH_1]].",
                "zh": "甲 [[DMATH_1]]。",
            },
            {
                "seq": 1,
                "kind": "para",
                "en": "[[DMATH_2]]",
                "zh": "[[DMATH_2]]",
            },
        ]
        zh_stream, zh_geom = _fake_geom([(1, 0.50, 0.52, "甲。")])
        sm = build_sentmap(
            chunks,
            en_stream,
            en_geom,
            {0: (0, len(en_stream)), 1: (0, len(en_stream))},
            zh_stream,
            zh_geom,
            {0: (0, len(zh_stream)), 1: (0, len(zh_stream))},
        )
        assert sm is not None
        seq0 = [b for b in sm["beads"] if b["s"] == 0]
        assert len(seq0) == 1
        r = seq0[0]["e"][0]
        # prose_y0=5000, prose_h=200 → 上界钳位 4950，尾标点 `.` 与 `”` 被吸收到 x1=2000
        assert r[2] >= 4950  # noqa: PLR2004
        assert r[3] == 2000  # noqa: PLR2004
        # 纯 [[DMATH_2]] 块不产出矩形
        assert [b for b in sm["beads"] if b["s"] == 1] == []


def test_sentence_ignores_duplicate_caption_after_intervening_text() -> None:
    stream = "alphamorebetagapbeta"
    # 搜索从上一句尾开始，图注在几个字符之后，正文在图注之后。
    assert _sentence_anchor(stream, "beta", 5, len(stream), [(9, 13)]) == (16, 20)
    assert _sentence_anchor(stream, "beta", 5, 16, [(9, 13)]) is None


class TestFinalReviewRegressions:
    def test_major1_duplicate_prefix_and_hole_skip_and_dmath_lead_guard(self) -> None:
        # 1) 重复前缀句（True. True.）不得回落到上一句内导致 bead 0 为空
        en_stream, en_geom = _fake_geom([(1, 0.20, 0.22, "True. True.")])
        rects = _tile_chunk_beads(
            "True. True.",
            [(0, 5), (6, 11)],
            en_stream,
            en_geom,
            0,
            len(en_stream),
            [],
        )
        assert len(rects) == 2  # noqa: PLR2004
        assert rects[0]
        assert rects[1]
        assert rects[0][0][3] <= rects[1][0][1]

        # 2) 搜索起点落入空洞时须跳过空洞
        h_stream, h_geom = _fake_geom(
            [
                (1, 0.20, 0.22, "Alpha."),
                (1, 0.30, 0.32, "Beta."),
                (1, 0.40, 0.42, "Beta."),
            ]
        )
        hole = (len("alpha"), len("alpha") + len("beta"))
        h_rects = _tile_chunk_beads(
            "Alpha. Beta.",
            [(0, 6), (7, 12)],
            h_stream,
            h_geom,
            0,
            len(h_stream),
            [hole],
        )
        assert h_rects[0]
        assert h_rects[1]
        # 第二句必须命中空洞后的 Beta（y0=4000），而非空洞内的 Beta（y0=3000）
        assert h_rects[1][0][2] == 4000  # noqa: PLR2004

        # 3) 上句以 [[DMATH_1]] 结尾、本句以 [[MATH_1]] 开头时，不将 DMATH 吸入本句
        d_stream, d_geom = _fake_geom([(1, 0.50, 0.52, "IntroxplusyAftermath.")])
        d_rects = _tile_chunk_beads(
            "Intro [[DMATH_1]] [[MATH_1]] Aftermath.",
            [(0, 17), (18, 39)],
            d_stream,
            d_geom,
            0,
            len(d_stream),
            [],
        )
        assert d_rects[0]
        assert d_rects[1]
        after_x0 = d_geom.lines[0].chars[len("Introxplusy")].x0
        assert d_rects[1][0][1] >= round(after_x0 * 10000) - 5

    def test_major2_neighbor_max_bound_and_partial_float_hole(self) -> None:
        stream = "firststart" + ("x" * 20) + "secondstartcapbody"
        # chunk 1 缺尾锚时扩搜上界受限于非浮动邻块 chunk 2 的 raw_lo，不得吞入 chunk 2
        chunks_by_seq = {
            1: {"seq": 1, "kind": "para", "en": "firststart missingtail"},
            2: {"seq": 2, "kind": "para", "en": "secondstartcap"},
            3: {"seq": 3, "kind": "caption", "en": "capbody"},
        }
        raw_spans = {
            1: (0, 12),
            2: (30, 44),
            # 浮动图题精修后仍与 chunk 2 尾部 [41, 44) 部分交叠（非严格内嵌）
            3: (41, 48),
        }
        refined, holes = _refine_and_holes("en", chunks_by_seq, raw_spans, stream, {3})
        assert refined[1][1] <= 30  # noqa: PLR2004
        assert refined[2] == (30, 44)
        assert refined[3] == (41, 48)
        assert holes[2] == [(41, 44)]

    def test_major3_chrome_filter_margin_folio_and_label_prefix(self) -> None:
        rows = [
            # A4 1 英寸上边距（72/842 ≈ 0.0855）：不得被顶带误杀
            (1, 0.0855, 0.12, 0.88, 10.0, "Body top line A", "bodytoplinea", []),
            (2, 0.0855, 0.12, 0.88, 10.0, "Body top line B", "bodytoplineb", []),
            (3, 0.0855, 0.12, 0.88, 10.0, "Body top line C", "bodytoplinec", []),
            # 非页码水平位置且数值远离页号的数字行：不得被误杀
            (1, 0.95, 0.20, 0.26, 10.0, "42", "42", []),
            # 居中极底带真实页码：应被过滤
            (1, 0.95, 0.48, 0.52, 10.0, "1", "1", []),
            # 跨 3 页的 Table 1/2/3：标签前缀保留数字，不得折叠误杀
            (1, 0.05, 0.12, 0.50, 10.0, "Table 1", "table1", []),
            (2, 0.05, 0.12, 0.50, 10.0, "Table 2", "table2", []),
            (3, 0.05, 0.12, 0.50, 10.0, "Table 3", "table3", []),
            # 跨 3 页的真运行头：仍应过滤
            (1, 0.04, 0.12, 0.50, 10.0, "Page 1 Header", "page1header", []),
            (2, 0.04, 0.12, 0.50, 10.0, "Page 2 Header", "page2header", []),
            (3, 0.04, 0.12, 0.50, 10.0, "Page 3 Header", "page3header", []),
        ]
        kept_raws = [r[5] for r in _filter_chrome_lines(rows)]
        assert "Body top line A" in kept_raws
        assert "42" in kept_raws
        assert "1" not in kept_raws
        assert {"Table 1", "Table 2", "Table 3"}.issubset(kept_raws)
        assert "Page 1 Header" not in kept_raws

    def test_major4_float_fallback_skips_short_and_ambiguous(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []
        orig_win = match_mod._page_window_offsets  # noqa: SLF001

        def _spy_win(
            bounds: list[tuple[int, int, float, float, float]],
            est_off: int,
            stream_len: int,
            page_win: int = 3,
        ) -> tuple[int, int]:
            calls.append("win")
            return orig_win(bounds, est_off, stream_len, page_win)

        monkeypatch.setattr(match_mod, "_page_window_offsets", _spy_win)

        stream = "xx" + "模x型abc" + "图1结a果xxx图1结b果yyy图1结c果zzz"
        bounds = [(0, 1, 0.1, 0.1, 0.9)]
        # len < 4 的超短 CJK 浮动针不得进入 ±3 页浮动兜底
        hit_tiny = _match_side(
            [(9, "模型")],
            stream,
            prior={9: 0},
            lo_known={8: 0, 11: 2},
            bounds=bounds,
            float_seqs={9},
        )
        assert 9 not in hit_tiny  # noqa: PLR2004
        assert calls == []

        # 4..5 字且候选 > 2 时同样放弃，防误锚正文挖假洞
        monkeypatch.setattr(
            match_mod,
            "_match_all",
            lambda *_a, **_kw: [(10, 0.9, 14), (20, 0.9, 24), (30, 0.9, 34)],
        )
        hit_amb = _match_side(
            [(10, "图1结果")],
            stream,
            prior={10: 0},
            lo_known={8: 0, 11: 2},
            bounds=bounds,
            float_seqs={10},
        )
        assert calls == ["win"]
        assert 10 not in hit_amb  # noqa: PLR2004

    def test_major5_read_align_cache_rejects_corrupted_sentmap(
        self, tmp_path: Path
    ) -> None:
        sm_path = tmp_path / "sentmap.json"
        cache_path = tmp_path / "seqpos.json"
        sm_path.write_text('{"v":2,"sents":[],"maths":[]}', encoding="utf-8")
        good_sha = sha256_file(sm_path)
        fp = {"v": 4, "en_sha256": "a", "zh_sha256": "b", "dual_sha256": "c"}
        cache_path.write_text(
            json.dumps({"fingerprint": fp, "seqpos": {}, "sentmap_sha256": good_sha}),
            encoding="utf-8",
        )
        assert _read_align_cache(cache_path, sm_path, fp) is not None
        # 旧盘 v1 缓存必须失效以触发透明升版
        sm_path.write_text('{"v":1,"beads":[]}', encoding="utf-8")
        v1_sha = sha256_file(sm_path)
        cache_path.write_text(
            json.dumps({"fingerprint": fp, "seqpos": {}, "sentmap_sha256": v1_sha}),
            encoding="utf-8",
        )
        assert _read_align_cache(cache_path, sm_path, fp) is None
        # 截断/篡改 sentmap.json 后缓存必须失效
        sm_path.write_text("{corrupt", encoding="utf-8")
        cache_path.write_text(
            json.dumps({"fingerprint": fp, "seqpos": {}, "sentmap_sha256": good_sha}),
            encoding="utf-8",
        )
        assert _read_align_cache(cache_path, sm_path, fp) is None

    def test_major7_and_minor10_trailing_cite_and_abbrevs(self) -> None:
        # 尾随 [[CITE_n]] / [[REF_n]] 保持附着于前句
        assert _en_texts("We show this.[[CITE_1]] Next.") == [
            "We show this.[[CITE_1]]",
            "Next.",
        ]
        assert _zh_texts("结果如上。[[CITE_1]]下一句。") == [
            "结果如上。[[CITE_1]]",
            "下一句。",
        ]
        # 中文 \citet 句首（引用后接空白）仍留在下句
        assert _zh_texts("背景如下。[[CITE_49]] 考察了指标。") == [
            "背景如下。",
            "[[CITE_49]] 考察了指标。",
        ]
        # etc. 后接大写句首放行切句；普通词 line./no. 非数字后放行切句
        assert _en_texts("Dogs, cats, etc. Next sentence.") == [
            "Dogs, cats, etc.",
            "Next sentence.",
        ]
        assert _en_texts("This is the last line. Next sentence.") == [
            "This is the last line.",
            "Next sentence.",
        ]
        assert _en_texts("Sample No. 5 is valid.") == ["Sample No. 5 is valid."]


class TestFivePillarRegressions:
    def test_pillar1_mark_text_geom_top_to_top_no_bleed_no_overlap(self) -> None:
        # 模拟相邻两段：p1 行顶 0.200/0.215，p2 行顶 0.228/0.243（10pt 字号，基线 y = (1 - fr)*h - 0.8*sz）
        w, h, sz = 612.0, 792.0, 10.0

        def _y_for_top(fr: float) -> float:
            return (1.0 - fr) * h - 0.8 * sz

        stream = "aaabbbcccddd"
        bounds = [
            (0, 1, 0.200, 0.1, 0.9),
            (3, 1, 0.215, 0.1, 0.9),
            (6, 1, 0.228, 0.1, 0.9),
            (9, 1, 0.243, 0.1, 0.9),
        ]
        marks = {
            22: [
                {
                    "page": 1,
                    "fraction": 0.200,
                    "x": 0.1,
                    "chars": 6,
                    "runs": [
                        (_y_for_top(0.200), 61.2, sz, 400.0),
                        (_y_for_top(0.215), 61.2, sz, 400.0),
                    ],
                }
            ],
            23: [
                {
                    "page": 1,
                    "fraction": 0.228,
                    "x": 0.1,
                    "chars": 6,
                    "runs": [
                        (_y_for_top(0.228), 61.2, sz, 400.0),
                        (_y_for_top(0.243), 61.2, sz, 400.0),
                    ],
                }
            ],
        }
        _mark_text_geom(marks, stream, bounds, [(w, h)])
        assert marks[22][0]["text"] == "aaabbb"
        assert marks[23][0]["text"] == "cccddd"
        assert marks[22][0]["stream_span"] == (0, 6)
        assert marks[23][0]["stream_span"] == (6, 12)

        # 竞争边界行：M1/M2 同时覆盖 fr=0.228 时唯一归属后起标记 M2
        marks_tie = {
            1: [
                {
                    "page": 1,
                    "fraction": 0.200,
                    "x": 0.1,
                    "chars": 9,
                    "runs": [
                        (_y_for_top(0.200), 61.2, sz, 400.0),
                        (_y_for_top(0.228), 61.2, sz, 400.0),
                    ],
                }
            ],
            2: [
                {
                    "page": 1,
                    "fraction": 0.228,
                    "x": 0.1,
                    "chars": 6,
                    "runs": [
                        (_y_for_top(0.228), 61.2, sz, 400.0),
                        (_y_for_top(0.243), 61.2, sz, 400.0),
                    ],
                }
            ],
        }
        _mark_text_geom(marks_tie, stream, bounds, [(w, h)])
        assert marks_tie[1][0]["stream_span"][1] <= marks_tie[2][0]["stream_span"][0]
        assert marks_tie[2][0]["text"] == "cccddd"

    def test_pillar1_form_xobject_plot_excluded_and_tlxc_form_kept(
        self, tmp_path: Path
    ) -> None:
        from pypdf import PdfWriter  # noqa: PLC0415
        from pypdf.generic import (  # noqa: PLC0415
            DecodedStreamObject,
            DictionaryObject,
            NameObject,
            RectangleObject,
        )

        writer = PdfWriter()
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font)  # noqa: SLF001

        # 无 /TLXC 的绘图 Form XObject（缩放放置后占页面 ~15%）
        plot_form = DecodedStreamObject()
        plot_form.set_data(b"BT /F1 10 Tf 1 0 0 1 10 20 Tm (PlotTickLabel999) Tj ET")
        plot_form[NameObject("/Type")] = NameObject("/XObject")
        plot_form[NameObject("/Subtype")] = NameObject("/Form")
        plot_form[NameObject("/BBox")] = RectangleObject([0, 0, 300, 200])
        plot_form[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        plot_ref = writer._add_object(plot_form)  # noqa: SLF001

        # 含 /TLXC 的正文 Form XObject（不得排除）
        prose_form = DecodedStreamObject()
        prose_form.set_data(
            b"BT /F1 12 Tf 1 0 0 1 72 100 Tm "
            b"/TLXC << /MCID 50001 >> BDC (WrappedBodyProse) Tj 0 -12 Td EMC ET"
        )
        prose_form[NameObject("/Type")] = NameObject("/XObject")
        prose_form[NameObject("/Subtype")] = NameObject("/Form")
        prose_form[NameObject("/BBox")] = RectangleObject([0, 0, 400, 200])
        prose_form[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        prose_ref = writer._add_object(prose_form)  # noqa: SLF001

        page = writer.add_blank_page(width=612, height=792)
        content = DecodedStreamObject()
        content.set_data(
            b"q 1 0 0 1 100 100 cm /FmPlot Do Q "
            b"q 1 0 0 1 0 400 cm /FmProse Do Q "
            b"BT /F1 12 Tf 1 0 0 1 72 720 Tm "
            b"/TLXC << /MCID 50000 >> BDC (PageBodyText) Tj 0 -12 Td EMC ET"
        )
        page[NameObject("/Contents")] = writer._add_object(content)  # noqa: SLF001
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
                NameObject("/XObject"): DictionaryObject(
                    {
                        NameObject("/FmPlot"): plot_ref,
                        NameObject("/FmProse"): prose_ref,
                    }
                ),
            }
        )
        pdf = tmp_path / "xobj_excl.pdf"
        with pdf.open("wb") as fh:
            writer.write(fh)

        cs = _char_stream(pdf, collect_marks=True)
        assert "plotticklabel999" not in cs.text
        assert "wrappedbodyprose" in cs.text
        assert "pagebodytext" in cs.text

    def test_pillar2_next_bound_overlap_tail_window_and_trusted_mark_end(self) -> None:
        # 1) _next_non_float_bound 保留 nlo >= rhi 保护，避免重叠短块误截断 raw_hi
        raw = {1: (10, 60), 2: (40, 80), 3: (100, 140)}
        assert _next_non_float_bound([1, 2, 3], 0, raw, set(), 500) == 100  # noqa: PLR2004

    def test_exact_ivs_cross_page_preserves_footnote_hole(self) -> None:
        # 模拟跨页 /TLXC 标记：seq=10 跨越 p1 与 p2，中间插入脚注 seq=99
        p1_a = "First sentence here."
        fn = "Footnote text one."
        p2_b = "Second sentence continues. Third sentence ends."
        norm_text, geom = _fake_geom(
            [
                (1, 0.85, 0.87, p1_a),
                (1, 0.92, 0.94, fn),
                (2, 0.10, 0.12, p2_b),
            ]
        )
        a_end = len("".join(ch.lower() for ch in p1_a if ch.isalnum()))
        fn_end = a_end + len("".join(ch.lower() for ch in fn if ch.isalnum()))
        chunks = [
            {
                "seq": 10,
                "kind": "para",
                "en": "First sentence here. Second sentence continues. Third sentence ends.",
                "zh": "第一句。第二句继续。第三句结束。",
            },
            {
                "seq": 99,
                "kind": "para",
                "en": "Footnote text one.",
                "zh": "脚注文本。",
            },
        ]
        sm = build_sentmap(
            chunks,
            norm_text,
            geom,
            {10: (0, len(norm_text)), 99: (a_end, fn_end)},
            "",
            None,
            {},
            en_trusted_seqs={10, 99},
            en_exact_ivs={
                10: [(0, a_end), (fn_end, len(norm_text))],
                99: [(a_end, fn_end)],
            },
        )
        assert sm is not None
        b10 = [b for b in sm["beads"] if b["s"] == 10]  # noqa: PLR2004
        assert len(b10) == 3  # noqa: PLR2004
        assert all(b["e"] for b in b10)
        assert [r[0] for r in b10[0]["e"]] == [1]
        assert [r[0] for r in b10[1]["e"]] == [2]
        assert [r[0] for r in b10[2]["e"]] == [2]
        # 脚注行 y=0.92 不得混入 seq=10 任一句的矩形
        assert all(r[2] < 9000 for b in b10 for r in b["e"])  # noqa: PLR2004

        # 2) _find_anchor_pos(from_end=True) 从尾部向前扫描（长区间超 240 字符仍可命中尾部）
        filler = "x" * 600
        stream = filler + "uniquetailtarget"
        hit = _find_anchor_pos(
            stream, "uniquetailtargeX", 0, len(stream), from_end=True
        )
        assert hit is not None
        assert hit[0] >= 595  # noqa: PLR2004

        # 3) 可信 /TLXC 标记且来源以 [[MATH]]/[[CITE]] 结尾时，不回缩丢弃尾公式与引用
        zh_stream = "早期研究还表明最优批大小主要取决于d而非n243243"
        nd_full = "早期研究还表明最优批大小主要取决于"
        raw_src = "早期研究还表明，最优批大小主要取决于 [[MATH_109]]，而非 [[MATH_110]] [[CITE_111]]。"
        lo, hi = _refine_chunk_span(
            zh_stream,
            nd_full,
            0,
            len(zh_stream),
            0,
            len(zh_stream),
            raw_src=raw_src,
            trusted_mark=True,
        )
        assert (lo, hi) == (0, len(zh_stream))

        # 4) caption 精修长度受限于上限，避免浮动表格炸穿半页
        long_stream = "table1cap" + ("z" * 1000)
        clo, chi = _refine_chunk_span(
            long_stream,
            "table1cap",
            0,
            len(long_stream),
            0,
            len(long_stream),
            kind="caption",
            raw_src="Table 1 cap",
        )
        assert chi - clo <= 120  # noqa: PLR2004

    def test_pillar3_bracket_and_cite_snapping_interior_and_last(self) -> None:
        # 两个句子：中间句末尾含 [24, 32, 43]（不应截断为 [24），末句含 [6]。
        en_line = "First fact [24, 32, 43]. Second claim [6]."
        stream, geom = _fake_geom([(1, 0.30, 0.32, en_line)])
        rects = _tile_chunk_beads(
            "First fact [[CITE_1]]. Second claim [[CITE_2]].",
            [(0, 22), (23, 47)],
            stream,
            geom,
            0,
            len(stream),
            [],
        )
        assert len(rects) == 2  # noqa: PLR2004
        # 第一句应完整包含 `[24, 32, 43].`（x1 覆盖 '.'）
        dot1_idx = en_line.index("].") + 1
        assert rects[0][0][3] >= round(geom.lines[0].chars[dot1_idx].x1 * 10000) - 2
        # 末句应完整包含 `[6].`（x1 覆盖最后 '.'）
        dot2_idx = len(en_line) - 1
        assert rects[1][0][3] >= round(geom.lines[0].chars[dot2_idx].x1 * 10000) - 2

    def test_pillar3_gap_aware_tiling_splits_around_unholed_gap(self) -> None:
        pre = "Alphastartprefixsentencehere"
        gap = "z" * 240
        suf = "Omegaendsuffixsentencehere"
        stream, geom = _fake_geom(
            [
                (1, 0.10, 0.12, pre),
                (1, 0.40, 0.42, gap),
                (1, 0.70, 0.72, suf),
            ]
        )
        rects = _tile_chunk_beads(
            f"{pre} {suf}.",
            [(0, len(pre) + len(suf) + 2)],
            stream,
            geom,
            0,
            len(stream),
            [],
        )
        # 应该切开中间 0.40 处的杂区，而不是将其一并涂亮
        assert len(rects[0]) == 2  # noqa: PLR2004
        ys = [r[2] for r in rects[0]]
        assert all(y < 3000 or y > 6000 for y in ys)  # noqa: PLR2004

    def test_pillar4_spaced_vs_tight_cite_and_paren_cite(self) -> None:
        # 紧贴 .[[CITE_1]] 附着前句
        assert _en_texts("We show this.[[CITE_1]] Next sentence.") == [
            "We show this.[[CITE_1]]",
            "Next sentence.",
        ]
        # 空白分隔 . [[CITE_100]] 切为新句句首
        assert _en_texts("Starting later helps. [[CITE_48]] showed this.") == [
            "Starting later helps.",
            "[[CITE_48]] showed this.",
        ]
        # 闭合括号内 (see e.g. [[CITE_20]]). 不切句
        assert _en_texts("Results hold (see e.g. [[CITE_20]]).") == [
            "Results hold (see e.g. [[CITE_20]])."
        ]
        # 空白分隔后紧跟闭合括号不切句
        assert _en_texts("Foo. [[CITE_20]]).") == ["Foo. [[CITE_20]])."]


def _extract_rect_text(geom: CharStreamGeom, rects: list[list[int]]) -> str:
    """按字形中心提取合成矩形内原始字符（用于 Wave 1 边界回归断言）。"""
    out: list[str] = []
    for p, x0, y0, x1, y1 in rects:
        rx0, ry0, rx1, ry1 = x0 / 10000, y0 / 10000, x1 / 10000, y1 / 10000
        for lg in geom.lines:
            if lg.page != p or lg.prose_y1 < ry0 - 0.002 or lg.prose_y0 > ry1 + 0.002:
                continue
            out.extend(
                ch.c
                for ch in lg.chars
                if rx0 <= (ch.x0 + ch.x1) * 0.5 <= rx1
                and ry0 <= (ch.y0 + ch.y1) * 0.5 <= ry1
            )
    return "".join(out)


class TestWave1Regressions:
    def test_trailing_inline_math_and_cite_lead_boundary(self) -> None:
        # EN: `dataset size D.` 不得截成 `datasetsizi` + `e D`
        en_line = "Methods model size N and dataset size D. [20] related law."
        en_stream, en_geom = _fake_geom([(1, 0.20, 0.22, en_line)])
        en_src = "Methods model size [[MATH_1]] and dataset size [[MATH_2]]. [[CITE_3]] related law."
        s1_end = en_src.index(" [[CITE_3]]")
        en_rects = _tile_chunk_beads(
            en_src,
            [(0, s1_end), (s1_end + 1, len(en_src))],
            en_stream,
            en_geom,
            0,
            len(en_stream),
            [],
        )
        t0 = _extract_rect_text(en_geom, en_rects[0]).strip()
        assert t0.endswith("dataset size D.")

        # ZH: 尾句 `的函数。` 不得漏入下句
        zh_line = "方法将参数表示为模型规模N与数据集规模D的函数。[20]首次联系。"
        zh_stream, zh_geom = _fake_geom([(1, 0.20, 0.22, zh_line)])
        zh_src = "方法将参数表示为模型规模 [[MATH_1]] 与数据集规模 [[MATH_2]] 的函数。[[CITE_3]] 首次联系。"
        z1_end = zh_src.index("[[CITE_3]]")
        zh_rects = _tile_chunk_beads(
            zh_src,
            [(0, z1_end), (z1_end, len(zh_src))],
            zh_stream,
            zh_geom,
            0,
            len(zh_stream),
            [],
        )
        zt0 = _extract_rect_text(zh_geom, zh_rects[0]).strip()
        assert zt0.endswith("的函数。")

    def test_trailing_decimal_math_and_percent_punct(self) -> None:
        # 小数点 `0.989` 不得提前切断，必须推进到 `Qwen3-8B.`
        en_line = (
            "Score is 0.992 on Qwen3-4B, and 0.989 on Qwen3-8B. The intercept is b."
        )
        en_stream, en_geom = _fake_geom([(1, 0.20, 0.22, en_line)])
        en_src = "Score is [[MATH_1]] on Qwen3-4B, and [[MATH_2]] on Qwen3-8B. The intercept is [[MATH_3]]."
        s1_end = en_src.index(" The intercept")
        en_rects = _tile_chunk_beads(
            en_src,
            [(0, s1_end), (s1_end + 1, len(en_src))],
            en_stream,
            en_geom,
            0,
            len(en_stream),
            [],
        )
        assert (
            _extract_rect_text(en_geom, en_rects[0])
            .strip()
            .endswith("0.989 on Qwen3-8B.")
        )

        # 百分号 `%` + 句号 `。` 完整吸收
        zh_line = "固定开始日期只能达到27–47%。下一句开始。"
        zh_stream, zh_geom = _fake_geom([(1, 0.20, 0.22, zh_line)])
        zh_src = r"固定开始日期只能达到 27--47\%。下一句开始。"
        z1_end = zh_src.index("下一句")
        zh_rects = _tile_chunk_beads(
            zh_src,
            [(0, z1_end), (z1_end, len(zh_src))],
            zh_stream,
            zh_geom,
            0,
            len(zh_stream),
            [],
        )
        assert _extract_rect_text(zh_geom, zh_rects[0]).strip().endswith("47%。")

    def test_overshoot_trim_with_ref_and_math_lead_prefix(self) -> None:
        # 模拟 `cuts[1]` 过冲吞入 `由于Δ` / `InTable`
        zh_line = "并在留出基准上测试。由于Δρ严格在训练前测量。"
        zh_stream, zh_geom = _fake_geom([(1, 0.20, 0.22, zh_line)])
        cuts_z = [0, zh_stream.index("严"), len(zh_stream)]
        _snap_cuts_to_geom(
            ["并在留出基准上测试。", "由于 [[MATH_1]] 严格在训练前测量。"],
            ["并在留出基准上测试", "由于严格在训练前测量"],
            cuts_z,
            zh_stream,
            zh_geom,
            [],
        )
        assert zh_stream[cuts_z[1] :].startswith("由于")

        en_line = "Move target past π+. In Table 1, we map objectives."
        en_stream, en_geom = _fake_geom([(1, 0.20, 0.22, en_line)])
        cuts_e = [0, en_stream.index("wemap"), len(en_stream)]
        _snap_cuts_to_geom(
            ["Move target past [[MATH_1]].", "In [[REF_1]], we map objectives."],
            ["movetargetpast", "inwemapobjectives"],
            cuts_e,
            en_stream,
            en_geom,
            [],
        )
        assert en_stream[cuts_e[1] :].startswith("intable1")

    def test_non_alnum_trailing_math_symbol_and_closer(self) -> None:
        line = "Differ only in context (c versus ∅). Both have zero log-ratio."
        stream, geom = _fake_geom([(1, 0.20, 0.22, line)])
        src = "Differ only in context ([[MATH_1]] versus [[MATH_2]]). Both have zero log-ratio."
        s1_end = src.index(" Both")
        rects = _tile_chunk_beads(
            src,
            [(0, s1_end), (s1_end + 1, len(src))],
            stream,
            geom,
            0,
            len(stream),
            [],
        )
        assert _extract_rect_text(geom, rects[0]).strip().endswith("versus ∅).")

    def test_exact_ivs_under_and_over_guards(self) -> None:
        # 1) 欠覆盖：模拟邻块抢占尾段，exact_ivs 仅余前半 → 扩窗找回完整尾段
        head = "大睡眠理论是一个流行观点进步如此之快以至于人们应该停止努力工作去睡觉等待下一个来"
        tail = "完成工作我们将这一观点转化为一个模型并在公开数据上对其进行检验并得出明确结论"
        stream = head + tail
        chunks = {1: {"seq": 1, "kind": "abstract", "zh": head + tail}}
        refined, _holes = _refine_and_holes(
            "zh",
            chunks,
            {1: (0, len(head))},
            stream,
            exact_ivs={1: [(0, len(head))]},
        )
        assert refined[1] == (0, len(stream))

        # 2) 过覆盖：模拟跨页未闭合 /TLXC 吞入参考文献 → 收紧到真首尾，丢弃参考文献
        body = "本文给出理论解释通过几何耦合刻画因果链并提出新损失函数同时提升新任务与保持既有能力"
        fig = "图四训练损失与准确率分解曲线"
        refs = "参考文献" + ("条目一作者论文地址" * 40)
        over_stream = body + fig + refs
        over_chunks = {
            173: {"seq": 173, "kind": "para", "zh": body},
            174: {"seq": 174, "kind": "caption", "zh": fig},
        }
        over_ref, over_holes = _refine_and_holes(
            "zh",
            over_chunks,
            {
                173: (0, len(over_stream)),
                174: (len(body), len(body) + len(fig)),
            },
            over_stream,
            {174},
            exact_ivs={173: [(0, len(over_stream))]},
        )
        assert over_ref[173][1] == len(body)
        assert 173 not in over_holes  # noqa: PLR2004

    def test_gap_split_tightens_exact_sentence_inside_polluted_span(self) -> None:
        noise = "arxiv190908593abc" + "x" * 260
        sent = "本节总结了主要参数空间分析中使用的训练设置"
        stream = noise + sent + "后续杂项"
        assert _gap_split_bead_span(stream, sent, 0, len(stream)) == [
            (len(noise), len(noise) + len(sent))
        ]

    def test_gap_split_excises_interior_and_leading_float(self) -> None:
        # 1) 句中跨页浮动表格：首尾 24 字均跨表/含占位符，仍精准切成两段正文
        p1 = "在dma范式内它通"
        tbl = "表g3mixup监督微调结果" + "042405460366" * 30
        p2 = "过最大化训练混合中活跃特征所张成的凸包体积来缓解pcd维持较高的全局特征稀疏性以防止高阶几何相崩塌"
        stream = p1 + tbl + p2
        nd = p1 + p2
        segs = _gap_split_bead_span(stream, nd, 0, len(stream))
        assert segs == [(0, len(p1)), (len(p1) + len(tbl), len(stream))]

        # 2) 句前浮动算法块：仅保留真句区间
        alg = "algorithm1requiresymmetricsamples" + "x0eta1tp" * 35
        sent = "algorithms2and3passtptoalgorithm1andalgorithm3writestforitssimulationhorizon"
        stream2 = alg + sent
        segs2 = _gap_split_bead_span(stream2, sent, 0, len(stream2))
        assert segs2 == [(len(alg), len(stream2))]

    def test_fuzzy_anchor_does_not_backtrack_into_prev_citation(self) -> None:
        # 复现 `t_f9553fd07b39391d seq=23/25` 与 `t_a7c5dad90e2f3126 seq=86`
        prev_tail = "自适应方法最后aroraetal2022lietal2022damianetal2022lyuetal2022"
        body = "为不同训练情形下的eos提供了理论解释但目前仍缺乏统一理解"
        stream = prev_tail + body
        nd = "最后" + body
        hit = _find_anchor_pos(stream, nd, 0, len(stream))
        assert hit is not None
        assert stream[hit[0] :].startswith("最后aroraetal")

        prev2 = "正确输出集合影响因此theorem1来自section32"
        body2 = "表明未来一致性偏差会导致序列级同策略蒸馏分配高概率"
        stream2 = prev2 + body2
        nd2 = "因此来自" + body2
        hit2 = _find_anchor_pos(stream2, nd2, 0, len(stream2))
        assert hit2 is not None
        assert stream2[hit2[0] :].startswith("因此theorem1")

    def test_find_anchor_prefix_refines_end_with_suffix(self) -> None:
        # 句中剥除占位符时，prefix 命中后用 suffix 精修终点避免系统性偏短
        stream = (
            "thealgorithmalsorunswhenlambdamin0buttheguaranteebelowdoesnotcoverthatcase"
        )
        nd = "thealgorithmalsorunswhenbuttheguaranteebelowdoesnotcoverthatcase"
        hit = _find_anchor_pos(stream, nd, 0, len(stream))
        assert hit == (0, len(stream))

    def test_snap_cuts_trims_long_cite_lead_and_collapsed_cut(self) -> None:
        zh_line = (
            "这一现象扩展到了自适应方法。最后，Arora et al. (2022); Li et al. (2022); "
            "Lyu et al. (2022) 为不同训练情形提供了理论解释。"
        )
        zh_stream, zh_geom = _fake_geom([(1, 0.20, 0.22, zh_line)])
        cuts = [0, zh_stream.index("22为"), len(zh_stream)]
        _snap_cuts_to_geom(
            [
                "这一现象扩展到了自适应方法。",
                "最后，[[CITE_54]] 为不同训练情形提供了理论解释。",
            ],
            [
                "这一现象扩展到了自适应方法",
                "最后为不同训练情形提供了理论解释",
            ],
            cuts,
            zh_stream,
            zh_geom,
            [],
        )
        assert zh_stream[cuts[1] :].startswith("最后")

        # 塌缩切点（cuts[1] == cuts[2]）仍允许向左回缩至句末标点后
        cuts_c = [0, zh_stream.index("22为"), zh_stream.index("22为"), len(zh_stream)]
        _snap_cuts_to_geom(
            [
                "这一现象扩展到了自适应方法。",
                "最后，[[CITE_54]] 为不同训练情形提供了理论解释。",
                "额外尾句。",
            ],
            [
                "这一现象扩展到了自适应方法",
                "最后为不同训练情形提供了理论解释",
                "额外尾句",
            ],
            cuts_c,
            zh_stream,
            zh_geom,
            [],
        )
        assert zh_stream[cuts_c[1] :].startswith("最后")

    def test_snap_bead_bounds_extends_over_long_trailing_math_and_ref(self) -> None:
        # 复现 `t_a7c5dad90e2f3126 seq=112/118`: 尾随 `[[MATH_110]] ([[REF_111]]).` > 16 字符
        line = "Where the strict inequality follows from eta*l*(1/2) >= 8 (Equation 10). Next sentence."
        stream, geom = _fake_geom([(1, 0.20, 0.22, line)])
        src = "Where the strict inequality follows from [[MATH_110]] ([[REF_111]]). Next sentence."
        s1_end = src.index(" Next")
        rects = _tile_chunk_beads(
            src,
            [(0, s1_end), (s1_end + 1, len(src))],
            stream,
            geom,
            0,
            len(stream),
            [],
        )
        assert _extract_rect_text(geom, rects[0]).strip().endswith("(Equation 10).")

    def test_duplicate_template_captions_disambiguated_to_exact_unoccupied(
        self,
    ) -> None:
        c0 = "hyperparameterablationforadamwon130mon1xchinchilladata"
        c1 = "hyperparameterablationforadamwon130mon2xchinchilladata"
        c2 = "hyperparameterablationforadamwon130mon4xchinchilladata"
        gap = "zzztablebody" * 8
        stream = c0 + gap + c1 + gap + c2
        # 三条极相似模板标题：即使 prior 全部误指向 c0，也须各自精准命中无重叠真位
        hits = _match_side(
            [(10, c0), (11, c1), (12, c2)],
            stream,
            prior={10: 0, 11: 0, 12: 0},
            lo_known={9: 0, 20: len(stream)},
            float_seqs={10, 11, 12},
        )
        assert hits[10][0] == stream.index(c0)
        assert hits[11][0] == stream.index(c1)
        assert hits[12][0] == stream.index(c2)

    def test_find_anchor_pos_no_self_match_suffix_truncation(self) -> None:
        # 前缀与后缀完全相同且 len(nd) > 18：suf 搜索从 j2 + probe_len 开始，不自匹配截成 18 字
        pre_suf = "abcdefghij12345678"  # 18 chars
        nd = pre_suf + "middlebodytextX" + pre_suf
        stream = pre_suf + "middlebodytextY" + pre_suf
        hit = _find_anchor_pos(stream, nd, 0, len(stream), from_end=False)
        assert hit == (0, len(stream))

    def test_refine_and_holes_over_guard_applies_to_short_nd(self) -> None:
        # len(nd_full) < 8 的短标题若 /TLXC 吞入数千字符，仍须触发 over 收紧
        stream = "intro" + ("x" * 600) + "tail"
        refined, holes = _refine_and_holes(
            "en",
            {1: {"en": "Intro", "kind": "section_title"}},
            {1: (0, len(stream))},
            stream,
            trusted_seqs={1},
            exact_ivs={1: [(0, len(stream))]},
        )
        assert refined[1] == (0, len("intro"))
        assert holes == {}

    def test_match_pass_b_exact_dedup_does_not_overwrite_with_overlapping_hit(
        self,
    ) -> None:
        # 局部有非精确但非重叠命中，全局精确命中却与已占用 float 重叠 → 不得覆写为重叠命中
        prefix = "tabletemplatecaptionmetricsonbenchmarkdataset"
        dup = prefix + "alpha"
        # seq 10 占用 dup，seq 11 的局部区是仅差 1 字的非重叠近似匹配
        near = prefix + "alphe"
        stream = dup + ("z" * 400) + near
        # 先让 seq 10 命中 dup（通过 lo_known 将 seq 11 夹逼在 dup 之后）
        hits = _match_side(
            [(10, dup), (11, dup)],
            stream,
            prior={10: 0, 11: stream.index(near)},
            lo_known={9: 0, 10: len(dup), 20: len(stream)},
            float_seqs={10, 11},
        )
        assert hits[10][0] == 0
        assert hits[11][0] == stream.index(near)

    def test_assemble_exact_ivs_excludes_replay_and_earlier_toc(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stream, geom = _fake_geom(
            [
                (1, 0.05, 0.08, "runningheader"),
                (1, 0.30, 0.33, "tocentryheading"),
                (2, 0.05, 0.08, "runningheader"),
                (3, 0.05, 0.08, "runningheader"),
                (4, 0.25, 0.28, "realbodyheadingtext"),
            ]
        )
        bounds = [(0, 1, 0.05, 0.1, 0.5), (len(stream) - 19, 4, 0.25, 0.1, 0.5)]
        marks = {
            1: [
                {
                    "page": 1,
                    "fraction": 0.05,
                    "x": 0.1,
                    "chars": 13,
                    "text": "runningheader",
                    "stream_spans": [(0, 13)],
                },
                {
                    "page": 1,
                    "fraction": 0.30,
                    "x": 0.1,
                    "chars": 15,
                    "text": "tocentryheading",
                    "stream_spans": [(13, 28)],
                },
                {
                    "page": 2,
                    "fraction": 0.05,
                    "x": 0.1,
                    "chars": 13,
                    "text": "runningheader",
                    "stream_spans": [(28, 41)],
                },
                {
                    "page": 3,
                    "fraction": 0.05,
                    "x": 0.1,
                    "chars": 13,
                    "text": "runningheader",
                    "stream_spans": [(41, 54)],
                },
                {
                    "page": 4,
                    "fraction": 0.25,
                    "x": 0.1,
                    "chars": 19,
                    "text": "realbodyheadingtext",
                    "stream_spans": [(54, 73)],
                },
            ]
        }
        res = CharStream(stream, bounds, marks, geom)
        monkeypatch.setattr(assemble, "_char_stream", lambda _p, **_kw: res)
        chunks = [
            {
                "seq": 1,
                "kind": "section_title",
                "en": "real body heading text",
                "zh": "real body heading text",
            }
        ]
        fake_pdf = tmp_path / "doc.pdf"
        fake_pdf.write_bytes(b"%PDF")
        _pos, sentmap = assemble._compute_alignment(  # noqa: SLF001
            fake_pdf, fake_pdf, chunks, with_sentmap=True
        )
        assert sentmap is not None
        # 若 replay 或 p1 TOC 未剔除，exact_ivs 会被拉成 (0, 73) 并吞掉整段文档
        seq_beads = [b for b in sentmap["beads"] if b["s"] == 1]
        assert seq_beads
        assert all(r[0] == 4 for b in seq_beads for r in b["e"])  # noqa: PLR2004


def test_new_geometry_backend_invalidates_block_only_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF")
    cache = tmp_path / "seqpos.json"

    def read() -> assemble.BuildAlignResult | None:
        return assemble.align_for_build(
            pdf, pdf, tmp_path / "dual.json", cache, dual={"chunks": [{"seq": 0}]}
        )

    monkeypatch.setattr(assemble.importlib.util, "find_spec", lambda _: None)
    monkeypatch.setattr(
        assemble, "_compute_alignment", lambda *_a, **_kw: ({"0": []}, None)
    )
    first = read()
    assert first is not None
    assert first.sentmap_path is None
    monkeypatch.setattr(assemble.importlib.util, "find_spec", lambda _: object())
    monkeypatch.setattr(
        assemble, "_compute_alignment", lambda *_a, **_kw: ({"0": []}, {"beads": []})
    )
    second = read()
    assert second is not None
    assert second.sentmap_path == tmp_path / "sentmap.json"
