r"""主 TeX 文件定位与空池归因（基于单源 ``ProjectGraph``）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from texlate.compile.contracts import visible_tex
from texlate.compile.project.graph import MAIN_TEX_SUFFIXES, ProjectGraph
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    DOCCLASS_DECL_RX,
    DOCCLASS_ONLY_RX,
    DOCCLASS_RX,
    DOCSTYLE_RX,
    INPUT_BARE_RX,
    INPUT_BRACED_RX,
)

from .prepare import iter_project_files as _iter_files
from .prepare import read_tex_safe as _read_tex

if TYPE_CHECKING:
    from re import Pattern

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
_WS_RX = re.compile(r"\s")


def _closure_has(graph: ProjectGraph, entry: Path, rx: Pattern[str]) -> bool:
    return any(
        rx.search(graph.visible(p))
        for p in graph.iter_closure(entry, order="dfs", strip_dead_tail=False)
    )


def _body_mass(graph: ProjectGraph, entry: Path, body: str) -> int:
    mass = len(_WS_RX.sub("", body))
    for p in graph.iter_closure(
        entry,
        order="dfs",
        strip_dead_tail=False,
        vis_overrides={entry: body},
    ):
        if p == entry:
            continue
        mass += len(_WS_RX.sub("", graph.visible(p)))
    return mass


def find_main_tex(root: Path) -> Path | None:  # noqa: C901 -- 候选过滤与排序启发式平铺
    r"""定位工程主 ``.tex`` 文件。"""
    resolved = root.resolve()
    graph = ProjectGraph(resolved)
    paths = sorted(_iter_files(root, MAIN_TEX_SUFFIXES))
    graph.load_filecontents(paths)

    scanned: list[tuple[Path, str, str]] = []
    for p in paths:
        if graph.read(p) is None:
            continue
        scanned.append((p.resolve(), p.relative_to(root).as_posix(), graph.visible(p)))

    candidates: list[str] = []
    bodies: dict[str, str] = {}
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
        if DOCCLASS_RX.search(text) and _closure_has(graph, p, BEGIN_DOC_RX):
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
            if _closure_has(graph, p, BEGIN_DOC_RX) and _closure_has(
                graph, p, DOCCLASS_RX
            ):
                _admit(rel, text)
    if not candidates:
        return None

    def language_rank(path: str) -> bool:
        body = bodies[path]
        letters = sum(c.isalpha() for c in body)
        latin = len(re.findall(r"[A-Za-z]", body))
        return letters > 0 and latin < letters / 2

    masses = {
        rel: _body_mass(graph, (resolved / rel).resolve(), bodies[rel])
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
    for p in _iter_files(root, MAIN_TEX_SUFFIXES):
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
