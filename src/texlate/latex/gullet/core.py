r"""``latex/gullet`` 核心：源栈 + 主循环 + 原语分派。"""

from __future__ import annotations

from pathlib import (
    Path,
)
from typing import (
    TYPE_CHECKING,
)

from texlate.latex.model import (
    ScanWarning,
)
from texlate.latex.mouth import (
    CC_LETTER,
    CC_OTHER,
    CatTable,
    Mouth,
    Tok,
    _text_run_rx,
)
from texlate.latex.tables import (
    BUDGET,
    INPUT_CMDS,
    MAX_GEN,
)

from .entries import (
    ArgMismatch,
    IfCond,
    IfSetter,
    ScopeMacroTable,
)
from .expand import (
    _BLOCKED,
    _MISMATCH,
)
from .names import (
    _EAGER_PRIMS,
    _PRIMS,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        Gullet,
    )


class _Core:
    def __init__(
        self: Gullet,
        text: str = "",
        *,
        root_dir: str = "",
        top_dir: str = "",
        cats: CatTable | None = None,
        macros: ScopeMacroTable | None = None,
    ) -> None:
        r"""初始化展开器；``top_dir`` 作为 ``\input`` 第三级兜底目录。"""
        self.cats = cats if cats is not None else CatTable()
        self.macros = macros if macros is not None else ScopeMacroTable()
        self.inputs: list[Mouth] = []
        self.file_texts: list[str] = []
        self.file_paths: list[str] = []
        self.ifflags: dict[str, bool] = {}
        self._last_read: Tok | None = None
        self.steps = 0
        self.overflow = False
        self.warnings: list[ScanWarning] = []
        self.root_dir = root_dir
        self.top_dir = top_dir or root_dir
        self._seen: set[str] = set()
        self._seen_fid: dict[int, str] = {}
        self._trace: list[Tok] = []
        self.pop_seq = 0
        self.push_seq = 0
        self.unmatched_open: set[tuple[tuple[int, int, int], int]] | None = None
        if text:
            self.push_source(text, "")

    def push_source(self: Gullet, text: str, path: str = "") -> int:
        """压入输入源并返回 ``file_id``。"""
        fid = len(self.file_texts)
        self.file_texts.append(text)
        self.file_paths.append(path)
        self.inputs.append(Mouth(text, fid, self.cats))
        self.push_seq += 1
        if path:
            r = str(Path(path).resolve())
            self._seen.add(r)
            self._seen_fid[fid] = r
        return fid

    def read(self: Gullet) -> Tok | None:
        """拉取原始 token；栈顶耗尽即弹栈。"""
        while self.inputs:
            t = self.inputs[-1].next()
            if t is not None:
                self._last_read = t
                return t
            m = self.inputs.pop()
            self.pop_seq += 1
            r = self._seen_fid.pop(m.file_id, None)
            if r is not None:
                self._seen.discard(r)
        return None

    def unread(self: Gullet, toks: list[Tok] | tuple[Tok, ...]) -> None:
        """将 token 推回输入流前端。"""
        if not toks:
            return
        if not self.inputs:
            self.inputs.append(Mouth.from_tokens(list(toks), self.cats))
            self.push_seq += 1
        else:
            self.inputs[-1].push_tokens(list(toks))

    def skip_past(self: Gullet, fid: int, pos: int) -> bool:  # noqa: C901 -- stack and tokbuf resync rules
        r"""将 ``fid`` 源游标及缓冲对齐到 ``pos``；失败记告警并返 ``False``。"""
        hit = False
        for m in self.inputs:
            if m.file_id == fid:
                hit = True
                continue
            if m.file_id >= 0 or not any(t.pos[0] == fid for t in m.tokbuf):
                continue
            keep2: list[Tok] = []
            for t in m.tokbuf:
                if t.pos[0] != fid or t.pos[1] >= pos:
                    keep2.append(t)
                    continue
                if t.pos[2] > pos:
                    self._warn("verb_resync_failed", None, "buffered token straddles")
                    return False
            m.tokbuf.clear()
            m.tokbuf.extend(keep2)
            hit = True
        target = next((m for m in reversed(self.inputs) if m.file_id == fid), None)
        if target is not None:
            keep: list[Tok] = []
            for t in target.tokbuf:
                if t.pos[0] != fid or t.pos[1] >= pos:
                    keep.append(t)
                    continue
                if t.pos[2] > pos:
                    self._warn("verb_resync_failed", None, "buffered token straddles")
                    return False
            target.resync(pos, keep)
        if not hit:
            self._warn("verb_resync_failed", None, f"fid {fid} not on inputs")
        return hit

    eof_pops = True

    def live_inputs(self: Gullet) -> list[Mouth]:
        """返回 live 输入栈。"""
        return self.inputs

    def scope_push(self: Gullet) -> None:
        """同步推入宏表与 catcode 作用域。"""
        self.macros.push_scope()
        self.cats.push()

    def scope_pop(self: Gullet) -> None:
        """同步弹出宏表与 catcode 作用域。"""
        self.macros.pop_scope()
        self.cats.pop()

    def env_sig(self: Gullet, target: str) -> frozenset:
        """返回 target 环境端点宏签名。"""
        return self.macros.env_sig(target)

    def text_run_end(self: Gullet, t: Tok, files: list[str]) -> int | None:
        """在栈顶 ``Mouth`` 上按猫码正则快进连续文本 run。"""
        del files
        if not self.inputs:
            return None
        fid, _a, b = t.pos
        m = self.inputs[-1]
        if m.file_id != fid or m.tokbuf or m.i != b:
            return None
        mm = _text_run_rx(self.cats).match(m.buf, b)
        if mm is None:
            return None
        m.skip_text(mm.end())
        return mm.end()

    def next_expanded(self: Gullet, *, eager: bool = False) -> Tok | None:  # noqa: C901, PLR0911, PLR0912 -- macro-first expansion dispatch
        r"""拉取下一枚展开后 token；``eager=True`` 仅执行可展开子集且不改 ``ifflags``。"""
        prims = _EAGER_PRIMS if eager else _PRIMS
        while True:
            t = self.read()
            if t is None:
                return None
            if t.kind != "cs":
                return t
            if t.xprotect:
                t.xprotect = False
                return t
            name = t.text
            entry = self.macros.lookup(name)
            if entry is not None:
                r = self.macros.resolve(entry)
                out = self._try_expand_macro(t, r, count_step=True)
                if isinstance(out, list):
                    self.unread(out)
                    continue
                if out is _BLOCKED or out is _MISMATCH:
                    return t
                if isinstance(r, IfCond):
                    if not self._can_expand(t):
                        return t
                    self.steps += 1
                    end = self.process_if(
                        self.ifflags.get(r.flag, False),
                        trig=t,
                        tail_tag=f"fi:{name}",
                    )
                    return self._consumed(
                        f"if:{name}", t, None, end=end if end is not None else t.pos[2]
                    )
                if isinstance(r, IfSetter):
                    if not eager:
                        self.ifflags[r.flag] = r.value
                    return t
                if isinstance(r, Tok):
                    return Tok(r.kind, r.text, t.pos, t.gen, t.origin)
                if isinstance(r, str):
                    t = Tok("cs", r, t.pos, t.gen, t.origin)
                    name = r
                else:
                    return t
            if name in prims or name.startswith("if"):
                if not self._can_expand(t):
                    return t
                self.steps += 1
                self._trace = []
                try:
                    out = self._exec_prim(t)
                except ArgMismatch:
                    self.unread(self._trace)
                    return t
                if out is None:
                    continue
                return out
            return t

    def _budget(self: Gullet) -> int:
        return BUDGET

    def _can_expand(self: Gullet, t: Tok) -> bool:
        if t.gen >= MAX_GEN:
            if not self.overflow:
                self.overflow = True
                self._warn("gen_overflow", t, f"gen>={MAX_GEN} unexpanded")
            return False
        budget = self._budget()
        if self.steps >= budget:
            if not self.overflow:
                self.overflow = True
                self._warn("expansion_overflow", t, f"steps>{budget}")
            return False
        return True

    def __iter__(self: Gullet) -> Gullet:
        """返回展开流迭代器自身。"""
        return self

    def __next__(self: Gullet) -> Tok:
        """返回下一枚展开后 token。"""
        t = self.next_expanded()
        if t is None:
            raise StopIteration
        return t

    def expand_all(self: Gullet) -> list[Tok]:
        """抽干并返回全部展开后 token。"""
        out: list[Tok] = []
        while True:
            t = self.next_expanded()
            if t is None:
                return out
            out.append(t)

    def _warn(
        self: Gullet,
        kind: str,
        t: Tok | None,
        detail: str,
        *,
        path: str | None = None,
    ) -> None:
        if t is not None and t.pos[0] > 0:
            detail = f"f{t.pos[0]} {detail}"
        pos = t.pos[1] if t is not None else 0
        self.warnings.append(ScanWarning(kind, pos, detail, path=path))

    def _consumed(
        self: Gullet,
        tag: str,
        trig: Tok,
        trace: list[Tok] | None,
        head: Tok | None = None,
        end: int = -1,
    ) -> Tok:
        h = head or trig
        if end < 0:
            end = trace[-1].pos[2] if trace else h.pos[2]
            lr = self._last_read
            if (
                lr is not None
                and lr.gen == 0
                and lr.pos[0] == h.pos[0]
                and lr.pos[2] > end
            ):
                end = lr.pos[2]
        return Tok("consumed", tag, (h.pos[0], h.pos[1], end), h.gen, h.origin)

    def _exec_prim(self: Gullet, t: Tok) -> Tok | None:  # noqa: C901, PLR0911, PLR0912 -- expandable primitive table
        name = t.text
        if name in ("def", "edef", "gdef", "xdef"):
            return self._do_def(
                t,
                global_=name in ("gdef", "xdef"),
                eager=name in ("edef", "xdef"),
            )
        if name in ("long", "outer", "global", "protected"):
            return self._do_prefix(t, name)
        if name in (
            "newcommand",
            "renewcommand",
            "providecommand",
            "DeclareRobustCommand",
        ):
            return self._do_newcmd(t, name)
        if name in ("newenvironment", "renewenvironment"):
            return self._do_newenv(t)
        if name == "newtheorem":
            return self._do_newtheorem(t)
        if name == "DeclareMathOperator":
            return self._do_mathop(t)
        if name in (
            "NewDocumentCommand",
            "RenewDocumentCommand",
            "ProvideDocumentCommand",
            "DeclareDocumentCommand",
        ):
            return self._do_xparse(t, name)
        if name == "let":
            return self._do_let(t)
        if name == "newif":
            return self._do_newif(t)
        if name == "makeatletter":
            self.cats.set("@", CC_LETTER)
            return t
        if name == "makeatother":
            self.cats.set("@", CC_OTHER)
            return t
        if name == "catcode":
            return self._do_catcode(t)
        if name in ("begingroup", "bgroup"):
            # scope 唯一属主在此（分段器只报 lbrace/\begin），防双推
            self.scope_push()
            return t
        if name in ("endgroup", "egroup"):
            self.scope_pop()
            return t
        if name == "endinput":
            if self.inputs:
                m = self.inputs.pop()
                self.pop_seq += 1
                r = self._seen_fid.pop(m.file_id, None)
                if r is not None:
                    self._seen.discard(r)
            return self._consumed("endinput", t, None)
        if name in INPUT_CMDS:
            return self._do_input(t, name)
        if name == "expandafter":
            return self._do_expandafter(t)
        if name == "csname":
            return self._do_csname(t)
        if name == "noexpand":
            t2 = self.read()
            if t2 is not None:
                t2.xprotect = True
                self.unread([t2])
            return None
        if name in ("ifundefined", "@ifundefined", "@ifxundefined"):
            return self._do_ifundefined(t)
        if name == "romannumeral":
            return self._do_romannumeral(t)
        if name in ("uppercase", "lowercase"):
            return self._do_case(t, upper=name == "uppercase")
        if name == "par":
            return Tok("eol_par", "par", t.pos, t.gen, t.origin)
        if name.startswith("if"):
            return self._do_if(t)
        return t
