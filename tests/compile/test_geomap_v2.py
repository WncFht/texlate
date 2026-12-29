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
    TLXM_OPEN_RX,
    collect_math_marks,
    reconstruct,
    seq_mark_issues,
    strip_seq_marks,
)
from texlate.pipeline.tex.artifacts import zip_zh_sources

if TYPE_CHECKING:
    from pathlib import Path


def _bp_to_sp(bp: float) -> int:
    return round(bp * SP_PER_BP)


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
    def test_parse_sidecar_5_and_9_fields_skips_malformed(self) -> None:
        raw = (
            "\n"
            "BADLINE 1 1 0 0\n"
            "MB abc 1 0 0\n"
            "MB 1 0 100 200\n"
            "MB 1 1 1000 2000\n"
            "ME 1 1 3000 2000 786432 26214400 52099680 52099680\n"
            "SB 1001 2 5000 6000 786432 15000000 0 52099680\n"
            "SE 1001 2 9000 6000 786432 15000000 0 52099680\n"
        )
        samples = parse_pos_sidecar(raw)
        assert [(s.kind, s.item_id, s.page) for s in samples] == [
            ("MB", 1, 1),
            ("ME", 1, 1),
            ("SB", 1001, 2),
            ("SE", 1001, 2),
        ]
        assert samples[0].baselineskip_sp == 0
        assert samples[1].pdfpageheight_sp == 52099680  # noqa: PLR2004
        assert samples[2].colwidth_sp == 15000000  # noqa: PLR2004

    def test_single_line_inline_math_and_sentence_rect(self) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        bl_sp = _bp_to_sp(12.0)
        cw_sp = _bp_to_sp(468.0)
        ph_sp = _bp_to_sp(ph_bp)
        lines = [
            f"MB 1 1 {_bp_to_sp(120)} {_bp_to_sp(692)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"ME 1 1 {_bp_to_sp(180)} {_bp_to_sp(692)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"SB 1001 1 {_bp_to_sp(72)} {_bp_to_sp(692)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"SE 1001 1 {_bp_to_sp(260)} {_bp_to_sp(692)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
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
        # baseline = 100bp from top (1263/10000); tight line box straddles baseline
        base_y = round(100 / ph_bp * 10000)
        assert y0 < base_y < y1
        assert (y1 - y0) < 250  # noqa: PLR2004
        assert len(sents[1001]) == 1
        assert sents[1001][0][1] < x0 < x1 < sents[1001][0][3]

    def test_multiline_and_two_column_wrap(self) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        bl_sp = _bp_to_sp(12.0)
        cw_sp = _bp_to_sp(240.0)
        ph_sp = _bp_to_sp(ph_bp)
        lines = [
            # Anchor page top/bottom and both column left margins
            f"SB 1 1 {_bp_to_sp(54)} {_bp_to_sp(720)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"SE 1 1 {_bp_to_sp(280)} {_bp_to_sp(696)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            # Two-column wrap: starts near bottom of left col, ends near top of right col
            f"SB 2 1 {_bp_to_sp(120)} {_bp_to_sp(120)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"SE 2 1 {_bp_to_sp(410)} {_bp_to_sp(680)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            # Bottom reference so body_bot reaches bottom of left column
            f"SB 3 1 {_bp_to_sp(318)} {_bp_to_sp(72)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"SE 3 1 {_bp_to_sp(500)} {_bp_to_sp(72)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
        ]
        _maths, sents = pair_pos_rects(
            parse_pos_sidecar("\n".join(lines)),
            page_dims={1: (pw_bp, ph_bp)},
        )
        # Same-column multi-line sentence splits into first line + middle band + last line
        assert len(sents[1]) == 3  # noqa: PLR2004
        assert sents[1][0][1] < sents[1][0][3]
        assert sents[1][1][1] <= sents[1][0][1]
        assert sents[1][2][3] <= sents[1][1][3]
        # Cross-column wrap emits left-col tail then right-col head
        assert len(sents[2]) >= 3  # noqa: PLR2004
        assert all(r[0] == 1 for r in sents[2])
        assert sents[2][0][3] <= 5000  # noqa: PLR2004
        assert sents[2][-1][1] >= 5000  # noqa: PLR2004

    def test_display_math_vertical_band_and_cross_page(self) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        bl_sp = _bp_to_sp(12.0)
        cw_sp = _bp_to_sp(468.0)
        ph_sp = _bp_to_sp(ph_bp)
        lines = [
            f"MB 10 1 {_bp_to_sp(200)} {_bp_to_sp(650)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"ME 10 1 {_bp_to_sp(72)} {_bp_to_sp(590)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"MB 11 1 {_bp_to_sp(72)} {_bp_to_sp(100)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            f"ME 11 2 {_bp_to_sp(72)} {_bp_to_sp(680)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
        ]
        maths, _sents = pair_pos_rects(
            parse_pos_sidecar("\n".join(lines)),
            page_dims={1: (pw_bp, ph_bp), 2: (pw_bp, ph_bp)},
            display_ids=frozenset({10, 11}),
        )
        assert len(maths[10]) == 1
        pg, x0, y0, x1, y1 = maths[10][0]
        assert pg == 1
        assert x0 == round(72 / pw_bp * 10000)
        assert abs(x1 - round((72 + 468) / pw_bp * 10000)) <= 1
        assert y0 < y1
        assert [r[0] for r in maths[11]] == [1, 2]


class TestMathMarkInjection:
    def test_deterministic_shared_mids_and_safety_guards(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\newcommand{\\foo}{$p$}\n"
            "\\begin{document}\n"
            "\\section{Heading with $k=1$}\n\n"
            "First paragraph with $a+b$ and \\(c+d\\) appears here.\n\n"
            "\\begin{equation}\nE=mc^2\n\\end{equation}\n\n"
            "\\begin{figure}\n\\caption{Cap with $\\alpha$.}\n\\end{figure}\n"
            "\\end{document}\n"
        )
        res = parse_tex(tex)
        entries, mid_map, next_id = collect_math_marks(res, mark_seq0=0, start_id=1)
        assert next_id == len(entries) + 1
        # Preamble \newcommand{$p$} is excluded
        assert all("$p$" not in res.ph_map.get(m.tok, "") for m in entries)
        para = next(c for c in res.chunks if "First" in c.content)
        phs = [p for p in para.placeholders if "MATH" in p]
        assert len(phs) == 2  # noqa: PLR2004
        m1, m2 = mid_map[(para.id, phs[0])], mid_map[(para.id, phs[1])]
        assert m1 < m2

        # EN and ZH share identical mids even when translator reorders placeholders
        en_out = reconstruct(res, None, mark_seq0=0, math_id_start=1)
        zh_text = f"先 {phs[1]} 后 {phs[0]}。"
        zh_out = reconstruct(res, {para.id: zh_text}, mark_seq0=0, math_id_start=1)
        assert f"\\TlxMB{{{m1}}}$a+b$\\TlxME{{{m1}}}" in en_out
        assert f"\\TlxMB{{{m2}}}\\(c+d\\)\\TlxME{{{m2}}}" in en_out
        assert f"\\TlxMB{{{m2}}}\\(c+d\\)\\TlxME{{{m2}}}" in zh_out
        assert f"\\TlxMB{{{m1}}}$a+b$\\TlxME{{{m1}}}" in zh_out
        # Standalone equation gets wrapped too with seq=-1
        eq_mark = next(m for m in entries if m.display == 1)
        assert eq_mark.seq == -1
        assert f"\\TlxMB{{{eq_mark.mid}}}\\begin{{equation}}" in en_out
        assert f"\\end{{equation}}\\TlxME{{{eq_mark.mid}}}" in en_out
        # Moving contexts (\section, \caption) are skipped
        assert len(TLXM_OPEN_RX.findall(en_out)) == len(TLXM_CLOSE_RX.findall(en_out))
        assert "\\section{Heading with $k=1$}" in en_out
        assert "\\TlxMB{" not in strip_seq_marks(en_out)
        assert seq_mark_issues(en_out) == []
        assert seq_mark_issues(zh_out) == []
        # Imbalanced math marker is caught
        assert any(x.startswith("tlxm_b=") for x in seq_mark_issues(r"\TlxMB{1}$x$"))

    def test_anchor_preamble_contracts_and_zip_excludes_pos(
        self, tmp_path: Path
    ) -> None:
        assert r"\protected\def\TlxMB#1{%" in ANCHOR_PREAMBLE
        assert r"\protected\def\TlxME#1{%" in ANCHOR_PREAMBLE
        assert r"\let\TlxMB\@gobble\let\TlxME\@gobble" in ANCHOR_PREAMBLE
        zh_dir = tmp_path / "zh"
        zh_dir.mkdir()
        (zh_dir / "main.tex").write_text("ok", encoding="utf-8")
        (zh_dir / GEOMAP_POS_FILE).write_text("MB 1 1 0 0\n", encoding="utf-8")
        (zh_dir / "en.pos").write_text("MB 1 1 0 0\n", encoding="utf-8")
        zpath = zip_zh_sources(zh_dir, tmp_path / "zh-src.zip")
        with zipfile.ZipFile(zpath) as zf:
            names = set(zf.namelist())
        assert "main.tex" in names
        assert GEOMAP_POS_FILE not in names
        assert "en.pos" not in names


class TestGeomapV2Assembly:
    def test_build_geomap_v2_schema_and_align_for_build(self, tmp_path: Path) -> None:
        pw_bp, ph_bp = 612.0, 792.0
        bl_sp = _bp_to_sp(12.0)
        cw_sp = _bp_to_sp(468.0)
        ph_sp = _bp_to_sp(ph_bp)
        en_pos_txt = "\n".join(
            [
                f"SB 1 1 {_bp_to_sp(72)} {_bp_to_sp(700)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
                f"SE 1 1 {_bp_to_sp(260)} {_bp_to_sp(700)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
                f"MB 1 1 {_bp_to_sp(120)} {_bp_to_sp(700)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
                f"ME 1 1 {_bp_to_sp(160)} {_bp_to_sp(700)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
            ]
        )
        zh_pos_txt = "\n".join(
            [
                f"SB 1 1 {_bp_to_sp(72)} {_bp_to_sp(690)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
                f"SE 1 1 {_bp_to_sp(240)} {_bp_to_sp(690)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
                f"MB 1 1 {_bp_to_sp(110)} {_bp_to_sp(690)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
                f"ME 1 1 {_bp_to_sp(150)} {_bp_to_sp(690)} {bl_sp} {cw_sp} {ph_sp} {ph_sp}",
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
            math_entries=[(1, 0, "[[MATH_1]]", 0)],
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
        assert len(gm["maths"][0]["e"]) == 1
        assert len(gm["maths"][0]["z"]) == 1

        # End-to-end via align_for_build + lazy rebuild from geomap.meta.json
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
            math_entries=[(1, 0, "[[MATH_1]]", 0)],
            sent_groups_by_seq={0: [[0, 22, 0, 13]]},
        )
        assert res1 is not None
        assert res1.sentmap_path is not None
        sm1 = json.loads(res1.sentmap_path.read_text(encoding="utf-8"))
        assert sm1["v"] == 2  # noqa: PLR2004
        assert sm1["maths"][0]["tok"] == "[[MATH_1]]"
        assert sm1["sents"][0]["eo"] == [0, 22]

        # Deleting sentmap.json triggers faithful v=2 rebuild via geomap.meta.json
        res1.sentmap_path.unlink()
        res2 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path)
        assert res2 is not None
        assert res2.sentmap_path is not None
        sm2 = json.loads(res2.sentmap_path.read_text(encoding="utf-8"))
        assert sm2 == sm1

    @pytest.mark.parametrize("engine", ["pdflatex", "xelatex"])
    def test_real_tex_anchor_preamble_writes_pos_sidecar(
        self, tmp_path: Path, engine: str
    ) -> None:
        if shutil.which(engine) is None:
            pytest.skip(f"{engine} not installed")
        src = (
            "\\documentclass[a4paper]{article}\n"
            + ANCHOR_PREAMBLE
            + "\\begin{document}\n"
            + "\\TlxSB{1}Hello \\TlxMB{1}$a+b$\\TlxME{1} world.\\TlxSE{}\n\n"
            + "\\TlxMB{2}\\[\nE = mc^2\n\\]\\TlxME{2}\n"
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
        assert proc.returncode == 0, proc.stdout[-500:]
        pos_path = tmp_path / GEOMAP_POS_FILE
        assert pos_path.is_file()
        samples = parse_pos_sidecar(pos_path)
        kinds = {(s.kind, s.item_id) for s in samples}
        assert ("SB", 1) in kinds
        assert ("SE", 1) in kinds
        assert ("MB", 1) in kinds
        assert ("ME", 1) in kinds
        assert ("MB", 2) in kinds
        assert ("ME", 2) in kinds
