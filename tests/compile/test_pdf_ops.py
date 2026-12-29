"""``compile.align.pdf_ops`` 轻量内容流扫描器单元测试。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    RectangleObject,
    TextStringObject,
)

from texlate.compile.align import pdf_ops

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_PAGE_W = 600.0
_PAGE_H = 800.0
_SEQ_ZERO = 0
_SEQ_ONE = 1
_SEQ_TWO = 2
_NESTED_CHARS = 8
_TJ_CHARS = 10


def _add_font(writer: PdfWriter, *, widths: list[int] | None = None) -> IndirectObject:
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    if widths is not None:
        font[NameObject("/FirstChar")] = NumberObject(65)
        font[NameObject("/LastChar")] = NumberObject(65 + len(widths) - 1)
        font[NameObject("/Widths")] = ArrayObject([NumberObject(w) for w in widths])
    return writer._add_object(font)  # noqa: SLF001


def _add_type0_font(writer: PdfWriter) -> IndirectObject:
    cid = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/CIDFontType2"),
            NameObject("/BaseFont"): NameObject("/FakeCJK"),
            NameObject("/DW"): NumberObject(1000),
            NameObject("/W"): ArrayObject(
                [NumberObject(0x0041), ArrayObject([NumberObject(600)])]
            ),
        }
    )
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type0"),
            NameObject("/BaseFont"): NameObject("/FakeCJK"),
            NameObject("/Encoding"): NameObject("/Identity-H"),
            NameObject("/DescendantFonts"): ArrayObject([writer._add_object(cid)]),  # noqa: SLF001
        }
    )
    return writer._add_object(font)  # noqa: SLF001


def _add_page(
    writer: PdfWriter,
    content: bytes,
    *,
    fonts: dict[str, IndirectObject] | None = None,
    xobjects: dict[str, IndirectObject] | None = None,
    properties: dict[str, DictionaryObject] | None = None,
) -> None:
    page = writer.add_blank_page(width=_PAGE_W, height=_PAGE_H)
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(stream)  # noqa: SLF001
    res = DictionaryObject()
    if fonts:
        res[NameObject("/Font")] = DictionaryObject(
            {NameObject(k): v for k, v in fonts.items()}
        )
    if xobjects:
        res[NameObject("/XObject")] = DictionaryObject(
            {NameObject(k): v for k, v in xobjects.items()}
        )
    if properties:
        res[NameObject("/Properties")] = DictionaryObject(
            {NameObject(k): v for k, v in properties.items()}
        )
    if res:
        page[NameObject("/Resources")] = res


def _write_pdf(path: Path, writer: PdfWriter) -> Path:
    with path.open("wb") as fp:
        writer.write(fp)
    return path


def test_tokenizer_fallbacks_on_nested_parens_and_inline_image() -> None:
    """嵌套未转义括号与内联图像 ``BI`` 必须返回 ``None`` 交由 ``ContentStream`` 回落。"""
    assert pdf_ops._tokenize_content_stream(b"BT (nested (ok) text) Tj ET") is None  # noqa: SLF001
    assert pdf_ops._tokenize_content_stream(b"q BI /W 1 /H 1 ID x EI Q") is None  # noqa: SLF001
    # 已转义括号与行续行仍走快路径
    fast = pdf_ops._tokenize_content_stream(b"BT (esc \\(ok\\) \\\ntxt) Tj ET")  # noqa: SLF001
    assert fast is not None
    assert [op for op, _ in fast] == [b"BT", b"Tj", b"ET"]


def test_scan_pdf_ops_tj_widths_and_properties_resource(tmp_path: Path) -> None:
    """验证 ``TJ`` kerning 推进、``/Properties`` 间接字典与 ``Type0`` 2 字节度量。"""
    writer = PdfWriter()
    f1 = _add_font(writer, widths=[500, 500, 500, 500, 500])
    f2 = _add_type0_font(writer)
    _add_page(
        writer,
        (
            b"BT /F1 10 Tf 1 0 0 1 60 700 Tm "
            b"/TLXC /MC0 BDC [(Hello) -200 (World)] TJ EMC "
            b"0 -20 Td /F2 12 Tf "
            b"/TLXC << /MCID 50001 >> BDC <00414E2D> Tj EMC ET"
        ),
        fonts={"/F1": f1, "/F2": f2},
        properties={
            "/MC0": DictionaryObject({NameObject("/MCID"): NumberObject(50000)})
        },
    )
    pdf = _write_pdf(tmp_path / "tj_type0.pdf", writer)
    excl, marks = pdf_ops.scan_pdf_ops(
        pdf,
        [(_PAGE_W, _PAGE_H)],
        xobj_pages=set(),
        marked_pages={0},
        collect_marks=True,
    )
    assert excl == {}
    assert marks[_SEQ_ZERO][0]["chars"] == _TJ_CHARS
    # 10 chars * 0.55em * 10pt + 200/1000 * 10pt = 57.0pt (宽度来自 /Widths 缺省回落 + kerning)
    _y0, x0, sz0, w0 = marks[_SEQ_ZERO][0]["runs"][0]
    assert abs(x0 - 60.0) < 1e-3  # noqa: PLR2004
    assert abs(sz0 - 10.0) < 1e-3  # noqa: PLR2004
    assert w0 > 50.0  # noqa: PLR2004
    # Type0 2 字节：<0041> (600/1000) + <4E2D> (DW=1000/1000) => 2 字形, 1.6em * 12pt = 19.2pt
    assert marks[_SEQ_ONE][0]["chars"] == 2  # noqa: PLR2004
    _y1, _x1, sz1, w1 = marks[_SEQ_ONE][0]["runs"][0]
    assert abs(sz1 - 12.0) < 1e-3  # noqa: PLR2004
    assert abs(w1 - 19.2) < 1e-3  # noqa: PLR2004


def test_scan_pdf_ops_cross_page_stack_and_form_exclusion(tmp_path: Path) -> None:
    """验证跨页未闭合 ``/TLXC`` 栈续接、嵌套括号单页回落与非 ``/TLXC`` Form 排除盒。"""
    writer = PdfWriter()
    f1 = _add_font(writer)

    fig = DecodedStreamObject()
    fig.set_data(b"0 0 100 100 re f")
    fig[NameObject("/Type")] = NameObject("/XObject")
    fig[NameObject("/Subtype")] = NameObject("/Form")
    fig[NameObject("/BBox")] = RectangleObject([0, 0, 200, 200])
    fig_ref = writer._add_object(fig)  # noqa: SLF001

    # Page 1: emits Form XObject (outside TLXC) + opens TLXC seq 2 without closing EMC
    _add_page(
        writer,
        (
            b"q 1 0 0 1 100 400 cm /Fig1 Do Q "
            b"BT /F1 10 Tf 1 0 0 1 72 700 Tm "
            b"/TLXC << /MCID 50002 >> BDC (Ab(cd)ef) Tj ET"
        ),
        fonts={"/F1": f1},
        xobjects={"/Fig1": fig_ref},
    )
    # Page 2: NOT in marked_pages, yet inherits open seq_stack from Page 1
    _add_page(
        writer,
        b"BT /F1 10 Tf 1 0 0 1 72 720 Tm (Cont) Tj EMC ET",
        fonts={"/F1": f1},
    )
    pdf = _write_pdf(tmp_path / "cross_form.pdf", writer)
    excl, marks = pdf_ops.scan_pdf_ops(
        pdf,
        [(_PAGE_W, _PAGE_H)] * 2,
        xobj_pages={0},
        marked_pages={0},
        collect_marks=True,
    )
    assert 0 in excl
    bx0, by0, bx1, by1 = excl[0][0]
    assert abs(bx0 - 100.0 / _PAGE_W) < 1e-3  # noqa: PLR2004
    assert abs(bx1 - 300.0 / _PAGE_W) < 1e-3  # noqa: PLR2004
    assert abs(by0 - (1.0 - 600.0 / _PAGE_H)) < 1e-3  # noqa: PLR2004
    assert abs(by1 - (1.0 - 400.0 / _PAGE_H)) < 1e-3  # noqa: PLR2004

    assert len(marks[_SEQ_TWO]) == 2  # noqa: PLR2004
    assert marks[_SEQ_TWO][0]["page"] == 1
    assert marks[_SEQ_TWO][0]["chars"] == _NESTED_CHARS
    assert marks[_SEQ_TWO][1]["page"] == 2  # noqa: PLR2004
    assert marks[_SEQ_TWO][1]["chars"] == 4  # noqa: PLR2004


def test_collect_marks_false_keeps_marks_empty(tmp_path: Path) -> None:
    """``collect_marks=False`` 时扫描含 ``/TLXC`` 页面不得写入 ``marks`` 或推入 seq。"""
    writer = PdfWriter()
    f1 = _add_font(writer)
    fig = DecodedStreamObject()
    fig.set_data(b"0 0 100 100 re f")
    fig[NameObject("/Type")] = NameObject("/XObject")
    fig[NameObject("/Subtype")] = NameObject("/Form")
    fig[NameObject("/BBox")] = RectangleObject([0, 0, 200, 200])
    fig_ref = writer._add_object(fig)  # noqa: SLF001
    _add_page(
        writer,
        (
            b"BT /F1 10 Tf 1 0 0 1 72 700 Tm "
            b"/TLXC << /MCID 50000 >> BDC (Hello) Tj ET "
            b"q 1 0 0 1 100 400 cm /Fig1 Do Q"
        ),
        fonts={"/F1": f1},
        xobjects={"/Fig1": fig_ref},
    )
    pdf = _write_pdf(tmp_path / "no_collect.pdf", writer)
    excl, marks = pdf_ops.scan_pdf_ops(
        pdf,
        [(_PAGE_W, _PAGE_H)],
        xobj_pages={0},
        marked_pages=set(),
        collect_marks=False,
    )
    assert marks == {}
    assert 0 in excl


def test_scan_pdf_ops_restores_seq_stack_on_page_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单页遍历中途抛错时必须回滚 ``seq_stack``，防止未闭合标记泄漏到后续页。"""
    writer = PdfWriter()
    f1 = _add_font(writer)
    _add_page(
        writer,
        b"BT /F1 10 Tf 1 0 0 1 72 700 Tm /TLXC << /MCID 50000 >> BDC (Boom) Tj ET",
        fonts={"/F1": f1},
    )
    _add_page(
        writer,
        b"BT /F1 10 Tf 1 0 0 1 72 700 Tm (CleanPage) Tj ET",
        fonts={"/F1": f1},
    )
    pdf = _write_pdf(tmp_path / "exc_restore.pdf", writer)
    orig_walk = pdf_ops._walk_stream  # noqa: SLF001

    def _boom_on_p1(
        ctx: pdf_ops._WalkCtx,
        content_obj: object,
        resources: object,
        init_ctm: pdf_ops.Mat6,
        *,
        depth: int = 0,
    ) -> None:
        if ctx.page_num == 1:
            ctx.seq_stack.append(_SEQ_ZERO)
            raise RuntimeError
        orig_walk(ctx, content_obj, resources, init_ctm, depth=depth)

    monkeypatch.setattr(pdf_ops, "_walk_stream", _boom_on_p1)
    _excl, marks = pdf_ops.scan_pdf_ops(
        pdf,
        [(_PAGE_W, _PAGE_H)] * 2,
        xobj_pages=set(),
        marked_pages={0, 1},
        collect_marks=True,
    )
    assert marks == {}


def test_scan_pdf_ops_form_unbalanced_bdc_does_not_leak(tmp_path: Path) -> None:
    """Form XObject 内未闭合 ``BDC`` 不得污染外层流 ``seq_stack``。"""
    writer = PdfWriter()
    f1 = _add_font(writer)
    form = DecodedStreamObject()
    form.set_data(
        b"BT /F1 10 Tf 1 0 0 1 10 10 Tm /TLXC << /MCID 50001 >> BDC (InForm) Tj ET"
    )
    form[NameObject("/Type")] = NameObject("/XObject")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/BBox")] = RectangleObject([0, 0, 100, 100])
    form[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): f1})}
    )
    form_ref = writer._add_object(form)  # noqa: SLF001
    _add_page(
        writer,
        (b"/Form1 Do BT /F1 10 Tf 1 0 0 1 72 700 Tm (Outside) Tj ET"),
        fonts={"/F1": f1},
        xobjects={"/Form1": form_ref},
    )
    pdf = _write_pdf(tmp_path / "form_unbalanced.pdf", writer)
    _excl, marks = pdf_ops.scan_pdf_ops(
        pdf,
        [(_PAGE_W, _PAGE_H)],
        xobj_pages=set(),
        marked_pages={0},
        collect_marks=True,
    )
    assert len(marks[_SEQ_ONE]) == 1
    assert marks[_SEQ_ONE][0]["chars"] == len("InForm")


def test_pdf_ops_operand_bytes_type0_fallback_mcid_deref_and_unclosed_container() -> (
    None
):
    """覆盖 ``original_bytes``、``/Type0`` 异常回退、间接 ``/MCID`` 与未闭合容器。"""
    # 1) original_bytes 优先于 latin1 编码
    tso = TextStringObject("中")
    tso._original_bytes = b"\xfe\xff\x4e\x2d"  # noqa: SLF001
    assert pdf_ops._operand_bytes(tso) == b"\xfe\xff\x4e\x2d"  # noqa: SLF001

    # 2) /Type0 解析异常回退为 two_byte=True, default_w=1.0
    bad_cid = DictionaryObject({NameObject("/W"): ArrayObject([NameObject("/bad")])})
    bad_type0 = DictionaryObject(
        {
            NameObject("/Subtype"): NameObject("/Type0"),
            NameObject("/DescendantFonts"): ArrayObject([bad_cid]),
        }
    )
    fm = pdf_ops._parse_font_metrics(bad_type0, {})  # noqa: SLF001
    assert fm.two_byte is True
    assert fm.default_w == 1.0

    # 3) 间接 /MCID 需 deref 后再解析
    writer = PdfWriter()
    mcid_ref = writer._add_object(NumberObject(50007))  # noqa: SLF001
    props = DictionaryObject({NameObject("/MCID"): mcid_ref})
    assert pdf_ops._bdc_seq([NameObject("/TLXC"), props]) == 7  # noqa: SLF001, PLR2004

    # 4) 未闭合 [ 或 << 返回 None 触发 ContentStream 回落
    assert pdf_ops._tokenize_content_stream(b"[(abc) -100") is None  # noqa: SLF001
    assert pdf_ops._tokenize_content_stream(b"/TLXC << /MCID 50000") is None  # noqa: SLF001


def test_transform_form_bbox_rotates_both_axes_consistently() -> None:
    """``_transform_form_bbox`` 在 0/90/180/270° 下同步旋转 ``x`` 与 ``y`` 轴并校验退化框。"""
    import pytest  # noqa: PLC0415

    # crop=(0,0,100,200), box: u in [0.1, 0.3], v in [0.2, 0.6]
    crop = (0.0, 0.0, 100.0, 200.0)
    bbox = (10.0, 40.0, 30.0, 120.0)
    ident = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    expected = {
        0: (0.1, 0.4, 0.3, 0.8),
        90: (0.2, 0.1, 0.6, 0.3),
        180: (0.7, 0.2, 0.9, 0.6),
        270: (0.4, 0.7, 0.8, 0.9),
    }
    for rot, exp in expected.items():
        got = pdf_ops._transform_form_bbox(bbox, ident, ident, crop, rotation=rot)  # noqa: SLF001
        assert got is not None
        assert got == pytest.approx(exp)

    # 旋转后零宽/零高退化框须返回 None（含 90° 下 PDF y 轴退化）
    assert (
        pdf_ops._transform_form_bbox(  # noqa: SLF001
            (10.0, 40.0, 30.0, 40.0), ident, ident, crop, rotation=90
        )
        is None
    )
