r"""``latex.reconstruct.core`` — pieces splice + 占位符 DAG 递归展开。

``_Expander``：``trans_map → ph_map → chunks[idx].content → 字面``
优先级展开器，memo + ``active`` 环检内建；注锚开启时停用 memo
（``_ctx_chain`` 站点语境随引用点变）。``reconstruct``：pieces 遍历
+ ``mark_seq0`` 注锚总闸 + 译文侧 post-fix 链（``cjk_glue_fix`` →
``post_display_math_punct_fix`` → ``cjk_mixed_paren_fix`` →
``cjk_punct_close_guard`` → ``dblbrace_arg_fix`` → ``cjk_macro_space_fix`` →
``cjk_punct_macro_break_fix``）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from texlate.core.models import normalize_kind
from texlate.core.nets import needs_seam_space
from texlate.core.sent_split import split_en_source
from texlate.latex.placeholder import CHUNK_RX, PH_RX
from texlate.latex.reconstruct.fix import (
    PAR_RUN_RX,
    cjk_glue_fix,
    cjk_macro_space_fix,
    cjk_mixed_paren_fix,
    cjk_punct_close_guard,
    cjk_punct_macro_break_fix,
    dblbrace_arg_fix,
    post_display_math_punct_fix,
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
from texlate.latex.reconstruct.sent_mark import apply_tlxs_marks, compute_tlxs_groups

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from texlate.latex.model import ScanResult

log = logging.getLogger(__name__)

#: 原生 ``tlxs.*`` 跳过的上下文（移动参数、写流上下文及表格文本）
_MARK_NON_TLXS_CTX = _MARK_MOVING_CTX | _MARK_SKIP_CTX | frozenset({"table_text"})


class _Expander:
    r"""``[[X_n]]`` 占位符 DAG 递归展开器（``reconstruct``/``chunk_spans`` 单源）。

    ``trans_map`` = ``translation_tokens`` 产物；``glue_latin`` 开接缝
    守卫（译文落盘侧恒真，identity 路径恒假）。``expand`` 解析优先级
    ``trans_map → ph_map → CHUNK_RX.fullmatch → chunks[idx].content →
    字面``；memo + ``active`` 环检内建（译文侧自指/互指环留字面），
    查无实体的 token 记 ``dangling``（``ph_reserved`` 豁免）。
    """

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
    ) -> None:
        self.res = res
        self.trans = trans_map
        self.glue_latin = glue_latin
        self.memo: dict[str, str] = {}
        self.active: set[str] = set()
        # seq 注锚表：{chunk_idx: seq}；None → 不注锚（identity/chunk_spans 同径）
        self.mark = (
            {c.id: mark_seq0 + c.id for c in res.chunks}
            if mark_seq0 is not None
            else None
        )
        self.mark_moving = mark_moving
        self.record_spans = record_spans
        self._tlxs_zh = raw_zh_map if mark_seq0 is not None else None
        self._tlxs_is_zh = tlxs_is_zh
        self._tlxs_sg: Mapping[int, Sequence[Sequence[int]] | None] = sent_groups or {}
        self._plain_en: _Expander | None = None
        self._plain_zh: _Expander | None = None
        self._chunk_spans: dict[int, tuple[int, int]] = {}
        # piece 级 site 上下文（顶层 expand_body 前由 reconstruct 逐 piece 写入）
        self._site_cs: frozenset[str] = frozenset()
        self._site_prev = ""
        self._site_next = ""
        # 引用点上下文栈：expand 递归下钻时逐层压入「本层已解析的
        # (site_cs, tail, head)」——嵌套体空缘回落外层邻居文本判闸，
        # 而非一律弃注（嵌套 [[CHUNK_n]] 覆盖 ~16% chunk 的引用面）。
        self._ctx_chain: list[tuple[frozenset[str], str, str]] = []
        # 查无实体的 ph token——留字面并记名（原静默残留）
        self.dangling: set[str] = set()
        # 短参 chunk 集：context 非 para/item 的已译 [[CHUNK_n]]——展开后
        # ``\n\n`` 压单 ``\n``（见 PAR_RUN_RX 注）。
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
            self._tlxs_zh is None
            or chunk_idx is None
            or in_align
            or arg_zone
            or _pending_arg(prev_out) is not None
            or not (0 <= chunk_idx < len(self.res.chunks))
            or chunk_idx not in self._tlxs_zh
        ):
            return False
        chunk = self.res.chunks[chunk_idx]
        if (chunk.context or "").lower() in _MARK_NON_TLXS_CTX:
            return False
        return not (
            (
                chunk.content.lstrip().startswith("[")
                or self._tlxs_zh[chunk_idx].lstrip().startswith("[")
            )
            and _pending_opt_arg(prev_out)
        )

    def _maybe_apply_tlxs(
        self, chunk_idx: int | None, body: str, tlxs_seq: int | None
    ) -> str:
        if tlxs_seq is None or self._tlxs_zh is None or chunk_idx is None:
            return body
        raw_zh = self._tlxs_zh.get(chunk_idx)
        if not (0 <= chunk_idx < len(self.res.chunks)) or raw_zh is None:
            return body
        chunk = self.res.chunks[chunk_idx]
        sg = self._tlxs_sg.get(chunk_idx)
        # 严格句级门控：缺失 sent_groups 时仅放行单句块，绝不将多句段退化为整段 tlxs
        if (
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

    def expand(self, token: str) -> str:  # token 形如 [[X_n]]
        """单 token → 展开体（memo 命中直返）。"""
        text, _spans = self._expand_tracked(token)
        return text

    def _expand_tracked(
        self,
        token: str,
        *,
        chunk_idx: int | None = None,
        tlxs_seq: int | None = None,
    ) -> tuple[str, dict[int, tuple[int, int]]]:
        """单 token 展开并返回相对返回文本的 chunk span 映射。"""
        memoize = self.mark is None and not self.record_spans
        memo = self.memo
        if memoize and token in memo:
            return memo[token], {}
        if token in self.active:
            return token, {}  # 译文侧自指/互指环（ph_map 构造上无环）→ 留字面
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
        """Piece 级 site 上下文写入——``reconstruct`` 逐顶层 piece 调用。"""
        self._site_cs = cs
        self._site_prev = prev
        self._site_next = nxt

    def _mark_seq(  # noqa: C901, PLR0911, PLR0912 -- 闸阶梯逐条早返即谓词本体，分支数=规则数
        self, tok: str, site_cs: frozenset[str], tail: str, head: str
    ) -> tuple[int, bool, bool] | None:
        r"""引用点注锚判定——``(seq, arg_zone, in_align)`` 或 ``None``（判不出则不注）。

        谓词全貌见 docs/spec/reader-alignment.md §2.2：
        soul 栈/对齐 env/skip context/moving-arg/行间界五闸。
        ``site_cs``/``tail``/``head`` 由 ``push_ph`` 逐层解析——嵌套体
        空缘已回落 ``_ctx_chain`` 外层邻居文本，嵌套引用点同样可判。
        ``arg_zone=True`` 时 ``push_ph`` 把开锚挪到展开体前导读参串尾；
        ``in_align=True`` 时禁止发射 ``\leavevmode``。
        """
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
            return None  # 结构参括号内——whatsit 腐蚀 key/url/文件名言义
        if not self.mark_moving and (
            ctx in _MARK_MOVING_CTX or site_cs & _MARK_MOVING_CTX
        ):
            return None
        # ``\\`` 前贴闸仅非对齐面用——对齐内 ``\\ x`` 的 whatsit 进下一
        # 行首单元格（cell 起点隐式成立），合法不落 noalign 区。
        if _MARK_ROW_TAIL_RX.search(tail) and not in_align:
            return None
        if in_align:
            if _MARK_RULE_HEAD_RX.match(head):
                return None
            # 展开体缘同样拦：whatsit 贴 ``\multicolumn``/``\omit`` 破
            # omit 前瞻；尾贴 ``\\``/行规则 EMC 落下一行首（后续不可见
            # 行规即成 misplaced）——ph 边 token 解一层再判。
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
        r"""展开体头/尾的 ph token 原地代一层。

        ``[[CMD_n]]`` 边下的 ``\\multicolumn``/``\\\\`` 对齐缘判定须看字面。
        """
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
        r"""字面+ph 交错体展开——token 递归展开后过接缝守卫。"""
        text, _spans = self.expand_body_tracked(body, fold_par=fold_par)
        return text

    def expand_body_tracked(  # noqa: C901, PLR0915 -- 展平+注锚+span 累加一体化单流
        self, body: str, *, fold_par: bool = False
    ) -> tuple[str, dict[int, tuple[int, int]]]:
        segs: list[str] = []
        seg_spans: list[dict[int, tuple[int, int]]] = []
        prev_ph = False  # segs[-1] 是否 ph 展开体（ph↔ph 接缝无字面侧可剥）

        def push_literal(seg: str) -> None:
            nonlocal prev_ph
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
            prev_out = (
                next((s for s in reversed(segs) if s.strip()), tail)
                if mark_hit is not None
                else ""
            )
            tlxs_seq: int | None = None
            if mark_hit is not None and self._is_tlxs_safe(
                chunk_idx, prev_out, arg_zone=mark_hit[1], in_align=mark_hit[2]
            ):
                tlxs_seq = mark_hit[0]
            self._ctx_chain.append((site_cs, tail, head))
            try:
                exp, child_spans = self._expand_tracked(
                    tok, chunk_idx=chunk_idx, tlxs_seq=tlxs_seq
                )
            finally:
                self._ctx_chain.pop()
            if (
                fold_par
                and not prev_ph
                and exp.startswith("\n")
                and segs
                and segs[-1].endswith("\n")
            ):
                segs[-1] = segs[-1][:-1]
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
        post = cjk_punct_macro_break_fix(
            cjk_macro_space_fix(
                dblbrace_arg_fix(
                    cjk_punct_close_guard(
                        cjk_mixed_paren_fix(
                            post_display_math_punct_fix(cjk_glue_fix(orig))
                        )
                    )
                )
            )
        )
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
        result = cjk_glue_fix(result)
        result = post_display_math_punct_fix(result)
        result = cjk_mixed_paren_fix(result)
        result = cjk_punct_close_guard(result)
        result = dblbrace_arg_fix(result)
        result = cjk_macro_space_fix(result)
        result = cjk_punct_macro_break_fix(result)
        if record_spans:
            spans = _realign_spans(raw, result, spans)
    return result, spans


def reconstruct_with_spans(  # noqa: PLR0913 -- 对齐 _reconstruct_impl 可选句级注标参数
    res: ScanResult,
    translations: dict[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    mark_moving: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    tlxs_translations: Mapping[int, str] | None = None,
) -> tuple[str, dict[int, tuple[int, int]]]:
    """单次重建同时产出 ``(最终文本, {chunk_id: (char_start, char_end)})``。

    ``pipeline/logfix.py`` 直接消费本入口做零重扫归因，不再偷导私有 ``_Expander``。
    """
    return _reconstruct_impl(
        res,
        translations,
        mark_seq0=mark_seq0,
        mark_moving=mark_moving,
        record_spans=True,
        sent_groups=sent_groups,
        tlxs_translations=tlxs_translations,
    )


def reconstruct(  # noqa: PLR0913 -- 对齐 _reconstruct_impl 可选句级注标参数
    res: ScanResult,
    translations: dict[int, str] | None = None,
    *,
    mark_seq0: int | None = None,
    mark_moving: bool = False,
    sent_groups: Mapping[int, Sequence[Sequence[int]] | None] | None = None,
    tlxs_translations: Mapping[int, str] | None = None,
) -> str:
    r"""按 pieces splice + 占位符 DAG 递归展开（docs/spec/latex-pipeline.md 伪码原样）。"""
    result, _spans = _reconstruct_impl(
        res,
        translations,
        mark_seq0=mark_seq0,
        mark_moving=mark_moving,
        record_spans=False,
        sent_groups=sent_groups,
        tlxs_translations=tlxs_translations,
    )
    return result
