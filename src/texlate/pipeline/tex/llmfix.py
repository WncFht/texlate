r"""L2 编译修复循环的 LLM 回退补丁钩子（``pipeline/llmfix.py``）。

在规则修复耗尽后，提取报错上下文请求 LLM 产出最小精确替换补丁，经路径与安全
校验后应用到构建目录；由 ``pipeline.logfix`` 统一对外导出。
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.fix.types import FixActionResult
from texlate.core.fs import safe_resolve
from texlate.core.text import JSON_FENCE_RX
from texlate.llm.gateway.client import usage_stage
from texlate.llm.translator import call_translator

if TYPE_CHECKING:
    from texlate.compile.fix.types import FixContext, LlmHook
    from texlate.compile.log.texlog import ParsedLog
    from texlate.llm.translator import Translator

DEFAULT_TIMEOUT_S: Final = 60.0
DEFAULT_MAX_TOKENS: Final = 8192
DEFAULT_MAX_PATCHES: Final = 8
_LOG_BUDGET: Final = 4096
_FRAG_BUDGET: Final = 4096
_FRAG_CTX_LINES: Final = 25
_FRAG_HEAD_LINES: Final = 80
_HISTORY_MAX: Final = 12
_ABANDON_GRACE_S: Final = 10.0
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
    """通过格式校验的 LLM 源码补丁候选。"""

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
    """面向 ``compile.fix.fixloop`` 的统一 LLM 回退补丁执行器（``LlmHook`` 实现）。

    直接复用任务级 ``Translator``，在同步 ``to_thread`` 修复线程内通过
    ``asyncio.run_coroutine_threadsafe`` 桥接回主事件循环，零私有 ``ChatClient``、
    零守护线程、零全局信号量，并统一打标 ``usage_stage("llmfix")``。
    """

    def __init__(  # noqa: PLR0913 -- 显式配置钩子参数面
        self,
        *,
        translator: Translator,
        loop: asyncio.AbstractEventLoop | None = None,
        model: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        temperature: float = 0.2,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_patches: int = DEFAULT_MAX_PATCHES,
    ) -> None:
        """绑定任务级 ``translator`` 与主事件循环 ``loop``，配置采样与补丁上限。"""
        self.translator = translator
        self.loop = loop
        self.model = model or str(getattr(translator, "model", "") or "")
        self.timeout_s = timeout_s
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_patches = max_patches

    async def _ask(self, system: str, user: str) -> str:
        with usage_stage("llmfix"):
            return await call_translator(
                self.translator,
                system=system,
                user=user,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                response_format={"type": "json_object"},
            )

    def _run_ask(self, system: str, user: str) -> str:
        """将异步补丁请求桥接到运行中事件循环（仅未绑定 loop 时退回 ``asyncio.run``）。"""
        wait_s = self.timeout_s + _ABANDON_GRACE_S
        if self.loop is not None:
            if not self.loop.is_running():
                msg = "LlmFixer bound event loop is not running"
                raise RuntimeError(msg)
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is self.loop:
                msg = "LlmFixer called synchronously on its bound event loop thread"
                raise RuntimeError(msg)
            fut = asyncio.run_coroutine_threadsafe(
                asyncio.wait_for(self._ask(system, user), timeout=self.timeout_s),
                self.loop,
            )
            try:
                return str(fut.result(timeout=wait_s) or "")
            except TimeoutError:
                fut.cancel()
                msg = f"llm call exceeded {wait_s:.0f}s (cancelled)"
                raise TimeoutError(msg) from None
        return str(
            asyncio.run(
                asyncio.wait_for(self._ask(system, user), timeout=self.timeout_s)
            )
            or ""
        )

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
        """为单轮修复循环请求并应用经校验的 LLM 源码补丁。"""
        first = pl.first_error.head if pl.first_error else ""
        ectx = pl.first_error.ctx_text if pl.first_error else ""
        if not (first or ectx or pl.tail):
            return FixActionResult(applied=False, detail="llm_hook: no error context")
        system, user = self._prompt(ctx, pl)
        try:
            raw = self._run_ask(system, user)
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
    """构造与 ``compile.fix.fixloop`` 兼容的 ``LlmFixer`` 钩子。"""
    return LlmFixer(**kwargs)


__all__ = [
    "DEFAULT_MAX_PATCHES",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_TIMEOUT_S",
    "LlmFixer",
    "Patch",
    "make_llm_hook",
]
