r"""``latex/gullet`` ``\input`` 族解析与压栈。"""

from __future__ import annotations

from pathlib import (
    Path,
    PurePosixPath,
)
from typing import (
    TYPE_CHECKING,
)

from texlate.core.encoding import decode_tex
from texlate.latex.inputs import (
    read_input_blob,
    resolve_input,
    strip_doc_shell,
)
from texlate.latex.tables import (
    FILENAME_CHARS,
    MAX_INPUTS,
    strip_fname_quotes,
)

from .cond import (
    _branch_markers,
)
from .entries import (
    ArgMismatch,
)
from .tokutil import (
    _surface,
)

if TYPE_CHECKING:
    from texlate.latex.gullet import (
        Gullet,
    )
    from texlate.latex.mouth import (
        Tok,
    )


class _Input:
    def input_expand(self: Gullet, trig: Tok) -> tuple[bool, Tok | None]:
        try:
            return True, self._do_input(trig, trig.text)
        except ArgMismatch:
            self.unread(self._trace)
            return True, None

    def _do_input(self: Gullet, trig: Tok, name: str) -> Tok | None:  # noqa: C901, PLR0912, PLR0915 -- \input family syntax variants
        trace = self._trace = []
        shell = False
        fname: str | None = None
        then_grp: list[Tok] | None = None
        else_grp: list[Tok] | None = None
        if name in ("input", "@input"):
            grp = self._read_grouping(trace, "{", "}")
            fname = (
                _surface(grp).strip()
                if grp is not None
                else self._read_bare_filename(trace)
            )
        elif name == "include":
            fname = _surface(self._req_grouping(trace, "{", "}")).strip()
        elif name == "subfile":
            fname = _surface(self._req_grouping(trace, "{", "}")).strip()
            shell = True
        elif name == "includestandalone":
            self._read_star(trace, "*")
            self._read_grouping(trace, "[", "]")
            fname = _surface(self._req_grouping(trace, "{", "}")).strip()
            shell = True
        elif name in ("import", "subimport"):
            self._read_star(trace, "*")
            sub = _surface(self._req_grouping(trace, "{", "}")).strip()
            fn = _surface(self._req_grouping(trace, "{", "}")).strip()
            # 用 PurePosixPath 防 Windows 反斜杠误撞下方动态 cs 过滤
            fname = str(PurePosixPath(sub) / fn) if sub else fn
        elif name == "InputIfFileExists":
            fname = _surface(self._req_grouping(trace, "{", "}")).strip()
            then_grp = self._read_grouping(trace, "{", "}")
            else_grp = self._read_grouping(trace, "{", "}")
        if fname is not None:
            fname = strip_fname_quotes(fname)
        if not fname or "\\" in fname:
            raise ArgMismatch
        file_dir = self._file_dir_of(trig)
        hit = self._resolve_input(fname, file_dir, self.root_dir, top_dir=self.top_dir)
        if hit is None:
            self._warn("missing_input", trig, f"{name}:{fname}", path=fname)
            if name == "InputIfFileExists" and else_grp is not None:
                lead_end, tail = _branch_markers(
                    else_grp, trace[-1], trig, f"iife-end:{name}"
                )
                self.unread([*else_grp, *([tail] if tail is not None else [])])
                return self._consumed(
                    f"input_miss:{fname}",
                    trig,
                    trace,
                    end=lead_end if lead_end is not None else -1,
                )
            raise ArgMismatch
        if str(Path(hit).resolve()) in self._seen:
            raise ArgMismatch
        if len(self.inputs) > MAX_INPUTS:
            self._warn("missing_input", trig, f"depth>{MAX_INPUTS}:{fname}", path=fname)
            raise ArgMismatch
        try:
            sub = decode_tex(read_input_blob(hit))
        except OSError:
            self._warn("missing_input", trig, f"{name}:{fname}", path=fname)
            raise ArgMismatch from None
        if shell:
            sub = strip_doc_shell(sub)
        if name == "InputIfFileExists" and then_grp is not None:
            lead_end, tail = _branch_markers(
                then_grp, trace[-1], trig, f"iife-end:{name}"
            )
            if tail is not None:
                self.unread([tail])
            self.push_source(sub, hit)
            if then_grp:
                self.unread(then_grp)
            return self._consumed(
                f"input:{hit}",
                trig,
                trace,
                end=lead_end if lead_end is not None else -1,
            )
        self.push_source(sub, hit)
        return self._consumed(f"input:{hit}", trig, trace)

    def _read_bare_filename(self: Gullet, trace: list[Tok]) -> str | None:
        t = self._rt(trace)
        if t is not None and t.kind in ("letter", "other") and t.text == '"':
            chars: list[str] = []
            while True:
                t = self._rt(trace)
                if t is None or (t.kind in ("letter", "other") and t.text == '"'):
                    break
                chars.append(t.text)
            return "".join(chars) or None
        if t is not None:
            self._pushback(trace, t)
        return (
            self._read_run(
                lambda x: x.kind in ("letter", "other") and x.text in FILENAME_CHARS,
                trace,
            )
            or None
        )

    def _file_dir_of(self: Gullet, t: Tok) -> str:
        fid = t.pos[0]
        if 0 <= fid < len(self.file_paths) and self.file_paths[fid]:
            return str(Path(self.file_paths[fid]).parent)
        return self.root_dir

    @staticmethod
    def _resolve_input(
        fname: str, file_dir: str, root_dir: str, *, top_dir: str = ""
    ) -> str | None:
        return resolve_input(fname, file_dir, root_dir, top_dir=top_dir)
