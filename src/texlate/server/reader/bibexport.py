"""``refs.bib`` 导出组装：Lane A 原始 ``.bib``、Lane B 远端解析、Lane C 元数据合成（失败降级不抛 502）。"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from texlate.arxiv.fetch import ARXIV_ID_FIND_RX, normalize_arxiv_id
from texlate.server.common import norm_doi
from texlate.server.reader.archive import (
    ARCHIVE_MEMBER_CAP,
    ARCHIVE_TOTAL_CAP,
    BlobArchive,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    import httpx

log = logging.getLogger(__name__)

REMOTE_DEADLINE_S = 20.0
REMOTE_CONCURRENCY = 4
CROSSREF_MIN_OVERLAP = 0.5
CROSSREF_API = "https://api.crossref.org/works"
_CROSSREF_API = CROSSREF_API
_BIBTEX_ACCEPT = {"Accept": "application/x-bibtex"}
_SRC_SUFFIXES = (".bib", ".bbl", ".tex")
_ARCHIVE_MEMBER_CAP = ARCHIVE_MEMBER_CAP
_ARCHIVE_TOTAL_CAP = ARCHIVE_TOTAL_CAP

_BIB_ENTRY_RX = re.compile(r"@([A-Za-z]+)\s*[({]")
_BIBITEM_RX = re.compile(
    r"\\bibitem\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}(.*?)"
    r"(?=\\bibitem|\\end\{thebibliography\}|\Z)",
    re.DOTALL,
)
_ARXIV_CTX_RX = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|arXiv[:\s])" + ARXIV_ID_FIND_RX.pattern,
    re.IGNORECASE,
)


def parse_bib(src: str) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """粗解析 ``.bib`` 返回 ``({key: (type, 原文)}, {@string lower: 原文})``（同 key 首现胜）。"""
    entries: dict[str, tuple[str, str]] = {}
    strings: dict[str, str] = {}
    for m in _BIB_ENTRY_RX.finditer(src):
        typ = m.group(1).lower()
        i = m.end()
        if typ == "string":
            km = re.match(r"\s*([A-Za-z][\w-]*)\s*=", src[i:])
        else:
            km = re.match(r"\s*([^,\s}]+)\s*,", src[i:])
        if not km:
            continue
        key = km.group(1)
        body_start = i + km.end()
        open_ch = src[m.end() - 1]
        close_ch = "}" if open_ch == "{" else ")"
        depth = 1
        j = body_start
        while j < len(src) and depth:
            ch = src[j]
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
            j += 1
        raw = src[m.start() : j]
        if typ == "string":
            strings[key.lower()] = raw
            continue
        if typ in ("preamble", "comment"):
            continue
        entries.setdefault(key, (typ, raw))
    return entries, strings


def entry_uses_strings(raw: str, string_names: set[str]) -> set[str]:
    """Entry 文本引用的 ``@string`` 名集（裸 token 值：``= name`` 不带括号/引号）。"""
    hits: set[str] = set()
    for m in re.finditer(r"=\s*([A-Za-z][\w-]*)\s*[,}]", raw):
        tok = m.group(1).lower()
        if tok in string_names:
            hits.add(tok)
    return hits


def _iter_member_texts_path(src_path: Path, hint: str) -> Iterator[tuple[str, str]]:
    """流式遍历磁盘源包 → ``(member 名, utf-8 文本)``，复用 ``server.archive.BlobArchive``。"""
    with BlobArchive(src_path) as archive:
        yield from archive.iter_texts(
            _SRC_SUFFIXES,
            member_cap=_ARCHIVE_MEMBER_CAP,
            total_cap=_ARCHIVE_TOTAL_CAP,
            raw_name=hint,
        )


def _bibitem_texts(src: str) -> Iterator[tuple[str, str]]:
    r"""``.bbl``/inline ``.tex`` 的 ``\bibitem{key}`` → 到下一 bibitem/尾 的 body。"""
    for m in _BIBITEM_RX.finditer(src):
        yield m.group(1).strip(), m.group(2)


def clean_bib_text(t: str) -> str:
    """排版残件最小清理（citations.cleanBibText 粗对应物）。"""
    t = re.sub(r"\\newblock\b", " ", t)
    t = re.sub(r"\\(?:em|emph|textit|textbf|url|doi|href)\b", " ", t)
    t = re.sub(r"\\[A-Za-z]+\s*", " ", t)
    t = re.sub(r"[{}]", "", t)
    t = re.sub(r"~", " ", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip()


def extract_ids(text: str) -> tuple[str | None, str | None]:
    """``citations.ts extractRefIds`` 的 python 移植：排版文本 → (arxiv, doi)。"""
    arxiv = None
    m = _ARXIV_CTX_RX.search(text) or ARXIV_ID_FIND_RX.search(text)
    if m:
        arxiv = m.group(1)
    m2 = re.search(r"(?:doi\.org/|doi[:\s]+)(10\.\d{4,9}/\S+)", text, re.IGNORECASE)
    doi = m2.group(1).rstrip(".,;)]}") if m2 else None
    return arxiv, doi


@dataclass(slots=True)
class SrcIndex:
    """src blob 扫出的引用物料面。"""

    bib: dict[str, tuple[str, str]] = field(default_factory=dict)
    bib_ci: dict[str, str] = field(default_factory=dict)  # lower -> 原 key
    strings: dict[str, str] = field(default_factory=dict)
    bibitems: dict[str, str] = field(default_factory=dict)  # key -> 清理后文本

    def universe(self, kept: dict[str, Any]) -> list[str]:
        """全可解 key：.bib ∪ bibitem ∪ kept（序稳定：src 序后 kept 补）。"""
        seen: list[str] = []
        known: set[str] = set()
        for k in [*self.bib, *self.bibitems, *kept]:
            if k not in known:
                known.add(k)
                seen.append(k)
        return seen


def load_src_index(src_path: Path | None) -> SrcIndex:
    """Src blob → ``SrcIndex``（纯同步流式 I/O——调用方 ``to_thread`` 卸载）。"""
    idx = SrcIndex()
    if src_path is None:
        return idx
    try:
        if not src_path.is_file():
            return idx
        for name, src in _iter_member_texts_path(src_path, src_path.name):
            low = name.lower()
            if low.endswith(".bib"):
                entries, strings = parse_bib(src)
                for k, v in entries.items():
                    idx.bib.setdefault(k, v)
                idx.strings.update(strings)
            if low.endswith((".bbl", ".tex")):
                for key, body in _bibitem_texts(src):
                    idx.bibitems.setdefault(key, clean_bib_text(body))
    except OSError:
        return idx
    finally:
        idx.bib_ci = {k.lower(): k for k in idx.bib}
    return idx


@dataclass(slots=True)
class RefItem:
    """一 key 的导出物料：verbatim 优先，ids/text 驱远端臂，meta 供合成。"""

    key: str
    verbatim: str | None = None
    text: str = ""
    arxiv: str | None = None
    doi: str | None = None
    meta: dict[str, Any] | None = None

    @property
    def remote_worthy(self) -> bool:
        """远端臂有得解（id 线索或可检索文本）。"""
        return bool(self.arxiv or self.doi or self.text)


def _norm_arxiv(raw: object) -> str | None:
    """kept/抽取面 arXiv id 归一 → canon base（剥版本——DataCite DOI 按 base 解）。"""
    if not isinstance(raw, str):
        return None
    base, _ver = normalize_arxiv_id(raw)
    return base or None


def plan_items(
    keys: list[str], idx: SrcIndex, kept: dict[str, dict[str, Any]]
) -> list[RefItem]:
    """汇总各引用键的原文、ID 线索（kept 优先于文本抽取）与元数据快照。"""
    items: list[RefItem] = []
    for key in keys:
        kp = kept.get(key) or {}
        ent = idx.bib.get(key)
        if ent is None:
            ci = idx.bib_ci.get(key.lower())
            ent = idx.bib.get(ci) if ci else None
        text = idx.bibitems.get(key, "")
        if not text and isinstance(kp.get("text"), str):
            text = clean_bib_text(kp["text"])
        arxiv = _norm_arxiv(kp.get("arxivId"))
        doi = norm_doi(kp.get("doi"))
        if (not arxiv and not doi) and text:
            ax, d = extract_ids(text)
            arxiv, doi = _norm_arxiv(ax), norm_doi(d)
        meta = kp.get("meta") if isinstance(kp.get("meta"), dict) else None
        items.append(
            RefItem(
                key=key,
                verbatim=ent[1].strip() if ent else None,
                text=text,
                arxiv=arxiv,
                doi=doi,
                meta=meta,
            )
        )
    return items


def rewrite_key(bib: str, key: str) -> str:
    """将远端 BibTeX 的首个条目键改写为文档内部的引用键。"""
    return re.sub(r"(@[A-Za-z]+\s*[({])\s*[^,\s]+", r"\1" + key, bib, count=1)


def bibtex_title(bib: str) -> str:
    """提取 BibTeX 中的 ``title`` 字段值供重叠度门控比较。"""
    m = re.search(r'title\s*=\s*[{"](.+?)[}"]\s*,', bib, re.DOTALL | re.IGNORECASE)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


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
            return None  # 200 但非 bibtex——格式漂移不重试不炸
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
) -> dict[str, Any] | None:
    """请求 Crossref Works 端点并提取 JSON ``message`` 对象；失败或异常体返回 ``None``。"""
    try:
        resp = await client.get(url, params=params)
    except Exception:  # noqa: BLE001 -- 网络/InvalidURL/关闭客户端皆按 miss 降级
        return None
    if resp.status_code != HTTPStatus.OK:
        return None
    try:
        msg = resp.json().get("message")
    except Exception:  # noqa: BLE001 -- 坏 JSON 视同 miss
        return None
    return msg if isinstance(msg, dict) else None


async def _crossref_top_doi(client: httpx.AsyncClient, text: str) -> str | None:
    """Crossref ``query.bibliographic`` rows=1 → 首条命中 DOI（无则 None）。"""
    msg = await crossref_get_message(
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


def norm_key(raw: str) -> str:
    """Bibkey 白名单化（bibtex 保留字符→``_``）。"""
    return re.sub(r"[^\w:.-]", "_", raw)


def meta_to_bib(key: str, meta: dict[str, Any] | None, text: str = "") -> str:
    """RefMeta 快照 → ``@misc`` 段；meta 全空 → ``note={text}``；双无 → 空壳。"""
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
            return f"@misc{{{k}}}"  # 无可合成字段时退化为空条目
        return f"@misc{{{k},\n  note = {{{_esc(note)}}}\n}}"
    body = ",\n".join(f"  {f} = {{{_esc(v)}}}" for f, v in fields)
    return f"@misc{{{k},\n{body}\n}}"


def build_bib(
    items: list[RefItem],
    remote: dict[str, str],
    strings: dict[str, str],
    *,
    truncated: bool = False,
) -> tuple[str, list[str]]:
    """按 verbatim > 远端 > 合成组装 ``refs.bib``（置顶所需 ``@STRING`` 闭包），返回 ``(文本, 降级键)``。"""
    header = ["% texlate refs.bib export"]
    if truncated:
        header.append("% WARNING: key list truncated to export cap")
    need_strings: set[str] = set()
    blocks: list[str] = []
    degraded: list[str] = []
    for it in items:
        if it.verbatim is not None:
            need_strings |= entry_uses_strings(it.verbatim, set(strings))
            blocks.append(it.verbatim)
            continue
        bib = remote.get(it.key)
        if bib is not None:
            blocks.append(bib)
            continue
        if it.remote_worthy:
            degraded.append(it.key)
        blocks.append(meta_to_bib(it.key, it.meta, it.text))
    defs = [strings[n] for n in sorted(need_strings) if n in strings]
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
