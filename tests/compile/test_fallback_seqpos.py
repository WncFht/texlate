"""Wave 4.2 回归套件：``fallback`` 双栏/LNDS/对称地标、负缓存、单遍日志、分类双参契约与 ``_needs_final_pass``。"""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING

from pypdf import PdfWriter

from texlate.compile.align import (
    align_for_build,
    sentmap_absent_in_fresh_cache,
)
from texlate.compile.align.fallback import interpolate_seqpos
from texlate.compile.engine.base import CompRes
from texlate.compile.fix.fixloop import _needs_final_pass
from texlate.compile.log.judge import judge_compile
from texlate.compile.log.taxonomy import (
    classify_head,
    classify_logfix_bucket,
    classify_parsed_log,
)
from texlate.compile.log.texlog import ParsedLog, WarningKind, parse_log_text

if TYPE_CHECKING:
    from pathlib import Path


def _pos_key(pos: dict[str, object]) -> tuple[int, float]:
    return (int(pos["page"]), float(pos["fraction"]))  # type: ignore[arg-type]


def _blank_pdf(path: Path, pages: int = 1) -> Path:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=612, height=792)
    with path.open("wb") as fh:
        w.write(fh)
    return path


def test_interpolate_seqpos_empty_and_zero_pages() -> None:
    assert interpolate_seqpos([], en_pages=3, zh_pages=3) == {}
    chunks = [{"seq": 0, "en": "Hello.", "zh": "你好。"}]
    assert interpolate_seqpos(chunks, en_pages=0, zh_pages=0) == {}


def test_interpolate_seqpos_monotonic_and_spread_without_anchors() -> None:
    chunks = [
        {"seq": i, "en": "x" * (10 + i * 5), "zh": "字" * (4 + i * 2)}
        for i in range(12)
    ]
    sp = interpolate_seqpos(chunks, en_pages=4, zh_pages=5)
    assert len(sp) == len(chunks)
    prev_o = (0, 0.0)
    prev_t = (0, 0.0)
    for i in range(len(chunks)):
        row = sp[str(i)]
        ko = _pos_key(row["o"])
        kt = _pos_key(row["t"])
        assert 1 <= ko[0] <= 4  # noqa: PLR2004
        assert 0.0 <= ko[1] < 1.0
        assert 1 <= kt[0] <= 5  # noqa: PLR2004
        assert 0.0 <= kt[1] < 1.0
        assert ko >= prev_o
        assert kt >= prev_t
        prev_o, prev_t = ko, kt
    # 末块必须推进到后期页，而非恒返 (1, 0.0)
    assert sp["11"]["o"]["page"] >= 3  # noqa: PLR2004
    assert sp["11"]["t"]["page"] >= 4  # noqa: PLR2004


def test_p0_twocolumn_and_float_anchors_never_overwritten() -> None:
    chunks = [{"seq": i, "en": "a" * 20, "zh": "中" * 10} for i in range(6)]
    partial_en = {
        0: {"page": 1, "fraction": 0.20, "x": 0.08},
        1: {"page": 1, "fraction": 0.88, "x": 0.08},  # 左栏底
        2: {"page": 1, "fraction": 0.12, "x": 0.52},  # 右栏顶（不得被压扁到 0.88）
        3: {"page": 3, "fraction": 0.10, "x": 0.08},  # 浮动体漂移至第 3 页
        4: {"page": 1, "fraction": 0.55, "x": 0.52},  # 正文仍在第 1 页右栏
        5: {"page": 2, "fraction": 0.25, "x": 0.08},
    }
    sp = interpolate_seqpos(chunks, en_pages=3, zh_pages=3, partial_en=partial_en)
    for seq, anc in partial_en.items():
        assert sp[str(seq)]["o"] == anc

    # 缺锚空洞紧邻倒序（左栏底 -> 右栏顶）时走 LNDS 骨架，不被尖峰推到第 3 页
    holed = {k: v for k, v in partial_en.items() if k != 2}  # noqa: PLR2004
    sp_hole = interpolate_seqpos(chunks, en_pages=3, zh_pages=3, partial_en=holed)
    assert sp_hole["4"]["o"] == partial_en[4]
    assert sp_hole["2"]["o"]["page"] == 1


def test_p1_symmetric_zh_landmarks_pagetop_and_nan_safety() -> None:
    chunks = [{"seq": i, "en": "e" * 20, "zh": "汉" * 10} for i in range(4)]
    # 仅 zh 有有效锚（en 仅含 NaN/越界脏锚）：不得阻断 zh -> en 对称地标投影
    sp = interpolate_seqpos(
        chunks,
        en_pages=3,
        zh_pages=3,
        partial_en={
            0: {"page": math.nan, "fraction": 0.1, "x": math.inf},
            1: {"page": 99, "fraction": 0.2},
            2: {"page": 1, "fraction": math.inf},
        },
        partial_zh={
            0: {"page": 1, "fraction": 0.0, "x": 0.1},
            1: {"page": 1, "fraction": 0.5, "x": 0.1},
            2: {"page": 2, "fraction": 0.4},
            3: {"page": 2, "fraction": 0.9},
        },
        landmark_pairs=[
            # 页顶 (1, 0.0) -> (1, 0.35) 必须保留
            {
                "original": {"page": 1, "fraction": 0.35},
                "translated": {"page": 1, "fraction": 0.0},
            },
            {
                "original": {"page": 2, "fraction": 0.2},
                "translated": {"page": 2, "fraction": 0.4},
            },
        ],
    )
    assert sp["0"]["o"]["page"] == 1
    assert sp["0"]["o"]["fraction"] == 0.35  # noqa: PLR2004
    assert _pos_key(sp["2"]["o"]) == (2, 0.2)

    # en_pages=0 但 en_anc 非空：用 eff_pages 完成 en -> zh 地标投影
    sp_eff = interpolate_seqpos(
        chunks[:2],
        en_pages=0,
        zh_pages=2,
        partial_en={0: {"page": 1, "fraction": 0.0}, 1: {"page": 2, "fraction": 0.0}},
        landmark_pairs=[
            {
                "original": {"page": 1, "fraction": 0.0},
                "translated": {"page": 1, "fraction": 0.4},
            },
            {
                "original": {"page": 2, "fraction": 0.0},
                "translated": {"page": 2, "fraction": 0.0},
            },
        ],
    )
    assert _pos_key(sp_eff["0"]["t"]) == (1, 0.4)
    assert _pos_key(sp_eff["1"]["t"]) == (2, 0.0)


def test_p1_sentmap_absent_negative_cache(tmp_path: Path) -> None:
    en_pdf = _blank_pdf(tmp_path / "en.pdf", pages=2)
    zh_pdf = _blank_pdf(tmp_path / "zh.pdf", pages=2)
    dual_path = tmp_path / "dual.json"
    cache_path = tmp_path / "seqpos.json"
    dual = {
        "version": 1,
        "documents": {"original": {"pages": 2}, "translated": {"pages": 2}},
        "chunks": [{"seq": 0, "en": "Hello world.", "zh": "你好世界。"}],
    }
    dual_path.write_text(json.dumps(dual), encoding="utf-8")
    stale_sm = tmp_path / "sentmap.json"
    stale_sm.write_text('{"v":1,"beads":[]}', encoding="utf-8")

    res = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert res is not None
    assert res.sentmap_path is None
    assert not stale_sm.exists()
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached.get("sentmap_absent") is True
    assert "sentmap_skipped" not in cached
    assert sentmap_absent_in_fresh_cache(en_pdf, zh_pdf, dual_path, cache_path) is True

    # 有 sentmap_absent 缺失或已有 sentmap_sha256 时必须返回 False
    cached.pop("sentmap_absent")
    cache_path.write_text(json.dumps(cached), encoding="utf-8")
    assert sentmap_absent_in_fresh_cache(en_pdf, zh_pdf, dual_path, cache_path) is False


def test_p1_texlog_misschar_fffd_wrap_nullfont_and_c0_sweep(tmp_path: Path) -> None:
    assert not hasattr(ParsedLog(), "raw_text")
    sweep = [
        f"Missing character: There is no (U+{cp:04X}) in font cmr10!"
        for cp in range(1, 27)
    ]
    log = "\n".join(
        [
            "This is LuaTeX",
            # 无前导字形 U+FFFD
            "Missing character: There is no (U+FFFD) in font cmr10!",
            # 79 列折行恰好落在 "in font " 之后（双空格归并后仍须归 nullfont）
            "Missing character: There is no Y (U+0059) in font ",
            "    nullfont!",
            # 折行 CJK 字符
            "Missing character: There is no 中",
            "    (U+4E2D) in font cmr10!",
            # 同行两条 Missing character，第二条截断
            "Missing character: There is no A (U+0041) in font cmr10! Missing character: There is no B",
            *sweep,
        ]
    )
    pl = parse_log_text(log)
    ws = pl.warnings
    assert WarningKind.FFFD_GLYPH in ws.kinds
    assert "fffd_glyph" in ws.engine_hits
    assert ws.by_class["fffd_glyph"] == 1
    assert ws.misschar_nullfont == 1
    assert ws.by_class["missing_glyph_nullfont"] == 1
    assert ws.cjk_missing == 1
    assert ws.by_class["missing_glyph_cjk"] == 1
    assert ws.misschar_sweep == 26  # noqa: PLR2004
    # gate_raw = fffd(1) + cjk(1) + A(1) + B_truncated(1) + sweep(26) = 30 -> net gate = 4
    assert ws.misschar_gate == 4  # noqa: PLR2004
    assert not any("nullfont" in r for r in ws.redlines)

    # baseline_missing_chars 豁免 missing_chars 时，fffd_glyph 仍不得误判 clean
    pdf = _blank_pdf(tmp_path / "m.pdf")
    res = CompRes(
        engine="hjfy-pdflatex",
        ok=True,
        pdf=pdf,
        pdf_bytes=pdf.stat().st_size,
        parsed_log=pl,
    )
    v = judge_compile(res, expect_cjk=False, baseline_missing_chars=100)
    assert "fffd_glyph" in v.warnings_hit
    assert v.status != "clean"


def test_p1_taxonomy_ctx_after_contract_and_bucket_priority() -> None:
    # 三种 pdfTeX 原语形态（ctx_after 不重复 head）均须归 pdftex_prim -> infra
    for ctx_after in (
        "<recently read> \\pdfoutput\nl.12 \\pdfoutput=1",
        "\\hyper@linkurl ...\\pdfstartlink\nl.5 \\href{a}{b}",
        "\\foo ->\\pdfminorversion\nl.5 \\foo",
    ):
        assert (
            classify_logfix_bucket("! Undefined control sequence.", ctx_after)
            == "infra"
        )
    assert (
        classify_logfix_bucket(
            "! TeX capacity exceeded, sorry [input stack size=5000].",
            "\\@nomath ->",
        )
        == "filelevel"
    )
    assert classify_logfix_bucket("Illegal pream-token (L)", "") == "infra"
    assert classify_head("Illegal pream-token (\\foo)", "") == ("pream_token", "foo")
    # pkg_version_skew 必须先于 please update your system 保留 payload
    cat, pay = classify_head(
        "main.tex:1: Package expl3 Error: LaTeX3 too old; please update your system.",
        "",
    )
    assert cat == "pkg_version_skew"
    assert pay == "main.tex"
    assert (
        classify_logfix_bucket(
            "! Package expl3 Error: version too old.", "please update"
        )
        == "infra"
    )
    # ctx_after 中 Enter file name / Please update your system 优先于 undefined_cs / already_def
    assert (
        classify_logfix_bucket(
            "! Undefined control sequence.", "Please update your system."
        )
        == "infra"
    )
    assert (
        classify_logfix_bucket(
            "! LaTeX Error: Command \\foo already defined.", "Enter file name:"
        )
        == "infra"
    )
    assert classify_logfix_bucket("Runaway argument?", "\\foo") == "filelevel"
    assert (
        classify_head("! Paragraph ended before \\foo was complete.", "")[0]  # type: ignore[index]
        == "runaway_arg"
    )
    assert classify_head("! Runaway definition?", "")[0] == "syntax"  # type: ignore[index]
    assert (
        classify_parsed_log(
            parse_log_text(
                "! Forbidden control sequence found while scanning use of \\x.\n"
            )
        )[0]
        == "runaway_arg"
    )


def test_p1_needs_final_pass_beyond_30_tail_lines() -> None:
    filler = [f"Font info line {i}" for i in range(40)]
    for hint in (
        "Package longtable Warning: Table widths have changed. Rerun LaTeX.",
        "LaTeX Warning: Rerun to get cross-references right.",
        "LaTeX Warning: Label(s) MAY HAVE CHANGED. RERUN.",
    ):
        pl = parse_log_text("\n".join([hint, *filler]))
        res = CompRes(engine="hjfy-pdflatex", ok=True, log_text="", parsed_log=pl)
        assert _needs_final_pass(1, res, pl) is True, hint
