r"""主 TeX 文件定位与 ``\input`` 依赖闭包遍历。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from texlate.compile.contracts import visible_tex
from texlate.core.fs import (
    safe_is_file,
    safe_resolve,
)
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    DOCCLASS_DECL_RX,
    DOCCLASS_ONLY_RX,
    DOCCLASS_RX,
    DOCSTYLE_RX,
    INPUT_BARE_RX,
    INPUT_BRACED_RX,
    iter_input_args,
    mask_tex,
)

from .prepare import iter_project_files as _iter_files
from .prepare import read_tex_safe as _read_tex

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

# 保留 tuple 顺序：无扩展名按 kpathsea 序先 .tex 后 .ltx
_MAIN_TEX_SUFFIXES = (".tex", ".ltx")
_MASS_FILE_CAP = 1024
# 须在 keep_verbatim 视图上抽取，以免抹除 filecontents 环境体
_FILECONTENTS_BEGIN_RX = re.compile(
    r"\\begin\s*\{(filecontents[^}\s]*)\}\s*(?:\[[^\]]*\])?\s*\{([^{}]+)\}"
)
_VIRTUAL_MEMBER_CAP = 256
_PREF_BASENAMES = ("main.tex", "paper.tex", "ms.tex")
_AUX_NAME_RX = re.compile(
    r"(?:^|[_\-.])(?:supp\w*|si|sm|esm|appendi\w*|app|support\w*|"
    r"rebuttal|response|reply|old|archive\w*|backup|bak|prev\w*|obsolete)"
    r"(?:[_\-.]|$)",
    re.IGNORECASE,
)
_AUX_TITLE_RX = re.compile(
    r"(?:^\s*(?:supplement(?:ary|s|al)?|supporting\s+information|"
    r"appendi(?:x|ces))(?:\s+(?:material|information|document|file|online))?"
    r"\s*\.?\s*$"
    r"|[-–—:;(\[]\s*(?:supplement(?:ary|s|al)?|supporting\s+information|"
    r"appendi(?:x|ces))[\w\s,.-]*$)",
    re.IGNORECASE,
)
_TITLE_ARG_RX = re.compile(
    r"\\title\*?\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\}){0,400})"
)


def _norm_virtual_key(name: str) -> str | None:
    name = name.strip().strip('"').strip()
    if not name or name.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", name):
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _filecontents_bodies(kept: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _FILECONTENTS_BEGIN_RX.finditer(kept):
        end = re.compile(r"\\end\{" + re.escape(m.group(1)) + r"\}").search(
            kept, m.end()
        )
        key = _norm_virtual_key(m.group(2))
        if key is not None and key not in out:
            out[key] = kept[m.end() : end.start() if end else len(kept)]
        if len(out) >= _VIRTUAL_MEMBER_CAP:
            break
    return out


def _input_names(name: str) -> Iterator[str]:
    names = [name] if Path(name).suffix else [name + ext for ext in _MAIN_TEX_SUFFIXES]
    for fname in names:
        if Path(fname).suffix.lower() in _MAIN_TEX_SUFFIXES:
            yield fname


def _resolve_virtual(
    root: Path, decl_dir: Path, name: str, virtual: Mapping[str, str]
) -> tuple[Path, str] | None:
    try:
        decl_rel = decl_dir.relative_to(root).as_posix()
    except ValueError:
        decl_rel = ""
    if decl_rel == ".":
        decl_rel = ""
    for fname in _input_names(name):
        for base in (decl_rel, ""):
            key = f"{base}/{fname}" if base else fname
            body = virtual.get(key)
            if body is not None:
                return root / key, body
    return None


def _resolve_input(root: Path, decl_dir: Path, name: str) -> Path | None:
    for fname in _input_names(name):
        for base in (decl_dir, root):
            cand = safe_resolve(base / fname)
            if cand is not None and safe_is_file(cand) and cand.is_relative_to(root):
                return cand
    return None


def _walk_inputs(
    root: Path,
    seeds: list[tuple[Path, str]],
    virtual: Mapping[str, str] | None = None,
    text_cache: Mapping[Path, str] | None = None,
) -> Iterator[tuple[Path, str]]:
    vmap: Mapping[str, str] = virtual if virtual is not None else {}
    seen = {src for src, _vis in seeds}
    queue = list(seeds)
    while queue and len(seen) <= _MASS_FILE_CAP:
        src, vis = queue.pop()
        for _match, name in iter_input_args(vis):
            if name is None:
                continue
            tgt = _resolve_input(root, src.parent, name)
            if tgt is None and vmap:
                hit = _resolve_virtual(root, src.parent, name, vmap)
                if hit is not None and hit[0] not in seen:
                    tgt, body = hit
                    seen.add(tgt)
                    sub = visible_tex(body)
                    queue.append((tgt, sub))
                    yield tgt, sub
                    continue
            if tgt is None or tgt in seen:
                continue
            seen.add(tgt)
            sub: str | None = None
            if text_cache is not None:
                sub = text_cache.get(tgt)
            if sub is None:
                raw = _read_tex(tgt)
                if raw is None:
                    continue
                sub = visible_tex(raw)
            queue.append((tgt, sub))
            yield tgt, sub


def _closure_has_document(
    root: Path,
    main: Path,
    text: str,
    virtual: Mapping[str, str] | None = None,
    text_cache: Mapping[Path, str] | None = None,
) -> bool:
    if BEGIN_DOC_RX.search(text):
        return True
    return any(
        BEGIN_DOC_RX.search(sub)
        for _tgt, sub in _walk_inputs(root, [(main, text)], virtual, text_cache)
    )


def _closure_has_docclass(
    root: Path,
    main: Path,
    text: str,
    virtual: Mapping[str, str] | None = None,
    text_cache: Mapping[Path, str] | None = None,
) -> bool:
    if DOCCLASS_RX.search(text):
        return True
    return any(
        DOCCLASS_RX.search(sub)
        for _tgt, sub in _walk_inputs(root, [(main, text)], virtual, text_cache)
    )


def _body_mass(
    root: Path,
    main: Path,
    body: str,
    virtual: Mapping[str, str] | None = None,
    text_cache: Mapping[Path, str] | None = None,
) -> int:
    mass = len(re.sub(r"\s", "", body))
    for _tgt, sub in _walk_inputs(root, [(main, body)], virtual, text_cache):
        mass += len(re.sub(r"\s", "", sub))
    return mass


def find_main_tex(root: Path) -> Path | None:  # noqa: C901, PLR0912 -- 候选过滤与排序启发式平铺
    r"""定位工程主 ``.tex`` 文件。"""
    resolved = root.resolve()
    scanned: list[tuple[Path, str, str]] = []
    kept_views: list[str] = []
    for p in sorted(_iter_files(root, _MAIN_TEX_SUFFIXES)):
        raw = _read_tex(p)
        if raw is None:
            continue
        scanned.append((p.resolve(), p.relative_to(root).as_posix(), visible_tex(raw)))
        if "filecontents" in raw:
            kept_views.append(mask_tex(raw, keep_verbatim=True))
    virtual: dict[str, str] = {}
    for kept in kept_views:
        for key, body in _filecontents_bodies(kept).items():
            virtual.setdefault(key, body)

    text_cache = {p: text for p, _rel, text in scanned}

    candidates = []
    bodies = {}
    tpl: dict[str, bool] = {}
    aux: dict[str, bool] = {}

    def _admit(rel: str, text: str) -> None:
        candidates.append(rel)
        bodies[rel] = BEGIN_DOC_RX.split(text, maxsplit=1)[-1]
        dc = DOCCLASS_DECL_RX.search(text)
        tpl[rel] = bool(dc and dc.group(2) and "\\" in dc.group(2))
        parts = Path(rel).parts
        tm = _TITLE_ARG_RX.search(text)
        aux[rel] = bool(
            _AUX_NAME_RX.search(Path(rel).stem)
            or any(_AUX_NAME_RX.search(seg) for seg in parts[:-1])
            or (tm and _AUX_TITLE_RX.search(tm.group(1)))
        )

    for p, rel, text in scanned:
        if not DOCCLASS_RX.search(text):
            continue
        if not _closure_has_document(resolved, p, text, virtual, text_cache):
            continue
        _admit(rel, text)
    if not candidates:
        # 二遍：兼容 docclass 仅通过 \input 闭包提供的编排壳
        for p, rel, text in scanned:
            if not (
                BEGIN_DOC_RX.search(text)
                or INPUT_BRACED_RX.search(text)
                or INPUT_BARE_RX.search(text)
            ):
                continue
            if not _closure_has_document(resolved, p, text, virtual, text_cache):
                continue
            if not _closure_has_docclass(resolved, p, text, virtual, text_cache):
                continue
            _admit(rel, text)
    if not candidates:
        return None

    def language_rank(path: str) -> bool:
        body = bodies[path]
        letters = sum(c.isalpha() for c in body)
        latin = len(re.findall(r"[A-Za-z]", body))
        return letters > 0 and latin < letters / 2

    masses = {
        rel: _body_mass(
            resolved,
            (resolved / rel).resolve(),
            bodies[rel],
            virtual,
            text_cache,
        )
        for rel in candidates
    }

    # 名加成仅限最浅候选层，避免子目录 main.tex 抢槽
    pref_depth = min(len(Path(rel).parts) for rel in candidates)

    candidates.sort(
        key=lambda p: (
            aux[p],
            not (Path(p).name in _PREF_BASENAMES and len(Path(p).parts) <= pref_depth),
            language_rank(p),
            tpl[p],
            len(Path(p).parts),
            -len(str(masses[p])),
            -(root / p).stat().st_size,
        )
    )
    return root / candidates[0]


_PLAIN_TEX_RE = re.compile(
    r"\\magnification\b|\\magstep\b|\\bye\b|\\font\\|\\end\b(?!\s*\{)"
    r"|\\input\s*\{?\s*(?:harvmac|phyzzx|amstex|amsppt|epsf|jytex|mn|texinfo)\b"
)


def classify_no_main(root: Path) -> str | None:
    r"""将 ``find_main_tex`` 空池归因为 ``latex209`` / ``plain_tex`` / ``garbage`` / ``None``。"""
    has_ds = has_bd = plain = False
    for p in _iter_files(root, _MAIN_TEX_SUFFIXES):
        raw = _read_tex(p)
        if raw is None:
            continue
        vis = visible_tex(raw)
        if DOCCLASS_ONLY_RX.search(vis):
            return None
        has_ds |= DOCSTYLE_RX.search(vis) is not None
        has_bd |= BEGIN_DOC_RX.search(vis) is not None
        plain |= _PLAIN_TEX_RE.search(vis) is not None
    if has_ds:
        return "latex209"
    if has_bd:
        return None
    if plain:
        return "plain_tex"
    return "garbage"
