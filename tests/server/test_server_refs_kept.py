"""Unified bibliography endpoints: ``GET /bib``, ``GET /refs/meta``, ``GET/PUT /refs/kept``, ``GET /refs.bib``."""

from __future__ import annotations

import io
import json
import zipfile
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx
from conftest import (
    force_status,
    make_targz,
    mk_api_task,
    mk_task_row,
    reg_artifact,
    store_call,
)

from texlate.core.fs import sha256_file
from texlate.server.reader import bibexport
from texlate.server.routers import refs

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest
    from starlette.testclient import TestClient

ARXIV = "2401.00004"

_BIB = r"""
@string{jmlr = {Journal of Machine Learning Research}}
@string{jmlr_alias = jmlr # " (Online)"}
@article{Alpha2024,
  title   = {Alpha {Nested {Title}}},
  author  = {Doe, Jane},
  journal = jmlr_alias,
  year    = {2024},
}
@misc{Beta2024, title = {Beta Paper}, year = {2023}}
"""

_BBL = r"""
\begin{thebibliography}{9}
\bibitem{Gamma2023} Gamma et al. Cool result. arXiv:2301.12345.
\bibitem{Delta2022} Delta et al. Old fashioned entry, no ids anywhere.
\end{thebibliography}
"""


def _mk_task(client: TestClient, **kw: object) -> str:
    store = client.app.state.store
    row = store_call(client, partial(mk_task_row, store, **kw))
    return str(row["id"])


def _mk_src_task(client: TestClient) -> str:
    tid = _mk_task(client)
    blob = make_targz({"refs.bib": _BIB, "main.bbl": _BBL})
    reg_artifact(client, tid, "src_tar", "src.tar", blob)
    return tid


def _mk_zip_bytes(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, text in members.items():
            zf.writestr(name, text.encode("utf-8"))
    return buf.getvalue()


def _mock_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)


def _fail_all(_req: httpx.Request) -> httpx.Response:
    return httpx.Response(502, text="upstream down")


def _install_refs_client(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    pool = client.app.state.deps.refs_clients
    pool._clients.clear()  # noqa: SLF001
    monkeypatch.setattr(pool, "_factory", lambda: _mock_client(handler))


# ------------------------------------------------------------ GET /bib & /reader bib_url


class TestBibEndpoint:
    def test_lazy_build_from_zh_src_zip_and_immutable_version(
        self, client: TestClient
    ) -> None:
        tid = _mk_task(client)
        bdir = client.app.state.data_dir / "tasks" / tid / "builds" / "rev-1"
        bdir.mkdir(parents=True, exist_ok=True)
        dual_bytes = json.dumps({"version": 1, "documents": {}, "chunks": []}).encode(
            "utf-8"
        )
        reg_artifact(client, tid, "dual_json", "builds/rev-1/dual.json", dual_bytes)
        zip_bytes = _mk_zip_bytes({"main.bbl": _BBL, "refs.bib": _BIB})
        reg_artifact(client, tid, "zh_src_zip", "builds/rev-1/zh-src.zip", zip_bytes)

        # Cold legacy task: /reader advertises unversioned /bib without extracting archives
        r0 = client.get(f"/api/task/{tid}/reader")
        assert r0.status_code == HTTPStatus.OK
        assert r0.json()["bib_url"] == f"/api/task/{tid}/bib"

        r1 = client.get(f"/api/task/{tid}/bib")
        assert r1.status_code == HTTPStatus.OK
        doc = r1.json()
        assert doc["v"] == 1
        assert doc["source"] == "bbl"
        assert doc["has_bib_src"] is True
        assert [e["key"] for e in doc["entries"]] == ["Gamma2023", "Delta2022"]

        bib_path = bdir / "bib.json"
        sha = sha256_file(bib_path)
        r_ver = client.get(f"/api/task/{tid}/bib?version={sha}")
        assert r_ver.status_code == HTTPStatus.OK
        assert "immutable" in r_ver.headers["Cache-Control"]

        r_bad = client.get(f"/api/task/{tid}/bib?version=deadbeef")
        assert r_bad.status_code == HTTPStatus.CONFLICT

        # Warm /reader emits versioned bib_url
        r2 = client.get(f"/api/task/{tid}/reader")
        assert r2.json()["bib_url"] == f"/api/task/{tid}/bib?version={sha}"

    def test_empty_bib_omits_bib_url_in_reader(self, client: TestClient) -> None:
        tid = _mk_task(client)
        dual_bytes = json.dumps({"version": 1, "documents": {}, "chunks": []}).encode(
            "utf-8"
        )
        reg_artifact(client, tid, "dual_json", "builds/rev-1/dual.json", dual_bytes)
        r1 = client.get(f"/api/task/{tid}/bib")
        assert r1.status_code == HTTPStatus.OK
        assert r1.json()["source"] == "none"
        assert r1.json()["entries"] == []

        r_reader = client.get(f"/api/task/{tid}/reader")
        assert r_reader.status_code == HTTPStatus.OK
        assert "bib_url" not in r_reader.json()

    def test_corrupt_zip_falls_through_cleanly(self, client: TestClient) -> None:
        tid = _mk_task(client)
        reg_artifact(client, tid, "zh_src_zip", "zh-src.zip", b"not-a-valid-zip")
        reg_artifact(client, tid, "src_tar", "src.tar", make_targz({"main.bbl": _BBL}))
        r = client.get(f"/api/task/{tid}/bib")
        assert r.status_code == HTTPStatus.OK
        assert r.json()["source"] == "bbl"


# ------------------------------------------------------------ GET /refs/meta cache guarantees


class TestRefsMetaCaching:
    def test_arxiv_neg_cache_never_masks_doi_crossref_hit(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Bug 1: ARXIV:<base> neg-cache must never mask DOI:<doi> Crossref hit."""
        tid = _mk_task(client)
        bbl = (
            r"\begin{thebibliography}{1}"
            r"\bibitem{DualKey} Author. Paper. arXiv:2401.12345. "
            r"doi:10.1000/dual-test."
            r"\end{thebibliography}"
        )
        reg_artifact(client, tid, "src_tar", "src.tar", make_targz({"main.bbl": bbl}))
        s2_calls = 0
        cr_calls = 0

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal s2_calls, cr_calls
            if "semanticscholar.org" in req.url.host:
                s2_calls += 1
                return httpx.Response(200, json=[None])
            if "crossref.org" in req.url.host:
                cr_calls += 1
                return httpx.Response(
                    200,
                    json={
                        "message": {
                            "title": ["Dual Hit Paper"],
                            "DOI": "10.1000/dual-test",
                        }
                    },
                )
            return httpx.Response(404)

        _install_refs_client(client, monkeypatch, handler)
        r1 = client.get(f"/api/task/{tid}/refs/meta")
        assert r1.status_code == HTTPStatus.OK
        assert r1.json()["meta"]["DualKey"]["title"] == "Dual Hit Paper"
        assert s2_calls == 1
        assert cr_calls == 1

        # Second read must still return the cached DOI hit despite ARXIV: being neg-cached
        r2 = client.get(f"/api/task/{tid}/refs/meta")
        assert r2.status_code == HTTPStatus.OK
        assert r2.json()["meta"]["DualKey"]["title"] == "Dual Hit Paper"
        assert cr_calls == 1

    def test_crossref_transient_error_not_neg_cached(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Bug 2: Crossref 429/5xx must NOT poison refs_neg_cache (only 404/410 may)."""
        tid = _mk_task(client)
        bbl = (
            r"\begin{thebibliography}{1}"
            r"\bibitem{RetryDoi} Author. Paper. doi:10.1000/transient-doi."
            r"\end{thebibliography}"
        )
        reg_artifact(client, tid, "src_tar", "src.tar", make_targz({"main.bbl": bbl}))
        mode = {"cr": 429}

        def handler(req: httpx.Request) -> httpx.Response:
            if "semanticscholar.org" in req.url.host:
                return httpx.Response(200, json=[None])
            if "crossref.org" in req.url.host:
                if mode["cr"] == HTTPStatus.TOO_MANY_REQUESTS:
                    return httpx.Response(429, text="rate limited")
                return httpx.Response(
                    200,
                    json={
                        "message": {
                            "title": ["Recovered Title"],
                            "DOI": "10.1000/transient-doi",
                        }
                    },
                )
            return httpx.Response(404)

        _install_refs_client(client, monkeypatch, handler)
        r1 = client.get(f"/api/task/{tid}/refs/meta")
        assert r1.json()["degraded"] is True
        assert (
            client.app.state.deps.refs_neg_cache.get("DOI:10.1000/transient-doi")
            is None
        )

        mode["cr"] = 200
        r2 = client.get(f"/api/task/{tid}/refs/meta")
        assert r2.json()["meta"]["RetryDoi"]["title"] == "Recovered Title"

    def test_crossref_404_is_neg_cached(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_task(client)
        bbl = (
            r"\begin{thebibliography}{1}"
            r"\bibitem{MissingDoi} Author. Paper. doi:10.1000/gone-doi."
            r"\end{thebibliography}"
        )
        reg_artifact(client, tid, "src_tar", "src.tar", make_targz({"main.bbl": bbl}))
        cr_calls = 0

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal cr_calls
            if "semanticscholar.org" in req.url.host:
                return httpx.Response(200, json=[None])
            if "crossref.org" in req.url.host:
                cr_calls += 1
                return httpx.Response(404)
            return httpx.Response(404)

        _install_refs_client(client, monkeypatch, handler)
        client.get(f"/api/task/{tid}/refs/meta")
        assert cr_calls == 1
        assert client.app.state.deps.refs_neg_cache.get("DOI:10.1000/gone-doi") == {}
        client.get(f"/api/task/{tid}/refs/meta")
        assert cr_calls == 1

    def test_s2_miss_beyond_cr_cap_never_neg_caches_doi(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Bug 3: items beyond _CR_FALLBACK_MAX=24 must NOT be poisoned in refs_neg_cache."""
        tid = _mk_task(client)
        items = [
            rf"\bibitem{{k{i}}} Author {i}. Paper. doi:10.1000/cap-{i}."
            for i in range(30)
        ]
        bbl = (
            "\\begin{thebibliography}{30}\n"
            + "\n".join(items)
            + "\n\\end{thebibliography}"
        )
        reg_artifact(client, tid, "src_tar", "src.tar", make_targz({"main.bbl": bbl}))

        def handler(req: httpx.Request) -> httpx.Response:
            if "semanticscholar.org" in req.url.host:
                body = json.loads(req.content)
                return httpx.Response(200, json=[None] * len(body["ids"]))
            if "crossref.org" in req.url.host:
                return httpx.Response(404)
            return httpx.Response(404)

        _install_refs_client(client, monkeypatch, handler)
        r = client.get(f"/api/task/{tid}/refs/meta")
        assert r.json()["degraded"] is True
        neg = client.app.state.deps.refs_neg_cache
        # First 24 were queried on Crossref and returned 404 -> neg-cached
        assert neg.get("DOI:10.1000/cap-0") == {}
        # Remaining 6 were never queried on Crossref -> MUST NOT be neg-cached
        for i in range(24, 30):
            assert neg.get(f"DOI:10.1000/cap-{i}") is None

    def test_batches_over_450_without_422(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_task(client)
        n_items = 460
        items = [
            rf"\bibitem{{b{i}}} A. P. arXiv:2401.{10000 + i}." for i in range(n_items)
        ]
        bbl = (
            "\\begin{thebibliography}{460}\n"
            + "\n".join(items)
            + "\n\\end{thebibliography}"
        )
        reg_artifact(client, tid, "src_tar", "src.tar", make_targz({"main.bbl": bbl}))
        batch_sizes: list[int] = []

        def handler(req: httpx.Request) -> httpx.Response:
            if "semanticscholar.org" in req.url.host:
                ids = json.loads(req.content)["ids"]
                batch_sizes.append(len(ids))
                return httpx.Response(
                    200,
                    json=[{"title": f"T-{sid}"} for sid in ids],
                )
            return httpx.Response(404)

        _install_refs_client(client, monkeypatch, handler)
        r = client.get(f"/api/task/{tid}/refs/meta")
        assert r.status_code == HTTPStatus.OK
        assert batch_sizes == [450, 10]
        assert len(r.json()["meta"]) == n_items


# ------------------------------------------------------------ kept CRUD


class TestKeptCrud:
    def test_put_get_idempotent_and_legacy_alias_mapping(
        self, client: TestClient
    ) -> None:
        tid = _mk_task(client)
        bbl = (
            r"\begin{thebibliography}{1}\bibitem{bib20} Entry 20.\end{thebibliography}"
        )
        reg_artifact(client, tid, "src_tar", "src.tar", make_targz({"main.bbl": bbl}))
        client.get(f"/api/task/{tid}/bib")

        r = client.put(
            f"/api/task/{tid}/refs/kept",
            json={"key": "Alpha2024", "kept": True},
        )
        assert r.status_code == HTTPStatus.OK
        assert r.json() == {"kept": True}
        assert client.get(f"/api/task/{tid}/refs/kept").json() == {
            "keys": ["Alpha2024"]
        }

        # Legacy prefixed row in SQLite maps cleanly to canonical key
        store = client.app.state.store
        store_call(client, store.kept.kept_put, tid, "bib.bib20", {"label": "old"})
        keys = client.get(f"/api/task/{tid}/refs/kept").json()["keys"]
        assert "bib20" in keys
        assert "bib.bib20" not in keys

        # Unkeeping canonical key removes legacy prefixed alias too
        r_del = client.put(
            f"/api/task/{tid}/refs/kept",
            json={"key": "bib20", "kept": False},
        )
        assert r_del.status_code == HTTPStatus.OK
        assert r_del.json() == {"kept": False}
        assert "bib20" not in client.get(f"/api/task/{tid}/refs/kept").json()["keys"]

        # Old DELETE route and POST /api/refs/lookup are gone
        assert client.delete(f"/api/task/{tid}/refs/kept/Alpha2024").status_code in (
            HTTPStatus.NOT_FOUND,
            HTTPStatus.METHOD_NOT_ALLOWED,
        )
        assert client.post("/api/refs/lookup", json={"refs": []}).status_code in (
            HTTPStatus.NOT_FOUND,
            HTTPStatus.METHOD_NOT_ALLOWED,
        )

    def test_validation(self, client: TestClient) -> None:
        tid = _mk_task(client)
        base = f"/api/task/{tid}/refs/kept"
        assert (
            client.put(base, json={"kept": True}).status_code == HTTPStatus.BAD_REQUEST
        )
        assert (
            client.put(base, json={"key": "x" * 161, "kept": True}).status_code
            == HTTPStatus.BAD_REQUEST
        )
        assert (
            client.put(base, json={"key": "k", "kept": "yes"}).status_code
            == HTTPStatus.BAD_REQUEST
        )
        assert (
            client.get("/api/task/t_deadbeefdeadbeef/refs/kept").status_code
            == HTTPStatus.NOT_FOUND
        )

    def test_cascade_on_task_delete(self, client: TestClient) -> None:
        tid = _mk_task(client)
        client.put(
            f"/api/task/{tid}/refs/kept",
            json={"key": "k1", "kept": True},
        )
        force_status(client, tid, "done")
        assert client.delete(f"/api/task/{tid}").status_code == HTTPStatus.OK
        store = client.app.state.store
        assert store_call(client, store.kept.kept_list, tid) == {}


class TestKeptTenant:
    def test_cross_tenant_404(self, server_client: TestClient) -> None:
        tid = mk_api_task(
            server_client, ARXIV, model="m", headers={"X-Texlate-Key": "k-A"}
        )
        ha, hb = {"X-Texlate-Key": "k-A"}, {"X-Texlate-Key": "k-B"}
        assert (
            server_client.put(
                f"/api/task/{tid}/refs/kept",
                json={"key": "k1", "kept": True},
                headers=ha,
            ).status_code
            == HTTPStatus.OK
        )
        for method, url in (
            ("GET", f"/api/task/{tid}/bib"),
            ("GET", f"/api/task/{tid}/refs/meta"),
            ("GET", f"/api/task/{tid}/refs/kept"),
            ("PUT", f"/api/task/{tid}/refs/kept"),
            ("GET", f"/api/task/{tid}/refs.bib"),
        ):
            r = server_client.request(
                method,
                url,
                headers=hb,
                json={"key": "x", "kept": True} if method == "PUT" else None,
            )
            assert r.status_code == HTTPStatus.NOT_FOUND, (method, url)


# ------------------------------------------------------------ refs.bib


class TestRefsBib:
    def test_lane_a_verbatim_and_transitive_strings(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_src_task(client)
        _install_refs_client(client, monkeypatch, _fail_all)
        r = client.get(f"/api/task/{tid}/refs.bib?keys=Alpha2024")
        assert r.status_code == HTTPStatus.OK
        assert r.headers["content-type"].startswith("text/x-bibtex")
        assert r.headers["X-Refs-Degraded"] == "0"
        body = r.text
        assert "@article{Alpha2024," in body
        assert "journal = jmlr_alias" in body
        assert "@string{jmlr_alias" in body
        assert "@string{jmlr =" in body

    def test_remote_hit_rewrites_key_safely(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_src_task(client)

        def handler(req: httpx.Request) -> httpx.Response:
            assert "doi.org" in req.url.host
            return httpx.Response(
                200,
                text="@article{datacite_key,\n"
                "  title = {Gamma {Paper}},\n  year = {2023}\n}",
            )

        _install_refs_client(client, monkeypatch, handler)
        r = client.get(f"/api/task/{tid}/refs.bib?keys=Gamma2023")
        assert r.headers["X-Refs-Degraded"] == "0"
        assert "@article{Gamma2023," in r.text
        assert "datacite_key" not in r.text

        # Backslash in key must never break re.sub
        rewritten = bibexport.rewrite_key("@misc{old, title={T}}", r"foo\1bar")
        assert rewritten.startswith("@misc{foo_1bar,")
        assert (
            bibexport.bibtex_title(
                "@article{k, title = {A {Nested} Title}, year={2024}}"
            )
            == "A Nested Title"
        )

    def test_remote_failure_degrades_with_structured_ids(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_src_task(client)
        _install_refs_client(client, monkeypatch, _fail_all)
        r = client.get(f"/api/task/{tid}/refs.bib?keys=Gamma2023")
        assert r.status_code == HTTPStatus.OK
        assert r.headers["X-Refs-Degraded"] == "1"
        assert "@misc{Gamma2023," in r.text
        assert "eprint = {2301.12345}" in r.text

        r_delta = client.get(f"/api/task/{tid}/refs.bib?keys=Delta2022")
        assert "note = {" in r_delta.text

    def test_no_id_no_text_shell(self, client: TestClient) -> None:
        tid = _mk_task(client)
        r = client.get(f"/api/task/{tid}/refs.bib?keys=GhostKey")
        assert r.headers["X-Refs-Degraded"] == "0"
        assert "@misc{GhostKey}" in r.text

    def test_kept_default_and_all(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_src_task(client)
        _install_refs_client(client, monkeypatch, _fail_all)
        client.put(
            f"/api/task/{tid}/refs/kept",
            json={"key": "Alpha2024", "kept": True},
        )
        r = client.get(f"/api/task/{tid}/refs.bib")
        assert "Alpha2024" in r.text
        assert "Gamma2023" not in r.text

        r_all = client.get(f"/api/task/{tid}/refs.bib?all=1")
        for k in ("Gamma2023", "Delta2022", "Alpha2024"):
            assert k in r_all.text, k

    def test_download_and_truncation(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_src_task(client)
        _install_refs_client(client, monkeypatch, _fail_all)
        r = client.get(f"/api/task/{tid}/refs.bib?keys=Alpha2024&download=1")
        cd = r.headers["Content-Disposition"]
        assert cd.startswith('attachment; filename="texlate-')
        assert cd.endswith('-refs.bib"')

        many = ",".join(f"k{i}" for i in range(refs._MAX_REFS + 5))  # noqa: SLF001
        r_trunc = client.get(f"/api/task/{tid}/refs.bib?keys={many}")
        assert r_trunc.headers["X-Refs-Truncated"] == "1"
        assert "truncated" in r_trunc.text.split("\n")[1]

    def test_crossref_gate_rejects_low_overlap(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tid = _mk_src_task(client)

        def handler(req: httpx.Request) -> httpx.Response:
            if "crossref.org" in req.url.host:
                return httpx.Response(
                    200,
                    json={"message": {"items": [{"DOI": "10.1/unrelated"}]}},
                )
            return httpx.Response(200, text="@article{x,\n title = {Quantum Zebra},\n}")

        _install_refs_client(client, monkeypatch, handler)
        r = client.get(f"/api/task/{tid}/refs.bib?keys=Delta2022")
        assert r.headers["X-Refs-Degraded"] == "1"
        assert "Quantum Zebra" not in r.text
        assert "@misc{Delta2022," in r.text
