r"""引擎无关公共卫生层（Clean-Slate ``compile/prepare.py``）。

``prepare_common(root, main=None)`` **只执行一次**，在 ``latex.parse`` 之前把
原始源码树规范化为只读 ``base/``：

1. 垃圾件中立化（``aipcheck.tex`` 自证标记护栏 stub）；
2. 前导二进制垃圾前缀剥除（Mac Finder-info/资源叉 NUL 块）；
3. 全树 UTF-8 统一转码（``.tex/.ltx/.sty/.cls/.def/.clo``、``.bib/.bbl/.bst``、
   中间产物截尾整形、PS/EPS ``%`` 注释净化 + ``%%BoundingBox: (atend)`` 回值、
   DOS-EPS 整件豁免、catch-all 文本转码）；
4. 引擎无关 TeX 卫生（``\end{comment}`` 尾空白、float 非法定位符、手工断词
   ``\-`` 还原、``inputenc`` 统一 ``[utf8]``、过时 DVI/PS 驱动选项剥除而非强写
   ``xetex``）；
5. bundled ``.bbl`` 书目复用（含 revtex ``\auto@bib`` 解除）；
6. LaTeX 2.09 ``\documentstyle`` 升级为 LaTeX2e ``\documentclass``；
7. 越界相对路径 ``../`` rebase 与安全路径审计 ``source_path_violations``。

架构不变量：本模块**零引擎耦合**，绝不注入 ``fontspec``/``xeCJK``/``ctex``/
``xetex`` 驱动或任何引擎专属锚点。
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.compile.latex209 import upgrade_209
from texlate.compile.mask import TEX_SOURCE_SUFFIXES, apply_edits, visible_tex
from texlate.core.encoding import EncodingVerdict, decode_tex, decode_tex_with
from texlate.core.fs import _tar_disguised, safe_is_file, safe_resolve
from texlate.core.texlog import DOS_EPS_MAGIC, PS_GRAPHIC_EXTS
from texlate.core.texscan import CMD_BOUNDARY

if TYPE_CHECKING:
    from collections.abc import Container, Iterator

log = logging.getLogger(__name__)

__all__ = [
    "AUX_BIB_SUFFIXES",
    "BINARY_SUFFIXES",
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
    "sanitize_tex_hygiene",
    "source_path_violations",
    "strip_dvi_driver_options",
    "strip_lead_junk",
    "transcode_tree",
    "unify_inputenc_utf8",
    "upgrade_latex209_tree",
    "use_bundled_bibliography",
]

AUX_BIB_SUFFIXES: Final[frozenset[str]] = frozenset({".bib", ".bbl", ".bst"})
INTERMEDIATE_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".aux", ".out", ".toc", ".lof", ".lot", ".nav", ".snm", ".vrb", ".ent"}
)
PS_GRAPHIC_SUFFIXES: Final[frozenset[str]] = PS_GRAPHIC_EXTS
BINARY_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".tif",
        ".tiff",
        ".webp",
        ".bmp",
        ".jfif",
        ".jbig2",
        ".jb2",
        ".ico",
        ".icns",
        ".heic",
        ".avif",
        ".jp2",
        ".pdf",
        ".dvi",
        ".xdv",
        ".tfm",
        ".ofm",
        ".vf",
        ".pfb",
        ".pfa",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
        ".eot",
        ".pk",
        ".gf",
        ".gz",
        ".bz2",
        ".xz",
        ".zip",
        ".tar",
        ".7z",
        ".rar",
        ".lz4",
        ".zst",
        ".jar",
        ".class",
        ".pyc",
        ".pyo",
        ".o",
        ".so",
        ".a",
        ".dll",
        ".exe",
        ".dylib",
        ".mat",
        ".pickle",
        ".pkl",
        ".npy",
        ".npz",
        ".h5",
        ".hdf5",
        ".fits",
        ".sav",
        ".dta",
        ".parquet",
        ".feather",
        ".arrow",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".sobj",
        ".iwa",
        ".plist",
        ".wav",
        ".mp3",
        ".ogg",
        ".flac",
        ".mp4",
        ".avi",
        ".mov",
        ".mkv",
        ".webm",
        ".m4a",
        ".docx",
        ".xlsx",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
        ".iso",
        ".img",
        ".dmg",
    }
)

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
_PS_DATA_BEGIN_RX: Final = re.compile(
    rb"^[ \t]*%%Begin(?:Binary|Data|Document|Preview)\b"
)
_PS_DATA_END_RX: Final = re.compile(rb"^[ \t]*%%End(?:Binary|Data|Document|Preview)\b")
_BBOX_ATEND_RX: Final = re.compile(rb"^[ \t]*%%BoundingBox:[ \t]*\(atend\)[ \t\r]*$")
_BBOX_VALUE_RX: Final = re.compile(
    rb"^[ \t]*%%BoundingBox:[ \t]*"
    rb"((?:[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?[ \t]+){3}"
    rb"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)[ \t\r]*$"
)

_MANUAL_HYPHEN_RX: Final = re.compile(
    r"(?<![a-zA-Z\\])(?<!\\-)[a-zA-Z]+(?:\\-[a-zA-Z]+)+"
)
_TABBING_ENV_RX: Final = re.compile(
    r"\\begin\s*\{tabbing\}.*?\\end\s*\{tabbing\}", re.DOTALL
)

#: 非 UTF-8 inputenc 选项 → 统一改为 ``utf8``（文件已转码为 UTF-8，
#: ``hjfy-pdflatex`` 原生受益，``xelatex.prepare()`` 后续直接剥离）。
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

#: 过时 DVI/PS 驱动选项（剥除而非强改 ``xetex``，双引擎均自动选原生驱动）。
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
_DVI_DRIVER_SCOPE_RX: Final = re.compile(
    r"(?P<head>\\(?:usepackage|RequirePackage))\s*\[(?P<opt>[^]]+)\]"
    r"(?P<tail>\s*\{(?=[^}]*\b(?:hyperref|graphicx|graphics|color|xcolor)\b)[^}]*\})"
    r"|(?P<dhead>\\documentclass)\s*\[(?P<dopt>[^]]+)\]"
    r"|(?P<phead>\\PassOptionsTo(?:Package|Class))\s*\{(?P<popt>[^}]+)\}"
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


# ================================================================ 树遍历与安全读件
def hidden_path(path: Path, root: Path) -> bool:
    """任一相对路径段以 ``.`` 开头（``.git``/``.dotfile``）→ 豁免。"""
    return any(part.startswith(".") for part in path.relative_to(root).parts)


def iter_project_files(
    root: Path,
    suffixes: Container[str] | None,
    *,
    skip_hidden: bool = True,
) -> Iterator[Path]:
    """工程内常规文件遍历（``os.walk(followlinks=False)`` 豁免符号链环）。"""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if skip_hidden:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        base = Path(dirpath)
        for name in filenames:
            path = base / name
            if path.is_symlink() or not path.is_file():
                continue
            if suffixes is not None and path.suffix.lower() not in suffixes:
                continue
            if skip_hidden and hidden_path(path, root):
                continue
            yield path


def read_tex_bytes(path: Path) -> bytes | None:
    """安全读文件原始字节；OSError 或 tar 伪装件返回 ``None``。"""
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    return None if _tar_disguised(blob) else blob


def read_tex_safe(path: Path) -> str | None:
    """安全读并解码 TeX 文件文本；不可读或 tar 伪装件返回 ``None``。"""
    blob = read_tex_bytes(path)
    return None if blob is None else decode_tex(blob)


def _record_verdict(
    encodings: dict[str, dict[str, str | None]],
    root: Path,
    path: Path,
    verdict: EncodingVerdict,
) -> None:
    if verdict.basis != "strict-utf8" or verdict.note:
        encodings[path.relative_to(root).as_posix()] = {
            "encoding": verdict.encoding,
            "basis": verdict.basis,
            "declared": verdict.declared,
            "note": verdict.note,
        }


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
    visible = visible_tex(text, mask_comment_environments=False)
    edits = [
        (m.start(), m.end(), r"\end{comment}")
        for m in re.finditer(r"(?m)^[ \t]*(\\end\s*\{comment\})[ \t]+(?=\r?$)", visible)
    ]
    return apply_edits(text, edits)


def normalize_float_positions(text: str) -> str:
    r"""清 float ``[!htbpX]`` 非法定位字符。"""
    visible = visible_tex(text)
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
    return apply_edits(text, edits)


def normalize_manual_hyphens(text: str) -> str:
    r"""还原散文手工断词 ``sphe\-ri\-cal`` → ``spherical``（豁免 ``tabbing``）。"""
    visible = visible_tex(text)
    tabbing = [m.span() for m in _TABBING_ENV_RX.finditer(visible)]
    edits = [
        (
            match.start(),
            match.end(),
            text[match.start() : match.end()].replace(r"\-", ""),
        )
        for match in _MANUAL_HYPHEN_RX.finditer(visible)
        if not any(s <= match.start() < e for s, e in tabbing)
    ]
    return apply_edits(text, edits)


def unify_inputenc_utf8(text: str) -> str:
    r"""将 ``\usepackage[latin1|cp1252|...]{inputenc}`` 统一为 ``[utf8]{inputenc}``。"""
    visible = visible_tex(text)
    edits: list[tuple[int, int, str]] = []
    for m in _LEGACY_INPUTENC_RX.finditer(visible):
        opt = m.group("opt").strip().lower()
        if opt in _NON_UTF8_INPUTENC_OPTS:
            edits.append((m.start("opt"), m.end("opt"), "utf8"))
    return apply_edits(text, edits)


def _filter_driver_opts(opt_str: str) -> str | None:
    """剔除过时 DVI/PS 驱动选项；无变化返回 ``None``。"""
    parts = [p.strip() for p in opt_str.split(",")]
    kept = [p for p in parts if p and p.lower() not in _DVI_DRIVER_TOKENS]
    if len(kept) == len([p for p in parts if p]):
        return None
    return ",".join(kept)


def strip_dvi_driver_options(text: str) -> str:
    r"""剥除过时 DVI/PS 驱动选项（``dvips`` 等），而非强写 ``xetex``。

    剥除后 ``graphicx``/``hyperref``/``xcolor`` 在 ``hjfy-pdflatex`` 下自动选
    ``pdftex``、在 ``xelatex`` 下自动选 ``xetex``，彻底引擎无关。
    """
    visible = visible_tex(text)
    edits: list[tuple[int, int, str]] = []
    for m in _DVI_DRIVER_SCOPE_RX.finditer(visible):
        if m.group("opt") is not None:
            filtered = _filter_driver_opts(text[m.start("opt") : m.end("opt")])
            if filtered is None:
                continue
            head = text[m.start("head") : m.end("head")]
            tail = text[m.start("tail") : m.end("tail")]
            repl = f"{head}[{filtered}]{tail}" if filtered else f"{head}{tail}"
            edits.append((m.start(), m.end(), repl))
        elif m.group("dopt") is not None:
            filtered = _filter_driver_opts(text[m.start("dopt") : m.end("dopt")])
            if filtered is None:
                continue
            head = text[m.start("dhead") : m.end("dhead")]
            repl = f"{head}[{filtered}]" if filtered else head
            edits.append((m.start(), m.end(), repl))
        elif m.group("popt") is not None:
            filtered = _filter_driver_opts(text[m.start("popt") : m.end("popt")])
            if filtered is None:
                continue
            head = text[m.start("phead") : m.end("phead")]
            repl = f"{head}{{{filtered}}}" if filtered else f"{head}{{}}"
            edits.append((m.start(), m.end(), repl))
    return apply_edits(text, edits)


def sanitize_tex_hygiene(text: str) -> str:
    """组合 5 项引擎无关纯文本卫生手术。"""
    text = normalize_comment_terminators(text)
    text = normalize_float_positions(text)
    text = normalize_manual_hyphens(text)
    text = unify_inputenc_utf8(text)
    return strip_dvi_driver_options(text)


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


# ================================================================ 支持件转码与 PS 净化
def _trim_intermediate_tail(text: str) -> str | None:
    if not text or text.endswith("\n"):
        return text
    end = text.rfind("\n") + 1
    return text[:end] if end else None


def _sanitize_ps_comments(blob: bytes) -> bytes:
    if blob.startswith(DOS_EPS_MAGIC):
        return blob
    try:
        blob.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        return blob
    out: list[bytes] = []
    changed = False
    depth = 0
    for raw_line in blob.split(b"\n"):
        line = raw_line
        if _PS_DATA_BEGIN_RX.match(line):
            depth += 1
        elif _PS_DATA_END_RX.match(line):
            depth = max(0, depth - 1)
        elif depth == 0 and line.lstrip(b" \t").startswith(b"%"):
            try:
                line.decode("utf-8")
            except UnicodeDecodeError:
                trail = b"\r" if line.endswith(b"\r") else b""
                body = line[:-1] if trail else line
                new = decode_tex(body).encode("utf-8") + trail
                changed = changed or new != line
                line = new
        out.append(line)
    return b"\n".join(out) if changed else blob


def _resolve_atend_bbox(blob: bytes) -> bytes:
    if blob.startswith(DOS_EPS_MAGIC):
        return blob
    lines = blob.split(b"\n")
    atend_idx: int | None = None
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped:
            continue
        if stripped.startswith(b"%%EndComments") or not stripped.startswith(b"%"):
            break
        if _BBOX_ATEND_RX.match(line):
            atend_idx = i
            break
    if atend_idx is None:
        return blob
    values: bytes | None = None
    for line in lines:
        if match := _BBOX_VALUE_RX.match(line):
            values = match[1]
    if values is None:
        return blob
    out = lines[:]
    trailer_ws = out[atend_idx][len(out[atend_idx].rstrip(b" \t\r")) :]
    out[atend_idx] = b"%%BoundingBox: " + values + trailer_ws
    return b"\n".join(out)


def _transcode_intermediate(
    path: Path, text: str, rel: str, ledgers: dict[str, list[str]]
) -> bool:
    kept = _trim_intermediate_tail(text)
    if kept is None:
        try:
            path.unlink()
        except OSError:
            pass
        else:
            ledgers["purged_intermediates"].append(rel)
        return True
    if kept == text:
        return False
    try:
        path.write_text(kept, encoding="utf-8", newline="")
    except OSError:
        pass
    else:
        ledgers["trimmed_intermediates"].append(rel)
    return True


def _transcode_one(
    path: Path,
    suffix: str,
    encodings: dict[str, dict[str, str | None]],
    ledgers: dict[str, list[str]],
    root: Path,
) -> None:
    try:
        original = path.read_bytes()
    except OSError:
        return
    text, verdict = decode_tex_with(original)
    if b"\x00" in original and not verdict.encoding.startswith("utf-16"):
        return
    _record_verdict(encodings, root, path, verdict)
    rel = path.relative_to(root).as_posix()
    if suffix in INTERMEDIATE_SUFFIXES and _transcode_intermediate(
        path, text, rel, ledgers
    ):
        return
    if text.encode("utf-8") != original:
        try:
            path.write_text(text, encoding="utf-8", newline="")
        except OSError:
            pass
        else:
            aux_family = suffix in AUX_BIB_SUFFIXES or suffix in INTERMEDIATE_SUFFIXES
            ledgers["transcoded_aux" if aux_family else "transcoded_data"].append(rel)


def _process_ps_file(path: Path, rel: str, ledgers: dict[str, list[str]]) -> None:
    try:
        original = path.read_bytes()
    except OSError:
        return
    if original.startswith(DOS_EPS_MAGIC):
        ledgers["dos_eps_skipped"].append(rel)
        return
    resolved = _resolve_atend_bbox(original)
    sanitized = _sanitize_ps_comments(resolved)
    if sanitized == original:
        return
    try:
        path.write_bytes(sanitized)
    except OSError:
        return
    if resolved != original:
        ledgers["resolved_atend_bbox"].append(rel)
    if sanitized != resolved:
        ledgers["sanitized_ps_comments"].append(rel)


def transcode_tree(
    root: Path,
    encodings: dict[str, dict[str, str | None]] | None = None,
) -> dict[str, list[str]]:
    """非手术面支持件统一 UTF-8 转码、中间产物截尾整形、PS 注释净化。"""
    enc = encodings if encodings is not None else {}
    ledgers: dict[str, list[str]] = {
        "transcoded_aux": [],
        "transcoded_data": [],
        "sanitized_ps_comments": [],
        "resolved_atend_bbox": [],
        "trimmed_intermediates": [],
        "purged_intermediates": [],
        "dos_eps_skipped": [],
    }
    for path in iter_project_files(root, None):
        rel = path.relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if suffix in TEX_SOURCE_SUFFIXES or suffix in BINARY_SUFFIXES:
            continue
        if suffix in PS_GRAPHIC_SUFFIXES:
            _process_ps_file(path, rel, ledgers)
            continue
        _transcode_one(path, suffix, enc, ledgers, root)
    return {k: sorted(v) for k, v in ledgers.items() if v}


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
    locations: list[str] = []
    for start, end, relative in sorted(edits, reverse=True):
        locations.append(
            f"{path.relative_to(root)}:{text.count(chr(10), 0, start) + 1}"
        )
        text = text[:start] + relative + text[end:]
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
        if raw is None:
            continue
        text = visible_tex(raw)
        for match in re.finditer(
            r"\\(?:input|include)(?![A-Za-z@])\s*(?:\{([^{}]*)\}|([^\s{}%]+))",
            text,
        ):
            group = 1 if match[1] is not None else 2
            name = match[group].strip()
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
                changes.setdefault(path, []).append((*match.span(group), relative))
                decoded[path] = raw
    locations: list[str] = []
    for path, edits in changes.items():
        locations.extend(_apply_rebase_edits(root, path, decoded[path], edits))
    return sorted(locations)


def _is_within(root: Path, candidate: Path) -> bool:
    resolved = safe_resolve(candidate)
    return resolved is not None and resolved.is_relative_to(root)


def source_path_violations(
    root: Path, main: str | None = None
) -> Iterator[tuple[Path, re.Match[str], str]]:
    r"""审计 ``\input``/``\include``/``\includegraphics``/``\openin``/``\openout`` 越界与管道。"""
    root = root.resolve()
    cwd = (root / main).parent if main else root
    for p in iter_project_files(root, TEX_SOURCE_SUFFIXES | AUX_BIB_SUFFIXES):
        raw = read_tex_safe(p)
        if raw is None:
            continue
        text = visible_tex(raw)
        for match in re.finditer(
            r"\\(?:input|include|includegraphics)(?![A-Za-z@])\s*"
            r"(?:\[[^]]*\])?\s*(?:\{([^{}]*)\}|([^\s{}%]+))"
            r"|\\(?:openin|openout)(?![A-Za-z@])\s*"
            r"(?:\\[a-zA-Z@]+|\d+)\s*=\s*(?:\{([^{}]*)\}|([^\s{}%]+))",
            text,
        ):
            name = next(g for g in match.groups() if g is not None).strip()
            absolute = re.match(r"/|~|[A-Za-z]:", name)
            outside = ".." in Path(name).parts and not _is_within(root, cwd / name)
            if absolute or outside or name.startswith("|"):
                message = (
                    r"源码包含外部命令输入（\input{|cmd}），受限编译不支持"
                    if name.startswith("|")
                    else "引用超出工程目录，请将依赖文件放入源码包并使用相对路径"
                )
                yield p, match, message


# ================================================================ 总编排入口
def _prepare_tex_file(
    root: Path, path: Path, cwd: Path | None, stats: PrepareStats
) -> None:
    try:
        original = path.read_bytes()
    except OSError as e:
        log.debug("prepare 跳过不可读件 %s: %s", path, e)
        return
    if _tar_disguised(original):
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
