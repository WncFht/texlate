"""双语引用必须绑定本趟编译和实际交付的 PDF。"""

from __future__ import annotations

import json
import shutil
import zipfile
from typing import TYPE_CHECKING

import pytest

from texlate.compile.align.references import pair_labels, read_labels
from texlate.compile.engine import XelatexEngine
from texlate.core.fs import sha256_file
from texlate.pipeline.config import PipelineCallbacks
from texlate.pipeline.tex.artifacts import build_dual_and_seqpos, zip_zh_sources
from texlate.pipeline.tex.pdf_refs import copy_build_pdf, pdf_labels

if TYPE_CHECKING:
    from pathlib import Path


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
