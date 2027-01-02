r"""L2 编译错误归因、分块反馈重译与修复循环辅助（``pipeline/tex/logfix.py``）。"""

from __future__ import annotations

import asyncio
import logging
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.engine import InjectRejectError, prepare_build
from texlate.compile.log.taxonomy import classify_logfix_bucket
from texlate.compile.log.texlog import (
    LogErrorRecord,
    ParsedLog,
    parse_comp_log,
    parse_log_text,
)
from texlate.compile.project.slot_audit import paired_slot_diff
from texlate.core.config import (
    ENV_NO_SEQ_MARKS,
    env_flag,
)
from texlate.latex.reconstruct import (
    make_snippet_expander,
    reconstruct_with_spans,
    seq_mark_issues,
    strip_seq_marks,
)
from texlate.latex.reconstruct.mark import SEQ_MARK_RX
from texlate.llm.gateway.client import usage_stage
from texlate.pipeline.config import chunk_db_id
from texlate.pipeline.tex.base import build_math_cache, collect_chunk_trans_and_sg
from texlate.pipeline.tex.candidate import candidate_write
from texlate.pipeline.tex.llmfix import LlmFixer, Patch, make_llm_hook

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence

    from texlate.compile.engine import CompRes
    from texlate.compile.log.judge import Verdict
    from texlate.core.models import ChunkIn
    from texlate.latex.model import ScanResult
    from texlate.llm.engine.runner import XlatPipeline
    from texlate.llm.types import ChunkResult

log = logging.getLogger(__name__)

#: 单轮 logfix 对单篇文档允许重译的分块上限。
LOGFIX_MAX_CHUNKS: Final = 10
_ATTR_WINDOW: Final = 4000
_ATTR_MAX_ERRORS: Final = 50

VERDICT_RANK: Final[dict[str, int]] = {
    "clean": 3,
    "partial": 2,
    "fail": 1,
    "reject": 0,
}

_UNDEF_CS_HEAD_RX: Final = re.compile(r"Undefined control sequence")
_UNDEF_CS_CULPRIT_RXS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"<\s*recently read\s*>\s*(\\[A-Za-z@]+|\\[^\sA-Za-z])"),
    re.compile(r"(?m)^\s*l\.\d+\s*(\\[A-Za-z@]+|\\[^\sA-Za-z])"),
)

# ---------------------------------------------------------------- 签名与归因


def _undef_cs_culprit(err: LogErrorRecord) -> str | None:
    blob = "\n".join(err.ctx_after)
    for rx in _UNDEF_CS_CULPRIT_RXS:
        if m := rx.search(blob):
            return m.group(1)
    return None


def _sig_head(head: str) -> str:
    h = re.sub(r"\s+", " ", head.strip().lstrip("!").strip())
    return re.sub(r"\d+", "#", h)


def err_signature(err: LogErrorRecord) -> str:
    """构造跨原文/译文编译稳定的错误签名 ``head|culprit``。"""
    culprit = ""
    if _UNDEF_CS_HEAD_RX.search(err.head):
        culprit = _undef_cs_culprit(err) or ""
    return f"{_sig_head(err.head)}|{culprit}"


def _sig_set(pl: ParsedLog) -> set[str]:
    if pl.log_missing or not pl.errors:
        return set()
    return {err_signature(e) for e in pl.errors}


def err_signatures(res: CompRes) -> set[str]:
    """从 ``CompRes`` 提取基线编译错误签名集合（复用缓存 ``ParsedLog``）。"""
    return _sig_set(parse_comp_log(res))


def err_signatures_text(log_text: str, *, project_root: Path | None = None) -> set[str]:
    """从原始 TeX 日志文本提取错误签名集合。"""
    if not log_text:
        return set()
    return _sig_set(parse_log_text(log_text, project_root=project_root))


def _strip_seq_marks_mapped(text: str) -> tuple[str, list[int]]:
    """剥离 ``SEQ_MARK_RX`` 锚点，并返回剥锚索引到原文偏移的映射表（含末尾哨兵）。"""
    parts: list[str] = []
    idx_map: list[int] = []
    pos = 0
    for m in SEQ_MARK_RX.finditer(text):
        if m.start() > pos:
            parts.append(text[pos : m.start()])
            idx_map.extend(range(pos, m.start()))
        pos = m.end()
    if pos < len(text):
        parts.append(text[pos:])
        idx_map.extend(range(pos, len(text)))
    idx_map.append(len(text))
    return "".join(parts), idx_map


def _match_stripped_span(
    stripped_text: str, idx_map: list[int], body: str, cur: int
) -> tuple[int, int] | None:
    stripped_body = SEQ_MARK_RX.sub("", body)
    if not stripped_body:
        return None
    s_cur = bisect_left(idx_map, cur)
    sidx = stripped_text.find(stripped_body, s_cur)
    if sidx < 0:
        sidx = stripped_text.find(stripped_body)
    if sidx < 0:
        return None
    return idx_map[sidx], idx_map[sidx + len(stripped_body)]


def chunk_spans(
    text: str,
    res: ScanResult,
    trans: dict[int, str],
    *,
    mark_seq0: int | None = None,
    mark_moving: bool = False,
) -> dict[int, tuple[int, int] | None]:
    """按 ``reconstruct_with_spans`` 计算分块区间；磁盘文本有注入偏移时贪心重对齐。"""
    rebuilt, raw_spans = reconstruct_with_spans(
        res,
        trans,
        mark_seq0=mark_seq0,
        mark_moving=mark_moving,
    )
    if rebuilt == text:
        return dict(raw_spans)
    stripped_text: str | None = None
    idx_map: list[int] = []
    out: dict[int, tuple[int, int] | None] = {}
    cur = 0
    for c in res.chunks:
        sp = raw_spans.get(c.id)
        if sp is None:
            continue
        body = rebuilt[sp[0] : sp[1]]
        if not body:
            continue
        idx = text.find(body, cur)
        if idx < 0:
            idx = text.find(body)
        if idx >= 0:
            out[c.id] = (idx, idx + len(body))
            cur = idx + len(body)
            continue
        # 磁盘与重建文本锚点形态不一致时，剥离双侧锚点匹配再映回原文偏移
        if stripped_text is None:
            stripped_text, idx_map = _strip_seq_marks_mapped(text)
        mapped = _match_stripped_span(stripped_text, idx_map, body, cur)
        out[c.id] = mapped
        if mapped is not None:
            cur = mapped[1]
    return out


def _resolve_rel(token: str, scans: Mapping[str, ScanResult], work: Path) -> str | None:
    t = token.strip()
    while t.startswith("./"):
        t = t[2:]
    for rel in scans:
        if t == rel or t.endswith("/" + rel) or rel.endswith("/" + t):
            return rel
    try:
        rel2 = Path(t).resolve().relative_to(work.resolve()).as_posix()
    except (OSError, ValueError):
        return None
    return rel2 if rel2 in scans else None


def _cid_map_for_scan(rel: str, res: ScanResult) -> dict[int, str]:
    return {c.id: chunk_db_id(rel, c.span.start, c.span.end) for c in res.chunks}


@dataclass
class LogAttr:
    """按需缓存文件文本、行偏移与 ``chunk_db_id`` 区间的错误归因器。"""

    scans: Mapping[str, ScanResult]
    translations: Mapping[str, str]
    work: Path
    spans_by_file: Mapping[str, Mapping[str, tuple[int, int]]] = field(
        default_factory=dict
    )
    texts: dict[str, str] = field(default_factory=dict)
    line_off: dict[str, list[int]] = field(default_factory=dict)
    spans: dict[str, dict[str, tuple[int, int] | None]] = field(default_factory=dict)

    def file_state(self, rel: str) -> None:
        """懒加载文件 ``rel`` 的正文、行首偏移表与 ``chunk_db_id`` 区间。"""
        if rel in self.texts:
            return
        sres = self.scans[rel]
        text = (self.work / rel).read_text(encoding="utf-8", errors="replace")
        self.texts[rel] = text
        offs = [0]
        for ln in text.splitlines(keepends=True):
            offs.append(offs[-1] + len(ln))
        self.line_off[rel] = offs
        cached = self.spans_by_file.get(rel)
        if cached is not None and all(
            0 <= s <= e <= len(text) for s, e in cached.values()
        ):
            by_int, _sg = collect_chunk_trans_and_sg(rel, sres, self.translations, None)
            if self._cached_spans_match(rel, text, sres, by_int, cached):
                self.spans[rel] = dict(cached)
                return
        else:
            by_int, _sg = collect_chunk_trans_and_sg(rel, sres, self.translations, None)
        raw_spans = chunk_spans(text, sres, by_int)
        cid_of = _cid_map_for_scan(rel, sres)
        self.spans[rel] = {
            cid_of[int_id]: sp for int_id, sp in raw_spans.items() if int_id in cid_of
        }

    def _cached_spans_match(
        self,
        rel: str,
        text: str,
        sres: ScanResult,
        by_int: dict[int, str],
        cached: Mapping[str, tuple[int, int]],
    ) -> bool:
        if not cached:
            return True
        by_cid = {chunk_db_id(rel, c.span.start, c.span.end): c for c in sres.chunks}
        expander = make_snippet_expander(sres, by_int)
        for cid, (s, e) in cached.items():
            if e <= s or cid not in by_cid:
                continue
            disk = re.sub(r"\s+", "", SEQ_MARK_RX.sub("", text[s:e]))
            if not disk:
                continue
            expected = re.sub(
                r"\s+",
                "",
                expander(self.translations.get(cid, by_cid[cid].content)),
            )
            if not expected:
                continue
            return disk == expected
        return True

    def attribute(self, rel: str, tex_line: int, *, nearest: bool = True) -> str | None:
        """将 ``rel`` 内的 1-based TeX 行号映射到对应 ``chunk_db_id``。"""
        offs = self.line_off[rel]
        if not (1 <= tex_line <= len(offs) - 1):
            return None
        text = self.texts[rel]
        off = offs[tex_line - 1]
        line_end = offs[tex_line]
        best_cid: str | None = None
        best_gap = _ATTR_WINDOW + 1
        for cid, sp in self.spans[rel].items():
            if sp is None:
                continue
            s, e = sp
            if s <= off < e:
                return cid
            if off < s < line_end and not SEQ_MARK_RX.sub("", text[off:s]).strip():
                return cid
            if not nearest or s >= line_end:
                continue
            gap = max(s - off, off - e, 0)
            if gap < best_gap:
                best_cid, best_gap = cid, gap
        return best_cid if best_gap <= _ATTR_WINDOW else None

    def _cs_source_carried(self, rel: str, cs: str, sres: ScanResult) -> bool:
        text = self.texts[rel]
        tail = r"(?![A-Za-z@])" if cs[-1:].isalpha() else ""
        found_in_span = False
        for m in re.finditer(re.escape(cs) + tail, text):
            pos = m.start()
            inside = any(
                sp is not None and sp[0] <= pos < sp[1]
                for sp in self.spans[rel].values()
            )
            if not inside:
                return True
            found_in_span = True
        if not found_in_span:
            return False
        pat = re.escape(cs) + tail
        return any(
            re.search(pat, c.content or "") is not None
            or re.search(pat, sres.vtex[c.span.start : c.span.end]) is not None
            for c in sres.chunks
        )

    def attr_error(self, err: LogErrorRecord) -> tuple[str, list[str]] | None:  # noqa: PLR0911 -- 按基础设施/结构/EOF/文件级依次早返归因
        """将单条日志错误记录归因到 ``(rel, [chunk_db_id, ...])``。"""
        bucket = classify_logfix_bucket(err.head, "\n".join(err.ctx_after))
        if bucket == "infra":
            return None
        strict = bucket == "struct"
        eof = err.eof_file is not None
        src_tok = (
            err.eof_file
            or err.tex_file
            or (err.stack_before[-1] if err.stack_before else None)
        )
        rel = _resolve_rel(src_tok, self.scans, self.work) if src_tok else None
        if rel is None:
            return None
        self.file_state(rel)
        sres = self.scans[rel]
        if _UNDEF_CS_HEAD_RX.search(err.head):
            cs = _undef_cs_culprit(err)
            if cs is not None and self._cs_source_carried(rel, cs, sres):
                return None
        if not eof and err.tex_line is not None:
            cid = self.attribute(rel, err.tex_line, nearest=not strict)
            return (rel, [cid] if cid is not None else [])
        if strict:
            return (rel, [])
        if eof and sres.chunks:
            if len(sres.chunks) <= LOGFIX_MAX_CHUNKS:
                return (
                    rel,
                    [chunk_db_id(rel, c.span.start, c.span.end) for c in sres.chunks],
                )
            last = sres.chunks[-1]
            return (rel, [chunk_db_id(rel, last.span.start, last.span.end)])
        if len(sres.chunks) <= LOGFIX_MAX_CHUNKS and bucket == "filelevel":
            return (
                rel,
                [chunk_db_id(rel, c.span.start, c.span.end) for c in sres.chunks],
            )
        return (rel, [])


def attr_localize(  # noqa: PLR0913 -- 显式传入扫描与译文映射
    work: Path,
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    res: CompRes,
    *,
    spans_by_file: Mapping[str, Mapping[str, tuple[int, int]]] | None = None,
    baseline_sigs: set[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], int]:
    """将 ``CompRes`` 编译错误定位到分块，返回 ``({chunk_db_id: {file,line,head}}, n_errors)``。"""
    pl = parse_comp_log(res)
    if pl.log_missing or not pl.errors:
        return {}, pl.n_errors
    errs = pl.errors
    if baseline_sigs:
        errs = [e for e in errs if err_signature(e) not in baseline_sigs]
    st = LogAttr(scans, translations, work, spans_by_file=spans_by_file or {})
    hits: dict[str, dict[str, Any]] = {}
    for err in errs[:_ATTR_MAX_ERRORS]:
        got = st.attr_error(err)
        if got is None:
            continue
        rel, cids = got
        for cid in cids:
            if cid not in hits:
                hits[cid] = {"file": rel, "line": err.tex_line, "head": err.head}
    return hits, pl.n_errors


# ---------------------------------------------------------------- logfix 执行轮次


_LOGFIX_CONCURRENCY: Final = 4


def _select_hit_inputs(
    hits: Mapping[str, dict[str, Any]],
    chunk_ins: Mapping[str, ChunkIn],
    cap: int,
) -> tuple[list[tuple[str, dict[str, Any], ChunkIn]], list[str]]:
    to_run: list[tuple[str, dict[str, Any], ChunkIn]] = []
    over_cap: list[str] = []
    for cid, info in hits.items():
        if len(to_run) >= cap:
            over_cap.append(cid)
            continue
        ci = chunk_ins.get(cid)
        if ci is not None:
            to_run.append((cid, info, ci))
    return to_run, over_cap


async def retranslate_hits(  # noqa: PLR0913 -- 显式传入 chunk_db_id 映射与管道依赖
    hits: Mapping[str, dict[str, Any]],
    *,
    translations: MutableMapping[str, str],
    chunk_ins: Mapping[str, ChunkIn],
    pipe: XlatPipeline,
    cap: int,
    sent_groups: MutableMapping[str, Any] | None = None,
) -> dict[str, Any]:
    """并发（上限 4）经 ``pipe.retranslate_chunk`` 重译已归因出错分块，按原序确定性回填。"""
    to_run, over_cap = _select_hit_inputs(hits, chunk_ins, cap)
    rep: dict[str, Any] = {
        "retranslated": [],
        "reverted_rules": [],
        "kept_transport_err": [],
        "over_cap": over_cap,
    }
    changed: set[str] = rep.setdefault("_changed", set())
    adopted: set[str] = rep.setdefault("_adopted", set())
    if not to_run:
        return rep

    sem = asyncio.Semaphore(_LOGFIX_CONCURRENCY)

    async def _one(info: dict[str, Any], ci: ChunkIn) -> ChunkResult | None:
        loc = f"{info['file']}:{info['line']}" if info["line"] else info["file"]
        async with sem:
            with usage_stage("logfix"):
                try:
                    return await pipe.retranslate_chunk(
                        ci, f"{info['head']}\n(at {loc})"
                    )
                except Exception as exc:  # noqa: BLE001 -- 单块异常隔离，避免拖垮同批兄弟任务
                    log.warning(
                        "logfix retranslate_chunk failed for %s (%s); keeping original",
                        ci.chunk_id,
                        exc,
                    )
                    return None

    results = await asyncio.gather(*(_one(info, ci) for _cid, info, ci in to_run))
    for (cid, _info, _ci), r in zip(to_run, results, strict=True):
        if r is None:
            rep["kept_transport_err"].append(cid)
            continue
        if r.status == "ok":
            translations[cid] = r.translation
            if sent_groups is not None:
                sent_groups.pop(cid, None)
            rep["retranslated"].append(cid)
            adopted.add(cid)
        else:
            translations.pop(cid, None)
            if sent_groups is not None:
                sent_groups.pop(cid, None)
            rep["reverted_rules"].append(cid)
        changed.add(cid)
    return rep


def logfix_event_summary(rep: Mapping[str, Any]) -> dict[str, Any]:
    """将 logfix 完整报告投影为事件/SSE 强校验计数摘要。"""
    retranslated = rep.get("retranslated")
    fallback_ids: set[str] = set()
    has_fallback_list = False
    for key in ("fallback_src", "reverted_rules"):
        val = rep.get(key)
        if isinstance(val, (list, tuple, set)):
            fallback_ids.update(str(x) for x in val)
            has_fallback_list = True
    out: dict[str, Any] = {
        "errors": int(rep.get("errors") or 0),
        "retranslated": (
            len(retranslated)
            if isinstance(retranslated, (list, tuple, set))
            else int(retranslated or 0)
        ),
        "fallback": (
            len(fallback_ids) if has_fallback_list else int(rep.get("fallback") or 0)
        ),
    }
    if (enabled := rep.get("enabled")) is not None:
        out["enabled"] = bool(enabled)
    if (cap := rep.get("cap")) is not None:
        out["cap"] = int(cap)
    if (note := rep.get("note")) is not None:
        out["note"] = str(note)
    return out


def resplice_files(  # noqa: PLR0913 -- 显式入参，无隐式全局状态
    scans: Mapping[str, ScanResult],
    translations: Mapping[str, str],
    work: Path,
    main_rel: str,
    rels: set[str],
    *,
    spans_by_file: dict[str, dict[str, tuple[int, int]]] | None = None,
    sent_groups: Mapping[str, Sequence[Sequence[int]] | None] | None = None,
    file_math_starts: Mapping[str, tuple[int, int]] | None = None,
    engine_name: str = "hjfy-pdflatex",
    expect_cjk: bool = True,
    diffs: bool = True,
    seq_marks: bool | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    """按引擎无关安全锚点重建受影响文件，并在改动主文件时刷新构建导言区。"""
    if not rels:
        return [], {}
    marks_on = (
        not env_flag(ENV_NO_SEQ_MARKS, default=False)
        if seq_marks is None
        else seq_marks
    )
    eng_name = engine_name or "hjfy-pdflatex"
    starts = file_math_starts or (build_math_cache(scans)[0] if marks_on else {})
    rewritten: list[str] = []
    diff_map: dict[str, list[str]] = {}
    touched_main = False
    for rel, res in scans.items():
        if rel not in rels:
            continue
        by_int, sg_by_int = collect_chunk_trans_and_sg(
            rel, res, translations, sent_groups
        )
        cur_seq0, cur_mid = starts[rel] if marks_on else (None, None)
        zh, raw_spans = reconstruct_with_spans(
            res,
            by_int,
            mark_seq0=cur_seq0,
            mark_moving=False,
            sent_groups=(sg_by_int or None) if marks_on else None,
            math_id_start=cur_mid,
        )
        if marks_on and (issues := seq_mark_issues(zh)):
            log.warning(
                "seq marks imbalanced in %s (%s); stripped", rel, "; ".join(issues)
            )
            zh = strip_seq_marks(zh)
            raw_spans = {}
        (work / rel).write_text(zh, encoding="utf-8", newline="")
        if spans_by_file is not None:
            cid_of = _cid_map_for_scan(rel, res)
            spans_by_file[rel] = {
                cid_of[int_id]: sp
                for int_id, sp in raw_spans.items()
                if int_id in cid_of
            }
        rewritten.append(rel)
        if diffs and (notes := paired_slot_diff(res.vtex, zh, rel)):
            diff_map[rel] = notes
        touched_main = touched_main or rel == main_rel
    if touched_main:
        try:
            prepare_build(
                work,
                main_rel,
                eng_name,
                expect_cjk=expect_cjk and bool(translations),
                seq_marks=marks_on,
            )
        finally:
            # 无论 prepare_build 是否拒绝注入，均失效主文件旧字节区间。
            if spans_by_file is not None:
                spans_by_file.pop(main_rel, None)
    return rewritten, diff_map


async def alogfix_round(  # noqa: C901, PLR0912, PLR0913 -- 显式传入依赖回调与 chunk_db_id 映射
    *,
    scans: Mapping[str, ScanResult],
    translations: MutableMapping[str, str],
    chunk_ins: Mapping[str, ChunkIn],
    pipe: XlatPipeline,
    work: Path,
    main_rel: str,
    res: CompRes,
    cap: int,
    recompile: Callable[[], tuple[CompRes, Verdict]],
    engine_name: str = "hjfy-pdflatex",
    expect_cjk: bool = True,
    spans_by_file: dict[str, dict[str, tuple[int, int]]] | None = None,
    sent_groups: MutableMapping[str, Any] | None = None,
    file_math_starts: Mapping[str, tuple[int, int]] | None = None,
    checkpoint: Callable[[], None] | None = None,
    baseline_sigs: set[str] | None = None,
    seq_marks: bool | None = None,
) -> tuple[dict[str, Any], CompRes, Verdict | None]:
    """执行一轮原生异步日志级修复：定位 → 重译 → 重拼接 → 重编译 → 顽固块回退原文。"""
    spans_cache = spans_by_file if spans_by_file is not None else {}
    rep: dict[str, Any] = {"enabled": True, "cap": cap}
    hits, n_err = attr_localize(
        work,
        scans,
        translations,
        res,
        spans_by_file=spans_cache,
        baseline_sigs=baseline_sigs,
    )
    rep["errors"] = n_err
    rep["hits"] = hits
    last_res = res
    if not hits:
        rep["note"] = "no chunk-level attribution"
        return rep, last_res, None
    if checkpoint is not None:
        checkpoint()
    retr = await retranslate_hits(
        hits,
        translations=translations,
        chunk_ins=chunk_ins,
        pipe=pipe,
        cap=cap,
        sent_groups=sent_groups,
    )
    if checkpoint is not None:
        checkpoint()
    changed: set[str] = retr.pop("_changed")
    adopted: set[str] = retr.pop("_adopted")
    rep.update(retr)
    if not changed:
        rep["note"] = "no chunk changed"
        return rep, last_res, None

    rels = {hits[c]["file"] for c in changed if c in hits}
    try:
        rep["rewritten"], diffs = await candidate_write(
            resplice_files,
            scans,
            translations,
            work,
            main_rel,
            rels,
            spans_by_file=spans_cache,
            sent_groups=sent_groups,
            file_math_starts=file_math_starts,
            engine_name=engine_name,
            expect_cjk=expect_cjk,
            seq_marks=seq_marks,
        )
    except InjectRejectError as exc:
        rep["note"] = f"inject rejected: {exc.reason}"
        return rep, last_res, None
    if diffs:
        rep["slot_diffs"] = diffs
    res2, v2 = await candidate_write(recompile)
    if checkpoint is not None:
        checkpoint()
    last_res = res2
    rep["recompiled"] = v2.status
    if v2.status == "clean":
        return rep, last_res, v2

    hits2, _ = attr_localize(
        work,
        scans,
        translations,
        res2,
        spans_by_file=spans_cache,
        baseline_sigs=baseline_sigs,
    )
    still_bad = sorted(set(hits2) & adopted)
    rep["fallback_src"] = still_bad
    rep["unresolved"] = sorted(set(hits2) - adopted)
    if still_bad:
        for cid in still_bad:
            translations.pop(cid, None)
            if sent_groups is not None:
                sent_groups.pop(cid, None)
        fb_rels = {hits2[c]["file"] for c in still_bad if c in hits2}
        try:
            rep["fallback_rewritten"], fb_diffs = await candidate_write(
                resplice_files,
                scans,
                translations,
                work,
                main_rel,
                fb_rels,
                spans_by_file=spans_cache,
                sent_groups=sent_groups,
                file_math_starts=file_math_starts,
                engine_name=engine_name,
                expect_cjk=expect_cjk,
                seq_marks=seq_marks,
            )
        except InjectRejectError as exc:
            rep["note"] = f"fallback inject rejected: {exc.reason}"
            return rep, last_res, v2
        if fb_diffs:
            rep["fallback_slot_diffs"] = fb_diffs
        res3, v3 = await candidate_write(recompile)
        rep["fallback_verdict"] = v3.status
        last_res, v2 = res3, v3
    return rep, last_res, v2


# ---------------------------------------------------------------- 修复循环辅助


def merge_flags(
    probe_flags: Iterable[str], flags: Iterable[str] | None
) -> list[str] | None:
    """合并并去重探针标志与修复循环产生的引擎标志。"""
    return list(dict.fromkeys([*probe_flags, *(flags or [])])) or None


def fixloop_cell_parts(
    cell: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将修复循环明细字典拆分为 ``(轮次摘要, 初始化动作)``。"""
    by_round: dict[str, list[dict[str, Any]]] = {}
    for a in cell.get("actions") or []:
        by_round.setdefault(str(a.get("round")), []).append(a)
    claimed = set()
    rounds = []
    for r in cell.get("rounds") or []:
        key = "salvage" if r.get("salvage") else str(r.get("round"))
        claimed.add(key)
        acts = by_round.get(key, [])
        head = acts[0] if acts else {}
        rounds.append(
            {
                "round": r.get("round"),
                "cat": r.get("category"),
                "pay": r.get("payload"),
                "pdf": bool(r.get("pdf")),
                "n_errors": r.get("n_errors"),
                "rule": head.get("rule"),
                "result": head.get("detail"),
            }
        )
    setup = [
        {"rule": a.get("rule"), "result": a.get("detail")}
        for a in cell.get("actions") or []
        if a.get("round") in (0, -1) or str(a.get("round")) not in claimed
    ]
    return rounds, setup


__all__ = [
    "LOGFIX_MAX_CHUNKS",
    "VERDICT_RANK",
    "LlmFixer",
    "LogAttr",
    "Patch",
    "alogfix_round",
    "attr_localize",
    "chunk_spans",
    "err_signature",
    "err_signatures",
    "err_signatures_text",
    "fixloop_cell_parts",
    "logfix_event_summary",
    "make_llm_hook",
    "merge_flags",
    "resplice_files",
    "retranslate_hits",
]
