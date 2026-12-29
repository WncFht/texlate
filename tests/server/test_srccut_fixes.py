"""``texlate.server.reader.srccut`` 边界与正则回归测试。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from texlate.server.reader import srccut

if TYPE_CHECKING:
    from pathlib import Path


def _write_task(
    tmp_path: Path, tex: str, *, dual: dict[str, object] | None = None
) -> Path | None:
    base = tmp_path / "base"
    base.mkdir(parents=True, exist_ok=True)
    (base / "main.tex").write_text(tex, encoding="utf-8")
    if dual is None:
        return None
    dual_path = tmp_path / "dual.json"
    dual_path.write_text(json.dumps(dual), encoding="utf-8")
    return dual_path


def test_anchor_map_nbsp_nfkd_ligatures_and_dashes(tmp_path: Path) -> None:
    tex = "First ﬁgure shows a–b and c-d with e\u00a0word. Second sentence here."
    _write_task(tmp_path, tex)
    row = {
        "seq": 0,
        "src_file": "main.tex",
        "byte_start": 0,
        "byte_end": len(tex),
        "src_text": tex,
    }
    req = srccut.LatexRequest(
        seqs=(0,),
        head="figure shows a‐b and c−d with e\u00a0word",
        tail="shows a‑b and c‒d with e word",
        mode="sent",
        gaps=False,
    )
    resp = srccut.cut_latex(
        task_dir=tmp_path, src_tar=None, dual_path=None, rows=[row], req=req
    )
    assert resp["mode_used"] == "sent"
    assert resp["latex"].startswith("First ﬁgure")
    assert "Second sentence" not in resp["latex"]


def test_commented_and_verb_begin_equation_do_not_dump_tail(tmp_path: Path) -> None:
    tail = "\n\n" + ("Unrelated paragraph. " * 200)
    tex = (
        "Intro line with %\\begin{equation}\n"
        "and \\verb|\\begin{equation}| safe.\n\n"
        "Next real paragraph." + tail
    )
    _write_task(tmp_path, tex)
    end = tex.index("safe.") + len("safe.")
    row = {
        "seq": 0,
        "src_file": "main.tex",
        "byte_start": 0,
        "byte_end": end,
        "src_text": tex[:end],
    }
    req = srccut.LatexRequest(seqs=(0,), head="", tail="", mode="whole", gaps=False)
    resp = srccut.cut_latex(
        task_dir=tmp_path, src_tar=None, dual_path=None, rows=[row], req=req
    )
    assert "Next real paragraph." not in resp["latex"]
    assert len(resp["latex"]) < 200  # noqa: PLR2004


def test_overlapping_parent_child_spans_deduplicated(tmp_path: Path) -> None:
    fig = "\\begin{figure}\n\\caption{My figure caption.}\n\\end{figure}"
    cap_start = fig.index("My figure caption.")
    cap_end = cap_start + len("My figure caption.")
    _write_task(tmp_path, fig)
    rows = [
        {
            "seq": 1,
            "src_file": "main.tex",
            "byte_start": 0,
            "byte_end": len(fig),
            "src_text": fig,
        },
        {
            "seq": 2,
            "src_file": "main.tex",
            "byte_start": cap_start,
            "byte_end": cap_end,
            "src_text": fig[cap_start:cap_end],
        },
    ]
    for gaps in (False, True):
        req = srccut.LatexRequest(
            seqs=(1, 2), head="", tail="", mode="whole", gaps=gaps
        )
        resp = srccut.cut_latex(
            task_dir=tmp_path, src_tar=None, dual_path=None, rows=rows, req=req
        )
        assert resp["latex"].count("My figure caption.") == 1


def test_sent_clips_uses_first_and_last_available_rows(tmp_path: Path) -> None:
    tex = "First sentence. Middle sentence. Last sentence."
    _write_task(tmp_path, tex)
    row = {
        "seq": 5,
        "src_file": "main.tex",
        "byte_start": 0,
        "byte_end": len(tex),
        "src_text": tex,
    }
    # seqs asks for 1..9, but only seq 5 exists in rows; clipping must still run
    req = srccut.LatexRequest(
        seqs=(1, 5, 9),
        head="Middle sentence.",
        tail="Middle sentence.",
        mode="sent",
        gaps=False,
    )
    resp = srccut.cut_latex(
        task_dir=tmp_path, src_tar=None, dual_path=None, rows=[row], req=req
    )
    assert resp["mode_used"] == "sent"
    assert resp["latex"] == "Middle sentence."


def test_unmask_expands_sl_and_pl() -> None:
    out = srccut._unmask(  # noqa: SLF001
        "A[[SL]]B[[PL]][[MATH_1]]",
        {"[[MATH_1]]": "$x[[SL]]+y$"},
    )
    assert out == "A\nB\n\n$x\n+y$"
