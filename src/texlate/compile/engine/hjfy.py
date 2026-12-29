r"""主力引擎 ``HjfyPdflatexEngine``（``compile/engine/hjfy.py``）。

基于 TeX Live 原生 pdfTeX 内核的 CJK 透明支持引擎：

- 沙箱外幂等预热 ``pdflatex.fmt``（``fcntl.flock`` 并发锁 + 临时目录原子落位），
  编译时以 ``HJFY_NO_AUTO_FMT=1`` + ``TEXFORMATS=<fmt_dir>:`` + ``extra_read``
  只读挂入 bwrap；
- 确定性 6 槽中文字体路径解析（``HJFY_CJK_SERIF`` / ``HJFY_CJK_SERIF_BOLD`` /
  ``HJFY_CJK_SANS`` / ``HJFY_CJK_SANS_BOLD`` / ``HJFY_CJK_MONO`` /
  ``HJFY_CJK_ITALIC`` + ``HJFY_CJK_LANG=SC`` + ``HJFY_CJK_SCALE=0.92``），
  全部解析出的字体父目录统一随 ``extra_read`` 挂入 bwrap 只读白名单；
- 沙箱外 ``gs`` 预转 ``.eps``/``.ps``/``.epsf``/``.epsi`` → 同目录 ``.pdf``
  并自动剥除 ``\includegraphics`` 显式 PS 后缀；
- 轻量中文标签与 ``babel``/``cleveref`` 汉化 ``HJFY_ZH_LOCALIZATION``
  （经 ``begindocument/end`` 钩子与 ``\captionsenglish`` 避免被 ``babel`` 覆写，
  零 ``ctex``/``xeCJK``/``fontspec``、零版式/字体劫持，仅 ``expect_cjk=True`` 时注入）。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Final

from texlate.compile.engine.base import EngineFamily, _TeXLiveBase
from texlate.compile.layout import _resolve_preamble_target
from texlate.compile.mask import apply_edits, visible_tex
from texlate.compile.prepare import (
    PS_GRAPHIC_SUFFIXES,
    iter_project_files,
    read_tex_safe,
)
from texlate.compile.toolchain import resolve_tool
from texlate.core.fs import cache_root, safe_is_file, safe_resolve, sha256_file
from texlate.core.sandbox import _texmfdist, find_tool, run_process

log = logging.getLogger(__name__)

__all__ = [
    "HJFY_CJK_DEFAULT_LANG",
    "HJFY_CJK_DEFAULT_SCALE",
    "HJFY_ZH_LOCALIZATION",
    "HJFY_ZH_TW_LOCALIZATION",
    "HjfyPdflatexEngine",
    "cjk_lang_for",
    "hjfy_zh_localization",
]

HJFY_CJK_DEFAULT_SCALE: Final = "0.92"
HJFY_CJK_DEFAULT_LANG: Final = "SC"


def _build_zh_localization(
    *,
    tag: str,
    captions: dict[str, str],
    crefs: dict[str, str],
    conj_and: str,
    conj_last: str,
) -> str:
    r"""构造轻量中文本地化宏块（全部经 ``\@ifundefined`` 守卫，兼容 ``babel`` 与 ``cleveref``）。"""
    sec_unit = crefs["section"]
    chap_unit = captions["chaptername"]
    cap_lines = "\n".join(
        f"  \\@ifundefined{{{k}}}{{}}{{\\def\\{k}{{{v}}}}}%"
        for k, v in captions.items()
    )
    cref_lines = "\n".join(
        f"      \\crefname{{{k}}}{{{v}}}{{{v}}}\\Crefname{{{k}}}{{{v}}}{{{v}}}%"
        for k, v in crefs.items()
    )
    # 在 \def\tlx@zh@localize 体内，cleveref 格式参数须双写为 ##1..##6
    cref_format_lines = "\n".join(
        (
            f"      \\crefformat{{{env}}}{{第##2##1##3{sec_unit}}}%"
            f"\n      \\Crefformat{{{env}}}{{第##2##1##3{sec_unit}}}%"
            f"\n      \\crefrangeformat{{{env}}}{{第##3##1##4--##5##2##6{sec_unit}}}%"
            f"\n      \\crefmultiformat{{{env}}}{{第##2##1##3{sec_unit}}}"
            f"{{{conj_and}第##2##1##3{sec_unit}}}"
            f"{{、第##2##1##3{sec_unit}}}"
            f"{{{conj_last}第##2##1##3{sec_unit}}}%"
        )
        for env in ("section", "subsection")
    )
    chap_format_lines = (
        f"      \\crefformat{{chapter}}{{第##2##1##3{chap_unit}}}%\n"
        f"      \\Crefformat{{chapter}}{{第##2##1##3{chap_unit}}}%\n"
        f"      \\crefrangeformat{{chapter}}{{第##3##1##4--##5##2##6{chap_unit}}}%\n"
        f"      \\crefmultiformat{{chapter}}{{第##2##1##3{chap_unit}}}"
        f"{{{conj_and}第##2##1##3{chap_unit}}}"
        f"{{、第##2##1##3{chap_unit}}}"
        f"{{{conj_last}第##2##1##3{chap_unit}}}%"
    )
    return (
        f"\n% texlate: lightweight {tag} localization (hjfy-pdflatex, babel + cleveref safe)\n"
        "\\makeatletter\n"
        "\\def\\tlx@zh@captions{%\n"
        f"{cap_lines}\n"
        "}%\n"
        "\\def\\tlx@zh@localize{%\n"
        "  \\tlx@zh@captions\n"
        # NeurIPS 等模板在 abstract 环境内直接排粗体 Abstract，不读 abstractname。
        "  \\@ifpackageloaded{etoolbox}{%\n"
        "    \\ifdefined\\abstract\n"
        f"      \\patchcmd{{\\abstract}}{{\\bf Abstract}}{{\\bf {captions['abstractname']}}}{{}}{{}}%\n"
        "    \\fi\n"
        "  }{}%\n"
        "  \\@ifpackageloaded{babel}{%\n"
        "    \\ifdefined\\addto\n"
        "      \\ifdefined\\captionsenglish\\addto\\captionsenglish{\\tlx@zh@captions}\\fi\n"
        "      \\ifdefined\\captionsamerican\\addto\\captionsamerican{\\tlx@zh@captions}\\fi\n"
        "      \\ifdefined\\captionsUKenglish\\addto\\captionsUKenglish{\\tlx@zh@captions}\\fi\n"
        "      \\ifdefined\\captionsUSenglish\\addto\\captionsUSenglish{\\tlx@zh@captions}\\fi\n"
        "      \\ifdefined\\captionsbritish\\addto\\captionsbritish{\\tlx@zh@captions}\\fi\n"
        "    \\fi\n"
        "  }{}%\n"
        "  \\@ifpackageloaded{cleveref}{%\n"
        "    \\ifdefined\\crefname\n"
        f"{cref_lines}\n"
        "    \\fi\n"
        "    \\ifdefined\\crefformat\n"
        f"{cref_format_lines}\n"
        f"{chap_format_lines}\n"
        "    \\fi\n"
        "  }{}%\n"
        "}%\n"
        "\\ifdefined\\AddToHook\n"
        "  \\AddToHook{begindocument/end}{\\tlx@zh@localize}%\n"
        "\\else\n"
        "  \\AtBeginDocument{\\tlx@zh@localize}%\n"
        "\\fi\n"
        "\\makeatother\n"
    )


HJFY_ZH_LOCALIZATION: Final[str] = _build_zh_localization(
    tag="zh",
    captions={
        "abstractname": "摘要",
        "contentsname": "目录",
        "figurename": "图",
        "tablename": "表",
        "refname": "参考文献",
        "bibname": "参考文献",
        "appendixname": "附录",
        "listfigurename": "插图目录",
        "listtablename": "表格目录",
        "proofname": "证明",
        "algorithmcfname": "算法",
        "lstlistingname": "代码清单",
        "chaptername": "章",
    },
    crefs={
        "figure": "图",
        "table": "表",
        "section": "节",
        "subsection": "节",
        "equation": "式",
        "appendix": "附录",
        "theorem": "定理",
        "lemma": "引理",
        "proposition": "命题",
        "corollary": "推论",
        "definition": "定义",
        "remark": "注",
        "algorithm": "算法",
    },
    conj_and="与",
    conj_last="及",
)

HJFY_ZH_TW_LOCALIZATION: Final[str] = _build_zh_localization(
    tag="zh-TW",
    captions={
        "abstractname": "摘要",
        "contentsname": "目錄",
        "figurename": "圖",
        "tablename": "表",
        "refname": "參考文獻",
        "bibname": "參考文獻",
        "appendixname": "附錄",
        "listfigurename": "插圖目錄",
        "listtablename": "表格目錄",
        "proofname": "證明",
        "algorithmcfname": "演算法",
        "lstlistingname": "程式碼清單",
        "chaptername": "章",
    },
    crefs={
        "figure": "圖",
        "table": "表",
        "section": "節",
        "subsection": "節",
        "equation": "式",
        "appendix": "附錄",
        "theorem": "定理",
        "lemma": "引理",
        "proposition": "命題",
        "corollary": "推論",
        "definition": "定義",
        "remark": "註",
        "algorithm": "演算法",
    },
    conj_and="與",
    conj_last="及",
)


def cjk_lang_for(target_lang: str | None) -> str:
    """将 ``target_lang`` 映射为 ``HJFY_CJK_LANG``（``zh-TW`` → ``TC``，其余默认 ``SC``）。"""
    norm = (target_lang or "").strip().lower()
    if norm in {"zh-tw", "zh-hk", "zh-hant", "tc"}:
        return "TC"
    return HJFY_CJK_DEFAULT_LANG


def hjfy_zh_localization(target_lang: str | None = None) -> str:
    """按目标语言返回对应简/繁中文轻量本地化宏块。"""
    return (
        HJFY_ZH_TW_LOCALIZATION
        if cjk_lang_for(target_lang) == "TC"
        else HJFY_ZH_LOCALIZATION
    )


_ZH_SENTINEL: Final = "TeXlateHjfyZh"
_PS_CONVERT_EXTS: Final[frozenset[str]] = frozenset({".eps", ".ps", ".epsf", ".epsi"})
_INCGFX_PS_RX: Final = re.compile(
    r"\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)*\{([^{}\n]+?\.(?:eps|ps|epsf|epsi))\}",
    re.IGNORECASE,
)
_XETEX_DRIVER_RX: Final = re.compile(
    r"(?P<cmd>\\(?:usepackage|RequirePackage|documentclass|LoadClass))\s*"
    r"(?P<bracket>\[(?P<opts>[^\]]*\bxetex\b[^\]]*)\])"
    r"|(?P<pcmd>\\PassOptionsTo(?:Package|Class))\s*"
    r"(?P<brace>\{(?P<popts>[^{}]*\bxetex\b[^{}]*)\})"
)

#: 6 个 CJK 字体环境变量槽位的候选文件名表。
#: 单语种简中 OTF/TTF 严格排在多语种 .ttc 集合之前：hjfy-pdflatex 固定打开 .ttc 的
#: face index 0（Arch Linux 的 Noto*CJK-*.ttc 中 index 0 为日文字形，忽略 HJFY_CJK_LANG=SC）。
_CJK_SLOT_CANDIDATES: Final[dict[str, tuple[str, ...]]] = {
    "HJFY_CJK_SERIF": (
        "NotoSerifCJKsc-Regular.otf",
        "SourceHanSerifSC-Regular.otf",
        "FandolSong-Regular.otf",
        "STSong.ttf",
        "SimSun.ttf",
        "SimSun.ttc",
        "Songti.ttc",
        "NotoSerifCJK-Regular.ttc",
    ),
    "HJFY_CJK_SERIF_BOLD": (
        "NotoSerifCJKsc-Bold.otf",
        "SourceHanSerifSC-Bold.otf",
        "FandolSong-Bold.otf",
        "NotoSerifCJK-Bold.ttc",
    ),
    "HJFY_CJK_SANS": (
        "NotoSansCJKsc-Regular.otf",
        "SourceHanSansSC-Regular.otf",
        "FandolHei-Regular.otf",
        "HarmonyOS_Sans_SC_Regular.ttf",
        "NotoSansCJK-Regular.ttc",
        "wqy-zenhei.ttc",
        "wqy-microhei.ttc",
        "PingFang.ttc",
        "STHeiti Medium.ttc",
    ),
    "HJFY_CJK_SANS_BOLD": (
        "NotoSansCJKsc-Bold.otf",
        "SourceHanSansSC-Bold.otf",
        "FandolHei-Bold.otf",
        "HarmonyOS_Sans_SC_Bold.ttf",
        "NotoSansCJK-Bold.ttc",
    ),
    "HJFY_CJK_MONO": (
        "NotoSansMonoCJKsc-Regular.otf",
        "LXGWWenKaiMono-Regular.ttf",
        "LXGWWenKaiMono-Medium.ttf",
        "FandolFang-Regular.otf",
        "NotoSansCJK-Regular.ttc",
        "wqy-microhei.ttc",
    ),
    "HJFY_CJK_ITALIC": (
        "FandolKai-Regular.otf",
        "LXGWWenKai-Regular.ttf",
        "STKaiti.ttf",
        "Kaiti.ttc",
    ),
}

_CJK_SLOT_ENV_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "HJFY_CJK_SERIF": ("HJFY_CJK_SERIF", "HJFY_CJK_FONT"),
    "HJFY_CJK_SERIF_BOLD": ("HJFY_CJK_SERIF_BOLD", "HJFY_CJK_BOLD_FONT"),
    "HJFY_CJK_SANS": ("HJFY_CJK_SANS",),
    "HJFY_CJK_SANS_BOLD": ("HJFY_CJK_SANS_BOLD",),
    "HJFY_CJK_MONO": ("HJFY_CJK_MONO",),
    "HJFY_CJK_ITALIC": ("HJFY_CJK_ITALIC",),
}


_ALL_CJK_ENV_KEYS: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(
        alias for aliases in _CJK_SLOT_ENV_ALIASES.values() for alias in aliases
    )
)
_BIN_HASH_CACHE_MAX: Final = 32
_BIN_HASH_CACHE_LOCK: Final = threading.Lock()
_BIN_HASH_CACHE: dict[tuple[str, int, int], str] = {}

_FONT_CACHE_MAX: Final = 16
_FONT_CACHE_LOCK: Final = threading.Lock()
_FONT_CACHE: dict[tuple[str, tuple[tuple[str, str], ...]], dict[str, Path]] = {}


def _cjk_env_override_key() -> tuple[tuple[str, str], ...]:
    return tuple(
        (key, (os.environ.get(key) or "").strip()) for key in _ALL_CJK_ENV_KEYS
    )


def _file_sha256_short(path: Path) -> str:
    """按 ``(resolved_path, mtime_ns, size)`` 有界缓存的短 SHA-256（流式 ``sha256_file``）。"""
    try:
        resolved = path.resolve()
        st = resolved.stat()
    except OSError:
        return "000000000000"
    key = (str(resolved), st.st_mtime_ns, st.st_size)
    with _BIN_HASH_CACHE_LOCK:
        cached = _BIN_HASH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        digest = sha256_file(resolved)[:12]
    except OSError:
        return "000000000000"
    with _BIN_HASH_CACHE_LOCK:
        if len(_BIN_HASH_CACHE) >= _BIN_HASH_CACHE_MAX:
            _BIN_HASH_CACHE.pop(next(iter(_BIN_HASH_CACHE)))
        _BIN_HASH_CACHE[key] = digest
    return digest


def _font_search_roots() -> list[Path]:
    """宿主机与 TeX Live 字体搜索目录（按确定性优先级排序并去重）。"""
    roots: list[Path] = [
        Path("/usr/share/fonts/noto-cjk"),
        Path("/usr/share/fonts/opentype/noto"),
        Path("/usr/share/fonts/opentype/noto-cjk"),
        Path("/usr/share/fonts/OTF"),
        Path("/usr/share/fonts/wenquanyi"),
        Path("/usr/share/fonts/TTF"),
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".local" / "share" / "fonts",
        Path.home() / ".fonts",
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
    ]
    dist = _texmfdist()
    if dist:
        roots.append(Path(dist) / "fonts" / "opentype" / "public" / "fandol")
    roots.append(Path("/usr/share/texmf-dist/fonts/opentype/public/fandol"))
    texlive_root = Path("/usr/local/texlive")
    if texlive_root.is_dir():
        with contextlib.suppress(OSError):
            roots.extend(
                sorted(
                    texlive_root.glob("*/texmf-dist/fonts/opentype/public/fandol"),
                    reverse=True,
                )
            )
    return list(dict.fromkeys(roots))


_DEFAULT_FONT_SEARCH_ROOTS: Final = _font_search_roots


#: 繁体中文（TC）优先字形候选表：单语种繁中 OTF/TTF 严格排在多语种 .ttc 之前。
_CJK_SLOT_CANDIDATES_TC: Final[dict[str, tuple[str, ...]]] = {
    "HJFY_CJK_SERIF": (
        "NotoSerifCJKtc-Regular.otf",
        "SourceHanSerifTC-Regular.otf",
        "NotoSerifCJK-Regular.ttc",
    ),
    "HJFY_CJK_SERIF_BOLD": (
        "NotoSerifCJKtc-Bold.otf",
        "SourceHanSerifTC-Bold.otf",
        "NotoSerifCJK-Bold.ttc",
    ),
    "HJFY_CJK_SANS": (
        "NotoSansCJKtc-Regular.otf",
        "SourceHanSansTC-Regular.otf",
        "IBMPlexSansTC-Regular.ttf",
        "NotoSansCJK-Regular.ttc",
    ),
    "HJFY_CJK_SANS_BOLD": (
        "NotoSansCJKtc-Bold.otf",
        "SourceHanSansTC-Bold.otf",
        "IBMPlexSansTC-Bold.ttf",
        "NotoSansCJK-Bold.ttc",
    ),
    "HJFY_CJK_MONO": (
        "NotoSansMonoCJKtc-Regular.otf",
        "NotoSansCJK-Regular.ttc",
    ),
    "HJFY_CJK_ITALIC": (),
}


def _candidate_font_paths_for_slot(slot: str, *, cjk_lang: str = "SC") -> list[Path]:
    """返回指定字体槽位（如 ``HJFY_CJK_SANS``）的确定性候选路径表（字体名优先于目录顺序）。"""
    base = _CJK_SLOT_CANDIDATES.get(slot, ())
    if cjk_lang.strip().upper() == "TC":
        names = tuple(dict.fromkeys((*_CJK_SLOT_CANDIDATES_TC.get(slot, ()), *base)))
    else:
        names = base
    roots = _font_search_roots()
    return [r / n for n in names for r in roots]


def _env_font_path(*keys: str) -> Path | None:
    for key in keys:
        raw = (os.environ.get(key) or "").strip()
        if raw:
            p = Path(raw).expanduser()
            if p.is_file():
                return p.resolve()
    return None


class HjfyPdflatexEngine(_TeXLiveBase):
    r"""主力引擎 ``hjfy-pdflatex``：原生 pdfTeX + 透明 CJK + 引擎无关 ``\TLXCB``/``\TLXCE`` 锚点。"""

    name = "hjfy-pdflatex"
    family: EngineFamily = "pdftex"

    def __init__(  # noqa: PLR0913 -- 引擎构造配置旋钮
        self,
        binary: str | None = None,
        *,
        cjk_font: Path | None = None,
        cjk_bold_font: Path | None = None,
        cjk_scale: str = HJFY_CJK_DEFAULT_SCALE,
        cjk_lang: str | None = None,
        target_lang: str | None = None,
        halt_on_error: bool = True,
        texmfhome: Path | None = None,
        repository: str | None = None,
    ) -> None:
        """初始化 ``hjfy-pdflatex`` 引擎及可选中文字体路径/缩放/语言覆盖。"""
        super().__init__(
            binary=binary,
            halt_on_error=halt_on_error,
            texmfhome=texmfhome,
            repository=repository,
        )
        self.cjk_font = cjk_font
        self.cjk_bold_font = cjk_bold_font
        self.cjk_scale = cjk_scale
        self.target_lang = target_lang
        resolved_lang = (
            cjk_lang
            or (cjk_lang_for(target_lang) if target_lang is not None else None)
            or os.environ.get("HJFY_CJK_LANG")
            or HJFY_CJK_DEFAULT_LANG
        )
        self.cjk_lang = resolved_lang.strip() or HJFY_CJK_DEFAULT_LANG

    def detect(self) -> str | None:
        """探测顺序：ctor binary > ``resolve_tool('hjfy-pdflatex')``。"""
        return self.binary or resolve_tool("hjfy-pdflatex")

    def resolve_cjk_fonts(self) -> dict[str, Path]:
        """确定性解析全部 6 个 CJK 字体槽位 → ``{env_var: resolved_path}``。"""
        lang = self.cjk_lang.strip().upper() or HJFY_CJK_DEFAULT_LANG
        use_cache = _font_search_roots is _DEFAULT_FONT_SEARCH_ROOTS
        cache_key = (lang, _cjk_env_override_key())
        cached: dict[str, Path] | None = None
        if use_cache:
            with _FONT_CACHE_LOCK:
                cached = _FONT_CACHE.get(cache_key)
        if cached and all(p.is_file() for p in cached.values()):
            resolved = dict(cached)
        else:
            resolved = {}
            for slot in _CJK_SLOT_CANDIDATES:
                found = _env_font_path(*_CJK_SLOT_ENV_ALIASES[slot])
                if found is None:
                    found = next(
                        (
                            p.resolve()
                            for p in _candidate_font_paths_for_slot(
                                slot, cjk_lang=self.cjk_lang
                            )
                            if p.is_file()
                        ),
                        None,
                    )
                if found is not None:
                    resolved[slot] = found
            if use_cache and resolved:
                with _FONT_CACHE_LOCK:
                    if len(_FONT_CACHE) >= _FONT_CACHE_MAX:
                        _FONT_CACHE.pop(next(iter(_FONT_CACHE)))
                    _FONT_CACHE[cache_key] = dict(resolved)

        ctor_overrides: dict[str, Path | None] = {
            "HJFY_CJK_SERIF": self.cjk_font,
            "HJFY_CJK_SERIF_BOLD": self.cjk_bold_font,
        }
        for slot, override in ctor_overrides.items():
            if override is not None and override.is_file():
                resolved[slot] = override.resolve()
        return resolved

    def ensure_fmt(self, binary: str) -> Path:
        """沙箱外幂等预热 ``hjfy-pdflatex`` 的 ``pdflatex.fmt`` 格式文件。"""
        bin_path = Path(binary).resolve()
        bin_tag = _file_sha256_short(bin_path)
        dist = _texmfdist() or "unknown-tl"
        tl_tag = hashlib.sha256(dist.encode("utf-8")).hexdigest()[:8]
        base_cache = cache_root() / "hjfy-fmt"
        cache_dir = base_cache / f"{bin_tag}-{tl_tag}"
        target_fmt = cache_dir / "pdflatex.fmt"
        if target_fmt.is_file() and target_fmt.stat().st_size > 0:
            return cache_dir

        base_cache.mkdir(parents=True, exist_ok=True)
        lock_path = base_cache / ".fmt.lock"
        with contextlib.ExitStack() as stack:
            fh = stack.enter_context(lock_path.open("a+b"))
            with contextlib.suppress(ImportError, OSError):
                import fcntl  # noqa: PLC0415

                fcntl.flock(fh, fcntl.LOCK_EX)
                stack.callback(fcntl.flock, fh, fcntl.LOCK_UN)

            if target_fmt.is_file() and target_fmt.stat().st_size > 0:
                return cache_dir

            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_dir = Path(tempfile.mkdtemp(prefix=".fmt-build-", dir=base_cache))
            try:
                cmd = [
                    str(bin_path),
                    "-ini",
                    "-interaction=nonstopmode",
                    "-halt-on-error",
                    "-jobname=pdflatex",
                    "-progname=pdflatex",
                    "-etex",
                    f"-output-directory={tmp_dir}",
                    "*pdflatex.ini",
                ]
                rc, out_s, _sec, to = run_process(
                    cmd,
                    cwd=tmp_dir,
                    env=self._env({"HJFY_NO_AUTO_FMT": "1"}),
                    timeout=90.0,
                )
                built = tmp_dir / "pdflatex.fmt"
                if rc != 0 or to or not built.is_file() or built.stat().st_size == 0:
                    msg = f"hjfy-pdflatex fmt 预热失败 rc={rc} to={to}: {out_s[-400:]}"
                    raise RuntimeError(msg)
                built.replace(target_fmt)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        return cache_dir

    def _pre_compile(
        self, binary: str, wdir: Path, out: Path
    ) -> tuple[dict[str, str], list[Path]]:
        _ = (wdir, out)
        fmt_dir = self.ensure_fmt(binary)
        fonts = self.resolve_cjk_fonts()
        env: dict[str, str] = {
            "HJFY_NO_AUTO_FMT": "1",
            "HJFY_INTERNAL_SINGLE_PASS": "1",
            "TEXFORMATS": f"{fmt_dir}{os.pathsep}",
            "HJFY_CJK_SCALE": self.cjk_scale,
            "HJFY_CJK_LANG": self.cjk_lang,
        }
        extra_read: list[Path] = [fmt_dir]
        for env_key, font_path in fonts.items():
            env[env_key] = str(font_path)
            if font_path.parent not in extra_read:
                extra_read.append(font_path.parent)
        if "HJFY_CJK_SERIF" in fonts:
            env["HJFY_CJK_FONT"] = str(fonts["HJFY_CJK_SERIF"])
        if "HJFY_CJK_SERIF_BOLD" in fonts:
            env["HJFY_CJK_BOLD_FONT"] = str(fonts["HJFY_CJK_SERIF_BOLD"])
        return env, extra_read

    @staticmethod
    def _convert_ps_to_pdf(
        gs: str,
        root: Path,
        item: tuple[Path, Path, Path],
        *,
        env: dict[str, str],
        timeout_per_file: float,
    ) -> tuple[bool, str | None, Path]:
        src, dst, dst_key = item
        fd, tmp_name = tempfile.mkstemp(
            dir=src.parent, prefix=f".{src.stem}.", suffix=".pdf.tmp"
        )
        os.close(fd)
        tmp_pdf = Path(tmp_name)
        moved = False
        try:
            rc, _out_s, _sec, to = run_process(
                [
                    gs,
                    "-dSAFER",
                    "-dBATCH",
                    "-dNOPAUSE",
                    "-dEPSCrop",
                    "-sDEVICE=pdfwrite",
                    f"-sOutputFile={tmp_pdf}",
                    str(src),
                ],
                cwd=src.parent,
                env=env,
                timeout=timeout_per_file,
            )
            if rc == 0 and not to and tmp_pdf.is_file() and tmp_pdf.stat().st_size > 0:
                tmp_pdf.replace(dst)
                moved = True
                return True, None, dst_key
            return False, src.relative_to(root).as_posix(), dst_key
        except OSError:
            return False, src.relative_to(root).as_posix(), dst_key
        finally:
            if not moved:
                with contextlib.suppress(OSError):
                    tmp_pdf.unlink(missing_ok=True)

    @staticmethod
    def _collect_ps_candidates(
        root: Path,
    ) -> tuple[list[tuple[Path, Path, Path]], set[Path]]:
        """按目标 ``.pdf`` 去重收集待转换 EPS/PS 清单与已存在 PDF 集合。"""
        converted_stems: set[Path] = set()
        seen_dsts: set[Path] = set()
        candidates: list[tuple[Path, Path, Path]] = []
        for src in sorted(iter_project_files(root, _PS_CONVERT_EXTS)):
            dst = src.with_suffix(".pdf")
            dst_key = dst.resolve()
            # 按目标 .pdf 去重，防止同目录 fig.eps + fig.ps 并发竞争写同一输出
            if dst_key in seen_dsts:
                continue
            seen_dsts.add(dst_key)
            if dst.is_file() and dst.stat().st_size > 0:
                converted_stems.add(dst_key)
                continue
            candidates.append((src, dst, dst_key))
        return candidates, converted_stems

    def preconvert_eps_ps(
        self, root: Path, *, timeout_per_file: float = 30.0
    ) -> dict[str, object]:
        """沙箱外用宿主机 Ghostscript 预转工程内 ``.eps/.ps/.epsf/.epsi`` → 同目录 ``.pdf``。"""
        gs = find_tool("gs")
        if gs is None:
            log.warning("Ghostscript (gs) 缺席，跳过 EPS/PS 预转换")
            return {
                "skipped": "no_gs",
                "converted": 0,
                "failed": [],
                "rewritten_refs": 0,
            }
        candidates, converted_stems = self._collect_ps_candidates(root)
        gs_env = self._env(None)

        def _run(item: tuple[Path, Path, Path]) -> tuple[bool, str | None, Path]:
            return self._convert_ps_to_pdf(
                gs, root, item, env=gs_env, timeout_per_file=timeout_per_file
            )

        if len(candidates) <= 1:
            results = [_run(item) for item in candidates]
        else:
            max_workers = min(4, os.cpu_count() or 2)
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                results = list(pool.map(_run, candidates))

        converted = 0
        failed: list[str] = []
        for ok, err_rel, dst_key in results:
            if ok:
                converted += 1
                converted_stems.add(dst_key)
            elif err_rel is not None:
                failed.append(err_rel)

        rewritten_refs = self._strip_converted_ps_exts(root, converted_stems)
        return {
            "converted": converted,
            "failed": failed,
            "rewritten_refs": rewritten_refs,
        }

    @staticmethod
    def _matches_converted_pdf(
        root_res: Path,
        bases: tuple[Path, Path],
        ref_path: Path,
        converted_pdfs: set[Path],
    ) -> bool:
        if (
            ref_path.is_absolute()
            or ".." in ref_path.parts
            or ref_path.suffix.lower() not in PS_GRAPHIC_SUFFIXES
        ):
            return False
        for base_dir in bases:
            cand = safe_resolve((base_dir / ref_path).with_suffix(".pdf"))
            if (
                cand is not None
                and cand.is_relative_to(root_res)
                and safe_is_file(cand)
                and cand in converted_pdfs
            ):
                return True
        return False

    @classmethod
    def _strip_converted_ps_exts(cls, root: Path, converted_pdfs: set[Path]) -> int:
        if not converted_pdfs:
            return 0
        root_res = safe_resolve(root)
        if root_res is None:
            return 0
        rewritten = 0
        for tex_path in iter_project_files(root, {".tex", ".ltx", ".sty"}):
            text = read_tex_safe(tex_path)
            if text is None:
                continue
            vis = visible_tex(text)
            bases = (tex_path.parent, root)
            edits = [
                (m.start(1), m.end(1), raw_ref[: -len(ref_path.suffix)])
                for m in _INCGFX_PS_RX.finditer(vis)
                for raw_ref in (text[m.start(1) : m.end(1)],)
                for ref_path in (Path(raw_ref),)
                if cls._matches_converted_pdf(root_res, bases, ref_path, converted_pdfs)
            ]
            if edits:
                new_text = apply_edits(text, edits)
                if new_text != text:
                    with contextlib.suppress(OSError):
                        tex_path.write_text(new_text, encoding="utf-8", newline="")
                        rewritten += len(edits)
        return rewritten

    @staticmethod
    def _strip_xetex_opts(raw_opts: str) -> list[str]:
        """从逗号分隔选项串中剥除裸 ``xetex`` 驱动选项，并将 ``driver=xetex`` 改为 ``pdftex``。"""
        kept: list[str] = []
        for part in raw_opts.split(","):
            s = part.strip()
            if not s:
                continue
            if s.lower() == "xetex":
                continue
            kept.append(re.sub(r"\bxetex\b", "pdftex", s))
        return kept

    @classmethod
    def _xetex_driver_edits(cls, text: str) -> list[tuple[int, int, str]]:
        """在遮蔽视图上收集需要剥除或改写 ``xetex`` 驱动选项的区间编辑。"""
        vis = visible_tex(text)
        edits: list[tuple[int, int, str]] = []
        for m in _XETEX_DRIVER_RX.finditer(vis):
            if m.group("opts") is not None:
                raw_opts = text[m.start("opts") : m.end("opts")]
                kept = cls._strip_xetex_opts(raw_opts)
                if kept:
                    new_opts = ",".join(kept)
                    if new_opts != raw_opts:
                        edits.append((m.start("opts"), m.end("opts"), new_opts))
                else:
                    edits.append((m.start("bracket"), m.end("bracket"), ""))
            elif m.group("popts") is not None:
                raw_opts = text[m.start("popts") : m.end("popts")]
                new_opts = ",".join(cls._strip_xetex_opts(raw_opts))
                if new_opts != raw_opts:
                    edits.append((m.start("popts"), m.end("popts"), new_opts))
        return edits

    @classmethod
    def _replace_xetex_driver(cls, root: Path) -> int:
        n = 0
        for path in iter_project_files(root, {".tex", ".ltx", ".sty"}):
            text = read_tex_safe(path)
            if text is None or "xetex" not in text:
                continue
            edits = cls._xetex_driver_edits(text)
            if not edits:
                continue
            new_text = apply_edits(text, edits)
            if new_text != text:
                with contextlib.suppress(OSError):
                    path.write_text(new_text, encoding="utf-8", newline="")
                    n += 1
        return n

    def prepare(
        self,
        root: Path,
        main: str,
        *,
        expect_cjk: bool = True,
        target_lang: str | None = None,
    ) -> dict[str, object]:
        """``hjfy-pdflatex`` 极简 3 步准备：gs 预转 EPS + 按需轻量简/繁汉化（支持 1-hop 导言）+ 剥离 xetex 驱动。"""
        if target_lang is not None:
            self.target_lang = target_lang
            self.cjk_lang = cjk_lang_for(target_lang)
        info: dict[str, object] = {
            "eps_preconvert": self.preconvert_eps_ps(root),
            "xetex_driver_rewritten": self._replace_xetex_driver(root),
            "cjk_lang": self.cjk_lang,
        }
        main_path = root / main
        text = read_tex_safe(main_path)
        if expect_cjk:
            loc_block = hjfy_zh_localization(self.target_lang or self.cjk_lang)
            if text is None:
                info["zh_localization"] = "unreadable"
            elif _ZH_SENTINEL in text or loc_block.strip() in text:
                info["zh_localization"] = "already"
            else:
                status, target, new_text = _resolve_preamble_target(
                    root,
                    main_path,
                    text,
                    loc_block,
                    sentinel=_ZH_SENTINEL,
                )
                if status == "ready" and target is not None:
                    try:
                        target.write_text(new_text, encoding="utf-8", newline="")
                    except OSError:
                        info["zh_localization"] = "write-failed"
                    else:
                        info["zh_localization"] = "injected"
                        info["zh_localization_target"] = target.relative_to(
                            root
                        ).as_posix()
                else:
                    info["zh_localization"] = "no-bd" if status == "no-seam" else status
        else:
            info["zh_localization"] = "skipped"
        return info
