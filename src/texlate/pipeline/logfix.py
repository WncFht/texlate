r"""Unified L2 ``pipeline.logfix`` — compile-error attribution, chunk feedback retranslation, and LLM patch hook.

Absorbs legacy ``repair/`` (``attr``, ``rounds``, ``llm_hook``, ``mech``, ``envjudge``, ``runstate``)
with zero ``def __getattr__``, zero private ``_Expander`` reach-in (directly consumes
``latex.reconstruct.reconstruct_with_spans``), direct ``core.texlog.ParsedLog`` &
``compile.taxonomy.logfix_bucket_rx`` consumption, and engine-aware resplicing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import httpx

from texlate.compile.engine import InjectRejectError, engine_for, prepare_build
from texlate.compile.fixops.types import FixActionResult
from texlate.compile.judge import paired_slot_diff
from texlate.compile.taxonomy import logfix_bucket_rx
from texlate.core.config import (
    ENV_BASE_URL,
    ENV_DIALECT,
    ENV_ENV_JUDGE,
    ENV_MODEL,
    ENV_NO_SEQ_MARKS,
    env_flag,
    env_raw,
)
from texlate.core.fs import safe_resolve
from texlate.core.nets import JSON_FENCE_RX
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

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Iterable

    from texlate.compile.engine import CompRes
    from texlate.compile.fixops.types import FixContext, LlmHook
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


def logfix_round(  # noqa: C901, PLR0913 -- sync bridge for sync callers/tests
    run: TreeRun,
    work: Path,
    main_rel: str,
    res: CompRes,
    cap: int,
    *,
    retranslate: Callable[[TreeRun, dict[str, dict[str, Any]], int], dict[str, Any]],
    recompile: Callable[[], tuple[CompRes, Verdict]],
    checkpoint: Callable[[], None] | None = None,
    baseline_sigs: set[str] | None = None,
    seq_marks: bool | None = None,
) -> tuple[dict[str, Any], CompRes, Verdict | None]:
    """Sync logfix round (used when caller supplies custom sync ``retranslate`` hook)."""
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
    retr = retranslate(run, hits, cap)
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
    res2, v2 = recompile()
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
        res3, v3 = recompile()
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


# ---------------------------------------------------------------- LLM fixloop hook


DEFAULT_TIMEOUT_S: Final = 60.0
DEFAULT_MAX_TOKENS: Final = 8192
DEFAULT_MAX_PATCHES: Final = 8
_LOG_BUDGET: Final = 4096
_FRAG_BUDGET: Final = 4096
_FRAG_CTX_LINES: Final = 25
_FRAG_HEAD_LINES: Final = 80
_HISTORY_MAX: Final = 12
_ABANDON_GRACE_S: Final = 10.0
_GATEWAY_SEM = threading.BoundedSemaphore(4)
_PATCHABLE_EXTS: Final = frozenset({".tex", ".sty", ".cls"})

_PATH_MACRO: Final = (
    r"\\(?:input|include|InputIfFileExists|IfFileExists|import|subimport|"
    r"lstinputlisting|verbatiminput|openin|openout|read|writefile)\b"
)
_BANNED_NEW: Final[list[tuple[re.Pattern[str], str]]] = [
    (re.compile(r"\\write\s*18\b"), "shell-escape \\write18"),
    (re.compile(r"\\pdfsystem\b"), "\\pdfsystem shell escape"),
    (re.compile(r"\\directlua\b"), "\\directlua (os.execute surface)"),
    (re.compile(r"\\input\s*\{?\s*[\"']?\s*\|"), "\\input| pipe escape"),
]
_PATH_ARG_RX: Final = re.compile(
    _PATH_MACRO + r"(?:[^\S\n]*\\[a-zA-Z@*]+[^\S\n]*"
    r"(?:=|to[^\S\n]*\\[a-zA-Z@*]+))?"
    r"[^\S\n]*(?:\[[^\]\n]*\][^\S\n]*)?[\{=]?[^\S\n]*[\"']?"
    r"(?P<arg>\{[^{}\n]*\}|[^\s{}\"'=\\]+)"
    r"(?:[^\S\n]*(?P<arg2>\{[^{}\n]*\}))?"
)

_LLM_FIX_SYSTEM: Final = """\
You are a LaTeX compile-error repair engine inside an automated fix loop. \
Rule-based fixes are exhausted; analyze the error and propose minimal source \
patches.

Reply with STRICT JSON only (no prose, no markdown fences):
{"patches": [{"file": "<path relative to project root>", \
"old": "<exact current bytes>", "new": "<replacement>"}]}

Hard contract:
- "old" must appear EXACTLY ONCE, verbatim, in that file (whitespace/newlines \
count). Ambiguous or absent "old" gets the patch discarded.
- Only files under the project root with extension .tex/.sty/.cls are writable.
- Never emit shell-escape constructs (\\write18, \\pdfsystem, \\directlua, \
\\input|"cmd") or absolute/parent-traversal paths in file-loading macros.
- Prefer the smallest correct diff: define a missing control sequence, fix a \
typo, add a \\usepackage. Do not rewrite whole files.
- If no safe patch exists, return {"patches": []}."""


@dataclass(frozen=True, slots=True)
class Patch:
    """Validated LLM source patch candidate."""

    file: str
    old: str
    new: str


def _path_arg_escape(arg: str) -> bool:
    s = arg.strip().strip("\"'").strip()
    if s.startswith("{") and s.endswith("}"):
        s = s[1:-1].strip()
    if not s:
        return False
    s = s.replace("\\", "/")
    if s.startswith("/") or re.match(r"[A-Za-z]:/", s):
        return True
    parts = s.split("/")
    return "." in parts or ".." in parts


def _drive(coro_fn: Callable[[], Coroutine[Any, Any, str]], wait_s: float) -> str:
    box: dict[str, Any] = {}

    def _go() -> None:
        try:
            box["v"] = asyncio.run(coro_fn())
        except BaseException as e:  # noqa: BLE001
            box["e"] = e

    t = threading.Thread(target=_go, name="fixloop-llm", daemon=True)
    t.start()
    t.join(wait_s)
    if t.is_alive():
        msg = f"llm call exceeded {wait_s:.0f}s (abandoned)"
        raise TimeoutError(msg)
    if "e" in box:
        raise box["e"]
    return str(box.get("v") or "")


def _log_excerpt(pl: ParsedLog) -> str:
    first = pl.first_error.head if pl.first_error else ""
    ctx = pl.first_error.ctx_text if pl.first_error else ""
    tail = pl.tail_text
    blob = "\n".join(x for x in (first, ctx, "[log tail]", tail) if x)
    if len(blob) > _LOG_BUDGET:
        blob = "…" + blob[-_LOG_BUDGET:]
    return blob


def _err_tok_path(ctx: FixContext, tok: str) -> Path | None:
    cand = Path(tok)
    if not cand.is_absolute():
        w = ctx.wdir / tok
        if w.is_file():
            return w
        for f in ctx.tex_files():
            if f.name == tok.rsplit("/", 1)[-1]:
                return f
        return None
    return cand if cand.is_file() else None


def _resolve_err_file(ctx: FixContext, pl: ParsedLog) -> Path | None:
    for tok in pl.site_frames():
        t = tok.strip()
        if t and (hit := _err_tok_path(ctx, t)) is not None:
            return hit
    return ctx.main_path()


def _fragment(ctx: FixContext, f: Path | None, line_no: int | None) -> str:
    if f is None:
        return "(no file identified)"
    text = ctx.read(f)
    if text is None:
        return f"({f.name} unreadable)"
    lines = text.splitlines()
    if line_no is not None:
        lo = max(0, line_no - _FRAG_CTX_LINES - 1)
        hi = min(len(lines), line_no + _FRAG_CTX_LINES)
    else:
        lo, hi = 0, min(len(lines), _FRAG_HEAD_LINES)
    blob = "\n".join(f"{i + 1:>5}  {lines[i]}" for i in range(lo, hi))
    return blob[:_FRAG_BUDGET]


def _history(ctx: FixContext) -> str:
    lines = [
        f"r{a.get('round')} {a.get('rule')}: {str(a.get('detail', ''))[:160]}"
        for a in ctx.actions[-_HISTORY_MAX:]
    ]
    return "\n".join(lines) or "(none)"


def _rel_label(ctx: FixContext, f: Path | None) -> str:
    if f is None:
        return "?"
    try:
        return str(f.resolve().relative_to(ctx.wdir.resolve()))
    except ValueError:
        return str(f)


def _extract_json(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    if m := JSON_FENCE_RX.match(text):
        text = m.group("body")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        i, j = text.find("{"), text.rfind("}")
        if i < 0 or j <= i:
            return None
        try:
            data = json.loads(text[i : j + 1])
        except (json.JSONDecodeError, RecursionError):
            return None
    return data if isinstance(data, dict) else None


def _one_patch(it: Any) -> Patch | str:  # noqa: ANN401
    if not isinstance(it, dict):
        return f"{it!r:.60}: not an object"
    f, o, n = it.get("file"), it.get("old"), it.get("new")
    if not isinstance(f, str) or not f.strip():
        return "patch: missing/empty file"
    if not isinstance(o, str) or o == "":
        return f"{f}: empty old"
    if not isinstance(n, str):
        return f"{f}: non-string new"
    if o == n:
        return f"{f}: no-op patch"
    return Patch(file=f.strip(), old=o, new=n)


def _parse_patches(raw: str, max_patches: int) -> tuple[list[Patch], list[str]]:
    data = _extract_json(raw)
    if data is None:
        return [], ["unparseable JSON"]
    items = data.get("patches", data.get("patch"))
    if items is None and {"file", "old", "new"} <= set(data):
        items = [data]
    if not isinstance(items, list):
        return [], ["no patches list"]
    patches: list[Patch] = []
    rejects: list[str] = []
    for it in items[:max_patches]:
        one = _one_patch(it)
        if isinstance(one, Patch):
            patches.append(one)
        else:
            rejects.append(one)
    if len(items) > max_patches:
        rejects.append(f"dropped {len(items) - max_patches} patch(es) over cap")
    return patches, rejects


def _banned(new: str) -> str | None:
    for rx, why in _BANNED_NEW:
        if rx.search(new):
            return why
    for m in _PATH_ARG_RX.finditer(new):
        if any(
            _path_arg_escape(m.group(g))
            for g in ("arg", "arg2")
            if m.group(g) is not None
        ):
            return "absolute/.. path in file-loading macro"
    return None


def _apply_patches(
    ctx: FixContext, patches: list[Patch]
) -> tuple[list[str], list[str]]:
    applied: list[str] = []
    rejects: list[str] = []
    wdir_r = ctx.wdir.resolve()
    for p in patches:
        rel = str(Path(p.file))
        target = ctx.wdir / rel
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            rejects.append(f"{p.file}: path escapes workdir")
            continue
        if target.suffix.lower() not in _PATCHABLE_EXTS:
            rejects.append(f"{p.file}: not a .tex/.sty/.cls")
            continue
        resolved = safe_resolve(target)
        if resolved is None or not resolved.is_relative_to(wdir_r):
            rejects.append(f"{p.file}: path escapes workdir")
            continue
        if (why := _banned(p.new)) is not None:
            rejects.append(f"{p.file}: banned construct ({why})")
            continue
        text = ctx.read(target)
        if text is None:
            rejects.append(f"{p.file}: unreadable/missing")
            continue
        n_hits = text.count(p.old)
        if n_hits != 1:
            rejects.append(f"{p.file}: old matched {n_hits}x (need exactly 1)")
            continue
        ctx.write(target, text.replace(p.old, p.new, 1))
        applied.append(rel)
    return applied, rejects


class LlmFixer:
    """``LlmHook`` implementation for ``compile.fixloop`` fallback patching."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        translator: Translator | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        dialect: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        temperature: float = 0.2,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_patches: int = DEFAULT_MAX_PATCHES,
    ) -> None:
        """Configure LLM-backed fixloop hook."""
        from texlate.xlat.client import (  # noqa: PLC0415
            DEFAULT_BASE_URL,
            DEFAULT_MODEL,
            env_key_for_url,
        )

        self.translator = translator
        self.base_url = base_url or env_raw(ENV_BASE_URL) or DEFAULT_BASE_URL
        self.api_key = (
            api_key if api_key is not None else env_key_for_url(self.base_url)
        )
        self.model = model or env_raw(ENV_MODEL) or DEFAULT_MODEL
        self.dialect = dialect or env_raw(ENV_DIALECT) or "auto"
        self.timeout_s = timeout_s
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_patches = max_patches

    async def _ask(self, system: str, user: str) -> str:
        if self.translator is not None:
            return await self.translator.translate(
                system=system,
                user=user,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                response_format={"type": "json_object"},
            )
        from texlate.xlat.client import ChatClient, ChatOptions  # noqa: PLC0415

        timeout = httpx.Timeout(self.timeout_s, connect=10.0)
        msgs = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        async with ChatClient(
            self.base_url, self.api_key, timeout=timeout, dialect=self.dialect
        ) as c:
            r = await c.chat(
                self.model,
                msgs,
                options=ChatOptions(
                    temperature=self.temperature,
                    max_tokens=self.max_tokens,
                    response_format={"type": "json_object"},
                ),
            )
            return r.content

    def _prompt(self, ctx: FixContext, pl: ParsedLog) -> tuple[str, str]:
        cat = ctx.err_cat or "?"
        pay = ctx.err_pay or "(none)"
        err_file = _resolve_err_file(ctx, pl)
        fstack = pl.first_error.stack_before if pl.first_error else ()
        line_no = pl.first_error.tex_line if pl.first_error else None
        user = "\n\n".join(
            [
                f"ERROR CATEGORY: {cat}\nPAYLOAD: {pay}",
                "FIRST ERROR + LOG EXCERPT:\n" + _log_excerpt(pl),
                "FILE STACK AT ERROR: "
                + (" -> ".join(fstack) if fstack else "(empty)"),
                f"ERRORING FILE FRAGMENT ({_rel_label(ctx, err_file)}):\n"
                + _fragment(ctx, err_file, line_no),
                "TRIED FIXES THIS RUN:\n" + _history(ctx),
                "Respond with the JSON patch object only.",
            ]
        )
        return _LLM_FIX_SYSTEM, user

    def __call__(self, ctx: FixContext, pl: ParsedLog) -> FixActionResult:
        """Request and apply validated LLM patches for a fixloop step."""
        first = pl.first_error.head if pl.first_error else ""
        ectx = pl.first_error.ctx_text if pl.first_error else ""
        if not (first or ectx or pl.tail):
            return FixActionResult(applied=False, detail="llm_hook: no error context")
        system, user = self._prompt(ctx, pl)
        try:
            with _GATEWAY_SEM:
                raw = _drive(
                    lambda: self._ask(system, user),
                    self.timeout_s + _ABANDON_GRACE_S,
                )
        except Exception as e:  # noqa: BLE001
            return FixActionResult(
                applied=False, detail=f"llm_hook: call failed {type(e).__name__}: {e}"
            )
        patches, rejects = _parse_patches(raw, self.max_patches)
        if not patches:
            why = "; ".join(rejects) or "empty patches"
            return FixActionResult(
                applied=False, detail=f"llm_hook: no usable patch ({why})"
            )
        applied, apply_rejects = _apply_patches(ctx, patches)
        rejects += apply_rejects
        pay = ctx.err_pay or ctx.err_cat or "?"
        if applied:
            note = (
                f"llm_hook[{self.model}]({pay}): applied "
                f"{len(applied)}/{len(patches)} on {','.join(applied)}"
            )
            if rejects:
                note += f"; dropped: {'; '.join(rejects)}"
            return FixActionResult(applied=True, detail=note)
        return FixActionResult(
            applied=False,
            detail=f"llm_hook({pay}): 0/{len(patches)} applied: {'; '.join(rejects)}",
        )


def make_llm_hook(**kwargs: Any) -> LlmHook:  # noqa: ANN401
    """Create an ``LlmFixer`` compatible with ``compile.fixloop``."""
    return LlmFixer(**kwargs)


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
    "logfix_round",
    "make_llm_hook",
    "merge_flags",
    "resplice_files",
    "retranslate_hits",
    "split_cid",
]
