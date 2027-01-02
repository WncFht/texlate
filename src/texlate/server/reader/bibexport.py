"""``refs.bib`` 导出组装：Lane A 原始 ``.bib``、Lane B 远端解析、Lane C 元数据合成（失败降级不抛 502）。"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from texlate.compile.bib import (
    ParsedBib,
    expand_bib_value,
    parse_bib,
    string_closure,
    tex_to_plain,
)
from texlate.core.ids import norm_doi, normalize_arxiv_id

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import httpx

log = logging.getLogger(__name__)

REMOTE_DEADLINE_S = 20.0
REMOTE_CONCURRENCY = 4
CROSSREF_MIN_OVERLAP = 0.5
CROSSREF_API = "https://api.crossref.org/works"
_CROSSREF_API = CROSSREF_API
_BIBTEX_ACCEPT = {"Accept": "application/x-bibtex"}
_KEY_HEAD_RX = re.compile(r"(@[A-Za-z]+\s*[({])\s*[^,\s}]+")


@dataclass(slots=True)
class RefItem:
    """单条引用导出物料：verbatim ``.bib`` 优先，IDs/文本驱远端臂，meta 供合成。"""

    key: str
    verbatim: str | None = None
    text: str = ""
    arxiv: str | None = None
    doi: str | None = None
    meta: dict[str, Any] | None = None

    @property
    def remote_worthy(self) -> bool:
        """远端臂是否有可查询线索（ID 或文本）。"""
        return bool(self.arxiv or self.doi or self.text)


def _norm_arxiv(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    base, _ver = normalize_arxiv_id(raw)
    return base or None


def plan_items(
    keys: Sequence[str],
    bib_entries: Mapping[str, Mapping[str, Any]],
    raw_bib: ParsedBib | None,
    meta_by_key: Mapping[str, Mapping[str, Any]],
) -> list[RefItem]:
    """基于 ``bib.json`` 条目、原始 ``.bib``（仅当存在）与远端元数据规划导出项。"""
    items: list[RefItem] = []
    for key in keys:
        entry = bib_entries.get(key) or {}
        verbatim: str | None = None
        if raw_bib is not None and raw_bib.entries:
            hit_key = (
                key
                if key in raw_bib.entries
                else raw_bib.entries_ci.get(key.casefold())
            )
            if hit_key is not None:
                verbatim = raw_bib.entries[hit_key].raw.strip()
        remote_meta = dict(meta_by_key[key]) if key in meta_by_key else None
        merged_meta: dict[str, Any] = {}
        for field_name in ("title", "authors", "year", "venue", "arxivId", "doi"):
            val = (remote_meta or {}).get(field_name) or entry.get(field_name)
            if val:
                merged_meta[field_name] = val
        text = str(entry.get("text") or "")
        arxiv = _norm_arxiv(merged_meta.get("arxivId"))
        doi = norm_doi(merged_meta.get("doi"))
        items.append(
            RefItem(
                key=key,
                verbatim=verbatim,
                text=text,
                arxiv=arxiv,
                doi=doi,
                meta=merged_meta or None,
            )
        )
    return items


def norm_key(raw: str) -> str:
    """Bibkey 白名单化（bibtex 保留字符→``_``）。"""
    return re.sub(r"[^\w:.-]", "_", raw)


def rewrite_key(bib: str, key: str) -> str:
    """安全改写远端 BibTeX 首个条目键（回调替换防反斜杠/反向引用注入）。"""
    safe = norm_key(key)
    return _KEY_HEAD_RX.sub(lambda m: f"{m.group(1)}{safe}", bib, count=1)


def bibtex_title(bib: str) -> str:
    """复用 ``compile.bib.parse_bib`` 提取嵌套花括号/引号安全的 ``title`` 文本。"""
    parsed = parse_bib(bib)
    if not parsed.entries:
        return ""
    first = next(iter(parsed.entries.values()))
    raw_title = first.fields.get("title", "")
    if not raw_title:
        return ""
    return tex_to_plain(expand_bib_value(raw_title, parsed.string_vals))


def token_overlap(a: str, b: str) -> float:
    """计算标题词集合重叠率 ``|A∩B|/min(|A|, |B|)``，用于 Crossref 结果门控。"""
    ta = set(re.findall(r"[a-z]{3,}", a.lower()))
    tb = set(re.findall(r"[a-z]{3,}", b.lower()))
    return len(ta & tb) / max(1, min(len(ta), len(tb)))


async def _crosscite(
    client: httpx.AsyncClient, doi: str, key: str, *, tries: int = 2
) -> str | None:
    """拉取 ``doi.org/{doi}`` BibTeX 并改写条目键；404/410 或非 ``@`` 回包直接降级 ``None``。"""
    url = f"https://doi.org/{quote(doi)}"
    for attempt in range(tries):
        try:
            resp = await client.get(url, headers=_BIBTEX_ACCEPT)
        except Exception:  # noqa: BLE001 -- 网络抖动/关 client 皆按瞬时
            if attempt + 1 < tries:
                await asyncio.sleep(0.4)
            continue
        if resp.status_code == HTTPStatus.OK:
            body = resp.text
            if body.lstrip().startswith("@"):
                return rewrite_key(body.strip(), key)
            return None
        if resp.status_code in (HTTPStatus.NOT_FOUND, HTTPStatus.GONE):
            return None
        if attempt + 1 < tries:
            await asyncio.sleep(0.4)
    return None


async def crossref_get_message(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, str] | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """请求 Crossref Works 端点，返回 ``(message, definitive_miss)``。

    ``definitive_miss`` 仅在 HTTP ``404`` / ``410`` 时为 ``True``；``429`` / ``5xx`` / 超时 /
    网络异常 / 畸形 JSON 均返回 ``(None, False)``，防止上游瞬态错误污染负缓存。
    """
    try:
        resp = await client.get(url, params=params)
    except Exception:  # noqa: BLE001 -- 网络/InvalidURL/关闭客户端属瞬态错误
        return None, False
    if resp.status_code in (HTTPStatus.NOT_FOUND, HTTPStatus.GONE):
        return None, True
    if resp.status_code != HTTPStatus.OK:
        return None, False
    try:
        msg = resp.json().get("message")
    except Exception:  # noqa: BLE001 -- 坏 JSON 不入负缓存
        return None, False
    return (msg, False) if isinstance(msg, dict) else (None, False)


async def _crossref_top_doi(client: httpx.AsyncClient, text: str) -> str | None:
    """Crossref ``query.bibliographic`` rows=1 → 首条命中 DOI（无则 ``None``）。"""
    msg, _miss = await crossref_get_message(
        client,
        _CROSSREF_API,
        params={
            "query.bibliographic": text[:300],
            "rows": "1",
            "mailto": "texlate@localhost",
        },
    )
    items = (msg or {}).get("items") or []
    doi = items[0].get("DOI") if items and isinstance(items[0], dict) else None
    return doi if isinstance(doi, str) and doi else None


async def _crossref_bib(client: httpx.AsyncClient, text: str, key: str) -> str | None:
    """Crossref 兜底分支：检索命中 DOI 后经 crosscite 拉取并校验标题重叠率。"""
    doi = await _crossref_top_doi(client, text)
    if doi is None:
        return None
    bib = await _crosscite(client, doi, key, tries=1)
    if bib and token_overlap(text, bibtex_title(bib)) >= CROSSREF_MIN_OVERLAP:
        return bib
    return None


async def _resolve_one(
    client: httpx.AsyncClient, sem: asyncio.Semaphore, item: RefItem
) -> tuple[str, str | None]:
    """单引用远端解析链：DOI crosscite → arXiv DataCite → Crossref 检索兜底。"""
    async with sem:
        try:
            if item.doi:
                bib = await _crosscite(client, item.doi, item.key)
                if bib:
                    return item.key, bib
            if item.arxiv:
                bib = await _crosscite(client, f"10.48550/arXiv.{item.arxiv}", item.key)
                if bib:
                    return item.key, bib
            if item.text:
                bib = await _crossref_bib(client, item.text, item.key)
                if bib:
                    return item.key, bib
        except Exception as e:  # noqa: BLE001 -- 单条异常不影响整批导出
            log.debug("bibexport resolve %s failed: %s", item.key, e)
        return item.key, None


async def resolve_remote(
    client: httpx.AsyncClient,
    items: list[RefItem],
    *,
    deadline: float = REMOTE_DEADLINE_S,
) -> dict[str, str]:
    """限并发与总超时批量解析远端 BibTeX；超时或失败项交由上层降级合成，不抛异常。"""
    sem = asyncio.Semaphore(REMOTE_CONCURRENCY)
    tasks = [asyncio.ensure_future(_resolve_one(client, sem, it)) for it in items]
    try:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), deadline)
    except TimeoutError:
        log.info("bibexport remote deadline %.0fs hit", deadline)
    out: dict[str, str] = {}
    for t in tasks:
        if not t.done() or t.cancelled():
            continue
        res = t.result()
        if isinstance(res, tuple) and res[1]:
            out[res[0]] = res[1]
    return out


def _esc(s: str) -> str:
    """Bibtex 字段值最小转义：剥花括号、转义裸 ``%&#$``（编译炸点）。"""
    s = s.replace("{", "").replace("}", "")
    return re.sub(r"(?<!\\)([%&#$])", r"\\\1", s)


def meta_to_bib(key: str, meta: dict[str, Any] | None, text: str = "") -> str:
    """元数据快照 → ``@misc`` 段；meta 全空 → ``note={text}``；双无 → 空壳。"""
    k = norm_key(key)
    m = meta or {}
    fields: list[tuple[str, str]] = []
    if isinstance(m.get("title"), str) and m["title"]:
        fields.append(("title", m["title"]))
    authors = m.get("authors")
    if isinstance(authors, list):
        names = [a for a in authors if isinstance(a, str) and a]
        if names:
            fields.append(("author", " and ".join(names)))
    if m.get("year"):
        fields.append(("year", str(m["year"])))
    if isinstance(m.get("venue"), str) and m["venue"]:
        fields.append(("journaltitle", m["venue"]))
    if isinstance(m.get("doi"), str) and m["doi"]:
        fields.append(("doi", m["doi"]))
    if isinstance(m.get("arxivId"), str) and m["arxivId"]:
        fields.append(("eprint", m["arxivId"]))
        fields.append(("archivePrefix", "arXiv"))
    if not fields:
        note = re.sub(r"\s{2,}", " ", text).strip()
        if not note:
            return f"@misc{{{k}}}"
        return f"@misc{{{k},\n  note = {{{_esc(note)}}}\n}}"
    body = ",\n".join(f"  {f} = {{{_esc(v)}}}" for f, v in fields)
    return f"@misc{{{k},\n{body}\n}}"


def build_bib(
    items: list[RefItem],
    remote: dict[str, str],
    strings: Mapping[str, str],
    *,
    truncated: bool = False,
) -> tuple[str, list[str]]:
    """按 verbatim > 远端 > 合成组装 ``refs.bib``（置顶传递 ``@STRING`` 闭包），返回 ``(文本, 降级键)``。"""
    header = ["% texlate refs.bib export"]
    if truncated:
        header.append("% WARNING: key list truncated to export cap")
    verbatim_raws: list[str] = []
    blocks: list[str] = []
    degraded: list[str] = []
    for it in items:
        if it.verbatim is not None:
            verbatim_raws.append(it.verbatim)
            blocks.append(it.verbatim)
            continue
        bib = remote.get(it.key)
        if bib is not None:
            blocks.append(bib)
            continue
        if it.remote_worthy:
            degraded.append(it.key)
        blocks.append(meta_to_bib(it.key, it.meta, it.text))
    defs = string_closure(verbatim_raws, strings)
    if degraded:
        header.append(
            "% degraded (remote bibtex unavailable, fell back to @misc): "
            + ", ".join(degraded)
        )
    if defs:
        header.append("% ---- @STRING defs required by entries below ----")
    parts = ["\n".join(header)]
    parts += [d.strip() for d in defs]
    parts += blocks
    return "\n\n".join(parts) + "\n", degraded
