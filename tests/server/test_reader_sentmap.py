"""``/api/task/{id}/reader`` 与 ``/api/task/{id}/sentmap`` + 瘦身保活测试。"""

from __future__ import annotations

import asyncio
import json
import threading
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from conftest import force_status, make_app, reg_artifact, store_call
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from starlette.testclient import TestClient

from texlate.compile.align import assemble as align_assemble
from texlate.core.fs import sha256_file
from texlate.server.common import slim_terminal_tasks
from texlate.server.routers import reader as reader_mod
from texlate.server.store import new_task_id

if TYPE_CHECKING:
    import pytest


def _make_pdf(path: Path, text: str, *, seq: int = 0) -> Path:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)  # noqa: SLF001
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    stream = DecodedStreamObject()
    mcid = 50000 + seq
    stream.set_data(
        f"BT /F1 12 Tf 1 0 0 1 72 700 Tm /TLXC <</MCID {mcid}>> BDC ({text}) Tj EMC ET".encode(
            "latin1"
        )
    )
    page[NameObject("/Contents")] = writer._add_object(stream)  # noqa: SLF001
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _setup_published_task(
    client: TestClient, tmp_path: Path
) -> tuple[str, Path, Path, Path]:
    tid = new_task_id()
    tdir = client.app.state.data_dir / "tasks" / tid
    build_dir = tdir / "builds" / "r1"
    build_dir.mkdir(parents=True, exist_ok=True)
    en_pdf = _make_pdf(tmp_path / "en.pdf", "Hello world sentence.")
    zh_pdf = _make_pdf(tmp_path / "zh.pdf", "Hello translated sentence.")
    dual = {
        "version": 1,
        "documents": {
            "original": {"version": sha256_file(en_pdf), "pages": 1},
            "translated": {"version": sha256_file(zh_pdf), "pages": 1},
        },
        "alignment": {"kind": "pages"},
        "chunks": [
            {
                "seq": 0,
                "kind": "para",
                "en": "Hello world sentence.",
                "zh": "Hello translated sentence.",
            }
        ],
    }
    dual_bytes = json.dumps(dual).encode("utf-8")

    store_call(
        client,
        lambda: client.app.state.store.create_task(
            task_id=tid,
            kind="upload_tex",
            target_lang="zh",
            model="test-model",
            title="sentmap-test",
        ),
    )
    force_status(client, tid, "done")
    reg_artifact(client, tid, "en_pdf", "builds/r1/en.pdf", en_pdf.read_bytes())
    reg_artifact(client, tid, "zh_pdf", "builds/r1/zh.pdf", zh_pdf.read_bytes())
    reg_artifact(client, tid, "dual_json", "builds/r1/dual.json", dual_bytes)
    pos_txt = (
        "SB 1 1 4718592 45875200 786432 30670848 30670848 4718592 1\n"
        "SE 1 1 14417920 45875200 786432 30670848 30670848 4718592 1\n"
    )
    (build_dir / "en.pos").write_text(pos_txt, encoding="utf-8")
    (build_dir / "zh.pos").write_text(pos_txt, encoding="utf-8")
    return tid, tdir, build_dir, build_dir / "dual.json"


def test_reader_and_sentmap_immutable_409_and_lazy_compute(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    app = make_app(tmp_path)
    with TestClient(app) as client:
        tid, _tdir, build_dir, _dual = _setup_published_task(client, tmp_path)

        # 1) /reader 仅查缓存：未命中立即返回 align_pending=True 且不落盘 sentmap
        r_cold = client.get(f"/api/task/{tid}/reader")
        assert r_cold.status_code == 200  # noqa: PLR2004
        cold_body = r_cold.json()
        assert cold_body["seqpos"] == {}
        assert cold_body.get("align_pending") is True
        assert "sentmap_url" not in cold_body
        sm_path = build_dir / "sentmap.json"
        assert not sm_path.is_file()

        # 2) /align 触发单遍 align_for_build 并返回 sentmap_url，随后 /reader 命中缓存
        r_align = client.get(f"/api/task/{tid}/align")
        assert r_align.status_code == 200  # noqa: PLR2004
        align_body = r_align.json()
        sm_url = align_body.get("sentmap_url")
        assert isinstance(sm_url, str)
        assert sm_url.startswith(f"/api/task/{tid}/sentmap?version=")
        version = sm_url.split("version=", 1)[1]
        assert sm_path.is_file()
        assert version == sha256_file(sm_path)

        r_warm = client.get(f"/api/task/{tid}/reader")
        assert r_warm.status_code == 200  # noqa: PLR2004
        warm_body = r_warm.json()
        assert warm_body.get("sentmap_url") == sm_url
        assert "align_pending" not in warm_body
        assert warm_body["seqpos"] == align_body["seqpos"]

        # 3) 匹配 ?version= → 200 + private, max-age=31536000, immutable
        r_ok = client.get(sm_url)
        assert r_ok.status_code == 200  # noqa: PLR2004
        assert (
            r_ok.headers.get("cache-control") == "private, max-age=31536000, immutable"
        )
        data = r_ok.json()
        assert data["v"] == 2  # noqa: PLR2004
        assert len(data["sents"]) >= 1

        # 4) 版本不符 → 409 version_mismatch
        r_bad = client.get(f"/api/task/{tid}/sentmap?version=deadbeef")
        assert r_bad.status_code == 409  # noqa: PLR2004
        assert r_bad.json().get("code") == "version_mismatch"

        # 5) 删除 sentmap.json 后直接请求 /sentmap → 懒算重建并返回 200
        sm_path.unlink()
        assert not sm_path.is_file()
        r_lazy = client.get(f"/api/task/{tid}/sentmap")
        assert r_lazy.status_code == 200  # noqa: PLR2004
        assert sm_path.is_file()
        assert r_lazy.json()["v"] == 2  # noqa: PLR2004

        # 6) sentmap.json 不入 /api/files 下载清单
        files_resp = client.get(f"/api/files/{tid}").json()["artifacts"]
        assert "sentmap_json" not in files_resp
        assert "sentmap.json" not in files_resp


def test_slim_terminal_tasks_keeps_sentmap(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    app = make_app(tmp_path)
    with TestClient(app) as client:
        _tid, tdir, build_dir, _dual = _setup_published_task(client, tmp_path)
        sm_path = build_dir / "sentmap.json"
        sp_path = build_dir / "seqpos.json"
        root_sm = tdir / "sentmap.json"
        indexes = [build_dir / name for name in ("en.refs.json", "zh.refs.json")]
        for index in indexes:
            index.write_text("{}")
        junk = build_dir / "scratch.tmp"
        sm_path.write_text('{"v":1,"beads":[]}', encoding="utf-8")
        sp_path.write_text('{"v":4,"seqpos":{}}', encoding="utf-8")
        root_sm.write_text('{"v":1,"beads":[]}', encoding="utf-8")
        junk.write_bytes(b"x" * 2048)

        slimmed, freed = client.portal.call(
            partial(
                slim_terminal_tasks,
                app.state.store,
                app.state.data_dir / "tasks",
                runner=app.state.runner,
            )
        )
        assert slimmed == 1
        assert freed >= 2048  # noqa: PLR2004
        assert sm_path.is_file()
        assert sp_path.is_file()
        assert root_sm.is_file()
        assert all(index.is_file() for index in indexes)
        assert not junk.exists()


def test_sentmap_toctou_oserror_returns_404(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发删除导致 ``read_sentmap_state`` 读盘抛 ``OSError`` 时返回 404 而非 500。"""
    app = make_app(tmp_path)
    with TestClient(app) as client:
        tid, _tdir, build_dir, _dual = _setup_published_task(client, tmp_path)
        sm_path = build_dir / "sentmap.json"
        sm_path.write_text('{"v":1,"beads":[]}', encoding="utf-8")

        orig_read_bytes = Path.read_bytes

        def _boom(self: Path) -> bytes:
            if self == sm_path:
                raise OSError
            return orig_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", _boom)
        monkeypatch.setattr(reader_mod, "_run_align_for_build", lambda *_a, **_kw: None)
        r = client.get(f"/api/task/{tid}/sentmap")
        assert r.status_code == 404  # noqa: PLR2004
        assert r.json().get("code") == "not_found"


def test_reader_passes_base_source_root_not_build_dir(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_run_align_for_build`` 直接传入 ``task_dir``（统一交由 ``docorder`` 按 base→zh→task_dir 解析），绝不传入 ``builds/<rev>``。"""
    app = make_app(tmp_path)
    with TestClient(app) as client:
        tid, tdir, build_dir, _dual = _setup_published_task(client, tmp_path)
        base_dir = tdir / "base"
        base_dir.mkdir(parents=True, exist_ok=True)
        (base_dir / "main.tex").write_text(
            r"\documentclass{article}\begin{document}ok\end{document}",
            encoding="utf-8",
        )
        seen_roots: list[Path | None] = []
        orig_align = reader_mod.align_for_build

        def _spy_align(*args: object, **kwargs: object) -> object:
            seen_roots.append(kwargs.get("source_root"))  # type: ignore[arg-type]
            return orig_align(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(reader_mod, "align_for_build", _spy_align)
        r_reader = client.get(f"/api/task/{tid}/reader")
        assert r_reader.status_code == 200  # noqa: PLR2004
        assert seen_roots == []
        r = client.get(f"/api/task/{tid}/align")
        assert r.status_code == 200  # noqa: PLR2004
        assert seen_roots == [tdir]
        assert seen_roots[0] != build_dir


def test_reader_cold_open_skips_align_and_warm_open_skips_sentmap_sha(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """冷开 ``/reader`` 零调用 ``align_for_build``；热开跳过 ``sentmap.json`` 全量 sha256。"""
    app = make_app(tmp_path)
    with TestClient(app) as client:
        tid, _tdir, build_dir, _dual = _setup_published_task(client, tmp_path)

        def _forbid_align(*_a: object, **_k: object) -> None:
            msg = "align_for_build must not run on GET /reader"
            raise AssertionError(msg)

        orig_align = reader_mod.align_for_build
        monkeypatch.setattr(reader_mod, "align_for_build", _forbid_align)
        r_cold = client.get(f"/api/task/{tid}/reader")
        assert r_cold.status_code == 200  # noqa: PLR2004
        assert r_cold.json()["seqpos"] == {}
        assert r_cold.json()["align_pending"] is True

        # 恢复 align_for_build 后经 /align 落盘缓存
        monkeypatch.setattr(reader_mod, "align_for_build", orig_align)
        r_align = client.get(f"/api/task/{tid}/align")
        assert r_align.status_code == 200  # noqa: PLR2004
        sm_url = r_align.json()["sentmap_url"]
        sm_path = build_dir / "sentmap.json"
        assert sm_path.is_file()

        # 热开 /reader 不应调用 align_for_build，也不应对 sentmap.json 流式计算 sha256
        monkeypatch.setattr(reader_mod, "align_for_build", _forbid_align)
        orig_sha = align_assemble._sha256_file  # noqa: SLF001

        def _no_sentmap_sha(path: Path) -> str:
            if path == sm_path:
                msg = "fast cache check must not hash sentmap.json"
                raise AssertionError(msg)
            return orig_sha(path)

        monkeypatch.setattr(align_assemble, "_sha256_file", _no_sentmap_sha)
        r_warm = client.get(f"/api/task/{tid}/reader")
        assert r_warm.status_code == 200  # noqa: PLR2004
        warm_body = r_warm.json()
        assert warm_body["sentmap_url"] == sm_url
        assert "align_pending" not in warm_body
        assert warm_body["seqpos"] == r_align.json()["seqpos"]

        # GET /sentmap 仍执行完整单次读字节 sha256 + v2 校验
        seen_paths: list[Path] = []
        orig_read_state = reader_mod.read_sentmap_state

        def _spy_read_state(path: Path) -> tuple[str | None, bool]:
            seen_paths.append(path)
            return orig_read_state(path)

        monkeypatch.setattr(reader_mod, "read_sentmap_state", _spy_read_state)
        assert client.get(sm_url).status_code == 200  # noqa: PLR2004
        assert sm_path in seen_paths


def test_align_coalesces_concurrent_requests_and_404_missing_task(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发 ``GET /align`` 对同任务仅计算一次；未知任务返回 404。"""
    app = make_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/task/t_0000000000000000/align").status_code == 404  # noqa: PLR2004
        tid, _tdir, _build_dir, _dual = _setup_published_task(client, tmp_path)

        calls = 0
        calls_lock = threading.Lock()
        entered = threading.Event()
        release = threading.Event()
        orig_run = reader_mod._run_align_for_build  # noqa: SLF001

        def _slow_align(*args: object, **kwargs: object) -> object:
            nonlocal calls
            with calls_lock:
                calls += 1
            entered.set()
            assert release.wait(timeout=5)
            return orig_run(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(reader_mod, "_run_align_for_build", _slow_align)

        async def _run_concurrent() -> list[httpx.Response]:
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1"
            ) as ac:
                t1 = asyncio.create_task(ac.get(f"/api/task/{tid}/align"))
                await asyncio.to_thread(entered.wait, 5)
                t2 = asyncio.create_task(ac.get(f"/api/task/{tid}/align"))
                await asyncio.sleep(0.05)
                release.set()
                return list(await asyncio.gather(t1, t2))

        resps = client.portal.call(_run_concurrent)
        assert [r.status_code for r in resps] == [200, 200]
        assert calls == 1
        assert resps[0].json() == resps[1].json()
        assert (
            resps[0]
            .json()["sentmap_url"]
            .startswith(f"/api/task/{tid}/sentmap?version=")
        )


def test_sentmap_404_fast_path_skips_recompute_when_fresh_cache_has_no_sentmap(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """原生 ``tlxs.*`` 缓存新鲜且无 ``sentmap_sha256`` 时，``/sentmap`` 直接 404 不重算。"""
    from texlate.compile.align import SEQPOS_CACHE_VERSION  # noqa: PLC0415

    app = make_app(tmp_path)
    with TestClient(app) as client:
        tid, _tdir, build_dir, dual_path = _setup_published_task(client, tmp_path)
        en_sha = sha256_file(build_dir / "en.pdf")
        zh_sha = sha256_file(build_dir / "zh.pdf")
        dual_sha = sha256_file(dual_path)
        (build_dir / "seqpos.json").write_text(
            json.dumps(
                {
                    "v": SEQPOS_CACHE_VERSION,
                    "fingerprint": {
                        "v": SEQPOS_CACHE_VERSION,
                        "en_sha256": en_sha,
                        "zh_sha256": zh_sha,
                        "dual_sha256": dual_sha,
                    },
                    "seqpos": {"0": {"o": {"page": 1, "fraction": 0.1}}},
                    "sentmap_absent": True,
                }
            ),
            encoding="utf-8",
        )

        def _boom(*_a: object, **_k: object) -> None:
            msg = "_run_align_for_build must not be called on fresh native tlxs cache"
            raise AssertionError(msg)

        monkeypatch.setattr(reader_mod, "_run_align_for_build", _boom)
        r = client.get(f"/api/task/{tid}/sentmap")
        assert r.status_code == 404  # noqa: PLR2004
        assert r.json().get("code") == "not_found"


def test_sentmap_v1_lazy_upgrade_to_v2_and_openapi_models(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    """旧盘 v1 ``sentmap.json`` 在双 PDF 与 ``dual.json`` 齐全时透明懒升版至 v2；缺失 PDF 时返回 404；OpenAPI 暴露 ``SentMapV2``。"""
    from texlate.server.schemas import SentMapV2  # noqa: PLC0415

    app = make_app(tmp_path)
    openapi = app.openapi()
    schemas = openapi["components"]["schemas"]
    assert {"SentMapV2", "GeomapSent", "GeomapMath"} <= set(schemas)
    sentmap_200 = openapi["paths"]["/api/task/{task_id}/sentmap"]["get"]["responses"][
        "200"
    ]
    assert (
        sentmap_200["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/SentMapV2"
    )

    with TestClient(app) as client:
        tid, _tdir, build_dir, _dual = _setup_published_task(client, tmp_path)
        sm_path = build_dir / "sentmap.json"
        sm_path.write_text(
            '{"v":1,"beads":[{"s":0,"e":[[1,10,10,20,20]],"z":[]}]}', encoding="utf-8"
        )

        r = client.get(f"/api/task/{tid}/sentmap")
        assert r.status_code == 200  # noqa: PLR2004
        upgraded = r.json()
        assert upgraded["v"] == 2  # noqa: PLR2004
        SentMapV2.model_validate(upgraded)
        assert json.loads(sm_path.read_text(encoding="utf-8"))["v"] == 2  # noqa: PLR2004

        # 若旧盘 v1 且双 PDF 缺失导致不可重算，返回 404
        sm_path.write_text('{"v":1,"beads":[]}', encoding="utf-8")
        (build_dir / "en.pdf").unlink()
        r_miss = client.get(f"/api/task/{tid}/sentmap")
        assert r_miss.status_code == 404  # noqa: PLR2004
        assert r_miss.json().get("code") == "not_found"


def test_write_align_cache_unlinks_stale_v1_sentmap_on_absent(
    tmp_path: Path,
) -> None:
    """``sentmap is None`` 时须清理旧盘残留 v1 ``sentmap.json`` 并写入 ``sentmap_absent: true``。"""
    sm_path = tmp_path / "sentmap.json"
    cache_path = tmp_path / "seqpos.json"
    sm_path.write_text('{"v":1,"beads":[]}', encoding="utf-8")
    align_assemble._write_align_cache(  # noqa: SLF001
        cache_path,
        sm_path,
        {"v": 10},
        {"0": {}},
        None,
    )
    assert not sm_path.exists()
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached.get("sentmap_absent") is True
    assert "sentmap_skipped" not in cached
