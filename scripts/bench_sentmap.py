# ruff: noqa: INP001
"""对齐与分句质量/性能可复现评测脚本（12 篇真实 deepseek-v4.1-flash 任务）。

用法::

    .venv/bin/python scripts/bench_sentmap.py
    .venv/bin/python scripts/bench_sentmap.py --samples 6
    .venv/bin/python scripts/bench_sentmap.py --json /tmp/sentmap_after.json
    .venv/bin/python scripts/bench_sentmap.py --compare /tmp/sentmap_before.json

评估文本提取直接按 ``LineGeom`` 字形中心归属（而非 PyMuPDF ``clip=`` 模糊边缘），
确保 ``noEnd`` / ``midCut`` 只反映真实的切砖与边界错误。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from texlate.compile.align.assemble import _compute_alignment  # noqa: E402
from texlate.compile.align.stream import (  # noqa: E402
    CharStreamGeom,
    _char_stream,
    _tex_strip,
)

_PH_RX = re.compile(r"\[\[[A-Z_0-9]+\]\]")
_OPEN_BRK_R_RX = re.compile(r"\[[0-9,\s\-–—]+$")
_OPEN_BRK_L_RX = re.compile(r"^[0-9,\s\-–—]+\]")
_EN_END_RX = re.compile(r"[.!?\"'”’)\]]$|\[[0-9,\s\-–—;a-zA-Z.]+\]$")
_ZH_END_RX = re.compile(r"[。！？…”’」』）)\]】]$|\[[0-9,\s\-–—;a-zA-Z.]+\]$")
_EN_MID_WORD_RX = re.compile(r"[a-z]{2}$")
_SCALE = 10000.0
_OVERLAP_IOMIN = 0.25
_IV_MIN_ND = 15
_BIG_EN_MIN_ND = 15
_BIG_ZH_MIN_ND = 8
_MID_EN_MIN_LEN = 25
_MID_ZH_MIN_LEN = 10


def _norm_alnum(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", s).lower()


def _iomin(a: list[int], b: list[int]) -> float:
    if a[0] != b[0]:
        return 0.0
    ix0, iy0 = max(a[1], b[1]), max(a[2], b[2])
    ix1, iy1 = min(a[3], b[3]), min(a[4], b[4])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1, (a[3] - a[1]) * (a[4] - a[2]))
    area_b = max(1, (b[3] - b[1]) * (b[4] - b[2]))
    return inter / min(area_a, area_b)


def _geom_text(geom: CharStreamGeom, rects: list[list[int]]) -> str:
    """按字形中心严格归属提取矩形内文本（消除 PyMuPDF clip 边缘渗入）。"""
    by_page: dict[int, list[Any]] = {}
    for lg in geom.lines:
        by_page.setdefault(lg.page, []).append(lg)
    parts: list[str] = []
    for p, x0, y0, x1, y1 in rects:
        rx0, ry0, rx1, ry1 = x0 / _SCALE, y0 / _SCALE, x1 / _SCALE, y1 / _SCALE
        for lg in by_page.get(p, []):
            if lg.prose_y1 < ry0 - 0.002 or lg.prose_y0 > ry1 + 0.002:
                continue
            row_chars = [
                ch.c
                for ch in lg.chars
                if rx0 <= (ch.x0 + ch.x1) * 0.5 <= rx1
                and ry0 <= (ch.y0 + ch.y1) * 0.5 <= ry1
            ]
            if row_chars:
                parts.append("".join(row_chars))
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def _count_overlaps(beads: list[dict[str, Any]], key: str) -> int:
    by_page: dict[int, list[tuple[int, list[int]]]] = {}
    for b in beads:
        for r in b[key]:
            by_page.setdefault(r[0], []).append((b["s"], r))
    seen: set[tuple[int, int, int]] = set()
    for p, items in by_page.items():
        items.sort(key=lambda x: x[1][2])
        for i, (s1, r1) in enumerate(items):
            for s2, r2 in items[i + 1 :]:
                if r2[2] > r1[4]:
                    break
                if s1 != s2 and _iomin(r1, r2) > _OVERLAP_IOMIN:
                    seen.add((min(s1, s2), max(s1, s2), p))
    return len(seen)


def _exact_iv_anomalies(
    marks: dict[int, list[dict[str, Any]]] | None,
    by_seq: dict[int, dict[str, Any]],
    side: str,
) -> tuple[int, int]:
    """统计 /TLXC exact_ivs 相对原文规范化长度的欠覆盖 / 过覆盖块数。"""
    if not marks:
        return 0, 0
    under = over = 0
    for seq, occs in marks.items():
        c = by_seq.get(seq)
        if not c:
            continue
        nd_len = len(_norm_alnum(_tex_strip(str(c.get(side) or ""))))
        if nd_len < _IV_MIN_ND:
            continue
        total = sum(
            max(0, b - a) for occ in occs for a, b in (occ.get("stream_spans") or [])
        )
        if total <= 0:
            continue
        if total < nd_len * 0.65:
            under += 1
        elif total > max(nd_len * 2.2 + 120, 260):
            over += 1
    return under, over


def _load_tasks(db_path: Path, model: str, limit: int | None) -> list[dict[str, Any]]:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT id, arxiv_id FROM tasks WHERE model=? ORDER BY updated_at DESC",
        (model,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        tdir = Path(os.path.expanduser(f"~/.texlate/tasks/{r['id']}"))
        files = {
            f["kind"]: f["path"]
            for f in con.execute(
                "SELECT kind, path FROM files WHERE task_id=? ORDER BY rev",
                (r["id"],),
            )
        }
        if all(k in files for k in ("dual_json", "en_pdf", "zh_pdf")):
            out.append(
                {
                    "id": r["id"],
                    "arxiv_id": r["arxiv_id"],
                    "dir": tdir,
                    "files": files,
                }
            )
        if limit and len(out) >= limit:
            break
    con.close()
    return out


def _check_big(  # noqa: PLR0913, PLR0917 -- 基准脚本显式传参保持简洁
    tag: str,
    task_id: str,
    seq: int,
    kind: str,
    src: str,
    txt: str,
    *,
    min_nd: int,
    pad: int,
    raw_pad: int,
    tail_src: int,
    counts: Counter[str],
    samples_out: list[dict[str, Any]],
) -> None:
    src_nd = _norm_alnum(_PH_RX.sub("", src))
    txt_nd = _norm_alnum(txt)
    if (
        txt
        and len(src_nd) >= min_nd
        and len(txt_nd) > max(len(src_nd) * 1.8 + pad, len(src) + raw_pad)
    ):
        counts[tag] += 1
        samples_out.append(
            {
                "tag": tag,
                "task": task_id,
                "seq": seq,
                "kind": kind,
                "src_len": len(src_nd),
                "pdf_len": len(txt_nd),
                "src": src[-tail_src:],
                "pdf": txt[-tail_src:],
            }
        )


def _eval_bead(  # noqa: PLR0913 -- 基准脚本显式传参保持无额外包装类
    task_id: str,
    b: dict[str, Any],
    by_seq: dict[int, dict[str, Any]],
    *,
    en_geom: CharStreamGeom | None,
    zh_geom: CharStreamGeom | None,
    counts: Counter[str],
    kind_em_z: Counter[str],
    samples_out: list[dict[str, Any]],
) -> None:
    c = by_seq.get(b["s"], {})
    kind = str(c.get("kind") or "?")
    esrc = str(c.get("en") or "")[b["eo"][0] : b["eo"][1]].strip()
    zsrc = str(c.get("zh") or "")[b["zo"][0] : b["zo"][1]].strip()
    if not b["e"]:
        counts["emE"] += 1
    if not b["z"]:
        counts["emZ"] += 1
        kind_em_z[kind] += 1
    et = _geom_text(en_geom, b["e"]) if (b["e"] and en_geom) else ""
    zt = _geom_text(zh_geom, b["z"]) if (b["z"] and zh_geom) else ""

    if et and (_OPEN_BRK_R_RX.search(et) or _OPEN_BRK_L_RX.search(et)):
        counts["brkE"] += 1
    if zt and (_OPEN_BRK_R_RX.search(zt) or _OPEN_BRK_L_RX.search(zt)):
        counts["brkZ"] += 1

    _check_big(
        "bigE",
        task_id,
        b["s"],
        kind,
        esrc,
        et,
        min_nd=_BIG_EN_MIN_ND,
        pad=60,
        raw_pad=80,
        tail_src=80,
        counts=counts,
        samples_out=samples_out,
    )
    _check_big(
        "bigZ",
        task_id,
        b["s"],
        kind,
        zsrc,
        zt,
        min_nd=_BIG_ZH_MIN_ND,
        pad=40,
        raw_pad=50,
        tail_src=60,
        counts=counts,
        samples_out=samples_out,
    )

    if et and esrc.endswith(".") and not _EN_END_RX.search(et):
        counts["noEndE"] += 1
        if (
            len(et) > _MID_EN_MIN_LEN
            and _EN_MID_WORD_RX.search(et)
            and not esrc.rstrip(".").endswith(et[-2:])
        ):
            counts["midCutE"] += 1
            samples_out.append(
                {
                    "tag": "midCutE",
                    "task": task_id,
                    "seq": b["s"],
                    "kind": kind,
                    "src_len": len(esrc),
                    "pdf_len": len(et),
                    "src": esrc[-80:],
                    "pdf": et[-80:],
                }
            )
    if zt and zsrc.endswith("。") and not _ZH_END_RX.search(zt):
        counts["noEndZ"] += 1
        if len(zt) > _MID_ZH_MIN_LEN and not zsrc.rstrip("。").endswith(zt[-2:]):
            counts["midCutZ"] += 1
            samples_out.append(
                {
                    "tag": "midCutZ",
                    "task": task_id,
                    "seq": b["s"],
                    "kind": kind,
                    "src_len": len(zsrc),
                    "pdf_len": len(zt),
                    "src": zsrc[-60:],
                    "pdf": zt[-60:],
                }
            )


def _eval_paper(
    task: dict[str, Any], samples_out: list[dict[str, Any]]
) -> dict[str, Any]:
    tdir = task["dir"]
    files = task["files"]
    dual = json.loads((tdir / files["dual_json"]).read_text(encoding="utf-8"))
    by_seq = {c["seq"]: c for c in dual["chunks"] if isinstance(c.get("seq"), int)}
    en_pdf = tdir / files["en_pdf"]
    zh_pdf = tdir / files["zh_pdf"]

    t0 = time.monotonic()
    _sp, sm = _compute_alignment(
        en_pdf, zh_pdf, dual["chunks"], source_root=tdir, with_sentmap=True
    )
    dt_ms = (time.monotonic() - t0) * 1000.0
    assert sm is not None
    beads = sm["beads"]
    gz_kb = (
        len(
            gzip.compress(
                json.dumps(sm, ensure_ascii=False, separators=(",", ":")).encode()
            )
        )
        / 1024.0
    )

    en_cs = _char_stream(en_pdf, collect_marks=True)
    zh_cs = _char_stream(zh_pdf, collect_marks=True)
    under_e, over_e = _exact_iv_anomalies(en_cs.marks, by_seq, "en")
    under_z, over_z = _exact_iv_anomalies(zh_cs.marks, by_seq, "zh")

    counts: Counter[str] = Counter()
    kind_em_z: Counter[str] = Counter()
    for b in beads:
        _eval_bead(
            task["id"],
            b,
            by_seq,
            en_geom=en_cs.geom,
            zh_geom=zh_cs.geom,
            counts=counts,
            kind_em_z=kind_em_z,
            samples_out=samples_out,
        )

    return {
        "id": task["id"],
        "arxiv_id": task["arxiv_id"],
        "ms": round(dt_ms, 1),
        "gz_kb": round(gz_kb, 1),
        "beads": len(beads),
        "emE": counts["emE"],
        "emZ": counts["emZ"],
        "ovE": _count_overlaps(beads, "e"),
        "ovZ": _count_overlaps(beads, "z"),
        "brkE": counts["brkE"],
        "brkZ": counts["brkZ"],
        "bigE": counts["bigE"],
        "bigZ": counts["bigZ"],
        "noEndE": counts["noEndE"],
        "noEndZ": counts["noEndZ"],
        "midCutE": counts["midCutE"],
        "midCutZ": counts["midCutZ"],
        "ivUnderE": under_e,
        "ivOverE": over_e,
        "ivUnderZ": under_z,
        "ivOverZ": over_z,
        "kind_emZ": dict(kind_em_z),
    }


def _print_table(rows: list[dict[str, Any]], totals: dict[str, Any]) -> None:
    hdr = (
        f"{'task_id':18s} | {'arXiv':12s} | {'ms':>6s} | {'gzKB':>4s} | {'beads':>5s} | "
        f"{'emE/Z':>6s} | {'ovE/Z':>7s} | {'brkE/Z':>6s} | {'bigE/Z':>6s} | "
        f"{'noEndE/Z':>8s} | {'midCutE/Z':>9s} | {'ivU/O(E,Z)':>11s}"
    )
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r['id']:18s} | {r['arxiv_id']:12s} | {r['ms']:6.0f} | {r['gz_kb']:4.1f} | "
            f"{r['beads']:5d} | {r['emE']:2d}/{r['emZ']:<3d} | {r['ovE']:3d}/{r['ovZ']:<3d} | "
            f"{r['brkE']:2d}/{r['brkZ']:<3d} | {r['bigE']:2d}/{r['bigZ']:<3d} | "
            f"{r['noEndE']:3d}/{r['noEndZ']:<4d} | {r['midCutE']:3d}/{r['midCutZ']:<5d} | "
            f"{r['ivUnderE']}/{r['ivOverE']},{r['ivUnderZ']}/{r['ivOverZ']}"
        )
    print("-" * len(hdr))
    print(
        f"{'TOTAL':18s} | {'-':12s} | {totals['ms']:6.0f} | {totals['gz_kb']:4.1f} | "
        f"{totals['beads']:5d} | {totals['emE']:2d}/{totals['emZ']:<3d} | "
        f"{totals['ovE']:3d}/{totals['ovZ']:<3d} | {totals['brkE']:2d}/{totals['brkZ']:<3d} | "
        f"{totals['bigE']:2d}/{totals['bigZ']:<3d} | {totals['noEndE']:3d}/{totals['noEndZ']:<4d} | "
        f"{totals['midCutE']:3d}/{totals['midCutZ']:<5d} | "
        f"{totals['ivUnderE']}/{totals['ivOverE']},{totals['ivUnderZ']}/{totals['ivOverZ']}"
    )
    kemz = totals["kind_emZ"]
    if kemz:
        print(
            "kind_emZ:",
            ", ".join(f"{k}:{v}" for k, v in sorted(kemz.items(), key=lambda x: -x[1])),
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="SentMap 质量与性能基线评测")
    ap.add_argument("--db", default=os.path.expanduser("~/.texlate/texlate.db"))
    ap.add_argument("--model", default="deepseek-v4.1-flash")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--samples", type=int, default=0)
    ap.add_argument("--json", dest="json_out", default=None)
    ap.add_argument("--compare", default=None)
    args = ap.parse_args()

    tasks = _load_tasks(Path(args.db), args.model, args.limit)
    samples: list[dict[str, Any]] = []
    rows = [_eval_paper(t, samples) for t in tasks]

    sum_keys = (
        "ms",
        "gz_kb",
        "beads",
        "emE",
        "emZ",
        "ovE",
        "ovZ",
        "brkE",
        "brkZ",
        "bigE",
        "bigZ",
        "noEndE",
        "noEndZ",
        "midCutE",
        "midCutZ",
        "ivUnderE",
        "ivOverE",
        "ivUnderZ",
        "ivOverZ",
    )
    totals: dict[str, Any] = {k: round(sum(r[k] for r in rows), 1) for k in sum_keys}
    kemz: Counter[str] = Counter()
    for r in rows:
        kemz.update(r["kind_emZ"])
    totals["kind_emZ"] = dict(kemz)

    _print_table(rows, totals)

    if args.compare:
        prev = json.loads(Path(args.compare).read_text(encoding="utf-8"))["totals"]
        print("\n=== DIFF vs BASELINE ===")
        for k in sum_keys:
            a, b = prev.get(k, 0), totals[k]
            if a != b:
                print(f"  {k:10s}: {a} -> {b} ({b - a:+g})")

    if args.samples > 0:
        for tag in ("bigE", "bigZ", "midCutE", "midCutZ"):
            grp = [s for s in samples if s["tag"] == tag]
            if tag.startswith("big"):
                grp.sort(key=lambda x: x["pdf_len"] - x["src_len"], reverse=True)
            print(f"\n=== Sample {tag} ({len(grp)} total) ===")
            for s in grp[: args.samples]:
                print(
                    f"  {s['task']} seq={s['seq']} ({s['kind']}) "
                    f"{s['src_len']}->{s['pdf_len']} | SRC={s['src']!r} | PDF={s['pdf']!r}"
                )

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"rows": rows, "totals": totals}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
