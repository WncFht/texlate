"""按真实用户操作覆盖论文分组、双语索引和可选模型细化。"""

from __future__ import annotations

import json
from functools import partial
from http import HTTPStatus
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

from conftest import (
    force_status,
    mk_api_task,
    mk_chunk_row,
    mk_task_row,
    reg_artifact,
    store_call,
)

from texlate.server import library_index
from texlate.server.routers import library

if TYPE_CHECKING:
    import pytest
    from starlette.testclient import TestClient


def _paper(client: TestClient, title: str, aid: str, abstract: str = "") -> str:
    store = client.app.state.store
    row = store_call(client, partial(mk_task_row, store, title=title, arxiv_id=aid))
    task = row["id"]
    if abstract:
        store_call(
            client,
            store.chunks.insert_chunks,
            task,
            [mk_chunk_row(0, kind="abstract", src_text=abstract)],
        )
    store_call(client, partial(store.tasks.update_fields, task, published_rev=1))
    force_status(client, task, "done")
    return task


def _edit(client: TestClient, action: str, **fields: object) -> dict[str, Any]:
    response = client.post("/api/library", json={"action": action, **fields})
    assert response.status_code == HTTPStatus.OK, response.text
    return response.json()


def test_grouping_learns_from_distinct_works_and_user_choices(
    client: TestClient,
) -> None:
    a = _paper(
        client,
        "ORBIT-7: Technical Report",
        "2412.90001v1",
        "Post-training open-weight agents with reinforcement learning.",
    )
    a2 = _paper(
        client,
        "ORBIT-7: Technical Report",
        "2412.90001v2",
        "Post-training open-weight agents with reinforcement learning.",
    )
    assert client.get("/api/library").json()["papers"][a]["suggestion"] is None
    b = _paper(
        client,
        "Learning",
        "2412.00002",
        "We use reinforcement learning (RL) for agents.",
    )
    unrelated = _paper(
        client,
        "A Technical Report",
        "2412.00003",
        "Reinforcement learning (RL) for solar forecasting.",
    )
    papers = client.get("/api/library").json()["papers"]
    assert papers[b]["suggestion"]["name"] == "强化学习"
    assert papers[b]["suggestion"]["paper_count"] == len({a, b, unrelated})
    assert papers[unrelated]["suggestion"] is None
    view = _edit(client, "create", name="训练与推理", task_id=a)
    gid = view["groups"][0]["id"]
    assert view["papers"][a2]["group_id"] == gid
    assert view["papers"][b]["suggestion"]["group_id"] == gid
    view = _edit(client, "rename", name="强化学习笔记", group_id=gid)
    assert view["papers"][b]["suggestion"]["name"] == "强化学习笔记"
    _edit(client, "dismiss", task_id=b)
    assert client.get("/api/library").json()["papers"][b]["suggestion"] is None
    view = _edit(client, "move", task_id=b, group_id=gid)
    assert view["papers"][b]["group_id"] == gid
    _edit(client, "move", task_id=a, group_id=None)
    view = _edit(client, "delete", group_id=gid)
    assert view["groups"] == []
    assert set(view["papers"]) == {a, a2, b, unrelated}
    assert all(p["group_id"] is None for p in view["papers"].values())


def test_common_phrases_outside_known_fields(client: TestClient) -> None:
    a = _paper(client, "Solar Forecasting from Satellite Images", "2411.00101")
    b = _paper(
        client,
        "New Experiments",
        "2411.00102",
        "We improve solar forecasting for the grid.",
    )
    c = _paper(client, "基于光谱的恒星测光方法", "2411.00103")
    d = _paper(client, "一种恒星测光研究", "2411.00104")
    view = client.get("/api/library").json()["papers"]
    assert (
        view[a]["suggestion"]["name"]
        == view[b]["suggestion"]["name"]
        == "solar forecasting"
    )
    assert view[c]["suggestion"]["name"] == view[d]["suggestion"]["name"] == "恒星测光"


def test_library_scope_and_missing_groups(client: TestClient) -> None:
    tid = _paper(client, "Example", "2412.00444")
    store = client.app.state.store
    other = store_call(client, partial(mk_task_row, store, tenant="other"))
    store_call(client, store.library.create, "other", "Group", None)
    foreign = next(iter(store_call(client, store.library.groups, "other")))
    view = _edit(client, "create", name="Group")
    assert view["groups"][0]["id"] != foreign
    assert other["id"] not in view["papers"]
    for payload, code in [
        ({"action": "create", "name": " Group "}, HTTPStatus.CONFLICT),
        ({"action": "create", "name": "  "}, HTTPStatus.BAD_REQUEST),
        ({"action": "move", "task_id": tid}, HTTPStatus.BAD_REQUEST),
        ({"action": "move", "task_id": tid, "group_id": foreign}, HTTPStatus.NOT_FOUND),
        ({"action": "dismiss", "task_id": other["id"]}, HTTPStatus.NOT_FOUND),
        ({"action": "delete", "group_id": foreign}, HTTPStatus.NOT_FOUND),
    ]:
        assert client.post("/api/library", json=payload).status_code == code


def test_server_library_scopes_shared_paper_and_disables_enrichment(
    server_client: TestClient,
) -> None:
    a = {"X-Texlate-Key": "reader-a"}
    b = {"X-Texlate-Key": "reader-b"}
    first = mk_api_task(server_client, "2412.90012", headers=a, model="one")
    other = mk_api_task(server_client, "2412.90012", headers=b, model="two")
    view = server_client.post(
        "/api/library",
        headers=a,
        json={"action": "create", "task_id": first, "name": "Sensors"},
    ).json()
    group = view["groups"][0]["id"]
    assert set(view["papers"]) == {first}
    other_view = server_client.get("/api/library", headers=b).json()
    assert not other_view["groups"]
    assert other_view["papers"][other]["group_id"] is None
    for payload, status in [
        ({"action": "dismiss", "task_id": first}, HTTPStatus.NOT_FOUND),
        ({"action": "move", "task_id": other, "group_id": group}, HTTPStatus.NOT_FOUND),
        ({"action": "enrich", "task_id": other}, HTTPStatus.FORBIDDEN),
    ]:
        response = server_client.post("/api/library", headers=b, json=payload)
        assert response.status_code == status


def test_broken_alignment_cache_only_disables_that_papers_links(
    client: TestClient,
) -> None:
    tid = _paper(client, "Weather", "2412.90010", "Weather observations.")
    other = _paper(client, "Plants", "2412.90011", "Local flora.")
    store_call(
        client,
        client.app.state.store.chunks.insert_chunks,
        tid,
        [mk_chunk_row(1, kind="section_title", src_text="Measurements")],
    )
    reg_artifact(client, tid, "dual_json", "build/dual.json", b"{}")
    root = client.app.state.data_dir / "tasks" / tid
    (root / "build/seqpos.json").write_text(
        '{"seqpos":{"1":{"o":{"fraction":0.25}}}}', encoding="utf-8"
    )
    papers = client.get("/api/library").json()["papers"]
    assert papers[other]["abstract"] == "Local flora."
    assert papers[tid]["abstract"] == "Weather observations."
    assert papers[tid]["sections"][0]["title"] == "Measurements"
    assert papers[tid]["sections"][0]["seq"] is None


def test_sections_follow_rendered_order_and_stop_at_boundaries(
    client: TestClient,
) -> None:
    tid = _paper(
        client,
        "Report",
        "2412.00005",
        r"\textsc{ORBIT} \href[[HREF_1]]{results} [[REF_4]]",
    )
    store = client.app.state.store
    root = client.app.state.data_dir / "tasks" / tid
    (root / "base").mkdir(parents=True)
    lines = [
        ("section", "Authors", "作者"),
        ("section", "Training", "训练"),
        ("subsection", "RL", "强化学习"),
        ("subsection", "Empty", "空节"),
        ("section", "Evaluation", "评估"),
        ("subsection", "Last", "文件末节"),
    ]
    text = ""
    rows = []
    for seq, (macro, source, _target) in zip([1, 3, 4, 6, 7, 9], lines, strict=True):
        text += "\\" + macro + "{"
        rows.append(
            mk_chunk_row(
                seq,
                kind="section_title",
                byte_start=len(text.encode()),
                src_text=source,
            )
        )
        text += source + "}\n"
    (root / "base/main.tex").write_text(text, encoding="utf-8")
    store_call(
        client,
        store.chunks.insert_chunks,
        tid,
        [
            *rows,
            mk_chunk_row(2),
            mk_chunk_row(5),
            mk_chunk_row(8),
            mk_chunk_row(10, src_file="different.tex"),
        ],
    )
    for row, (_, _, translated) in zip(rows, lines, strict=True):
        store_call(
            client,
            store.chunks.update_chunk,
            tid,
            row["chunk_id"],
            {"translation": translated},
        )
    reg_artifact(client, tid, "dual_json", "build/dual.json", b"{}")
    anchors = {
        2: {"o": {"page": 34}},
        5: {"t": {"page": 3}},
        8: {"o": {"page": 12}},
        10: {"t": {"page": 14}},
    }
    (root / "build/seqpos.json").write_text(
        json.dumps({"seqpos": anchors}), encoding="utf-8"
    )
    paper = client.get("/api/library").json()["papers"][tid]
    assert paper["abstract"] == "ORBIT results"
    assert [(s["title"], s["level"], s["seq"]) for s in paper["sections"]] == [
        ("训练", 1, 5),
        ("强化学习", 2, 5),
        ("空节", 2, None),
        ("评估", 1, 8),
        ("文件末节", 2, None),
        ("作者", 1, 2),
    ]
    assert paper["sections"][0]["original"] == "Training"


def _published_pdf(client: TestClient) -> str:
    store = client.app.state.store
    row = store_call(
        client, partial(mk_task_row, store, kind="upload_pdf", title="LUMEN")
    )
    tid = row["id"]
    store_call(client, partial(store.tasks.update_fields, tid, published_rev=1))
    force_status(client, tid, "done")
    folder = "builds/rev-1-babeldoc"
    reg_artifact(client, tid, "dual_json", f"{folder}/dual.json", b'{"chunks":[]}')
    reg_artifact(client, tid, "en_pdf", f"{folder}/en.pdf")
    return tid


def test_uploaded_pdf_indexes_original_without_guessing_positions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid = _published_pdf(client)
    layout = (
        "LUMEN: Field Sensors for Mountain Weather\n"
        "MIRA EXAMPLE, Sample Observatory\nALVA ÉCHANTILLON, Example University\n"
        "We present LUMEN, a toolkit for sensor config-\n"
        "urations in field trials.\n   Accuracy reaches 81.2%.\n"
        "CCS Concepts: • Hardware → Sensors.\n"
        "Additional Key Words and Phrases: Field Sensors; Signal Filtering; Cost-\n"
        "Accuracy Trade-offs.\nACM Reference Format:\nCitation details\n"
        "1   Introduction\n65:2   Running header\f2     Background\n"
        "2.1    Sensor Calibration Pipeline\n  12    13.5    57.8\n"
    )
    extract = Mock(return_value=(0, layout, 0.1, False))
    monkeypatch.setattr(library_index, "find_tool", lambda _: "pdftotext")
    monkeypatch.setattr(library_index, "run_process", extract)
    paper = client.get("/api/library").json()["papers"][tid]
    assert (
        paper["abstract"]
        == paper["abstract_original"]
        == (
            "We present LUMEN, a toolkit for sensor configurations in field trials. "
            "Accuracy reaches 81.2%."
        )
    )
    assert paper["keywords"] == [
        "Field Sensors",
        "Signal Filtering",
        "Cost-Accuracy Trade-offs",
    ]
    assert [(s["title"], s["level"], s["seq"]) for s in paper["sections"]] == [
        ("1 Introduction", 1, None),
        ("2 Background", 1, None),
        ("2.1 Sensor Calibration Pipeline", 2, None),
    ]
    client.get("/api/library")
    extract.assert_called_once()
    command = extract.call_args.args[0]
    assert command[command.index("-l") + 1] == "32"
    assert command[-2].endswith("en.pdf")


def test_uploaded_pdf_without_poppler_keeps_title_index(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid = _published_pdf(client)
    monkeypatch.setattr(library_index, "find_tool", lambda _: None)
    paper = client.get("/api/library").json()["papers"][tid]
    assert paper["abstract"] == ""
    assert paper["sections"] == []
    assert paper["keywords"] == ["LUMEN"]


def test_unavailable_selected_channel_never_uses_gateway_for_enrichment(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEXLATE_API_KEY", "generic-key")
    channel = {
        "id": "agent",
        "preset": "local-agent",
        "base_url": "http://127.0.0.1:19696/v1",
        "enabled": False,
        "models": [{"model": "reader"}],
    }
    client.app.state.channels_store.save(
        [channel], route={"channel_id": "agent", "model": "reader"}
    )
    tid = _paper(client, "Forecast", "2412.90013", "Cloud cover observations.")
    create = Mock()
    monkeypatch.setattr(library, "ChatClient", create)
    response = client.post("/api/library", json={"action": "enrich", "task_id": tid})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    create.assert_not_called()


def test_only_explicit_enrichment_calls_selected_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEXLATE_API_KEY", "local")
    monkeypatch.setenv("TEXLATE_BASE_URL", "http://127.0.0.1:19696/v1")
    monkeypatch.setenv("TEXLATE_MODEL", "chosen")
    call = AsyncMock(
        return_value=SimpleNamespace(
            content='{"summary":"研究短时预测。","keywords":["太阳能预测","时间序列"]}'
        )
    )
    monkeypatch.setattr(library.ChatClient, "probe_chat", call)
    tid = _paper(client, "Energy", "2412.00321", "Solar forecasting from time series.")
    _edit(client, "create", name="电网", task_id=tid)
    assert client.get("/api/library").json()["papers"][tid]["enriched"] is False
    call.assert_not_awaited()
    view = _edit(client, "enrich", task_id=tid)
    call.assert_awaited_once()
    assert call.await_args_list[0].args[0] == "chosen"
    assert view["papers"][tid]["enriched"] is True
    assert "时间序列" in view["papers"][tid]["keywords"]
    call.return_value = SimpleNamespace(content="not json")
    assert (
        client.post(
            "/api/library", json={"action": "enrich", "task_id": tid}
        ).status_code
        == HTTPStatus.BAD_GATEWAY
    )
    assert (
        client.get("/api/library").json()["papers"][tid]["summary"] == "研究短时预测。"
    )
    store_call(
        client,
        partial(client.app.state.store.tasks.update_fields, tid, published_rev=2),
    )
    assert client.get("/api/library").json()["papers"][tid]["enriched"] is False


def test_enrichment_keeps_local_evidence_beyond_display_limit(
    client: TestClient,
) -> None:
    first = _paper(
        client,
        "ORBIT-7: Technical Report",
        "2412.90001v2",
        "Post-training agents with reinforcement learning and mixture-of-experts.",
    )
    other = _paper(client, "推测解码", "2412.00021")
    store = client.app.state.store
    store_call(
        client,
        store.chunks.insert_chunks,
        first,
        [
            mk_chunk_row(
                1, kind="section_title", src_text="Precision and speculative decoding."
            )
        ],
    )
    initial = _edit(client, "create", task_id=first, name="推理优化")
    gid = initial["groups"][0]["id"]
    assert initial["papers"][other]["suggestion"]["group_id"] == gid
    store_call(
        client,
        store.library.enrich,
        first,
        1,
        "后训练方法对比。",
        [
            "长时程智能体任务",
            "递归语言模型",
            "异步强化学习",
            "混合专家模型",
            "智能体运行框架协同训练",
            "大语言模型后训练",
            "推理成本与性能权衡",
        ],
    )
    papers = client.get("/api/library").json()["papers"]
    assert papers[other]["suggestion"]["group_id"] == gid
    assert "推测解码" in papers[other]["suggestion"]["shared_topics"]


def test_input_abstract_uses_published_paragraphs_only(client: TestClient) -> None:
    tid = _paper(client, "Windowed Video Summaries", "2412.90002v3")
    root = client.app.state.data_dir / "tasks" / tid
    source_dir = root / "base/sections"
    source_dir.mkdir(parents=True)
    (source_dir / "00_abstract.tex").write_text("Description.", encoding="utf-8")
    (source_dir / "intro.tex").write_text("Body.", encoding="utf-8")
    (root / "base/main.tex").write_text(
        r"""% \begin{abstract}\input{sections/intro}\end{abstract}
\begin{abstract}
\input{sections/00_abstract}
\end{abstract}
\input{sections/intro}
""",
        encoding="utf-8",
    )
    rows = [
        {
            "kind": "para",
            "src_file": "sections/00_abstract.tex",
            "en": "We study video encoding.",
            "zh": "我们研究视频编码。",
        },
        {
            "kind": "para",
            "src_file": "sections/00_abstract.tex",
            "en": "We report results.",
            "zh": "报告实验结果。",
        },
        {
            "kind": "para",
            "src_file": "sections/intro.tex",
            "en": "Body.",
            "zh": "正文。",
        },
    ]
    reg_artifact(
        client,
        tid,
        "dual_json",
        "build/dual.json",
        json.dumps({"chunks": rows}).encode(),
    )
    (root / "build/revision.json").write_text(
        json.dumps({"content": {"main": "main.tex"}}), encoding="utf-8"
    )
    paper = client.get("/api/library").json()["papers"][tid]
    assert paper["abstract_original"] == "We study video encoding. We report results."
    assert paper["abstract"] == "我们研究视频编码。 报告实验结果。"


def test_queued_title_and_subsection_do_not_direct_the_report(
    client: TestClient,
) -> None:
    tid = _paper(
        client, "ORBIT-7: Technical Report", "2412.90001v2", "Training agents."
    )
    store = client.app.state.store
    store_call(
        client,
        store.chunks.insert_chunks,
        tid,
        [
            mk_chunk_row(
                1, kind="section_title", src_text="Precision and speculative decoding."
            )
        ],
    )
    queued = store_call(
        client,
        partial(
            mk_task_row,
            store,
            title="Example Tasks for Speculative Decoding",
            arxiv_id="2412.90003",
        ),
    )
    view = _edit(client, "create", name="高效推理", task_id=queued["id"])
    assert view["papers"][queued["id"]]["group_id"] == view["groups"][0]["id"]
    assert view["papers"][tid]["suggestion"] is None
    assert not view["papers"][queued["id"]]["keywords"]
    store_call(
        client, partial(store.tasks.update_fields, queued["id"], published_rev=1)
    )
    force_status(client, queued["id"], "done")
    papers = client.get("/api/library").json()["papers"]
    assert papers[tid]["suggestion"] is None
    assert "推测解码" in papers[tid]["keywords"]


def test_shared_abstract_boilerplate_and_preserved_multiplier(
    client: TestClient,
) -> None:
    report = _paper(
        client, "ORBIT-7", "2412.90001v2", "Pareto frontier for post-training."
    )
    video = _paper(
        client,
        "FrameBudget",
        "2412.90004v2",
        "Pareto frontier for 8[[MATH_1]] more frames.",
    )
    store = client.app.state.store
    for tid, text in [
        (report, "提出新的帕累托前沿。"),
        (video, "帕累托前沿。处理 8[[MATH_1]] 帧数据。"),
    ]:
        store_call(client, store.chunks.update_chunk, tid, "c0", {"translation": text})
    reg_artifact(
        client,
        video,
        "dual_json",
        "build/dual.json",
        json.dumps(
            {
                "chunks": [
                    {"seq": 0, "kind": "abstract", "ph": {"[[MATH_1]]": r"$\times$"}}
                ]
            }
        ).encode(),
    )
    view = _edit(client, "create", task_id=video, name="视频理解")
    assert view["papers"][report]["suggestion"] is None
    assert "8×" in view["papers"][video]["abstract"]
    assert "8×" in view["papers"][video]["abstract_original"]
