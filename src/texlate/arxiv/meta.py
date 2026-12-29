r"""元数据层：Atom API 主源 + OAI-PMH 兜底（docs/spec/arxiv-source.md）。

- ``fetch_metadata``：``export.arxiv.org/api/query?id_list=…`` Atom feed →
  ``PaperMeta``（§3.2 schema：title/authors/categories/published/updated/
  resolved_version/comment/doi/journal_ref/links）。Atom 无 ``license`` 与
  版本史——Atom 不可用/无条目时降级 OAI-PMH ``GetRecord``，
  ``metadataPrefix=arXivRaw``（独占 ``<version>`` 版本史 + license 唯一
  机读源；OAI 已迁 ``oaipmh.arxiv.org``，独立第三限流桶，见 §1.1）。
- ``resolve_version``：裸 id → 最新 ``vN``；带 ``want``（或 id 自带 vN 钉）
  → 存在性校验。版本天然连续 ``1..latest``，一次拉取够两种判断。

纪律：全部请求过 ``Fetcher``（per-host 限速桶 + (host,path) 断路器 +
日预算）。无网/超时/park/预算/解析失败一律 ``None``，不抛——调用方判空。
id 形非法仍 ``ValueError``（与 ``head_src`` 一致的调用方错误语义）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

import httpx
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from texlate.arxiv.fetch import Fetcher, normalize_arxiv_id, req_base_ver, valid_id
from texlate.arxiv.ratelimit import BudgetExhaustedError, ParkedError

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

#: Atom API 端点（export 桶；arxiv.org/api 302 到此，直接打 canonical）
ATOM_API: Final = "https://export.arxiv.org/api/query"
#: OAI-PMH baseURL（已迁出 export——/oai2 全动词 301 到此；独立第三限流桶）
OAI_BASE: Final = "https://oaipmh.arxiv.org/oai"
#: OAI 元数据前缀：arXivRaw 独占版本史 + license（docs/research/2026-10-16-获取与语料实验.md）
OAI_PREFIX: Final = "arXivRaw"

_ATOM_NS: Final = "http://www.w3.org/2005/Atom"
_ARXIV_NS: Final = "http://arxiv.org/schemas/atom"
_OAI_NS: Final = "http://www.openarchives.org/OAI/2.0/"
_RAW_NS: Final = "http://arxiv.org/OAI/arXivRaw/"


def _vsuf(ver: int | None) -> str:
    """``vN`` 钉版后缀；无钉版（``None``/0）→ 空串，``{id}{_vsuf(ver)}`` 直拼。"""
    return f"v{ver}" if ver else ""


def _text(parent: Element, tag: str) -> str:
    """取子元素文本并折叠空白（Atom summary/title 常带换行缩进）。"""
    el = parent.find(tag)
    if el is None or el.text is None:
        return ""
    return " ".join(el.text.split())


def _rfc822_to_iso(s: str) -> str:
    """OAI arXivRaw 版本日期（RFC822 GMT）→ ISO Z；解析不动原样返回。"""
    if not s:
        return ""
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        return s
    if dt.tzinfo is None:
        return s
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True, slots=True)
class VersionInfo:
    """单版本记录（OAI arXivRaw ``<version>``；date 已转 ISO Z）。"""

    version: int
    date: str = ""
    size: str = ""


@dataclass(slots=True)
class PaperMeta:
    """§3.2 meta schema + ``versions``（仅 OAI 源有真值）+ ``source`` 留痕。

    Atom 钉版查询（``id_list=id vN``）时 feed 只描述该版——
    ``resolved_version`` = 钉版号；``latest_version`` 此时是「已见最新」
    而非论文真 latest。裸 id 查询 / OAI 源时 ``latest_version`` 即真 latest。
    """

    arxiv_id: str
    resolved_version: int | None
    title: str = ""
    authors: tuple[str, ...] = ()
    abstract: str = ""
    primary_category: str = ""
    categories: tuple[str, ...] = ()
    published: str = ""
    updated: str = ""
    doi: str = ""
    journal_ref: str = ""
    comment: str = ""
    license: str = ""
    submitter: str = ""
    links: dict[str, str] = field(default_factory=dict)
    versions: tuple[VersionInfo, ...] = ()
    source: str = "atom"

    @property
    def latest_version(self) -> int | None:
        """已知最新版本号（OAI 版本史取 max；否则 = resolved_version）。"""
        if self.versions:
            return max(v.version for v in self.versions)
        return self.resolved_version

    def has_version(self, want: int) -> bool:
        """``want`` 版存在性：有真版本史查表，否则按连续 ``1..latest`` 判。"""
        if self.versions:
            return any(v.version == want for v in self.versions)
        latest = self.resolved_version
        return latest is not None and 1 <= want <= latest


def _get(fetcher: Fetcher, url: str) -> httpx.Response | None:
    """GET + 失败归一：park/预算/请求错误（含解码/重定向）/非 200 → None。"""
    try:
        resp = fetcher.get_url(url)
    except (ParkedError, BudgetExhaustedError, httpx.RequestError, OSError):
        return None
    return resp if resp.status_code == HTTPStatus.OK else None


def _atom_entry(entry: Element) -> PaperMeta | None:
    """单 ``<entry>`` → PaperMeta；错误/无效 entry → None。

    坏 id 时 API 回 ``<title>Error</title>`` 形态的错误 entry——其 ``<id>``
    不是 abs URL，``normalize_arxiv_id`` + id 校验即滤除。
    """
    eid, ver = normalize_arxiv_id(_text(entry, f"{{{_ATOM_NS}}}id"))
    if not valid_id(eid):
        return None
    if _text(entry, f"{{{_ATOM_NS}}}title").lower() == "error":
        return None
    links: dict[str, str] = {}
    for link in entry.findall(f"{{{_ATOM_NS}}}link"):
        href = link.get("href", "")
        if not href:
            continue
        if link.get("rel") == "alternate":
            links.setdefault("abs", href)
        elif link.get("title"):
            links.setdefault(link.get("title", ""), href)
    cats = tuple(
        t for c in entry.findall(f"{{{_ATOM_NS}}}category") if (t := c.get("term", ""))
    )
    pri = entry.find(f"{{{_ARXIV_NS}}}primary_category")
    return PaperMeta(
        arxiv_id=eid,
        resolved_version=ver,
        title=_text(entry, f"{{{_ATOM_NS}}}title"),
        authors=tuple(
            t
            for a in entry.findall(f"{{{_ATOM_NS}}}author")
            if (t := _text(a, f"{{{_ATOM_NS}}}name"))
        ),
        abstract=_text(entry, f"{{{_ATOM_NS}}}summary"),
        primary_category="" if pri is None else pri.get("term", ""),
        categories=cats,
        published=_text(entry, f"{{{_ATOM_NS}}}published"),
        updated=_text(entry, f"{{{_ATOM_NS}}}updated"),
        doi=_text(entry, f"{{{_ARXIV_NS}}}doi"),
        journal_ref=_text(entry, f"{{{_ARXIV_NS}}}journal_ref"),
        comment=_text(entry, f"{{{_ARXIV_NS}}}comment"),
        links=links,
        source="atom",
    )


def _parse_atom_feed(body: bytes) -> list[PaperMeta]:
    """Atom feed → 全部有效 entry 的 PaperMeta 列表（文档序）。"""
    root = ElementTree.fromstring(body)
    return [
        m
        for entry in root.findall(f"{{{_ATOM_NS}}}entry")
        if (m := _atom_entry(entry)) is not None
    ]


def _parse_atom(body: bytes) -> PaperMeta | None:
    """Atom feed → PaperMeta；错误 entry / 无有效 entry → None（首个有效件）。"""
    metas = _parse_atom_feed(body)
    return metas[0] if metas else None


def _parse_oai(body: bytes, pin: int | None) -> PaperMeta | None:
    """OAI-PMH GetRecord(arXivRaw) → PaperMeta。

    OAI 错误即 200 + ``<error code='…'>``（idDoesNotExist 等）→ None；
    墓碑记录（``status="deleted"``）无 metadata → 同样 None。
    ``pin`` 在版本史内 → resolved_version 记钉版，否则记最新版。
    """
    root = ElementTree.fromstring(body)
    if root.find(f"{{{_OAI_NS}}}error") is not None:
        return None
    rec = root.find(
        f"{{{_OAI_NS}}}GetRecord/{{{_OAI_NS}}}record/"
        f"{{{_OAI_NS}}}metadata/{{{_RAW_NS}}}arXivRaw"
    )
    if rec is None:
        return None
    parsed: list[VersionInfo] = []
    for v in rec.findall(f"{{{_RAW_NS}}}version"):
        nv = v.get("version", "").removeprefix("v")
        # v0/缺号不是真版本——收下会污染 has_version(0)/pin=0 边界（审计实证）
        if not nv.isdigit() or int(nv) < 1:
            continue
        parsed.append(
            VersionInfo(
                version=int(nv),
                date=_rfc822_to_iso(_text(v, f"{{{_RAW_NS}}}date")),
                size=_text(v, f"{{{_RAW_NS}}}size"),
            )
        )
    # 按版本号排序取真值——文档序不保证升序时 published/updated 会颠倒（审计实证）
    versions = tuple(sorted(parsed, key=lambda v: v.version))
    cats = tuple(_text(rec, f"{{{_RAW_NS}}}categories").split())
    latest = max((v.version for v in versions), default=None)
    resolved = (
        pin if pin is not None and any(v.version == pin for v in versions) else latest
    )
    base = _text(rec, f"{{{_RAW_NS}}}id")
    suffix = _vsuf(resolved)
    return PaperMeta(
        arxiv_id=base,
        resolved_version=resolved,
        title=_text(rec, f"{{{_RAW_NS}}}title"),
        authors=tuple(
            a.strip()
            for a in _text(rec, f"{{{_RAW_NS}}}authors").split(" and ")
            if a.strip()
        ),
        abstract=_text(rec, f"{{{_RAW_NS}}}abstract"),
        primary_category=cats[0] if cats else "",
        categories=cats,
        published=versions[0].date if versions else "",
        updated=versions[-1].date if versions else "",
        doi=_text(rec, f"{{{_RAW_NS}}}doi"),
        journal_ref=_text(rec, f"{{{_RAW_NS}}}journal-ref"),
        comment=_text(rec, f"{{{_RAW_NS}}}comments"),
        license=_text(rec, f"{{{_RAW_NS}}}license"),
        submitter=_text(rec, f"{{{_RAW_NS}}}submitter"),
        links={
            "abs": f"https://arxiv.org/abs/{base}{suffix}",
            "pdf": f"https://arxiv.org/pdf/{base}{suffix}",
        },
        versions=versions,
        source="oai-raw",
    )


def _atom_meta(fetcher: Fetcher, base: str, pin: int | None) -> PaperMeta | None:
    """Atom ``id_list`` 单篇查询；钉版透传（``id_list=id vN`` → 该版 entry）。"""
    suffix = _vsuf(pin)
    resp = _get(fetcher, f"{ATOM_API}?id_list={base}{suffix}")
    if resp is None:
        return None
    try:
        return _parse_atom(resp.content)
    except (ElementTree.ParseError, DefusedXmlException):
        return None


def _oai_meta(fetcher: Fetcher, base: str, pin: int | None) -> PaperMeta | None:
    """OAI-PMH GetRecord 兜底（版本史 + license 的唯一机读源）。"""
    url = (
        f"{OAI_BASE}?verb=GetRecord&identifier=oai:arXiv.org:{base}"
        f"&metadataPrefix={OAI_PREFIX}"
    )
    resp = _get(fetcher, url)
    if resp is None:
        return None
    try:
        return _parse_oai(resp.content, pin)
    except (ElementTree.ParseError, DefusedXmlException, ValueError):
        return None


def fetch_metadata(arxiv_id: str, *, fetcher: Fetcher) -> PaperMeta | None:
    """Atom 主源 → OAI-PMH 兜底。无网/超时/park/无条目 → ``None``。

    Atom entry ``<id>`` 无 vN 尾巴（裸 abs URL 形态）时 ``resolved_version``
    为 ``None``——``or`` 短路会把版本史解析机会吞掉，故显式续走 OAI；
    OAI 也挂时 Atom 残值（无版本号的 meta）仍比 ``None`` 有用。
    """
    base, pin = req_base_ver(arxiv_id)
    meta = _atom_meta(fetcher, base, pin)
    if meta is not None and meta.resolved_version is not None:
        return meta
    return _oai_meta(fetcher, base, pin) or meta


def resolve_version(
    arxiv_id: str, want: int | None = None, *, fetcher: Fetcher
) -> int | None:
    """裸 id → 最新版本号；``want``/id 自带 vN 钉 → 存在则返回该号否则 None。

    一次裸 id 元数据拉取同时覆盖两种判断（版本连续 ``1..latest``）；
    主源 Atom、兜底 OAI arXivRaw 版本史，全挂 → None。
    """
    base, pin = req_base_ver(arxiv_id)
    want = want if want is not None else pin
    meta = fetch_metadata(base, fetcher=fetcher)
    latest = meta.latest_version if meta is not None else None
    if meta is None or latest is None:
        return None
    if want is None:
        return latest
    return want if meta.has_version(want) else None
