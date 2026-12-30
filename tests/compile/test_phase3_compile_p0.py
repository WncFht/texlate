r"""Phase 3 Track 1（Compile / Align 侧）P0 回归与高 ROI 增强单测。

覆盖：
- P0 #2：``route_project`` 引擎条件分支剥离 + 主文档依赖闭包（不误锁双引擎模板与未引用 ``.sty``）；
- P0 #4：``DIRTY_FIRST_CATEGORIES`` 单源统一、``baseline_missing_chars`` 净增缺字门控、
  G3 字体槽已装载下的 CJK 缺字回退、首轮零错无 rerun 时跳过冗余编译；
- P0 #5：``docorder.py`` 免疫注释 ``\documentclass``/``\input``、``stream.py`` ``with pymupdf.open``
  资源关闭且保留 ``_font_cache_ctx``、``assemble.py`` ``is_cjk_cp`` 与唯一非孤儿 BDC 信任；
- P0 #6：``pgf library`` 识别与安装、``_run_biber_all`` 沙箱 + ``bcf.parent``、
  ``hjfy`` 1-hop 导言注入 / ``\documentclass[xetex]`` & ``\PassOptionsToPackage`` / ``zh-TW``；
- 高 ROI 增强与清理：``HJFY_ZH_LOCALIZATION`` 新增标签、被动 ``soul_cjk_shim``、
  ``layout.py`` 死函数移除与 ``__all__`` 清理。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Self

import pytest

from texlate.compile import latex209
from texlate.compile.align import assemble, docorder, stream
from texlate.compile.engine import (
    HJFY_ZH_LOCALIZATION,
    HJFY_ZH_TW_LOCALIZATION,
    CompRes,
    HjfyPdflatexEngine,
    prepare_build,
    route_project,
)
from texlate.compile.fix import fixloop, ops_bib, ops_fs
from texlate.compile.fix import helpers as fix_helpers
from texlate.compile.fix.gates import hjfy_missing_glyph_fallback
from texlate.compile.fix.slotrev import table as slotrev_table
from texlate.compile.fix.types import FixContext
from texlate.compile.log import judge, taxonomy
from texlate.compile.log.texlog import parse_log_text
from texlate.compile.project import layout

if TYPE_CHECKING:
    from collections.abc import Callable


class _StubEngine:
    """可编程最小引擎桩。"""

    family = "pdftex"
    caps: frozenset[str] = frozenset()

    def __init__(
        self,
        handler: Callable[[Path, str, int], CompRes],
        *,
        fonts: dict[str, Path] | None = None,
    ) -> None:
        self.name = "hjfy-pdflatex"
        self._handler = handler
        self._fonts = fonts
        self.round_n = 0
        self.installed_names: list[str] = []

    def detect(self) -> str:
        return "/fake/hjfy-pdflatex"

    def resolve_cjk_fonts(self) -> dict[str, Path]:
        return dict(self._fonts or {})

    def prepare(
        self, root: Path, main: str, *, expect_cjk: bool = True
    ) -> dict[str, object]:
        _ = (root, main, expect_cjk)
        return {}

    def compile(self, wdir: Path, main: str, **_kw: object) -> CompRes:
        self.round_n += 1
        return self._handler(wdir, main, self.round_n)

    def probe_file(self, fname: str, *, cwd: Path | None = None) -> str | None:
        _ = cwd
        return f"/texmf/{fname}" if fname in self.installed_names else None

    def install_file(self, fname: str, *, font_related: bool = False) -> bool:
        _ = font_related
        self.installed_names.append(fname)
        return True

    def rebuild_fontmaps(self) -> bool:
        return True

    def filemap(self, fname: str) -> list[str]:
        _ = fname
        return []


# ---------------------------------------------------------------- P0 #2: route_project


@pytest.mark.parametrize(
    "guarded_block",
    [
        "\\ifxetex\n  \\RequirePackage{fontspec}\n\\else\n  \\usepackage[utf8]{inputenc}\n\\fi\n",
        "\\ifluatex\n  \\usepackage{unicode-math}\n\\fi\n",
        "\\ifXeTeX\n  \\setmainfont{Times New Roman}\n\\fi\n",
        "\\ifLuaTeX\n  \\usepackage{fontspec}\n\\fi\n",
        "\\ifPDFTeX\n  \\usepackage[utf8]{inputenc}\n\\else\n  \\usepackage{fontspec}\n\\fi\n",
        "\\ifpdftex\n  \\usepackage[T1]{fontenc}\n\\else\n  \\RequirePackage{xeCJK}\n\\fi\n",
        "\\ifpdf\n  \\usepackage[T1]{fontenc}\n\\else\n  \\usepackage{fontspec}\n\\fi\n",
        "\\ifxetex\n  \\iftoggle{foo}{a}{b}\n  \\usepackage{fontspec}\n\\fi\n",
        "\\ifxetex\n  \\if\\relax a\\fi\n  \\usepackage{fontspec}\n\\fi\n",
        "\\sys_if_engine_xetex:T { \\RequirePackage{fontspec} }\n",
        "\\sys_if_engine_pdftex:TF { \\usepackage[utf8]{inputenc} } { \\RequirePackage{fontspec} }\n",
    ],
)
def test_route_project_ignores_guarded_unicode_packages(
    tmp_path: Path, guarded_block: str
) -> None:
    """条件保护下的 ``fontspec``/``unicode-math`` 不误锁到 ``xelatex``。"""
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n"
        + guarded_block
        + "\\begin{document}\nHello.\n\\end{document}\n",
        encoding="utf-8",
    )
    dec = route_project(tmp_path)
    assert dec.engines == ("hjfy-pdflatex", "xelatex")
    assert dec.requires_xetex is False


def test_route_project_closure_only_ignores_unreferenced_sty_and_catches_reachable(
    tmp_path: Path,
) -> None:
    """未引用的散落 ``.sty`` 不误锁；可达 ``\\input`` 与本地 ``.cls`` 的无条件 ``fontspec`` 正常命中。"""
    # 未引用 bundled sty 含 fontspec → 忽略
    proj1 = tmp_path / "unreferenced"
    proj1.mkdir()
    (proj1 / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    (proj1 / "unused_template.sty").write_text(
        "\\RequirePackage{fontspec}\n", encoding="utf-8"
    )
    dec1 = route_project(proj1)
    assert dec1.engines == ("hjfy-pdflatex", "xelatex")
    assert dec1.requires_xetex is False

    # 本地被加载的 dualcls.cls 含 \ifxetex 保护的 fontspec → 忽略
    proj2 = tmp_path / "dualcls"
    proj2.mkdir()
    (proj2 / "dualcls.cls").write_text(
        "\\LoadClass{article}\n\\ifxetex\\RequirePackage{fontspec}\\fi\n",
        encoding="utf-8",
    )
    (proj2 / "main.tex").write_text(
        "\\documentclass{dualcls}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    dec2 = route_project(proj2)
    assert dec2.engines == ("hjfy-pdflatex", "xelatex")
    assert dec2.requires_xetex is False

    # 可达 \input{preamble} 含无条件 unicode-math → 路由到 xelatex
    proj3 = tmp_path / "reachable"
    proj3.mkdir()
    (proj3 / "preamble.tex").write_text(
        "\\usepackage{unicode-math}\n", encoding="utf-8"
    )
    (proj3 / "main.tex").write_text(
        "\\documentclass{article}\n\\input{preamble}\n"
        "\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    dec3 = route_project(proj3, main_rel="main.tex")
    assert dec3.engines == ("xelatex",)
    assert dec3.requires_xetex is True


# ---------------------------------------------------------------- P0 #4: judge & fixloop & G3


def test_dirty_first_categories_single_source() -> None:
    """``judge``/``fixloop``/``taxonomy`` 共享唯一 ``DIRTY_FIRST_CATEGORIES``。"""
    assert judge.DIRTY_FIRST_CATEGORIES is taxonomy.DIRTY_FIRST_CATEGORIES
    assert fixloop.DIRTY_FIRST_CATEGORIES is taxonomy.DIRTY_FIRST_CATEGORIES
    for cat in ("undefined_cs", "fontspec_missing", "missing_pfb", "latex209"):
        assert cat in judge.DIRTY_FIRST_CATEGORIES


def test_judge_and_g3_baseline_missing_chars_and_cjk_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """仅门控净增缺字（``misschar_gate > baseline_missing_chars``），并允许已载字体下的净增 CJK 缺字触发 G3。"""
    pdf = tmp_path / "main.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% ok\n")
    log_cjk_miss = (
        "Missing character: There is no 𠀀 (U+20000) in font FandolSong!\n"
        "Missing character: There is no 𠀁 (U+20001) in font FandolSong!\n"
        "Output written on main.pdf (1 page).\n"
    )
    pl = parse_log_text(log_cjk_miss)
    assert pl.warnings.misschar_gate == 2  # noqa: PLR2004
    assert pl.warnings.cjk_missing == 2  # noqa: PLR2004

    res = CompRes(
        engine="hjfy-pdflatex",
        ok=True,
        pdf=pdf,
        pdf_bytes=pdf.stat().st_size,
        parsed_log=pl,
        rc=0,
    )
    monkeypatch.setattr(judge, "pdf_text_stats", lambda _p: (120, 0))

    # 基线已有 2 个缺字 → 净增为 0，应判 clean
    v_exempt = judge.judge_compile(res, expect_cjk=True, baseline_missing_chars=2)
    assert v_exempt.status == "clean", v_exempt

    # 基线仅 1 个缺字 → 净增 1 个缺字，应判 partial
    v_net = judge.judge_compile(res, expect_cjk=True, baseline_missing_chars=1)
    assert v_net.status == "partial"
    assert any("missing_character×1" in r for r in v_net.reasons), v_net.reasons

    # G3：基线 2 → 不回退；基线 1 且字体槽已载 → 回退 xelatex
    eng = _StubEngine(
        lambda _w, _m, _n: res,
        fonts={"HJFY_CJK_SERIF": tmp_path / "FandolSong.otf"},
    )
    ctx_exempt = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
        last_log=pl,
        baseline_missing_chars=2,
    )
    assert hjfy_missing_glyph_fallback(ctx_exempt, eng, None).applied is False

    ctx_net = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
        last_log=pl,
        baseline_missing_chars=1,
    )
    g3 = hjfy_missing_glyph_fallback(ctx_net, eng, None)
    assert g3.applied is True
    assert g3.fallback_engine == "xelatex"


def test_fixloop_skips_redundant_final_pass_on_clean_round1(tmp_path: Path) -> None:
    """首轮零错且无 rerun/未定义引用/bib 提示时跳过冗余终编，有 rerun 提示时仍补跑。"""
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )

    def _clean_no_rerun(wdir: Path, main: str, _rnd: int) -> CompRes:
        pdf = wdir / Path(main).with_suffix(".pdf").name
        pdf.write_bytes(b"%PDF-1.4\n% ok\n")
        return CompRes(
            engine="hjfy-pdflatex",
            ok=True,
            pdf=pdf,
            pdf_bytes=pdf.stat().st_size,
            parsed_log=parse_log_text("Output written on main.pdf (1 page).\n"),
            rc=0,
        )

    eng1 = _StubEngine(_clean_no_rerun)
    out1 = fixloop.run_fixloop(tmp_path, eng1, main_rel="main.tex")
    assert out1.verdict == "clean"
    assert eng1.round_n == 1

    def _clean_needs_rerun(wdir: Path, main: str, _rnd: int) -> CompRes:
        pdf = wdir / Path(main).with_suffix(".pdf").name
        pdf.write_bytes(b"%PDF-1.4\n% ok\n")
        return CompRes(
            engine="hjfy-pdflatex",
            ok=True,
            pdf=pdf,
            pdf_bytes=pdf.stat().st_size,
            log_text="LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n",
            parsed_log=parse_log_text(
                "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n"
            ),
            rc=0,
        )

    eng2 = _StubEngine(_clean_needs_rerun)
    out2 = fixloop.run_fixloop(tmp_path, eng2, main_rel="main.tex")
    assert out2.verdict == "clean"
    assert eng2.round_n == 2  # noqa: PLR2004

    # 空 .toc 仍跳过终编；非空 .toc 与 .out 必须触发第 2 趟
    empty_toc = tmp_path / "empty_toc"
    empty_toc.mkdir()
    (empty_toc / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
        encoding="utf-8",
    )
    (empty_toc / "main.toc").write_text("", encoding="utf-8")
    eng_empty = _StubEngine(_clean_no_rerun)
    assert (
        fixloop.run_fixloop(empty_toc, eng_empty, main_rel="main.tex").verdict
        == "clean"
    )
    assert eng_empty.round_n == 1

    for ext in (".toc", ".out"):
        sc_dir = tmp_path / f"sidecar_{ext.lstrip('.')}"
        sc_dir.mkdir()
        (sc_dir / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
            encoding="utf-8",
        )
        (sc_dir / f"main{ext}").write_text(
            "\\contentsline {section}{Intro}{1}\n", encoding="utf-8"
        )
        eng_sc = _StubEngine(_clean_no_rerun)
        assert (
            fixloop.run_fixloop(sc_dir, eng_sc, main_rel="main.tex").verdict == "clean"
        )
        assert eng_sc.round_n == 2, ext  # noqa: PLR2004


# ---------------------------------------------------------------- P0 #5: align


def test_docorder_ignores_commented_docclass_and_input(tmp_path: Path) -> None:
    """``docorder._doc_order`` 使用 ``find_main_tex`` + ``mask_tex``，不被注释欺骗。"""
    base = tmp_path / "base"
    base.mkdir()
    # decoy 仅含注释掉的 \documentclass
    (base / "a_decoy.tex").write_text(
        "% \\documentclass{article}\n% \\input{z_last}\nJust a fragment.\n",
        encoding="utf-8",
    )
    (base / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "% \\input{z_last}\n"
        "\\input{b_first}\n"
        "\\input{z_last}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    (base / "b_first.tex").write_text("First section body.\n", encoding="utf-8")
    (base / "z_last.tex").write_text("Last section body.\n", encoding="utf-8")

    chunks = [
        {"seq": 0, "src_file": "z_last.tex"},
        {"seq": 1, "src_file": "b_first.tex"},
    ]
    order = docorder._doc_order(tmp_path, chunks)  # noqa: SLF001
    # b_first 必须排在 z_last 前面（注释掉的 % \input{z_last} 被屏蔽）
    assert order[1] < order[0]


def test_stream_text_layer_closes_pymupdf_doc_and_keeps_font_cache_ctx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_text_layer_impl`` 通过上下文管理器关闭 MuPDF 文档，且 ``_font_cache_ctx`` 保持完整。"""
    import pymupdf  # noqa: PLC0415

    closed = {"entered": False, "exited": False}

    class _FakeDoc:
        page_count = 0

        def __enter__(self) -> Self:
            closed["entered"] = True
            return self

        def __exit__(self, *_a: object) -> None:
            closed["exited"] = True

    pdf_path = tmp_path / "dummy.pdf"
    pdf_path.write_bytes(b"%PDF-dummy")

    def fake_open(path_str: str) -> _FakeDoc:
        assert path_str == str(pdf_path)
        return _FakeDoc()

    monkeypatch.setattr(pymupdf, "open", fake_open)
    s, bounds, dims, _marked, _geom = stream._text_layer_impl(  # noqa: SLF001
        pdf_path, scan_tlxc=False
    )
    assert s == ""
    assert bounds == []
    assert dims == []
    assert closed == {"entered": True, "exited": True}
    assert callable(stream._font_cache_ctx)  # noqa: SLF001


def test_assemble_mark_trusted_unique_math_heavy_and_cjk_ext_a() -> None:
    """唯一非 replay 且 ``chars >= _ORPHAN_CHARS`` 的 BDC 在数学密集块直接可信；``_nd_unmatchable`` 认 CJK 扩 A。"""
    marks = {
        0: [
            {
                "page": 1,
                "fraction": 0.95,  # 即使在页底区，唯一实标仍直接信任
                "x": 0.1,
                "chars": 12,
                "text": "xy1234",  # 数学符号稀释，与针覆盖低
            }
        ]
    }
    nd_map = {0: "完全不同的纯汉字长句子测试内容"}
    trusted, _gidx = assemble._mark_trusted(  # noqa: SLF001
        marks, nd_map, "xy1234", [(0, 1, 0.95, 0.1, 0.5)], n_needles=1
    )
    assert 0 in trusted
    assert trusted[0]["page"] == 1
    # CJK 扩 A（U+3400）由 is_cjk_cp 正确识别
    assert assemble._nd_unmatchable("\u3400" * 6, starved=True) is True  # noqa: SLF001


# ---------------------------------------------------------------- P0 #6: fixops & hjfy


def test_pgf_library_taxonomy_and_install_op(tmp_path: Path) -> None:
    """``did not find the pgf library 'X'`` 正确归类 ``missing_file`` 并触发 ``pgf_library_install``。"""
    log = "! Package pgf Error: I did not find the pgf library 'shapes.arrows'.\nl.5\n"
    pl = parse_log_text(log)
    cat, pay = taxonomy.classify_parsed_log(pl)
    assert cat == "missing_file"
    assert pay == "shapes.arrows"

    ctx = FixContext(
        wdir=tmp_path,
        main_rel="main.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
        err_cat=cat,
        err_pay=pay,
        err_head=pl.first_error.head if pl.first_error else "",
        err_ctx=pl.first_error.ctx_text if pl.first_error else "",
    )
    eng = _StubEngine(lambda _w, _m, _n: CompRes(engine="hjfy-pdflatex"))
    out = ops_fs.pgf_library_install(ctx, eng, pay)
    assert out.applied is True
    assert "pgflibraryshapes.arrows.code.tex" in eng.installed_names


def test_run_biber_all_uses_bcf_parent_and_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_run_biber_all`` 经共享 ``run_biber`` 以 ``cwd=bcf.parent`` + ``sandbox=True`` + ``BIBINPUTS`` 执行 ``biber``。"""
    import texlate.compile.engine.base as engine_base  # noqa: PLC0415

    sub = tmp_path / "chapters"
    sub.mkdir()
    (sub / "paper.bcf").write_text("<bcf:controlfile/>", encoding="utf-8")

    captured: dict[str, object] = {}

    def _fake_sandbox(argv: list[str], **kw: object) -> tuple[list[str], str]:
        captured["sandbox"] = kw.get("enabled")
        captured["root"] = kw.get("root")
        captured["out"] = kw.get("out")
        captured["extra_rw"] = kw.get("extra_rw")
        return argv, "bwrap"

    def _fake_run_process(
        cmd: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        **_kw: object,
    ) -> tuple[int, str, float, bool]:
        captured["cmd"] = cmd
        captured["cwd"] = cwd
        captured["env"] = env
        return 0, "", 0.01, False

    monkeypatch.setattr(ops_bib, "find_tool", lambda _n: "/usr/bin/biber")
    monkeypatch.setattr(engine_base, "find_tool", lambda _n: "/usr/bin/biber")
    monkeypatch.setattr(engine_base, "_apply_sandbox", _fake_sandbox)
    monkeypatch.setattr(engine_base, "run_process", _fake_run_process)

    ctx = FixContext(
        wdir=tmp_path,
        main_rel="chapters/paper.tex",
        engine_name="hjfy-pdflatex",
        engine_family="pdftex",
    )
    from types import SimpleNamespace  # noqa: PLC0415

    texmf = tmp_path / "texmf"
    eng_stub = SimpleNamespace(
        texmfhome=texmf,
        env=lambda: {"TEXMFHOME": str(texmf), "CUSTOM_FLAG": "1"},
    )
    res = ops_bib._run_biber_all(ctx, eng_stub)  # type: ignore[arg-type]  # noqa: SLF001
    assert res.applied is True
    assert captured["cmd"] == ["/usr/bin/biber", "paper"]
    assert captured["cwd"] == sub
    assert captured["sandbox"] is True
    assert captured["extra_rw"] == [texmf]
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["TEXMFHOME"] == str(texmf)
    assert env["CUSTOM_FLAG"] == "1"
    assert str(sub) in env["BIBINPUTS"]
    assert str(tmp_path) in env["BIBINPUTS"]
    assert fix_helpers.run_tool_in_wdir is not None


def test_hjfy_1hop_preamble_xetex_driver_and_zh_tw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``hjfy`` 支持 1-hop 导言注入、剥 ``\\documentclass[xetex]``/``\\PassOptionsToPackage``、以及 ``zh-TW``。"""
    monkeypatch.setattr("texlate.compile.engine.hjfy.find_tool", lambda _n: None)

    # 1. 1-hop preamble + xetex driver stripping + zh-TW
    d_tw = tmp_path / "tw_1hop"
    d_tw.mkdir()
    (d_tw / "preamble.tex").write_text(
        "\\PassOptionsToPackage{xetex,colorlinks}{hyperref}\n"
        "\\documentclass[12pt,xetex]{article}\n"
        "\\usepackage[xetex]{graphicx}\n",
        encoding="utf-8",
    )
    (d_tw / "body.tex").write_text(
        "\\begin{document}\n繁體中文測試\n\\end{document}\n",
        encoding="utf-8",
    )
    (d_tw / "main.tex").write_text(
        "\\input{preamble}\n\\input{body}\n",
        encoding="utf-8",
    )

    out_tw = prepare_build(
        d_tw,
        "main.tex",
        "hjfy-pdflatex",
        expect_cjk=True,
        apply_layout=False,
        target_lang="zh-TW",
    )
    prep_tw = out_tw["prepare"]
    assert isinstance(prep_tw, dict)
    assert prep_tw["cjk_lang"] == "TC"
    assert prep_tw["zh_localization"] == "injected"
    assert prep_tw["zh_localization_target"] == "preamble.tex"

    pre_text = (d_tw / "preamble.tex").read_text(encoding="utf-8")
    assert "xetex" not in pre_text
    assert "\\PassOptionsToPackage{colorlinks}{hyperref}" in pre_text
    assert "\\documentclass[12pt]{article}" in pre_text
    assert "\\usepackage{graphicx}" in pre_text
    # 繁体标签均存在且受 \@ifundefined 守卫
    for label in ("證明", "演算法", "程式碼清單", "目錄", "附錄"):
        assert label in pre_text

    # 2. zh-CN 默认 SC 与新增简体标签
    eng_sc = HjfyPdflatexEngine()
    assert eng_sc.cjk_lang == "SC"
    for macro, label in (
        ("proofname", "证明"),
        ("algorithmcfname", "算法"),
        ("lstlistingname", "代码清单"),
        ("chaptername", "章"),
    ):
        assert (
            f"\\@ifundefined{{{macro}}}{{}}{{\\def\\{macro}{{{label}}}}}"
            in HJFY_ZH_LOCALIZATION
        )
    assert (
        "\\@ifundefined{proofname}{}{\\def\\proofname{證明}}" in HJFY_ZH_TW_LOCALIZATION
    )
    assert (
        "\\@ifundefined{algorithmcfname}{}{\\def\\algorithmcfname{演算法}}"
        in HJFY_ZH_TW_LOCALIZATION
    )
    assert (
        "\\@ifundefined{lstlistingname}{}{\\def\\lstlistingname{程式碼清單}}"
        in HJFY_ZH_TW_LOCALIZATION
    )


def test_hjfy_single_script_otf_beats_multiscript_ttc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug A 回归：单语种 SC/TC OTF/TTF 严格优先于多语种 ``.ttc``（避免 index 0 日文字形）。"""
    import texlate.compile.engine.hjfy as hjfy_mod  # noqa: PLC0415

    # 1) 模拟目录中同时存在 .ttc 与单语种 OTF/TTF（SC 与 TC）
    font_dir = tmp_path / "fonts"
    font_dir.mkdir()
    for name in (
        "NotoSerifCJK-Regular.ttc",
        "NotoSerifCJK-Bold.ttc",
        "NotoSansCJK-Regular.ttc",
        "NotoSansCJK-Bold.ttc",
        "FandolSong-Regular.otf",
        "FandolSong-Bold.otf",
        "FandolHei-Regular.otf",
        "FandolHei-Bold.otf",
        "LXGWWenKaiMono-Regular.ttf",
        "FandolKai-Regular.otf",
        "NotoSerifCJKtc-Regular.otf",
        "NotoSerifCJKtc-Bold.otf",
        "NotoSansCJKtc-Regular.otf",
        "NotoSansCJKtc-Bold.otf",
        "NotoSansMonoCJKtc-Regular.otf",
    ):
        (font_dir / name).write_bytes(b"FONT")

    for env_key in (
        "HJFY_CJK_SERIF",
        "HJFY_CJK_FONT",
        "HJFY_CJK_SERIF_BOLD",
        "HJFY_CJK_BOLD_FONT",
        "HJFY_CJK_SANS",
        "HJFY_CJK_SANS_BOLD",
        "HJFY_CJK_MONO",
        "HJFY_CJK_ITALIC",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr(hjfy_mod, "_font_search_roots", lambda: [font_dir])

    sc_fonts = HjfyPdflatexEngine(cjk_lang="SC").resolve_cjk_fonts()
    assert sc_fonts["HJFY_CJK_SERIF"].name == "FandolSong-Regular.otf"
    assert sc_fonts["HJFY_CJK_SERIF_BOLD"].name == "FandolSong-Bold.otf"
    assert sc_fonts["HJFY_CJK_SANS"].name == "FandolHei-Regular.otf"
    assert sc_fonts["HJFY_CJK_SANS_BOLD"].name == "FandolHei-Bold.otf"
    assert sc_fonts["HJFY_CJK_MONO"].name == "LXGWWenKaiMono-Regular.ttf"
    assert sc_fonts["HJFY_CJK_ITALIC"].name == "FandolKai-Regular.otf"
    assert not any(p.suffix == ".ttc" for p in sc_fonts.values())

    tc_fonts = HjfyPdflatexEngine(cjk_lang="TC").resolve_cjk_fonts()
    assert tc_fonts["HJFY_CJK_SERIF"].name == "NotoSerifCJKtc-Regular.otf"
    assert tc_fonts["HJFY_CJK_SERIF_BOLD"].name == "NotoSerifCJKtc-Bold.otf"
    assert tc_fonts["HJFY_CJK_SANS"].name == "NotoSansCJKtc-Regular.otf"
    assert tc_fonts["HJFY_CJK_SANS_BOLD"].name == "NotoSansCJKtc-Bold.otf"
    assert tc_fonts["HJFY_CJK_MONO"].name == "NotoSansMonoCJKtc-Regular.otf"
    assert not any(p.suffix == ".ttc" for p in tc_fonts.values())

    # 2) 还原真实宿主机解析：若存在 Fandol，6 槽不得回落到 .ttc
    monkeypatch.undo()
    real_fonts = HjfyPdflatexEngine(cjk_lang="SC").resolve_cjk_fonts()
    if Path(
        "/usr/share/texmf-dist/fonts/opentype/public/fandol/FandolSong-Regular.otf"
    ).is_file():
        assert real_fonts["HJFY_CJK_SERIF"].suffix != ".ttc"
        assert real_fonts["HJFY_CJK_SERIF_BOLD"].suffix != ".ttc"
        assert real_fonts["HJFY_CJK_SANS"].suffix != ".ttc"
        assert real_fonts["HJFY_CJK_SANS_BOLD"].suffix != ".ttc"
        assert real_fonts["HJFY_CJK_MONO"].suffix != ".ttc"
        assert real_fonts["HJFY_CJK_ITALIC"].suffix != ".ttc"


def test_hjfy_zh_localization_cleveref_formats(tmp_path: Path) -> None:
    """Bug B 回归：SC/TC ``cleveref`` 使用自然的 ``第#1节`` / ``第#1章`` 格式并可通过实编。"""
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    # SC 常量断言（\def 体内双写 ##）
    assert r"\crefformat{section}{第##2##1##3节}" in HJFY_ZH_LOCALIZATION
    assert r"\Crefformat{section}{第##2##1##3节}" in HJFY_ZH_LOCALIZATION
    assert (
        r"\crefrangeformat{section}{第##3##1##4--##5##2##6节}" in HJFY_ZH_LOCALIZATION
    )
    assert (
        r"\crefmultiformat{section}{第##2##1##3节}{与第##2##1##3节}{、第##2##1##3节}{及第##2##1##3节}"
        in HJFY_ZH_LOCALIZATION
    )
    assert r"\crefformat{chapter}{第##2##1##3章}" in HJFY_ZH_LOCALIZATION
    assert r"\Crefformat{chapter}{第##2##1##3章}" in HJFY_ZH_LOCALIZATION
    assert (
        r"\crefrangeformat{chapter}{第##3##1##4--##5##2##6章}" in HJFY_ZH_LOCALIZATION
    )
    assert (
        r"\crefmultiformat{chapter}{第##2##1##3章}{与第##2##1##3章}{、第##2##1##3章}{及第##2##1##3章}"
        in HJFY_ZH_LOCALIZATION
    )
    assert r"\crefname{remark}{注}{注}" in HJFY_ZH_LOCALIZATION

    # TC 常量断言
    assert r"\crefformat{section}{第##2##1##3節}" in HJFY_ZH_TW_LOCALIZATION
    assert r"\Crefformat{section}{第##2##1##3節}" in HJFY_ZH_TW_LOCALIZATION
    assert (
        r"\crefrangeformat{section}{第##3##1##4--##5##2##6節}"
        in HJFY_ZH_TW_LOCALIZATION
    )
    assert (
        r"\crefmultiformat{section}{第##2##1##3節}{與第##2##1##3節}{、第##2##1##3節}{及第##2##1##3節}"
        in HJFY_ZH_TW_LOCALIZATION
    )
    assert r"\crefformat{chapter}{第##2##1##3章}" in HJFY_ZH_TW_LOCALIZATION
    assert r"\Crefformat{chapter}{第##2##1##3章}" in HJFY_ZH_TW_LOCALIZATION
    assert (
        r"\crefrangeformat{chapter}{第##3##1##4--##5##2##6章}"
        in HJFY_ZH_TW_LOCALIZATION
    )
    assert (
        r"\crefmultiformat{chapter}{第##2##1##3章}{與第##2##1##3章}{、第##2##1##3章}{及第##2##1##3章}"
        in HJFY_ZH_TW_LOCALIZATION
    )
    assert r"\crefname{remark}{註}{註}" in HJFY_ZH_TW_LOCALIZATION

    # 若宿主机装有 hjfy-pdflatex 与 pdftotext，则实编验证 cleveref + hyperref 零报错
    eng = HjfyPdflatexEngine()
    binary = eng.detect()
    pdftotext_bin = shutil.which("pdftotext")
    if not binary or not pdftotext_bin:
        return
    tex = (
        "\\documentclass{article}\n"
        "\\usepackage{hyperref}\n"
        "\\usepackage{cleveref}\n"
        f"{HJFY_ZH_LOCALIZATION}\n"
        "\\begin{document}\n"
        "\\section{导言}\\label{sec:a}\n"
        "\\subsection{子节}\\label{sec:sub}\n"
        "\\section{方法}\\label{sec:b}\n"
        "参见\\cref{sec:a}、\\Cref{sec:sub}与\\cref{sec:a,sec:b}。\n"
        "\\end{document}\n"
    )
    (tmp_path / "main.tex").write_text(tex, encoding="utf-8")
    res = eng.compile(tmp_path, "main.tex", passes=2, timeout=60.0)
    assert res.ok, res.log_text[-1000:]
    assert res.pdf is not None
    txt = subprocess.check_output(  # noqa: S603
        [pdftotext_bin, str(res.pdf), "-"], text=True, timeout=15
    )
    assert "第1节" in txt
    assert "第1.1节" in txt
    assert "第1节与第2节" in txt
    assert "节 1" not in txt


# ---------------------------------------------------------------- 高 ROI: soul_cjk_shim & 清理


def test_soul_cjk_shim_triggers_only_on_soul_err(tmp_path: Path) -> None:
    """被动规则 ``soul_cjk_shim`` 仅在 ``soul_err`` 时触发并安全重定义 ``\\hl/\\ul/\\st/\\so``。"""
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\usepackage{soul}\n"
        "\\begin{document}\n\\hl{中文高亮}\n\\end{document}\n",
        encoding="utf-8",
    )

    def _handler(wdir: Path, main: str, _rnd: int) -> CompRes:
        txt = (wdir / main).read_text(encoding="utf-8")
        if "TeXlateSoulCjkShim" in txt:
            pdf = wdir / Path(main).with_suffix(".pdf").name
            pdf.write_bytes(b"%PDF-1.4\n% ok\n")
            return CompRes(
                engine="hjfy-pdflatex",
                ok=True,
                pdf=pdf,
                pdf_bytes=pdf.stat().st_size,
                parsed_log=parse_log_text("Output written on main.pdf (1 page).\n"),
                rc=0,
            )
        return CompRes(
            engine="hjfy-pdflatex",
            ok=False,
            parsed_log=parse_log_text(
                "! Package soul Error: Reconstruction failed.\nl.3 \\hl{中文高亮}\n"
            ),
            rc=1,
        )

    eng = _StubEngine(_handler)
    out = fixloop.run_fixloop(tmp_path, eng, main_rel="main.tex")
    assert out.verdict == "clean"
    assert any(a["rule"] == "soul_cjk_shim" for a in out.actions)
    patched = (tmp_path / "main.tex").read_text(encoding="utf-8")
    for cmd in ("\\hl", "\\ul", "\\st", "\\so"):
        assert f"\\DeclareRobustCommand{{{cmd}}}[1]{{#1}}" in patched


def test_dead_code_and_all_exports_cleaned() -> None:
    """死函数已移除，``__all__`` 不再导出标准库模块或类型别名。"""
    assert not hasattr(layout, "inject_float_sizing")
    assert not hasattr(layout, "relax_float_specs")
    assert hasattr(layout, "relax_float_specs_text")

    for bad in ("re", "shutil", "subprocess", "Final", "NamedTuple"):
        assert bad not in latex209.__all__
    assert "re" not in slotrev_table.__all__


def test_float_wrapfloats_upgrades_stationary_placements_and_preserves_wrapping(
    tmp_path: Path,
) -> None:
    """``float_wrapfloats`` 将小写 ``{r/l/i/o}`` 升为浮动 ``{R/L/I/O}``，不降级且跳过注释/verbatim。"""
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{wrapfigure}{r}{0.41\\linewidth}A\\end{wrapfigure}\n"
        "\\begin{wrapfigure}[12]{l}[4pt]{0.4\\linewidth}B\\end{wrapfigure}\n"
        "\\begin{wraptable}{i}{0.3\\linewidth}C\\end{wraptable}\n"
        "\\begin{wrapfloat}{figure}[8]{o}{0.3\\linewidth}D\\end{wrapfloat}\n"
        "\\begin{wrapfigure}{R}{0.4\\linewidth}E\\end{wrapfigure}\n"
        "% \\begin{wrapfigure}{r}{0.4\\linewidth}commented\\end{wrapfigure}\n"
        "\\begin{verbatim}\\begin{wrapfigure}{l}{0.4\\linewidth}v\\end{wrapfigure}\\end{verbatim}\n"
        "\\end{document}\n"
    )
    out, count = layout.float_wrapfloats_text(src)
    assert count == 4  # noqa: PLR2004
    assert "\\begin{wrapfigure}{R}{0.41\\linewidth}A" in out
    assert "\\begin{wrapfigure}[12]{L}[4pt]{0.4\\linewidth}B" in out
    assert "\\begin{wraptable}{I}{0.3\\linewidth}C" in out
    assert "\\begin{wrapfloat}{figure}[8]{O}{0.3\\linewidth}D" in out
    assert "\\begin{wrapfigure}{R}{0.4\\linewidth}E" in out
    assert "% \\begin{wrapfigure}{r}{0.4\\linewidth}commented" in out
    assert "\\begin{verbatim}\\begin{wrapfigure}{l}{0.4\\linewidth}v" in out
    # 幂等性
    out2, count2 = layout.float_wrapfloats_text(out)
    assert count2 == 0
    assert out2 == out

    # apply_shared_layout 在 hjfy-pdflatex 路径下启用 float_wrapfloats 而非 demote
    (tmp_path / "main.tex").write_text(src, encoding="utf-8")
    info = layout.apply_shared_layout(
        tmp_path, "main.tex", expect_cjk=True, engine_family="hjfy-pdflatex"
    )
    assert info["wrapfloats_floated"] == 4  # noqa: PLR2004
    assert "wrapfloats_demoted" not in info
    disk = (tmp_path / "main.tex").read_text(encoding="utf-8")
    assert "\\begin{wrapfigure}{R}{0.41\\linewidth}A" in disk
