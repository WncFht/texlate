"""Unified L2 ``pipeline.html`` — arXiv HTML DOM translation and emission pipeline.

Absorbs legacy ``server/worker/html.py`` cleanly into L2 (zero server dependencies).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from texlate.arxiv.fetch import Fetcher, req_base_ver
from texlate.arxiv.html import (
    HtmlDoc,
    HtmlFetchError,
    HtmlNotAvailableError,
    doc_chunks,
    fetch_html,
    marked_html,
    parse_arxiv_html,
    reinsert,
)
from texlate.core.fs import atomic_json
from texlate.pipeline.config import PipelineCallbacks, StageError, dual_chunk_row

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from bs4.element import Tag

_DROP_TAGS: Final = (
    "script",
    "noscript",
    "template",
    "iframe",
    "form",
    "button",
    "dialog",
    "select",
)
_BAD_SCHEME_RX: Final = re.compile(r"^\s*(?:javascript|vbscript)\s*:", re.IGNORECASE)
_DATA_URI_RX: Final = re.compile(r"^\s*data\s*:", re.IGNORECASE)
_URL_ATTRS: Final = ("href", "src", "action", "poster", "data", "xlink:href")


def _bad_url(el_name: str, url: str) -> bool:
    if _BAD_SCHEME_RX.match(url):
        return True
    return bool(
        _DATA_URI_RX.match(url)
        and not (el_name == "img" and url.lstrip().lower().startswith("data:image/"))
    )


def _abs_srcset(el_name: str, srcset: str, base_url: str) -> str:
    out = []
    for cand in srcset.split(","):
        parts = cand.strip().split()
        if not parts:
            continue
        url, *desc = parts
        if _bad_url(el_name, url):
            continue
        if not url.startswith(("http://", "https://", "#", "mailto:")):
            url = urljoin(base_url, url)
        out.append(" ".join([url, *desc]))
    return ", ".join(out)


def _attached_to(soup: BeautifulSoup, el: Tag) -> bool:
    node: Tag | BeautifulSoup = el
    while node.parent is not None:
        node = node.parent
    return node is soup


def resolved_html_version(html: str, base: str) -> int | None:
    """Best-effort extract ``vN`` from canonical/self links inside arXiv HTML."""
    m = re.search(rf"arxiv\.org/(?:abs|html)/{re.escape(base)}v(\d+)", html)
    return int(m.group(1)) if m else None


def sanitize_dom(soup: BeautifulSoup, base_url: str) -> None:
    """Strip active tags/handlers/dangerous URLs and absolutize relative URLs."""
    for tag in soup.find_all(list(_DROP_TAGS)):
        tag.decompose()
    for el in soup.find_all():
        for attr in list(el.attrs):
            if attr.lower().startswith("on"):
                del el[attr]
        for attr in _URL_ATTRS:
            v = el.get(attr)
            if not isinstance(v, str) or not v:
                continue
            if _bad_url(el.name, v):
                del el[attr]
            elif not v.startswith(("http://", "https://", "#", "mailto:")):
                el[attr] = urljoin(base_url, v)
        srcset = el.get("srcset")
        if isinstance(srcset, str) and srcset.strip():
            el["srcset"] = _abs_srcset(el.name, srcset, base_url)


@dataclass(slots=True)
class HtmlFetchResult:
    """Fetched arXiv HTML payload and parsed ``HtmlDoc``."""

    base_id: str
    version: int | None
    html: str
    doc: HtmlDoc


def fetch_arxiv_html_doc(
    arxiv_id: str, *, fetcher: Fetcher | None = None
) -> HtmlFetchResult:
    """Fetch arXiv HTML and parse into ``HtmlDoc``."""
    try:
        base, pin = req_base_ver(arxiv_id)
    except ValueError as e:
        code = "arxiv_fetch"
        raise StageError(code, str(e), retryable=False) from e
    try:
        html = fetch_html(base, version=pin, fetcher=fetcher)
    except HtmlNotAvailableError as e:
        code = "no_html_source"
        raise StageError(code, str(e), retryable=False) from e
    except HtmlFetchError as e:
        code = "arxiv_fetch"
        raise StageError(code, str(e), retryable=True) from e
    doc = parse_arxiv_html(html, arxiv_id=base)
    ver = pin or resolved_html_version(html, base)
    return HtmlFetchResult(base_id=base, version=ver, html=html, doc=doc)


def html_chunk_rows(doc: HtmlDoc) -> list[dict[str, Any]]:
    """Convert ``HtmlDoc`` into store-compatible chunk rows."""
    ordinal = {b.key: i for i, b in enumerate(doc.blocks)}
    rows: list[dict[str, Any]] = []
    for ci in doc_chunks(doc):
        i = ordinal.get(ci.chunk_id, 0)
        rows.append(
            {
                "seq": len(rows),
                "chunk_id": ci.chunk_id,
                "src_file": "index.html",
                "byte_start": i,
                "byte_end": i,
                "kind": ci.kind,
                "src_text": ci.content,
            }
        )
    return rows


def html_ph_frag_map(doc: HtmlDoc) -> dict[str, dict[str, str]]:
    """Map ``block.key -> ph_fragments`` for placeholder recovery."""
    return {b.key: dict(b.ph) for b in doc.blocks if b.ph}


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def emit_html_artifacts(  # noqa: PLR0913
    src_html_path: Path,
    out_dir: Path,
    chunk_rows: Sequence[dict[str, Any]],
    *,
    arxiv_id: str,
    n_blocks: int | None = None,
    should_cancel: Callable[[], bool] | None = None,
    callbacks: PipelineCallbacks | None = None,
) -> dict[str, Path]:
    """Serialize sanitized ``en.html``, translated ``zh.html``, and ``dual.json`` into ``out_dir``."""
    cb = callbacks or PipelineCallbacks()
    out_dir.mkdir(parents=True, exist_ok=True)
    html = src_html_path.read_text(encoding="utf-8")
    marked = marked_html(html)
    parsed_marked = parse_arxiv_html(marked)
    ph_map = parsed_marked.ph_map
    base_url = f"https://arxiv.org/html/{arxiv_id}/"
    zh = BeautifulSoup(marked, "lxml")
    sanitize_dom(zh, base_url)
    en_path = out_dir / "en.html"
    en_path.write_text(str(zh), encoding="utf-8", newline="")

    zh_index: dict[str, Any] = {}
    for el in zh.find_all(name=True, attrs={"data-chunk": True}):
        zh_index.setdefault(str(el["data-chunk"]), el)

    missed = 0
    for r in chunk_rows:
        if should_cancel is not None and should_cancel():
            raise asyncio.CancelledError
        key = str(r["chunk_id"])
        el = zh_index.get(key)
        if el is not None and not _attached_to(zh, el):
            el = zh.find(name=True, attrs={"data-chunk": key})
            if el is not None:
                zh_index[key] = el
        if el is None:
            missed += 1
            continue
        text = str(r.get("translation") or r.get("src_text") or "")
        frag = BeautifulSoup(reinsert(text, ph_map), "html.parser")
        target = el
        if "ltx_note" in (el.get("class") or []):
            target = el.find(class_="ltx_note_content") or el
        target.clear()
        for node in list(frag.contents):
            target.append(node)
    if missed:
        cb.log(f"emit: {missed} 块无 data-chunk 锚——译文未回插")

    zh_path = out_dir / "zh.html"
    zh_path.write_text(str(zh), encoding="utf-8", newline="")

    pages = n_blocks if n_blocks is not None else len(parsed_marked.blocks)
    dual_doc: dict[str, Any] = {
        "version": 1,
        "documents": {
            "original": {"version": _file_sha256(en_path), "pages": pages},
            "translated": {"version": _file_sha256(zh_path), "pages": pages},
        },
        "alignment": {"kind": "pages"},
        "chunks": [dual_chunk_row(r) for r in chunk_rows],
    }
    dual_path = out_dir / "dual.json"
    atomic_json(dual_path, dual_doc)
    return {
        "en_html": en_path,
        "zh_html": zh_path,
        "dual_json": dual_path,
    }


__all__ = [
    "HtmlFetchResult",
    "emit_html_artifacts",
    "fetch_arxiv_html_doc",
    "html_chunk_rows",
    "html_ph_frag_map",
    "resolved_html_version",
    "sanitize_dom",
]
