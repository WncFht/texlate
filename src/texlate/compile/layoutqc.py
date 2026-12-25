"""轻量同引擎版面 QC 内核（Clean-Slate ``compile/layoutqc.py``）。

基于 ``core.texlog.ParsedLog``、``compile.marks`` 发射侧真值与 ``pdftotext``
提供无重编、零 LLM 的同引擎（en vs zh）版面回归体检：

- 页数比异常检测（``align_page_count``）；
- 严重 overfull 告警汇总（``layout:overfull``）；
- 发射侧 ``.txlm`` 浮体丢失/漂移/出页对拍（委托 ``marks.compare_marks``）；
- 统一返回强类型 ``LayoutQcReport``（``tier`` 为 ``"clean" | "warn" | "hard"``）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.marks import compare_marks, parse_txlm
from texlate.core.sandbox import find_tool, run_process
from texlate.core.texlog import ParsedLog, parse_log_file

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "PAGE_RATIO_HI",
    "PAGE_RATIO_LO",
    "LayoutQcReport",
    "check_layout_qc",
    "count_pdf_pages_text",
]

PAGE_RATIO_LO: Final = 0.65
PAGE_RATIO_HI: Final = 1.45
_HARD_SIGS: Final[frozenset[str]] = frozenset(
    {"layout:no_pdf", "layout:lost_element", "layout:offpage"}
)


@dataclass(slots=True)
class LayoutQcReport:
    """同引擎版面 QC 产物。"""

    tier: str = "clean"
    findings: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 可落盘字典。"""
        return {
            "tier": self.tier,
            "findings": list(self.findings),
            "metrics": dict(self.metrics),
        }


def count_pdf_pages_text(pdf: Path, *, timeout: float = 30.0) -> int | None:
    """经 ``pdftotext`` 统计 PDF 文本页数；工具缺席或失败返回 ``None``。"""
    tool = find_tool("pdftotext")
    if tool is None or not pdf.is_file():
        return None
    rc, out, _sec, to = run_process(
        [tool, "-enc", "UTF-8", str(pdf), "-"],
        cwd=pdf.parent,
        env={},
        timeout=timeout,
        merge_stderr=False,
    )
    if to or rc != 0:
        return None
    pages = out.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return len(pages)


def _tier_from_findings(findings: list[dict[str, Any]]) -> str:
    if any(f.get("sig") in _HARD_SIGS for f in findings):
        return "hard"
    return "warn" if findings else "clean"


def check_layout_qc(
    zh_pdf: Path | None,
    *,
    zh_log: ParsedLog | Path | None = None,
    base_pdf: Path | None = None,
    zh_txlm: Path | None = None,
    base_txlm: Path | None = None,
) -> LayoutQcReport:
    """运行轻量同引擎版面 QC，产出 ``LayoutQcReport``。"""
    findings: list[dict[str, Any]] = []
    metrics: dict[str, Any] = {}

    if zh_pdf is None or not zh_pdf.is_file():
        findings.append({"sig": "layout:no_pdf"})
        return LayoutQcReport(tier="hard", findings=findings, metrics=metrics)

    pl = zh_log if isinstance(zh_log, ParsedLog) else parse_log_file(zh_log)
    ov = pl.warnings.by_class.get("overfull", 0)
    metrics["overfull_warnings"] = ov
    metrics["n_errors"] = pl.n_errors

    zh_pages = count_pdf_pages_text(zh_pdf)
    base_pages = count_pdf_pages_text(base_pdf) if base_pdf is not None else None
    if zh_pages is not None:
        metrics["zh_pages"] = zh_pages
    if base_pages is not None:
        metrics["base_pages"] = base_pages
    if zh_pages and base_pages:
        ratio = round(zh_pages / base_pages, 3)
        metrics["page_ratio"] = ratio
        if not (PAGE_RATIO_LO <= ratio <= PAGE_RATIO_HI):
            findings.append(
                {
                    "sig": "align_page_count",
                    "zh": zh_pages,
                    "base": base_pages,
                    "ratio": ratio,
                }
            )

    if zh_txlm is not None and zh_txlm.is_file():
        zh_m = parse_txlm(zh_txlm)
        base_m = (
            parse_txlm(base_txlm)
            if base_txlm is not None and base_txlm.is_file()
            else None
        )
        m_findings = compare_marks(
            zh_m,
            base_m,
            zh_pages=zh_pages,
            base_pages=base_pages,
        )
        findings.extend(m_findings)
        metrics["marks_lines"] = zh_m.get("lines", 0)

    return LayoutQcReport(
        tier=_tier_from_findings(findings),
        findings=findings,
        metrics=metrics,
    )
