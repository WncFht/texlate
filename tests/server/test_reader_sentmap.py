"""``/api/task/{id}/reader`` 与 ``/api/task/{id}/sentmap`` + 瘦身保活测试。"""

from __future__ import annotations

import json
from functools import partial
from typing import TYPE_CHECKING

from conftest import force_status, make_app, reg_artifact, store_call
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from starlette.testclient import TestClient

from texlate.core.fs import sha256_file
from texlate.server._common import slim_terminal_tasks
from texlate.server.routers import reader as reader_mod
from texlate.server.store import new_task_id

if TYPE_CHECKING:
    from pathlib import Path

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
    return tid, tdir, build_dir, build_dir / "dual.json"


def test_reader_and_sentmap_immutable_409_and_lazy_compute(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    app = make_app(tmp_path)
    with TestClient(app) as client:
        tid, _tdir, build_dir, _dual = _setup_published_task(client, tmp_path)

        # 1) /reader 触发单遍 align_for_build 并返回 sentmap_url
        r = client.get(f"/api/task/{tid}/reader")
        assert r.status_code == 200  # noqa: PLR2004
        body = r.json()
        sm_url = body.get("sentmap_url")
        assert isinstance(sm_url, str)
        assert sm_url.startswith(f"/api/task/{tid}/sentmap?version=")
        version = sm_url.split("version=", 1)[1]
        sm_path = build_dir / "sentmap.json"
        assert sm_path.is_file()
        assert version == sha256_file(sm_path)

        # 2) 匹配 ?version= → 200 + private, immutable
        r_ok = client.get(sm_url)
        assert r_ok.status_code == 200  # noqa: PLR2004
        assert r_ok.headers.get("cache-control") == "private, immutable"
        data = r_ok.json()
        assert data["v"] == 1
        assert len(data["beads"]) >= 1

        # 3) 版本不符 → 409 version_mismatch
        r_bad = client.get(f"/api/task/{tid}/sentmap?version=deadbeef")
        assert r_bad.status_code == 409  # noqa: PLR2004
        assert r_bad.json().get("code") == "version_mismatch"

        # 4) 删除 sentmap.json 后直接请求 /sentmap → 懒算重建并返回 200
        sm_path.unlink()
        assert not sm_path.is_file()
        r_lazy = client.get(f"/api/task/{tid}/sentmap")
        assert r_lazy.status_code == 200  # noqa: PLR2004
        assert sm_path.is_file()
        assert r_lazy.json()["v"] == 1

        # 5) sentmap.json 不入 /api/files 下载清单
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
    """并发删除导致 ``sha256_file`` 抛 ``OSError`` 时返回 404 而非 500。"""
    app = make_app(tmp_path)
    with TestClient(app) as client:
        tid, _tdir, build_dir, _dual = _setup_published_task(client, tmp_path)
        sm_path = build_dir / "sentmap.json"
        sm_path.write_text('{"v":1,"beads":[]}', encoding="utf-8")

        def _boom(_path: Path) -> str:
            raise OSError

        monkeypatch.setattr(reader_mod, "sha256_file", _boom)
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
        r = client.get(f"/api/task/{tid}/reader")
        assert r.status_code == 200  # noqa: PLR2004
        assert seen_roots == [tdir]
        assert seen_roots[0] != build_dir


def test_sentmap_404_fast_path_skips_recompute_when_fresh_cache_has_no_sentmap(
    tmp_path: Path,
    clean_env: pytest.MonkeyPatch,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """原生 ``tlxs.*`` 缓存新鲜且无 ``sentmap_sha256`` 时，``/sentmap`` 直接 404 不重算。"""
    import importlib.util  # noqa: PLC0415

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
                        "geometry": importlib.util.find_spec("pymupdf") is not None,
                    },
                    "seqpos": {"0": {"o": {"page": 1, "fraction": 0.1}}},
                    "sentmap_skipped": "native_tlxs",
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
