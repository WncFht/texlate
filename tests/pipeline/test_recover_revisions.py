"""离线升级只接纳完整且可逐字节核对的归档。"""

from __future__ import annotations

from pathlib import Path
from runpy import run_path
from zipfile import ZipFile

same_sources = run_path(
    str(Path(__file__).resolve().parents[2] / "scripts" / "recover_revisions.py")
)["same_sources"]


def test_archive_checks_sources_and_assets(tmp_path: Path) -> None:
    old = tmp_path / "old.zip"
    rebuilt = tmp_path / "new.zip"
    sources = {"paper.tex": "原稿", "img.pdf": "fig"}
    with ZipFile(old, "w") as z:
        for key, value in {
            **sources,
            "paper.log": "TeX",
            "paper.pdf": "result",
        }.items():
            z.writestr(key, value)
    for data in (
        sources,
        {"paper.tex": "原稿"},
        {"paper.tex": "译稿", "img.pdf": "fig"},
        {**sources, "missing.tex": "x"},
        {},
    ):
        with ZipFile(rebuilt, "w") as z:
            for key, value in data.items():
                z.writestr(key, value)
        assert same_sources(old, rebuilt, "paper.tex") == (data == sources)
