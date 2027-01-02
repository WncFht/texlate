"""TeX 混排代码、普通折行与已发布旧稿的回归样例。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from texlate.latex import parse_tex, reconstruct, validate_result, validate_translation
from texlate.latex.model import PhType
from texlate.latex.segmenter.surface import project_chunk_surface
from texlate.llm.engine.runner import XlatPipeline
from texlate.llm.protocol import hymt
from texlate.llm.validate import pair_feedback
from texlate.pipeline.tex.base import build_chunk_inputs, parse_base
from texlate.pipeline.tex.revision import load_revision, plan_rows, save_revision

if TYPE_CHECKING:
    from pathlib import Path


def test_inline_code_and_quoted_prose() -> None:
    src = (
        r"Read `get\_state(int x)` with write\_file() or \texttt{data/train\_v2}. "
        r"Then \texttt{Please continue the discussion.} and ``normal prose''."
    )
    scan = parse_tex(src)
    (c,) = scan.chunks
    assert c.placeholders == ["[[VERB_1]]", "[[VERB_2]]", "[[VERB_3]]"]
    assert "Please continue" in c.content
    assert "``normal prose''" in c.content
    assert "Please continue" in hymt.encode(c.content, "Chinese", retry=False)[0]
    assert not validate_result(scan)
    assert reconstruct(scan) == src
    zh = r"使用 [[VERB_2]] 或 [[VERB_3]] 读取 [[VERB_1]]。随后 \texttt{请继续讨论。}以及普通文本。"
    assert not pair_feedback(c.content, zh)
    assert r"`get\_state(int x)`" in reconstruct(scan, {c.id: zh})
    assert not validate_translation(c, zh.replace("[[VERB_2]]", "")).ok
    assert pair_feedback(c.content, zh.replace("[[VERB_2]]", ""))
    assert pair_feedback(
        c.content,
        zh.replace("请继续讨论。", "Please continue the discussion.")
        + " This is a very long English sentence that should have been translated in full.",
    )


def test_caption_wraps_and_required_spaces() -> None:
    src = "\\caption{Source layers vs.\\ greedy\n   selection for $x$ and \\ref{eq:test}.}"
    scan = parse_tex(src)
    (c,) = scan.chunks
    assert "greedy selection" in c.content
    assert [scan.ph_map[k] for k in c.placeholders] == ["\\ ", "$x$", r"\ref{eq:test}"]
    assert reconstruct(scan) == src
    assert pair_feedback(c.content, c.content.replace(c.placeholders[0], ""))
    assert pair_feedback(c.content, c.content.replace(c.placeholders[1], ""))
    assert pair_feedback(c.content, c.content.replace(c.placeholders[2], ""))


@pytest.mark.parametrize(
    "source",
    [
        "```c\nstatic unsigned long count = 12345;\n\nstatic const char buffer[12345678];\n```",
        "  lea rdi, [rel start]\n  lea rcx, [rel end]\n  sub rcx, rdi\n  rep stosb",
        r"\tcbset{foo/.style={bar,baz}}\newtcolorbox{foo}[1][]{width=\linewidth,colback=panelReason,#1}",
    ],
)
def test_pure_code_passes_through_byte_for_byte(source: str) -> None:
    scan = parse_tex(source)
    assert scan.chunks
    assert not validate_result(scan)
    scans = {"main.tex": scan}
    inputs = build_chunk_inputs(plan_rows(scans), scans)

    class NoRequests:
        async def translate(self, **_kwargs: object) -> str:
            pytest.fail("pure literal sent for translation")

    results = asyncio.run(XlatPipeline(NoRequests()).run(inputs))
    assert all(r.status == "ok" and r.attempts == 0 for r in results)
    assert (
        reconstruct(
            scan,
            {c.id: r.translation for c, r in zip(scan.chunks, results, strict=True)},
        )
        == source
    )


def test_inline_fences_and_unclosed_fence() -> None:
    src = "First execute this example:\n```sh\necho 'sample'\n```\nThen discuss the output."
    scan = parse_tex(src)
    assert "Then discuss" in scan.chunks[0].content
    assert "echo" not in scan.chunks[0].content
    assert reconstruct(scan) == src
    assert "```sh\necho 'sample'\n```" in reconstruct(
        scan, {c.id: c.content for c in scan.chunks}
    )
    broken = parse_tex(
        "```c\nAn example with no closing fence.\n\nThis entire paragraph should still be translated."
    )
    assert "entire paragraph" in broken.chunks[-1].content


def test_replay_uses_revision_v2_and_rejects_v1(tmp_path: Path) -> None:
    import json  # noqa: PLC0415

    from texlate.pipeline.tex.revision import RevisionMismatchError, _digest  # noqa: PLC0415

    base = tmp_path / "base"
    base.mkdir()
    src = r"Read the `train\_data` parameter and compare this result with the other samples."
    (base / "main.tex").write_text(src)
    scans = parse_base(base, "main.tex").scans
    rows = plan_rows(scans)
    for row in rows:
        row.update(status="fallback_orig", translation=row["src_text"])
    opts = {"base_dir": base, "main_rel": "main.tex", "target_lang": "zh-CN"}
    save_revision(tmp_path, scans, rows, prefix=None, parent_build_dir=None, **opts)
    replay = parse_base(base, "main.tex", prior_build_dir=tmp_path)
    restored, _ = load_revision(tmp_path, replay.scans, **opts)
    assert restored == rows
    assert "[[VERB_" in restored[0]["src_text"]
    doc = json.loads((tmp_path / "revision.json").read_text(encoding="utf-8"))
    assert doc["content"]["version"] == 2  # noqa: PLR2004
    doc["content"]["version"] = 1
    doc["id"] = _digest(doc["content"])
    (tmp_path / "revision.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(RevisionMismatchError, match="不一致"):
        load_revision(tmp_path, replay.scans, **opts)


def test_code_fields_do_not_swallow_tex_quotes_or_nested_bindings() -> None:
    src = (
        r"Compare the `hidden' approach with the `public' variant. "
        r"Use `call(\$x)` and props \{name, value,enabled?\} to report the result."
    )
    scan = parse_tex(src)
    (chunk,) = scan.chunks
    assert "approach with the `public'" in chunk.content
    assert [scan.ph_map[k] for k in chunk.placeholders] == [
        r"`call(\$x)`",
        r"\{name, value,enabled?\}",
    ]
    assert reconstruct(scan) == src
    assert not validate_result(scan)


def test_preserve_paragraphs_and_comment_termination() -> None:
    for body in (
        "First line.\n\nSecond paragraph.",
        "Actual comment%\nNext line.",
        "Before [[COMMENT_1]]\nAfter",
        "Before\\\\\nAfter",
    ):
        issued: list[str] = []

        def _issue(b: str, role: PhType = PhType.VERB, _log: list[str] = issued) -> str:
            _log.append(b)
            return f"[[{role.name}_{len(_log)}]]"

        got = project_chunk_surface(body, body, "para", issue=_issue)
        assert got == body
        assert issued == []


def test_indented_prose_is_not_a_program() -> None:
    src = "    \\small\\ttfamily\n    Original Question: \\{seed text\\}"
    scan = parse_tex(src)
    assert "Original Question" in scan.chunks[0].content


def test_code_lines_follow_group_scope_and_leave_descriptions_translatable() -> None:
    src = (
        r"Explain the output below. {\small\ttfamily"
        r"\\The tool is running in the workspace.\\tool-x --dry-run input.dat | count -n}"
        r" The following sentence describes the result."
    )
    scan = parse_tex(src)
    text = "".join(c.content for c in scan.chunks)
    assert "running in the workspace" in text
    assert "tool-x" not in text
    assert "following sentence" in text
    assert reconstruct(scan) == src
