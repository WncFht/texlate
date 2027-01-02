r"""规范引用键归一与两阶段 Stage A 标识抽取（``compile/bib/extract.py``）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.bib.tex import unescape_url
from texlate.core.ids import norm_doi, normalize_arxiv_id, valid_id
from texlate.core.texscan import match_brace

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_KEY_STRIP_RX: Final = re.compile(r"^(?:cite\.(?:\d+@)?|bib\.)", re.IGNORECASE)
_TEX_HEX_RUN_RX: Final = re.compile(r"(?:\^\^[0-9a-f]{2})+", re.IGNORECASE)

_OLD_ARXIV_ARCHIVES: Final[frozenset[str]] = frozenset(
    {
        "acc-phys",
        "adap-org",
        "alg-geom",
        "ao-sci",
        "astro-ph",
        "atom-ph",
        "bayes-an",
        "chao-dyn",
        "chem-ph",
        "cmp-lg",
        "comp-gas",
        "cond-mat",
        "cs",
        "dg-ga",
        "econ",
        "eess",
        "funct-an",
        "gr-qc",
        "hep-ex",
        "hep-lat",
        "hep-ph",
        "hep-th",
        "math",
        "math-ph",
        "mtrl-th",
        "nlin",
        "nucl-ex",
        "nucl-th",
        "patt-sol",
        "physics",
        "plasm-ph",
        "q-alg",
        "q-bio",
        "q-fin",
        "quant-ph",
        "solv-int",
        "stat",
        "supr-con",
    }
)

_URL_MACRO_RX: Final = re.compile(r"\\(?:url|href|path|doi|eprint)\s*\{")
_ARXIV_URL_RX: Final = re.compile(
    r"(?:https?:)?//(?:[\w.-]+\.)?arxiv\.org/(?:abs|pdf|html|e-print|format)/+"
    r"([^\s{}\[\],;)\"'>]+)"
    r"|(?<![A-Za-z0-9./])(?:[\w.-]+\.)?arxiv\.org/(?:abs|pdf|html|e-print|format)/+"
    r"([^\s{}\[\],;)\"'>]+)",
    re.IGNORECASE,
)
_ARXIV_DOI_RX: Final = re.compile(r"10\.48550/ar[Xx]iv\.([A-Za-z0-9._/-]+)")
_ARXIV_LABELED_RX: Final = re.compile(
    r"\bar[Xx]iv\s*(?:preprint\s*|e-print\s*|[:.])\s*"
    r"([A-Za-z-]+(?:\.[A-Za-z][A-Za-z-]*)?/\d{7}|\d{4}\.\d{4,5}(?:[vV]\d{1,3})?)"
    r"(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_OLD_ARXIV_RX: Final = re.compile(
    r"(?<![A-Za-z0-9._/-])([a-z-]+(?:\.[a-z-]+)?/\d{7})(?:[vV]\d{1,3})?(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_DOI_LABELED_RX: Final = re.compile(
    r"(?:(?:https?:)?//(?:dx\.|www\.)?doi\.org/|doi\s*[:=]\s*|\bdoi\s+)"
    r"(10\.\d{4,9}/[^\s{}\],;)\"'>]+)",
    re.IGNORECASE,
)
_DOI_BARE_RX: Final = re.compile(r"\b(10\.\d{4,9}/[^\s{}\],;)\"'>]+)")
_HTTP_URL_RX: Final = re.compile(
    r"(?:https?://|(?<![A-Za-z0-9:])//)[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s{}\[\],;)\"'>]*)?",
    re.IGNORECASE,
)


@dataclass(slots=True)
class RefIds:
    """从结构化字段、原始宏/URL 与文本提取的规范标识。"""

    arxiv_id: str | None = None
    doi: str | None = None
    url: str | None = None


def _decode_tex_hex(s: str) -> str:
    if "^^" not in s:
        return s

    def _rep(m: re.Match[str]) -> str:
        raw = bytes.fromhex(m.group(0).replace("^^", ""))
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return m.group(0)

    return _TEX_HEX_RUN_RX.sub(_rep, s)


def canon_cite_key(raw: str) -> str:
    """剥离 ``cite.``（含 ``biblatex`` ``cite.0@``）或 ``bib.`` 前缀并解码 TeX ``^^xx`` UTF-8 转义。"""
    return _decode_tex_hex(_KEY_STRIP_RX.sub("", raw.strip()))


def canonical_bib_lookup(entries: Sequence[Mapping[str, Any]], key: str) -> str | None:
    """按精确 → ``canon_cite_key`` 精确 → ``casefold()`` 将任意引用键映回 ``bib.json`` 规范键。"""
    by_exact = {str(e["key"]): str(e["key"]) for e in entries if e.get("key")}
    if key in by_exact:
        return by_exact[key]
    stripped = canon_cite_key(key)
    if stripped in by_exact:
        return by_exact[stripped]
    by_cf = {k.casefold(): k for k in by_exact}
    return by_cf.get(stripped.casefold()) or by_cf.get(key.casefold())


def _valid_arxiv(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = re.sub(
        r"\.(?:pdf|ps|html)$", "", raw.strip().rstrip(".,;)]}"), flags=re.IGNORECASE
    )
    base, _ver = normalize_arxiv_id(cleaned)
    return base if base and valid_id(base) else None


def _extract_arxiv(blob: str) -> str | None:
    for rx in (_ARXIV_URL_RX, _ARXIV_DOI_RX, _ARXIV_LABELED_RX):
        for m in rx.finditer(blob):
            hit = _valid_arxiv(next((g for g in m.groups() if g), None))
            if hit:
                return hit
    for m in _OLD_ARXIV_RX.finditer(blob):
        cand = m.group(1)
        if cand.split("/", 1)[0].split(".", 1)[0].lower() in _OLD_ARXIV_ARCHIVES:
            hit = _valid_arxiv(cand)
            if hit:
                return hit
    return None


def _extract_doi(blob: str) -> str | None:
    for rx in (_DOI_LABELED_RX, _DOI_BARE_RX):
        for m in rx.finditer(blob):
            cand = m.group(1).rstrip(".,;)]}")
            if not cand.endswith("\\") and (d := norm_doi(cand)):
                return d
    return None


def _norm_external_url(raw: str | None) -> str | None:
    if not raw:
        return None
    u = unescape_url(raw).rstrip(".,;)]}")
    if u.startswith("//"):
        u = f"https:{u}"
    return u if u.lower().startswith(("http://", "https://")) else None


def _is_redundant_url(url: str, arxiv_id: str | None, doi: str | None) -> bool:
    low = url.lower()
    return (
        bool(arxiv_id and arxiv_id.lower() in low and "arxiv.org/" in low)
        or bool(doi and doi.lower() in low and "doi.org/" in low)
        or bool(arxiv_id and f"10.48550/arxiv.{arxiv_id.lower()}" in low)
    )


def _raw_macro_payloads(raw_tex: str) -> tuple[list[str], list[str], list[str]]:
    urls: list[str] = []
    dois: list[str] = []
    eprints: list[str] = []
    if not raw_tex or "\\" not in raw_tex:
        return urls, dois, eprints
    pos = 0
    while (m := _URL_MACRO_RX.search(raw_tex, pos)) is not None:
        macro = m.group(0).split("{", 1)[0].lstrip("\\").rstrip()
        end = match_brace(
            raw_tex, m.end() - 1, verbatim=macro in ("url", "href", "path")
        )
        if end is None:
            pos = m.end()
            continue
        arg1 = unescape_url(raw_tex[m.end() : end - 1])
        if arg1:
            if macro in ("url", "href", "path"):
                urls.append(arg1)
            elif macro == "doi":
                dois.append(arg1)
            elif macro == "eprint":
                eprints.append(arg1)
        pos = end
    return urls, dois, eprints


def apply_ids(rec: dict[str, Any], ids: RefIds) -> None:
    """将非空规范标识写入条目字典（省略 ``None`` 键）。"""
    if ids.arxiv_id:
        rec["arxivId"] = ids.arxiv_id
    if ids.doi:
        rec["doi"] = ids.doi
    if ids.url:
        rec["url"] = ids.url


def extract_ref_ids(  # noqa: C901 -- 多源两阶段 ID 抽取阶梯
    *,
    fields: Mapping[str, str] | None = None,
    raw_tex: str = "",
    html_hrefs: Sequence[str] = (),
    plain_text: str = "",
) -> RefIds:
    """两阶段 Stage A：从结构化字段、原始宏、HTML 链接与纯文本抽取规范 ID（禁裸 ``YYMM.NNNNN``）。"""
    arxiv_id: str | None = None
    doi: str | None = None
    cand_urls: list[str] = []

    if fields:
        ep = (fields.get("eprint") or "").strip()
        ap = (
            (fields.get("archiveprefix") or fields.get("eprinttype") or "")
            .strip()
            .lower()
        )
        if ep and (not ap or "arxiv" in ap):
            arxiv_id = _valid_arxiv(ep)
        if fields.get("doi"):
            doi = norm_doi(fields["doi"]) or _extract_doi(fields["doi"])
        if nu := _norm_external_url(fields.get("url")):
            cand_urls.append(nu)

    macro_urls, macro_dois, macro_eprints = _raw_macro_payloads(raw_tex)
    for ep in macro_eprints:
        arxiv_id = arxiv_id or _valid_arxiv(ep)
    for md in macro_dois:
        doi = doi or norm_doi(md) or _extract_doi(md)
    cand_urls.extend(
        nu for u in (*macro_urls, *html_hrefs) if (nu := _norm_external_url(u))
    )

    blobs = (*cand_urls, raw_tex, plain_text)
    if arxiv_id is None:
        arxiv_id = next((h for b in blobs if b and (h := _extract_arxiv(b))), None)
    if doi is None:
        doi = next((h for b in blobs if b and (h := _extract_doi(b))), None)
    if arxiv_id is None and doi and doi.startswith("10.48550/arxiv."):
        arxiv_id = _valid_arxiv(doi)

    url = next(
        (cu for cu in cand_urls if not _is_redundant_url(cu, arxiv_id, doi)), None
    )
    if url is None and plain_text:
        for m in _HTTP_URL_RX.finditer(plain_text):
            cu = _norm_external_url(m.group(0))
            if cu and not _is_redundant_url(cu, arxiv_id, doi):
                url = cu
                break

    return RefIds(arxiv_id=arxiv_id, doi=doi, url=url)
