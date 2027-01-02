r"""``latex.reconstruct.core``: pieces 拼接、DAG 展开、原地 DMATH 标点与单遍 ``SpanLedger``。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from texlate.core.models import normalize_kind
from texlate.core.texscan import needs_seam_space
from texlate.latex.model import PhMeta, ScanResult, SiteFlags
from texlate.latex.placeholder import CHUNK_RX, PH_RX
from texlate.latex.reconstruct.fix import (
    DMATH_PUNCT_MAP,
    PAR_RUN_RX,
    POST_DMATH_LEAD_RX,
    apply_post_fixes_mapped,
    seg_join,
    transform_zh_chunk,
    translation_tokens,
)
from texlate.latex.reconstruct.mark import (
    _MARK_ALIGN_ENVS,
    _MARK_MOVING_CTX,
    _MARK_ROW_HEAD_RX,
    _MARK_ROW_TAIL_RX,
    _MARK_SKIP_CTX,
    TLXS_OPEN_RX,
    _cs_flags,
    _open_cs,
    _pending_arg,
    _pending_opt_arg,
)
from texlate.latex.reconstruct.math_mark import (
    MATH_PH_RX,
    collect_math_marks,
    inject_display_inner_mark,
)
from texlate.latex.reconstruct.sent_mark import (
    TLXS_NON_PROSE_CTX,
    apply_tlxs_marks,
    compute_en_atomic_groups,
    resolve_chunk_tlxs_groups,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

log = logging.getLogger(__name__)

_DMATH_SKIP_TAIL_RX = re.compile(
    r"(?:[ \t]+"
    r"|%[^\r\n]*"
    r"|\\TlxSE\{\}"
    r"|\\Tlx(?:ME|DE)\{\d+\}"
    r")+"
)
_DMATH_PUNCT_SKIP_RX = re.compile(r"(?:[ \t]*\r?\n)?[ \t]*([，。；：、,.;:]+)")
_DMATH_BLOCK_AFTER_RX = re.compile(
    r"(?:"
    r"[ \t]*\r?\n[ \t]*\r?\n"
    r"|(?:[ \t]*\r?\n)?[ \t]*(?:"
    r"\\par(?![a-zA-Z@])"
    r"|\\(?:begin|end)\s*\{"
    r"|\\\["
    r"|\$\$"
    r"|\\item(?![a-zA-Z@])"
    r"|\\(?:sub)*section\*?(?![a-zA-Z@])"
    r"|\\vspace\*?(?![a-zA-Z@])"
    r")"
    r")"
)
_BLOCK_SITE_MASK = (
    SiteFlags.IN_SOUL_CS
    | SiteFlags.IN_NONTEXT_CS
    | SiteFlags.IN_ENV_ARGS
    | SiteFlags.IN_MATH
)


@dataclass(slots=True)
class ReconstructResult:
    """``reconstruct_doc`` 结构化输出（不含跨层可变 ``tlxs_groups`` 状态）。"""

    text: str
    chunk_spans: dict[int, tuple[int, int]]
    dangling_ph: set[str] = field(default_factory=set)


def _is_dmath_block_end(after: str) -> bool:
    pos = 0
    n = len(after)
    skipped_punct = False
    while pos < n:
        if (m := _DMATH_SKIP_TAIL_RX.match(after, pos)) is not None:
            pos = m.end()
            continue
        if (
            not skipped_punct
            and (pm := _DMATH_PUNCT_SKIP_RX.match(after, pos)) is not None
            and ".." not in pm.group(1)
        ):
            pos = pm.end()
            skipped_punct = True
            continue
        break
    return pos >= n or _DMATH_BLOCK_AFTER_RX.match(after, pos) is not None


def _shift_spans_after_strip(
    spans: dict[int, tuple[int, int]],
    cut_lo: int,
    cut_hi: int,
    new_len: int,
) -> dict[int, tuple[int, int]]:
    if not spans or cut_hi <= cut_lo:
        return spans
    removed = cut_hi - cut_lo

    def _adj(pos: int) -> int:
        if pos >= cut_hi:
            return min(new_len, max(0, pos - removed))
        if pos > cut_lo:
            return min(new_len, cut_lo)
        return min(new_len, max(0, pos))

    out: dict[int, tuple[int, int]] = {}
    for cid, (s, e) in spans.items():
        ns = _adj(s)
        ne = max(ns, _adj(e))
        out[cid] = (ns, ne)
    return out


def _apply_pending_dmath(  # noqa: PLR0913 -- 邻接标点状态直传
    prev_seg: str,
    prev_spans: dict[int, tuple[int, int]],
    pending: tuple[PhMeta, int],
    nxt: str,
    nxt_spans: dict[int, tuple[int, int]] | None = None,
    *,
    prior_nl: int = 0,
) -> tuple[str, dict[int, tuple[int, int]], str, dict[int, tuple[int, int]], bool]:
    """原地处理 ``[[DMATH_n]]`` 紧邻后继段（块内/跨 Chunk/跨 Piece）的前导标点并同步投影区间。"""
    meta, tail_off = pending
    out_nxt_spans = nxt_spans if nxt_spans is not None else {}
    if nxt == r"\TlxSE{}":
        return prev_seg, prev_spans, nxt, out_nxt_spans, False
    if nxt.strip() == "":
        return prev_seg, prev_spans, nxt, out_nxt_spans, prior_nl + nxt.count("\n") >= 2  # noqa: PLR2004
    lead_skip = m0.end() if (m0 := TLXS_OPEN_RX.match(nxt)) is not None else 0
    m = POST_DMATH_LEAD_RX.match(nxt, lead_skip)
    if m is not None and ".." not in m.group(2):
        ws, post_run = m.group(1), m.group(2)
        keep_ws = ws[: ws.rfind("\n") + 1] if "\n" in ws else ""
        cut_lo = lead_skip + len(keep_ws)
        cut_hi = m.end()
        new_nxt = nxt[:cut_lo] + nxt[cut_hi:]
        if meta.tail_punct:
            return (
                prev_seg,
                prev_spans,
                new_nxt,
                _shift_spans_after_strip(out_nxt_spans, cut_lo, cut_hi, len(new_nxt)),
                True,
            )
        mapped = DMATH_PUNCT_MAP.get(post_run[0]) if tail_off >= 0 else None
        ins = len(prev_seg) - tail_off
        if mapped is not None and 0 <= ins <= len(prev_seg):
            new_prev = prev_seg[:ins] + mapped + prev_seg[ins:]
            new_spans = (
                {
                    cid: (
                        s + (len(mapped) if s > ins else 0),
                        e + (len(mapped) if e > ins else 0),
                    )
                    for cid, (s, e) in prev_spans.items()
                }
                if prev_spans
                else prev_spans
            )
            return (
                new_prev,
                new_spans,
                new_nxt,
                _shift_spans_after_strip(out_nxt_spans, cut_lo, cut_hi, len(new_nxt)),
                True,
            )
    return prev_seg, prev_spans, nxt, out_nxt_spans, True


def _push_with_dmath(  # noqa: PLR0913, PLR0917 -- 邻接段拼接状态直传
    segs: list[str],
    seg_spans: list[dict[int, tuple[int, int]]],
    pending: tuple[PhMeta, int] | None,
    pending_idx: int,
    nxt: str,
    nxt_spans: dict[int, tuple[int, int]],
    nxt_dmath: tuple[PhMeta, int] | None,
) -> tuple[tuple[PhMeta, int] | None, int]:
    if pending is not None and nxt:
        prior_nl = sum(s.count("\n") for s in segs[pending_idx + 1 :])
        new_prev, new_sp, new_nxt, new_nxt_sp, consumed = _apply_pending_dmath(
            segs[pending_idx],
            seg_spans[pending_idx],
            pending,
            nxt,
            nxt_spans,
            prior_nl=prior_nl,
        )
        if new_prev != segs[pending_idx] or new_nxt != nxt:
            for j in range(pending_idx + 1, len(segs)):
                s = segs[j]
                if s.strip() == "":
                    segs[j] = s[: s.rfind("\n") + 1] if "\n" in s else ""
        segs[pending_idx] = new_prev
        seg_spans[pending_idx] = new_sp
        nxt = new_nxt
        nxt_spans = new_nxt_sp
        if consumed:
            pending = None
            pending_idx = -1
    segs.append(nxt)
    seg_spans.append(nxt_spans)
    if nxt_dmath is not None:
        return nxt_dmath, len(segs) - 1
    return pending, pending_idx


class _Expander:
    r"""``[[X_n]]`` 占位符 DAG 展开器；解析序为 ``trans_map → ph_map → chunks → 字面``。"""

    def __init__(  # noqa: PLR0913 -- 展开器配置旋钮集中声明
        self,
        res: ScanResult,
        trans_map: Mapping[str, str],
        *,
        glue_latin: bool,
        post_fix: bool = True,
        mark_seq0: int | None = None,
        math_map: Mapping[tuple[int, str], int] | None = None,
        mark_moving: bool = False,
        record_spans: bool = False,
        raw_zh_map: Mapping[int, str] | None = None,
        tlxs_is_zh: bool = False,
        sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
        en_atomic_tlxs: bool = False,
    ) -> None:
        self.res = res
        self.trans = trans_map
        self.glue_latin = glue_latin
        self.post_fix = post_fix and glue_latin
        self.memo: dict[str, str] = {}
        self.active: set[str] = set()
        self.mark = (
            {c.id: mark_seq0 + c.id for c in res.chunks}
            if mark_seq0 is not None
            else None
        )
        self.mark_moving = mark_moving
        self.record_spans = record_spans
        self._tlxs_zh = raw_zh_map if mark_seq0 is not None else None
        self._tlxs_is_zh = tlxs_is_zh
        self._tlxs_en_atomic = (
            en_atomic_tlxs
            and mark_seq0 is not None
            and not tlxs_is_zh
            and raw_zh_map is None
        )
        self._tlxs_sg: Mapping[int, Sequence[Sequence[int]] | None] = sent_groups or {}
        self._math_ids: Mapping[tuple[int, str], int] | None = (
            math_map if mark_seq0 is not None else None
        )
        self._in_document = res.doc_begin < 0
        self._cur_chunk_seq = -1
        self._in_math_depth = 0
        self._emitted_mids: set[int] = set()
        self._plain_en: _Expander | None = None
        self._plain_zh: _Expander | None = None
        self._site_flags = SiteFlags.NONE
        self._site_prev = ""
        self._site_next = ""
        self._ctx_chain: list[tuple[SiteFlags, str, str]] = []
        self._last_dmath: tuple[PhMeta, int] | None = None
        self.dangling: set[str] = set()
        self.short_arg: set[str] = {
            f"[[CHUNK_{c.id}]]"
            for c in res.chunks
            if c.context not in ("para", "item") and f"[[CHUNK_{c.id}]]" in trans_map
        }

    def _get_plain_en(self) -> _Expander:
        if self._plain_en is None:
            self._plain_en = _Expander(self.res, {}, glue_latin=False, post_fix=False)
        return self._plain_en

    def _get_plain_zh(self) -> _Expander:
        if self._plain_zh is None:
            zh_trans = (
                self.trans
                if self._tlxs_is_zh
                else translation_tokens(self.res, self._tlxs_zh)
            )
            self._plain_zh = _Expander(
                self.res, zh_trans, glue_latin=False, post_fix=False
            )
        return self._plain_zh

    def _is_tlxs_safe(self, chunk_idx: int | None, prev_out: str) -> bool:
        if (
            chunk_idx is None
            or _pending_arg(prev_out) is not None
            or not (0 <= chunk_idx < len(self.res.chunks))
        ):
            return False
        if (
            not self._tlxs_en_atomic
            and not self._tlxs_is_zh
            and (self._tlxs_zh is None or chunk_idx not in self._tlxs_zh)
        ):
            return False
        chunk = self.res.chunks[chunk_idx]
        if (chunk.context or "").lower() in TLXS_NON_PROSE_CTX:
            return False
        lead_zh = (
            self._tlxs_zh[chunk_idx].lstrip().startswith("[")
            if self._tlxs_zh is not None and chunk_idx in self._tlxs_zh
            else False
        )
        return not (
            (chunk.content.lstrip().startswith("[") or lead_zh)
            and _pending_opt_arg(prev_out)
        )

    def _apply_grouped_tlxs(self, chunk_idx: int, body: str, tlxs_seq: int) -> str:
        chunk = self.res.chunks[chunk_idx]
        raw_zh = self._tlxs_zh.get(chunk_idx) if self._tlxs_zh is not None else None
        groups = resolve_chunk_tlxs_groups(
            chunk.content,
            raw_zh,
            chunk.context or "",
            self._tlxs_sg.get(chunk_idx),
            tlxs_seq,
            self._get_plain_en().expand_body,
            None if raw_zh is None else self._get_plain_zh().expand_body,
        )
        if not groups:
            return body
        if self._tlxs_is_zh and raw_zh is not None:
            return transform_zh_chunk(
                self.res.vtex,
                chunk.span,
                apply_tlxs_marks(raw_zh, groups, side="zh"),
            )
        return apply_tlxs_marks(chunk.content, groups, side="en")

    def _maybe_apply_tlxs(
        self, chunk_idx: int | None, body: str, tlxs_seq: int | None
    ) -> str:
        if (
            tlxs_seq is None
            or chunk_idx is None
            or not (0 <= chunk_idx < len(self.res.chunks))
        ):
            return body
        if self._tlxs_en_atomic:
            chunk = self.res.chunks[chunk_idx]
            atoms = compute_en_atomic_groups(
                chunk.content,
                normalize_kind(chunk.context),
                tlxs_seq,
                self._get_plain_en().expand_body,
            )
            if not atoms:
                return body
            return apply_tlxs_marks(
                chunk.content,
                [(gid, lo, hi, lo, hi) for gid, lo, hi in atoms],
                side="en",
            )
        return self._apply_grouped_tlxs(chunk_idx, body, tlxs_seq)

    def expand(self, token: str) -> str:
        """展开单个占位符 token。"""
        text, _spans = self._expand_tracked(token)
        return text

    def _expand_tracked(
        self,
        token: str,
        *,
        chunk_idx: int | None = None,
        tlxs_seq: int | None = None,
    ) -> tuple[str, dict[int, tuple[int, int]]]:
        memoize = self.mark is None and not self.record_spans and not self.post_fix
        if memoize and token in self.memo:
            self._last_dmath = None
            return self.memo[token], {}
        if token in self.active:
            self._last_dmath = None
            return token, {}
        self.active.add(token)
        body = self.trans.get(token)
        if body is None:
            body = self.res.ph_map.get(token)
        if body is None:
            if chunk_idx is None:
                m = CHUNK_RX.fullmatch(token)
                chunk_idx = int(m.group(1)) if m is not None else -1
            if 0 <= chunk_idx < len(self.res.chunks):
                body = self.res.chunks[chunk_idx].content
            else:
                if token not in self.res.ph_reserved:
                    self.dangling.add(token)
                body = token
        body = self._maybe_apply_tlxs(chunk_idx, body, tlxs_seq)
        expanded, spans = self.expand_body_tracked(
            body, fold_par=token in self.short_arg
        )
        if memoize:
            self.memo[token] = expanded
        self.active.discard(token)
        return expanded, spans

    def set_site(self, flags: SiteFlags, prev: str, nxt: str, *, in_doc: bool) -> None:
        """写入顶层 piece 的注锚上下文（直读 ``SiteFlags``）。"""
        self._site_flags = flags
        self._site_prev = prev
        self._site_next = nxt
        self._in_document = in_doc

    def _math_chunk_unsafe(self, flags: SiteFlags) -> bool:
        if self._cur_chunk_seq < 0 or self.mark is None:
            return False
        chunk = next(
            (c for c in self.res.chunks if self.mark.get(c.id) == self._cur_chunk_seq),
            None,
        )
        if chunk is None:
            return False
        ctx = (chunk.context or "").lower()
        if ctx in _MARK_SKIP_CTX or (not self.mark_moving and ctx in _MARK_MOVING_CTX):
            return True
        env = (chunk.env or "").lower().rstrip("*")
        eff_flags = flags | chunk.flags
        return (
            env.endswith("matrix")
            or env.startswith("nice")
            or (env in _MARK_ALIGN_ENVS and bool(eff_flags & SiteFlags.IN_ALIGN_PRE))
        )

    def _math_mark_id(
        self,
        tok: str,
        site_flags: SiteFlags,
        tail: str,
        head: str,
        prev_out: str,
    ) -> int | None:
        if (
            self._math_ids is None
            or not self._in_document
            or self._in_math_depth > 0
            or MATH_PH_RX.fullmatch(tok) is None
        ):
            return None
        mid = self._math_ids.get((self._cur_chunk_seq, tok))
        if (
            mid is None
            or mid in self._emitted_mids
            or site_flags & _BLOCK_SITE_MASK
            or (not self.mark_moving and site_flags & SiteFlags.IN_MOVING_CTX)
            or self._math_chunk_unsafe(site_flags)
            or _pending_arg(prev_out) is not None
            or _MARK_ROW_TAIL_RX.search(tail)
            or _MARK_ROW_HEAD_RX.match(head)
        ):
            return None
        return mid

    def _expand_child_ph(
        self,
        tok: str,
        chunk_idx: int | None,
        tlxs_seq: int | None,
        *,
        is_math_tok: bool,
        ctx_entry: tuple[SiteFlags, str, str],
    ) -> tuple[str, dict[int, tuple[int, int]]]:
        prev_chunk_seq = self._cur_chunk_seq
        if chunk_idx is not None and self.mark is not None and chunk_idx in self.mark:
            self._cur_chunk_seq = self.mark[chunk_idx]
        if is_math_tok:
            self._in_math_depth += 1
        self._ctx_chain.append(ctx_entry)
        try:
            return self._expand_tracked(tok, chunk_idx=chunk_idx, tlxs_seq=tlxs_seq)
        finally:
            self._ctx_chain.pop()
            if is_math_tok:
                self._in_math_depth -= 1
            self._cur_chunk_seq = prev_chunk_seq

    def _mark_seq(  # noqa: PLR0911 -- anchor safety guard ladder
        self, tok: str, site_flags: SiteFlags, tail: str, head: str
    ) -> int | None:
        if self.mark is None:
            return None
        m = CHUNK_RX.fullmatch(tok)
        if not m:
            return None
        idx = int(m.group(1))
        if not (0 <= idx < len(self.res.chunks)):
            return None
        chunk = self.res.chunks[idx]
        ctx = (chunk.context or "").lower()
        if ctx in _MARK_SKIP_CTX:
            return None
        env = (chunk.env or "").lower().rstrip("*")
        if env.endswith("matrix") or env.startswith("nice") or env in _MARK_ALIGN_ENVS:
            return None
        eff_flags = site_flags | chunk.flags
        if eff_flags & _BLOCK_SITE_MASK:
            return None
        if not self.mark_moving and (
            ctx in _MARK_MOVING_CTX or eff_flags & SiteFlags.IN_MOVING_CTX
        ):
            return None
        if _MARK_ROW_TAIL_RX.search(tail) or _MARK_ROW_HEAD_RX.match(head):
            return None
        return self.mark.get(idx)

    def _wrap_dmath_and_pending(
        self,
        tok: str,
        exp: str,
        math_mid: int | None,
        post_tail: str,
        child_dmath: tuple[PhMeta, int] | None,
    ) -> tuple[str, tuple[PhMeta, int] | None]:
        dmath_meta = self.res.ph_meta.get(tok) if tok.startswith("[[DMATH_") else None
        wrap_prefix_len = 0
        inner_mark_len = 0
        inner_pos = -1
        if math_mid is not None and exp != tok:
            if tok.startswith("[[DMATH_"):
                inner_pos = dmath_meta.inner_start if dmath_meta is not None else -1
                new_exp = inject_display_inner_mark(exp, math_mid, meta=dmath_meta)
                inner_mark_len = len(new_exp) - len(exp)
                exp = new_exp
                close_cmd = "TlxDE" if _is_dmath_block_end(post_tail) else "TlxME"
            else:
                close_cmd = "TlxME"
            prefix = f"\\TlxMB{{{math_mid}}}"
            wrap_prefix_len = len(prefix)
            exp = f"{prefix}{exp}\\{close_cmd}{{{math_mid}}}"
            self._emitted_mids.add(math_mid)
        if not self.post_fix:
            return exp, None
        if dmath_meta is None or dmath_meta.is_subequations or exp == tok:
            return exp, child_dmath
        if dmath_meta.punct_insert_pos >= 0:
            shift = (
                inner_mark_len
                if inner_pos >= 0 and dmath_meta.punct_insert_pos >= inner_pos
                else 0
            )
            return exp, (
                dmath_meta,
                len(exp) - (wrap_prefix_len + dmath_meta.punct_insert_pos + shift),
            )
        return exp, ((dmath_meta, -1) if dmath_meta.tail_punct else None)

    def expand_body(self, body: str, *, fold_par: bool = False) -> str:
        r"""展开字面与占位符交错的正文体。"""
        text, _spans = self.expand_body_tracked(body, fold_par=fold_par)
        return text

    def expand_body_tracked(
        self, body: str, *, fold_par: bool = False
    ) -> tuple[str, dict[int, tuple[int, int]]]:
        """展开正文体、原地处理邻接 ``DMATH`` 标点并追踪各 ``chunk_id`` 区间。"""
        segs: list[str] = []
        seg_spans: list[dict[int, tuple[int, int]]] = []
        pending_dmath: tuple[PhMeta, int] | None = None
        pending_idx = -1
        prev_ph = False

        def push_literal(seg: str) -> None:
            nonlocal pending_dmath, pending_idx, prev_ph
            if fold_par:
                seg = PAR_RUN_RX.sub("\n", seg)
                if seg.startswith("\n") and segs and segs[-1].endswith("\n"):
                    seg = seg[1:]
            pending_dmath, pending_idx = _push_with_dmath(
                segs, seg_spans, pending_dmath, pending_idx, seg, {}, None
            )
            prev_ph = False

        def push_ph(tok: str, mstart: int, mend: int) -> None:
            nonlocal pending_dmath, pending_idx, prev_ph
            pre, post = body[:mstart], body[mend:]
            outer = (
                self._ctx_chain[-1]
                if self._ctx_chain
                else (self._site_flags, self._site_prev, self._site_next)
            )
            # 仅对译文内短前缀运行极简局部 _open_cs，叠加于上游 O(1) SiteFlags
            site_flags = outer[0] | _cs_flags(_open_cs(pre))
            tail = pre if pre.strip() else outer[1]
            head = post if post.strip() else outer[2]
            mark_hit = self._mark_seq(tok, site_flags, tail, head)
            cm = CHUNK_RX.fullmatch(tok)
            chunk_idx = int(cm.group(1)) if cm is not None else None
            is_math_tok = MATH_PH_RX.fullmatch(tok) is not None
            prev_out = (
                next((s for s in reversed(segs) if s.strip()), tail)
                if mark_hit is not None or (self._math_ids is not None and is_math_tok)
                else ""
            )
            math_mid = self._math_mark_id(tok, site_flags, tail, head, prev_out)
            tlxs_seq = (
                mark_hit
                if mark_hit is not None and self._is_tlxs_safe(chunk_idx, prev_out)
                else None
            )
            self._last_dmath = None
            ctx_flags = site_flags | (
                self.res.chunks[chunk_idx].flags
                if chunk_idx is not None and 0 <= chunk_idx < len(self.res.chunks)
                else SiteFlags.NONE
            )
            exp, child_spans = self._expand_child_ph(
                tok,
                chunk_idx,
                tlxs_seq,
                is_math_tok=is_math_tok,
                ctx_entry=(ctx_flags, tail, head),
            )
            if (
                fold_par
                and not prev_ph
                and exp.startswith("\n")
                and segs
                and segs[-1].endswith("\n")
            ):
                segs[-1] = segs[-1][:-1]
            exp, cur_dmath = self._wrap_dmath_and_pending(
                tok, exp, math_mid, post + outer[2], self._last_dmath
            )
            if (
                self.record_spans
                and chunk_idx is not None
                and 0 <= chunk_idx < len(self.res.chunks)
                and exp
            ):
                child_spans = {**child_spans, chunk_idx: (0, len(exp))}
            pending_dmath, pending_idx = _push_with_dmath(
                segs,
                seg_spans,
                pending_dmath,
                pending_idx,
                exp,
                child_spans if self.record_spans else {},
                cur_dmath,
            )
            prev_ph = True

        pos = 0
        for mm in PH_RX.finditer(body):
            push_literal(body[pos : mm.start()])
            push_ph(mm.group(0), mm.start(), mm.end())
            pos = mm.end()
        push_literal(body[pos:])
        self._last_dmath = _trailing_dmath_offset(
            segs, pending_idx, pending_dmath, glue_latin=self.glue_latin
        )
        if not self.record_spans:
            return (seg_join(segs) if self.glue_latin else "".join(segs)), {}
        return _join_with_spans(segs, seg_spans, glue_latin=self.glue_latin)


def _trailing_dmath_offset(
    segs: list[str],
    pending_idx: int,
    pending_dmath: tuple[PhMeta, int] | None,
    *,
    glue_latin: bool,
) -> tuple[PhMeta, int] | None:
    if pending_dmath is None or pending_dmath[1] < 0 or pending_idx < 0:
        return pending_dmath
    trailing = 0
    prev_s = segs[pending_idx]
    for seg in segs[pending_idx + 1 :]:
        if not seg:
            continue
        if glue_latin and prev_s and needs_seam_space(prev_s, seg):
            trailing += 1
        trailing += len(seg)
        prev_s = seg
    return (
        (pending_dmath[0], pending_dmath[1] + trailing) if trailing else pending_dmath
    )


def _join_with_spans(
    segs: list[str],
    seg_spans: list[dict[int, tuple[int, int]]],
    *,
    glue_latin: bool,
) -> tuple[str, dict[int, tuple[int, int]]]:
    """与 ``seg_join`` / ``"".join`` 逐字节等价拼接，同时精确累加 chunk 偏移。"""
    out_parts: list[str] = []
    merged: dict[int, tuple[int, int]] = {}
    offset = 0
    for seg, sp in zip(segs, seg_spans, strict=True):
        if glue_latin and out_parts and seg and needs_seam_space(out_parts[-1], seg):
            out_parts.append(" ")
            offset += 1
        if sp:
            for cid, (s, e) in sp.items():
                merged.setdefault(cid, (offset + s, offset + e))
        if seg:
            out_parts.append(seg)
            offset += len(seg)
    return "".join(out_parts), merged


def make_snippet_expander(
    res: ScanResult,
    translations: Mapping[int, str] | None = None,
) -> Callable[[str], str]:
    """构建可复用的单文件片段展开器（``O(N)`` 缓存复用，切断对 ``_Expander`` 的私有导入）。"""
    trans_map = translation_tokens(res, translations) if translations else {}
    return _Expander(res, trans_map, glue_latin=False, post_fix=False).expand_body


def reconstruct_doc(  # noqa: PLR0913 -- 重建参数面集中声明
    res: ScanResult,
    translations: Mapping[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    math_map: Mapping[tuple[int, str], int] | None = None,
    mark_moving: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    raw_zh_map: Mapping[int, str] | None = None,
    tlxs_is_zh: bool | None = None,
    en_atomic_tlxs: bool = False,
    post_fix: bool = True,
    record_spans: bool = True,
) -> ReconstructResult:
    """单遍重建文档：透传 ``math_map``、原地处理 ``DMATH`` 标点并经 ``SpanLedger`` 投影区间。"""
    glue_latin = translations is not None
    marking = mark_seq0 is not None
    eff_tlxs_is_zh = bool(translations) if tlxs_is_zh is None else tlxs_is_zh
    eff_raw_zh: Mapping[int, str] | None = (
        translations if eff_tlxs_is_zh else raw_zh_map
    )
    eff_post_fix = bool(translations) and post_fix
    ex = _Expander(
        res,
        translation_tokens(res, translations),
        glue_latin=glue_latin,
        post_fix=eff_post_fix,
        mark_seq0=mark_seq0 if marking else None,
        math_map=math_map,
        mark_moving=mark_moving,
        record_spans=record_spans,
        raw_zh_map=eff_raw_zh,
        tlxs_is_zh=eff_tlxs_is_zh,
        sent_groups=sent_groups,
        en_atomic_tlxs=en_atomic_tlxs,
    )
    out: list[str] = []
    out_spans: list[dict[int, tuple[int, int]]] = []
    pending_dmath: tuple[PhMeta, int] | None = None
    pending_idx = -1
    doc_begin = res.doc_begin
    for i, p in enumerate(res.pieces):
        in_doc = (
            True
            if doc_begin < 0
            else (not (p.flags & SiteFlags.IN_PREAMBLE) and p.span.start >= doc_begin)
        )
        if marking:
            ex.set_site(
                p.flags,
                res.pieces[i - 1].text[-64:] if i else "",
                res.pieces[i + 1].text[:64] if i + 1 < len(res.pieces) else "",
                in_doc=in_doc,
            )
        if record_spans:
            txt, sp = ex.expand_body_tracked(p.text)
        else:
            txt, sp = ex.expand_body(p.text), {}
        pending_dmath, pending_idx = _push_with_dmath(
            out,
            out_spans,
            pending_dmath,
            pending_idx,
            txt,
            sp,
            ex._last_dmath,  # noqa: SLF001
        )
    if record_spans:
        raw, spans = _join_with_spans(out, out_spans, glue_latin=glue_latin)
    else:
        raw, spans = (seg_join(out) if glue_latin else "".join(out)), {}
    if ex.dangling:
        log.warning(
            "splice unresolved placeholders left literal: %d kinds (e.g. %s)",
            len(ex.dangling),
            ", ".join(sorted(ex.dangling)[:8]),
        )
    if eff_post_fix:
        result, spans = apply_post_fixes_mapped(raw, spans)
    else:
        result = raw
    return ReconstructResult(text=result, chunk_spans=spans, dangling_ph=ex.dangling)


def _resolve_math_map(
    res: ScanResult,
    mark_seq0: int | None,
    math_map: Mapping[tuple[int, str], int] | None,
    math_id_start: int | None,
) -> Mapping[tuple[int, str], int] | None:
    if mark_seq0 is None:
        return None
    if math_map is not None:
        return math_map
    if math_id_start is not None:
        return collect_math_marks(res, mark_seq0=mark_seq0, start_id=math_id_start)[1]
    return None


def reconstruct_with_spans(  # noqa: PLR0913 -- mirrors reconstruct_doc options
    res: ScanResult,
    translations: Mapping[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    math_map: Mapping[tuple[int, str], int] | None = None,
    mark_moving: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    tlxs_translations: Mapping[int, str] | None = None,
    en_atomic_tlxs: bool = False,
    math_id_start: int | None = None,
) -> tuple[str, dict[int, tuple[int, int]]]:
    """重建文本并返回 ``{chunk_id: (char_start, char_end)}``。"""
    out = reconstruct_doc(
        res,
        translations,
        mark_seq0=mark_seq0,
        math_map=_resolve_math_map(res, mark_seq0, math_map, math_id_start),
        mark_moving=mark_moving,
        sent_groups=sent_groups,
        raw_zh_map=tlxs_translations,
        en_atomic_tlxs=en_atomic_tlxs,
        record_spans=True,
    )
    return out.text, out.chunk_spans


def reconstruct(  # noqa: PLR0913 -- mirrors reconstruct_doc options
    res: ScanResult,
    translations: Mapping[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    math_map: Mapping[tuple[int, str], int] | None = None,
    mark_moving: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    tlxs_translations: Mapping[int, str] | None = None,
    en_atomic_tlxs: bool = False,
    math_id_start: int | None = None,
) -> str:
    """按 pieces 拼接并展开占位符 DAG。"""
    return reconstruct_doc(
        res,
        translations,
        mark_seq0=mark_seq0,
        math_map=_resolve_math_map(res, mark_seq0, math_map, math_id_start),
        mark_moving=mark_moving,
        sent_groups=sent_groups,
        raw_zh_map=tlxs_translations,
        en_atomic_tlxs=en_atomic_tlxs,
        record_spans=False,
    ).text
