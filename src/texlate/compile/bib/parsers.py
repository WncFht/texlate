r"""经典 ``.bbl``、``biblatex`` ``.bbl``、容错 ``.aux`` 与 LaTeXML HTML 解析器（``compile/bib/parsers.py``）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.bib.bibtex import extract_struct_meta, synthesize_entry_text
from texlate.compile.bib.extract import apply_ids, canon_cite_key, extract_ref_ids
from texlate.compile.bib.tex import (
    MULTI_WS_RX,
    read_braced_arg,
    read_bracket_arg,
    skip_ws,
    split_top_braced_groups,
    strip_tex_comments_protect_urls,
    tex_to_plain,
)
from texlate.core.encoding import decode_tex
from texlate.core.fs import safe_is_file
from texlate.core.texscan import is_escaped_bs, match_brace

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_AUX_MAX_DEPTH: Final = 8
_THEBIB_BEGIN_RX: Final = re.compile(r"\\begin\s*\{\s*thebibliography\s*\}")
_THEBIB_END_RX: Final = re.compile(r"\\end\s*\{\s*thebibliography\s*\}")
_BIBITEM_TOK_RX: Final = re.compile(r"\\bibitem\b")
_NATBIB_OPT_RX: Final = re.compile(r"^(.*?)\((\d{4}[a-z]?)\)(.*)$", re.DOTALL)

_BLX_ENTRY_RX: Final = re.compile(
    r"\\entry\s*\{([^}]*)\}\s*\{([^}]*)\}\s*\{[^}]*\}(.*?)\\endentry\b",
    re.DOTALL,
)
_BLX_FIELD_TOK_RX: Final = re.compile(r"\\(field|strng)\s*\{([^}]*)\}")
_BLX_VERB_RX: Final = re.compile(
    r"\\verb\s*\{([^}]*)\}\s*\\verb\s+(.*?)\\endverb", re.DOTALL
)
_BLX_NAME_TOK_RX: Final = re.compile(r"\\name\s*\{author\}\s*\{\d+\}")
_BLX_KV_RX: Final = re.compile(r"\b(family|given|prefix|suffix)\s*=\s*")

_AUX_INPUT_RX: Final = re.compile(r"\\@input\s*\{([^}]*)\}")
_AUX_BIBCITE_TOK_RX: Final = re.compile(r"\\bibcite\b")
_AUX_ABX_NUM_TOK_RX: Final = re.compile(r"\\abx@aux@number\b")
_AUX_CITATION_RX: Final = re.compile(r"\\citation\s*\{([^}]*)\}")


def _iter_thebib_regions(src: str, *, require_env: bool) -> list[str]:
    regions: list[str] = []
    pos = 0
    for m in _THEBIB_BEGIN_RX.finditer(src):
        if is_escaped_bs(src, m.start()):
            continue
        em = _THEBIB_END_RX.search(src, m.end())
        end = em.start() if em is not None else len(src)
        regions.append(src[m.end() : end])
        pos = em.end() if em is not None else len(src)
    if regions:
        return regions
    return [] if require_env else [src[pos:]]


def format_bibitem_opt(opt: str, *, numbers_mode: bool, idx: int) -> str:
    r"""格式化 ``\bibitem[opt]`` 为显示标签（支持 ``natbib`` 作者年与数字模式）。"""
    clean = tex_to_plain(opt)
    if not clean or numbers_mode:
        return f"[{idx}]"
    if nm := _NATBIB_OPT_RX.match(clean):
        short = nm.group(1).strip().rstrip(",").strip()
        return f"{short} ({nm.group(2)})" if short else f"[{idx}]"
    return clean if (clean.startswith("[") and clean.endswith("]")) else f"[{clean}]"


def parse_classic_bbl(
    src: str, *, require_env: bool = False
) -> list[tuple[str, str, str]]:
    r"""解析经典 ``.bbl`` 或 ``.tex`` 内联 ``\bibitem``，返回 ``[(key, opt_raw, body_raw)]``。"""
    cleaned = strip_tex_comments_protect_urls(src)
    out: list[tuple[str, str, str]] = []
    for region in _iter_thebib_regions(cleaned, require_env=require_env):
        hits = [
            m
            for m in _BIBITEM_TOK_RX.finditer(region)
            if not is_escaped_bs(region, m.start())
        ]
        for idx, m in enumerate(hits):
            end_region = hits[idx + 1].start() if idx + 1 < len(hits) else len(region)
            pos = m.end()
            opt_raw = ""
            if (opt := read_bracket_arg(region, pos)) is not None:
                opt_raw, pos = opt
            if (key_arg := read_braced_arg(region, pos)) is None:
                continue
            key = key_arg[0].strip()
            if key:
                out.append((key, opt_raw, region[key_arg[1] : end_region].strip()))
    return out


def _parse_blx_author_item(item: str) -> str:
    parts: dict[str, str] = {}
    if "family=" in item or "given=" in item:
        for km in _BLX_KV_RX.finditer(item):
            if (arg := read_braced_arg(item, km.end())) is not None:
                parts[km.group(1)] = tex_to_plain(arg[0])
    else:
        groups = split_top_braced_groups(item)
        if len(groups) >= 4:  # noqa: PLR2004 -- biblatex name 至少含 family/given 四组
            parts["family"] = tex_to_plain(groups[1])
            parts["given"] = tex_to_plain(groups[3])
    return " ".join(
        x
        for x in (
            parts.get("given"),
            parts.get("prefix"),
            parts.get("family"),
            parts.get("suffix"),
        )
        if x
    ).strip()


def _extract_blx_authors(block: str) -> list[str]:
    authors: list[str] = []
    for nm in _BLX_NAME_TOK_RX.finditer(block):
        g1 = read_braced_arg(block, skip_ws(block, nm.end()))
        if g1 is None:
            continue
        g2 = read_braced_arg(block, g1[1])
        list_body = g2[0] if g2 is not None else g1[0]
        i, n = 0, len(list_body)
        while (i := skip_ws(list_body, i)) < n:
            if list_body[i] != "{":
                i += 1
                continue
            end = match_brace(list_body, i)
            if end is None:
                break
            if name := _parse_blx_author_item(list_body[i + 1 : end - 1]):
                authors.append(name)
            i = end
        if authors:
            break
    return authors


def parse_biblatex_bbl(src: str) -> list[dict[str, Any]]:
    r"""解析 ``biblatex`` ``.bbl``（``\entry{key}{type}{...}\endentry``）。"""
    out: list[dict[str, Any]] = []
    for em in _BLX_ENTRY_RX.finditer(src):
        key = em.group(1).strip()
        if not key:
            continue
        body = em.group(3)
        fields: dict[str, str] = {}
        for fm in _BLX_FIELD_TOK_RX.finditer(body):
            if (arg := read_braced_arg(body, fm.end())) is not None:
                fields.setdefault(fm.group(2).strip().lower(), arg[0].strip())
        for vm in _BLX_VERB_RX.finditer(body):
            fields.setdefault(vm.group(1).strip().lower(), vm.group(2).strip())
        meta = extract_struct_meta(fields, _extract_blx_authors(body))
        lbl = fields.get("labelnumber") or fields.get("labelalpha") or ""
        label = f"[{fields.get('labelprefix') or ''}{lbl}]" if lbl else ""
        rec: dict[str, Any] = {
            "key": key,
            "label": label,
            "text": synthesize_entry_text(meta) or meta.get("title") or key,
        }
        rec.update(meta)
        out.append(rec)
    return out


def _format_aux_bibcite_label(val_raw: str, *, numbers_mode: bool) -> str:
    groups = split_top_braced_groups(val_raw.strip())
    if len(groups) == 4:  # noqa: PLR2004 -- natbib {{num}{year}{{short}}{{full}}}
        num, year, short = (tex_to_plain(g) for g in groups[:3])
        if numbers_mode and num:
            return f"[{num}]"
        if short and year:
            return f"{short} ({year})"
        if num:
            return f"[{num}]"
    clean = tex_to_plain(val_raw)
    if not clean:
        return ""
    return clean if (clean.startswith("[") and clean.endswith("]")) else f"[{clean}]"


@dataclass(slots=True)
class AuxData:
    """从 ``.aux`` 提取的容错标签与引用键序。"""

    labels: dict[str, str] = field(default_factory=dict)
    citations: list[str] = field(default_factory=list)


def _scan_aux_bibcites(text: str, out: AuxData, *, numbers_mode: bool) -> None:
    for bm in _AUX_BIBCITE_TOK_RX.finditer(text):
        if is_escaped_bs(text, bm.start()):
            continue
        k_arg = read_braced_arg(text, bm.end())
        v_arg = read_braced_arg(text, k_arg[1]) if k_arg is not None else None
        if k_arg is None or v_arg is None:
            continue
        key = k_arg[0].strip()
        lbl = _format_aux_bibcite_label(v_arg[0], numbers_mode=numbers_mode)
        if key and lbl:
            out.labels.setdefault(key, lbl)
    for am in _AUX_ABX_NUM_TOK_RX.finditer(text):
        if is_escaped_bs(text, am.start()):
            continue
        pos, args = am.end(), []
        for _ in range(5):
            if (a := read_braced_arg(text, pos)) is None:
                break
            args.append(a[0])
            pos = a[1]
        if len(args) == 5 and (key := args[1].strip()) and (num := args[4].strip()):  # noqa: PLR2004 -- \abx@aux@number 固定 5 参数
            out.labels.setdefault(key, f"[{args[2].strip()}{num}]")


def _read_aux_text(
    rp: Path, root_r: Path, prefetched: Mapping[str, str] | None
) -> str | None:
    if prefetched is not None:
        rel = rp.relative_to(root_r).as_posix()
        if rel in prefetched:
            return prefetched[rel]
    if not safe_is_file(rp):
        return None
    try:
        return decode_tex(rp.read_bytes())
    except OSError:
        return None


def _scan_aux_citations(text: str, out: AuxData, seen_cites: set[str]) -> None:
    for cm in _AUX_CITATION_RX.finditer(text):
        for k in cm.group(1).split(","):
            ks = k.strip()
            if ks and ks != "*" and ks not in seen_cites:
                seen_cites.add(ks)
                out.citations.append(ks)


def parse_aux_file(
    aux_path: Path,
    root_dir: Path,
    *,
    numbers_mode: bool = False,
    prefetched: Mapping[str, str] | None = None,
) -> AuxData:
    r"""容错解析 ``.aux``（安全跟踪 ``\@input{sub.aux}``，限深 8 且防环）。"""
    out = AuxData()
    seen_files: set[Path] = set()
    seen_cites: set[str] = set()
    root_r = root_dir.resolve()

    def walk(path: Path, depth: int) -> None:
        if depth > _AUX_MAX_DEPTH:
            return
        try:
            rp = path.resolve()
        except OSError:
            return
        if not rp.is_relative_to(root_r) or rp in seen_files:
            return
        seen_files.add(rp)
        if (text := _read_aux_text(rp, root_r, prefetched)) is None:
            return
        _scan_aux_citations(text, out, seen_cites)
        _scan_aux_bibcites(text, out, numbers_mode=numbers_mode)
        for im in _AUX_INPUT_RX.finditer(text):
            if rel := im.group(1).strip():
                walk(root_r / rel, depth + 1)

    walk(aux_path, 0)
    return out


class _LatexmlBibParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict[str, Any]] = []
        self._li_depth = 0
        self._tag_depth = 0
        self._cur_id = ""
        self._cur_tag: list[str] = []
        self._cur_text: list[str] = []
        self._cur_hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = dict(attrs)
        cls = set((ad.get("class") or "").split())
        if self._li_depth == 0:
            if tag == "li" and "ltx_bibitem" in cls:
                self._li_depth, self._tag_depth = 1, 0
                self._cur_id = (ad.get("id") or "").strip()
                self._cur_tag, self._cur_text, self._cur_hrefs = [], [], []
            return
        if tag == "li":
            self._li_depth += 1
        if self._tag_depth > 0:
            self._tag_depth += 1
        elif "ltx_tag_bibitem" in cls:
            self._tag_depth = 1
        if tag == "a" and ad.get("href"):
            self._cur_hrefs.append(str(ad["href"]))

    def handle_endtag(self, tag: str) -> None:
        if self._li_depth == 0:
            return
        if self._tag_depth > 0:
            self._tag_depth -= 1
        if tag == "li":
            self._li_depth -= 1
            if self._li_depth == 0:
                self._flush()

    def handle_data(self, data: str) -> None:
        if self._li_depth > 0:
            (self._cur_tag if self._tag_depth > 0 else self._cur_text).append(data)

    def _flush(self) -> None:
        if not (key := canon_cite_key(self._cur_id)):
            return
        label = MULTI_WS_RX.sub(" ", "".join(self._cur_tag)).strip()
        text = MULTI_WS_RX.sub(" ", "".join(self._cur_text)).strip()
        rec: dict[str, Any] = {
            "key": key,
            "label": label or f"[{len(self.items) + 1}]",
            "text": text,
        }
        apply_ids(rec, extract_ref_ids(html_hrefs=self._cur_hrefs, plain_text=text))
        self.items.append(rec)


def parse_latexml_html(html: str) -> list[dict[str, Any]]:
    """使用 stdlib ``html.parser`` 解析 LaTeXML ``en.html`` 的 ``li.ltx_bibitem`` 列表。"""
    p = _LatexmlBibParser()
    p.feed(html)
    p.close()
    return p.items
