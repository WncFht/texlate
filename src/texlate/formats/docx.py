"""DOCX 双语插译管线（deepcopy ``w:p`` + ``addnext``；正文、表格、文本框与页眉/页脚/脚注/批注全覆盖）。"""

from __future__ import annotations

import logging
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.oxml.parser import parse_xml
from docx.shared import RGBColor
from docx.text.paragraph import Paragraph
from lxml import etree  # ty: ignore[unresolved-import]

from texlate.core.models import ChunkIn

from .common import (
    ApplyCounts,
    ExportOptions,
    ExportReport,
    GlossaryArg,
    UnsupportedFormatError,
    apply_translations,
    arun_export,
    resolve_export_options,
    safe_language,
)
from .filters import (
    is_unit_text,
    job_digest,
    normalize_text,
    sanitize_xml_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from docx.document import Document as DocumentObject
    from docx.opc.part import Part
    from docx.types import ProvidesStoryPart
    from lxml.etree import _Element  # ty: ignore[unresolved-import]

    from texlate.llm.translator import Translator
    from texlate.llm.types import ChunkResult

log = logging.getLogger(__name__)

_PIPELINE_VERSION = "export-docx-2026-10"

#: 含 ``w:p`` 自身：防外层段落 descendant iter 重复计入文本框/sdt 嵌套段落。
_PROTECTED_ANCESTOR = frozenset(
    {
        qn("m:oMath"),
        qn("m:oMathPara"),
        qn("w:fldSimple"),
        qn("w:del"),
        qn("w:moveFrom"),
        qn("w:rt"),
        qn("w:p"),
    }
)

_HIDDEN_PROPS = (qn("w:vanish"), qn("w:specVanish"))
_SKIP_NODE = frozenset({qn("w:instrText"), qn("w:delText")})
_LITERAL_NODE = {
    qn("w:tab"): "\t",
    qn("w:br"): "\n",
    qn("w:cr"): "\n",
    qn("w:noBreakHyphen"): "-",
}
#: ``mc:Fallback`` 与 ``mc:Choice`` 为重复序列化分支，不重复枚举。
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_EXTRA_PART_RE = re.compile(
    r"^/word/(header\d*|footer\d*|footnotes|endnotes|comments)\.xml$"
)
_TOC_STYLE_RE = re.compile(r"(?i)^(toc|tableofcontents|contents)\s*\d*$")


@dataclass
class DocxUnit:
    """一个 DOCX 翻译单元：``p_el`` = 待插译的 ``w:p`` lxml 元素。"""

    job_id: str
    text: str
    p_el: _Element
    part_name: str


# ---------------------------------------------------------------- 文本抽取


def _protected(node: _Element, stop: _Element) -> bool:
    """判断 ``node`` 在 ``stop`` 之下是否处于保护子树或隐藏 run 内。"""
    el = node.getparent()
    while el is not None and el is not stop:
        if el.tag in _PROTECTED_ANCESTOR:
            return True
        if el.tag == qn("w:r"):
            rpr = el.find(qn("w:rPr"))
            if rpr is not None and any(
                (prop_el := rpr.find(prop)) is not None
                and (prop_el.get(qn("w:val")) or "true").lower()
                not in ("0", "false", "off")
                for prop in _HIDDEN_PROPS
            ):
                return True
        el = el.getparent()
    return False


def _para_text(p_el: _Element) -> str:
    """``w:p`` 的送模型文本：只拼非保护 ``w:t``，``w:tab``/``w:br`` 折成空白。"""
    parts: list[str] = []
    for node in p_el.iter():
        tag = node.tag
        if tag in _SKIP_NODE:
            continue
        if tag == qn("w:t"):
            if not _protected(node, p_el):
                parts.append(node.text or "")
        elif tag in _LITERAL_NODE and not _protected(node, p_el):
            parts.append(_LITERAL_NODE[tag])
    return normalize_text("".join(parts))


def _toc_styled(p_el: _Element) -> bool:
    """段落样式是 TOC 系（``w:pPr/w:pStyle @w:val``）——目录项不送模型。"""
    ppr = p_el.find(qn("w:pPr"))
    if ppr is None:
        return False
    style = ppr.find(qn("w:pStyle"))
    if style is None:
        return False
    return bool(_TOC_STYLE_RE.match(style.get(qn("w:val")) or ""))


# ---------------------------------------------------------------- 遍历面


def _part_root(part: Part) -> _Element | None:
    """返回可编辑 lxml 根（未建模的 plain ``Part`` 解析 ``blob`` 后需 ``_commit_part`` 回写）。"""
    element = getattr(part, "_element", None)
    if element is not None:
        return element
    blob = getattr(part, "blob", None)
    if not blob:
        return None
    try:
        return parse_xml(blob)
    except etree.XMLSyntaxError:
        log.warning("DOCX part %s XML 解析失败——该面跳过翻译", part.partname)
        return None


def _commit_part(part: Part, root: _Element) -> None:
    """回写未建模 plain ``Part`` 的 XML 字节（``XmlPart`` 原地修改无需提交）。"""
    if getattr(part, "_element", None) is not None:
        return
    part._blob = etree.tostring(  # noqa: SLF001 -- 裸 part 唯一写回面
        root, xml_declaration=True, encoding="UTF-8", standalone=True
    )


def _in_mc_fallback(p_el: _Element) -> bool:
    """``w:p`` 的祖先链含 ``mc:Fallback``——重复序列化分支，不枚举。"""
    el = p_el.getparent()
    while el is not None:
        if el.tag == _MC_FALLBACK:
            return True
        el = el.getparent()
    return False


def _iter_paras(root: _Element) -> Iterator[_Element]:
    """``root`` 下全部可枚举 ``w:p``——``mc:Fallback`` 副本除外。"""
    for p_el in root.iter(qn("w:p")):
        if _in_mc_fallback(p_el):
            continue
        yield p_el


def _iter_surfaces(
    doc: DocumentObject,
) -> Iterator[tuple[str, _Element, Part | None, _Element | None]]:
    """遍历正文与页眉/页脚/脚注/尾注/批注中的所有可译 ``w:p``。"""
    body = doc.element.body
    if body is None:
        msg = "document.xml 缺少 w:body——不是可翻的 DOCX"
        raise UnsupportedFormatError(msg)
    for p_el in _iter_paras(body):
        yield "/word/document.xml", p_el, None, None
    for part in doc.part.package.parts:
        name = str(part.partname)
        if not _EXTRA_PART_RE.match(name):
            continue
        root = _part_root(part)
        if root is None:
            continue
        for p_el in _iter_paras(root):
            yield name, p_el, part, root


def iter_units(
    doc: DocumentObject,
) -> Iterator[tuple[DocxUnit, Part | None, _Element | None]]:
    """全部翻译单元：``(unit, part_for_commit, part_root)``。"""
    counters: dict[str, int] = {}
    for part_name, p_el, part, root in _iter_surfaces(doc):
        if _toc_styled(p_el):
            continue
        text = _para_text(p_el)
        if not is_unit_text(text):
            continue
        idx = counters.get(part_name, 0)
        counters[part_name] = idx + 1
        yield (
            DocxUnit(
                job_id=f"docx:{part_name}:{idx}:{job_digest(text)}",
                text=text,
                p_el=p_el,
                part_name=part_name,
            ),
            part,
            root,
        )


# ---------------------------------------------------------------- 插译


def _first_rpr(p_el: _Element) -> _Element | None:
    """取首个可见文本 run 的 ``w:rPr``（排除隐藏 run，以免译文随之隐形）。"""
    for t in p_el.iter(qn("w:t")):
        if _protected(t, p_el):
            continue
        r = t.getparent()
        if r is not None and r.tag == qn("w:r"):
            rpr = r.find(qn("w:rPr"))
            if rpr is not None:
                return rpr
    return None


def _east_asia_font(language: str) -> str:
    """按目标语言选择译文 run 的东亚字体（繁中 ``PMingLiU``，简中及默认 ``SimSun``）。"""
    low = (language or "").strip().lower()
    if low.startswith(("zh-tw", "zh-hant")):
        return "PMingLiU"
    return "SimSun"


def insert_after(p_el: _Element, zh_text: str, language: str) -> None:
    """深拷 ``w:p`` 保留 ``w:pPr``，紧接原段后插入译文 run。"""
    zh_text = sanitize_xml_text(zh_text)
    new_ct_p = deepcopy(p_el)
    for child in list(new_ct_p):
        if child.tag != qn("w:pPr"):
            new_ct_p.remove(child)
    # 克隆 sectPr 会在源段后复制出空分节。
    new_ppr = new_ct_p.find(qn("w:pPr"))
    if new_ppr is not None:
        for sect in new_ppr.findall(qn("w:sectPr")):
            new_ppr.remove(sect)
    for attr in (qn("w14:paraId"), qn("w14:textId")):
        new_ct_p.attrib.pop(attr, None)
    p_el.addnext(new_ct_p)
    # detached 段落仅操作 _p，不访问 parent.part。
    para = Paragraph(new_ct_p, cast("ProvidesStoryPart", None))
    run = para.add_run(zh_text)
    src_rpr = _first_rpr(p_el)
    if src_rpr is not None:
        run._r.insert(0, deepcopy(src_rpr))  # noqa: SLF001 -- oxml 内部面即接口
    rpr = run._r.get_or_add_rPr()  # noqa: SLF001 -- oxml 内部面即接口
    rpr.get_or_add_rFonts().set(qn("w:eastAsia"), _east_asia_font(language))
    rpr.get_or_add_color().val = RGBColor(0x55, 0x55, 0x55)
    if language:
        lang = rpr.find(qn("w:lang"))
        if lang is None:
            lang = OxmlElement("w:lang")
            # w:lang 在 rPr schema 序里位于 eastAsianLayout/specVanish/oMath 之前
            rpr.insert_element_before(
                lang, "w:eastAsianLayout", "w:specVanish", "w:oMath"
            )
        lang.set(qn("w:val"), language)
        lang.set(qn("w:eastAsia"), language)


# ---------------------------------------------------------------- 驱动


async def atranslate_docx(  # noqa: PLR0913 -- 兼容既有关键字参数面与 ExportOptions 对象
    src: Path | str,
    dst: Path | str,
    translator: Translator,
    *,
    options: ExportOptions | None = None,
    target_lang: str = "zh-CN",
    state_dir: Path | None = None,
    glossary: GlossaryArg | None = None,
    on_result: Callable[[ChunkResult], None] | None = None,
    model: str | None = None,
    concurrency: int | None = None,
    cache: dict[str, str] | None = None,
) -> ExportReport:
    """原生异步 DOCX → 双语 DOCX 全链（直接 await ``XlatPipeline``，不嵌套事件循环）。"""
    opts = resolve_export_options(
        options,
        target_lang=target_lang,
        state_dir=state_dir,
        glossary=glossary,
        on_result=on_result,
        model=model,
        concurrency=concurrency,
        cache=cache,
    )
    src = Path(src)
    dst = Path(dst)
    try:
        doc = Document(str(src))
    except Exception as e:
        msg = f"不是可读 DOCX: {src.name} ({e})"
        raise UnsupportedFormatError(msg) from e
    lang = safe_language(opts.target_lang)
    if lang is None:
        log.warning("target_lang 非 BCP47 形态，跳过全部语言章: %r", opts.target_lang)

    try:
        pairs = list(iter_units(doc))
    except RecursionError as e:
        msg = f"DOCX 文档嵌套过深，无法解析: {src.name}"
        raise UnsupportedFormatError(msg) from e
    units = [u for u, _part, _root in pairs]
    # part → (part_obj, root) 去重表：同一 part 的多个段落共享一次提交
    parts_to_commit: dict[str, tuple[Part, _Element]] = {}
    for u, part, root in pairs:
        if part is not None:
            parts_to_commit[u.part_name] = (part, root)

    def _apply(results: Mapping[str, ChunkResult]) -> ApplyCounts:
        return apply_translations(
            units,
            results,
            preview_zh=lambda _u, r: sanitize_xml_text(r.translation),
            insert=lambda u, _r, zh: insert_after(u.p_el, zh, lang or ""),
        )

    def _commit_and_save(_translated: int) -> None:
        for part, root in parts_to_commit.values():
            _commit_part(part, root)
        if lang is not None:
            doc.core_properties.language = lang
        doc.save(str(dst))

    chunks = [ChunkIn(u.job_id, u.text, "para") for u in units]
    return await arun_export(
        src,
        dst,
        translator,
        options=opts,
        lang=lang,
        chunks=chunks,
        apply_fn=_apply,
        save_fn=_commit_and_save,
        err_cls=UnsupportedFormatError,
        fmt="docx",
        documents=len(parts_to_commit) + 1,
        pipeline_version=_PIPELINE_VERSION,
    )
