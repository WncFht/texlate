"""Reader, alignment, seqpos, reading state, and ``dual.json`` schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ReaderViewKind = Literal["pdf", "html", "dom"]
ReaderSide = Literal["original", "translated"]
ReaderMode = Literal["original", "translated", "split", "guide"]


class Pos(BaseModel):
    """Document reading / anchor coordinate."""

    page: int
    fraction: float
    x: float | None = None
    x1: float | None = None
    viewport: float | None = None


class RegionCoord(BaseModel):
    """Vertical fraction range on a single page."""

    page: int
    start: float
    end: float


class AlignmentPair(BaseModel):
    """Matched original/translated landmark coordinate pair."""

    id: str | None = None
    original: Pos
    translated: Pos


class AlignmentRegion(BaseModel):
    """Matched original/translated page region pair."""

    id: str | None = None
    original: RegionCoord
    translated: RegionCoord


class AlignmentHeights(BaseModel):
    """Per-page height arrays for original and translated PDFs."""

    original: list[float] | None = None
    translated: list[float] | None = None


class Alignment(BaseModel):
    """Cross-pane alignment table embedded in ``dual.json`` and reader info."""

    kind: str
    heights: AlignmentHeights | None = None
    pairs: list[AlignmentPair] | None = None
    regions: list[AlignmentRegion] | None = None


class ReaderDoc(BaseModel):
    """Single reader pane document descriptor."""

    version: str
    pages: int
    url: str


class ReaderDocuments(BaseModel):
    """Original and/or translated document descriptors."""

    original: ReaderDoc | None = None
    translated: ReaderDoc | None = None


class SeqPosEntry(BaseModel):
    """Per-chunk original/translated anchor coordinates in ``seqpos.json``."""

    o: Pos | None = None
    t: Pos | None = None


class ReadingPositions(BaseModel):
    """Per-pane persisted reading positions."""

    original: Pos | None = None
    translated: Pos | None = None


class ReadingState(BaseModel):
    """Persisted reader viewport / layout state (``reading.json`` & ``PUT .../position``)."""

    positions: ReadingPositions | None = None
    active: ReaderSide | None = None
    mode: ReaderMode | None = None
    zoom: str | None = None
    sync: bool | None = None
    swapped: bool | None = None
    document_version: str | None = None


class ReaderInfoResponse(BaseModel):
    """Response for ``GET /api/task/{task_id}/reader``."""

    documents: ReaderDocuments
    alignment: Alignment
    seqpos: dict[str, SeqPosEntry] = Field(default_factory=dict)
    reading: ReadingState = Field(default_factory=ReadingState)
    view: ReaderViewKind


class DualDocMeta(BaseModel):
    """Document metadata entry inside ``dual.json``."""

    version: str
    pages: int


class DualDocuments(BaseModel):
    """Original/translated document metadata in ``dual.json``."""

    original: DualDocMeta | None = None
    translated: DualDocMeta | None = None


class DualChunk(BaseModel):
    """Single bilingual chunk entry in ``dual.json``."""

    seq: int
    chunk_id: str | None = None
    src_file: str | None = None
    en: str | None = None
    zh: str | None = None
    kind: str | None = None
    status: str | None = None
    ph: dict[str, str] | None = None


class DualJson(BaseModel):
    """Published ``dual.json`` artifact schema."""

    version: int
    documents: DualDocuments
    alignment: Alignment | None = None
    chunks: list[DualChunk] | None = None


__all__ = [
    "Alignment",
    "AlignmentHeights",
    "AlignmentPair",
    "AlignmentRegion",
    "DualChunk",
    "DualDocMeta",
    "DualDocuments",
    "DualJson",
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
    "SeqPosEntry",
]
