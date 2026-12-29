"""从译稿补翻到重译、换引擎和磁盘冷回放。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest
from conftest import RecordingEngine

from texlate.latex.api import parse_tex
from texlate.latex.reconstruct import reconstruct
from texlate.pipeline.config import RunConfig
from texlate.pipeline.tex import compile_and_align_revision, parse_base
from texlate.pipeline.tex.compile import replay_revision
from texlate.pipeline.tex.retranslate import retranslate_chunk
from texlate.pipeline.tex.revision import (
    RevisionMismatchError,
    load_revision,
    save_revision,
)
from texlate.pipeline.tex.supplement import supplement_tables

if TYPE_CHECKING:
    from pathlib import Path

SOURCE = r"""\documentclass{article}
\begin{document}
This paragraph is long enough that we can reliably test the effect of residual translation after the main build.

\begin{table}
\begin{tabular}{cc}
This cell contains a complete sentence which also needs a translation & $x$ \\
\end{tabular}
\end{table}

The next paragraph will be translated again in the next revision.
\end{document}
"""


class _Sweep:
    def __init__(self) -> None:
        self.calls = []

    async def translate(self, **kwargs: object) -> str:
        self.calls.append(kwargs["user"])
        return "[1] 本段足够长，可以可靠地验证首次构建后的补翻效果\n[2] 这个单元格中有一个也需要翻译的完整句子"


def test_residual_and_table_survive_edit_and_offline_replay(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    source = base / "main.tex"
    source.write_text(SOURCE, encoding="utf-8")
    parsed = parse_base(base, "main.tex")
    para, cell, other = parsed.chunk_rows
    for r in (para, cell):
        r.update(status="fallback_orig", translation=r["src_text"])
    other.update(status="ok", translation="另一段将在下一个版本中再次翻译。")
    cfg = RunConfig(
        work_dir=tmp_path,
        engine="hjfy-pdflatex",
        engine_factory=RecordingEngine,
        compile_en=False,
        logfix_on=False,
        fixloop_on=False,
    )
    sweep = _Sweep()
    first = asyncio.run(
        compile_and_align_revision(
            base_dir=base,
            work_dir=tmp_path,
            rev=1,
            main_rel="main.tex",
            scans=parsed.scans,
            chunk_rows=parsed.chunk_rows,
            translations={other["chunk_id"]: other["translation"]},
            config=cfg,
            translator=sweep,
        )
    )
    assert len(sweep.calls) == 1
    assert first.artifacts
    rev1 = first.artifacts.build_dir
    cfg.engine = "xelatex"
    replay = asyncio.run(
        replay_revision(
            base_dir=base, prior_build_dir=rev1, main_rel="main.tex", rev=1, config=cfg
        )
    )
    assert replay.artifacts
    replayed = replay.artifacts.build_dir
    assert replayed != rev1
    assert (replayed / "revision.json").read_bytes() == (
        rev1 / "revision.json"
    ).read_bytes()

    class _Editor(_Sweep):
        async def translate(self, **kwargs: object) -> str:
            self.calls.append(kwargs["user"])
            return "这是重译后的段落，下一版本将继续翻译。"

    editor = _Editor()
    result = asyncio.run(
        retranslate_chunk(
            work_dir=tmp_path,
            base_dir=base,
            main_rel="main.tex",
            target_seq=other["seq"],
            chunk_rows=replay.stats["effective_rows"],
            translations=replay.stats["updated_translations"],
            published_rev=1,
            engine_name=cfg.engine,
            translator=editor,
            config=cfg,
            prior_build_dir=replayed,
        )
    )
    assert result.published, result.chunk_result
    assert len(editor.calls) == 1
    assert result.artifacts
    rev2 = result.artifacts.build_dir
    before = json.loads((rev1 / "revision.json").read_text(encoding="utf-8"))
    after = json.loads((rev2 / "revision.json").read_text(encoding="utf-8"))
    assert before["id"] == after["parent"]
    assert before["id"] != after["id"]
    for build in [rev1, replayed, rev2]:
        chunks = json.loads((build / "dual.json").read_text(encoding="utf-8"))["chunks"]
        with ZipFile(build / "zh-src.zip") as z:
            text = z.read("main.tex").decode()
        for idx, expected in enumerate(
            (
                "本段足够长",
                "这个单元格",
                "这是重译后的段落" if build == rev2 else "另一段",
            )
        ):
            assert expected in chunks[idx]["zh"]
            assert expected in text
            assert chunks[idx]["status"] == "ok"
        assert "$x$" in text

    # 保护对象等长换值，不改变块的原文字面或坐标。
    source.write_text(SOURCE.replace("$x$", "$y$"), encoding="utf-8")
    with pytest.raises(RevisionMismatchError):
        asyncio.run(
            replay_revision(
                base_dir=base,
                prior_build_dir=rev2,
                main_rel="main.tex",
                rev=3,
                config=cfg,
            )
        )
    # 原文保护对象漂移时，删除清单也不能绕过身份核对。
    for missing in (False, True):
        if missing:
            (rev2 / "revision.json").unlink()
        rejected = asyncio.run(
            retranslate_chunk(
                work_dir=tmp_path,
                base_dir=base,
                main_rel="main.tex",
                target_seq=other["seq"],
                chunk_rows=result.effective_rows,
                translations={},
                published_rev=2,
                engine_name=cfg.engine,
                translator=editor,
                config=cfg,
                prior_build_dir=rev2,
            )
        )
        assert not rejected.published
        assert rejected.error_code == "parse"
        assert len(editor.calls) == 1
        assert (rev2 / "zh.pdf").is_file()
    assert set((tmp_path / "builds").iterdir()) == {rev1, replayed, rev2}


def test_equal_cells_have_distinct_source_ranges_and_keep_caption() -> None:
    cell = "This cell contains a complete sentence which also needs a translation"
    source = SOURCE.replace("$x$", cell).replace(
        r"\begin{table}", r"\begin{table}\caption{A caption describing this table}"
    )
    original = parse_tex(source)
    plan = supplement_tables(original)
    assert reconstruct(plan) == source
    assert reconstruct(original) == source
    repeated = [c for c in plan.chunks if c.content == cell]
    a, b = repeated
    assert a.span.end < b.span.start
    assert source[a.span.start : a.span.end] == cell
    assert source[b.span.start : b.span.end] == cell
    assert [c.context for c in plan.chunks] == [
        "para",
        "caption",
        "table_text",
        "table_text",
        "para",
    ]
    out = reconstruct(plan, {a.id: "前列", b.id: "后列"})
    assert "前列 & 后列" in out


def test_table_only_input_is_supplemented_before_reachability(tmp_path: Path) -> None:
    cell = "This cell contains a complete sentence which also needs a translation"
    table = rf"\begin{{tabular}}{{cc}}{cell} & $x$ \\" + "\n" + r"\end{tabular}"
    for name in ("results.tex", "unused.tex"):
        (tmp_path / name).write_text(table, encoding="utf-8")
    (tmp_path / "main.tex").write_text(
        r"\documentclass{article}\begin{document}\input{results}\end{document}",
        encoding="utf-8",
    )
    parsed = parse_base(tmp_path, "main.tex")
    assert parsed.unreachable == ["unused.tex"]
    (row,) = parsed.chunk_rows
    assert row["src_file"] == "results.tex"
    assert row["src_text"] == cell
    scan = parsed.scans["results.tex"]
    assert reconstruct(scan) == table
    assert reconstruct(scan, {0: "表格内容"}) == table.replace(cell, "表格内容")


def test_cold_replay_requires_matching_snapshot_and_target(tmp_path: Path) -> None:
    support = tmp_path / "symbols.tex"
    support.write_text(r"\newcommand{\symbolname}{$x$}", encoding="utf-8")
    (tmp_path / "main.tex").write_text(
        SOURCE.replace(r"\begin{document}", r"\input{symbols}\begin{document}"),
        encoding="utf-8",
    )
    parsed = parse_base(tmp_path, "main.tex")
    for row in parsed.chunk_rows:
        row.update(status="fallback_orig", translation=row["src_text"])

    def load(target_lang: str) -> None:
        load_revision(
            tmp_path,
            parsed.scans,
            base_dir=tmp_path,
            main_rel="main.tex",
            target_lang=target_lang,
        )

    with pytest.raises(RevisionMismatchError):
        load("zh-CN")
    save_revision(
        tmp_path,
        parsed.scans,
        parsed.chunk_rows,
        base_dir=tmp_path,
        main_rel="main.tex",
        target_lang="zh-CN",
        prefix=None,
        parent_build_dir=None,
    )
    load("zh-CN")
    assert "symbols.tex" in parsed.support_files
    (tmp_path / "main.log").write_text("generated", encoding="utf-8")
    load("zh-CN")
    for name in ("table.csv", "plot.dat", "figure.pdf"):
        asset = tmp_path / name
        asset.write_bytes(b"unexpected input")
        with pytest.raises(RevisionMismatchError):
            load("zh-CN")
        asset.unlink()
    support.write_text(r"\newcommand{\symbolname}{$y$}", encoding="utf-8")
    with pytest.raises(RevisionMismatchError):
        load("zh-CN")
    support.write_text(r"\newcommand{\symbolname}{$x$}", encoding="utf-8")
    with pytest.raises(RevisionMismatchError):
        load("en")
    path = tmp_path / "revision.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["content"]["chunks"].pop()
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(RevisionMismatchError):
        load("zh-CN")


def test_table_supplement_ignores_non_cell_text() -> None:
    phrase = "This cell contains a complete sentence which also needs a translation"
    for body in (
        rf"left \& {phrase} & right",
        rf"\newcommand{{\test}}{{left & {phrase} & right}}",
        rf"\texttt{{left & {phrase} & right}}",
        rf"\verb|left & {phrase} & right|",
        rf"% left & {phrase} & right",
        rf"$left & {phrase} & right$",
    ):
        source = rf"\begin{{tabular}}{{cc}}{body}" + "\n" + r"\end{tabular}"
        plan = supplement_tables(parse_tex(source))
        assert not any(c.context == "table_text" for c in plan.chunks), body
        assert reconstruct(plan) == source


def test_sweep_preserves_explicit_fallback_and_command_arguments(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    (base / "main.tex").write_text(SOURCE, encoding="utf-8")
    parsed = parse_base(base, "main.tex")
    para, cell, other = parsed.chunk_rows
    for r, code in ((para, "validate"), (cell, "env_judge")):
        r.update(status="fallback_orig", translation=r["src_text"], error_code=code)
    text = r"\href{This is an important long link which must remain unchanged}{链接}"
    other.update(status="ok", translation=text)
    sweep = _Sweep()
    result = asyncio.run(
        compile_and_align_revision(
            base_dir=base,
            work_dir=tmp_path,
            rev=1,
            main_rel="main.tex",
            scans=parsed.scans,
            chunk_rows=parsed.chunk_rows,
            translations={other["chunk_id"]: text},
            config=RunConfig(
                work_dir=tmp_path,
                engine_factory=RecordingEngine,
                compile_en=False,
                resid_sweep=True,
                logfix_on=False,
                fixloop_on=False,
            ),
            translator=sweep,
        )
    )
    assert not sweep.calls
    assert result.stats["effective_rows"] == parsed.chunk_rows
    assert result.artifacts
    assert (
        result.artifacts.build_dir / "revision.json"
        not in result.artifacts.files.values()
    )
    with ZipFile(result.artifacts.zh_src_zip) as archive:
        assert "revision.json" not in archive.namelist()
