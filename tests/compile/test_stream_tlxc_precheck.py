"""``compile.align.stream`` 页面/Form XObject ``b"/TLXC"`` 预检回归测试。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pymupdf
import pypdf
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    RectangleObject,
)

from texlate.compile.align import pdf_ops as pdf_ops_mod
from texlate.compile.align import stream as stream_mod

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_DIRECT_SEQ = 3
_DIRECT_PAGE = 2
_FOREIGN_SEQ = 9
_NESTED_SEQ = 7
_BROKEN_XREF = 42


def _make_helvetica_font(writer: PdfWriter) -> IndirectObject:
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    return writer._add_object(font)  # noqa: SLF001


def _add_page(
    writer: PdfWriter,
    content_bytes: bytes,
    *,
    font_ref: IndirectObject | None = None,
    xobjects: dict[str, IndirectObject] | None = None,
    compress: bool = False,
) -> PageObject:
    page = writer.add_blank_page(width=612, height=792)
    content = DecodedStreamObject()
    content.set_data(content_bytes)
    if compress:
        content = content.flate_encode()
    page[NameObject("/Contents")] = writer._add_object(content)  # noqa: SLF001
    resources = DictionaryObject()
    if font_ref is not None:
        resources[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font_ref})
    if xobjects:
        resources[NameObject("/XObject")] = DictionaryObject(
            {NameObject(k): v for k, v in xobjects.items()}
        )
    if resources:
        page[NameObject("/Resources")] = resources
    return page


def _add_form_xobj(
    writer: PdfWriter,
    content_bytes: bytes,
    *,
    font_ref: IndirectObject | None = None,
    xobjects: dict[str, IndirectObject] | None = None,
    compress: bool = False,
) -> IndirectObject:
    form = DecodedStreamObject()
    form.set_data(content_bytes)
    form[NameObject("/Type")] = NameObject("/XObject")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/BBox")] = RectangleObject([0, 0, 612, 792])
    resources = DictionaryObject()
    if font_ref is not None:
        resources[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font_ref})
    if xobjects:
        resources[NameObject("/XObject")] = DictionaryObject(
            {NameObject(k): v for k, v in xobjects.items()}
        )
    if resources:
        form[NameObject("/Resources")] = resources
    if compress:
        form = form.flate_encode()
    return writer._add_object(form)  # noqa: SLF001


def _write_pdf(path: Path, writer: PdfWriter) -> Path:
    with path.open("wb") as fp:
        writer.write(fp)
    return path


def test_unmarked_page_skips_extract_text_and_marked_page_extracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 ``/TLXC`` 的页面跳过 ``extract_text``；直连 ``/Contents`` 含 ``/TLXC`` 页准确提取。"""
    writer = PdfWriter()
    font_ref = _make_helvetica_font(writer)
    # Page 1 (idx 0): unmarked
    _add_page(
        writer,
        b"BT /F1 12 Tf 1 0 0 1 72 720 Tm (PlainUnmarkedPage) Tj ET",
        font_ref=font_ref,
    )
    # Page 2 (idx 1): marked directly in /Contents
    _add_page(
        writer,
        b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
        b"/TLXC << /MCID 50003 >> BDC (DirectMarkedAnchor) Tj 0 -14 Td EMC ET",
        font_ref=font_ref,
        compress=True,
    )
    # Page 3 (idx 2): foreign MCID only (not /TLXC)
    _add_page(
        writer,
        b"BT /F1 12 Tf 1 0 0 1 72 680 Tm "
        b"/P << /MCID 50009 >> BDC (ForeignOnly) Tj 0 0 Td EMC ET",
        font_ref=font_ref,
    )
    pdf = _write_pdf(tmp_path / "mixed.pdf", writer)

    called_pages: list[str] = []
    orig_walk = pdf_ops_mod._walk_page_stream  # noqa: SLF001

    def spy_walk(
        state: object,
        page: object,
        page_num: int,
        *args: object,
        **kwargs: object,
    ) -> list[tuple[float, float, float, float]]:
        called_pages.append(f"p{page_num}")
        return orig_walk(state, page, page_num, *args, **kwargs)  # type: ignore[arg-type]

    def fail_extract(*_args: object, **_kwargs: object) -> str:
        msg = "PageObject.extract_text should not be called by lightweight scanner"
        raise AssertionError(msg)

    monkeypatch.setattr(pdf_ops_mod, "_walk_page_stream", spy_walk)
    monkeypatch.setattr(PageObject, "extract_text", fail_extract)

    # 1) Direct _marks_layer (pypdf raw-stream pre-check path)
    marks_direct = stream_mod._marks_layer(  # noqa: SLF001
        pdf, [(612.0, 792.0)] * 3
    )
    assert called_pages == ["p2"]
    assert _DIRECT_SEQ in marks_direct
    assert marks_direct[_DIRECT_SEQ][0]["page"] == _DIRECT_PAGE
    assert marks_direct[_DIRECT_SEQ][0]["fraction"] is not None
    assert marks_direct[_DIRECT_SEQ][0]["chars"] > 0

    # 2) Full _char_stream (fitz pre-check path + text geom backfill)
    called_pages.clear()
    cs_full = stream_mod._char_stream(  # noqa: SLF001
        pdf, collect_marks=True
    )
    text_stream, marks_full = cs_full.text, cs_full.marks
    assert called_pages == ["p2"]
    assert "plainunmarkedpage" in text_stream
    assert "directmarkedanchor" in text_stream
    assert _DIRECT_SEQ in marks_full
    assert _FOREIGN_SEQ not in marks_full
    assert marks_full[_DIRECT_SEQ][0]["page"] == _DIRECT_PAGE
    assert "directmarkedanchor" in marks_full[_DIRECT_SEQ][0]["text"]


def test_nested_form_xobject_tlxc_is_not_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/TLXC`` 仅存在于嵌套 Form XObject（``/Subtype /Form``）内时不得跳过且准确提取。"""
    writer = PdfWriter()
    font_ref = _make_helvetica_font(writer)
    inner_ref = _add_form_xobj(
        writer,
        b"BT /F1 12 Tf 1 0 0 1 72 700 Tm "
        b"/TLXC << /MCID 50007 >> BDC (NestedFormAnchor) Tj 0 -14 Td EMC ET",
        font_ref=font_ref,
        compress=True,
    )
    outer_ref = _add_form_xobj(
        writer,
        b"q /Inner Do Q",
        xobjects={"/Inner": inner_ref},
    )
    # Page 1: direct /Contents only invokes /Outer
    _add_page(writer, b"q /Outer Do Q", xobjects={"/Outer": outer_ref})
    # Page 2: unmarked page for contrast
    _add_page(
        writer,
        b"BT /F1 12 Tf 1 0 0 1 72 720 Tm (NoMarkerHere) Tj ET",
        font_ref=font_ref,
    )
    pdf = _write_pdf(tmp_path / "nested_form.pdf", writer)

    # Pre-check helpers directly
    reader = PdfReader(str(pdf))
    assert stream_mod._page_has_tlxc_marker(reader.pages[0]) is True  # noqa: SLF001
    assert stream_mod._page_has_tlxc_marker(reader.pages[1]) is False  # noqa: SLF001

    with pymupdf.open(str(pdf)) as doc:
        cache: dict[int, bool] = {}
        assert (
            stream_mod._page_has_tlxc_marker(  # noqa: SLF001
                reader.pages[0], fitz_doc=doc, page_idx=0, _xobj_cache=cache
            )
            is True
        )
        assert (
            stream_mod._page_has_tlxc_marker(  # noqa: SLF001
                reader.pages[1], fitz_doc=doc, page_idx=1, _xobj_cache=cache
            )
            is False
        )

    called_pages: list[int] = []
    orig_walk = pdf_ops_mod._walk_page_stream  # noqa: SLF001

    def spy_walk(
        state: object,
        page: object,
        page_num: int,
        *args: object,
        **kwargs: object,
    ) -> list[tuple[float, float, float, float]]:
        called_pages.append(page_num)
        return orig_walk(state, page, page_num, *args, **kwargs)  # type: ignore[arg-type]

    def fail_extract(*_args: object, **_kwargs: object) -> str:
        msg = "PageObject.extract_text should not be called by lightweight scanner"
        raise AssertionError(msg)

    monkeypatch.setattr(pdf_ops_mod, "_walk_page_stream", spy_walk)
    monkeypatch.setattr(PageObject, "extract_text", fail_extract)

    marks_direct = stream_mod._marks_layer(  # noqa: SLF001
        pdf, [(612.0, 792.0)] * 2
    )
    assert called_pages == [1]
    assert _NESTED_SEQ in marks_direct
    assert marks_direct[_NESTED_SEQ][0]["page"] == 1
    assert marks_direct[_NESTED_SEQ][0]["fraction"] is not None
    assert marks_direct[_NESTED_SEQ][0]["chars"] > 0

    called_pages.clear()
    cs_full = stream_mod._char_stream(  # noqa: SLF001
        pdf, collect_marks=True
    )
    marks_full = cs_full.marks
    assert called_pages == [1]
    assert _NESTED_SEQ in marks_full
    assert marks_full[_NESTED_SEQ][0]["page"] == 1
    assert "nestedformanchor" in marks_full[_NESTED_SEQ][0]["text"]


def test_pdf_without_any_tlxc_skips_pdf_reader_entirely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """整篇 PDF 无任何 ``/TLXC`` 时完全跳过 ``pypdf.PdfReader``，仍由 pymupdf 正常抽文本。"""
    writer = PdfWriter()
    font_ref = _make_helvetica_font(writer)
    # Include an image XObject and array /Contents to cover real-world unmarked pages
    img = DecodedStreamObject()
    img.set_data(b"\xff\x00\x00")
    img[NameObject("/Type")] = NameObject("/XObject")
    img[NameObject("/Subtype")] = NameObject("/Image")
    img[NameObject("/Width")] = NumberObject(1)
    img[NameObject("/Height")] = NumberObject(1)
    img[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
    img[NameObject("/BitsPerComponent")] = NumberObject(8)
    img_ref = writer._add_object(img)  # noqa: SLF001

    page = writer.add_blank_page(width=612, height=792)
    s1 = DecodedStreamObject()
    s1.set_data(b"q /Im1 Do Q\n")
    s2 = DecodedStreamObject()
    s2.set_data(b"BT /F1 12 Tf 1 0 0 1 72 720 Tm (HelloCleanWorld) Tj ET")
    page[NameObject("/Contents")] = ArrayObject(
        [writer._add_object(s1), writer._add_object(s2)]  # noqa: SLF001
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            NameObject("/XObject"): DictionaryObject({NameObject("/Im1"): img_ref}),
        }
    )
    pdf = _write_pdf(tmp_path / "clean.pdf", writer)

    def fail_reader(*_args: object, **_kwargs: object) -> object:
        msg = "pypdf.PdfReader should not be called when zero pages contain /TLXC"
        raise AssertionError(msg)

    monkeypatch.setattr(pypdf, "PdfReader", fail_reader)

    cs = stream_mod._char_stream(  # noqa: SLF001
        pdf, collect_marks=True
    )
    text_stream, bounds, marks = cs.text, cs.bounds, cs.marks
    assert "hellocleanworld" in text_stream
    assert bounds
    assert marks == {}


def test_corrupt_xobject_stream_conservatively_returns_true() -> None:
    """损坏/不可读的 XObject 流必须保守返回 ``True``（宁可多扫、绝不漏标）。"""

    # 1) pypdf path: Form XObject whose get_data() raises
    class _BrokenStream(dict[str, Any]):
        indirect_reference = None

        def get_data(self) -> bytes:
            msg = "corrupt FlateDecode stream"
            raise ValueError(msg)

    broken_form = _BrokenStream({"/Subtype": "/Form"})
    fake_page_err = {
        "/Contents": None,
        "/Resources": {"/XObject": {"/Fm1": broken_form}},
    }
    assert stream_mod._page_has_tlxc_marker(fake_page_err) is True  # noqa: SLF001

    # 2) pypdf path: dangling XObject reference resolving to None
    class _DanglingRef:
        indirect_reference = None

        def get_object(self) -> None:
            return None

    fake_page_none = {
        "/Contents": None,
        "/Resources": {"/XObject": {"/Fm1": _DanglingRef()}},
    }
    assert stream_mod._page_has_tlxc_marker(fake_page_none) is True  # noqa: SLF001

    # 3) fitz path: xref_stream raises or returns None
    class _FakeFitzPage:
        def read_contents(self) -> bytes:
            return b"q /Fm1 Do Q"

        def get_xobjects(self) -> list[tuple[int, str, int, tuple[float, ...]]]:
            return [(42, "Fm1", 0, (0.0, 0.0, 100.0, 100.0))]

    class _RaisingDoc:
        def __getitem__(self, _idx: int) -> _FakeFitzPage:
            return _FakeFitzPage()

        def xref_stream(self, _xref: int) -> bytes:
            msg = "bad xref"
            raise ValueError(msg)

    class _NoneStreamDoc:
        def __getitem__(self, _idx: int) -> _FakeFitzPage:
            return _FakeFitzPage()

        def xref_stream(self, _xref: int) -> None:
            return None

    cache: dict[int, bool] = {}
    assert (
        stream_mod._page_has_tlxc_marker(  # noqa: SLF001
            {}, fitz_doc=_RaisingDoc(), page_idx=0, _xobj_cache=cache
        )
        is True
    )
    assert (
        stream_mod._page_has_tlxc_marker(  # noqa: SLF001
            {}, fitz_doc=_NoneStreamDoc(), page_idx=0, _xobj_cache=cache
        )
        is True
    )
    # Corrupt/unreadable xref must not be cached as False
    assert _BROKEN_XREF not in cache


def test_cyclic_form_xobjects_terminate_cleanly(tmp_path: Path) -> None:
    """循环引用的 Form XObject（A -> B -> A）安全终止且无递归溢出。"""
    writer = PdfWriter()
    form_a = DecodedStreamObject()
    form_a.set_data(b"q /B Do Q")
    form_a[NameObject("/Type")] = NameObject("/XObject")
    form_a[NameObject("/Subtype")] = NameObject("/Form")
    form_a[NameObject("/BBox")] = RectangleObject([0, 0, 612, 792])
    a_ref = writer._add_object(form_a)  # noqa: SLF001

    form_b = _add_form_xobj(writer, b"q /A Do Q", xobjects={"/A": a_ref})
    form_a[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/B"): form_b})}
    )
    _add_page(writer, b"q /A Do Q", xobjects={"/A": a_ref})
    pdf = _write_pdf(tmp_path / "cycle.pdf", writer)

    reader = PdfReader(str(pdf))
    assert stream_mod._page_has_tlxc_marker(reader.pages[0]) is False  # noqa: SLF001
    with pymupdf.open(str(pdf)) as doc:
        assert (
            stream_mod._page_has_tlxc_marker(  # noqa: SLF001
                reader.pages[0], fitz_doc=doc, page_idx=0, _xobj_cache={}
            )
            is False
        )
