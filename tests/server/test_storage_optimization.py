"""存储优化测试：``src.tar`` 硬链接、存活源包去重与按需重建 ``zh-src.zip``。"""

from __future__ import annotations

import errno
import io
import tempfile
import threading
import zipfile
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from texlate.arxiv.fetch import AcquireResult, AcquireStatus
from texlate.core.fs import sha256_file
from texlate.pipeline.tex.base import parse_base
from texlate.server import sweep
from texlate.server.app import create_app
from texlate.server.events import EventBus
from texlate.server.runner import fetch as fetch_mod
from texlate.server.runner.core import TaskRunner
from texlate.server.runner.state import Secrets
from texlate.server.store import Store, new_task_id

if TYPE_CHECKING:
    from collections.abc import Callable


def _dummy_secrets() -> Secrets:
    return Secrets(model="stub")


def test_link_or_copy_handles_same_file_stale_dst_and_exdev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "raw.tar.gz"
    src.write_bytes(b"archive-bytes-1")
    dst = tmp_path / "src.tar"
    dst.write_bytes(b"stale-bytes")

    fetch_mod._link_or_copy(src, dst)  # noqa: SLF001 -- 直接覆盖硬链接回退原语
    assert dst.stat().st_ino == src.stat().st_ino
    assert dst.read_bytes() == b"archive-bytes-1"

    # 目标已指向同一 inode 时应幂等返回
    fetch_mod._link_or_copy(src, dst)  # noqa: SLF001 -- 直接覆盖幂等分支
    assert dst.stat().st_ino == src.stat().st_ino

    # 跨文件系统等 OSError 时应回退复制
    dst2 = tmp_path / "fallback.tar"

    def _fail_link(_s: Path, _d: Path) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(fetch_mod.os, "link", _fail_link)
    fetch_mod._link_or_copy(src, dst2)  # noqa: SLF001 -- 验证 EXDEV 回退复制
    assert dst2.stat().st_ino != src.stat().st_ino
    assert dst2.read_bytes() == b"archive-bytes-1"


@pytest.mark.asyncio
async def test_fetch_tex_source_hardlinks_src_tar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_entry_dir = tmp_path / "cache" / "src" / "2401.00001v1"
    extracted = cache_entry_dir / "extracted"
    extracted.mkdir(parents=True)
    (extracted / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}Hello.\\end{document}",
        encoding="utf-8",
    )
    raw_tar = cache_entry_dir / "raw.tar.gz"
    raw_tar.write_bytes(b"\x1f\x8b" + b"x" * 2048)

    entry = SimpleNamespace(
        arxiv_id="2401.00001",
        resolved_version=1,
        dir=cache_entry_dir,
        meta={"title": "Demo"},
        raw_path=raw_tar,
        extracted_dir=extracted,
    )

    monkeypatch.setattr(
        fetch_mod,
        "acquire_source",
        lambda *_a, **_kw: AcquireResult(
            arxiv_id="2401.00001", status=AcquireStatus.HIT, entry=entry
        ),  # type: ignore[arg-type]
    )
    monkeypatch.setattr(fetch_mod, "fetch_metadata", lambda *_a, **_kw: None)

    store = Store(tmp_path / "texlate.db")
    store.open()
    try:
        tid = new_task_id()
        row = store.create_task(
            task_id=tid,
            kind="arxiv",
            target_lang="zh-CN",
            model="stub",
            arxiv_id="2401.00001",
        )
        runner = TaskRunner(store, EventBus(store), tmp_path)
        task_root = tmp_path / "tasks" / tid
        await fetch_mod.fetch_tex_source(
            runner, tid, row, _dummy_secrets(), task_root, threading.Event()
        )
        dst_tar = task_root / "src.tar"
        assert dst_tar.is_file()
        assert dst_tar.stat().st_ino == raw_tar.stat().st_ino
        assert raw_tar.stat().st_nlink >= 2  # noqa: PLR2004 -- 缓存原件 + 任务硬链
        rec = store.files.file_record(tid, "src_tar")
        assert rec is not None
        assert rec["sha256"] == sha256_file(raw_tar)
    finally:
        store.close()


def test_dedup_live_src_tars_links_duplicates_and_skips_steady_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path / "texlate.db")
    store.open()
    try:
        tasks_dir = tmp_path / "tasks"
        same_blob = b"shared-arxiv-tar-payload" * 128
        other_blob = b"different-arxiv-tar-payload" * 64
        tids = [new_task_id() for _ in range(4)]
        for tid, blob in (
            (tids[0], same_blob),
            (tids[1], same_blob),
            (tids[2], other_blob),
            (tids[3], same_blob),
        ):
            store.create_task(task_id=tid, kind="arxiv", target_lang="zh-CN", model="m")
            tdir = tasks_dir / tid
            tdir.mkdir(parents=True)
            tar = tdir / "src.tar"
            if tid == tids[3]:
                # 符号链接必须被跳过，不得替换或跟随去重
                external = tmp_path / "outside.tar"
                external.write_bytes(blob)
                tar.symlink_to(external)
                store.files.put_file(
                    tid,
                    "src_tar",
                    "src.tar",
                    size=len(blob),
                    sha256=sha256_file(external),
                )
            else:
                tar.write_bytes(blob)
                store.files.put_file(tid, "src_tar", "src.tar", data_dir=tdir)

        deduped, freed = sweep.dedup_live_src_tars(store, tasks_dir)
        assert (deduped, freed) == (1, len(same_blob))
        p0 = tasks_dir / tids[0] / "src.tar"
        p1 = tasks_dir / tids[1] / "src.tar"
        p2 = tasks_dir / tids[2] / "src.tar"
        p3 = tasks_dir / tids[3] / "src.tar"
        assert p0.stat().st_ino == p1.stat().st_ino
        assert p0.stat().st_ino != p2.stat().st_ino
        assert p3.is_symlink()

        # 稳态再次运行：同组已同 inode，不应再读取文件内容计算 SHA-256
        hash_calls: list[Path] = []
        real_sha = sweep.sha256_file

        def _spy(path: Path) -> str:
            hash_calls.append(path)
            return real_sha(path)

        monkeypatch.setattr(sweep, "sha256_file", _spy)
        assert sweep.dedup_live_src_tars(store, tasks_dir) == (0, 0)
        assert hash_calls == []
    finally:
        store.close()


def _seed_missing_zh_src_tasks(tmp_path: Path) -> tuple[str, str]:
    tex = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "This paragraph is long enough that the parser creates a real chunk for on-demand zh-src zip reconstruction.\n"
        "\\end{document}\n"
    )
    tid = new_task_id()
    tid_empty = new_task_id()
    seed = Store(tmp_path / "texlate.db")
    seed.open()
    try:
        seed.create_task(task_id=tid, kind="upload_tex", target_lang="zh-CN", model="m")
        base_dir = tmp_path / "tasks" / tid / "base"
        base_dir.mkdir(parents=True)
        (base_dir / "main.tex").write_text(tex, encoding="utf-8")
        (base_dir / "note.txt").write_text("asset", encoding="utf-8")
        rows = parse_base(base_dir, "main.tex").chunk_rows
        assert rows
        rows[0].update(status="ok", translation="这一段足够长，可以正常按需重建。")
        seed.chunks.insert_chunks(tid, rows)
        seed.chunks.update_chunk(
            tid,
            rows[0]["chunk_id"],
            {"status": "ok", "translation": rows[0]["translation"]},
        )
        seed.tasks.update_fields(tid, main_tex="main.tex")
        seed.transition(tid, "done", force=True)
        seed.files.put_file(tid, "zh_src_zip", "zh-src.zip", size=123, sha256="a" * 64)
        seed.create_task(
            task_id=tid_empty, kind="upload_tex", target_lang="zh-CN", model="m"
        )
        seed.files.put_file(
            tid_empty, "zh_src_zip", "zh-src.zip", size=10, sha256="b" * 64
        )
    finally:
        seed.close()
    return tid, tid_empty


def test_file_get_rebuilds_missing_zh_src_zip_on_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid, tid_empty = _seed_missing_zh_src_tasks(tmp_path)
    created_temps: list[str] = []
    real_mkdtemp: Callable[..., str] = tempfile.mkdtemp

    def _track_mkdtemp(prefix: str = "tmp") -> str:
        out = real_mkdtemp(prefix=prefix)
        created_temps.append(out)
        return out

    monkeypatch.setattr("texlate.server.routers.files.tempfile.mkdtemp", _track_mkdtemp)

    app = create_app(data_dir=tmp_path, start_worker=False)
    with TestClient(app) as client:
        r = client.get(f"/api/files/{tid}/zh-src.zip", params={"download": 1})
        assert r.status_code == HTTPStatus.OK, r.text
        assert r.headers["content-type"] == "application/zip"
        assert (
            f'filename="texlate-{tid}-zh-src.zip"' in r.headers["content-disposition"]
        )
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            main_out = zf.read("main.tex").decode("utf-8")
            assert "这一段足够长，可以正常按需重建。" in main_out
            assert zf.read("note.txt") == b"asset"
        assert not (tmp_path / "tasks" / tid / "zh-src.zip").exists()
        assert created_temps
        assert all(not Path(p).exists() for p in created_temps)

        # 指定不匹配或钉版 version 时不得用重建字节冒充 immutable 原件
        r_bad_ver = client.get(
            f"/api/files/{tid}/zh-src.zip", params={"version": "deadbeef"}
        )
        assert r_bad_ver.status_code == HTTPStatus.CONFLICT
        r_pinned = client.get(
            f"/api/files/{tid}/zh-src.zip", params={"version": "a" * 64}
        )
        assert r_pinned.status_code == HTTPStatus.NOT_FOUND

        r_empty = client.get(f"/api/files/{tid_empty}/zh-src.zip")
        assert r_empty.status_code == HTTPStatus.NOT_FOUND
