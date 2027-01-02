"""Synthetic smoke test for ``bench/bench_sentmap.py``."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from pypdf import PdfWriter

from texlate.compile.align.geomap import SP_PER_BP

if TYPE_CHECKING:
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "bench" / "bench_sentmap.py"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_sentmap", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_blank_pdf(path: Path) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    with path.open("wb") as fh:
        writer.write(fh)


def _pos_line(kind: str, item_id: int, x_bp: float, y_bp: float) -> str:
    return (
        f"{kind} {item_id} 1 {round(x_bp * SP_PER_BP)} {round(y_bp * SP_PER_BP)} "
        f"{round(12.0 * SP_PER_BP)} {round(468.0 * SP_PER_BP)} "
        f"{round(468.0 * SP_PER_BP)} {round(72.0 * SP_PER_BP)} 1"
    )


def test_bench_sentmap_smoke(tmp_path: Path) -> None:
    help_res = subprocess.run(  # noqa: S603 -- runs local repo script with fixed argv
        [sys.executable, str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_res.returncode == 0
    assert "SentMap" in help_res.stdout

    tdir = tmp_path / "t_smoke"
    tdir.mkdir()
    _write_blank_pdf(tdir / "en.pdf")
    _write_blank_pdf(tdir / "zh.pdf")
    (tdir / "en.pos").write_text(
        "\n".join(
            [_pos_line("SB", 1001, 72.0, 700.0), _pos_line("SE", 1001, 200.0, 700.0)]
        )
        + "\n",
        encoding="utf-8",
    )
    (tdir / "zh.pos").write_text(
        "\n".join(
            [_pos_line("SB", 1001, 72.0, 700.0), _pos_line("SE", 1001, 180.0, 700.0)]
        )
        + "\n",
        encoding="utf-8",
    )
    (tdir / "dual.json").write_text(
        json.dumps(
            {
                "documents": {"original": {"pages": 1}, "translated": {"pages": 1}},
                "chunks": [{"seq": 1, "kind": "para", "en": "Hello.", "zh": "你好。"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    before = {
        p.relative_to(tdir): (p.stat().st_mtime_ns, p.stat().st_size, p.read_bytes())
        for p in tdir.rglob("*")
        if p.is_file()
    }
    mod = _load_module()
    metrics = mod.evaluate_task(
        {
            "id": "t_smoke",
            "arxiv_id": "0000.00001",
            "dir": tdir,
            "files": {"dual_json": "dual.json", "en_pdf": "en.pdf", "zh_pdf": "zh.pdf"},
        }
    )
    after = {
        p.relative_to(tdir): (p.stat().st_mtime_ns, p.stat().st_size, p.read_bytes())
        for p in tdir.rglob("*")
        if p.is_file()
    }
    assert after == before
    assert metrics["has_sentmap"] is True
    assert metrics["sents"] == 1
    assert metrics["emE"] == 0
    assert metrics["emZ"] == 0
    assert metrics["ovE"] == 0
    assert metrics["ovZ"] == 0
    assert metrics["gz_kb"] > 0
