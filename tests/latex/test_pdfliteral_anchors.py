"""Phase 2 锚点（``pdfliteral`` / ``xdvipdfmx``）+ ``reconstruct_with_spans`` + ``align_for_build`` 测试。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from texlate.compile.align import SEQPOS_CACHE_VERSION, align_for_build
from texlate.latex.api import parse_tex
from texlate.latex.reconstruct import (
    SEQ_MARK_BASE,
    SEQ_MARK_OPEN_RX,
    SEQ_MARK_RX,
    _pending_arg,
    _wrap_seq_mark,
    emit_anchor,
    reconstruct,
    reconstruct_with_spans,
    seq_mark_issues,
    strip_seq_marks,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_emit_anchor_engine_agnostic() -> None:
    """锚点发射引擎无关，统一产出 ``\\TLXCB{mcid}`` 与 ``\\TLXCE{}``。"""
    o_tok, c_tok = emit_anchor(7)
    assert o_tok == f"\\TLXCB{{{SEQ_MARK_BASE + 7}}}"
    assert c_tok == "\\TLXCE{}"


def test_tlxc_regexes_lint_and_strip() -> None:
    o0, c0 = emit_anchor(0)
    o1, c1 = emit_anchor(1)
    doc = f"\\leavevmode{o0}第一段{c0}\n\n{o1}第二段{c1}"
    assert SEQ_MARK_OPEN_RX.findall(doc) == [
        str(SEQ_MARK_BASE),
        str(SEQ_MARK_BASE + 1),
    ]
    assert seq_mark_issues(doc) == []
    assert strip_seq_marks(doc) == "第一段\n\n第二段"
    expected_marks = 4
    assert len(SEQ_MARK_RX.findall(doc)) == expected_marks

    # 失衡与重复 MCID 诊断同样覆盖引擎无关宏
    assert seq_mark_issues(f"{o0}A{o0}B{c0}") == [
        "bdc=2 emc=1",
        f"dup_mcid={SEQ_MARK_BASE}",
    ]


def test_pending_arg_strips_tlxce_tail_for_href() -> None:
    """高危防回归：``\\href{url}\\TLXCE{}`` 后紧接 ``{text}`` 必须挪进 arg2。"""
    prev_out = r"\href{https://example.com}\TLXCE{}"
    pend = _pending_arg(prev_out)
    assert pend is not None
    assert pend[0] == "text"

    wrapped = _wrap_seq_mark(
        "{click here}",
        3,
        prev_out,
        arg_zone=False,
    )
    o3, c3 = emit_anchor(3)
    assert wrapped == f"{{{o3}click here}}{c3}"


def test_reconstruct_tlxc_end_to_end() -> None:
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
    assert (
        "\\leavevmode\\TLXCB{50000}\\TlxSB{1}第一段关于量子力学。\\TlxSE{}\\TLXCE{}"
        in out
    )
    assert (
        "\\leavevmode\\TLXCB{50001}\\TlxSB{1001}第二段关于相对论。\\TlxSE{}\\TLXCE{}"
        in out
    )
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
    # Identity
    txt_id, spans_id = reconstruct_with_spans(res, None)
    assert txt_id == reconstruct(res, None)
    assert len(spans_id) == len(res.chunks)
    for c in res.chunks:
        s, e = spans_id[c.id]
        assert txt_id[s:e] == c.content

    # Translated (including cjk_glue_fix trigger \emph中文 -> \emph 中文)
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
    # 标题之间的修正先插空格、再删花括号，偏移量向两个方向变化。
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


def _make_simple_pdf(path: Path, text: str, *, seq: int | None = None) -> Path:
    w = PdfWriter()
    page = w.add_blank_page(width=612, height=792)
    ops = ["BT", "/F1 12 Tf", "72 700 Td"]
    if seq is not None:
        ops.append(f"/TLXC << /MCID {SEQ_MARK_BASE + seq} >> BDC")
    ops.append(f"({text}) Tj")
    if seq is not None:
        ops.append("EMC")
    ops.append("ET")
    stream = DecodedStreamObject()
    stream.set_data(" ".join(ops).encode())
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
    en_pdf = _make_simple_pdf(tmp_path / "en.pdf", "Hello world paragraph", seq=0)
    zh_pdf = _make_simple_pdf(tmp_path / "zh.pdf", "Hello world translated", seq=0)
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

    orig = asm._compute_alignment  # noqa: SLF001

    def _spy(*args: object, **kwargs: object) -> tuple[dict[str, object], object]:
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(asm, "_compute_alignment", _spy)

    # First call computes & writes sha256-fingerprinted cache
    sp1 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert sp1 is not None
    assert "0" in sp1.seqpos
    assert sp1.sentmap_path is not None
    assert sp1.sentmap_path.is_file()
    assert sp1.sentmap_sha256
    assert calls == 1
    cached_doc = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached_doc["v"] == SEQPOS_CACHE_VERSION
    assert cached_doc["sentmap_sha256"] == sp1.sentmap_sha256
    assert set(cached_doc["fingerprint"]) == {
        "v",
        "en_sha256",
        "zh_sha256",
        "dual_sha256",
        "geometry",
    }

    # Second call hits cache without recomputing
    sp2 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert sp2 is not None
    assert sp2.seqpos == sp1.seqpos
    assert sp2.sentmap_sha256 == sp1.sentmap_sha256
    assert calls == 1

    # Deleting sentmap.json triggers recompute even when seqpos.json matches
    sp1.sentmap_path.unlink()
    sp2b = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert sp2b is not None
    assert sp2b.sentmap_path is not None
    assert sp2b.sentmap_path.is_file()
    assert calls == 2  # noqa: PLR2004

    # Modifying zh_pdf invalidates cache by sha256 (even if mtime wasn't bumped)
    _make_simple_pdf(zh_pdf, "Hello world updated text", seq=0)
    sp3 = align_for_build(en_pdf, zh_pdf, dual_path, cache_path, dual=dual)
    assert sp3 is not None
    expected_recompute_calls = 3
    assert calls == expected_recompute_calls
