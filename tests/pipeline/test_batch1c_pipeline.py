"""批次 1C 管线回归测试：已知环境过滤与 logfix 剥锚/缓存校验。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from texlate.latex import parse_tex, reconstruct
from texlate.pipeline.config import chunk_db_id
from texlate.pipeline.tex.base import collect_blocked_env_cids
from texlate.pipeline.tex.logfix import LogAttr, chunk_spans

if TYPE_CHECKING:
    from pathlib import Path


class _RejectAllEnvJudge:
    """记录调用次数并对收到的所有环境一律返回 ``false``。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def translate(self, *, user: str, **_kw: object) -> str:
        self.calls.append(user)
        names = [
            line.removeprefix("\\begin{").removesuffix("}")
            for line in user.splitlines()
            if line.startswith("\\begin{")
        ]
        return json.dumps(dict.fromkeys(names, False))


@pytest.mark.asyncio
async def test_collect_blocked_env_cids_skips_known_envs() -> None:
    """标准环境（含 ``figure*``/``table*``/``tabular``/``abstract`` 及宏定义环境）不送入 LLM。"""
    src = (
        "\\documentclass{article}\n"
        "\\newtheorem{mythm}{Theorem}\n"
        "\\begin{document}\n"
        "\\begin{abstract}This abstract sentence is long enough to translate.\\end{abstract}\n"
        "\\begin{figure*}\\caption{Figure caption prose long enough here.}\\end{figure*}\n"
        "\\begin{table*}\\caption{Table caption prose long enough here.}\\begin{tabular}{l}\n"
        "Table cell prose sentence long enough to translate \\\\\n"
        "\\end{tabular}\\end{table*}\n"
        "\\begin{mythm}User theorem body sentence long enough to translate.\\end{mythm}\n"
        "\\begin{myweirddataenv}x=1 y=2 z=3 data block payload text here\\end{myweirddataenv}\n"
        "\\end{document}\n"
    )
    res = parse_tex(src)
    tr = _RejectAllEnvJudge()
    blocked = await collect_blocked_env_cids({"main.tex": res}, tr)  # type: ignore[arg-type]
    assert len(tr.calls) == 1
    assert "myweirddataenv" in tr.calls[0]
    for known in ("abstract", "figure*", "table*", "tabular", "mythm"):
        assert f"\\begin{{{known}}}" not in tr.calls[0]
    blocked_envs = {
        c.env
        for c in res.chunks
        if chunk_db_id("main.tex", c.span.start, c.span.end) in blocked
    }
    assert blocked_envs == {"myweirddataenv"}


def test_chunk_spans_bidirectional_anchor_mapping() -> None:
    """盘上有锚而重建无锚（``mark_seq0=None``）时仍准确回映原偏移，反向亦然。"""
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "First sentence with $x = 1$. Second sentence stays in same chunk.\n\n"
        "Another paragraph with enough words for chunking cleanly.\n"
        "\\end{document}\n"
    )
    res = parse_tex(src)
    trans = {
        0: "第一句含公式 [[MATH_1]]。第二句同块。",
        1: "另一段足够长的中文译文。",
    }
    disk_marked = reconstruct(res, trans, mark_seq0=0, math_id_start=1)
    assert r"\TlxMB{1}" in disk_marked
    spans = chunk_spans(disk_marked, res, trans)
    assert spans[0] is not None
    assert spans[1] is not None
    assert r"\TlxMB{1}" in disk_marked[spans[0][0] : spans[0][1]]
    assert "第二句同块。" in disk_marked[spans[0][0] : spans[0][1]]
    assert "另一段足够长的中文译文。" in disk_marked[spans[1][0] : spans[1][1]]

    # 反向：盘上无锚，重建带锚
    disk_plain = reconstruct(res, trans)
    spans_rev = chunk_spans(disk_plain, res, trans, mark_seq0=0)
    assert spans_rev[0] is not None
    assert "第二句同块。" in disk_plain[spans_rev[0][0] : spans_rev[0][1]]


def test_logattr_invalidates_stale_shifted_spans_cache(tmp_path: Path) -> None:
    """导言区注入导致字节偏移整体后移（但仍 ``<= len(text)``）时，旧缓存须失效重算。"""
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "First paragraph long enough to become a translation chunk.\n\n"
        "Second paragraph long enough to become a second chunk.\n"
        "\\end{document}\n"
    )
    res = parse_tex(src)
    cid0 = chunk_db_id("main.tex", res.chunks[0].span.start, res.chunks[0].span.end)
    cid1 = chunk_db_id("main.tex", res.chunks[1].span.start, res.chunks[1].span.end)
    trans = {cid0: "第一段中文译文。", cid1: "第二段中文译文。"}
    by_int = {0: trans[cid0], 1: trans[cid1]}
    pre_inject = reconstruct(res, by_int)
    stale_spans = {
        cid0: (
            pre_inject.index("第一段"),
            pre_inject.index("第一段") + len("第一段中文译文。"),
        ),
        cid1: (
            pre_inject.index("第二段"),
            pre_inject.index("第二段") + len("第二段中文译文。"),
        ),
    }
    injected = pre_inject.replace(
        "\\begin{document}",
        "\\usepackage{ctex}\n% injected preamble padding line\n\\begin{document}",
        1,
    )
    assert all(0 <= s <= e <= len(injected) for s, e in stale_spans.values())
    (tmp_path / "main.tex").write_text(injected, encoding="utf-8")

    attr = LogAttr(
        {"main.tex": res},
        trans,
        tmp_path,
        spans_by_file={"main.tex": stale_spans},
    )
    attr.file_state("main.tex")
    s1, e1 = attr.spans["main.tex"][cid1]  # type: ignore[misc]
    assert injected[s1:e1] == "第二段中文译文。"
