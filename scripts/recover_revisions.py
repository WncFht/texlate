# ruff: noqa: INP001
"""离线核对历史 TeX 发布稿。默认只检查，--apply 仅新增可逐文件复现的修订记录。"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from texlate.core.fs import sha256_file
from texlate.pipeline.config import dual_chunk_row, front_matter_of, load_prompt_prefix
from texlate.pipeline.tex.artifacts import (
    ph_frag_map_for_scans,
    splice_zh_tree,
    zip_zh_sources,
)
from texlate.pipeline.tex.base import parse_base
from texlate.pipeline.tex.compile import prepare_build
from texlate.pipeline.tex.overlay import apply_fix_overlay
from texlate.pipeline.tex.revision import load_revision, same_rows, save_revision
from texlate.server.common import confine_task_path, published_input_root
from texlate.server.runner.tex import _delivered_translations


def same_sources(expected: Path, rebuilt: Path, main: str) -> bool:
    """旧包可多出编译器输出，但不能多出源码，重建包中每个成员都必须逐字节一致。"""
    with ZipFile(expected) as old, ZipFile(rebuilt) as new:
        names = set(new.namelist())
        extra = set(old.namelist()) - names
        return (
            bool(names)
            and len(old.namelist()) == len(set(old.namelist()))
            and all(
                Path(name).suffix in {".log", ".fls", ".aux", ".out", ".toc"}
                or name == Path(main).with_suffix(".pdf").as_posix()
                for name in extra
            )
            and names.issubset(old.namelist())
            and all(
                old.getinfo(n).file_size == new.getinfo(n).file_size
                and old.read(n) == new.read(n)
                for n in names
            )
        )


def verified_files(
    db: sqlite3.Connection, task: Path, row: sqlite3.Row
) -> list[Path] | None:
    records = db.execute(
        "SELECT * FROM files WHERE task_id=? AND rev=?",
        (row["id"], row["published_rev"]),
    )
    files = {r["kind"]: r for r in records}
    if not {"dual_json", "zh_src_zip"}.issubset(files):
        return None
    paths = []
    for key in ("dual_json", "zh_src_zip"):
        rec = files[key]
        path = confine_task_path(task, rec["path"])
        if not path or sha256_file(path) != rec["sha256"]:
            return None
        paths.append(path)
    return paths


def recover(  # noqa: C901, PLR0911 -- 任一证据不符即跳过，保留归档
    db: sqlite3.Connection, root: Path, row: sqlite3.Row, *, apply: bool
) -> str:
    task = root / "tasks" / row["id"]
    paths = verified_files(db, task, row)
    if not paths:
        return "missing-or-changed"
    dual, archive = paths
    build = dual.parent
    dest = build / "revision.json"
    published = dict(row)
    inputs = published_input_root(task, published)
    base = inputs / "base"
    main = row["main_tex"]
    if (
        not main
        or not confine_task_path(base, main)
        or any(p.is_symlink() for p in base.rglob("*"))
    ):
        return "incomplete"
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM chunks WHERE task_id=? ORDER BY seq", (row["id"],)
        )
    ]
    old = json.loads(dual.read_bytes())["chunks"]
    options = json.loads(published.get("published_options_json") or row["options_json"])
    parsed = parse_base(base, main, front_matter=front_matter_of(options))
    if dest.exists():
        saved, _ = load_revision(
            build,
            parsed.scans,
            base_dir=base,
            main_rel=main,
            target_lang=row["target_lang"],
        )
        return "present" if same_rows(saved, rows) else "stored-diff"
    prefix = load_prompt_prefix(inputs / "export-state" / "prefix.json")
    if not prefix:
        return "missing-prefix"
    ph = ph_frag_map_for_scans(parsed.scans)
    if (
        parsed.fault_files
        or not rows
        or len(old) != len(rows)
        or len(parsed.chunk_rows) != len(rows)
    ):
        return "plan"
    for r, prior in zip(rows, old, strict=True):
        item = dual_chunk_row(r)
        if any(
            item[k] != prior.get(k)
            for k in ("chunk_id", "seq", "kind", "src_file", "en", "zh", "status")
        ) or (prior.get("ph") or {}) != ph.get(r["chunk_id"], {}):
            return "bindings"
    with tempfile.TemporaryDirectory(dir=build if apply else None) as scratch:
        tmp = Path(scratch)
        local = tmp / "base"
        shutil.copytree(base, local)
        save_revision(
            tmp,
            parsed.scans,
            rows,
            base_dir=local,
            main_rel=main,
            target_lang=row["target_lang"],
            prefix=prefix,
            parent_build_dir=None,
        )
        recovered, _ = load_revision(
            tmp,
            parsed.scans,
            base_dir=local,
            main_rel=main,
            target_lang=row["target_lang"],
        )
        if not same_rows(recovered, rows):
            return "plan"
        zh = tmp / "zh"
        marks = options.get("seq_marks", True)
        _, left, _ = splice_zh_tree(
            local, zh, parsed.scans, _delivered_translations(rows), seq_marks=marks
        )
        if left:
            return "markers"
        prepare_build(
            zh, main, row["published_engine"], expect_cjk=True, seq_marks=marks
        )
        apply_fix_overlay(build / "fix-overlay", zh, spliced_rels=set(parsed.scans))
        if not same_sources(archive, zip_zh_sources(zh, tmp / "sources.zip"), main):
            return "source-diff"
        if apply:
            os.link(tmp / "revision.json", dest)
            return "restored"
        return "verified"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = args.data_dir.resolve()
    with closing(
        sqlite3.connect((root / "texlate.db").as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute(
            "SELECT * FROM tasks WHERE published_rev>0 AND kind IN ('arxiv','upload_tex','share') AND status IN ('done','partial')"
        ):
            try:
                status = recover(db, root, row, apply=args.apply)
            except (OSError, ValueError, KeyError, BadZipFile) as err:
                status = type(err).__name__
            print(row["id"], status)


if __name__ == "__main__":
    main()
