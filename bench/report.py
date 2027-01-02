#!/usr/bin/env python3
"""Summarize, diff, and triage flat ``results.jsonl`` files produced by ``bench/``.

Usage::

    python3 bench/report.py summary tmp/compile-dev/results.jsonl
    python3 bench/report.py diff tmp/a/results.jsonl tmp/b/results.jsonl
    python3 bench/report.py triage tmp/compile-dev/results.jsonl --top 15
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

import runner

_STATUS_RANK = {
    "clean": 7,
    "ok": 7,
    "done": 7,
    "acceptable_pdf": 6,
    "partial": 5,
    "dirty_pdf": 4,
    "best_effort_pdf": 3,
    "no_pdf": 2,
    "fail": 2,
    "timeout": 1,
    "reject": 1,
    "needs_auth": 1,
    "cancelled": 1,
    "fault": 0,
    "missing_source": -1,
}
_OK_STATUSES = frozenset({"clean", "ok", "done"})
_PDF_DEGRADED_STATUSES = frozenset({"acceptable_pdf", "dirty_pdf", "best_effort_pdf"})
_FAIL_STATUSES = frozenset({"fail", "no_pdf"})


def _latest_by_key(
    rows: list[dict[str, Any]],
    key: str,
    *,
    fallback_to_index: bool = False,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for idx, row in enumerate(rows):
        k = row.get(key)
        if k is not None:
            out[str(k)] = row
        elif fallback_to_index:
            alt = row.get("id")
            out[str(alt) if alt is not None else f"__row_{idx}"] = row
    return out


def _is_sabotage_escape(row: dict[str, Any]) -> bool:
    sab = row.get("sabotage")
    if not isinstance(sab, dict):
        return False
    dirty = sab.get("dirty")
    leftover = sab.get("leftover_ph")
    events = sab.get("events")
    status = str(row.get("status") or "")
    reached_delivery = (
        status in _OK_STATUSES
        or status == "partial"
        or (isinstance(events, (int, float)) and events > 0)
    )
    return (
        (isinstance(dirty, (int, float)) and dirty > 0)
        or (isinstance(leftover, (int, float)) and leftover > 0)
        or (leftover is None and reached_delivery)
    )


def _fmt_pct(num: int, den: int) -> str:
    return f"{(100.0 * num / den):.1f}%" if den else "n/a"


def _fmt_num(vals: list[float], suffix: str = "") -> str:
    if not vals:
        return "n/a"
    return f"{statistics.mean(vals):.3f}{suffix}"


def _format_table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "(no rows)"
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    line = " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    sep = "-+-".join("-" * w for w in widths)
    body = [
        " | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows
    ]
    return "\n".join([line, sep, *body])


def build_summary(
    rows: list[dict[str, Any]],
    group_fields: tuple[str, ...] = (),
    *,
    key: str = "cell_id",
) -> str:
    """Format aggregate summary metrics grouped by ``group_fields`` (deduped by ``key``)."""
    deduped = list(_latest_by_key(rows, key, fallback_to_index=True).values())
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in deduped:
        gkey = tuple(str(row.get(f) or "-") for f in group_fields)
        groups[gkey].append(row)

    headers = [
        *(group_fields or ("group",)),
        "n",
        "clean/ok",
        "acc/dirty/be",
        "partial",
        "fail/nopdf",
        "rej/to/fault",
        "pdf%",
        "mean_s",
        "leak%",
        "term%",
        "fix_rescue",
        "sab_esc",
    ]
    table_rows: list[list[str]] = []
    for gkey in sorted(groups):
        items = groups[gkey]
        counts = Counter(str(r.get("status") or "?") for r in items)
        n = len(items)
        ok_n = sum(counts[s] for s in _OK_STATUSES)
        degraded_n = sum(counts[s] for s in _PDF_DEGRADED_STATUSES)
        partial_n = counts["partial"]
        fail_n = sum(counts[s] for s in _FAIL_STATUSES)
        other_n = n - ok_n - degraded_n - partial_n - fail_n
        pdf_n = sum(1 for r in items if r.get("pdf") is True)
        secs = [
            float(r["seconds"])
            for r in items
            if isinstance(r.get("seconds"), (int, float))
        ]
        leaks = [
            float(r["leak_rate"])
            for r in items
            if isinstance(r.get("leak_rate"), (int, float))
        ]
        terms = [
            float(r["term_hit_rate"])
            for r in items
            if isinstance(r.get("term_hit_rate"), (int, float))
        ]
        fix_items = [r["fixloop"] for r in items if isinstance(r.get("fixloop"), dict)]
        rescued = sum(1 for f in fix_items if f.get("rescued"))
        sab_items = [r for r in items if isinstance(r.get("sabotage"), dict)]
        sab_esc = sum(1 for r in sab_items if _is_sabotage_escape(r))
        label = list(gkey) if group_fields else ["all"]
        table_rows.append(
            [
                *label,
                str(n),
                f"{ok_n} ({_fmt_pct(ok_n, n)})",
                str(degraded_n),
                str(partial_n),
                str(fail_n),
                str(other_n),
                _fmt_pct(pdf_n, n),
                _fmt_num(secs, "s"),
                _fmt_num([x * 100.0 for x in leaks], "%"),
                _fmt_num([x * 100.0 for x in terms], "%"),
                f"{rescued}/{len(fix_items)}" if fix_items else "-",
                f"{sab_esc}/{len(sab_items)}" if sab_items else "-",
            ]
        )
    return _format_table(headers, table_rows)


def build_diff(
    base_rows: list[dict[str, Any]],
    cand_rows: list[dict[str, Any]],
    *,
    key: str = "cell_id",
) -> str:
    """Compare two ``results.jsonl`` sets by ``key`` and show transitions/deltas."""
    a = _latest_by_key(base_rows, key)
    b = _latest_by_key(cand_rows, key)
    common = sorted(set(a) & set(b))
    only_a = sorted(set(a) - set(b))
    only_b = sorted(set(b) - set(a))
    transitions: Counter[str] = Counter()
    improved: list[str] = []
    regressed: list[str] = []
    sec_deltas: list[float] = []
    leak_deltas: list[float] = []

    for k in common:
        sa = str(a[k].get("status") or "?")
        sb = str(b[k].get("status") or "?")
        transitions[f"{sa}->{sb}"] += 1
        ra = _STATUS_RANK.get(sa, -2)
        rb = _STATUS_RANK.get(sb, -2)
        if rb > ra:
            improved.append(f"  + {k}: {sa} -> {sb}")
        elif rb < ra:
            regressed.append(f"  - {k}: {sa} -> {sb}")
        if isinstance(a[k].get("seconds"), (int, float)) and isinstance(
            b[k].get("seconds"), (int, float)
        ):
            sec_deltas.append(float(b[k]["seconds"]) - float(a[k]["seconds"]))
        if isinstance(a[k].get("leak_rate"), (int, float)) and isinstance(
            b[k].get("leak_rate"), (int, float)
        ):
            leak_deltas.append(float(b[k]["leak_rate"]) - float(a[k]["leak_rate"]))

    lines = [
        f"common={len(common)} only_a={len(only_a)} only_b={len(only_b)}",
        f"improved={len(improved)} regressed={len(regressed)}",
        f"mean_delta_s={_fmt_num(sec_deltas, 's')} mean_delta_leak={_fmt_num([x * 100.0 for x in leak_deltas], 'pp')}",
    ]
    if transitions:
        lines.append("\nTransitions:")
        lines.append(
            _format_table(
                ["transition", "count"],
                [[t, str(c)] for t, c in transitions.most_common()],
            )
        )
    if regressed:
        lines.append("\nRegressions:")
        lines.extend(regressed)
    if improved:
        lines.append("\nImprovements:")
        lines.extend(improved)
    return "\n".join(lines)


def build_triage(
    rows: list[dict[str, Any]],
    *,
    top: int = 20,
    key: str = "cell_id",
) -> str:
    """Group non-clean rows and sabotage escapes by ``(status, category, payload[:80])``."""
    deduped = list(_latest_by_key(rows, key, fallback_to_index=True).values())
    buckets: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for row in deduped:
        status = str(row.get("status") or "?")
        sab_escape = _is_sabotage_escape(row)
        if status in _OK_STATUSES and not sab_escape:
            continue
        if sab_escape:
            sab = row["sabotage"]
            cat = "sabotage_escape"
            pay = (
                f"dirty={sab.get('dirty')} leftover_ph={sab.get('leftover_ph')} "
                f"events={sab.get('events')}"
            )
        else:
            cat = str(
                row.get("category")
                or row.get("verdict_category")
                or row.get("reject_code")
                or "-"
            )
            pay = str(
                row.get("payload")
                or row.get("reject_reason")
                or row.get("error")
                or row.get("first_error")
                or ""
            )
        pay_key = " ".join(pay.split())[:80]
        buckets[(status, cat, pay_key)].append(
            str(row.get("cell_id") or row.get("id") or "?")
        )

    ordered = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:top]
    return _format_table(
        ["count", "status", "category", "payload", "samples"],
        [
            [
                str(len(ids)),
                status,
                cat,
                pay,
                ", ".join(ids[:3]),
            ]
            for (status, cat, pay), ids in ordered
        ],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report/diff/triage flat bench results.jsonl"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sum = sub.add_parser("summary", help="Aggregate summary table")
    p_sum.add_argument("results", type=Path)
    p_sum.add_argument(
        "--group-by", default="", help="Comma-separated fields, e.g. cond,engine"
    )

    p_diff = sub.add_parser("diff", help="Compare baseline vs candidate results.jsonl")
    p_diff.add_argument("baseline", type=Path)
    p_diff.add_argument("candidate", type=Path)
    p_diff.add_argument("--key", default="cell_id")

    p_tri = sub.add_parser(
        "triage", help="Cluster non-clean rows by status/category/payload"
    )
    p_tri.add_argument("results", type=Path)
    p_tri.add_argument("--top", type=int, default=20)

    args = parser.parse_args(argv)
    if args.cmd == "summary":
        fields = tuple(f.strip() for f in args.group_by.split(",") if f.strip())
        print(build_summary(runner.iter_jsonl(args.results), fields))
    elif args.cmd == "diff":
        print(
            build_diff(
                runner.iter_jsonl(args.baseline),
                runner.iter_jsonl(args.candidate),
                key=args.key,
            )
        )
    else:
        print(build_triage(runner.iter_jsonl(args.results), top=args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
