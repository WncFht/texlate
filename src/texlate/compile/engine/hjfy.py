r"""主力引擎 ``HjfyPdflatexEngine``（原生 pdfTeX + 透明 CJK）。"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Final

from texlate.compile.engine.base import EngineFamily, _TeXLiveBase
from texlate.compile.project.graph import ProjectGraph
from texlate.compile.project.graphics import preconvert_eps_ps
from texlate.compile.project.preamble import Anchor, PreamblePatcher
from texlate.compile.project.prepare import (
    iter_project_files,
    read_tex_safe,
    rewrite_driver_options,
)
from texlate.compile.toolchain import resolve_tool
from texlate.core.fs import cache_root, sha256_file
from texlate.core.sandbox import _texmfdist, run_process

log = logging.getLogger(__name__)

__all__ = [
    "HJFY_CJK_DEFAULT_LANG",
    "HJFY_CJK_DEFAULT_SCALE",
    "HJFY_ZH_LOCALIZATION",
    "HJFY_ZH_TW_LOCALIZATION",
    "HjfyPdflatexEngine",
    "cjk_lang_for",
    "hjfy_zh_localization",
    "preconvert_eps_ps",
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
_XETEX_DROP: Final[frozenset[str]] = frozenset({"xetex"})
_XETEX_WORD_RX: Final = re.compile(r"\bxetex\b")

# 单语种 OTF/TTF 须排在 .ttc 前（hjfy-pdflatex 固定取 face 0）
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


def _cjk_env_override_key() -> tuple[tuple[str, str], ...]:
    return tuple(
        (key, (os.environ.get(key) or "").strip()) for key in _ALL_CJK_ENV_KEYS
    )


@lru_cache(maxsize=32)
def _sha256_short_cached(resolved: str, mtime_ns: int, size: int) -> str:
    _ = (mtime_ns, size)
    return sha256_file(Path(resolved))[:12]


def _file_sha256_short(path: Path) -> str:
    """按 ``(resolved_path, mtime_ns, size)`` 经 ``lru_cache`` 缓存短 SHA-256。"""
    try:
        resolved = path.resolve()
        st = resolved.stat()
        return _sha256_short_cached(str(resolved), st.st_mtime_ns, st.st_size)
    except OSError:
        return "000000000000"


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


class _NoFontsError(Exception):
    """避免 ``lru_cache`` 缓存空字体结果。"""


@lru_cache(maxsize=16)
def _resolve_cjk_fonts_cached(
    lang: str, env_key: tuple[tuple[str, str], ...]
) -> tuple[tuple[str, Path], ...]:
    env_map = dict(env_key)
    out: list[tuple[str, Path]] = []
    for slot in _CJK_SLOT_CANDIDATES:
        found: Path | None = None
        for alias in _CJK_SLOT_ENV_ALIASES[slot]:
            raw = env_map.get(alias, "")
            if raw:
                p = Path(raw).expanduser()
                if p.is_file():
                    found = p.resolve()
                    break
        if found is None:
            found = next(
                (
                    p.resolve()
                    for p in _candidate_font_paths_for_slot(slot, cjk_lang=lang)
                    if p.is_file()
                ),
                None,
            )
        if found is not None:
            out.append((slot, found))
    if not out:
        raise _NoFontsError
    return tuple(out)


class HjfyPdflatexEngine(_TeXLiveBase):
    r"""主力引擎 ``hjfy-pdflatex``：原生 pdfTeX + 透明 CJK + ``geomap v2`` ``\pdfsavepos`` 锚点。"""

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
        env_key = _cjk_env_override_key()
        try:
            if use_cache:
                items = _resolve_cjk_fonts_cached(lang, env_key)
                if not all(p.is_file() for _slot, p in items):
                    _resolve_cjk_fonts_cached.cache_clear()
                    items = _resolve_cjk_fonts_cached(lang, env_key)
            else:
                items = _resolve_cjk_fonts_cached.__wrapped__(lang, env_key)
        except _NoFontsError:
            items = ()
        resolved = dict(items)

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
                import fcntl  # noqa: PLC0415 -- 仅 POSIX 可用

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
                    env=self.env({"HJFY_NO_AUTO_FMT": "1"}),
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

    def preconvert_eps_ps(
        self, root: Path, *, timeout_per_file: float = 30.0
    ) -> dict[str, object]:
        """沙箱外用宿主机 Ghostscript 预转工程内 ``.eps/.ps/.epsf/.epsi`` → 同目录 ``.pdf``。"""
        return preconvert_eps_ps(
            root, env=self.env(None), timeout_per_file=timeout_per_file
        )

    @staticmethod
    def _replace_xetex_driver(root: Path) -> int:
        n = 0
        for path in iter_project_files(root, {".tex", ".ltx", ".sty"}):
            text = read_tex_safe(path)
            if text is None or "xetex" not in text:
                continue
            new_text, count = rewrite_driver_options(
                text,
                drop=_XETEX_DROP,
                replace_fn=lambda tok: _XETEX_WORD_RX.sub("pdftex", tok),
                include_loadclass=True,
            )
            if count and new_text != text:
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
        if expect_cjk:
            loc_block = hjfy_zh_localization(self.target_lang or self.cjk_lang)
            patcher = PreamblePatcher(ProjectGraph(root, root / main))
            pr = patcher.inject_preamble(
                loc_block,
                anchor=Anchor.BEFORE_DOCUMENT,
                sentinel=_ZH_SENTINEL,
            )
            if pr.applied and pr.target_rel is not None:
                info["zh_localization"] = "injected"
                info["zh_localization_target"] = pr.target_rel
            else:
                info["zh_localization"] = (
                    "no-bd" if pr.status == "no-seam" else pr.status
                )
        else:
            info["zh_localization"] = "skipped"
        return info
