r"""唯一参数规格 IR 与 xparse / TeX 参数文本编译器。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, NoReturn

from texlate.latex.chars import match_brace, ws_skip
from texlate.latex.mouth import CatTable, Mouth, Tok

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

__all__ = [
    "EMPTY_SPEC",
    "ArgParam",
    "ArgRole",
    "ArgSpecIR",
    "ParamKind",
    "SlotIdentKind",
    "compile_tex_params",
    "compile_xparse",
    "split_embel_defaults",
]


class ParamKind(StrEnum):
    r"""参数语法形态（统一覆盖 xparse 签名与 TeX ``\def`` 参数文本）。"""

    MAND = "m"
    OPT = "o"
    STAR = "s"
    TEST = "t"
    DELIM_OPT = "d"
    DELIM_REQ = "r"
    VERB = "v"
    NAME = "n"
    EMBEL = "e"
    UNTIL = "u"
    OPT_GROUP = "g"
    UNTIL_GROUP = "l"
    BODY = "b"
    LITERAL = "L"


class ArgRole(StrEnum):
    """参数语义角色。"""

    SKIP = "skip"
    KEY = "key"
    COLSPEC = "colspec"
    TEXT = "text"
    OPT_TEXT = "opt-text"
    VERBATIM = "verbatim"


class SlotIdentKind(StrEnum):
    """机位实参标识符白名单分级（供 ``slotrev`` 复原谓词复用）。"""

    STRICT = "strict"
    LOOSE = "loose"
    SPEC = "spec"
    KVNL = "kvnl"


@dataclass(frozen=True, slots=True)
class ArgParam:
    """单个参数槽的不可变语法规格与语义标注。"""

    kind: ParamKind
    role: ArgRole = ArgRole.SKIP
    ident_kind: SlotIdentKind | None = None
    open_ch: str = ""
    close_ch: str = ""
    test_ch: str = ""
    embel_chars: str = ""
    delim_toks: tuple[Tok, ...] = ()
    default_toks: tuple[Tok, ...] | None = None
    default: str | None = None
    embel_defaults: tuple[tuple[Tok, ...], ...] = ()
    brace_after: bool = False

    @property
    def delim(self) -> str:
        """统一导出定界/测试/装饰字符视图。"""
        if self.open_ch or self.close_ch:
            return self.open_ch + self.close_ch
        if self.test_ch:
            return self.test_ch
        return self.embel_chars


@dataclass(frozen=True, slots=True)
class ArgSpecIR:
    """命令或环境的完整不可变参数签名。"""

    params: tuple[ArgParam, ...] = ()

    def __len__(self) -> int:  # noqa: D105
        return len(self.params)

    def __iter__(self) -> Iterator[ArgParam]:  # noqa: D105
        return iter(self.params)

    def __getitem__(self, idx: int) -> ArgParam:  # noqa: D105
        return self.params[idx]

    def __bool__(self) -> bool:  # noqa: D105
        return bool(self.params)

    @property
    def slot_indices(self) -> tuple[int, ...]:
        """携带显式机位白名单级 ``ident_kind`` 的槽位下标。"""
        return tuple(i for i, p in enumerate(self.params) if p.ident_kind is not None)

    def with_roles(
        self,
        roles: Sequence[ArgRole | str],
        ident_kinds: Mapping[int, SlotIdentKind] | None = None,
    ) -> ArgSpecIR:
        """返回附加了语义角色与机位白名单级的新 ``ArgSpecIR``。"""
        ik = ident_kinds or {}
        return ArgSpecIR(
            tuple(
                replace(
                    p,
                    role=ArgRole(roles[i]) if i < len(roles) else p.role,
                    ident_kind=ik.get(i, p.ident_kind),
                )
                for i, p in enumerate(self.params)
            )
        )


EMPTY_SPEC = ArgSpecIR()
_WS = " \t\r\n"


def _fail(kind: str, detail: str) -> NoReturn:
    msg = f"{kind} in {detail!r}"
    raise ValueError(msg)


def _read_braced_group(spec: str, i: int) -> tuple[str | None, int]:
    pos = ws_skip(spec, i)
    end = match_brace(spec, pos, verbatim=True)
    if end is None:
        return None, i
    return spec[pos + 1 : end - 1], end


def _read_default_arg(spec: str, i: int) -> tuple[str | None, int]:
    r"""读取 ``O``/``D``/``R``/``G`` 默认值：花括组或单 token（如 ``O0``/``O\relax``）。"""
    pos = ws_skip(spec, i)
    if pos >= len(spec):
        return None, i
    if spec[pos] == "{":
        end = match_brace(spec, pos, verbatim=True)
        return (None, i) if end is None else (spec[pos + 1 : end - 1], end)
    if spec[pos] == "\\":
        j = pos + 1
        if j < len(spec) and (spec[j].isalpha() or spec[j] == "@"):
            while j < len(spec) and (spec[j].isalpha() or spec[j] == "@"):
                j += 1
        elif j < len(spec):
            j += 1
        return spec[pos:j], j
    return spec[pos], pos + 1


def _read_delim_pair(spec: str, i: int) -> tuple[str, str, int]:
    p1 = ws_skip(spec, i)
    if p1 >= len(spec):
        return "", "", i
    p2 = ws_skip(spec, p1 + 1)
    if p2 >= len(spec):
        return "", "", i
    return spec[p1], spec[p2], p2 + 1


def _lex_opt(
    text: str | None, *, cats: CatTable | None, enabled: bool
) -> tuple[Tok, ...] | None:
    if not enabled or text is None:
        return None
    return tuple(Mouth(text, -1, cats))


def _scan_embel_defaults(  # noqa: C901 -- 词法嵌套花括读取
    raw: str, *, cats: CatTable | None = None, strict: bool = False
) -> tuple[tuple[str, tuple[Tok, ...]], ...]:
    r"""按 ``Mouth`` 词法拆分 ``E`` 默认组（支持 ``{...}`` 与 ``\alpha`` 等单 token）。"""
    mouth = Mouth(raw, -1, cats)
    out: list[tuple[str, tuple[Tok, ...]]] = []
    while True:
        t = mouth.next()
        while t is not None and t.kind in ("space", "eol_par"):
            t = mouth.next()
        if t is None:
            break
        if t.kind == "lbrace":
            depth, inner = 1, []
            start = t.pos[2]
            close_start: int | None = None
            while depth > 0:
                x = mouth.next()
                if x is None:
                    if strict:
                        _fail("unclosed group in E defaults", raw)
                    break
                if x.kind == "lbrace":
                    depth += 1
                elif x.kind == "rbrace":
                    depth -= 1
                    if depth == 0:
                        close_start = x.pos[1]
                        break
                inner.append(x)
            end = close_start if close_start is not None else len(raw)
            out.append((raw[start:end], tuple(inner)))
        else:
            out.append((raw[t.pos[1] : t.pos[2]], (t,)))
    return tuple(out)


def split_embel_defaults(
    raw: str, *, cats: CatTable | None = None, strict: bool = False
) -> tuple[str, ...]:
    r"""将 ``E{^_}{{a}{b}}`` 尾组按词法拆为默认文本元组。"""
    return tuple(s for s, _ in _scan_embel_defaults(raw, cats=cats, strict=strict))


def _compile_embel(  # noqa: PLR0913 -- xparse e/E 子解析
    ch: str,
    spec_str: str,
    i: int,
    *,
    cats: CatTable | None,
    lex_defaults: bool,
    strict: bool,
) -> tuple[ArgParam, int]:
    raw_chars, i = _read_braced_group(spec_str, i)
    if strict and raw_chars is None:
        _fail(f"missing chars group for {ch}", spec_str)
    chars = "".join(c for c in (raw_chars or "") if c not in _WS)
    if strict and (not chars or len(set(chars)) != len(chars)):
        _fail(f"invalid chars group for {ch}", spec_str)
    dft: str | None = None
    edfts: tuple[tuple[Tok, ...], ...] = ()
    if ch == "E":
        dft, i = _read_braced_group(spec_str, i)
        if strict and dft is None:
            _fail("missing defaults group for E", spec_str)
        if dft is not None and (lex_defaults or strict):
            parsed = _scan_embel_defaults(dft, cats=cats, strict=strict)
            if lex_defaults:
                edfts = tuple(toks for _, toks in parsed)
    return ArgParam(
        ParamKind.EMBEL, embel_chars=chars, default=dft, embel_defaults=edfts
    ), i


def compile_xparse(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- xparse 修饰符平铺编译
    spec_str: str,
    *,
    roles: Sequence[ArgRole | str] = (),
    ident_kinds: Mapping[int, SlotIdentKind] | None = None,
    cats: CatTable | None = None,
    lex_defaults: bool = False,
    strict: bool = False,
) -> ArgSpecIR:
    r"""将 xparse 参数签名串编译为唯一 ``ArgSpecIR``（``strict=True`` 拒绝非法修饰符）。"""
    params: list[ArgParam] = []
    i, n = 0, len(spec_str)
    while i < n:
        ch = spec_str[i]
        i += 1
        if ch in _WS or ch in "+!":
            continue
        if ch == ">":
            _, i = _read_braced_group(spec_str, i)
            continue
        if ch == "m":
            params.append(ArgParam(ParamKind.MAND))
        elif ch in "oO":
            dft, i = _read_default_arg(spec_str, i) if ch == "O" else (None, i)
            if strict and ch == "O" and dft is None:
                _fail("missing default group for O", spec_str)
            params.append(
                ArgParam(
                    ParamKind.OPT,
                    open_ch="[",
                    close_ch="]",
                    default=dft,
                    default_toks=_lex_opt(dft, cats=cats, enabled=lex_defaults),
                )
            )
        elif ch == "s":
            params.append(ArgParam(ParamKind.STAR, test_ch="*"))
        elif ch == "t":
            pos = ws_skip(spec_str, i)
            if pos >= n:
                if strict:
                    _fail("missing test char for t", spec_str)
                tch = ""
            else:
                tch, i = spec_str[pos], pos + 1
            params.append(ArgParam(ParamKind.TEST, test_ch=tch))
        elif ch in "dDrR":
            op, cl, i = _read_delim_pair(spec_str, i)
            if strict and (not op or op == "\\" or cl == "\\"):
                _fail(f"missing or invalid delimiters for {ch}", spec_str)
            dft = None
            if ch in "DR":
                dft, i = _read_default_arg(spec_str, i)
                if strict and dft is None:
                    _fail(f"missing default group for {ch}", spec_str)
            kind = ParamKind.DELIM_OPT if ch in "dD" else ParamKind.DELIM_REQ
            params.append(
                ArgParam(
                    kind,
                    open_ch=op,
                    close_ch=cl,
                    default=dft,
                    default_toks=_lex_opt(dft, cats=cats, enabled=lex_defaults),
                )
            )
        elif ch == "v":
            params.append(ArgParam(ParamKind.VERB))
        elif ch == "n":
            params.append(ArgParam(ParamKind.NAME))
        elif ch in "eE":
            p, i = _compile_embel(
                ch, spec_str, i, cats=cats, lex_defaults=lex_defaults, strict=strict
            )
            params.append(p)
        elif ch == "u":
            utoks, i = _read_braced_group(spec_str, i)
            if strict and utoks is None:
                _fail("missing delimiter group for u", spec_str)
            delim_toks = tuple(Mouth(utoks, -1, cats)) if utoks is not None else ()
            if strict and not delim_toks:
                _fail("empty delimiter group for u", spec_str)
            params.append(ArgParam(ParamKind.UNTIL, delim_toks=delim_toks))
        elif ch in "gG":
            dft, i = _read_default_arg(spec_str, i) if ch == "G" else (None, i)
            if strict and ch == "G" and dft is None:
                _fail("missing default group for G", spec_str)
            params.append(
                ArgParam(
                    ParamKind.OPT_GROUP,
                    open_ch="{",
                    close_ch="}",
                    default=dft,
                    default_toks=_lex_opt(dft, cats=cats, enabled=lex_defaults),
                )
            )
        elif ch == "l":
            params.append(ArgParam(ParamKind.UNTIL_GROUP))
        elif ch == "b":
            params.append(ArgParam(ParamKind.BODY))
        elif strict:
            _fail(f"unsupported xparse spec {ch!r}", spec_str)
    spec = ArgSpecIR(tuple(params))
    return spec.with_roles(roles, ident_kinds) if (roles or ident_kinds) else spec


def _mark_brace_after(
    items: list[tuple[ParamKind, list[Tok], bool]], pending_idx: int | None
) -> None:
    if pending_idx is None:
        if items:
            pk, dtoks, _ = items[-1]
            items[-1] = (pk, dtoks, True)
        else:
            items.append((ParamKind.LITERAL, [], True))
        return
    pk, dtoks, _ = items[pending_idx]
    if pk is ParamKind.UNTIL and dtoks:
        items[pending_idx] = (pk, dtoks, True)
    else:
        items[pending_idx] = (ParamKind.UNTIL_GROUP, [], False)


def compile_tex_params(  # TeX 参数文本状态机
    ptext: Sequence[Tok], *, has_brace: bool = True
) -> ArgSpecIR | None:
    r"""将 TeX ``\def`` 参数文本编译为唯一 ``ArgSpecIR``（强制 ``#1..#9`` 顺序）。"""
    items: list[tuple[ParamKind, list[Tok], bool]] = []
    pending_idx: int | None = None
    expected = 1
    i, n = 0, len(ptext)
    while i < n:
        a = ptext[i]
        if a.kind != "param":
            if pending_idx is not None:
                _, dtoks, ba = items[pending_idx]
                dtoks.append(a)
                items[pending_idx] = (ParamKind.UNTIL, dtoks, ba)
            else:
                items.append((ParamKind.LITERAL, [a], False))
            i += 1
            continue
        nxt = ptext[i + 1] if i + 1 < n else None
        if nxt is None:
            if not has_brace:
                return None
            _mark_brace_after(items, pending_idx)
            break
        if nxt.kind == "lbrace":
            if i + 2 != n:
                return None
            _mark_brace_after(items, pending_idx)
            break
        if nxt.kind != "cs" and nxt.text == str(expected) and expected <= 9:  # noqa: PLR2004
            pending_idx = len(items)
            items.append((ParamKind.MAND, [], False))
            expected += 1
            i += 2
            continue
        return None
    return ArgSpecIR(
        tuple(
            ArgParam(kind=pk, delim_toks=tuple(dtoks), brace_after=ba)
            for pk, dtoks, ba in items
        )
    )
