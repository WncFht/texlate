r"""全仓唯一导言区注入器（``PreamblePatcher``、``Anchor``、``PatchResult``）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from texlate.compile.contracts import group_end
from texlate.core.texscan import (
    BEGIN_DOC_RX,
    DOCCLASS_RX,
    TexMask,
    iter_depth,
    iter_depth0,
)
from texlate.core.text import apply_edits
from texlate.latex.tables import REGISTRY, EnvFlags

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from texlate.compile.project.graph import ProjectGraph

__all__ = [
    "Anchor",
    "PatchResult",
    "PreamblePatcher",
    "find_docclass_ends",
    "sentinel_wrap",
    "splice_after_seams",
    "splice_before_document",
]

# 遮盖视图会抹平逐字 opener，行尾探测须查原文
_ENV_OPEN_RE: Final = re.compile(
    r"\\begin\s*\{(?:"
    + "|".join(re.escape(e) for e in sorted(REGISTRY.envs_with(EnvFlags.OPAQUE_BODY)))
    + r")\}"
)
_DOCCLASS_SCAN_LIMIT: Final = 4000
_DEF_CMD_RX: Final = re.compile(
    r"\\(?:(?:new|renew|provide)command|DeclareRobustCommand|def|gdef|edef|xdef)"
    r"\*?\s*\{?\\([a-zA-Z@]+)\}?"
)
_COND_OPEN_RX: Final = re.compile(r"\\if[a-zA-Z@]*")
_COND_CLOSE_RX: Final = re.compile(r"\\fi(?![a-zA-Z@])")
_COND_DECL_RX: Final = re.compile(r"\\newif(?![a-zA-Z@])")
_LEADING_MAGIC_RX: Final = re.compile(
    r"(?:[ \t]*%+\s*(?:!\s*TEX\b|arara:)[^\n]*(?:\r?\n|$))+",
    re.IGNORECASE,
)
_INPUT_HOP_CAP: Final = 64


class Anchor(StrEnum):
    r"""导言区注入锚点位置。"""

    BEFORE_DOCCLASS = "before_docclass"
    AFTER_DOCCLASS = "after_docclass"
    BEFORE_DOCUMENT = "before_document"


@dataclass(frozen=True, slots=True)
class PatchResult:
    """``PreamblePatcher.inject_preamble`` 结构化返回结果。"""

    status: Literal["injected", "already", "no-seam", "unreadable", "write-failed"]
    target: Path | None = None
    target_rel: str | None = None
    input_hop: str | None = None

    @property
    def applied(self) -> bool:
        """是否实际完成写入。"""
        return self.status == "injected"


def _trailing_arg(vis: str, pos: int) -> int | None:
    n, j = len(vis), pos
    while j < n and vis[j] in " \t":
        j += 1
    if j < n and vis[j] == "\n":
        j += 1
        while j < n and vis[j] in " \t":
            j += 1
        if j >= n or vis[j] == "\n":
            return None  # 空行 = \par，终止实参扫描
    return j if j < n and vis[j] in "{[" else None


def _docclass_close(vis: str, start: int) -> int:  # noqa: C901 -- 遮盖视图词法扫描状态机
    j, n = start, len(vis)
    db = dc = 0
    seen_brace = False
    while j < n:
        c = vis[j]
        if not seen_brace and db == 0 and c not in "[{ \t\n\r":
            return start
        if c == "\\":
            j += 2
            continue
        if c == "[":
            db += 1
        elif c == "]":
            db -= 1
        elif c == "{":
            dc += 1
            seen_brace = True
        elif c == "}":
            dc -= 1
            if seen_brace and dc == 0 and db <= 0:
                arg = _trailing_arg(vis, j + 1)
                if arg is not None and vis[arg] == "[":
                    return group_end(vis, arg)
                return j + 1
        if j - start > _DOCCLASS_SCAN_LIMIT:
            break
        j += 1
    return j


def _seam_after_close(tex: str, vis: str, close: int) -> tuple[int, int]:
    eol = tex.find("\n", close)
    lineno = tex.count("\n", 0, close) + 1
    tail = vis[close : eol if eol >= 0 else len(vis)]
    raw_tail = tex[close : eol if eol >= 0 else len(tex)]
    insert = (
        eol
        if eol >= 0 and not tail.strip() and not _ENV_OPEN_RE.search(raw_tail)
        else close
    )
    return insert, lineno


def _nested_construct_end(vis: str, start: int, depth: int) -> int:
    n, i, d = len(vis), start, depth
    while i < n and d > 0:
        c = vis[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            d += 1
        elif c == "}":
            d -= 1
        i += 1
    while (arg := _trailing_arg(vis, i)) is not None:
        i = group_end(vis, arg)
    return i


def _def_body_spans(vis: str) -> list[tuple[str, int, int, int]]:
    spans: list[tuple[str, int, int, int]] = []
    n = len(vis)
    for m in _DEF_CMD_RX.finditer(vis):
        i = m.end()
        while i < n and vis[i] in " \t\r\n":
            i += 1
        while i < n and vis[i] == "[":
            i = group_end(vis, i)
            while i < n and vis[i] in " \t\r\n":
                i += 1
        brace = vis.find("{", i)
        if brace >= 0:
            spans.append((m.group(1), m.start(1) - 1, brace, group_end(vis, brace)))
    return spans


def _macro_proxy_seams(
    tex: str, vis: str, defs: list[tuple[str, int, int, int]]
) -> list[tuple[int, int, str]]:
    proxy: dict[str, str] = {}
    def_sites: set[int] = set()
    for name, tok_pos, brace, body_end in defs:
        dm = DOCCLASS_RX.search(vis, brace, body_end)
        if dm is not None:
            proxy[name] = dm.group(1)
            def_sites.add(tok_pos)
    if not proxy:
        return []
    invoke_re = re.compile(rf"\\(?:{'|'.join(sorted(proxy))})(?![a-zA-Z@])")
    hits: list[tuple[int, int, str]] = []
    for m in iter_depth0(invoke_re, vis):
        if m.start() in def_sites:
            continue
        eol = tex.find("\n", m.end())
        hits.append(
            (
                len(tex) if eol < 0 else eol,
                tex.count("\n", 0, m.start()) + 1,
                proxy.get(m.group(0)[1:], "documentclass"),
            )
        )
    return hits


def find_docclass_ends(
    tex: str, *, vis: str | None = None
) -> list[tuple[int, int, str]]:
    r"""返回所有可用的 ``\documentclass``/``\documentstyle`` 注入缝 ``(pos, lineno, cmd)``。"""
    masked = vis if vis is not None else TexMask.build(tex).masked
    hits: list[tuple[int, int, str]] = []
    seen_pos: set[int] = set()
    def_spans: list[tuple[str, int, int, int]] | None = None
    for m, depth in iter_depth(DOCCLASS_RX, masked):
        if depth == 0:
            close = _docclass_close(masked, m.end())
            if close > 0 and masked[close - 1] in "}]":
                insert, lineno = _seam_after_close(tex, masked, close)
            else:
                eol = tex.find("\n", m.end())
                insert = len(tex) if eol < 0 else eol
                lineno = tex.count("\n", 0, m.start()) + 1
        else:
            if def_spans is None:
                def_spans = _def_body_spans(masked)
            if any(b <= m.start() < e for _n, _t, b, e in def_spans):
                continue
            insert, lineno = _seam_after_close(
                tex, masked, _nested_construct_end(masked, m.end(), depth)
            )
        if insert not in seen_pos:
            seen_pos.add(insert)
            hits.append((insert, lineno, m.group(1)))
    if not hits and def_spans:
        hits = _macro_proxy_seams(tex, masked, def_spans)
    hits.sort()
    return hits


def _conditional_delta(vis: str) -> int:
    return (
        len(_COND_OPEN_RX.findall(vis))
        - len(_COND_CLOSE_RX.findall(vis))
        - len(_COND_DECL_RX.findall(vis))
    )


def _before_docclass_pos(tex: str) -> int:
    """跳过文件头 BOM 与连续 ``% !TEX`` / ``% arara:`` 魔法注释行。"""
    pos = 1 if tex.startswith("\ufeff") else 0
    if m := _LEADING_MAGIC_RX.match(tex, pos):
        return m.end()
    return pos


def _balance_or_fallback(tex: str, vis: str, out: str, block: str, n: int) -> str:
    expect = _conditional_delta(vis) + n * _conditional_delta(
        TexMask.build(block).masked
    )
    if _conditional_delta(TexMask.build(out).masked) == expect:
        return out
    # \documentclass 前禁用 \usepackage，降为 \RequirePackage
    safe_block = re.sub(r"\\usepackage(?![a-zA-Z@])", r"\\RequirePackage", block)
    m = DOCCLASS_RX.search(vis)
    pos = m.start() if m else _before_docclass_pos(tex)
    return tex[:pos] + "\n" + safe_block + "\n" + tex[pos:]


def sentinel_wrap(
    block: str, sentinel: str, *, what: str, why: str = "multi-seam"
) -> str:
    r"""用 e-TeX ``\ifcsname`` 包裹注入块，保证多缝与含 ``:`` 哨兵名幂等安全。"""
    if not sentinel:
        return block
    return (
        f"% texlate: {what} ({why} idempotent)\n"
        f"\\ifcsname {sentinel}\\endcsname\\else\n"
        f"\\expandafter\\def\\csname {sentinel}\\endcsname{{1}}%\n" + block + "\\fi\n"
    )


def splice_after_seams(
    tex: str,
    hits: list[tuple[int, int, str]],
    block: str,
    *,
    vis: str | None = None,
) -> str:
    r"""在全部 ``\documentclass`` 缝后插入 ``block``，失衡时回退 ``\documentclass`` 前。"""
    if not hits:
        return tex
    out = apply_edits(
        tex, [(pos, pos, "\n" + block) for pos, _ln, _c in hits], preserve_lines=True
    )
    masked = vis if vis is not None else TexMask.build(tex).masked
    return _balance_or_fallback(tex, masked, out, block, len(hits))


def splice_before_document(
    tex: str,
    block: str,
    *,
    after: int | None = None,
    sentinel: str = "TeXlateMathFB",
    vis: str | None = None,
) -> str:
    r"""在 ``after`` 之后全部深度 0 ``\begin{document}`` 前插入 ``block``。"""
    masked = vis if vis is not None else TexMask.build(tex).masked
    positions = sorted(
        {
            m.start()
            for m in iter_depth0(BEGIN_DOC_RX, masked)
            if after is None or m.start() > after
        }
    )
    if not positions:
        return tex
    payload = (
        sentinel_wrap(block, sentinel, what=sentinel, why="multi-bd")
        if len(positions) > 1
        else block
    )
    out = apply_edits(
        tex, [(pos, pos, "\n" + payload) for pos in positions], preserve_lines=True
    )
    return _balance_or_fallback(tex, masked, out, payload, len(positions))


def _format_block(block: str, sentinel: str, *, tag_sentinel: bool) -> str:
    body = f"% {sentinel}\n{block}" if tag_sentinel and sentinel not in block else block
    return body if body.endswith("\n") else body + "\n"


def _already_injected(
    text: str, block: str, sentinel: str, extra_markers: tuple[str, ...]
) -> bool:
    if sentinel and sentinel in text:
        return True
    if any(marker and marker in text for marker in extra_markers):
        return True
    stripped = block.strip()
    return bool(stripped) and stripped in text


class PreamblePatcher:
    r"""基于单源 ``ProjectGraph`` 与 L0 ``TexMask`` 的统一导言区注入器。"""

    def __init__(
        self,
        graph: ProjectGraph,
        *,
        writer: Callable[[Path, str], None] | None = None,
    ) -> None:
        """绑定工程依赖图与可选统一写入器（如 ``FixContext.write``）。"""
        self.graph = graph
        self._writer = writer

    def _rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.graph.resolved_root).as_posix()
        except ValueError:
            return path.name

    def find_preamble_hops(self, entry: Path) -> list[tuple[Path, int]]:
        r"""返回主文件首个 ``\begin{document}`` 之前的一跳 ``\input`` 候选 ``(target, start_pos)``。"""
        hops: list[tuple[Path, int]] = []
        for edge in self.graph.iter_refs(
            entry,
            preamble_only=True,
            include_virtual=False,
            strip_dead_tail=False,
        ):
            if edge.cmd != "input" or edge.target is None:
                continue
            hops.append((edge.target, edge.span[0]))
            if len(hops) >= _INPUT_HOP_CAP:
                break
        return hops

    @staticmethod
    def _patch_text(  # noqa: PLR0913 -- 单遍注入内部核心
        text: str,
        vis: str,
        payload: str,
        *,
        anchor: Anchor,
        sentinel: str,
        allow_docclass_fallback: bool,
        after: int | None,
        hits: list[tuple[int, int, str]] | None = None,
    ) -> str:
        if anchor is Anchor.BEFORE_DOCCLASS:
            pos = _before_docclass_pos(text)
            if pos > 0 and text[pos - 1] != "\n":
                payload = "\n" + payload
            return text[:pos] + payload + text[pos:]
        has_bd = any(
            after is None or m.start() > after for m in iter_depth0(BEGIN_DOC_RX, vis)
        )
        if anchor is Anchor.AFTER_DOCCLASS or (not has_bd and allow_docclass_fallback):
            seams = hits if hits is not None else find_docclass_ends(text, vis=vis)
            if seams:
                wrapped = (
                    sentinel_wrap(payload, sentinel, what=sentinel)
                    if len(seams) > 1
                    else payload
                )
                return splice_after_seams(text, seams, wrapped, vis=vis)
        if has_bd:
            return splice_before_document(
                text, payload, after=after, sentinel=sentinel, vis=vis
            )
        return text

    def _commit(
        self, target: Path, new_text: str, *, input_hop: str | None = None
    ) -> PatchResult:
        if self._writer is not None:
            self._writer(target, new_text)
        else:
            try:
                target.write_text(new_text, encoding="utf-8", newline="")
            except OSError:
                return PatchResult(status="write-failed", target=target)
        self.graph.put_text(target, new_text)
        return PatchResult(
            status="injected",
            target=target,
            target_rel=self._rel(target),
            input_hop=input_hop,
        )

    def _try_hops(  # noqa: PLR0913 -- 一跳导言子件回退
        self,
        main_path: Path,
        block: str,
        payload: str,
        *,
        anchor: Anchor,
        sentinel: str,
        extra_markers: tuple[str, ...],
    ) -> PatchResult:
        for hop, _pos in self.find_preamble_hops(main_path):
            sub = self.graph.read(hop)
            if sub is None:
                continue
            sub_vis = self.graph.visible(hop)
            hits = find_docclass_ends(sub, vis=sub_vis)
            if not hits:
                continue
            hop_rel = self._rel(hop)
            if _already_injected(sub, block, sentinel, extra_markers):
                return PatchResult(
                    status="already", target=hop, target_rel=hop_rel, input_hop=hop_rel
                )
            new_sub = self._patch_text(
                sub,
                sub_vis,
                payload,
                anchor=anchor,
                sentinel=sentinel,
                allow_docclass_fallback=True,
                after=None,
                hits=hits,
            )
            if new_sub != sub:
                return self._commit(hop, new_sub, input_hop=hop_rel)
        return PatchResult(status="no-seam")

    def inject_preamble(  # noqa: PLR0913 -- 精简公开注入接口
        self,
        block: str,
        *,
        anchor: Anchor,
        sentinel: str,
        allow_subfile_fallback: bool = True,
        extra_markers: tuple[str, ...] = (),
        tag_sentinel: bool = False,
        after: int | None = None,
    ) -> PatchResult:
        r"""幂等注入导言区宏块；主文件无可用锚点时可选回退 ``AFTER_DOCCLASS`` 或一跳 ``\input`` 子件。"""
        main_path = self.graph.main
        if main_path is None:
            return PatchResult(status="no-seam")
        text = self.graph.read(main_path)
        if text is None:
            return PatchResult(status="unreadable", target=main_path)
        if _already_injected(text, block, sentinel, extra_markers):
            return PatchResult(
                status="already", target=main_path, target_rel=self._rel(main_path)
            )
        payload = _format_block(block, sentinel, tag_sentinel=tag_sentinel)
        new_text = self._patch_text(
            text,
            self.graph.visible(main_path),
            payload,
            anchor=anchor,
            sentinel=sentinel,
            allow_docclass_fallback=allow_subfile_fallback,
            after=after,
        )
        if new_text != text:
            return self._commit(main_path, new_text)
        if not allow_subfile_fallback or anchor is Anchor.BEFORE_DOCCLASS:
            return PatchResult(status="no-seam")
        return self._try_hops(
            main_path,
            block,
            payload,
            anchor=anchor,
            sentinel=sentinel,
            extra_markers=extra_markers,
        )
