r"""L2 编译错误归因、分块反馈重译与修复循环辅助（``pipeline/tex/logfix.py``）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.engine import InjectRejectError, prepare_build
from texlate.compile.log.judge import paired_slot_diff
from texlate.compile.log.taxonomy import logfix_bucket_rx
from texlate.compile.log.texlog import (
    LogErrorRecord,
    ParsedLog,
    log_text_of,
    parse_comp_log,
    parse_log_text,
)
from texlate.core.config import (
    ENV_NO_SEQ_MARKS,
    env_flag,
)
from texlate.latex.reconstruct import (
    SEQ_MARK_RX,
    collect_math_marks,
    reconstruct_with_spans,
    seq_mark_issues,
    strip_seq_marks,
)
from texlate.llm.gateway.client import usage_stage
from texlate.llm.translator import call_translator
from texlate.pipeline.tex.candidate import candidate_write
from texlate.pipeline.tex.llmfix import LlmFixer, Patch, make_llm_hook

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from texlate.compile.engine import CompRes
    from texlate.compile.log.judge import Verdict
    from texlate.core.models import ChunkIn
    from texlate.latex.model import ScanResult
    from texlate.llm.engine.runner import XlatPipeline
    from texlate.llm.translator import Translator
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

_BUCKET_RX_CACHE: dict[str, re.Pattern[str]] = {}
_UNDEF_CS_HEAD_RX: Final = re.compile(r"Undefined control sequence")
_UNDEF_CS_CULPRIT_RXS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"<\s*recently read\s*>\s*(\\[A-Za-z@]+|\\[^\sA-Za-z])"),
    re.compile(r"(?m)^\s*l\.\d+\s*(\\[A-Za-z@]+|\\[^\sA-Za-z])"),
)

# ---------------------------------------------------------------- 运行态


def split_cid(cid: str) -> tuple[int, int]:
    """将 ``"fidx:chunk_id"`` 拆分为 ``(fidx, chunk_id)``。"""
    a, b = cid.split(":", 1)
    return int(a), int(b)


@dataclass
class TreeRun:
    """供 logfix 轮次使用的内存扫描、译文与区间状态。"""

    scans: list[tuple[Path, ScanResult]]
    trans: dict[int, dict[int, str]]
    chunk_ins: dict[str, ChunkIn]
    pipe: XlatPipeline
    engine_name: str = "hjfy-pdflatex"
    expect_cjk: bool = True
    spans: dict[int, dict[int, tuple[int, int]]] = field(default_factory=dict)
    sent_groups: dict[int, dict[int, list[list[int]]]] = field(default_factory=dict)


# ---------------------------------------------------------------- 签名与归因


def _bucket_rx(name: str) -> re.Pattern[str]:
    if name not in _BUCKET_RX_CACHE:
        _BUCKET_RX_CACHE[name] = logfix_bucket_rx(name)  # type: ignore[arg-type]
    return _BUCKET_RX_CACHE[name]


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
    """从 ``CompRes`` 提取基线编译错误签名集合。"""
    return err_signatures_text(log_text_of(res), project_root=res.workdir)


def err_signatures_text(log_text: str, *, project_root: Path | None = None) -> set[str]:
    """从原始 TeX 日志文本提取错误签名集合。"""
    if not log_text:
        return set()
    return _sig_set(parse_log_text(log_text, project_root=project_root))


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
        if idx < 0:
            # 磁盘文本已剥除或未注锚时，去除锚点后再重试匹配
            stripped = SEQ_MARK_RX.sub("", body)
            if stripped and stripped != body:
                idx = text.find(stripped, cur)
                if idx < 0:
                    idx = text.find(stripped)
                if idx >= 0:
                    out[c.id] = (idx, idx + len(stripped))
                    cur = idx + len(stripped)
                    continue
            out[c.id] = None
            continue
        out[c.id] = (idx, idx + len(body))
        cur = idx + len(body)
    return out


def _resolve_fidx(token: str, run: TreeRun, work: Path) -> int | None:
    t = token.strip()
    while t.startswith("./"):
        t = t[2:]
    for i, (f, _res) in enumerate(run.scans):
        rel = f.relative_to(work).as_posix()
        if t == rel or t.endswith("/" + rel) or rel.endswith("/" + t):
            return i
    try:
        rel2 = Path(t).resolve().relative_to(work.resolve()).as_posix()
    except (OSError, ValueError):
        return None
    for i, (f, _res) in enumerate(run.scans):
        if f.relative_to(work).as_posix() == rel2:
            return i
    return None


@dataclass
class LogAttr:
    """按需缓存文件文本、行偏移与分块区间的错误归因器。"""

    run: TreeRun
    work: Path
    texts: dict[int, str] = field(default_factory=dict)
    line_off: dict[int, list[int]] = field(default_factory=dict)
    spans: dict[int, dict[int, tuple[int, int] | None]] = field(default_factory=dict)

    def file_state(self, fidx: int) -> None:
        """懒加载文件 ``fidx`` 的正文、行首偏移表与分块区间。"""
        if fidx in self.texts:
            return
        f, sres = self.run.scans[fidx]
        text = f.read_text(encoding="utf-8", errors="replace")
        self.texts[fidx] = text
        offs = [0]
        for ln in text.splitlines(keepends=True):
            offs.append(offs[-1] + len(ln))
        self.line_off[fidx] = offs
        cached = self.run.spans.get(fidx)
        if cached is not None and all(
            0 <= s <= e <= len(text) for s, e in cached.values()
        ):
            self.spans[fidx] = dict(cached)
        else:
            self.spans[fidx] = chunk_spans(
                text,
                sres,
                self.run.trans.get(fidx) or {},
            )

    def attribute(
        self, fidx: int, tex_line: int, *, nearest: bool = True
    ) -> int | None:
        """将 ``fidx`` 内的 1-based TeX 行号映射到对应分块 ID。"""
        offs = self.line_off[fidx]
        if not (1 <= tex_line <= len(offs) - 1):
            return None
        text = self.texts[fidx]
        off = offs[tex_line - 1]
        line_end = offs[tex_line]
        best_cid, best_gap = None, _ATTR_WINDOW + 1
        for cid, sp in self.spans[fidx].items():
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

    def _cs_source_carried(self, fidx: int, cs: str, sres: ScanResult) -> bool:
        text = self.texts[fidx]
        tail = r"(?![A-Za-z@])" if cs[-1:].isalpha() else ""
        found_in_span = False
        for m in re.finditer(re.escape(cs) + tail, text):
            pos = m.start()
            inside = any(
                sp is not None and sp[0] <= pos < sp[1]
                for sp in self.spans[fidx].values()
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

    def attr_error(self, err: LogErrorRecord) -> tuple[int, list[int]] | None:  # noqa: PLR0911 -- 按基础设施/结构/EOF/文件级依次早返归因
        """将单条日志错误记录归因到 ``(fidx, [chunk_ids])``。"""
        blob = err.head + "\n" + "\n".join(err.ctx_after)
        if _bucket_rx("infra").search(blob):
            return None
        strict = _bucket_rx("struct").search(blob) is not None
        eof = err.eof_file is not None
        src_tok = (
            err.eof_file
            or err.tex_file
            or (err.stack_before[-1] if err.stack_before else None)
        )
        fidx = _resolve_fidx(src_tok, self.run, self.work) if src_tok else None
        if fidx is None:
            return None
        self.file_state(fidx)
        sres = self.run.scans[fidx][1]
        if _UNDEF_CS_HEAD_RX.search(err.head):
            cs = _undef_cs_culprit(err)
            if cs is not None and self._cs_source_carried(fidx, cs, sres):
                return None
        if not eof and err.tex_line is not None:
            cid = self.attribute(fidx, err.tex_line, nearest=not strict)
            return (fidx, [cid] if cid is not None else [])
        if strict:
            return (fidx, [])
        if eof and sres.chunks:
            if len(sres.chunks) <= LOGFIX_MAX_CHUNKS:
                return (fidx, [c.id for c in sres.chunks])
            return (fidx, [sres.chunks[-1].id])
        if len(sres.chunks) <= LOGFIX_MAX_CHUNKS and _bucket_rx("filelevel").search(
            blob
        ):
            return (fidx, [c.id for c in sres.chunks])
        return (fidx, [])


def attr_localize(
    work: Path,
    run: TreeRun,
    res: CompRes,
    *,
    baseline_sigs: set[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], int]:
    """将 ``CompRes`` 编译错误定位到分块，返回 ``({fidx:cid: {file,line,head}}, n_errors)``。"""
    pl = parse_comp_log(res)
    if pl.log_missing or not pl.errors:
        return {}, pl.n_errors
    errs = pl.errors
    if baseline_sigs:
        errs = [e for e in errs if err_signature(e) not in baseline_sigs]
    st = LogAttr(run, work)
    hits: dict[str, dict[str, Any]] = {}
    for err in errs[:_ATTR_MAX_ERRORS]:
        got = st.attr_error(err)
        if got is None:
            continue
        fidx, cids = got
        for cid in cids:
            key = f"{fidx}:{cid}"
            if key not in hits:
                rel = run.scans[fidx][0].relative_to(work).as_posix()
                hits[key] = {"file": rel, "line": err.tex_line, "head": err.head}
    return hits, pl.n_errors


# ---------------------------------------------------------------- logfix 执行轮次


_LOGFIX_CONCURRENCY: Final = 4


async def retranslate_hits(
    run: TreeRun, hits: dict[str, dict[str, Any]], cap: int
) -> dict[str, Any]:
    """并发（上限 4）经 ``run.pipe.retranslate_chunk`` 重译已归因出错分块，按原序确定性回填。"""
    rep: dict[str, Any] = {
        "retranslated": [],
        "reverted_rules": [],
        "kept_transport_err": [],
        "over_cap": [],
    }
    changed: set[str] = rep.setdefault("_changed", set())
    adopted: set[str] = rep.setdefault("_adopted", set())

    to_run: list[tuple[str, dict[str, Any], ChunkIn]] = []
    for cid, info in hits.items():
        if len(to_run) >= cap:
            rep["over_cap"].append(cid)
            continue
        ci = run.chunk_ins.get(cid)
        if ci is None:
            continue
        to_run.append((cid, info, ci))

    if not to_run:
        return rep

    sem = asyncio.Semaphore(_LOGFIX_CONCURRENCY)

    async def _one(info: dict[str, Any], ci: ChunkIn) -> ChunkResult | None:
        loc = f"{info['file']}:{info['line']}" if info["line"] else info["file"]
        async with sem:
            with usage_stage("logfix"):
                try:
                    return await run.pipe.retranslate_chunk(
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
        fidx, ccid = split_cid(cid)
        if r is None:
            rep["kept_transport_err"].append(cid)
            continue
        if r.status == "ok":
            run.trans.setdefault(fidx, {})[ccid] = r.translation
            run.sent_groups.get(fidx, {}).pop(ccid, None)
            rep["retranslated"].append(cid)
            adopted.add(cid)
        else:
            run.trans.get(fidx, {}).pop(ccid, None)
            run.sent_groups.get(fidx, {}).pop(ccid, None)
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


def _seq_and_math_offsets(
    scans: Sequence[tuple[Path, ScanResult]], max_fidx: int
) -> tuple[dict[int, int], dict[int, int]]:
    seq0_by_fidx: dict[int, int] = {}
    mid_by_fidx: dict[int, int] = {}
    seq0 = 0
    next_mid = 1
    for i, (_scan_f, scan_res) in enumerate(scans):
        if i > max_fidx:
            break
        seq0_by_fidx[i] = seq0
        mid_by_fidx[i] = next_mid
        _m_entries, _m_map, next_mid = collect_math_marks(
            scan_res, mark_seq0=seq0, start_id=next_mid
        )
        seq0 += len(scan_res.chunks)
    return seq0_by_fidx, mid_by_fidx


def resplice_files(  # noqa: PLR0913 -- 显式入参，无隐式全局状态
    run: TreeRun,
    work: Path,
    main_rel: str,
    fidxs: set[int],
    *,
    engine_name: str | None = None,
    diffs: bool = True,
    seq_marks: bool | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    """按引擎无关安全锚点重建受影响文件，并在改动主文件时刷新构建导言区。"""
    if not fidxs:
        return [], {}
    marks_on = (
        not env_flag(ENV_NO_SEQ_MARKS, default=False)
        if seq_marks is None
        else seq_marks
    )
    eng_name = engine_name or run.engine_name or "hjfy-pdflatex"
    main_path = work / main_rel
    seq0_by_fidx, mid_by_fidx = (
        _seq_and_math_offsets(run.scans, max(fidxs)) if marks_on else ({}, {})
    )
    rewritten: list[str] = []
    diff_map: dict[str, list[str]] = {}
    touched_main = False
    for fidx in sorted(fidxs):
        f, res = run.scans[fidx]
        zh, spans = reconstruct_with_spans(
            res,
            run.trans.get(fidx) or {},
            mark_seq0=seq0_by_fidx[fidx] if marks_on else None,
            mark_moving=False,
            sent_groups=(run.sent_groups.get(fidx) or None) if marks_on else None,
            math_id_start=mid_by_fidx[fidx] if marks_on else None,
        )
        if marks_on and (issues := seq_mark_issues(zh)):
            log.warning(
                "seq marks imbalanced in %s (%s); stripped", f, "; ".join(issues)
            )
            zh = strip_seq_marks(zh)
            spans = {}
        f.write_text(zh, encoding="utf-8", newline="")
        run.spans[fidx] = spans
        rel = f.relative_to(work).as_posix()
        rewritten.append(rel)
        if diffs and (notes := paired_slot_diff(res.vtex, zh, rel)):
            diff_map[rel] = notes
        touched_main = touched_main or f == main_path
    if touched_main:
        try:
            prepare_build(
                work,
                main_rel,
                eng_name,
                expect_cjk=run.expect_cjk and any(run.trans.values()),
                seq_marks=marks_on,
            )
        finally:
            # 无论 prepare_build 是否拒绝注入，均失效主文件旧字节区间。
            for fidx in fidxs:
                if run.scans[fidx][0] == main_path:
                    run.spans.pop(fidx, None)
    return rewritten, diff_map


async def alogfix_round(  # noqa: C901, PLR0913 -- 显式传入依赖回调
    run: TreeRun,
    work: Path,
    main_rel: str,
    res: CompRes,
    cap: int,
    *,
    recompile: Callable[[], tuple[CompRes, Verdict]],
    checkpoint: Callable[[], None] | None = None,
    baseline_sigs: set[str] | None = None,
    seq_marks: bool | None = None,
) -> tuple[dict[str, Any], CompRes, Verdict | None]:
    """执行一轮原生异步日志级修复：定位 → 重译 → 重拼接 → 重编译 → 顽固块回退原文。"""
    rep: dict[str, Any] = {"enabled": True, "cap": cap}
    hits, n_err = attr_localize(work, run, res, baseline_sigs=baseline_sigs)
    rep["errors"] = n_err
    rep["hits"] = hits
    last_res = res
    if not hits:
        rep["note"] = "no chunk-level attribution"
        return rep, last_res, None
    if checkpoint is not None:
        checkpoint()
    retr = await retranslate_hits(run, hits, cap)
    if checkpoint is not None:
        checkpoint()
    changed: set[str] = retr.pop("_changed")
    adopted: set[str] = retr.pop("_adopted")
    rep.update(retr)
    if not changed:
        rep["note"] = "no chunk changed"
        return rep, last_res, None

    fidxs = {split_cid(c)[0] for c in changed}
    try:
        rep["rewritten"], diffs = await candidate_write(
            resplice_files,
            run,
            work,
            main_rel,
            fidxs,
            engine_name=run.engine_name,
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

    hits2, _ = attr_localize(work, run, res2, baseline_sigs=baseline_sigs)
    still_bad = sorted(set(hits2) & adopted)
    rep["fallback_src"] = still_bad
    rep["unresolved"] = sorted(set(hits2) - adopted)
    if still_bad:
        for cid in still_bad:
            fidx, ccid = split_cid(cid)
            run.trans.get(fidx, {}).pop(ccid, None)
            run.sent_groups.get(fidx, {}).pop(ccid, None)
        fb_fidxs = {split_cid(c)[0] for c in still_bad}
        try:
            rep["fallback_rewritten"], fb_diffs = await candidate_write(
                resplice_files,
                run,
                work,
                main_rel,
                fb_fidxs,
                engine_name=run.engine_name,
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


# ---------------------------------------------------------------- 未知环境判定


_ENV_JUDGE_PROMPT = """\
You classify unknown LaTeX environments in a paper being translated to Chinese.
For each environment name with a sample of its body, decide whether its body
contains human prose that should be translated (true) or code/diagram/DSL/data/
theorem-free syntax that MUST be left untouched to avoid breaking LaTeX (false).
Reply with ONLY a JSON object mapping each environment name to a boolean."""


def _parse_env_verdicts(raw: str, names: Iterable[str]) -> dict[str, bool]:
    m = re.search(r"\{[^{}]*\}", raw, re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    allowed = set(names)
    return {k: bool(v) for k, v in data.items() if k in allowed and isinstance(v, bool)}


async def judge_unknown_envs(
    samples: dict[str, str], translator: Translator
) -> dict[str, bool]:
    """询问 LLM 未知 LaTeX 环境是否包含应翻译的自然语言正文。"""
    if not samples:
        return {}
    user = "\n\n".join(
        f"\\begin{{{name}}}\n{body[:300]}\n\\end{{{name}}}"
        for name, body in sorted(samples.items())
    )
    try:
        with usage_stage("env_judge"):
            raw = await call_translator(
                translator,
                system=_ENV_JUDGE_PROMPT,
                user=user,
                temperature=0.1,
                max_tokens=8192,
                response_format={"type": "json_object"},
                reasoning_effort="none",
            )
    except Exception as exc:  # noqa: BLE001 -- LLM 判定失败保守保留全部未知环境
        log.warning("env_judge failed (%s); keeping all unknown envs", exc)
        return {}
    return _parse_env_verdicts(raw, samples.keys())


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
    "TreeRun",
    "alogfix_round",
    "attr_localize",
    "chunk_spans",
    "err_signature",
    "err_signatures",
    "err_signatures_text",
    "fixloop_cell_parts",
    "judge_unknown_envs",
    "logfix_event_summary",
    "make_llm_hook",
    "merge_flags",
    "resplice_files",
    "retranslate_hits",
    "split_cid",
]
