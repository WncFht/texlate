"""阅读器、双栏对齐、锚点索引、阅读进度与 ``dual.json`` 契约模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from texlate.server.schemas.common import omit_none

ReaderViewKind = Literal["pdf", "html", "dom"]
ReaderSide = Literal["original", "translated"]
ReaderMode = Literal["original", "translated", "split", "guide"]


class Pos(BaseModel):
    """文档阅读或锚点坐标。"""

    page: int
    fraction: float
    x: float | None = omit_none()
    x1: float | None = omit_none()
    viewport: float | None = omit_none()


class RegionCoord(BaseModel):
    """单页内的纵向比例区间。"""

    page: int
    start: float
    end: float


class AlignmentPair(BaseModel):
    """原文与译文匹配的地标坐标对。"""

    id: str | None = omit_none()
    original: Pos
    translated: Pos


class AlignmentRegion(BaseModel):
    """原文与译文匹配的页面区间对。"""

    id: str | None = omit_none()
    original: RegionCoord
    translated: RegionCoord


class AlignmentHeights(BaseModel):
    """原文与译文 PDF 各页高度数组。"""

    original: list[float] | None = omit_none()
    translated: list[float] | None = omit_none()


class Alignment(BaseModel):
    """嵌入在 ``dual.json`` 与阅读器元数据中的跨栏对齐表。"""

    kind: str
    heights: AlignmentHeights | None = omit_none()
    pairs: list[AlignmentPair] | None = omit_none()
    regions: list[AlignmentRegion] | None = omit_none()


class ReaderDoc(BaseModel):
    """阅读器单侧文档描述。"""

    version: str = ""
    pages: int = 0
    url: str


class ReaderDocuments(BaseModel):
    """阅读器原文与译文文档集合。"""

    original: ReaderDoc | None = omit_none()
    translated: ReaderDoc | None = omit_none()


class SeqPosEntry(BaseModel):
    """``seqpos.json`` 中单分块的原文与译文锚点。"""

    o: Pos | None = omit_none()
    t: Pos | None = omit_none()


class ReadingPositions(BaseModel):
    """双栏持久化的阅读位置。"""

    original: Pos | None = omit_none()
    translated: Pos | None = omit_none()


class ReadingState(BaseModel):
    """阅读器视口与布局持久化状态（``reading.json`` 及 ``PUT .../position``）。"""

    model_config = ConfigDict(extra="ignore")

    positions: ReadingPositions | None = omit_none()
    active: ReaderSide | None = omit_none()
    mode: ReaderMode | None = omit_none()
    zoom: str | None = omit_none()
    sync: bool | None = omit_none()
    swapped: bool | None = omit_none()
    document_version: str | None = omit_none()


class ReaderInfoResponse(BaseModel):
    """``GET /api/task/{task_id}/reader`` 响应。"""

    documents: ReaderDocuments
    alignment: Alignment
    seqpos: dict[str, SeqPosEntry] = Field(default_factory=dict)
    reading: ReadingState = Field(default_factory=ReadingState)
    view: ReaderViewKind
    dual_url: str | None = omit_none()
    bib_url: str | None = omit_none()
    sentmap_url: str | None = omit_none()
    align_pending: bool | None = omit_none()


class AlignResponse(BaseModel):
    """``GET /api/task/{task_id}/align`` 响应。"""

    seqpos: dict[str, SeqPosEntry] = Field(default_factory=dict)
    sentmap_url: str | None = omit_none()


class DualDocMeta(BaseModel):
    """``dual.json`` 中的单文档元信息。"""

    version: str
    pages: int


class DualDocuments(BaseModel):
    """``dual.json`` 中的原文/译文元信息集合。"""

    original: DualDocMeta | None = omit_none()
    translated: DualDocMeta | None = omit_none()


class DualChunk(BaseModel):
    """``dual.json`` 中的单条双语分块记录。"""

    seq: int
    chunk_id: str | None = omit_none()
    src_file: str | None = omit_none()
    en: str | None = omit_none()
    zh: str | None = omit_none()
    kind: str | None = omit_none()
    status: str | None = omit_none()
    ph: dict[str, str] | None = omit_none()


class DualJson(BaseModel):
    """发布的 ``dual.json`` 产物契约模型。"""

    version: int
    documents: DualDocuments
    alignment: Alignment | None = omit_none()
    chunks: list[DualChunk] | None = omit_none()


SentRect = tuple[int, int, int, int, int]


class GeomapSent(BaseModel):
    """``sentmap.json`` v2 中的单条句级双语矩形框记录。"""

    model_config = ConfigDict(extra="forbid")

    id: int | None = omit_none()
    s: int
    e: list[SentRect]
    z: list[SentRect]
    eo: tuple[int, int] | None = omit_none()
    zo: tuple[int, int] | None = omit_none()


class GeomapMath(BaseModel):
    """``sentmap.json`` v2 中的单条公式矩形框与预展开源码记录。"""

    model_config = ConfigDict(extra="forbid")

    id: int
    s: int
    tok: str
    d: Literal[0, 1]
    t: str
    e: list[SentRect]
    z: list[SentRect]


class SentMapV2(BaseModel):
    """发布的 ``sentmap.json`` v2 句/公式几何契约模型。"""

    model_config = ConfigDict(extra="forbid")

    v: Literal[2] = 2
    pdf_sha: dict[Literal["en", "zh"], str] | None = omit_none()
    dual_sha: str | None = omit_none()
    sents: list[GeomapSent]
    maths: list[GeomapMath] = Field(default_factory=list)


__all__ = [
    "AlignResponse",
    "Alignment",
    "AlignmentHeights",
    "AlignmentPair",
    "AlignmentRegion",
    "DualChunk",
    "DualDocMeta",
    "DualDocuments",
    "DualJson",
    "GeomapMath",
    "GeomapSent",
    "Pos",
    "ReaderDoc",
    "ReaderDocuments",
    "ReaderInfoResponse",
    "ReaderMode",
    "ReaderSide",
    "ReaderViewKind",
    "ReadingPositions",
    "ReadingState",
    "RegionCoord",
    "SentMapV2",
    "SentRect",
    "SeqPosEntry",
]
