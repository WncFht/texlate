r"""``latex.reconstruct.core``: pieces 拼接、占位符 DAG 展开与可选锚点注入。"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from texlate.core.models import normalize_kind
from texlate.core.sent_split import split_en_source
from texlate.core.texscan import BEGIN_DOC_RX, mask_tex, needs_seam_space
from texlate.latex.placeholder import CHUNK_RX, PH_RX
from texlate.latex.reconstruct.fix import (
    PAR_RUN_RX,
    apply_post_fixes,
    seg_join,
    transform_zh_chunk,
    translation_tokens,
)
from texlate.latex.reconstruct.mark import (
    _MARK_ALIGN_ENVS,
    _MARK_MOVING_CTX,
    _MARK_NONTEXT_CS,
    _MARK_ROW_HEAD_RX,
    _MARK_ROW_TAIL_RX,
    _MARK_RULE_HEAD_RX,
    _MARK_RULE_TAIL_RX,
    _MARK_SKIP_CTX,
    _MARK_SOUL_CS,
    _PH_EDGE_HEAD_RX,
    _PH_EDGE_TAIL_RX,
    SEQ_MARK_OPEN_RX,
    _in_align_preamble,
    _open_cs,
    _pending_arg,
    _pending_opt_arg,
    _piece_site_map,
    _wrap_seq_mark,
    in_env_args,
)
from texlate.latex.reconstruct.math_mark import (
    MATH_PH_RX,
    collect_math_marks,
    has_begin_document,
    inject_display_inner_mark,
)
from texlate.latex.reconstruct.sent_mark import (
    TLXS_NON_PROSE_CTX,
    apply_tlxs_marks,
    compute_en_atomic_groups,
    compute_tlxs_groups,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from texlate.latex.model import ScanResult

log = logging.getLogger(__name__)

_DMATH_SKIP_TAIL_RX = re.compile(
    r"(?:[ \t]+"
    r"|%[^\r\n]*"
    r"|\\(?:TLXCE|TlxSE)\{\}"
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


def _is_dmath_block_end(after: str) -> bool:
    """静态判断展示公式后方（跳过注释、折入标点与闭合锚点）是否紧邻段界或块界。"""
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


class _Expander:
    r"""``[[X_n]]`` 占位符 DAG 展开器；解析序为 ``trans_map → ph_map → chunks → 字面``。"""

    def __init__(  # noqa: PLR0913 -- 展开器配置旋钮集中声明
        self,
        res: ScanResult,
        trans_map: dict[str, str],
        *,
        glue_latin: bool,
        mark_seq0: int | None = None,
        mark_moving: bool = False,
        record_spans: bool = False,
        raw_zh_map: Mapping[int, str] | None = None,
        tlxs_is_zh: bool = False,
        sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
        en_atomic_tlxs: bool = False,
        math_id_start: int | None = None,
    ) -> None:
        self.res = res
        self.trans = trans_map
        self.glue_latin = glue_latin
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
        if mark_seq0 is not None and math_id_start is not None:
            _entries, math_map, _next_id = collect_math_marks(
                res, mark_seq0=mark_seq0, start_id=math_id_start
            )
            self._math_ids: dict[tuple[int, str], int] | None = math_map
            self._in_document = not has_begin_document(res.vtex)
        else:
            self._math_ids = None
            self._in_document = True
        self._cur_chunk_seq = -1
        self._in_math_depth = 0
        self._emitted_mids: set[int] = set()
        self._plain_en: _Expander | None = None
        self._plain_zh: _Expander | None = None
        self._chunk_spans: dict[int, tuple[int, int]] = {}
        self._site_cs: frozenset[str] = frozenset()
        self._site_prev = ""
        self._site_next = ""
        # 嵌套体空缘回落外层邻居文本判闸
        self._ctx_chain: list[tuple[frozenset[str], str, str]] = []
        self.dangling: set[str] = set()
        self.short_arg: set[str] = {
            f"[[CHUNK_{c.id}]]"
            for c in res.chunks
            if c.context not in ("para", "item") and f"[[CHUNK_{c.id}]]" in trans_map
        }

    def _get_plain_en(self) -> _Expander:
        if self._plain_en is None:
            self._plain_en = _Expander(self.res, {}, glue_latin=False)
        return self._plain_en

    def _get_plain_zh(self) -> _Expander:
        if self._plain_zh is None:
            zh_trans = (
                self.trans
                if self._tlxs_is_zh
                else translation_tokens(
                    self.res, dict(self._tlxs_zh) if self._tlxs_zh is not None else None
                )
            )
            self._plain_zh = _Expander(self.res, zh_trans, glue_latin=False)
        return self._plain_zh

    def _is_tlxs_safe(
        self, chunk_idx: int | None, prev_out: str, *, arg_zone: bool, in_align: bool
    ) -> bool:
        if (
            chunk_idx is None
            or in_align
            or arg_zone
            or _pending_arg(prev_out) is not None
            or not (0 <= chunk_idx < len(self.res.chunks))
        ):
            return False
        if not self._tlxs_en_atomic and (
            self._tlxs_zh is None or chunk_idx not in self._tlxs_zh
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
        sg = self._tlxs_sg.get(chunk_idx)
        if raw_zh is None or (
            not sg
            and len(split_en_source(chunk.content, normalize_kind(chunk.context))) > 1
        ):
            return body
        groups = compute_tlxs_groups(
            chunk.content,
            raw_zh,
            sg,
            tlxs_seq,
            self._get_plain_en().expand_body,
            self._get_plain_zh().expand_body,
        )
        if not groups:
            return body
        if self._tlxs_is_zh:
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
        memoize = self.mark is None and not self.record_spans
        memo = self.memo
        if memoize and token in memo:
            return memo[token], {}
        if token in self.active:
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
            memo[token] = expanded
        self.active.discard(token)
        return expanded, spans

    def set_site(self, cs: frozenset[str], prev: str, nxt: str) -> None:
        """写入顶层 piece 的注锚上下文。"""
        self._site_cs = cs
        self._site_prev = prev
        self._site_next = nxt

    def _math_chunk_unsafe(self, tail: str) -> bool:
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
        return (
            env.endswith("matrix")
            or env.startswith("nice")
            or (env in _MARK_ALIGN_ENVS and _in_align_preamble(tail))
        )

    def _math_mark_id(
        self,
        tok: str,
        site_cs: frozenset[str],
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
            or site_cs & (_MARK_SOUL_CS | _MARK_NONTEXT_CS)
            or (not self.mark_moving and site_cs & _MARK_MOVING_CTX)
            or self._math_chunk_unsafe(tail)
            or in_env_args(tail)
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
        ctx_entry: tuple[frozenset[str], str, str],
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

    def _mark_seq(  # noqa: C901, PLR0911, PLR0912 -- anchor safety guard ladder
        self, tok: str, site_cs: frozenset[str], tail: str, head: str
    ) -> tuple[int, bool, bool] | None:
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
        if env.endswith("matrix") or env.startswith("nice"):
            return None
        in_align = env in _MARK_ALIGN_ENVS
        if in_align and _in_align_preamble(tail):
            return None
        if site_cs & _MARK_SOUL_CS:
            return None
        if site_cs & _MARK_NONTEXT_CS:
            return None
        if not self.mark_moving and (
            ctx in _MARK_MOVING_CTX or site_cs & _MARK_MOVING_CTX
        ):
            return None
        # 对齐环境内 \\ 后紧跟下一行首单元格，不落 noalign 区
        if _MARK_ROW_TAIL_RX.search(tail) and not in_align:
            return None
        if in_align:
            if _MARK_RULE_HEAD_RX.match(head):
                return None
            exp = self._unroll_edge(
                self.trans.get(tok) or chunk.content or "", head=True
            )
            if _MARK_RULE_HEAD_RX.match(exp):
                return None
            exp = self._unroll_edge(
                self.trans.get(tok) or chunk.content or "", head=False
            )
            if _MARK_RULE_TAIL_RX.search(exp):
                return None
        elif _MARK_ROW_HEAD_RX.match(head):
            return None
        seq = self.mark.get(idx)
        if seq is None:
            return None
        return seq, (not in_align) and in_env_args(tail), in_align

    def _unroll_edge(self, body: str, *, head: bool) -> str:
        for _ in range(2):
            m = _PH_EDGE_HEAD_RX.match(body) if head else _PH_EDGE_TAIL_RX.search(body)
            if not m:
                break
            sub = self.res.ph_map.get(m.group(1))
            if sub is None:
                break
            body = (sub + body[m.end() :]) if head else (body[: m.start()] + sub)
        return body

    def expand_body(self, body: str, *, fold_par: bool = False) -> str:
        r"""展开字面与占位符交错的正文体。"""
        text, _spans = self.expand_body_tracked(body, fold_par=fold_par)
        return text

    def expand_body_tracked(  # noqa: C901, PLR0915 -- fused expand/mark/span pass
        self, body: str, *, fold_par: bool = False
    ) -> tuple[str, dict[int, tuple[int, int]]]:
        """展开正文体并追踪各 ``chunk_id`` 的字符区间。"""
        segs: list[str] = []
        seg_spans: list[dict[int, tuple[int, int]]] = []
        prev_ph = False

        def push_literal(seg: str) -> None:
            nonlocal prev_ph
            if (
                self._math_ids is not None
                and not self._in_document
                and BEGIN_DOC_RX.search(mask_tex(seg)) is not None
            ):
                self._in_document = True
            if fold_par:
                seg = PAR_RUN_RX.sub("\n", seg)
                if seg.startswith("\n") and segs and segs[-1].endswith("\n"):
                    seg = seg[1:]
            segs.append(seg)
            seg_spans.append({})
            prev_ph = False

        def push_ph(tok: str, mstart: int, mend: int) -> None:
            nonlocal prev_ph
            pre, post = body[:mstart], body[mend:]
            outer = (
                self._ctx_chain[-1]
                if self._ctx_chain
                else (self._site_cs, self._site_prev, self._site_next)
            )
            site_cs = outer[0] | _open_cs(pre)
            tail = pre if pre.strip() else outer[1]
            head = post if post.strip() else outer[2]
            mark_hit = self._mark_seq(tok, site_cs, tail, head)
            cm = CHUNK_RX.fullmatch(tok)
            chunk_idx = int(cm.group(1)) if cm is not None else None
            is_math_tok = MATH_PH_RX.fullmatch(tok) is not None
            need_prev = mark_hit is not None or (
                self._math_ids is not None and is_math_tok
            )
            prev_out = (
                next((s for s in reversed(segs) if s.strip()), tail)
                if need_prev
                else ""
            )
            math_mid = self._math_mark_id(tok, site_cs, tail, head, prev_out)
            tlxs_seq: int | None = None
            if mark_hit is not None and self._is_tlxs_safe(
                chunk_idx, prev_out, arg_zone=mark_hit[1], in_align=mark_hit[2]
            ):
                tlxs_seq = mark_hit[0]
            exp, child_spans = self._expand_child_ph(
                tok,
                chunk_idx,
                tlxs_seq,
                is_math_tok=is_math_tok,
                ctx_entry=(site_cs, tail, head),
            )
            if (
                fold_par
                and not prev_ph
                and exp.startswith("\n")
                and segs
                and segs[-1].endswith("\n")
            ):
                segs[-1] = segs[-1][:-1]
            if math_mid is not None and exp != tok:
                if tok.startswith("[[DMATH_"):
                    exp = inject_display_inner_mark(exp, math_mid)
                    close_cmd = (
                        "TlxDE" if _is_dmath_block_end(post + outer[2]) else "TlxME"
                    )
                else:
                    close_cmd = "TlxME"
                exp = f"\\TlxMB{{{math_mid}}}{exp}\\{close_cmd}{{{math_mid}}}"
                self._emitted_mids.add(math_mid)
            if mark_hit is not None and exp != tok:
                seq, arg_zone, in_align = mark_hit
                wrapped = _wrap_seq_mark(
                    exp,
                    seq,
                    prev_out,
                    arg_zone=arg_zone,
                    in_align=in_align,
                )
                if self.record_spans and child_spans and wrapped != exp:
                    shift = wrapped.find(exp)
                    if shift > 0:
                        child_spans = {
                            k: (s + shift, e + shift)
                            for k, (s, e) in child_spans.items()
                        }
                    elif (om := SEQ_MARK_OPEN_RX.search(wrapped)) is not None:
                        ins_pos = om.start()
                        ins_len = om.end() - om.start()
                        child_spans = {
                            k: (
                                s + ins_len if s >= ins_pos else s,
                                e + ins_len if e > ins_pos else e,
                            )
                            for k, (s, e) in child_spans.items()
                        }
                exp = wrapped
            if (
                self.record_spans
                and chunk_idx is not None
                and 0 <= chunk_idx < len(self.res.chunks)
                and exp
            ):
                child_spans = {**child_spans, chunk_idx: (0, len(exp))}
            segs.append(exp)
            seg_spans.append(child_spans if self.record_spans else {})
            prev_ph = True

        pos = 0
        for mm in PH_RX.finditer(body):
            push_literal(body[pos : mm.start()])
            push_ph(mm.group(0), mm.start(), mm.end())
            pos = mm.end()
        push_literal(body[pos:])
        if not self.record_spans:
            return (seg_join(segs) if self.glue_latin else "".join(segs)), {}
        return _join_with_spans(segs, seg_spans, glue_latin=self.glue_latin)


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


def _find_nearest(text: str, needle: str, expected: int) -> int:
    """重复译文取离预计起点最近的一处，等距时沿用靠前的匹配。"""
    radius = 64
    right = text.find(needle, expected, expected + radius + len(needle))
    if right == expected:
        return right
    left = text.rfind(needle, max(0, expected - radius), expected + len(needle))
    if right < 0 or (left >= 0 and expected - left <= right - expected):
        return left
    return right


def _realign_spans(
    raw: str,
    final: str,
    spans: dict[int, tuple[int, int]],
) -> dict[int, tuple[int, int]]:
    """后处理微改（``cjk_glue_fix`` 等）后按原 span 邻域微调对齐到 ``final``。"""
    if raw == final or not spans:
        return spans
    aligned: dict[int, tuple[int, int]] = {}
    delta = 0
    for cid, (s, e) in sorted(spans.items(), key=lambda kv: kv[1][0]):
        orig = raw[s:e]
        if not orig:
            continue
        post = apply_post_fixes(orig)
        expected = max(0, s + delta)
        hit = _find_nearest(final, post, expected)
        matched_len = len(post)
        if hit < 0 and post != orig:
            hit = _find_nearest(final, orig, expected)
            matched_len = len(orig)
        if hit >= 0:
            aligned[cid] = (hit, hit + matched_len)
            delta = (hit + matched_len) - e
        else:
            ns = min(max(0, s + delta), len(final))
            ne = min(max(ns, e + delta), len(final))
            aligned[cid] = (ns, ne)
    return aligned


def _reconstruct_impl(  # noqa: PLR0913 -- 重建参数面集中声明
    res: ScanResult,
    translations: dict[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    mark_moving: bool = False,
    record_spans: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    tlxs_translations: Mapping[int, str] | None = None,
    en_atomic_tlxs: bool = False,
    math_id_start: int | None = None,
) -> tuple[str, dict[int, tuple[int, int]]]:
    r"""``reconstruct`` 与 ``reconstruct_with_spans`` 共享的单源重建实现。"""
    glue_latin = translations is not None
    marking = mark_seq0 is not None
    tlxs_is_zh = translations is not None
    raw_zh_map: Mapping[int, str] | None = (
        translations
        if (tlxs_is_zh and sent_groups)
        else (tlxs_translations if sent_groups else None)
    )
    ex = _Expander(
        res,
        translation_tokens(res, translations),
        glue_latin=glue_latin,
        mark_seq0=mark_seq0 if marking else None,
        mark_moving=mark_moving,
        record_spans=record_spans,
        raw_zh_map=raw_zh_map,
        tlxs_is_zh=tlxs_is_zh,
        sent_groups=sent_groups,
        en_atomic_tlxs=en_atomic_tlxs,
        math_id_start=math_id_start,
    )
    out: list[str] = []
    out_spans: list[dict[int, tuple[int, int]]] = []
    sites = _piece_site_map(res) if marking else None
    for i, p in enumerate(res.pieces):
        if sites is not None:
            ex.set_site(
                sites.get(p.span.start, frozenset()),
                res.pieces[i - 1].text[-64:] if i else "",
                res.pieces[i + 1].text[:64] if i + 1 < len(res.pieces) else "",
            )
        if record_spans:
            txt, sp = ex.expand_body_tracked(p.text)
            out.append(txt)
            out_spans.append(sp)
        else:
            out.append(ex.expand_body(p.text))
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
    result = raw
    if translations:
        result = apply_post_fixes(result)
        if record_spans:
            spans = _realign_spans(raw, result, spans)
    return result, spans


def reconstruct_with_spans(  # noqa: PLR0913 -- mirrors _reconstruct_impl options
    res: ScanResult,
    translations: dict[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    mark_moving: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    tlxs_translations: Mapping[int, str] | None = None,
    en_atomic_tlxs: bool = False,
    math_id_start: int | None = None,
) -> tuple[str, dict[int, tuple[int, int]]]:
    """重建文本并返回 ``{chunk_id: (char_start, char_end)}``。"""
    return _reconstruct_impl(
        res,
        translations,
        mark_seq0=mark_seq0,
        mark_moving=mark_moving,
        record_spans=True,
        sent_groups=sent_groups,
        tlxs_translations=tlxs_translations,
        en_atomic_tlxs=en_atomic_tlxs,
        math_id_start=math_id_start,
    )


def reconstruct(  # noqa: PLR0913 -- mirrors _reconstruct_impl options
    res: ScanResult,
    translations: dict[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    mark_moving: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    tlxs_translations: Mapping[int, str] | None = None,
    en_atomic_tlxs: bool = False,
    math_id_start: int | None = None,
) -> str:
    """按 pieces 拼接并展开占位符 DAG。"""
    result, _spans = _reconstruct_impl(
        res,
        translations,
        mark_seq0=mark_seq0,
        mark_moving=mark_moving,
        record_spans=False,
        sent_groups=sent_groups,
        tlxs_translations=tlxs_translations,
        en_atomic_tlxs=en_atomic_tlxs,
        math_id_start=math_id_start,
    )
    return result
