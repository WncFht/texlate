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
            "rules_declined": cell.get("rules_declined") or [],
            "gate_fired": cell.get("gate_fired") or [],
            "advisories": cell.get("advisories") or [],
            "log_excerpt": cell.get("log_excerpt") or "",
        }
        # 线程锁防同进程交错，append_jsonl 内部 flock 防跨进程截断
        with self._lock:
            append_jsonl(self.path, rec)
        return rec
