"""DOM 回填与独立离线构建回归。"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pytest
from bs4 import BeautifulSoup

from texlate.arxiv.html import editable_html, parse_arxiv_html
from texlate.pipeline import oxide
from texlate.pipeline.html import emit_html_artifacts, html_chunk_rows
from texlate.pipeline.oxide_projection import project_frozen

if TYPE_CHECKING:
    from pathlib import Path


def test_projection_only_changes_original_text_nodes(tmp_path: Path) -> None:
    src = tmp_path / "original.html"
    raw = """<article class="ltx_document">
    <div id="host" class="ltx_para"><p>Before <math onclick="bad()"><mi>a</mi></math> after.</p>
    <ol><li><div id="child" class="ltx_para">Item <a href="#host">1</a> ends.</div></li></ol>
    </div><p class="ltx_p">Style <em>here</em>.</p>
    <p class="ltx_p">Fixed <code>x</code> text.</p>
    <p class="ltx_p">A <math>B</math> C <math>D</math> E.</p>
    <p class="ltx_p">Note <span class="ltx_note"><sup class="ltx_note_mark">1</sup><span class="ltx_note_content">Footnote.</span></span> end.</p>
    </article>"""
    src.write_text(raw, encoding="utf-8")
    rows = html_chunk_rows(parse_arxiv_html(raw))
    for row in rows:
        row.update(status="ok", translation=row["src_text"])
    same = emit_html_artifacts(src, tmp_path / "identity", rows, arxiv_id="1234.56789")
    assert same["en_html"].read_bytes() == same["zh_html"].read_bytes()
    for row, text in zip(
        rows,
        [
            "前 <img src=x> & [[MATH_1]] 后。",
            "条目 [[REF_2]] 结尾。",
            "样式",
            "固定 [[CMD_3]] 文字。",
            "甲 [[MATH_5]] 乙 [[MATH_4]] 丙",
            "注 [[NOTE_6]] 完。",
            "脚注。",
        ],
        strict=True,
    ):
        row["translation"] = text
    out = emit_html_artifacts(src, tmp_path / "translated", rows, arxiv_id="1234.56789")
    zh = BeautifulSoup(out["zh_html"].read_text(encoding="utf-8"), "lxml")
    assert zh.select_one("#host p").text == "前 <img src=x> & a 后。"
    assert not zh.select("img, [onclick]")
    assert zh.select_one("ol #child a")["href"] == "#host"
    assert zh.select_one("ol #child").text == "条目 1 结尾。"
    assert zh.em.text == "here"
    assert zh.code.text == "x"
    assert "固定" in zh.text
    assert "A B C D E." in zh.text
    assert zh.select_one(".ltx_note_content").text == "脚注。"
    assert zh.select_one(".ltx_note_mark").text == "1"
    chunks = json.loads(out["dual_json"].read_bytes())["chunks"]
    assert [r["projection"] for r in chunks] == [
        "applied",
        "applied",
        "ambiguous_boundary",
        "applied",
        "marker_mismatch",
        "applied",
        "applied",
    ]


def test_oxide_uses_matching_objects_only(tmp_path: Path) -> None:
    raw = """<article class="ltx_document"><p class="ltx_p">Check <math display="inline"><annotation encoding="application/x-tex">x</annotation></math> in <a href="#p" data-sourcepos="0:1:21-0:1:21">1</a>.</p></article>"""
    source = tmp_path / "main.tex"
    source.write_text(r"Check $x$ in \ref{p}.", encoding="utf-8")
    row = {
        "en": "Check [[MATH_32]] in [[REF_33]].",
        "zh": "核对 [[MATH_32]] 见 [[REF_33]]。",
        "ph": {"[[MATH_32]]": "$x$", "[[REF_33]]": r"\ref{p}"},
        "kind": "para",
        "src_file": "main.tex",
        "chunk_id": "tex-1",
        "status": "ok",
    }
    files = {"main.tex": source}
    soup, targets = editable_html(raw)
    assert project_frozen(targets, files, [row, row])[0]["status"] == "ambiguous"
    assert (
        project_frozen(targets, files, [{**row, "zh": "缺少标记"}])[0]["status"]
        == "unsupported_translation"
    )
    assert (
        project_frozen(targets, files, [{**row, "status": "fault"}])[0]["status"]
        == "undelivered"
    )
    assert project_frozen(targets, files, [row])[0]["status"] == "applied"
    assert soup.p.text == "核对 x 见 1。"
    _, targets = editable_html(raw.replace(">x<", ">y<"))
    assert project_frozen(targets, files, [row])[0]["status"] == "no_match"
    _, targets = editable_html(raw.replace(":21", ":22"))
    assert project_frozen(targets, files, [row])[0]["status"] == "unsupported_object"


def test_offline_artifacts_are_separate_and_self_contained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "base"
    source.mkdir()
    (source / "main.tex").write_text("Test.", encoding="utf-8")
    dual = tmp_path / "dual.json"
    dual.write_text(
        json.dumps(
            {
                "version": 1,
                "chunks": [
                    {
                        "en": "Test.",
                        "zh": "测试。",
                        "kind": "para",
                        "src_file": "main.tex",
                        "chunk_id": "a",
                        "status": "ok",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "html"

    def convert(_source: Path, _main: str, raw: Path, _binary: str) -> None:
        (raw / "index.html").write_text(
            """<html><head><base href="https://bad.example/"><link rel="stylesheet" href="foo.css"></head>
        <body><article class="ltx_document"><p class="ltx_p">Test.</p>
        <object data="image.svg"></object><img src="../dual.json"/>
        <svg><foreignObject><math><mi>x</mi></math><script>bad()</script></foreignObject></svg>
        </article></body></html>""",
            encoding="utf-8",
        )
        (raw / "image.svg").write_text("<svg/>", encoding="utf-8")

    monkeypatch.setattr(oxide, "_convert", convert)
    report = oxide.build_oxide(source, main="main.tex", dual=dual, out=out)
    assert report["coverage"]["applied"] == report["coverage"]["body_total"] == 1
    assert report["structure"]["math"] == 1
    assert [r["status"] for r in report["assets"]] == ["embedded", "omitted"]
    page = (out / "zh.html").read_text(encoding="utf-8")
    assert "测试。" in page
    assert "data:image/svg+xml;base64," in page
    assert not any(
        x in page
        for x in ("<script", "<object", "<base", "../dual", "arxiv.org", "foo.css")
    )
    assert (
        json.loads((out / "manifest.json").read_bytes())["coverage"]
        == report["coverage"]
    )
    with pytest.raises(ValueError, match="新目录"):
        oxide.build_oxide(source, main="main.tex", dual=dual, out=out)
    with pytest.raises(ValueError, match="主文件"):
        oxide.build_oxide(source, main="../main.tex", dual=dual, out=tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_oxide_leading_label_needs_both_tex_and_dom_boundaries(tmp_path: Path) -> None:
    source = tmp_path / "main.tex"
    source.write_text(r"\textbf{Efficiency.} Save 50\% of time.", encoding="utf-8")
    row = {
        "en": source.read_text(encoding="utf-8"),
        "zh": r"\textbf{效率。} 节省 50\% 的时间。",
        "kind": "para",
        "src_file": "main.tex",
        "chunk_id": "a",
        "status": "ok",
    }
    raw = """<article class="ltx_document"><p class="ltx_p"><span class="ltx_font_bold">Efficiency.</span> Save 50% of time.</p></article>"""
    files = {"main.tex": source}
    for markup, translation in [
        (raw.replace("ltx_font_bold", "ltx_font_italic"), row["zh"]),
        (raw, "效率。 节省 50% 的时间。"),
    ]:
        soup, targets = editable_html(markup)
        assert (
            project_frozen(targets, files, [{**row, "zh": translation}])[0]["status"]
            == "ambiguous_boundary"
        )
        assert soup.p.text == "Efficiency. Save 50% of time."
    soup, targets = editable_html(raw)
    assert project_frozen(targets, files, [row])[0]["status"] == "applied"
    assert soup.span.text == "效率。"
    assert soup.p.text == "效率。 节省 50% 的时间。"


@pytest.mark.skipif(
    sys.platform != "linux", reason="oxide 沙箱依赖 Linux bwrap/prlimit"
)
def test_oxide_convert_uses_core_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from texlate.core import sandbox as sb  # noqa: PLC0415

    fake_bin = tmp_path / "latexml_oxide"
    fake_bin.write_bytes(b"bin")
    source = tmp_path / "src"
    source.mkdir()
    raw = tmp_path / "raw"
    raw.mkdir()

    monkeypatch.setattr(
        oxide,
        "find_tool",
        lambda name: str(fake_bin) if name == "latexml_oxide" else None,
    )
    monkeypatch.setattr(oxide, "sha256_file", lambda _p: oxide._SHA)  # noqa: SLF001
    monkeypatch.setattr(sb, "_bwrap_capable", lambda: True)
    monkeypatch.setattr(
        sb,
        "find_tool",
        lambda name: f"/fake/{name}" if name in {"bwrap", "prlimit"} else None,
    )
    seen: dict[str, object] = {}

    def _fake_run(cmd: list[str], **kwargs: object) -> tuple[int, str, float, bool]:
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return 0, "", 0.01, False

    monkeypatch.setattr(oxide, "run_process", _fake_run)
    oxide._convert(source, "main.tex", raw, "latexml_oxide")  # noqa: SLF001
    cmd = seen["cmd"]
    assert isinstance(cmd, list)
    assert cmd[:4] == [
        "/fake/prlimit",
        f"--as={sb._RLIMIT_AS_BYTES}",  # noqa: SLF001
        "--fsize=67108864",
        "--",
    ]
    assert cmd[4] == "/fake/bwrap"
    assert "--unshare-all" in cmd
    assert "--clearenv" in cmd
    assert "--new-session" in cmd
    assert seen["kwargs"]["merge_stderr"] is False  # type: ignore[index]

    monkeypatch.setattr(oxide, "isolated_bwrap_wrap", lambda *_a, **_k: None)
    with pytest.raises(RuntimeError, match="bwrap"):
        oxide._convert(source, "main.tex", raw, "latexml_oxide")  # noqa: SLF001
