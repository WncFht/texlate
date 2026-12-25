r"""Unified L2 ``pipeline.logfix`` — compile-error attribution, chunk feedback retranslation, and fixloop helpers.

Consumes ``latex.reconstruct.reconstruct_with_spans``, ``core.texlog.ParsedLog``, and
``compile.taxonomy.logfix_bucket_rx`` directly with engine-aware resplicing.
Re-exports ``LlmFixer``, ``Patch``, and ``make_llm_hook`` from ``pipeline.llmfix``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.engine import InjectRejectError, engine_for, prepare_build
from texlate.compile.judge import paired_slot_diff
from texlate.compile.taxonomy import logfix_bucket_rx
from texlate.core.config import (
    ENV_ENV_JUDGE,
    ENV_NO_SEQ_MARKS,
    env_flag,
)
from texlate.core.texlog import (
    LogErrorRecord,
    ParsedLog,
    log_text_of,
    parse_comp_log,
    parse_log_text,
)
from texlate.latex.reconstruct import (
    SEQ_MARK_RX,
    AnchorStyle,
    reconstruct_with_spans,
    seq_mark_issues,
    strip_seq_marks,
)
from texlate.pipeline.llmfix import LlmFixer, Patch, make_llm_hook

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from texlate.compile.engine import CompRes
    from texlate.compile.judge import Verdict
    from texlate.core.models import ChunkIn
    from texlate.latex.model import ScanResult
    from texlate.xlat.pipeline import Translator, XlatPipeline

log = logging.getLogger(__name__)

#: Default per-document cap on chunks retranslated in one logfix round.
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

# ---------------------------------------------------------------- runstate


def split_cid(cid: str) -> tuple[int, int]:
    """``"fidx:chunk_id"`` -> ``(fidx, chunk_id)``."""
    a, b = cid.split(":", 1)
    return int(a), int(b)


@dataclass
class TreeRun:
    """In-memory scan + translation + span state for logfix rounds."""

    scans: list[tuple[Path, ScanResult]]
    trans: dict[int, dict[int, str]]
    chunk_ins: dict[str, ChunkIn]
    pipe: XlatPipeline
    engine_name: str = "hjfy-pdflatex"
    mark_style: AnchorStyle = "pdfliteral"
    spans: dict[int, dict[int, tuple[int, int]]] = field(default_factory=dict)


# ---------------------------------------------------------------- signatures & attribution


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
    """Stable error signature ``head|culprit`` across en/zh compiles."""
    culprit = ""
    if _UNDEF_CS_HEAD_RX.search(err.head):
        culprit = _undef_cs_culprit(err) or ""
    return f"{_sig_head(err.head)}|{culprit}"


def _sig_set(pl: ParsedLog) -> set[str]:
    if pl.log_missing or not pl.errors:
        return set()
    return {err_signature(e) for e in pl.errors}


def err_signatures(res: CompRes) -> set[str]:
    """Extract baseline error signatures from ``CompRes``."""
    return err_signatures_text(log_text_of(res), project_root=res.workdir)


def err_signatures_text(log_text: str, *, project_root: Path | None = None) -> set[str]:
    """Extract error signatures from raw TeX log text."""
    if not log_text:
        return set()
    return _sig_set(parse_log_text(log_text, project_root=project_root))


def chunk_spans(  # noqa: PLR0913 -- explicit anchor/reconstruct controls
    text: str,
    res: ScanResult,
    trans: dict[int, str],
    *,
    mark_seq0: int | None = None,
    mark_moving: bool = False,
    mark_style: AnchorStyle = "pdfliteral",
) -> dict[int, tuple[int, int] | None]:
    """Compute ``{chunk_id: (start, end) | None}`` using ``reconstruct_with_spans``.

    Directly consumes ``latex.reconstruct.reconstruct_with_spans`` — zero private
    ``_Expander`` imports. If ``text`` on disk differs from freshly reconstructed text
    (e.g. due to preamble injection), realigns each span via greedy search in ``text``.
    """
    rebuilt, raw_spans = reconstruct_with_spans(
        res,
        trans,
        mark_seq0=mark_seq0,
        mark_moving=mark_moving,
        mark_style=mark_style,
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
            # Strip anchors and retry when disk text was scrubbed or unanchored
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
    """Lazy per-file text, line-offset, and chunk-span ledger for error attribution."""

    run: TreeRun
    work: Path
    texts: dict[int, str] = field(default_factory=dict)
    line_off: dict[int, list[int]] = field(default_factory=dict)
    spans: dict[int, dict[int, tuple[int, int] | None]] = field(default_factory=dict)

    def file_state(self, fidx: int) -> None:
        """Lazily load text, line offsets, and chunk spans for ``fidx``."""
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
                mark_style=self.run.mark_style,
            )

    def attribute(
        self, fidx: int, tex_line: int, *, nearest: bool = True
    ) -> int | None:
        """Map a 1-based TeX line number in ``fidx`` to a chunk id."""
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
        return any(
            re.search(re.escape(cs) + tail, c.content or "") is not None
            for c in sres.chunks
        )

    def attr_error(self, err: LogErrorRecord) -> tuple[int, list[int]] | None:  # noqa: PLR0911
        """Attribute a parsed log error record to ``(fidx, [chunk_ids])``."""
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
    """Attribute ``CompRes`` compile errors -> ``({fidx:cid: {file,line,head}}, n_errors)``."""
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


# ---------------------------------------------------------------- logfix round


async def retranslate_hits(
    run: TreeRun, hits: dict[str, dict[str, Any]], cap: int
) -> dict[str, Any]:
    """Retranslate attributed chunks one by one via ``run.pipe.retranslate_chunk``."""
    rep: dict[str, Any] = {
        "retranslated": [],
        "reverted_rules": [],
        "kept_transport_err": [],
        "over_cap": [],
    }
    changed: set[str] = rep.setdefault("_changed", set())
    adopted: set[str] = rep.setdefault("_adopted", set())
    tried = 0
    for cid, info in hits.items():
        if tried >= cap:
            rep["over_cap"].append(cid)
            continue
        ci = run.chunk_ins.get(cid)
        if ci is None:
            continue
        tried += 1
        fidx, ccid = split_cid(cid)
        loc = f"{info['file']}:{info['line']}" if info["line"] else info["file"]
        r = await run.pipe.retranslate_chunk(ci, f"{info['head']}\n(at {loc})")
        if r is None:
            rep["kept_transport_err"].append(cid)
            continue
        if r.status == "ok":
            run.trans.setdefault(fidx, {})[ccid] = r.translation
            rep["retranslated"].append(cid)
            adopted.add(cid)
        else:
            run.trans.get(fidx, {}).pop(ccid, None)
            rep["reverted_rules"].append(cid)
        changed.add(cid)
    return rep


def resplice_files(  # noqa: PLR0913 -- explicit parameters, zero hidden globals
    run: TreeRun,
    work: Path,
    main_rel: str,
    fidxs: set[int],
    *,
    engine_name: str | None = None,
    diffs: bool = True,
    seq_marks: bool | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    """Reconstruct affected files with engine-specific anchors + refresh build preamble."""
    marks_on = (
        not env_flag(ENV_NO_SEQ_MARKS, default=False)
        if seq_marks is None
        else seq_marks
    )
    eng_name = engine_name or run.engine_name or "hjfy-pdflatex"
    mark_style = engine_for(eng_name).mark_style
    run.mark_style = mark_style
    main_path = work / main_rel
    rewritten: list[str] = []
    diff_map: dict[str, list[str]] = {}
    touched_main = False
    for fidx in sorted(fidxs):
        f, res = run.scans[fidx]
        seq0 = sum(len(run.scans[j][1].chunks) for j in range(fidx))
        zh, spans = reconstruct_with_spans(
            res,
            run.trans.get(fidx) or {},
            mark_seq0=seq0 if marks_on else None,
            mark_moving=marks_on,
            mark_style=mark_style,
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
        with suppress(InjectRejectError):
            prepare_build(work, main_rel, eng_name)
    return rewritten, diff_map


async def alogfix_round(  # noqa: C901, PLR0913 -- explicit dependencies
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
    """Native-async logfix round: localize -> retranslate -> resplice -> recompile -> revert stubborn."""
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
    rep["rewritten"], diffs = resplice_files(
        run,
        work,
        main_rel,
        fidxs,
        engine_name=run.engine_name,
        seq_marks=seq_marks,
    )
    if diffs:
        rep["slot_diffs"] = diffs
    res2, v2 = await asyncio.to_thread(recompile)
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
        fb_fidxs = {split_cid(c)[0] for c in still_bad}
        rep["fallback_rewritten"], fb_diffs = resplice_files(
            run,
            work,
            main_rel,
            fb_fidxs,
            engine_name=run.engine_name,
            seq_marks=seq_marks,
        )
        if fb_diffs:
            rep["fallback_slot_diffs"] = fb_diffs
        res3, v3 = await asyncio.to_thread(recompile)
        rep["fallback_verdict"] = v3.status
        last_res, v2 = res3, v3
    return rep, last_res, v2


# ---------------------------------------------------------------- env_judge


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
    """Ask LLM whether unknown LaTeX environments contain translatable prose."""
    if not samples:
        return {}
    user = "\n\n".join(
        f"\\begin{{{name}}}\n{body[:300]}\n\\end{{{name}}}"
        for name, body in sorted(samples.items())
    )
    try:
        raw = await translator.translate(
            system=_ENV_JUDGE_PROMPT,
            user=user,
            temperature=0.0,
            max_tokens=512,
            response_format={"type": "json_object"},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("env_judge failed (%s); keeping all unknown envs", exc)
        return {}
    return _parse_env_verdicts(raw, samples.keys())


# ---------------------------------------------------------------- fixloop helpers


def merge_flags(
    probe_flags: Iterable[str], flags: Iterable[str] | None
) -> list[str] | None:
    """Merge and deduplicate probe flags with fixloop engine flags."""
    return list(dict.fromkeys([*probe_flags, *(flags or [])])) or None


def fixloop_cell_parts(
    cell: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split a fixloop cell dict into ``(rounds_summary, setup_actions)``."""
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
    "ENV_ENV_JUDGE",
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
    "make_llm_hook",
    "merge_flags",
    "resplice_files",
    "retranslate_hits",
    "split_cid",
]
