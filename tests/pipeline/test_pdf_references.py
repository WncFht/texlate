"""双语引用必须绑定本趟编译和实际交付的 PDF。"""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from texlate.compile.align.references import pair_labels, read_labels
from texlate.compile.engine import XelatexEngine
from texlate.core.fs import sha256_file
from texlate.pipeline.config import PipelineCallbacks
from texlate.pipeline.tex.artifacts import build_dual_and_seqpos, zip_zh_sources
from texlate.pipeline.tex.pdf_refs import copy_build_pdf, pdf_labels


def test_aux_requires_unique_key_and_destination(tmp_path: Path) -> None:
    aux = tmp_path / "main.aux"
    aux.write_text(r"""
\newlabel{fig:x}{{1}{3}{Caption {x} \{y}{figure.1}{}}
\newlabel{fig:x@cref}{{[figure][1][]1}{[1][]3}}
\newlabel{fig:y}{{2}{3}{}{figure.2}{}}
\newlabel{fig:alias}{{2}{3}{}{figure.2}{}}
\newlabel{eq:x}{{1}{4}{}{equation.1}{}}
\newlabel{eq:x}{{2}{4}{}{equation.2}{}}
\bibcite{ref}{{12}{2010}{{A}}{{A}}}
\bibcite{dup}{1}
\bibcite{dup}{1}
""")
    labels = read_labels(aux)
    assert labels == {"figure.1": "fig:x", "cite.ref": "ref"}
    assert pair_labels(labels, {"table.1": "fig:x", "cite.ref": "ref"}) == {
        "cite.ref": "cite.ref"
    }
    assert not pair_labels(labels, {"figure.1": "fig:x", "figure.2": "fig:x"})
    aux.write_text(aux.read_text() + r"\@input{chapter.aux}")
    assert not read_labels(aux)


def test_same_pass_aux_survives_prefetch_cleanup(tmp_path: Path) -> None:
    binary = shutil.which("pdflatex")
    if not binary:
        pytest.skip("pdflatex unavailable")
    source = tmp_path / "source"
    source.mkdir()
    main = source / "main.tex"
    main.write_text(r"""\documentclass{article}
\usepackage{hyperref}
\begin{document}
\section{Alpha}\label{a} See \ref{a}. See \ref{a}.
\end{document}""")
    engine = XelatexEngine(binary=binary)
    result = engine.compile(source, "main.tex")
    assert result.pdf
    assert result.reference_aux()
    prefetched = source / "en.pdf"
    copy_build_pdf(result.pdf, prefetched, result)
    en, zh = tmp_path / "en.pdf", tmp_path / "zh.pdf"
    copy_build_pdf(prefetched, en)
    copy_build_pdf(result.pdf, zh, result)
    main.write_text(r"\documentclass{article}\nofiles\begin{document}New\end{document}")
    stale = engine.compile(source, "main.tex")
    assert stale.pdf
    assert not stale.reference_aux()
    assert not result.reference_aux()
    with zipfile.ZipFile(zip_zh_sources(source, tmp_path / "zh-src.zip")) as archive:
        assert "main.aux" not in archive.namelist()
    shutil.rmtree(source)
    dual, _ = build_dual_and_seqpos(
        tmp_path,
        en_pdf=en,
        zh_pdf=zh,
        chunk_rows=[],
        scans={},
        zh_dir=tmp_path,
        callbacks=PipelineCallbacks(),
    )
    refs = json.loads(dual.read_text())["alignment"]["references"]
    assert [ref["key"] for ref in refs] == ["a"]
    for side in ("original", "translated"):
        links = refs[0][side]["links"]
        assert [link["page"] for link in links] == [1, 1]
        assert links[0]["rect"] != links[1]["rect"]
    assert pdf_labels(en, sha256_file(en)) == {"section.1": "a"}
    en.write_bytes(b"replaced")
    assert not pdf_labels(en, sha256_file(en))


def test_zip_zh_sources_streams_assets_and_scrubs_tex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zh_dir = tmp_path / "zh"
    (zh_dir / "figs").mkdir(parents=True)
    # 含失衡锚点的 .tex 须经缓冲剥锚；含相同标记字节的非 .tex 资产须原样流式打包。
    (zh_dir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\TLXCB{0}text\\end{document}",
        encoding="utf-8",
    )
    pdf_blob = b"%PDF-1.4\n\x00\xffTLXC\x80\n"
    png_blob = b"\x89PNG\r\n\x1a\n\x00TlxS\xff"
    bib_blob = b"@article{k, note={TLXC TlxS}}\n"
    (zh_dir / "figs" / "fig.pdf").write_bytes(pdf_blob)
    (zh_dir / "figs" / "fig.png").write_bytes(png_blob)
    (zh_dir / "refs.bib").write_bytes(bib_blob)

    real_read_bytes = Path.read_bytes
    read_paths: list[str] = []

    def guarded_read_bytes(self: Path) -> bytes:
        read_paths.append(self.name)
        assert self.suffix.lower() == ".tex", f"non-.tex buffered: {self}"
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    zip_path = zip_zh_sources(zh_dir, tmp_path / "zh-src.zip")
    monkeypatch.undo()

    assert read_paths == ["main.tex"]
    with zipfile.ZipFile(zip_path) as zf:
        assert "TLXCB" not in zf.read("main.tex").decode("utf-8")
        assert zf.read("figs/fig.pdf") == pdf_blob
        assert zf.read("figs/fig.png") == png_blob
        assert zf.read("refs.bib") == bib_blob
