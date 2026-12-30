"""``geomap v2`` 编译期 ``\\pdfsavepos`` 旁车、公式锚点与 ``sentmap.json`` ``v=2`` 测试。"""

from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from typing import TYPE_CHECKING

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from texlate.compile.align import (
    GEOMAP_VERSION,
    align_for_build,
    build_geomap_v2,
    pair_pos_rects,
    parse_pos_sidecar,
)
from texlate.compile.align.geomap import SP_PER_BP
from texlate.compile.project.layout import ANCHOR_PREAMBLE, GEOMAP_POS_FILE
from texlate.latex.api import parse_tex
from texlate.latex.reconstruct import (
    TLXM_CLOSE_RX,
    TLXM_INNER_RX,
    TLXM_OPEN_RX,
    collect_math_marks,
    inject_display_inner_mark,
    post_display_math_punct_fix,
    reconstruct,
    seq_mark_issues,
    strip_seq_marks,
)
from texlate.pipeline.tex.artifacts import zip_zh_sources

if TYPE_CHECKING:
    from pathlib import Path


def _bp_to_sp(bp: float) -> int:
    return round(bp * SP_PER_BP)


def _pos_line(  # noqa: PLR0913 -- 10-field sidecar helper
    kind: str,
    item_id: int,
    page: int,
    x_bp: float,
    y_bp: float,
    *,
    bl_bp: float = 12.0,
    hs_bp: float = 468.0,
    tw_bp: float = 468.0,
    lm_bp: float = 72.0,
    hmode: int = 1,
) -> str:
    return (
        f"{kind} {item_id} {page} {_bp_to_sp(x_bp)} {_bp_to_sp(y_bp)} "
        f"{_bp_to_sp(bl_bp)} {_bp_to_sp(hs_bp)} {_bp_to_sp(tw_bp)} {_bp_to_sp(lm_bp)} {hmode}"
    )


def _make_pdf(path: Path, text: str = "Hello world.") -> Path:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)  # noqa: SLF001
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 1 0 0 1 72 700 Tm ({text}) Tj ET".encode("latin1"))
    page[NameObject("/Contents")] = writer._add_object(stream)  # noqa: SLF001
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


class TestPosSidecarParsingAndRects:
    def test_parse_sidecar_strict_10_fields_skips_legacy_and_malformed(self) -> None:
        raw = (
            "\n"
            "BADLINE 1 1 0 0 1 1 1 1 1\n"
            "MB abc 1 0 0 1 1 1 1 1\n"
            "MB 1 0 100 200 1 1 1 1 1\n"
            "MB 1 1 1000 2000\n"
            "ME 1 1 3000 2000 786432 26214400 52099680 52099680\n"
            "MB 1 1 1000 2000 786432 26214400 26214400 4736286 2\n"
            "MB 1 1 1000 2000 786432 26214400 26214400 4736286 1\n"
            "DM 1 1 2000 1900 786432 26214400 26214400 4736286 1\n"
            "ME 1 1 3000 1800 786432 26214400 26214400 4736286 0\n"
            "SB 1001 2 5000 6000 786432 15000000 31000000 4736286 1\n"
            "SE 1001 2 9000 6000 786432 15000000 31000000 4736286 1\n"
        )
        samples = parse_pos_sidecar(raw)
        assert [(s.kind, s.item_id, s.page, s.hmode) for s in samples] == [
            ("MB", 1, 1, 1),
            ("DM", 1, 1, 1),
            ("ME", 1, 1, 0),
            ("SB", 1001, 2, 1),
            ("SE", 1001, 2, 1),
        ]
        assert samples[0].hsize_sp == 26214400  # noqa: PLR2004
        assert samples[0].textwidth_sp == 26214400  # noqa: PLR2004
        assert samples[0].leftmargin_sp == 4736286  # noqa: PLR2004

    def test_single_line_inline_math_and_sentence_rect(self) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        lines = [
            _pos_line("MB", 1, 1, 120, 692),
            _pos_line("ME", 1, 1, 180, 692),
            _pos_line("SB", 1001, 1, 72, 692),
            _pos_line("SE", 1001, 1, 260, 692),
        ]
        maths, sents = pair_pos_rects(
            parse_pos_sidecar("\n".join(lines)),
            page_dims={1: (pw_bp, ph_bp)},
        )
        assert len(maths[1]) == 1
        pg, x0, y0, x1, y1 = maths[1][0]
        assert pg == 1
        assert abs(x0 - round(120 / pw_bp * 10000)) <= 1
        assert abs(x1 - round(180 / pw_bp * 10000)) <= 1
        base_y = round(100 / ph_bp * 10000)
        assert y0 < base_y < y1
        assert (y1 - y0) < 250  # noqa: PLR2004
        assert len(sents[1001]) == 1
        assert sents[1001][0][1] < x0 < x1 < sents[1001][0][3]

    def test_single_col_narrow_textwidth_not_misclassified_as_two_col(self) -> None:
        # 420/612 ≈ 0.686 < old 0.75 heuristic, yet hsize == textwidth → full width
        pw_bp, ph_bp = 612.0, 792.0
        lines = [
            _pos_line("MB", 86, 1, 96, 600, hs_bp=420, tw_bp=420, lm_bp=96, hmode=1),
            _pos_line("DM", 86, 1, 250, 570, hs_bp=420, tw_bp=420, lm_bp=96, hmode=1),
            _pos_line("ME", 86, 1, 96, 540, hs_bp=420, tw_bp=420, lm_bp=96, hmode=0),
        ]
        maths, _sents = pair_pos_rects(
            parse_pos_sidecar("\n".join(lines)),
            page_dims={1: (pw_bp, ph_bp)},
            display_ids=frozenset({86}),
            single_display_ids=frozenset({86}),
        )
        assert len(maths[86]) == 1
        _pg, x0, _y0, x1, _y1 = maths[86][0]
        assert abs(x0 - round(96 / pw_bp * 10000)) <= 1
        assert abs(x1 - round(516 / pw_bp * 10000)) <= 1
        assert x1 > 8000  # noqa: PLR2004

    def test_multiline_two_column_mixed_abstract_and_intermediate_page(self) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        # tw=504, lm=54, col=240 (240 <= 0.6*504=302.4); abstract has hs=504
        lines = [
            _pos_line("MB", 5, 1, 54, 720, hs_bp=504, tw_bp=504, lm_bp=54, hmode=0),
            _pos_line("ME", 5, 1, 54, 680, hs_bp=504, tw_bp=504, lm_bp=54, hmode=0),
            _pos_line("SB", 1, 1, 54, 640, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SE", 1, 1, 280, 616, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SB", 2, 1, 120, 120, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SE", 2, 1, 410, 620, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SB", 3, 1, 318, 72, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SE", 3, 1, 500, 72, hs_bp=240, tw_bp=504, lm_bp=54),
            # Intermediate two-col page 2 and end on page 3
            _pos_line("SB", 4, 1, 400, 120, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SB", 99, 2, 54, 700, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SE", 99, 2, 480, 80, hs_bp=240, tw_bp=504, lm_bp=54),
            _pos_line("SE", 4, 3, 200, 650, hs_bp=240, tw_bp=504, lm_bp=54),
        ]
        maths, sents = pair_pos_rects(
            parse_pos_sidecar("\n".join(lines)),
            page_dims={1: (pw_bp, ph_bp), 2: (pw_bp, ph_bp), 3: (pw_bp, ph_bp)},
            display_ids=frozenset({5}),
        )
        # \twocolumn[abstract] equation spans full textwidth
        assert maths[5][0][1] < 1000  # noqa: PLR2004
        assert maths[5][0][3] > 9000  # noqa: PLR2004
        # Same-column multi-line sentence splits into 3 bands
        assert len(sents[1]) == 3  # noqa: PLR2004
        # Cross-column wrap emits left-col tail then right-col head
        assert sents[2][0][3] <= 5000  # noqa: PLR2004
        assert sents[2][-1][1] >= 5000  # noqa: PLR2004
        # Intermediate page 2 splits into two columns instead of smearing across gutter
        p2_rects = [r for r in sents[4] if r[0] == 2]  # noqa: PLR2004
        assert len(p2_rects) == 2  # noqa: PLR2004
        assert p2_rects[0][3] < p2_rects[1][1]

    def test_twoside_margins_and_lm_calibration(self) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        # Odd page lm=54, even page lm=108; page 3 has bogus lm=240 but text at x=60
        lines = [
            _pos_line("MB", 1, 1, 54, 600, hs_bp=450, tw_bp=450, lm_bp=54, hmode=0),
            _pos_line("ME", 1, 1, 54, 560, hs_bp=450, tw_bp=450, lm_bp=54, hmode=0),
            _pos_line("MB", 2, 2, 108, 600, hs_bp=450, tw_bp=450, lm_bp=108, hmode=0),
            _pos_line("ME", 2, 2, 108, 560, hs_bp=450, tw_bp=450, lm_bp=108, hmode=0),
            _pos_line("MB", 3, 3, 60, 600, hs_bp=450, tw_bp=450, lm_bp=240, hmode=0),
            _pos_line("ME", 3, 3, 60, 560, hs_bp=450, tw_bp=450, lm_bp=240, hmode=0),
        ]
        maths, _sents = pair_pos_rects(
            parse_pos_sidecar("\n".join(lines)),
            page_dims={1: (pw_bp, ph_bp), 2: (pw_bp, ph_bp), 3: (pw_bp, ph_bp)},
            display_ids=frozenset({1, 2, 3}),
        )
        assert abs(maths[1][0][1] - round(54 / pw_bp * 10000)) <= 1
        assert abs(maths[2][0][1] - round(108 / pw_bp * 10000)) <= 1
        assert abs(maths[3][0][1] - round(60 / pw_bp * 10000)) <= 1

    def test_display_math_inner_anchor_clamping_and_stubs(self) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        lines = [
            # id=10: MB stuck on page 1 bottom, DM & ME on page 2 → clamped to page 2 only
            _pos_line("MB", 10, 1, 72, 90, hmode=1),
            _pos_line("DM", 10, 2, 250, 680, hmode=1),
            _pos_line("ME", 10, 2, 72, 650, hmode=0),
            # id=11: single equation with ME spilled to page 2 → clamped to page 1 only
            _pos_line("MB", 11, 1, 72, 180, hmode=1),
            _pos_line("DM", 11, 1, 250, 150, hmode=1),
            _pos_line("ME", 11, 2, 72, 700, hmode=1),
            # id=12: multi-line align genuinely spanning page 1 and page 2
            _pos_line("MB", 12, 1, 72, 260, hmode=1),
            _pos_line("DM", 12, 1, 200, 230, hmode=1),
            _pos_line("ME", 12, 2, 72, 620, hmode=0),
            # id=13: no DM, cross-page with tiny bottom/top stubs dropped
            _pos_line("SB", 99, 1, 72, 700),
            _pos_line("SE", 99, 1, 72, 80),
            _pos_line("SB", 98, 2, 72, 710),
            _pos_line("SE", 98, 2, 72, 200),
            _pos_line("MB", 13, 1, 72, 80, hmode=0),
            _pos_line("ME", 13, 2, 72, 710, hmode=0),
        ]
        maths, _sents = pair_pos_rects(
            parse_pos_sidecar("\n".join(lines)),
            page_dims={1: (pw_bp, ph_bp), 2: (pw_bp, ph_bp)},
            display_ids=frozenset({10, 11, 12, 13}),
            single_display_ids=frozenset({10, 11}),
        )
        assert [r[0] for r in maths[10]] == [2]
        assert [r[0] for r in maths[11]] == [1]
        assert [r[0] for r in maths[12]] == [1, 2]
        dropped_mid = 13
        assert dropped_mid not in maths or all(
            r[3] > r[1] and r[4] > r[2] for r in maths[dropped_mid]
        )


class TestMathMarkInjection:
    def test_inject_display_inner_mark_supported_and_unsafe(self) -> None:
        assert inject_display_inner_mark(r"\[E=mc^2\]", 7) == r"\[\TlxDM{7}E=mc^2\]"
        assert inject_display_inner_mark(r"$$E=mc^2$$", 8) == r"$$\TlxDM{8}E=mc^2$$"
        assert (
            inject_display_inner_mark(r"$$\halign{#\cr a\cr}$$", 8)
            == r"$$\halign{#\cr a\cr}$$"
        )
        assert (
            inject_display_inner_mark(
                "\\begin{equation}\\label{eq:a} % hi\n x=1\\end{equation}", 9
            )
            == "\\begin{equation}\\label{eq:a} % hi\n \\TlxDM{9}x=1\\end{equation}"
        )
        assert (
            inject_display_inner_mark(r"\begin{displaymath}x=1\end{displaymath}", 1)
            == r"\begin{displaymath}\TlxDM{1}x=1\end{displaymath}"
        )
        assert (
            inject_display_inner_mark(r"\begin{alignat*}{2}a&=b\end{alignat*}", 2)
            == r"\begin{alignat*}{2}\TlxDM{2}a&=b\end{alignat*}"
        )
        assert (
            inject_display_inner_mark(r"\begin{gather}[t]a=b\end{gather}", 3)
            == r"\begin{gather}[t]\TlxDM{3}a=b\end{gather}"
        )
        for env in ("align", "flalign*", "multline", "eqnarray*"):
            out = inject_display_inner_mark(f"\\begin{{{env}}}a=b\\end{{{env}}}", 4)
            assert "\\TlxDM{4}a=b" in out
        for unsafe in (
            r"\begin{align}&a=b\end{align}",
            r"\begin{align}\\a=b\end{align}",
            r"\begin{align}\cr a=b\end{align}",
            r"\begin{align}\noalign{\vspace{1pt}}a=b\end{align}",
            r"\begin{align}\omit a=b\end{align}",
            r"\begin{align}\multicolumn{2}{c}{a}\end{align}",
            r"\begin{align}\hline a=b\end{align}",
            r"\begin{align}\intertext{t}a=b\end{align}",
            r"\begin{align}\shortintertext{t}a=b\end{align}",
            r"\begin{equation}\label{empty}\end{equation}",
        ):
            assert inject_display_inner_mark(unsafe, 5) == unsafe

    def test_deterministic_shared_mids_expanded_tex_and_tlxde(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\newcommand{\\foo}{$p$}\n"
            "\\begin{document}\n"
            "\\section{Heading with $k=1$}\n\n"
            "First paragraph with $a+b$ and \\(c+d\\) appears here.\n\n"
            "\\begin{equation}\nE=mc^2\n\\end{equation}\n\n"
            "Next paragraph continues.\n\n"
            "Consider\n\\[\nx=1\n\\]\nwhere $x$ is positive.\n\n"
            "\\begin{figure}\n\\caption{Cap with $\\alpha$.}\n\\end{figure}\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        entries, mid_map, next_id = collect_math_marks(res, mark_seq0=0, start_id=1)
        assert next_id == len(entries) + 1
        assert all("$p$" not in m.tex for m in entries)
        assert all("[[" not in m.tex and "\\Tlx" not in m.tex for m in entries)

        para = next(c for c in res.chunks if "First" in c.content)
        phs = [p for p in para.placeholders if "MATH" in p]
        assert len(phs) == 2  # noqa: PLR2004
        m1, m2 = mid_map[(para.id, phs[0])], mid_map[(para.id, phs[1])]
        assert m1 < m2

        en_out = reconstruct(res, None, mark_seq0=0, math_id_start=1)
        zh_text = f"先 {phs[1]} 后 {phs[0]}。"
        zh_out = reconstruct(res, {para.id: zh_text}, mark_seq0=0, math_id_start=1)
        assert f"\\TlxMB{{{m1}}}$a+b$\\TlxME{{{m1}}}" in en_out
        assert f"\\TlxMB{{{m2}}}\\(c+d\\)\\TlxME{{{m2}}}" in en_out
        assert f"\\TlxMB{{{m2}}}\\(c+d\\)\\TlxME{{{m2}}}" in zh_out
        assert f"\\TlxMB{{{m1}}}$a+b$\\TlxME{{{m1}}}" in zh_out

        # Standalone equation before blank line uses \TlxDE and carries \TlxDM + expanded tex
        eq_mark = next(m for m in entries if "E=mc^2" in m.tex)
        assert eq_mark.seq == -1
        assert eq_mark.display == 1
        assert len(eq_mark.as_row()) == 5  # noqa: PLR2004
        assert f"\\TlxMB{{{eq_mark.mid}}}\\begin{{equation}}" in en_out
        assert f"\\TlxDM{{{eq_mark.mid}}}E=mc^2" in en_out
        assert f"\\end{{equation}}\\TlxDE{{{eq_mark.mid}}}" in en_out

        # Display math followed by "where $x$ is positive." stays \TlxME
        cont_mark = next(m for m in entries if "x=1" in m.tex)
        assert f"\\TlxDM{{{cont_mark.mid}}}x=1" in en_out
        assert f"\\]\\TlxME{{{cont_mark.mid}}}" in en_out

        # post_display_math_punct_fix crosses \TlxDE{mid}
        assert (
            post_display_math_punct_fix(
                r"\TlxMB{3}\[\TlxDM{3}x=1\]\TlxDE{3}，\n\n下一段"
            )
            == r"\TlxMB{3}\[\TlxDM{3}x=1,\]\TlxDE{3}\n\n下一段"
        )

        # Moving contexts skipped; regexes & strip cover DE/DM
        assert len(TLXM_OPEN_RX.findall(en_out)) == len(TLXM_CLOSE_RX.findall(en_out))
        assert len(TLXM_INNER_RX.findall(en_out)) >= 2  # noqa: PLR2004
        assert "\\section{Heading with $k=1$}" in en_out
        stripped = strip_seq_marks(en_out)
        assert "\\TlxMB{" not in stripped
        assert "\\TlxDE{" not in stripped
        assert "\\TlxDM{" not in stripped
        assert seq_mark_issues(en_out) == []
        assert seq_mark_issues(zh_out) == []
        assert any(x.startswith("tlxm_b=") for x in seq_mark_issues(r"\TlxMB{1}$x$"))
        assert any(
            x.startswith("dup_tlxdm=") for x in seq_mark_issues(r"\TlxDM{1}\TlxDM{1}")
        )

    def test_anchor_preamble_contracts_and_zip_excludes_pos(
        self, tmp_path: Path
    ) -> None:
        assert r"\protected\def\TlxMB#1{%" in ANCHOR_PREAMBLE
        assert r"\protected\def\TlxME#1{%" in ANCHOR_PREAMBLE
        assert r"\protected\def\TlxDE#1{%" in ANCHOR_PREAMBLE
        assert r"\protected\def\TlxDM#1{%" in ANCHOR_PREAMBLE
        assert (
            r"\let\TlxMB\@gobble\let\TlxME\@gobble\let\TlxDE\@gobble\let\TlxDM\@gobble"
            in ANCHOR_PREAMBLE
        )
        zh_dir = tmp_path / "zh"
        zh_dir.mkdir()
        (zh_dir / "main.tex").write_text("ok", encoding="utf-8")
        (zh_dir / GEOMAP_POS_FILE).write_text(
            _pos_line("MB", 1, 1, 0, 0) + "\n", encoding="utf-8"
        )
        (zh_dir / "en.pos").write_text(
            _pos_line("MB", 1, 1, 0, 0) + "\n", encoding="utf-8"
        )
        zpath = zip_zh_sources(zh_dir, tmp_path / "zh-src.zip")
        with zipfile.ZipFile(zpath) as zf:
            names = set(zf.namelist())
        assert "main.tex" in names
        assert GEOMAP_POS_FILE not in names
        assert "en.pos" not in names


class TestGeomapV2Assembly:
    def test_build_geomap_v2_schema_and_align_for_build(self, tmp_path: Path) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        en_pos_txt = "\n".join(
            [
                _pos_line("SB", 1, 1, 72, 700),
                _pos_line("SE", 1, 1, 260, 700),
                _pos_line("MB", 1, 1, 120, 700),
                _pos_line("ME", 1, 1, 160, 700),
            ]
        )
        zh_pos_txt = "\n".join(
            [
                _pos_line("SB", 1, 1, 72, 690),
                _pos_line("SE", 1, 1, 240, 690),
                _pos_line("MB", 1, 1, 110, 690),
                _pos_line("ME", 1, 1, 150, 690),
            ]
        )
        gm = build_geomap_v2(
            en_samples=parse_pos_sidecar(en_pos_txt),
            zh_samples=parse_pos_sidecar(zh_pos_txt),
            en_page_dims={1: (pw_bp, ph_bp)},
            zh_page_dims={1: (pw_bp, ph_bp)},
            en_sha="en123",
            zh_sha="zh456",
            dual_sha="dual789",
            math_entries=[(1, 0, "[[MATH_1]]", 0, "$x+1$")],
            sent_groups_by_seq={0: [[0, 18, 0, 10]]},
        )
        assert gm["v"] == GEOMAP_VERSION
        assert gm["pdf_sha"] == {"en": "en123", "zh": "zh456"}
        assert gm["dual_sha"] == "dual789"
        assert gm["sents"][0]["s"] == 0
        assert gm["sents"][0]["eo"] == [0, 18]
        assert gm["sents"][0]["zo"] == [0, 10]
        assert gm["maths"][0]["id"] == 1
        assert gm["maths"][0]["s"] == 0
        assert gm["maths"][0]["tok"] == "[[MATH_1]]"
        assert gm["maths"][0]["d"] == 0
        assert gm["maths"][0]["t"] == "$x+1$"
        assert len(gm["maths"][0]["e"]) == 1
        assert len(gm["maths"][0]["z"]) == 1

        en_pdf = _make_pdf(tmp_path / "en.pdf", "Alpha x beta.")
        zh_pdf = _make_pdf(tmp_path / "zh.pdf", "Alpha x beta zh.")
        (tmp_path / "en.pos").write_text(en_pos_txt, encoding="utf-8")
        (tmp_path / "zh.pos").write_text(zh_pos_txt, encoding="utf-8")
        dual_path = tmp_path / "dual.json"
        dual_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "documents": {},
                    "chunks": [
                        {
                            "seq": 0,
                            "kind": "para",
                            "en": "Alpha [[MATH_1]] beta.",
                            "zh": "甲 [[MATH_1]] 乙。",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        cache_path = tmp_path / "seqpos.json"
        res1 = align_for_build(
            en_pdf,
            zh_pdf,
            dual_path,
            cache_path,
            math_entries=[(1, 0, "[[MATH_1]]", 0, "$x+1$")],
            sent_groups_by_seq={0: [[0, 22, 0, 13]]},
        )
        assert res1 is not None
        assert res1.sentmap_path is not None
        sm1 = json.loads(res1.sentmap_path.read_text(encoding="utf-8"))
        assert sm1["v"] == 2  # noqa: PLR2004
        assert sm1["maths"][0]["tok"] == "[[MATH_1]]"
        assert sm1["maths"][0]["t"] == "$x+1$"
        assert sm1["sents"][0]["eo"] == [0, 22]

        # Deleting sentmap.json triggers faithful v=2 rebuild via 5-tuple geomap.meta.json
        res1.sentmap_path.unlink()
        res2 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path)
        assert res2 is not None
        assert res2.sentmap_path is not None
        sm2 = json.loads(res2.sentmap_path.read_text(encoding="utf-8"))
        assert sm2 == sm1

    @pytest.mark.parametrize("engine", ["pdflatex", "xelatex"])
    def test_real_tex_anchor_preamble_writes_10_field_pos_sidecar(
        self, tmp_path: Path, engine: str
    ) -> None:
        if shutil.which(engine) is None:
            pytest.skip(f"{engine} not installed")
        src = (
            "\\documentclass[a4paper]{article}\n"
            "\\usepackage{amsmath}\n"
            + ANCHOR_PREAMBLE
            + "\\begin{document}\n"
            + "\\TlxSB{1}Hello \\TlxMB{1}$a+b$\\TlxME{1} world.\\TlxSE{}\n\n"
            + "\\TlxMB{2}\\[\n\\TlxDM{2}E = mc^2\n\\]\\TlxDE{2}\n\n"
            + "\\TlxMB{3}\\begin{align}\n\\TlxDM{3}a &= b \\\\ c &= d\n\\end{align}\\TlxDE{3}\n"
            + "\\end{document}\n"
        )
        tex_path = tmp_path / "main.tex"
        tex_path.write_text(src, encoding="utf-8")
        proc = subprocess.run(  # noqa: S603 -- 固定本地 TeX 引擎名与临时目录 main.tex
            [engine, "-interaction=nonstopmode", "main.tex"],
            cwd=tmp_path,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout[-800:]
        pos_path = tmp_path / GEOMAP_POS_FILE
        assert pos_path.is_file()
        raw_lines = [
            ln for ln in pos_path.read_text(encoding="utf-8").splitlines() if ln.strip()
        ]
        assert all(len(ln.split()) == 10 for ln in raw_lines), raw_lines  # noqa: PLR2004
        samples = parse_pos_sidecar(pos_path)
        kinds = {(s.kind, s.item_id) for s in samples}
        for expected in (
            ("SB", 1),
            ("SE", 1),
            ("MB", 1),
            ("ME", 1),
            ("MB", 2),
            ("DM", 2),
            ("ME", 2),
            ("MB", 3),
            ("DM", 3),
            ("ME", 3),
        ):
            assert expected in kinds
        # \TlxDE closes hmode before emitting ME (hmode == 0)
        me2 = next(s for s in samples if s.kind == "ME" and s.item_id == 2)  # noqa: PLR2004
        assert me2.hmode == 0
        # \TlxDM inside align emits exactly once (measuring pass suppressed)
        assert sum(1 for s in samples if s.kind == "DM" and s.item_id == 3) == 1  # noqa: PLR2004


class TestPhase3DecoupledEnPosAndPriorityGate:
    """``en.pos`` 译前按句原子标、Python 侧 ``sent_groups`` 矩形并集等价与 ``.pos`` 优先门控。"""

    def test_en_atomic_tlxs_zero_translation_dep_and_rect_union_equivalence(
        self,
    ) -> None:
        import inspect  # noqa: PLC0415

        from texlate.compile.align import merge_sent_rects  # noqa: PLC0415
        from texlate.latex.reconstruct import (  # noqa: PLC0415
            MAX_TLXS_GROUPS,
            compute_en_atomic_groups,
        )
        from texlate.pipeline.tex.artifacts import compile_en_pdf  # noqa: PLC0415

        # compile_en_pdf 签名彻底去除 translations 与 sent_groups
        params = inspect.signature(compile_en_pdf).parameters
        assert "translations" not in params
        assert "sent_groups" not in params

        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First sentence here. Second sentence follows. Third sentence ends.\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        en_out = reconstruct(
            res, None, mark_seq0=0, math_id_start=1, en_atomic_tlxs=True
        )
        assert "\\TlxSB{1}First sentence here.\\TlxSE{}" in en_out
        assert "\\TlxSB{2}Second sentence follows.\\TlxSE{}" in en_out
        assert "\\TlxSB{3}Third sentence ends.\\TlxSE{}" in en_out
        assert seq_mark_issues(en_out) == []

        # P1-4: 超 MAX_TLXS_GROUPS 长段尾折并而非整段丢空
        huge = " ".join(f"Sent {i}." for i in range(MAX_TLXS_GROUPS + 5))
        huge_atoms = compute_en_atomic_groups(huge, "para", 0, lambda s: s)
        assert len(huge_atoms) == MAX_TLXS_GROUPS
        assert huge_atoms[-1][2] == len(huge)

        # P0-1: merge_sent_rects 收紧阈值（IEEEtran 栏距 ~230 禁并，大高差禁并，同行抖动传递合并）
        assert merge_sent_rects(
            [[1, 1000, 1200, 3000, 1400], [1, 3080, 1200, 4800, 1400]]
        ) == [[1, 1000, 1200, 4800, 1400]]
        # 典型双栏间距 gap=230 > _SAME_LINE_GAP=120，禁止桥接
        assert merge_sent_rects(
            [[1, 1000, 1200, 4800, 1400], [1, 5030, 1200, 8800, 1400]]
        ) == [[1, 1000, 1200, 4800, 1400], [1, 5030, 1200, 8800, 1400]]
        # 高条块与右侧单行块禁止用 min_h 误并
        assert merge_sent_rects(
            [[1, 1000, 1200, 4800, 5000], [1, 4850, 1500, 8800, 1700]]
        ) == [[1, 1000, 1200, 4800, 5000], [1, 4850, 1500, 8800, 1700]]
        # 同行微抖动 [A, C, B] 传递合并成单框
        assert merge_sent_rects(
            [
                [1, 1000, 1200, 2000, 1400],
                [1, 2100, 1202, 3000, 1402],
                [1, 1980, 1205, 2120, 1405],
            ]
        ) == [[1, 1000, 1200, 3000, 1405]]

    def test_en_atomic_pos_union_twocol_legacy_and_rebuild(
        self, tmp_path: Path
    ) -> None:
        from texlate.compile.align import (  # noqa: PLC0415
            POS_EN_ATOMIC_HEADER,
            parse_pos_sidecar_with_mode,
        )

        # Python 侧按 sent_groups 取首尾采样点直接构框，与单跨句 SB{1}..SE{} 逐像素等价
        pw_bp, ph_bp = 612.0, 792.0
        en_text = "First sentence here. Second sentence follows. Third sentence ends."
        en_atomic_pos = "\n".join(
            [
                POS_EN_ATOMIC_HEADER,
                _pos_line("SB", 1, 1, 72, 700),
                _pos_line("SE", 1, 1, 180, 700),
                _pos_line("SB", 2, 1, 185, 700),
                _pos_line("SE", 2, 1, 300, 700),
                _pos_line("SB", 3, 1, 305, 700),
                _pos_line("SE", 3, 1, 410, 700),
            ]
        )
        en_merged_pos = "\n".join(
            [
                _pos_line("SB", 1, 1, 72, 700),
                _pos_line("SE", 1, 1, 300, 700),
                _pos_line("SB", 2, 1, 305, 700),
                _pos_line("SE", 2, 1, 410, 700),
            ]
        )
        zh_pos = "\n".join(
            [
                _pos_line("SB", 1, 1, 72, 690),
                _pos_line("SE", 1, 1, 260, 690),
                _pos_line("SB", 2, 1, 265, 690),
                _pos_line("SE", 2, 1, 360, 690),
            ]
        )
        en_samples_at, is_atomic = parse_pos_sidecar_with_mode(en_atomic_pos)
        assert is_atomic is True
        en_samples_old, is_atomic_old = parse_pos_sidecar_with_mode(en_merged_pos)
        assert is_atomic_old is False

        sg = {0: [[0, 45, 0, 8], [46, 66, 8, 12]]}
        chunks = [{"seq": 0, "kind": "para", "en": en_text, "zh": "第一二句。第三句。"}]
        gm_atomic = build_geomap_v2(
            en_samples=en_samples_at,
            zh_samples=parse_pos_sidecar(zh_pos),
            en_page_dims={1: (pw_bp, ph_bp)},
            zh_page_dims={1: (pw_bp, ph_bp)},
            sent_groups_by_seq=sg,
            en_atomic=True,
            chunks=chunks,
        )
        gm_ref = build_geomap_v2(
            en_samples=en_samples_old,
            zh_samples=parse_pos_sidecar(zh_pos),
            en_page_dims={1: (pw_bp, ph_bp)},
            zh_page_dims={1: (pw_bp, ph_bp)},
            sent_groups_by_seq=sg,
        )
        assert gm_atomic["sents"] == gm_ref["sents"]

        # P0-3: 旧盘分组 en.pos（无版本头）即便传入 chunks 也按 sid 直配不误合并
        gm_legacy = build_geomap_v2(
            en_samples=en_samples_old,
            zh_samples=parse_pos_sidecar(zh_pos),
            en_page_dims={1: (pw_bp, ph_bp)},
            zh_page_dims={1: (pw_bp, ph_bp)},
            sent_groups_by_seq=sg,
            en_atomic=False,
            chunks=chunks,
        )
        assert gm_legacy["sents"] == gm_ref["sents"]

        # P0-1: 双栏跨栏合并句组直接用首尾采样点经 _inline_rects 分栏切框，绝不桥接中缝
        two_col_en = "\n".join(
            [
                POS_EN_ATOMIC_HEADER,
                _pos_line("SB", 1, 1, 54, 140, hs_bp=240, tw_bp=504, lm_bp=54),
                _pos_line("SE", 1, 1, 280, 140, hs_bp=240, tw_bp=504, lm_bp=54),
                _pos_line("SB", 2, 1, 318, 650, hs_bp=240, tw_bp=504, lm_bp=54),
                _pos_line("SE", 2, 1, 500, 650, hs_bp=240, tw_bp=504, lm_bp=54),
                _pos_line("SB", 3, 1, 505, 650, hs_bp=240, tw_bp=504, lm_bp=54),
                _pos_line("SE", 3, 1, 550, 650, hs_bp=240, tw_bp=504, lm_bp=54),
            ]
        )
        tc_samples, tc_atomic = parse_pos_sidecar_with_mode(two_col_en)
        assert tc_atomic is True
        gm_tc = build_geomap_v2(
            en_samples=tc_samples,
            zh_samples=parse_pos_sidecar(zh_pos),
            en_page_dims={1: (pw_bp, ph_bp)},
            zh_page_dims={1: (pw_bp, ph_bp)},
            sent_groups_by_seq=sg,
            en_atomic=True,
            chunks=chunks,
        )
        # 左栏尾框 right <= 5000，右栏头框 left >= 5000，无任何横跨中缝的巨框
        for r in gm_tc["sents"][0]["e"]:
            assert not (r[1] < 4500 and r[3] > 5500)  # noqa: PLR2004

        # P0-2: 单侧 en.pos（zh_sents={}）不得覆写 Track 1 双侧 base_sentmap
        base_v1 = {
            "v": 1,
            "beads": [
                {
                    "s": 0,
                    "e": [[1, 10, 10, 50, 20]],
                    "z": [[1, 10, 30, 50, 40]],
                    "eo": [0, 20],
                    "zo": [0, 4],
                },
                {
                    "s": 0,
                    "e": [[1, 55, 10, 90, 20]],
                    "z": [[1, 55, 30, 90, 40]],
                    "eo": [21, 45],
                    "zo": [4, 8],
                },
            ],
        }
        gm_keep_t1 = build_geomap_v2(
            en_samples=en_samples_at,
            zh_samples=[],
            en_page_dims={1: (pw_bp, ph_bp)},
            sent_groups_by_seq={0: [[0, 66, 0, 8]]},
            base_sentmap=base_v1,
            en_atomic=True,
            chunks=chunks,
        )
        assert gm_keep_t1["sents"] == base_v1["beads"]

        # 删 sentmap.json 后可由 en.pos(原子) + zh.pos + dual.json + geomap.meta.json 忠实重建
        en_pdf = _make_pdf(tmp_path / "en.pdf", "First sentence.")
        zh_pdf = _make_pdf(tmp_path / "zh.pdf", "First sentence zh.")
        (tmp_path / "en.pos").write_text(en_atomic_pos, encoding="utf-8")
        (tmp_path / "zh.pos").write_text(zh_pos, encoding="utf-8")
        dual_path = tmp_path / "dual.json"
        dual_path.write_text(
            json.dumps({"version": 1, "documents": {}, "chunks": chunks}),
            encoding="utf-8",
        )
        cache_path = tmp_path / "seqpos.json"
        res1 = align_for_build(
            en_pdf, zh_pdf, dual_path, cache_path, sent_groups_by_seq=sg
        )
        assert res1 is not None
        assert res1.sentmap_path is not None
        sm1 = json.loads(res1.sentmap_path.read_text(encoding="utf-8"))
        assert sm1["sents"] == gm_ref["sents"]
        res1.sentmap_path.unlink()
        res2 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path)
        assert res2 is not None
        assert res2.sentmap_path is not None
        assert json.loads(res2.sentmap_path.read_text(encoding="utf-8")) == sm1

    def test_pos_first_gate_unlocks_xetex_fast_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from texlate.compile.align import assemble  # noqa: PLC0415

        en_pdf = _make_pdf(tmp_path / "en.pdf", "XeTeX sentence one.")
        zh_pdf = _make_pdf(tmp_path / "zh.pdf", "XeTeX sentence one zh.")
        (tmp_path / "en.pos").write_text(
            "\n".join(
                [_pos_line("SB", 1, 1, 72, 700), _pos_line("SE", 1, 1, 220, 700)]
            ),
            encoding="utf-8",
        )
        (tmp_path / "zh.pos").write_text(
            "\n".join(
                [_pos_line("SB", 1, 1, 72, 680), _pos_line("SE", 1, 1, 200, 680)]
            ),
            encoding="utf-8",
        )
        dual_path = tmp_path / "dual.json"
        dual_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "documents": {},
                    "chunks": [
                        {
                            "seq": 0,
                            "kind": "para",
                            "en": "XeTeX sentence one.",
                            "zh": "XeTeX 句一。",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        def _forbid(*_a: object, **_k: object) -> None:
            msg = "pos-covered XeTeX build must bypass tlxs and Track 1 alignment"
            raise AssertionError(msg)

        monkeypatch.setattr(assemble, "_read_pdf_tlxs", _forbid)
        monkeypatch.setattr(assemble, "_compute_alignment", _forbid)
        res = align_for_build(en_pdf, zh_pdf, dual_path, tmp_path / "seqpos.json")
        assert res is not None
        assert "0" in res.seqpos
        assert res.seqpos["0"]["o"]["page"] == 1
        assert res.seqpos["0"]["t"]["page"] == 1
        assert res.sentmap_path is not None
        sm = json.loads(res.sentmap_path.read_text(encoding="utf-8"))
        assert sm["v"] == 2  # noqa: PLR2004
        assert len(sm["sents"]) == 1
