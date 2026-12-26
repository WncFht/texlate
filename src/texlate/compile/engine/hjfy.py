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
from pathlib import Path
from typing import Final

from texlate.compile._docseams import _splice_before_document
from texlate.compile.engine.base import EngineFamily, _TeXLiveBase
from texlate.compile.mask import apply_edits, visible_tex
from texlate.compile.prepare import (
    PS_GRAPHIC_SUFFIXES,
    iter_project_files,
    read_tex_safe,
)
from texlate.compile.toolchain import resolve_tool
from texlate.core.fs import cache_root, safe_is_file, safe_resolve
from texlate.core.sandbox import _texmfdist, find_tool, run_process

log = logging.getLogger(__name__)

__all__ = [
    "HJFY_CJK_DEFAULT_LANG",
    "HJFY_CJK_DEFAULT_SCALE",
    "HJFY_ZH_LOCALIZATION",
    "HjfyPdflatexEngine",
]

HJFY_CJK_DEFAULT_SCALE: Final = "0.92"
HJFY_CJK_DEFAULT_LANG: Final = "SC"

HJFY_ZH_LOCALIZATION: Final[str] = r"""
% texlate: lightweight zh localization (hjfy-pdflatex, babel + cleveref safe)
\makeatletter
\def\tlx@zh@captions{%
  \ifdefined\abstractname\renewcommand\abstractname{摘要}\fi
  \ifdefined\contentsname\renewcommand\contentsname{目录}\fi
  \ifdefined\figurename\renewcommand\figurename{图}\fi
  \ifdefined\tablename\renewcommand\tablename{表}\fi
  \ifdefined\refname\renewcommand\refname{参考文献}\fi
  \ifdefined\bibname\renewcommand\bibname{参考文献}\fi
  \ifdefined\appendixname\renewcommand\appendixname{附录}\fi
  \ifdefined\listfigurename\renewcommand\listfigurename{插图目录}\fi
  \ifdefined\listtablename\renewcommand\listtablename{表格目录}\fi
}%
\def\tlx@zh@localize{%
  \tlx@zh@captions
  \@ifpackageloaded{babel}{%
    \ifdefined\addto
      \ifdefined\captionsenglish\addto\captionsenglish{\tlx@zh@captions}\fi
      \ifdefined\captionsamerican\addto\captionsamerican{\tlx@zh@captions}\fi
      \ifdefined\captionsUKenglish\addto\captionsUKenglish{\tlx@zh@captions}\fi
      \ifdefined\captionsUSenglish\addto\captionsUSenglish{\tlx@zh@captions}\fi
      \ifdefined\captionsbritish\addto\captionsbritish{\tlx@zh@captions}\fi
    \fi
  }{}%
  \@ifpackageloaded{cleveref}{%
    \ifdefined\crefname
      \crefname{figure}{图}{图}\Crefname{figure}{图}{图}%
      \crefname{table}{表}{表}\Crefname{table}{表}{表}%
      \crefname{section}{节}{节}\Crefname{section}{节}{节}%
      \crefname{subsection}{节}{节}\Crefname{subsection}{节}{节}%
      \crefname{equation}{式}{式}\Crefname{equation}{式}{式}%
      \crefname{appendix}{附录}{附录}\Crefname{appendix}{附录}{附录}%
      \crefname{theorem}{定理}{定理}\Crefname{theorem}{定理}{定理}%
      \crefname{lemma}{引理}{引理}\Crefname{lemma}{引理}{引理}%
      \crefname{proposition}{命题}{命题}\Crefname{proposition}{命题}{命题}%
      \crefname{corollary}{推论}{推论}\Crefname{corollary}{推论}{推论}%
      \crefname{definition}{定义}{定义}\Crefname{definition}{定义}{定义}%
      \crefname{algorithm}{算法}{算法}\Crefname{algorithm}{算法}{算法}%
    \fi
  }{}%
}%
\ifdefined\AddToHook
  \AddToHook{begindocument/end}{\tlx@zh@localize}%
\else
  \AtBeginDocument{\tlx@zh@localize}%
\fi
\makeatother
"""

_ZH_SENTINEL: Final = "TeXlateHjfyZh"
_PS_CONVERT_EXTS: Final[frozenset[str]] = frozenset({".eps", ".ps", ".epsf", ".epsi"})
_INCGFX_PS_RX: Final = re.compile(
    r"\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)*\{([^{}\n]+?\.(?:eps|ps|epsf|epsi))\}",
    re.IGNORECASE,
)
_XETEX_DRIVER_RX: Final = re.compile(
    r"(\\usepackage|\\RequirePackage)\s*\[([^\]]*\bxetex\b[^\]]*)\]"
)

#: 6 个 CJK 字体环境变量槽位的候选文件名表（优先开源高质量简中字体，兜底 TeX Live Fandol）。
_CJK_SLOT_CANDIDATES: Final[dict[str, tuple[str, ...]]] = {
    "HJFY_CJK_SERIF": (
        "NotoSerifCJKsc-Regular.otf",
        "NotoSerifCJK-Regular.ttc",
        "FandolSong-Regular.otf",
        "SourceHanSerifSC-Regular.otf",
        "Songti.ttc",
        "STSong.ttf",
        "SimSun.ttf",
    ),
    "HJFY_CJK_SERIF_BOLD": (
        "NotoSerifCJKsc-Bold.otf",
        "NotoSerifCJK-Bold.ttc",
        "FandolSong-Bold.otf",
        "SourceHanSerifSC-Bold.otf",
    ),
    "HJFY_CJK_SANS": (
        "NotoSansCJKsc-Regular.otf",
        "NotoSansCJK-Regular.ttc",
        "FandolHei-Regular.otf",
        "SourceHanSansSC-Regular.otf",
        "wqy-zenhei.ttc",
        "wqy-microhei.ttc",
        "PingFang.ttc",
        "STHeiti Medium.ttc",
    ),
    "HJFY_CJK_SANS_BOLD": (
        "NotoSansCJKsc-Bold.otf",
        "NotoSansCJK-Bold.ttc",
        "FandolHei-Bold.otf",
        "SourceHanSansSC-Bold.otf",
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
        "Kaiti.ttc",
        "STKaiti.ttf",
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


def _file_sha256_short(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
    except OSError:
        return "000000000000"
    return h.hexdigest()[:12]


def _font_search_roots() -> list[Path]:
    """宿主机与 TeX Live 字体搜索目录（按确定性优先级排序）。"""
    roots: list[Path] = [
        Path("/usr/share/fonts/noto-cjk"),
        Path("/usr/share/fonts/opentype/noto"),
        Path("/usr/share/fonts/opentype/noto-cjk"),
        Path("/usr/share/fonts/wenquanyi"),
        Path("/usr/share/fonts/TTF"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".local" / "share" / "fonts",
        Path.home() / ".fonts",
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
    ]
    dist = _texmfdist()
    if dist:
        roots.append(Path(dist) / "fonts" / "opentype" / "public" / "fandol")
    return roots


def _candidate_font_paths_for_slot(slot: str) -> list[Path]:
    """返回指定字体槽位（如 ``HJFY_CJK_SANS``）的确定性候选路径表（字体名优先于目录顺序）。"""
    names = _CJK_SLOT_CANDIDATES.get(slot, ())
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
        self.cjk_lang = (
            cjk_lang or os.environ.get("HJFY_CJK_LANG") or HJFY_CJK_DEFAULT_LANG
        ).strip() or HJFY_CJK_DEFAULT_LANG

    def detect(self) -> str | None:
        """探测顺序：ctor binary > ``resolve_tool('hjfy-pdflatex')``。"""
        return self.binary or resolve_tool("hjfy-pdflatex")

    def resolve_cjk_fonts(self) -> dict[str, Path]:
        """确定性解析全部 6 个 CJK 字体槽位 → ``{env_var: resolved_path}``。"""
        ctor_overrides: dict[str, Path | None] = {
            "HJFY_CJK_SERIF": self.cjk_font,
            "HJFY_CJK_SERIF_BOLD": self.cjk_bold_font,
        }
        resolved: dict[str, Path] = {}
        for slot in _CJK_SLOT_CANDIDATES:
            override = ctor_overrides.get(slot)
            found: Path | None = (
                override.resolve() if (override and override.is_file()) else None
            )
            if found is None:
                found = _env_font_path(*_CJK_SLOT_ENV_ALIASES[slot])
            if found is None:
                found = next(
                    (
                        p.resolve()
                        for p in _candidate_font_paths_for_slot(slot)
                        if p.is_file()
                    ),
                    None,
                )
            if found is not None:
                resolved[slot] = found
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
        converted = 0
        failed: list[str] = []
        converted_stems: set[Path] = set()
        for src in sorted(iter_project_files(root, _PS_CONVERT_EXTS)):
            dst = src.with_suffix(".pdf")
            if dst.is_file() and dst.stat().st_size > 0:
                converted_stems.add(dst.resolve())
                continue
            fd, tmp_name = tempfile.mkstemp(
                dir=src.parent, prefix=f".{src.stem}.", suffix=".pdf.tmp"
            )
            os.close(fd)
            tmp_pdf = Path(tmp_name)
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
                    env=self._env(None),
                    timeout=timeout_per_file,
                )
                if (
                    rc == 0
                    and not to
                    and tmp_pdf.is_file()
                    and tmp_pdf.stat().st_size > 0
                ):
                    tmp_pdf.replace(dst)
                    converted += 1
                    converted_stems.add(dst.resolve())
                else:
                    tmp_pdf.unlink(missing_ok=True)
                    failed.append(src.relative_to(root).as_posix())
            except OSError:
                tmp_pdf.unlink(missing_ok=True)
                failed.append(src.relative_to(root).as_posix())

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
    def _replace_xetex_driver(root: Path) -> int:
        n = 0
        for path in iter_project_files(root, {".tex", ".ltx", ".sty"}):
            text = read_tex_safe(path)
            if text is None or "xetex" not in text:
                continue
            vis = visible_tex(text)
            edits: list[tuple[int, int, str]] = []
            for m in _XETEX_DRIVER_RX.finditer(vis):
                opts = text[m.start(2) : m.end(2)]
                new_opts = re.sub(r"\bxetex\b", "pdftex", opts)
                if new_opts != opts:
                    edits.append((m.start(2), m.end(2), new_opts))
            if edits:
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
    ) -> dict[str, object]:
        """``hjfy-pdflatex`` 极简 3 步准备：gs 预转 EPS + 按需轻量汉化 + 替换 xetex 驱动。"""
        info: dict[str, object] = {
            "eps_preconvert": self.preconvert_eps_ps(root),
            "xetex_driver_rewritten": self._replace_xetex_driver(root),
        }
        main_path = root / main
        text = read_tex_safe(main_path)
        if expect_cjk:
            if (
                text is not None
                and _ZH_SENTINEL not in text
                and HJFY_ZH_LOCALIZATION.strip() not in text
            ):
                new_text = _splice_before_document(
                    text, HJFY_ZH_LOCALIZATION, sentinel=_ZH_SENTINEL
                )
                if new_text != text:
                    with contextlib.suppress(OSError):
                        main_path.write_text(new_text, encoding="utf-8", newline="")
                        info["zh_localization"] = "injected"
                else:
                    info["zh_localization"] = "no-bd"
            else:
                info["zh_localization"] = "already"
        else:
            info["zh_localization"] = "skipped"
        return info
