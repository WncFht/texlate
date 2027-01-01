r"""强类型修复循环数据结构（``compile/fix/types.py``）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from texlate.compile.project.graph import ProjectGraph
from texlate.compile.project.preamble import PreamblePatcher
from texlate.compile.project.prepare import iter_project_files

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from texlate.compile.engine.base import CompRes, Engine, EngineFamily
    from texlate.compile.log.texlog import ParsedLog

__all__ = [
    "FixActionResult",
    "FixContext",
    "FixOutcome",
    "FixRule",
    "LlmHook",
]


@dataclass(frozen=True, slots=True)
class FixActionResult:
    """单条规则执行结果。"""

    applied: bool
    detail: str = ""
    fallback_engine: str | None = None
    reject: str | None = None
    needs_pass: bool = False


class LlmHook(Protocol):
    """可选 LLM 修复回调协议（确定性规则穷尽后至多触发一次）。"""

    def __call__(self, ctx: FixContext, pl: ParsedLog) -> FixActionResult:
        """基于扁平上下文与单遍日志尝试一次最小修复。"""
        ...


@dataclass(slots=True)
class FixContext:
    """扁平强类型修复上下文。"""

    wdir: Path
    main_rel: str
    engine_name: str
    engine_family: EngineFamily
    src_dir: Path | None = None
    baseline_missing_chars: int = 0
    err_cat: str | None = None
    err_pay: str | None = None
    err_head: str = ""
    err_ctx: str = ""
    last_log: ParsedLog | None = None
    applied: set[str] = field(default_factory=set)
    actions: list[dict[str, Any]] = field(default_factory=list)
    declined: list[str] = field(default_factory=list)
    installed: list[str] = field(default_factory=list)
    engine_flags: list[str] = field(default_factory=list)
    modified_files: set[Path] = field(default_factory=set)
    advisories: list[str] = field(default_factory=list)
    needs_pass: bool = False
    llm_hook: LlmHook | None = None
    last_res: CompRes | None = field(default=None, repr=False)
    graph: ProjectGraph = field(init=False, repr=False)
    patcher: PreamblePatcher = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """初始化单实例工程依赖图与导言注入器。"""
        self.graph = ProjectGraph(self.wdir, self.wdir / self.main_rel)
        self.patcher = PreamblePatcher(self.graph, writer=self.write)

    def main_path(self) -> Path:
        """返回主 ``.tex`` 文件的绝对路径。"""
        return self.wdir / self.main_rel

    def read(self, p: Path) -> str | None:
        """带缓存安全读取文本文件（复用 ``ProjectGraph`` 缓存）。"""
        return self.graph.read(p)

    def write(self, p: Path, text: str) -> None:
        """UTF-8 写入文本文件，同步 ``ProjectGraph`` 缓存并失效旧 ``TexMask``。"""
        p.write_text(text, encoding="utf-8", newline="")
        self.graph.put_text(p, text)
        self.modified_files.add(p)

    def invalidate(self, p: Path | None = None) -> None:
        """失效单个或全部文本与 ``TexMask`` 缓存条目。"""
        self.graph.invalidate(p)

    def tex_files(
        self, exts: tuple[str, ...] = (".tex", ".ltx", ".sty", ".cls")
    ) -> list[Path]:
        """枚举工作目录内指定扩展名的工程源文件（排序稳定）。"""
        return sorted(iter_project_files(self.wdir, set(exts)))


@dataclass(frozen=True, slots=True)
class FixRule:
    """强类型修复规则声明（``gate`` / ``precheck`` / ``loop``）。"""

    id: str
    phase: Literal["gate", "precheck", "loop"]
    order: float
    categories: frozenset[str]
    fn: Callable[[FixContext, Engine, str | None], FixActionResult]
    requires_payload: bool = False
    engines: frozenset[str] = frozenset()


@dataclass(slots=True)
class FixOutcome:
    """修复循环结构化输出。"""

    verdict: str
    res: CompRes | None = None
    main: str | None = None
    engine: str = ""
    fallback_engine: str | None = None
    rounds: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    installed: list[str] = field(default_factory=list)
    engine_flags: list[str] = field(default_factory=list)
    overlay_files: list[str] = field(default_factory=list)
    rules_declined: list[str] = field(default_factory=list)
    gate_fired: list[str] = field(default_factory=list)
    advisories: list[str] = field(default_factory=list)
    started_fail: bool = False
    floor_restored: bool = False
    project: str = ""
    log_excerpt: str = ""

    def to_cell_dict(self) -> dict[str, Any]:
        """转换为 ``CaseSink`` 与历史调用方兼容的扁平字典。"""
        has_pdf = bool(self.res and self.res.has_pdf)
        n_err = (
            self.res.parsed_log.n_errors
            if self.res is not None and self.res.parsed_log is not None
            else None
        )
        return {
            "project": self.project,
            "main": self.main,
            "engine": self.engine,
            "verdict": self.verdict,
            "fallback_engine": self.fallback_engine,
            "final_pdf": has_pdf,
            "final_errors": n_err,
            "started_fail": self.started_fail,
            "rounds": self.rounds,
            "actions": self.actions,
            "rules_fired": [str(a.get("rule", "")) for a in self.actions],
            "installed": self.installed,
            "engine_flags": self.engine_flags,
            "overlay_files": self.overlay_files,
            "rules_declined": self.rules_declined,
            "gate_fired": self.gate_fired,
            "advisories": self.advisories,
            "floor_restored": self.floor_restored,
            "log_excerpt": self.log_excerpt,
        }
