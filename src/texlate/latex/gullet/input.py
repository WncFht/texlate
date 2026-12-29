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
    extract_tag_region,
    read_input_blob,
    resolve_input,
    strip_doc_shell,
)
from texlate.latex.tables import (
    FILENAME_CHARS,
    MAX_INPUTS,
    strip_fname_quotes,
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
        tag: str | None = None
        fname: str | None = None
        if name in ("input", "include", "@input"):
            if name in ("input", "@input"):
                grp = self._read_grouping(trace, "{", "}")
                if grp is not None:
                    fname = _surface(grp).strip()
                else:
                    fname = self._read_bare_filename(trace)
            else:
                grp = self._req_grouping(trace, "{", "}")
                fname = _surface(grp).strip()
        elif name in ("subfile", "includestandalone"):
            grp = self._req_grouping(trace, "{", "}")
            fname, shell = _surface(grp).strip(), True
        elif name in ("import", "subimport"):
            g1 = self._req_grouping(trace, "{", "}")
            g2 = self._req_grouping(trace, "{", "}")
            sub = _surface(g1).strip()
            fn = _surface(g2).strip()
            # 用 PurePosixPath 防 Windows 反斜杠误撞下方动态 cs 过滤
            fname = str(PurePosixPath(sub) / fn) if sub else fn
        elif name == "InputIfFileExists":
            grp = self._req_grouping(trace, "{", "}")
            fname = _surface(grp).strip()
        elif name == "CatchFileBetweenTags":
            t = self._rt_skip(trace)
            if t is not None and t.kind != "cs":
                self._pushback(trace, t)
            g1 = self._req_grouping(trace, "{", "}")
            g2 = self._req_grouping(trace, "{", "}")
            fname, tag = _surface(g1).strip(), _surface(g2).strip()
        if fname is not None:
            fname = strip_fname_quotes(fname)
        if not fname or "\\" in fname:
            raise ArgMismatch
        file_dir = self._file_dir_of(trig)
        hit = self._resolve_input(fname, file_dir, self.root_dir, top_dir=self.top_dir)
        if hit is None or str(Path(hit).resolve()) in self._seen:
            if hit is None:
                self._warn("missing_input", trig, f"{name}:{fname}", path=fname)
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
        if tag is not None:
            region = extract_tag_region(sub, tag)
            if region is None:
                self._warn("missing_input", trig, f"tag:{tag}@{fname}", path=fname)
                raise ArgMismatch
            sub = region
        self.push_source(sub, hit)
        tag_text = f"input_tag:{hit}:{tag}" if tag is not None else f"input:{hit}"
        return self._consumed(tag_text, trig, trace)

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
