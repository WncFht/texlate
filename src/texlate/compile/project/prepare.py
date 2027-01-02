r"""引擎无关公共源码预处理（转码、卫生修正、随源 bbl 与 LaTeX 2.09 升级）。"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.contracts import TEX_SOURCE_SUFFIXES, visible_tex
from texlate.compile.project.latex209 import upgrade_209
from texlate.compile.project.transcode import (
    AUX_BIB_SUFFIXES,
    BINARY_SUFFIXES,
    INTERMEDIATE_SUFFIXES,
    PS_GRAPHIC_SUFFIXES,
    _record_verdict,
    hidden_path,
    iter_project_files,
    read_tex_bytes,
    read_tex_safe,
    transcode_tree,
)
from texlate.core.encoding import decode_tex, decode_tex_with
from texlate.core.fs import is_tar_disguised, safe_is_file, safe_resolve
from texlate.core.texscan import CMD_BOUNDARY, TexMask, iter_input_args
from texlate.core.text import apply_edits

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

__all__ = [
    "AUX_BIB_SUFFIXES",
    "BINARY_SUFFIXES",
    "DRIVER_OPT_TOKENS",
    "INTERMEDIATE_SUFFIXES",
    "JUNK_FILE_MARKERS",
    "JUNK_FILE_STUBS",
    "PS_GRAPHIC_SUFFIXES",
    "PrepareStats",
    "hidden_path",
    "iter_project_files",
    "neutralize_junk_files",
    "normalize_comment_terminators",
    "normalize_float_positions",
    "normalize_manual_hyphens",
    "prepare_common",
    "read_tex_bytes",
    "read_tex_safe",
    "rebase_project_paths",
    "rewrite_driver_options",
    "sanitize_tex_hygiene",
    "strip_dvi_driver_options",
    "strip_lead_junk",
    "transcode_tree",
    "unify_inputenc_utf8",
    "upgrade_latex209_tree",
    "use_bundled_bibliography",
]

JUNK_FILE_STUBS: Final[dict[str, str]] = {
    "aipcheck.tex": (
        "% AIP \\input{aipcheck} 版本自检件 —— 纯 \\typeout, 无排版语义\n\\endinput\n"
    ),
}
JUNK_FILE_MARKERS: Final[dict[str, tuple[bytes, ...]]] = {
    "aipcheck.tex": (
        b"$Id: aipcheck.tex",
        b"Testing for potential problems with this class",
        b"\\typein",
    ),
}

_LEAD_JUNK_WINDOW: Final = 4096
_LEAD_ANCHOR_RX: Final = re.compile(rb"(?m)^(?:\\documentstyle|\\documentclass|%&)")

_MANUAL_HYPHEN_RX: Final = re.compile(
    r"(?<![a-zA-Z\\])(?<!\\-)[a-zA-Z]+(?:\\-[a-zA-Z]+)+"
)
_TABBING_ENV_RX: Final = re.compile(
    r"\\begin\s*\{tabbing\}.*?\\end\s*\{tabbing\}", re.DOTALL
)

_LEGACY_INPUTENC_RX: Final = re.compile(
    r"\\(?P<cmd>usepackage|RequirePackage)\s*\[\s*(?P<opt>[^\]\n]+?)\s*\]\s*\{inputenc\}"
)
_NON_UTF8_INPUTENC_OPTS: Final[frozenset[str]] = frozenset(
    {
        "latin1",
        "latin2",
        "latin3",
        "latin4",
        "latin5",
        "latin9",
        "latin10",
        "cp1250",
        "cp1251",
        "cp1252",
        "cp1257",
        "cp850",
        "cp852",
        "cp437",
        "cp866",
        "koi8-r",
        "koi8-u",
        "ansinew",
        "applemac",
        "macce",
        "decmulti",
        "next",
        "iso-8859-1",
        "iso-8859-2",
        "iso-8859-5",
        "iso-8859-9",
        "iso-8859-15",
    }
)

_DVI_DRIVER_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "dvips",
        "dvipsone",
        "dviwindo",
        "oztex",
        "textures",
        "pctexps",
        "pctexwin",
        "pctexhp",
        "pctex32",
        "truetex",
        "tcidvi",
        "emtex",
        "dviwin",
        "dvi2ps",
        "ps2pdf",
        "psprint",
        "pubps",
        "dvitops",
        "ln",
        "xdvi",
    }
)
DRIVER_OPT_TOKENS: Final[frozenset[str]] = frozenset(
    {"dvips", "dvipdfm", "dvipdfmx", "pdftex", "xetex", "luatex", "vtex", "dvisvgm"}
)
_DRIVER_PACKAGES: Final[frozenset[str]] = frozenset(
    {"hyperref", "graphicx", "graphics", "color", "xcolor"}
)
_DRIVER_SCOPE_RX: Final = re.compile(
    r"(?P<head>\\(?:usepackage|RequirePackage|documentclass|LoadClass))\s*"
    r"(?P<bracket>\[(?P<opt>[^]]+)\])"
    r"(?P<tail>\s*\{(?P<names>[^}]*)\})?"
    r"|(?P<phead>\\PassOptionsTo(?:Package|Class))\s*"
    r"(?P<brace>\{(?P<popt>[^}]+)\})"
)

_AUTOBIB_DISARM: Final = (
    r"\ifcsname auto\string@bib\endcsname"
    r"\expandafter\let\csname auto\string@bib\expandafter\endcsname"
    r"\csname \string@empty\endcsname\fi"
)


@dataclass(slots=True)
class PrepareStats:
    """``prepare_common()`` 结构化统计结果。"""

    files: int = 0
    rewritten: int = 0
    encodings: dict[str, dict[str, str | None]] = field(default_factory=dict)
    junk_stubbed: list[str] = field(default_factory=list)
    lead_junk_stripped: list[str] = field(default_factory=list)
    rebased_paths: list[str] = field(default_factory=list)
    upgraded_209: dict[str, Any] = field(default_factory=dict)
    dos_eps_skipped: list[str] = field(default_factory=list)
    transcoded_aux: list[str] = field(default_factory=list)
    transcoded_data: list[str] = field(default_factory=list)
    sanitized_ps_comments: list[str] = field(default_factory=list)
    resolved_atend_bbox: list[str] = field(default_factory=list)
    trimmed_intermediates: list[str] = field(default_factory=list)
    purged_intermediates: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """转为紧凑 JSON 可序列化 dict（省略空台账）。"""
        out: dict[str, Any] = {"files": self.files, "rewritten": self.rewritten}
        for key in (
            "encodings",
            "junk_stubbed",
            "lead_junk_stripped",
            "rebased_paths",
            "upgraded_209",
            "dos_eps_skipped",
            "transcoded_aux",
            "transcoded_data",
            "sanitized_ps_comments",
            "resolved_atend_bbox",
            "trimmed_intermediates",
            "purged_intermediates",
        ):
            val = getattr(self, key)
            if val:
                out[key] = val
        return out


# ================================================================ 垃圾件与二进制前缀
def neutralize_junk_files(root: Path) -> list[str]:
    """将带自证标记的 ``aipcheck.tex`` 等垃圾件覆写为无害 stub。"""
    hits: list[str] = []
    for path in sorted(iter_project_files(root, None)):
        stub = JUNK_FILE_STUBS.get(path.name)
        if stub is None:
            continue
        try:
            blob = path.read_bytes()
            if blob == stub.encode("utf-8"):
                continue
            markers = JUNK_FILE_MARKERS.get(path.name, ())
            if markers and not any(m in blob for m in markers):
                log.debug("prepare 跳过撞名真件 %s（无垃圾签名）", path)
                continue
            path.write_text(stub, encoding="utf-8", newline="")
        except OSError:
            continue
        hits.append(path.relative_to(root).as_posix())
    return hits


def strip_lead_junk(blob: bytes) -> bytes:
    r"""剥首个 ``\documentstyle``/``\documentclass``/``%&`` 行首锚点前的含 NUL 垃圾前缀。"""
    for m in _LEAD_ANCHOR_RX.finditer(blob[:_LEAD_JUNK_WINDOW]):
        if b"\x00" in blob[: m.start()]:
            return blob[m.start() :]
    return blob


# ================================================================ 引擎无关文本卫生
def normalize_comment_terminators(text: str) -> str:
    r"""剥 ``\end{comment}`` 行尾空白。"""
    if "comment" not in text:
        return text
    visible = visible_tex(text, mask_comment_environments=False)
    edits = [
        (m.start(), m.end(), r"\end{comment}")
        for m in re.finditer(r"(?m)^[ \t]*(\\end\s*\{comment\})[ \t]+(?=\r?$)", visible)
    ]
    return apply_edits(text, edits, preserve_lines=True)


def _float_pos_edits(visible: str) -> list[tuple[int, int, str]]:
    edits: list[tuple[int, int, str]] = []
    for match in re.finditer(
        r"\\begin\s*\{(?:figure|table)\*?\}\s*(\[([A-Za-z!\s]+)\])", visible
    ):
        positions = "".join(c for c in match[2] if c in "htbpH!" or c.isspace())
        if positions == match[2]:
            continue
        replacement = (
            "[" + positions + "]" if any(c in "htbpH" for c in positions) else ""
        )
        edits.append((match.start(1), match.end(1), replacement))
    return edits


def normalize_float_positions(text: str) -> str:
    r"""清 float ``[!htbpX]`` 非法定位字符。"""
    return apply_edits(
        text, _float_pos_edits(TexMask.build(text).masked), preserve_lines=True
    )


def _manual_hyphen_edits(text: str, visible: str) -> list[tuple[int, int, str]]:
    tabbing = [m.span() for m in _TABBING_ENV_RX.finditer(visible)]
    return [
        (
            match.start(),
            match.end(),
            text[match.start() : match.end()].replace(r"\-", ""),
        )
        for match in _MANUAL_HYPHEN_RX.finditer(visible)
        if not any(s <= match.start() < e for s, e in tabbing)
    ]


def normalize_manual_hyphens(text: str) -> str:
    r"""还原散文手工断词 ``sphe\-ri\-cal`` → ``spherical``（豁免 ``tabbing``）。"""
    return apply_edits(
        text,
        _manual_hyphen_edits(text, TexMask.build(text).masked),
        preserve_lines=True,
    )


def _inputenc_edits(visible: str) -> list[tuple[int, int, str]]:
    return [
        (m.start("opt"), m.end("opt"), "utf8")
        for m in _LEGACY_INPUTENC_RX.finditer(visible)
        if m.group("opt").strip().lower() in _NON_UTF8_INPUTENC_OPTS
    ]


def unify_inputenc_utf8(text: str) -> str:
    r"""将 ``\usepackage[latin1|cp1252|...]{inputenc}`` 统一为 ``[utf8]{inputenc}``。"""
    return apply_edits(
        text, _inputenc_edits(TexMask.build(text).masked), preserve_lines=True
    )


def _rewrite_opt_list(
    raw_opts: str,
    *,
    drop: frozenset[str],
    replace_fn: Callable[[str], str] | None,
) -> str | None:
    """按剥除集与逐项改写函数转换逗号分隔选项串；无变化返回 ``None``。"""
    kept: list[str] = []
    changed = False
    for part in raw_opts.split(","):
        stripped = part.strip()
        if not stripped:
            continue
        if stripped.lower() in drop:
            changed = True
            continue
        mapped = replace_fn(stripped) if replace_fn is not None else stripped
        if mapped != stripped:
            changed = True
        kept.append(mapped)
    return ",".join(kept) if changed else None


def _driver_head_allowed(
    m: re.Match[str],
    *,
    packages: frozenset[str] | None,
    include_documentclass: bool,
    include_loadclass: bool,
) -> bool:
    head = m.group("head")
    if head == r"\documentclass":
        return include_documentclass
    if head == r"\LoadClass":
        return include_loadclass
    if head in (r"\usepackage", r"\RequirePackage") and packages is not None:
        names = m.group("names")
        return names is not None and any(
            n.strip() in packages for n in names.split(",")
        )
    return True


def _driver_option_edits(  # noqa: PLR0913 -- 参数化覆盖驱动选项改写场景
    text: str,
    visible: str,
    *,
    drop: frozenset[str] = frozenset(),
    replace_fn: Callable[[str], str] | None = None,
    packages: frozenset[str] | None = None,
    include_documentclass: bool = True,
    include_loadclass: bool = False,
    include_passoptions: bool = True,
) -> list[tuple[int, int, str]]:
    edits: list[tuple[int, int, str]] = []
    for m in _DRIVER_SCOPE_RX.finditer(visible):
        if m.group("opt") is not None:
            if not _driver_head_allowed(
                m,
                packages=packages,
                include_documentclass=include_documentclass,
                include_loadclass=include_loadclass,
            ):
                continue
            new_opts = _rewrite_opt_list(
                text[m.start("opt") : m.end("opt")],
                drop=drop,
                replace_fn=replace_fn,
            )
            if new_opts is not None:
                edits.append(
                    (
                        m.start("bracket"),
                        m.end("bracket"),
                        f"[{new_opts}]" if new_opts else "",
                    )
                )
        elif m.group("popt") is not None and include_passoptions:
            new_opts = _rewrite_opt_list(
                text[m.start("popt") : m.end("popt")],
                drop=drop,
                replace_fn=replace_fn,
            )
            if new_opts is not None:
                edits.append((m.start("popt"), m.end("popt"), new_opts))
    return edits


def rewrite_driver_options(  # noqa: PLR0913 -- 参数化覆盖四处驱动选项改写场景
    text: str,
    *,
    drop: frozenset[str] = frozenset(),
    replace_fn: Callable[[str], str] | None = None,
    packages: frozenset[str] | None = None,
    include_documentclass: bool = True,
    include_loadclass: bool = False,
    include_passoptions: bool = True,
    vis: str | None = None,
) -> tuple[str, int]:
    r"""在遮蔽视图上统一剥除或改写宏包/文档类/``\PassOptionsTo*`` 驱动选项。"""
    visible = vis if vis is not None else TexMask.build(text).masked
    edits = _driver_option_edits(
        text,
        visible,
        drop=drop,
        replace_fn=replace_fn,
        packages=packages,
        include_documentclass=include_documentclass,
        include_loadclass=include_loadclass,
        include_passoptions=include_passoptions,
    )
    if not edits:
        return text, 0
    return apply_edits(text, edits, preserve_lines=True), len(edits)


def strip_dvi_driver_options(text: str) -> str:
    r"""剥除过时 DVI/PS 驱动选项（交由各引擎自动选原生驱动）。"""
    new_text, _count = rewrite_driver_options(
        text,
        drop=_DVI_DRIVER_TOKENS,
        packages=_DRIVER_PACKAGES,
    )
    return new_text


def sanitize_tex_hygiene(text: str) -> str:
    """按严格互斥阶段执行 5 项引擎无关纯文本卫生手术（单遍 ``TexMask`` 优先）。"""
    text = normalize_comment_terminators(text)
    vis = TexMask.build(text).masked
    edits: list[tuple[int, int, str]] = []
    edits.extend(_float_pos_edits(vis))
    edits.extend(_inputenc_edits(vis))
    edits.extend(
        _driver_option_edits(
            text, vis, drop=_DVI_DRIVER_TOKENS, packages=_DRIVER_PACKAGES
        )
    )
    if edits:
        text = apply_edits(text, edits, preserve_lines=True)
        if r"\-" not in text:
            return text
        vis = TexMask.build(text).masked
    elif r"\-" not in text:
        return text
    hyphen_edits = _manual_hyphen_edits(text, vis)
    return (
        apply_edits(text, hyphen_edits, preserve_lines=True) if hyphen_edits else text
    )


# ================================================================ bundled .bbl
def use_bundled_bibliography(text: str, path: Path, cwd: Path | None = None) -> str:
    r"""工程附完整 ``.bbl`` 而 ``.bib`` 缺失时，将 ``\bibliography{x}`` 改为 ``\input{x.bbl}``。"""
    base = cwd or path.parent
    bbl = path.with_suffix(".bbl")
    try:
        usable = bbl.is_file() and r"\begin{thebibliography}" in decode_tex(
            bbl.read_bytes()
        )
    except OSError:
        log.debug("bbl 读失败，跳过书目替换: %s", bbl)
        return text
    if not usable:
        return text
    target = Path(os.path.relpath(bbl, base)).as_posix()
    if target.startswith(".."):
        return text
    visible = visible_tex(text)
    t = re.escape(target)
    alts = [
        r"\{\s*(?:\./)?" + t + r"\s*\}",
        r'"(?:\./)?' + t + r'"',
    ]
    if not re.search(r"[\s\\~&%]", target):
        alts.append(r"(?:\./)?" + t + r"(?![^\s\\~&%])")
    if re.search(
        r"\\input" + CMD_BOUNDARY + r"\s*(?:" + "|".join(alts) + r")",
        visible,
    ):
        return text
    for match in re.finditer(r"\\bibliography\s*\{([^}]+)\}", visible):
        for v in match[1].split(","):
            name = v.strip()
            name = name if name.endswith(".bib") else name + ".bib"
            ref = Path(name)
            if ref.is_absolute() or ".." in ref.parts or not safe_is_file(base / name):
                return (
                    text[: match.start()]
                    + _AUTOBIB_DISARM
                    + "\n"
                    + r"\input{"
                    + target
                    + "}"
                    + text[match.end() :]
                )
    return text


# ================================================================ 2.09 升级与路径 rebase
def upgrade_latex209_tree(root: Path, main: str | None = None) -> dict[str, Any]:
    r"""在入库前将主文件 ``\documentstyle`` 统一升级为 LaTeX2e ``\documentclass``。"""
    if not main:
        return {}
    main_path = root / main
    blob = read_tex_bytes(main_path)
    if blob is None:
        return {}
    text = decode_tex(blob)
    if r"\documentstyle" not in visible_tex(text):
        return {}
    new_text, conv = upgrade_209(text, root=root)
    if conv.get("status") == "converted" and new_text != text:
        try:
            main_path.write_text(new_text, encoding="utf-8", newline="")
        except OSError:
            return {}
    return conv


def _apply_rebase_edits(
    root: Path, path: Path, text: str, edits: list[tuple[int, int, str]]
) -> list[str]:
    locations = [
        f"{path.relative_to(root)}:{text.count(chr(10), 0, start) + 1}"
        for start, _end, _rel in sorted(edits, reverse=True)
    ]
    text = apply_edits(text, edits)
    try:
        path.write_text(text, encoding="utf-8", newline="")
    except OSError:
        return []
    return locations


def rebase_project_paths(root: Path, main: str) -> list[str]:
    r"""将包内可解的 ``\input{../foo.tex}`` 重写为合法相对路径。"""
    root = root.resolve()
    cwd = (root / main).parent
    changes: dict[Path, list[tuple[int, int, str]]] = {}
    decoded: dict[Path, str] = {}
    for path in iter_project_files(root, TEX_SOURCE_SUFFIXES | AUX_BIB_SUFFIXES):
        raw = read_tex_safe(path)
        if raw is None or "../" not in raw:
            continue
        vis = visible_tex(raw)
        for match, _clean in iter_input_args(vis):
            if (match.groupdict().get("verb") or "input") not in ("input", "include"):
                continue
            name = match["arg"].strip()
            if not name.startswith("../") or re.search(r"[\\#{}~]", name):
                continue
            while name.startswith("../"):
                name = name[3:]
            candidate = safe_resolve(root / name)
            if (
                candidate is not None
                and candidate.is_relative_to(root)
                and safe_is_file(candidate)
            ):
                relative = Path(os.path.relpath(candidate, cwd)).as_posix()
                changes.setdefault(path, []).append((*match.span("arg"), relative))
                decoded[path] = raw
    locations: list[str] = []
    for path, edits in changes.items():
        locations.extend(_apply_rebase_edits(root, path, decoded[path], edits))
    return sorted(locations)


# ================================================================ 总编排入口
def _prepare_tex_file(
    root: Path, path: Path, cwd: Path | None, stats: PrepareStats
) -> None:
    try:
        original = path.read_bytes()
    except OSError as e:
        log.debug("prepare 跳过不可读件 %s: %s", path, e)
        return
    if is_tar_disguised(original):
        log.debug("prepare 跳过 tar 伪装件 %s", path)
        return
    blob = strip_lead_junk(original)
    if blob is not original:
        stats.lead_junk_stripped.append(path.relative_to(root).as_posix())
    text, verdict = decode_tex_with(blob)
    _record_verdict(stats.encodings, root, path, verdict)
    text = sanitize_tex_hygiene(text)
    if path.suffix.lower() == ".tex":
        text = use_bundled_bibliography(text, path, cwd=cwd)
    if text.encode("utf-8") != original:
        try:
            path.write_text(text, encoding="utf-8", newline="")
        except OSError as e:
            log.debug("prepare 跳过不可写件 %s: %s", path, e)
        else:
            stats.rewritten += 1


def prepare_common(root: Path, main: str | None = None) -> PrepareStats:
    """只跑在不可变 ``base/`` 的引擎无关公共卫生总编排入口。"""
    stats = PrepareStats()
    stats.junk_stubbed = neutralize_junk_files(root)

    cwd = (root / main).parent if main else None
    for path in iter_project_files(root, TEX_SOURCE_SUFFIXES, skip_hidden=False):
        stats.files += 1
        if not hidden_path(path, root):
            _prepare_tex_file(root, path, cwd, stats)

    support = transcode_tree(root, stats.encodings)
    for key, val in support.items():
        if hasattr(stats, key):
            setattr(stats, key, val)

    if main:
        stats.upgraded_209 = upgrade_latex209_tree(root, main)
        stats.rebased_paths = rebase_project_paths(root, main)
    return stats
