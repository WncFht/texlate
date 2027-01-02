r"""书目源收集、五级优先级装配与 ``bib.json`` 原子构建（``compile/bib/build.py``）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.bib.bibtex import (
    ParsedBib,
    bib_struct_fields,
    parse_bib,
    synthesize_entry_text,
)
from texlate.compile.bib.extract import apply_ids, canon_cite_key, extract_ref_ids
from texlate.compile.bib.parsers import (
    AuxData,
    format_bibitem_opt,
    parse_aux_file,
    parse_biblatex_bbl,
    parse_classic_bbl,
    parse_latexml_html,
)
from texlate.compile.bib.tex import tex_to_plain
from texlate.core import archive as archive_mod
from texlate.core.archive import (
    BlobArchive,
    norm_archive_rel,
    read_stream_bounded,
)
from texlate.core.encoding import decode_tex
from texlate.core.fs import atomic_json, safe_is_file
from texlate.core.texscan import mask_tex

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

BIB_SCHEMA_VERSION: Final = 1
_BIB_SUFFIXES: Final = (".bib", ".bbl", ".tex", ".aux")
_TEX_CITE_RX: Final = re.compile(
    r"\\(?:no)?(?:cite|citet|citep|citealp|citealt|citeauthor|citeyear|citetext|"
    r"parencite|textcite|autocite|footcite|fullcite|cites|parencites|textcites)"
    r"\*?(?:\s*\[[^\]]*\]){0,2}\s*\{([^}]*)\}"
)
_NUMBERS_MODE_RX: Final = re.compile(
    r"\\usepackage\s*\[[^\]]*\bnumbers\b[^\]]*\]\s*\{[^}]*\bnatbib\b[^}]*\}"
    r"|\\setcitestyle\s*\{[^}]*\bnumbers\b[^}]*\}"
    r"|\\bibliographystyle\s*\{\s*(?:plain|unsrt|abbrv|alpha|ieeetr|ieeetran|siam|acm|unsrtnat|abbrvnat)\s*\}",
    re.IGNORECASE,
)


@dataclass(slots=True)
class BibDoc:
    """``bib.json`` 内存结构。"""

    source: str  # "bbl" | "biblatex" | "tex_bibitem" | "bib" | "html" | "none"
    has_bib_src: bool
    entries: list[dict[str, Any]]
    v: int = BIB_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        """序列化为 ``bib.json`` 线格式（数组序即文献表序，无冗余 ``order`` 字段）。"""
        return {
            "v": self.v,
            "source": self.source,
            "has_bib_src": self.has_bib_src,
            "entries": self.entries,
        }


def _filter_ext(files: Mapping[str, str], ext: str) -> dict[str, str]:
    return {k: v for k, v in files.items() if k.lower().endswith(ext)}


def _read_dir_files(root: Path | None, suffixes: tuple[str, ...]) -> dict[str, str]:
    if root is None or not root.is_dir():
        return {}
    out: dict[str, str] = {}
    remaining = archive_mod.ARCHIVE_TOTAL_CAP
    for f in sorted(root.rglob("*"), key=lambda p: p.as_posix()):
        if remaining <= 0:
            break
        if not f.is_file() or f.is_symlink() or f.suffix.lower() not in suffixes:
            continue
        try:
            with f.open("rb") as fh:
                blob = read_stream_bounded(
                    fh, min(archive_mod.ARCHIVE_MEMBER_CAP, remaining)
                )
        except OSError:
            continue
        if blob is not None:
            remaining -= len(blob)
            out[f.relative_to(root).as_posix()] = decode_tex(blob)
    return out


def _read_archive_files(path: Path | None, suffixes: tuple[str, ...]) -> dict[str, str]:
    if path is None or not safe_is_file(path):
        return {}
    out: dict[str, str] = {}
    try:
        with BlobArchive(path) as archive:
            for name, blob in archive.iter_bytes(suffixes):
                if rel := norm_archive_rel(name):
                    out.setdefault(rel, decode_tex(blob))
    except OSError:
        return {}
    return out


def _read_refs_json_cite_keys(paths: Sequence[Path]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for p in paths:
        if not safe_is_file(p):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        labels = data.get("labels") if isinstance(data, dict) else None
        if not isinstance(labels, dict):
            continue
        for name in labels:
            if isinstance(name, str) and name.startswith(("cite.", "bib.")):
                k = canon_cite_key(name)
                if k and k not in seen:
                    seen.add(k)
                    out.append(k)
    return out


def _extract_tex_cite_info(
    tex_files: Mapping[str, str],
) -> tuple[list[str], bool, bool, str]:
    order: list[str] = []
    seen: set[str] = set()
    cite_all = False
    numbers_mode = False
    main_stem = ""
    for rel, raw in tex_files.items():
        masked = mask_tex(raw)
        if not main_stem and "\\documentclass" in masked:
            main_stem = PurePosixPath(rel).stem
        if not numbers_mode and _NUMBERS_MODE_RX.search(masked):
            numbers_mode = True
        for cm in _TEX_CITE_RX.finditer(masked):
            for k in cm.group(1).split(","):
                ks = k.strip()
                if ks == "*":
                    cite_all = True
                elif ks and ks not in seen:
                    seen.add(ks)
                    order.append(ks)
    return order, cite_all, numbers_mode, main_stem


@dataclass(frozen=True, slots=True)
class _LabelCtx:
    numbers_mode: bool
    aux_labels: Mapping[str, str]
    cited_keys: set[str]


def _classic_entry_rec(
    key: str,
    opt_raw: str,
    body_raw: str,
    idx: int,
    ctx: _LabelCtx,
) -> dict[str, Any]:
    text = tex_to_plain(body_raw)
    rec: dict[str, Any] = {
        "key": key,
        "label": ctx.aux_labels.get(key)
        or format_bibitem_opt(opt_raw, numbers_mode=ctx.numbers_mode, idx=idx),
        "text": text,
    }
    apply_ids(rec, extract_ref_ids(raw_tex=body_raw, plain_text=text))
    return rec


def _left_join_bib(entries: list[dict[str, Any]], bib_data: ParsedBib) -> None:
    if not bib_data.entries:
        return
    struct_cache: dict[str, dict[str, Any]] = {}
    for rec in entries:
        key = str(rec["key"])
        hit_key = (
            key if key in bib_data.entries else bib_data.entries_ci.get(key.casefold())
        )
        if not hit_key:
            continue
        meta = struct_cache.get(hit_key)
        if meta is None:
            meta = bib_struct_fields(bib_data.entries[hit_key], bib_data.string_vals)
            struct_cache[hit_key] = meta
        for field_name in (
            "title",
            "authors",
            "year",
            "venue",
            "arxivId",
            "doi",
            "url",
        ):
            if not rec.get(field_name) and meta.get(field_name):
                rec[field_name] = meta[field_name]


def _pick_primary_bbl(
    bbl_files: Mapping[str, str], main_stem: str
) -> tuple[str, list[str]]:
    if main_stem:
        for rel in bbl_files:
            if PurePosixPath(rel).stem == main_stem:
                return rel, [r for r in bbl_files if r != rel]
    ranked = sorted(bbl_files, key=lambda r: (-len(bbl_files[r]), r))
    return ranked[0], ranked[1:]


def _build_from_bbl_map(
    bbl_files: Mapping[str, str],
    *,
    main_stem: str,
    ctx: _LabelCtx,
    bib_data: ParsedBib,
) -> tuple[str, list[dict[str, Any]]]:
    primary, secondaries = _pick_primary_bbl(bbl_files, main_stem)
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    used_biblatex = False
    for idx_file, rel in enumerate((primary, *secondaries)):
        is_primary = idx_file == 0
        raw = bbl_files[rel]
        if (
            "\\entry{" in raw
            and "\\endentry" in raw
            and (parsed_blx := parse_biblatex_bbl(raw))
        ):
            used_biblatex = True
            for item in parsed_blx:
                key = str(item["key"])
                if key in seen or (
                    not is_primary and ctx.cited_keys and key not in ctx.cited_keys
                ):
                    continue
                seen.add(key)
                item["label"] = (
                    ctx.aux_labels.get(key)
                    or item.get("label")
                    or f"[{len(entries) + 1}]"
                )
                entries.append(item)
            continue
        for key, opt_raw, body_raw in parse_classic_bbl(raw, require_env=False):
            if key in seen or (
                not is_primary and ctx.cited_keys and key not in ctx.cited_keys
            ):
                continue
            seen.add(key)
            entries.append(
                _classic_entry_rec(key, opt_raw, body_raw, len(entries) + 1, ctx)
            )
    if not entries:
        return "none", []
    _left_join_bib(entries, bib_data)
    return ("biblatex" if used_biblatex else "bbl"), entries


def _build_from_inline_tex(
    orig_tex: Mapping[str, str],
    *,
    main_stem: str,
    ctx: _LabelCtx,
) -> list[dict[str, Any]]:
    primary_subset = (
        {r: t for r, t in orig_tex.items() if PurePosixPath(r).stem == main_stem}
        if main_stem and len(orig_tex) > 1
        else orig_tex
    )
    for subset in (primary_subset, orig_tex):
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in subset.values():
            for key, opt_raw, body_raw in parse_classic_bbl(raw, require_env=True):
                if key in seen:
                    continue
                seen.add(key)
                entries.append(
                    _classic_entry_rec(key, opt_raw, body_raw, len(entries) + 1, ctx)
                )
        if entries:
            return entries
    return []


def _load_bib_source(sources: Sequence[Mapping[str, str]]) -> ParsedBib:
    merged = ParsedBib()
    for files in sources:
        for rel, text in files.items():
            if not rel.lower().endswith(".bib"):
                continue
            src = parse_bib(text)
            for k, v in src.strings.items():
                merged.strings.setdefault(k, v)
            for k, v in src.string_vals.items():
                merged.string_vals.setdefault(k, v)
            for k, ent in src.entries.items():
                if k not in merged.entries:
                    merged.entries[k] = ent
                    merged.entries_ci.setdefault(k.casefold(), k)
    return merged


def load_raw_bib(
    *,
    zh_dir: Path | None = None,
    base_dir: Path | None = None,
    zh_src_zip: Path | None = None,
    src_tar: Path | None = None,
) -> ParsedBib:
    """按原语言优先（``base_dir`` → ``src_tar`` → ``zh_dir`` → ``zh_src_zip``）合并原始 ``.bib``。"""
    buckets = [
        _read_dir_files(base_dir, (".bib",)),
        _read_archive_files(src_tar, (".bib",)),
        _read_dir_files(zh_dir, (".bib",)),
        _read_archive_files(zh_src_zip, (".bib",)),
    ]
    return _load_bib_source(buckets)


def _read_aux_labels(
    sources: Sequence[tuple[Path | None, Mapping[str, str]]],
    *,
    main_stem: str,
    numbers_mode: bool,
) -> AuxData:
    for root, files in sources:
        if root is None:
            continue
        aux_names = [k for k in files if k.lower().endswith(".aux")]
        if not aux_names:
            continue
        if main_stem:
            aux_names.sort(key=lambda r: (PurePosixPath(r).stem != main_stem, r))
        aux_data = parse_aux_file(
            root / aux_names[0], root, numbers_mode=numbers_mode, prefetched=files
        )
        if aux_data.labels or aux_data.citations:
            return aux_data
    return AuxData()


def extract_bib(  # noqa: PLR0913 -- 按权威序收敛五级源
    *,
    zh_dir: Path | None = None,
    base_dir: Path | None = None,
    zh_src_zip: Path | None = None,
    src_tar: Path | None = None,
    en_html: Path | None = None,
    refs_json_paths: Sequence[Path] = (),
    main_rel: str = "",
) -> BibDoc:
    """统一抽取论文权威参考文献（永不抛异常，损坏归档自动降级至下一级源）。"""
    zh_files = _read_dir_files(zh_dir, _BIB_SUFFIXES)
    base_files = _read_dir_files(base_dir, _BIB_SUFFIXES)
    zip_files = _read_archive_files(zh_src_zip, (".bbl", ".bib", ".aux"))
    tar_files = _read_archive_files(src_tar, _BIB_SUFFIXES)

    bib_data = _load_bib_source((base_files, tar_files, zh_files, zip_files))
    has_bib_src = bool(bib_data.entries)

    orig_tex = _filter_ext(base_files, ".tex") or _filter_ext(tar_files, ".tex")
    tex_cite_order, cite_all, numbers_mode, detected_stem = _extract_tex_cite_info(
        orig_tex
    )
    main_stem = PurePosixPath(main_rel).stem if main_rel else detected_stem

    aux_data = _read_aux_labels(
        ((zh_dir, zh_files), (base_dir, base_files)),
        main_stem=main_stem,
        numbers_mode=numbers_mode,
    )
    cite_order = list(
        dict.fromkeys(
            (
                *aux_data.citations,
                *tex_cite_order,
                *_read_refs_json_cite_keys(refs_json_paths),
            )
        )
    )
    cited_keys = set(cite_order)
    ctx = _LabelCtx(
        numbers_mode=numbers_mode,
        aux_labels=aux_data.labels,
        cited_keys=cited_keys,
    )

    # Tier 1: 编译产物 .bbl（build-time zh_dir，legacy base/ → zh-src.zip → src.tar）
    bbl_map = next(
        (
            m
            for b in (zh_files, base_files, zip_files, tar_files)
            if (m := _filter_ext(b, ".bbl"))
        ),
        {},
    )
    if bbl_map:
        src_kind, entries = _build_from_bbl_map(
            bbl_map,
            main_stem=main_stem,
            ctx=ctx,
            bib_data=bib_data,
        )
        if entries:
            return BibDoc(source=src_kind, has_bib_src=has_bib_src, entries=entries)

    # Tier 2: 原语言 .tex 内联 \bibitem（绝不从 zh-src.zip 读取）
    if orig_tex and (
        inline_entries := _build_from_inline_tex(orig_tex, main_stem=main_stem, ctx=ctx)
    ):
        _left_join_bib(inline_entries, bib_data)
        return BibDoc(
            source="tex_bibitem", has_bib_src=has_bib_src, entries=inline_entries
        )

    # Tier 3: 原始 .bib（按引用序过滤排序，避免私有全量 .bib 污染）
    if bib_data.entries:
        if cite_order and not cite_all:
            keys = list(
                dict.fromkeys(
                    hk
                    for ck in cite_order
                    if (
                        hk := ck
                        if ck in bib_data.entries
                        else bib_data.entries_ci.get(ck.casefold())
                    )
                )
            ) or list(bib_data.entries)
        else:
            keys = list(bib_data.entries)
        bib_entries: list[dict[str, Any]] = []
        for idx, k in enumerate(keys, 1):
            meta = bib_struct_fields(bib_data.entries[k], bib_data.string_vals)
            rec: dict[str, Any] = {
                "key": k,
                "label": aux_data.labels.get(k) or f"[{idx}]",
                "text": synthesize_entry_text(meta) or k,
            }
            rec.update(meta)
            bib_entries.append(rec)
        return BibDoc(source="bib", has_bib_src=True, entries=bib_entries)

    # Tier 4: LaTeXML en.html
    if en_html is not None and safe_is_file(en_html):
        try:
            html_entries = parse_latexml_html(decode_tex(en_html.read_bytes()))
        except OSError:
            html_entries = []
        if html_entries:
            return BibDoc(source="html", has_bib_src=has_bib_src, entries=html_entries)

    return BibDoc(source="none", has_bib_src=has_bib_src, entries=[])


def build_bib_json(  # noqa: PLR0913 -- 显式透传 extract_bib 源路径
    out_path: Path,
    *,
    zh_dir: Path | None = None,
    base_dir: Path | None = None,
    zh_src_zip: Path | None = None,
    src_tar: Path | None = None,
    en_html: Path | None = None,
    refs_json_paths: Sequence[Path] = (),
    main_rel: str = "",
) -> BibDoc:
    """抽取并原子落盘 ``bib.json``。"""
    doc = extract_bib(
        zh_dir=zh_dir,
        base_dir=base_dir,
        zh_src_zip=zh_src_zip,
        src_tar=src_tar,
        en_html=en_html,
        refs_json_paths=refs_json_paths,
        main_rel=main_rel,
    )
    atomic_json(out_path, doc.to_dict(), compact=True)
    return doc
