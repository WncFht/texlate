#!/usr/bin/env python3
"""Lightweight kernel-free pairwise A/B blind translation judge.

Compares two output directories (containing ``work/<safe_id>/.../state/state.json``)
or two JSONL files of ``{id, chunk_id, src, zh}`` rows. Applies deterministic
order swapping to remove A/B position bias, attaches short defect tags, caches
real judge calls in SQLite, and supports ``--worst N`` export for manual inspection.

Usage::

    python3 bench/qual_judge.py --a tmp/arm-a --b tmp/arm-b --judge mock --out tmp/qual-mock --worst 10
    uv run python bench/qual_judge.py --a a.jsonl --b b.jsonl --judge real --judge-model swe-2-max --out tmp/qual-real
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

import runner

from texlate.core.text import CJK_RX

PH_TOKEN_RX = re.compile(r"\[\[[A-Z_]+_\d+\]\]|\[\[[A-Z][A-Z_]*\]\]")
EN_WORD_RX = re.compile(r"[A-Za-z]{4,}")
CS_RX = re.compile(r"\\[a-zA-Z@]+\*?")
JSON_FENCE_RX = re.compile(
    r"^\s*```[A-Za-z]*\s*\n(?P<body>.*?)\n?\s*```\s*$", re.DOTALL
)

DEFECT_TAGS = (
    "placeholder",
    "untranslated",
    "omission",
    "addition",
    "mistranslation",
    "terminology",
    "fluency",
)

JUDGE_SYSTEM = """\
You are a blind bilingual (English to Chinese) judge for academic LaTeX fragments.
Compare Candidate A and Candidate B against Source. Ignore formatting wrappers.
Check placeholder fidelity ([[TYPE_n]] tokens must match Source exactly),
completeness, accuracy, terminology, and natural Chinese fluency.
Respond with strict JSON only:
{"winner": "A" | "B" | "tie", "tags_a": [...], "tags_b": [...], "reason": "<=120 chars"}
Allowed tags: placeholder, untranslated, omission, addition, mistranslation, terminology, fluency.
"""


def _paper_id_from_state(root: Path, state_path: Path) -> str:
    """Derive paper id from ``work/<pid>/.../state/state.json`` or ``<pid>/.../state/state.json``."""
    parts = state_path.relative_to(root).parts
    if len(parts) >= 4 and parts[0] == "work":
        return parts[1]
    if len(parts) >= 3 and parts[-2] == "state":
        return parts[0]
    return root.name


def _load_pairs(path: Path) -> dict[str, dict[str, str]]:
    """Load ``{pair_key: {id, chunk_id, src, zh}}`` from a JSONL file or bench output dir."""
    out: dict[str, dict[str, str]] = {}
    if path.is_file():
        for row in runner.iter_jsonl(path):
            pid = str(row.get("id") or row.get("paper") or "unknown")
            cid = str(row.get("chunk_id") or "")
            src = str(row.get("src") or row.get("source") or "")
            zh = str(row.get("zh") or row.get("translation") or "")
            if not cid:
                continue
            norm_id = runner.safe_paper_id(pid)
            out[f"{norm_id}|{cid}"] = {
                "id": pid,
                "chunk_id": cid,
                "src": src,
                "zh": zh,
            }
        return out

    if not path.is_dir():
        msg = f"input path does not exist: {path}"
        raise FileNotFoundError(msg)

    state_by_dir: dict[Path, Path] = {}
    for pattern in ("state.json", "state.jsonl"):
        for state_path in sorted(path.rglob(pattern)):
            if state_path.parent.name != "state":
                continue
            # Prefer real StateStore state.jsonl over legacy state.json in the same dir.
            state_by_dir[state_path.parent] = state_path

    seen_from: dict[str, Path] = {}
    for state_path in sorted(state_by_dir.values()):
        pid = _paper_id_from_state(path, state_path)
        norm_id = runner.safe_paper_id(pid)
        for row in runner.load_delivered_chunks(state_path):
            cid = str(row["chunk_id"])
            pkey = f"{norm_id}|{cid}"
            prev = seen_from.get(pkey)
            if prev is not None and prev != state_path:
                msg = f"multiple arms collide for {pkey!r}: {prev} vs {state_path}"
                raise ValueError(msg)
            seen_from[pkey] = state_path
            out[pkey] = {
                "id": pid,
                "chunk_id": cid,
                "src": str(row.get("source") or ""),
                "zh": str(row.get("translation") or ""),
            }
    return out


def _defect_signals(src: str, zh: str) -> tuple[int, list[str]]:
    """Deterministic defect penalty and short tags (used by mock judge and worst-N ranking)."""
    tags: list[str] = []
    penalty = 0
    src_ph = Counter(PH_TOKEN_RX.findall(src))
    zh_ph = Counter(PH_TOKEN_RX.findall(zh))
    if src_ph != zh_ph:
        tags.append("placeholder")
        penalty += 5 * sum((src_ph - zh_ph).values()) + 5 * sum(
            (zh_ph - src_ph).values()
        )
    if not zh.strip() or zh.strip() == src.strip():
        tags.append("untranslated")
        penalty += 20
        return penalty, tags
    zh_clean = CS_RX.sub(" ", PH_TOKEN_RX.sub(" ", zh))
    en_left = len(EN_WORD_RX.findall(zh_clean))
    if en_left >= 6:
        tags.append("omission")
        penalty += en_left
    if (
        not CJK_RX.search(zh_clean)
        and len(EN_WORD_RX.findall(CS_RX.sub(" ", PH_TOKEN_RX.sub(" ", src)))) >= 2
    ):
        tags.append("untranslated")
        penalty += 10
    return penalty, tags


def should_swap(pair_key: str, seed: int) -> bool:
    """Deterministic 50/50 A/B presentation flip to remove position bias."""
    digest = hashlib.sha256(f"{seed}:{pair_key}".encode()).digest()
    return bool(digest[0] & 1)


def mock_judge_pair(src: str, cand_a: str, cand_b: str) -> dict[str, Any]:
    """Offline deterministic pairwise judge (zero API calls)."""
    pen_a, tags_a = _defect_signals(src, cand_a)
    pen_b, tags_b = _defect_signals(src, cand_b)
    if pen_a < pen_b:
        winner = "A"
    elif pen_b < pen_a:
        winner = "B"
    else:
        winner = "tie"
    return {
        "winner": winner,
        "tags_a": tags_a,
        "tags_b": tags_b,
        "reason": f"pen={pen_a} vs {pen_b}",
        "severity": max(pen_a, pen_b),
    }


def _decode_first_object(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    idx = text.find("{")
    while idx != -1:
        try:
            obj, _end = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            idx = text.find("{", idx + 1)
            continue
        if isinstance(obj, dict):
            return obj
        idx = text.find("{", idx + 1)
    return None


def parse_judge_json(raw: str) -> dict[str, Any] | None:
    """Parse strict pairwise JSON response with optional markdown code-fence stripping."""
    m = JSON_FENCE_RX.match(raw)
    body = m.group("body") if m else raw
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        data = _decode_first_object(body)
    if not isinstance(data, dict):
        return None
    winner = str(data.get("winner") or "").strip()
    if winner not in ("A", "B", "tie"):
        return None
    raw_a = data.get("tags_a")
    raw_b = data.get("tags_b")
    if (raw_a is not None and not isinstance(raw_a, list)) or (
        raw_b is not None and not isinstance(raw_b, list)
    ):
        return None
    tags_a = [str(t) for t in (raw_a or []) if str(t) in DEFECT_TAGS]
    tags_b = [str(t) for t in (raw_b or []) if str(t) in DEFECT_TAGS]
    return {
        "winner": winner,
        "tags_a": tags_a,
        "tags_b": tags_b,
        "reason": str(data.get("reason") or "")[:120],
        "severity": 5 * (len(tags_a) + len(tags_b)),
    }


def deswap_verdict(verdict: dict[str, Any], swapped: bool) -> dict[str, Any]:
    """Map presented ``A/B`` winner and tags back to real arm ``a/b``."""
    raw_winner = verdict["winner"]
    if not swapped:
        winner = {"A": "a", "B": "b", "tie": "tie"}[raw_winner]
        tags_a, tags_b = list(verdict["tags_a"]), list(verdict["tags_b"])
    else:
        winner = {"A": "b", "B": "a", "tie": "tie"}[raw_winner]
        tags_a, tags_b = list(verdict["tags_b"]), list(verdict["tags_a"])
    res: dict[str, Any] = {
        "winner": winner,
        "tags_a": tags_a,
        "tags_b": tags_b,
        "reason": verdict.get("reason", ""),
        "severity": int(verdict.get("severity", 0)),
        "swapped": swapped,
    }
    if verdict.get("error") is not None:
        res["error"] = verdict["error"]
    return res


def _judge_user_prompt(src: str, cand_a: str, cand_b: str) -> str:
    return f"[Source]\n{src}\n\n[Candidate A]\n{cand_a}\n\n[Candidate B]\n{cand_b}"


async def _real_judge_call(
    client: Any,
    cache: runner.LLMCache,
    model: str,
    src: str,
    cand_a: str,
    cand_b: str,
) -> dict[str, Any]:
    user = _judge_user_prompt(src, cand_a, cand_b)
    # Parse BEFORE caching so malformed judge output is never persisted to SQLite.
    parsed_box: list[dict[str, Any] | None] = []

    def _accept(text: str) -> bool:
        p = parse_judge_json(text)
        parsed_box.append(p)
        return p is not None

    raw = await runner.cached_chat(
        cache,
        client,
        model,
        [
            {"role": "system", "content": JUDGE_SYSTEM},
            {"role": "user", "content": user},
        ],
        temperature=0.0,
        max_tokens=512,
        should_cache=_accept,
    )
    parsed = parsed_box[0] if parsed_box else parse_judge_json(raw)
    if parsed is None:
        return {
            "winner": "tie",
            "tags_a": [],
            "tags_b": [],
            "reason": f"unparseable:{raw[:80]}",
            "severity": 0,
            "error": "unparseable",
        }
    return parsed


def evaluate_pairs(
    pairs_a: dict[str, dict[str, str]],
    pairs_b: dict[str, dict[str, str]],
    *,
    judge_mode: str = "mock",
    judge_model: str = "swe-2-max",
    banned_model: str = "swe-2-medium",
    seed: int = 42,
    limit: int = 0,
    cache: runner.LLMCache | None = None,
    base_url: str = "",
    api_key: str = "",
) -> list[dict[str, Any]]:
    """Run blind pairwise A/B evaluation across matched keys."""
    if judge_mode == "real":
        if not (judge_model or "").strip():
            msg = "judge_model must be non-empty in real mode"
            raise runner.ModelDowngradeError(msg)
        if judge_model.strip() == banned_model.strip():
            msg = f"refusing self-judge with banned model {banned_model!r}"
            raise runner.ModelDowngradeError(msg)
    keys = sorted(set(pairs_a) & set(pairs_b))
    if limit > 0:
        keys = keys[:limit]

    async def _run() -> list[dict[str, Any]]:
        client: Any = None
        if judge_mode == "real":
            if cache is None:
                msg = "real judge mode requires LLMCache"
                raise ValueError(msg)
            from texlate.llm.gateway.client import DEFAULT_BASE_URL, env_credentials

            env_url, env_key, _model, env_dialect = env_credentials()
            client = runner.open_chat_client(
                base_url or env_url or DEFAULT_BASE_URL,
                api_key or env_key,
                env_dialect,
            )
        out: list[dict[str, Any]] = []
        try:
            for key in keys:
                ra, rb = pairs_a[key], pairs_b[key]
                src = ra["src"] or rb["src"]
                swapped = should_swap(key, seed)
                first, second = (
                    (rb["zh"], ra["zh"]) if swapped else (ra["zh"], rb["zh"])
                )
                if client is not None and cache is not None:
                    raw_v = await _real_judge_call(
                        client, cache, judge_model, src, first, second
                    )
                else:
                    raw_v = mock_judge_pair(src, first, second)
                v = deswap_verdict(raw_v, swapped)
                out.append(
                    {
                        "pair_key": key,
                        "id": ra["id"],
                        "chunk_id": ra["chunk_id"],
                        "src": src,
                        "zh_a": ra["zh"],
                        "zh_b": rb["zh"],
                        **v,
                    }
                )
        finally:
            if client is not None:
                await client.aclose()
        return out

    return asyncio.run(_run())


def export_worst(
    records: list[dict[str, Any]], out_path: Path, n: int
) -> list[dict[str, Any]]:
    """Write the ``n`` highest-severity pairs (errored/unparseable first) for inspection."""
    ranked = sorted(
        records,
        key=lambda r: (
            0 if r.get("error") else 1,
            -int(r.get("severity", 0)),
            -(len(r.get("tags_a") or []) + len(r.get("tags_b") or [])),
            str(r.get("pair_key", "")),
        ),
    )[:n]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for row in ranked:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return ranked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Blind pairwise A/B translation quality judge"
    )
    parser.add_argument(
        "--a", type=Path, required=True, help="Arm A output dir or JSONL"
    )
    parser.add_argument(
        "--b", type=Path, required=True, help="Arm B output dir or JSONL"
    )
    parser.add_argument("--out", type=Path, required=True, help="Output directory")
    parser.add_argument("--judge", choices=("mock", "real"), default="mock")
    parser.add_argument("--judge-model", default="swe-2-max")
    parser.add_argument("--banned-model", default="swe-2-medium")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--cache-db", type=Path, default=None)
    parser.add_argument("--budget-usd", type=float, default=None)
    parser.add_argument(
        "--price-in",
        type=float,
        default=None,
        help="Input USD per 1M tokens override (real mode)",
    )
    parser.add_argument(
        "--price-out",
        type=float,
        default=None,
        help="Output USD per 1M tokens override (real mode)",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--worst", type=int, default=0, help="Export worst N pairs to worst.jsonl"
    )
    args = parser.parse_args(argv)

    pairs_a = _load_pairs(args.a)
    pairs_b = _load_pairs(args.b)
    args.out.mkdir(parents=True, exist_ok=True)
    prices = runner.prices_from_cli(args.judge_model, args.price_in, args.price_out)
    cache = (
        runner.LLMCache(
            args.cache_db or (args.out / "judge_cache.sqlite"),
            budget_usd=args.budget_usd,
            prices=prices,
        )
        if args.judge == "real"
        else None
    )
    try:
        records = evaluate_pairs(
            pairs_a,
            pairs_b,
            judge_mode=args.judge,
            judge_model=args.judge_model,
            banned_model=args.banned_model,
            seed=args.seed,
            limit=args.limit,
            cache=cache,
            base_url=args.base_url,
        )
    finally:
        if cache is not None:
            cache.close()

    judgments_path = args.out / "judgments.jsonl"
    with judgments_path.open("w", encoding="utf-8") as fh:
        for row in records:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    wins = Counter(r["winner"] for r in records)
    tags_a = Counter(t for r in records for t in r.get("tags_a", []))
    tags_b = Counter(t for r in records for t in r.get("tags_b", []))
    print(f"pairs={len(records)} a={wins['a']} b={wins['b']} tie={wins['tie']}")
    if tags_a:
        print(f"tags_a: {dict(tags_a.most_common())}")
    if tags_b:
        print(f"tags_b: {dict(tags_b.most_common())}")
    if args.worst > 0:
        worst_path = args.out / "worst.jsonl"
        exported = export_worst(records, worst_path, args.worst)
        print(f"exported {len(exported)} worst pair(s) to {worst_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
