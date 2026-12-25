"""cases — ``cases.jsonl`` 沉淀：生产热路径结构化 case 落盘入口 ``CaseSink``。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from texlate.core.text import append_jsonl

__all__ = ["CaseSink"]


class CaseSink:
    """``cases.jsonl`` 追加写入口 (每格一条)。"""

    def __init__(self, path: Path | str) -> None:
        """Jsonl 落点 (父目录写时自建)。"""
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(
        self,
        cell: dict[str, Any],
        *,
        corpus_id: str | None = None,
        cond: str | None = None,
        engine: str | None = None,
    ) -> dict[str, Any]:
        """Cell → 结构化 case 记录并落盘 (jsonl 追加，utf-8)。"""
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "corpus": corpus_id or cell.get("project"),
            "cond": cond or cell.get("cond"),
            "engine": engine or cell.get("engine"),
            "main": cell.get("main"),
            "verdict": cell.get("verdict"),
            "final_pdf": cell.get("final_pdf"),
            "final_errors": cell.get("final_errors"),
            "started_fail": cell.get("started_fail"),
            "rounds": [
                {
                    "round": r.get("round"),
                    "cat": r.get("category"),
                    "pay": r.get("payload"),
                    "pdf": r.get("pdf"),
                    "n_errors": r.get("n_errors"),
                    "warnings": r.get("warnings") or [],
                }
                for r in cell.get("rounds") or []
            ],
            "actions": [
                {
                    "round": a.get("round"),
                    "rule": a.get("rule"),
                    "result": a.get("detail"),
                }
                for a in cell.get("actions") or []
            ],
            "installed": cell.get("installed") or [],
            # 「看见/拒修」面：actions/rules_fired 的互补——when 命中但
            # cond/applied 败阵的规则 (loop 相; precheck 败阵本就在 actions)。
            "rules_declined": cell.get("rules_declined") or [],
            # REJECT 决策面：gate/loop 相 REJECT 不进 actions 列——verdict
            # ``reject:<rid>`` 的结构化名单，与 rules_fired 分工不重叠。
            "gate_fired": cell.get("gate_fired") or [],
            "decline_notes": cell.get("decline_notes") or [],
            "advisories": cell.get("advisories") or [],
            "log_excerpt": cell.get("log_excerpt") or "",
        }
        # 线程锁防同进程交错、flock 防跨进程截断——bench 并行/多 worker 可共享同一 cases.jsonl。
        with self._lock:
            append_jsonl(self.path, rec)
        return rec
