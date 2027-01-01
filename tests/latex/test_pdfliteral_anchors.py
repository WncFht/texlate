"""``geomap v2`` 锚点 + ``reconstruct_with_spans`` + ``align_for_build`` 缓存指纹测试。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from texlate.compile.align import SEQPOS_CACHE_VERSION, align_for_build
from texlate.latex.api import parse_tex
from texlate.latex.reconstruct import (
    reconstruct,
    reconstruct_with_spans,
    seq_mark_issues,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_reconstruct_tlxs_end_to_end_without_tlxc() -> None:
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "First paragraph about quantum mechanics.\n\n"
        "Second paragraph about relativity.\n"
        "\\end{document}\n"
    )
    res = parse_tex(src)
    trans = {0: "第一段关于量子力学。", 1: "第二段关于相对论。"}
    out = reconstruct(res, trans, mark_seq0=0)
    assert "\\TlxSB{1}第一段关于量子力学。\\TlxSE{}" in out
    assert "\\TlxSB{1001}第二段关于相对论。\\TlxSE{}" in out
    assert "\\TLXCB" not in out
    assert "\\TLXCE" not in out
    assert "\\special{pdf:code" not in out
    assert "\\pdfliteral" not in out
    assert seq_mark_issues(out) == []


def test_reconstruct_with_spans_exact_alignment() -> None:
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "Alpha paragraph text here.\n\n"
        "Beta paragraph text here.\n"
        "\\end{document}\n"
    )
    res = parse_tex(src)
    txt_id, spans_id = reconstruct_with_spans(res, None)
    assert txt_id == reconstruct(res, None)
    assert len(spans_id) == len(res.chunks)
    for c in res.chunks:
        s, e = spans_id[c.id]
        assert txt_id[s:e] == c.content

    trans = {0: r"\emph中文段落一。", 1: "第二个中文段落。"}
    txt_zh, spans_zh = reconstruct_with_spans(res, trans)
    assert txt_zh == reconstruct(res, trans)
    assert len(spans_zh) == len(res.chunks)
    s0, e0 = spans_zh[0]
    s1, e1 = spans_zh[1]
    assert txt_zh[s0:e0] == r"\emph 中文段落一。"
    assert txt_zh[s1:e1] == "第二个中文段落。"


def test_repeated_titles_keep_distinct_spans_after_post_fixes() -> None:
    src = r"""\documentclass{article}
\begin{document}
\section{Alpha}
\LaTeX中文
\section{Beta}
\ref{{mylabel}}
\section{Gamma}
\section{Delta}
\end{document}"""
    res = parse_tex(src)
    trans = dict.fromkeys(range(4), "测试")
    text, spans = reconstruct_with_spans(res, trans, mark_seq0=0)
    assert text == reconstruct(res, trans, mark_seq0=0)
    assert r"\LaTeX 中文" in text
    assert r"\ref{mylabel}" in text
    offset = 0
    for cid in trans:
        start = text.index("测试", offset)
        offset = start + len("测试")
        assert spans[cid] == (start, offset)


def test_caption_span_does_not_match_graphics_filename() -> None:
    src = r"""\documentclass{article}
\begin{document}
\LaTeX中文
\begin{figure}
\includegraphics{Loss_Qwen_MRPC_2.pdf}
\caption{MRPC}
\end{figure}
\end{document}"""
    text, spans = reconstruct_with_spans(parse_tex(src), {0: "MRPC"}, mark_seq0=0)
    start = text.index("MRPC", text.index(r"\caption"))
    assert spans[0] == (start, start + len("MRPC"))


def _make_simple_pdf(path: Path, text: str) -> Path:
    w = PdfWriter()
    page = w.add_blank_page(width=612, height=792)
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = w._add_object(stream)  # noqa: SLF001
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {
                    NameObject("/F1"): DictionaryObject(
                        {
                            NameObject("/Type"): NameObject("/Font"),
                            NameObject("/Subtype"): NameObject("/Type1"),
                            NameObject("/BaseFont"): NameObject("/Helvetica"),
                        }
                    )
                }
            )
        }
    )
    with path.open("wb") as fh:
        w.write(fh)
    return path


def test_align_for_build_sha256_hit_and_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    en_pdf = _make_simple_pdf(tmp_path / "en.pdf", "Hello world paragraph")
    zh_pdf = _make_simple_pdf(tmp_path / "zh.pdf", "Hello world translated")
    dual_path = tmp_path / "dual.json"
    cache_path = tmp_path / "builds" / "rev-1" / "seqpos.json"
    dual = {
        "chunks": [
            {
                "seq": 0,
                "src_file": "main.tex",
                "en": "Hello world paragraph",
                "zh": "Hello world translated",
            }
        ],
        "alignment": {"kind": "pages"},
    }
    dual_path.write_text(json.dumps(dual), encoding="utf-8")

    calls = 0
    from texlate.compile.align import assemble as asm  # noqa: PLC0415

    orig = asm.interpolate_seqpos

    def _spy(*args: object, **kwargs: object) -> dict[str, object]:
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(asm, "interpolate_seqpos", _spy)

    sp1 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert sp1 is not None
    assert "0" in sp1.seqpos
    assert sp1.sentmap_path is None
    assert sp1.sentmap_sha256 is None
    assert calls == 1
    cached_doc = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached_doc["v"] == SEQPOS_CACHE_VERSION
    assert set(cached_doc["fingerprint"]) == {
        "v",
        "en_sha256",
        "zh_sha256",
        "dual_sha256",
    }

    sp2 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert sp2 is not None
    assert sp2.seqpos == sp1.seqpos
    assert calls == 1

    _make_simple_pdf(zh_pdf, "Hello world updated text")
    sp3 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert sp3 is not None
    assert calls == 2  # noqa: PLR2004
