"""CI OpenAPI / TypeScript contract sync gate & Wave 1 backend contract tests.

Verifies:
1. ``contracts/openapi.json`` matches live ``app.openapi()``.
2. ``contracts/enums.json`` matches live canonical enums.
3. ``web/src/api/enums.gen.ts`` & ``zotero/src/generated/enums.gen.ts`` match ``render_enums_ts``.
4. ``web/src/api/schema.gen.ts`` & ``zotero/src/generated/schema.gen.ts`` match ``render_schema_ts``
   and include core models (``TaskEventFrame``, ``TaskSnapshot``, ``TaskListItem``,
   ``LocalHealthResponse``, ``ServerHealthResponse``, ``PublicChannel``).
5. ``TaskEventFrame`` discriminator strictly matches every real SSE event emitted by ``server/``.
6. ``set(_MEDIA) | {"src.tar"} == set(URL_KIND)`` and ``src.html`` serves ``text/html`` + CSP sandbox.
7. ``"api_key"`` never appears in ``PublicChannel`` OpenAPI schema.
8. Single-source identity for ``RESERVED_OPTION_KEYS``, ``SNAPSHOT_OPTS_DROP``, ``ENGINE_NAMES``,
   plus Layer-0 isolation of ``server/schemas/``, ``invalid_arxiv_id``, ``published_rev`` in
   ``GET /api/tasks``, ``ChannelInput.clear_credentials``, ``ChannelStore.update_route``, and
   removal of ``ChannelStore.legacy_path``.
"""

from __future__ import annotations

import ast
import importlib.util
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

import pytest
from starlette.testclient import TestClient

from texlate.compile.engine.route import ENGINE_NAMES as ROUTE_ENGINE_NAMES
from texlate.llm.channels.schema import ChannelInput, ModelEntry, RouteConfig
from texlate.llm.channels.store import ChannelStore
from texlate.server import runner
from texlate.server.app import create_app
from texlate.server.routers.files import _MEDIA
from texlate.server.schemas import (
    ENGINE_NAMES,
    ERROR_CODES,
    KIND_URL,
    RESERVED_OPTION_KEYS,
    SNAPSHOT_OPTS_DROP,
    SSE_EVENT_TYPES,
    URL_KIND,
    DbArtifactKind,
    UrlArtifactKind,
)
from texlate.server.store import common as store_common

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_exporter() -> ModuleType:
    """Import ``scripts/export_openapi.py`` directly without mutating ``sys.path``."""
    script = REPO_ROOT / "scripts" / "export_openapi.py"
    spec = importlib.util.spec_from_file_location("texlate_export_openapi", script)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _emitted_sse_event_types() -> set[str]:
    """Scan ``server/{runner/*.py,events.py,routers/tasks.py}`` AST for every emitted SSE event name."""
    emitted: set[str] = set()
    targets = (
        *sorted((REPO_ROOT / "src" / "texlate" / "server" / "runner").glob("*.py")),
        REPO_ROOT / "src" / "texlate" / "server" / "events.py",
        REPO_ROOT / "src" / "texlate" / "server" / "routers" / "tasks.py",
    )
    min_publish_args = 2
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            # Match bus.publish(task_id, "<event>", ...) calls
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "publish"
                and len(node.args) >= min_publish_args
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                emitted.add(node.args[1].value)
            # Dict literals with "type": "<event>" inside sse_frame / _gap_frame
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values, strict=False):
                    if (
                        isinstance(k, ast.Constant)
                        and k.value == "type"
                        and isinstance(v, ast.Constant)
                        and isinstance(v.value, str)
                        and not v.value.startswith("_")
                    ):
                        emitted.add(v.value)
    return emitted


# ---------------------------------------------------------------- 8 CI Sync Gates


def test_openapi_json_matches_live_app() -> None:
    """Gate 1: ``contracts/openapi.json`` matches live ``app.openapi()``."""
    exp = _load_exporter()
    spec = exp.build_openapi_spec()
    expected = exp.render_openapi_json(spec)
    actual = (REPO_ROOT / "contracts" / "openapi.json").read_text(encoding="utf-8")
    assert actual == expected


def test_enums_json_matches_live_enums() -> None:
    """Gate 2: ``contracts/enums.json`` matches live canonical enums."""
    exp = _load_exporter()
    enums = exp.build_enums_dict()
    expected = exp.render_enums_json(enums)
    actual = (REPO_ROOT / "contracts" / "enums.json").read_text(encoding="utf-8")
    assert actual == expected


def test_enums_ts_files_in_sync() -> None:
    """Gate 3: web & zotero ``enums.gen.ts`` match ``render_enums_ts`` byte-for-byte."""
    exp = _load_exporter()
    expected = exp.render_enums_ts(exp.build_enums_dict())
    web_ts = (REPO_ROOT / "web" / "src" / "api" / "enums.gen.ts").read_text(
        encoding="utf-8"
    )
    zotero_ts = (REPO_ROOT / "zotero" / "src" / "generated" / "enums.gen.ts").read_text(
        encoding="utf-8"
    )
    assert web_ts == expected
    assert zotero_ts == expected


def test_schema_ts_files_in_sync_and_contain_core_models() -> None:
    """Gate 4: web & zotero ``schema.gen.ts`` match ``render_schema_ts`` and expose core DTOs."""
    exp = _load_exporter()
    expected = exp.render_schema_ts(exp.build_openapi_spec())
    web_ts = (REPO_ROOT / "web" / "src" / "api" / "schema.gen.ts").read_text(
        encoding="utf-8"
    )
    zotero_ts = (
        REPO_ROOT / "zotero" / "src" / "generated" / "schema.gen.ts"
    ).read_text(encoding="utf-8")
    assert web_ts == expected
    assert zotero_ts == expected
    for name in (
        "TaskEventFrame",
        "TaskSnapshot",
        "TaskListItem",
        "LocalHealthResponse",
        "ServerHealthResponse",
        "PublicChannel",
    ):
        assert f"    {name}:" in web_ts


def test_task_event_frame_matches_every_real_sse_event() -> None:
    """Gate 5: ``TaskEventFrame`` discriminator covers every emitted SSE event (0 phantoms)."""
    exp = _load_exporter()
    spec = exp.build_openapi_spec()
    ev_schema = spec["components"]["schemas"]["TaskEventFrame"]
    disc = ev_schema.get("discriminator") or {}
    assert disc.get("propertyName") == "event"
    mapping: dict[str, Any] = disc.get("mapping") or {}
    emitted = _emitted_sse_event_types()
    assert set(mapping) == emitted
    assert set(SSE_EVENT_TYPES) == emitted

    # GET /api/task/{task_id} advertises text/event-stream -> TaskEventFrame
    content = spec["paths"]["/api/task/{task_id}"]["get"]["responses"]["200"]["content"]
    assert content["text/event-stream"]["schema"] == {
        "$ref": "#/components/schemas/TaskEventFrame"
    }


def test_files_media_covers_all_url_kinds_and_src_html() -> None:
    """Gate 6: ``set(_MEDIA) | {"src.tar"} == set(URL_KIND)`` and ``src.html`` is text/html."""
    assert set(_MEDIA) | {"src.tar"} == set(URL_KIND)
    assert _MEDIA["src.html"].startswith("text/html")


def test_public_channel_schema_never_exposes_api_key() -> None:
    """Gate 7: ``api_key`` must never appear in ``PublicChannel`` OpenAPI schema."""
    exp = _load_exporter()
    spec = exp.build_openapi_spec()
    props = spec["components"]["schemas"]["PublicChannel"]["properties"]
    assert "api_key" not in props


def test_single_source_constants_and_layer0_schemas_isolation() -> None:
    """Gate 8: single-source identity + ``server/schemas/`` Layer-0 isolation."""
    assert isinstance(ROUTE_ENGINE_NAMES, tuple)
    assert ROUTE_ENGINE_NAMES == ("auto", "hjfy-pdflatex", "xelatex")
    assert ENGINE_NAMES is ROUTE_ENGINE_NAMES
    assert set(get_args(DbArtifactKind)) == set(KIND_URL)
    assert set(get_args(UrlArtifactKind)) == set(URL_KIND)
    assert store_common._SNAPSHOT_OPTS_DROP is SNAPSHOT_OPTS_DROP  # noqa: SLF001 -- single-source identity gate
    assert RESERVED_OPTION_KEYS | frozenset({"idempotency_key"}) == SNAPSHOT_OPTS_DROP
    assert runner.KIND_URL is KIND_URL
    assert runner.URL_KIND is URL_KIND

    # Layer-0 purity: server/schemas/* imports ZERO higher server layers
    forbidden_server_mods = {
        "store",
        "http",
        "routers",
        "runner",
        "app",
        "channels",
        "settings",
        "events",
    }
    schemas_dir = REPO_ROOT / "src" / "texlate" / "server" / "schemas"
    for py_file in sorted(schemas_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("texlate.server.")
            ):
                sub = node.module.split(".")[2]
                assert sub not in forbidden_server_mods, (
                    f"{py_file.name} imports forbidden server.{sub}"
                )


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _call_code_arg(node: ast.Call, pos: int) -> str | None:
    if (
        len(node.args) > pos
        and isinstance(node.args[pos], ast.Constant)
        and isinstance(node.args[pos].value, str)
    ):
        return node.args[pos].value
    for kw in node.keywords:
        if (
            kw.arg == "code"
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value.value
    return None


def _codes_in_node(filename: str, node: ast.AST) -> set[str]:
    found: set[str] = set()
    if isinstance(node, ast.Call):
        fn = _call_name(node)
        pos = (
            2
            if fn in ("ApiError", "json_error", "SrcCutError")
            else 0
            if fn == "StageError"
            else -1
        )
        if pos >= 0 and (code := _call_code_arg(node, pos)) is not None:
            found.add(code)
    elif (
        filename == "capabilities.py"
        and isinstance(node, ast.Return)
        and isinstance(node.value, ast.Tuple)
        and len(node.value.elts) == 3  # noqa: PLR2004
        and isinstance(node.value.elts[2], ast.Constant)
        and isinstance(node.value.elts[2].value, str)
    ):
        found.add(node.value.elts[2].value)
    elif (
        filename == "app.py"
        and isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "code" for t in node.targets)
    ):
        found.update(
            sub.value
            for sub in ast.walk(node.value)
            if isinstance(sub, ast.Constant)
            and sub.value in {"not_found", "method_not_allowed"}
        )
    return found


def _collect_emitted_error_codes() -> set[str]:
    emitted_codes: set[str] = set()
    src_root = REPO_ROOT / "src" / "texlate"
    for py_file in sorted(src_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            emitted_codes |= _codes_in_node(py_file.name, node)
    return emitted_codes


def test_routers_error_and_response_hygiene() -> None:
    """Gate 9: pure AST check — routers never call ``_json_error``/``json_error``/``HTTPException`` or non-passthrough ``JSONResponse``; ``ERROR_CODES`` covers all server/stage error literals."""
    passthrough_funcs = {"discover_feed", "discover_search", "discover_overview"}
    routers_dir = REPO_ROOT / "src" / "texlate" / "server" / "routers"
    for py_file in sorted(routers_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        allowed_json_nodes: set[int] = set()
        if py_file.name == "discover.py":
            for node in ast.walk(tree):
                if (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name in passthrough_funcs
                ):
                    for sub in ast.walk(node):
                        if (
                            isinstance(sub, ast.Call)
                            and _call_name(sub) == "JSONResponse"
                        ):
                            allowed_json_nodes.add(id(sub))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = _call_name(node)
            assert fn not in {"_json_error", "json_error", "HTTPException"}, (
                f"{py_file.name}:{node.lineno} calls forbidden {fn}()"
            )
            if fn == "JSONResponse":
                assert id(node) in allowed_json_nodes, (
                    f"{py_file.name}:{node.lineno} calls non-passthrough JSONResponse()"
                )

    emitted_codes = _collect_emitted_error_codes()
    assert emitted_codes <= set(ERROR_CODES), (
        f"missing ErrorCode literals: {sorted(emitted_codes - set(ERROR_CODES))}"
    )


# ---------------------------------------------------------------- Wave 1 Behavioral Tests


def test_invalid_arxiv_id_emits_specific_error_code(tmp_path: Path) -> None:
    """``POST /api/arxiv/{id}/translate`` returns 400 with ``code='invalid_arxiv_id'``."""
    app = create_app(data_dir=tmp_path, start_worker=False)
    with TestClient(app) as client:
        r = client.post("/api/arxiv/not-a-valid-id/translate", json={})
    assert r.status_code == HTTPStatus.BAD_REQUEST
    assert r.json()["code"] == "invalid_arxiv_id"


def test_tasks_list_exposes_published_rev_and_engine(tmp_path: Path) -> None:
    """``GET /api/tasks`` exposes ``published_rev`` and ``published_engine``."""
    app = create_app(data_dir=tmp_path, start_worker=False)
    with TestClient(app) as client:
        assert client.portal is not None
        store = app.state.store

        def _create() -> dict[str, Any]:
            return store.create_task(
                task_id="t_1122334455667788",
                kind="arxiv",
                target_lang="zh-CN",
                model="gpt-4o-mini",
                arxiv_id="2401.00001",
                source_name="2401.00001",
            )

        row = client.portal.call(_create)
        r0 = client.get("/api/tasks")
        assert r0.status_code == HTTPStatus.OK
        item0 = r0.json()["tasks"][0]
        assert item0["published_rev"] == 0
        assert item0["published_engine"] is None
        assert item0["readable"] is False
        assert item0["shareable"] is False

        expected_rev = 2

        def _publish() -> None:
            store.publish_revision(
                row["id"],
                expected_rev,
                "hjfy-pdflatex",
                {
                    "zh_pdf": {
                        "path": "builds/rev-2/zh.pdf",
                        "bytes": 123,
                        "sha256": "aa",
                    }
                },
                is_mock=False,
            )

        client.portal.call(_publish)
        r1 = client.get("/api/tasks")
        assert r1.status_code == HTTPStatus.OK
        item1 = r1.json()["tasks"][0]
        assert item1["published_rev"] == expected_rev
        assert item1["published_engine"] == "hjfy-pdflatex"


def test_src_html_served_with_text_html_and_csp_sandbox(tmp_path: Path) -> None:
    """``GET /api/files/{tid}/src.html`` serves ``text/html; charset=utf-8`` + CSP sandbox."""
    app = create_app(data_dir=tmp_path, start_worker=False)
    with TestClient(app) as client:
        assert client.portal is not None
        store = app.state.store
        tid = "t_aabbccddeeff0011"
        html_file = tmp_path / "tasks" / tid / "src.html"
        html_file.parent.mkdir(parents=True, exist_ok=True)
        html_file.write_text("<html><body>hi</body></html>", encoding="utf-8")

        def _seed() -> None:
            store.create_task(
                task_id=tid,
                kind="arxiv_html",
                target_lang="zh-CN",
                model="gpt-4o-mini",
                arxiv_id="2401.00002",
            )
            store.files.put_file(
                tid, "src_html", "src.html", size=28, sha256="deadbeef"
            )

        client.portal.call(_seed)

        r = client.get(f"/api/files/{tid}/src.html")
        assert r.status_code == HTTPStatus.OK
        assert r.headers["content-type"].startswith("text/html")
        assert r.headers.get("content-security-policy") == "sandbox"


def test_channel_clear_credentials_and_update_route_and_no_legacy_path(
    tmp_path: Path,
) -> None:
    """``clear_credentials`` clears secrets, ``update_route`` is locked, ``legacy_path`` gone."""
    assert not hasattr(ChannelStore, "legacy_path")

    store = ChannelStore(tmp_path)
    store.save(
        [
            ChannelInput(
                id="ch-one",
                name="One",
                base_url="https://api.openai.com",
                protocol="openai",
                models=[ModelEntry(model="gpt-4o-mini")],
                api_key="sk-secret-value-1234",
            )
        ],
        route={"channel_id": "auto", "model": ""},
    )
    loaded = store.load()
    assert loaded.channels[0].api_key == "sk-secret-value-1234"

    # Mutually exclusive with api_key / key_env
    with pytest.raises(ValueError, match="clear_credentials"):
        ChannelInput(
            id="ch-one",
            base_url="https://api.openai.com",
            api_key="sk-other",
            clear_credentials=True,
        )

    # update_route updates route without disturbing channel credentials
    updated = store.update_route({"channel_id": "ch-one", "model": "gpt-4o-mini"})
    assert updated.route == RouteConfig(channel_id="ch-one", model="gpt-4o-mini")
    assert updated.channels[0].api_key == "sk-secret-value-1234"

    # clear_credentials=True explicitly wipes inline key & key_env
    cleared = store.save(
        [
            ChannelInput(
                id="ch-one",
                name="One",
                base_url="https://api.openai.com",
                protocol="openai",
                models=[ModelEntry(model="gpt-4o-mini")],
                clear_credentials=True,
            )
        ]
    )
    assert cleared.channels[0].api_key == ""
    assert cleared.channels[0].key_env == ""


def test_discover_and_kept_refs_tolerate_arbitrary_json_without_500(  # noqa: C901 -- mock 桩内聚
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass-through discover & client-persisted kept refs must never 500 on type quirks."""

    class _FakeResp:
        def __init__(self, body: object) -> None:
            self.status_code = HTTPStatus.OK
            self._body = body

        def json(self) -> object:
            return self._body

    class _FakeClient:
        async def aclose(self) -> None:
            return None

        async def get(
            self, path: str, params: dict[str, object] | None = None
        ) -> _FakeResp:
            _ = params
            if path == "/papers/v3/feed":
                return _FakeResp(
                    {"papers": [{"github_stars": "42", "paper_summary": "raw"}]}
                )
            if path == "/search/v2/paper/fast":
                return _FakeResp([{"paperId": 12345, "title": ["nested"]}])
            if path == "/papers/v3/legacy/2401.00099":
                return _FakeResp({"paper": {"paper_version": {"id": "pv99"}}})
            if path == "/papers/v3/pv99/overview/status":
                return _FakeResp({"translations": {"zh": {"state": "done"}}})
            if path == "/papers/v3/pv99/overview/zh":
                return _FakeResp(
                    {
                        "title": "Weird Upstream",
                        "summary": "plain-string-not-object",
                        "citations": ["raw-citation-string"],
                    }
                )
            pytest.fail(f"unexpected path: {path}")

    from texlate.core.cache import LruTtlCache  # noqa: PLC0415

    app = create_app(data_dir=tmp_path, start_worker=False)
    monkeypatch.setattr(app.state.deps.discover_clients, "_factory", _FakeClient)
    monkeypatch.setattr(
        app.state.deps, "discover_feed_cache", LruTtlCache(ttl=60, max_entries=8)
    )
    monkeypatch.setattr(
        app.state.deps, "discover_search_cache", LruTtlCache(ttl=60, max_entries=8)
    )
    monkeypatch.setattr(
        app.state.deps, "discover_overview_cache", LruTtlCache(ttl=60, max_entries=8)
    )
    with TestClient(app) as client:
        assert client.portal is not None
        r_feed = client.get("/api/discover/feed")
        assert r_feed.status_code == HTTPStatus.OK
        assert r_feed.json()["papers"][0]["github_stars"] == "42"

        r_search = client.get("/api/discover/search", params={"q": "quirk"})
        assert r_search.status_code == HTTPStatus.OK
        assert r_search.json()[0]["paperId"] == 12345  # noqa: PLR2004 -- exact wire echo

        r_ov = client.get("/api/discover/overview/2401.00099")
        assert r_ov.status_code == HTTPStatus.OK
        assert r_ov.json()["summary"] == "plain-string-not-object"
        assert r_ov.json()["citations"] == ["raw-citation-string"]

        # Arbitrary client-persisted kept-ref dict round-trips without 500
        tid = "t_0011223344556677"

        def _seed_task() -> None:
            app.state.store.create_task(
                task_id=tid,
                kind="arxiv",
                target_lang="zh-CN",
                model="gpt-4o-mini",
                arxiv_id="2401.00099",
            )

        client.portal.call(_seed_task)
        weird_payload = {
            "label": 1,
            "meta": {"year": "2024"},
            "extra_list": [True, None],
        }
        r_put = client.put(
            f"/api/task/{tid}/refs/kept",
            json={"key": "k1", "payload": weird_payload},
        )
        assert r_put.status_code == HTTPStatus.OK
        r_get = client.get(f"/api/task/{tid}/refs/kept")
        assert r_get.status_code == HTTPStatus.OK
        assert r_get.json() == {"kept": {"k1": weird_payload}}
