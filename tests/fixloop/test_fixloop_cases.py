"""cases — ``CaseSink`` cases.jsonl 沉淀单测 (docs/spec/compile.md)。"""

import json
from pathlib import Path

from _fixloopkit import MockEngine, make_proj, rs

from texlate.compile.fixloop import CaseSink
from texlate.compile.fixloop.engine import fixloop


def _read_cases(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(ln)
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]


def _cell(verdict: str, **kw: object) -> dict:
    cell = {
        "project": "1706.03762",
        "cond": "ctex",
        "engine": "xelatex",
        "main": "main.tex",
        "verdict": verdict,
        "final_pdf": verdict in ("clean", "acceptable_pdf", "dirty_pdf"),
        "final_errors": 0,
        "started_fail": True,
        "rounds": [
            {
                "round": 1,
                "category": "missing_file",
                "payload": "x.sty",
                "pdf": False,
                "n_errors": 1,
                "warnings": [],
            }
        ],
        "actions": [{"round": 1, "rule": "install_file", "detail": "installed x.sty"}],
        "installed": ["x.sty"],
        "advisories": [],
        "log_excerpt": "! File `x.sty' not found",
    }
    cell.update(kw)
    return cell


def test_sink_record_and_load(tmp_path: Path) -> None:
    path = tmp_path / "cases.jsonl"
    sink = CaseSink(path)
    sink.record(_cell("clean"), corpus_id="p1", cond="ctex", engine="xelatex")
    sink.record(_cell("unfixable:soul_err", project="p2"))
    cases = _read_cases(path)
    assert len(cases) == 2  # noqa: PLR2004
    assert cases[0]["corpus"] == "p1"
    assert cases[0]["cond"] == "ctex"
    assert cases[1]["corpus"] == "p2"
    assert cases[0]["rounds"][0]["cat"] == "missing_file"
    assert cases[0]["actions"][0]["rule"] == "install_file"


L209_TEX = "\\documentstyle{article}\n\\begin{document}\nhi\n\\end{document}\n"
L209_LOG = (
    "! LaTeX Error: \\documentstyle not supported outside compatibility mode.\n"
    "l.1 \\documentstyle{article}\n"
)


def test_gate_reject_records_gate_fired(tmp_path: Path) -> None:
    """gate 相 REJECT 不进 ``actions``——``gate_fired`` 单列载拒绝规则。

    rules_fired 是「动作跑过」面; REJECT 是终止决策不跑动作列 (gate/loop
    相 append 在判 REJECT 之后), ``gate_fired`` 是 census/stats 的互补面。
    """
    make_proj(tmp_path, L209_TEX)
    sink = CaseSink(tmp_path / "cases.jsonl")
    cell = fixloop(
        tmp_path,
        MockEngine([{"log": L209_LOG, "pdf": False}]),
        ruleset=rs(),
        case_sink=sink,
    )
    assert cell["verdict"] == "reject:latex209_reject"
    assert cell["reject_route"] == "latex+dvips"
    assert cell["gate_fired"] == ["latex209_reject"]
    fired = [a["rule"] for a in cell["actions"]]
    assert "latex209_reject" not in fired
    case = _read_cases(tmp_path / "cases.jsonl")[0]
    assert case["gate_fired"] == ["latex209_reject"]
    # 非拒绝格：gate_fired 恒在、为空
    sink2 = CaseSink(tmp_path / "c2.jsonl")
    sink2.record(_cell("clean"))
    assert _read_cases(tmp_path / "c2.jsonl")[0]["gate_fired"] == []


def test_fixloop_writes_case_via_sink(tmp_path: Path) -> None:
    make_proj(tmp_path)
    path = tmp_path / "out" / "cases.jsonl"
    sink = CaseSink(path)
    fixloop(
        tmp_path,
        MockEngine([{"log": "! LaTeX Error: File `x.sty' not found.\n", "pdf": False}]),
        ruleset=rs(),
        corpus_id="corp",
        cond="zh",
        case_sink=sink,
    )
    cases = _read_cases(path)
    assert len(cases) == 1
    assert cases[0]["corpus"] == "corp"
    assert cases[0]["cond"] == "zh"
    assert cases[0]["verdict"] == "unfixable:missing_file"
    assert cases[0]["log_excerpt"]


def test_fixloop_case_records_rules_declined(tmp_path: Path) -> None:
    """when 命中但拒修的规则物化 ``rules_declined``/``decline_notes``。

    ``rules_fired`` (actions 列) 的互补面：install_file 装不上 +
    vendored_fetch 查无件 → 两轮重复 decline 去重后各一条；
    已应用规则 (legacy_pkg_shim) 经 applied 闸在前，不进拒修面。
    """
    make_proj(tmp_path)
    path = tmp_path / "out" / "cases.jsonl"
    fixloop(
        tmp_path,
        MockEngine([{"log": "! LaTeX Error: File `x.sty' not found.\n", "pdf": False}]),
        ruleset=rs(),
        corpus_id="corp",
        cond="zh",
        case_sink=CaseSink(path),
    )
    (cell,) = _read_cases(path)
    assert cell["verdict"] == "unfixable:missing_file"
    assert "install_file" in cell["rules_declined"]
    assert "vendored_fetch" in cell["rules_declined"]
    assert len(cell["decline_notes"]) == len(set(cell["decline_notes"]))  # 跨轮去重
    fired = {a["rule"] for a in cell["actions"]}
    assert not (fired & set(cell["rules_declined"]))
