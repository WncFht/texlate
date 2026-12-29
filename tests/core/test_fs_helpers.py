r"""L0 文件系统辅助原语单元测试（``copytree_asset_links`` / ``sha256_file``）。"""

from __future__ import annotations

import errno
import hashlib
import os
from typing import TYPE_CHECKING

from texlate.core.fs import (
    copytree_asset_links,
    link_or_copy,
    quarantine_file,
    sha256_file,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_copytree_asset_links_hardlinks_assets_and_copies_sources(
    tmp_path: Path,
) -> None:
    """不可变资源扩展名走硬链，源码与未知扩展名一律独立复制防原地写污染。"""
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "figs").mkdir(parents=True)

    asset_files = {
        "figs/a.png": b"\x89PNG\r\n\x1a\n",
        "figs/b.PDF": b"%PDF-1.4\n",
        "figs/c.eps": b"%!PS-Adobe-3.0 EPSF-3.0\n",
        "font.otf": b"OTTO",
    }
    copy_files = {
        "main.tex": b"\\documentclass{article}\n",
        "local.sty": b"\\ProvidesPackage{local}\n",
        "refs.bib": b"@article{k,title={T}}\n",
        "notes.unknown": b"plain text",
    }
    for rel, blob in {**asset_files, **copy_files}.items():
        (src / rel).write_bytes(blob)

    out = copytree_asset_links(src, dst)
    assert out == dst

    for rel in asset_files:
        assert (dst / rel).stat().st_ino == (src / rel).stat().st_ino, rel
    for rel in copy_files:
        assert (dst / rel).stat().st_ino != (src / rel).stat().st_ino, rel

    # 原地改写 dst/main.tex 不得污染 src/main.tex
    (dst / "main.tex").write_text("modified", encoding="utf-8")
    assert (src / "main.tex").read_bytes() == copy_files["main.tex"]


def test_copytree_asset_links_exdev_fallback_to_copy2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``os.link`` 抛 ``EXDEV`` 时无感回退 ``shutil.copy2``，文件内容完整且独立。"""
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    payload = b"\x89PNG-payload"
    (src / "fig.png").write_bytes(payload)

    def _raise_exdev(_src: object, _dst: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", _raise_exdev)
    copytree_asset_links(src, dst)

    assert (dst / "fig.png").read_bytes() == payload
    assert (dst / "fig.png").stat().st_ino != (src / "fig.png").stat().st_ino


def test_copytree_asset_links_dirs_exist_ok_replaces_safely(tmp_path: Path) -> None:
    """``dirs_exist_ok=True`` 覆盖既有目标资产时先解链再重建，不污染旧源 inode。"""
    old_src = tmp_path / "old_src"
    new_src = tmp_path / "new_src"
    dst = tmp_path / "dst"
    old_src.mkdir()
    new_src.mkdir()
    (old_src / "fig.png").write_bytes(b"OLD")
    (new_src / "fig.png").write_bytes(b"NEW")

    copytree_asset_links(old_src, dst)
    assert (dst / "fig.png").stat().st_ino == (old_src / "fig.png").stat().st_ino

    # 同源重入不得误删源
    copytree_asset_links(old_src, dst, dirs_exist_ok=True)
    assert (old_src / "fig.png").read_bytes() == b"OLD"

    # 异源覆盖：先 unlink 旧硬链再链接新文件，old_src 保持完好
    copytree_asset_links(new_src, dst, dirs_exist_ok=True)
    assert (old_src / "fig.png").read_bytes() == b"OLD"
    assert (dst / "fig.png").read_bytes() == b"NEW"
    assert (dst / "fig.png").stat().st_ino == (new_src / "fig.png").stat().st_ino


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    """``sha256_file`` 流式摘要与内存 ``hashlib.sha256`` 结果一致。"""
    data = b"texlate-streaming-digest-" * 1000
    fp = tmp_path / "sample.pdf"
    fp.write_bytes(data)

    assert sha256_file(fp) == hashlib.sha256(data).hexdigest()


def test_quarantine_file_renames_and_returns_none_on_missing(tmp_path: Path) -> None:
    """``quarantine_file`` 重命名损坏文件为 ``<stem>-invalid-<8hex><suffix>``，缺失时返回 ``None``。"""
    fp = tmp_path / "channels.json"
    fp.write_text("{bad", encoding="utf-8")

    bad = quarantine_file(fp)
    assert bad is not None
    assert not fp.exists()
    assert bad.exists()
    assert bad.parent == tmp_path
    assert bad.name.startswith("channels-invalid-")
    assert bad.suffix == ".json"
    assert bad.read_text(encoding="utf-8") == "{bad"

    assert quarantine_file(tmp_path / "missing.json") is None


def test_link_or_copy_hardlinks_and_falls_back_on_exdev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``link_or_copy`` 优先硬链；``os.link`` 报 ``EXDEV`` 时回退独立复制。"""
    src = tmp_path / "src.bin"
    src.write_bytes(b"asset-bytes")

    dst_link = tmp_path / "dst_link.bin"
    link_or_copy(src, dst_link)
    assert dst_link.read_bytes() == b"asset-bytes"
    assert dst_link.stat().st_ino == src.stat().st_ino

    def _raise_exdev(_src: object, _dst: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", _raise_exdev)
    dst_copy = tmp_path / "dst_copy.bin"
    link_or_copy(src, dst_copy)
    assert dst_copy.read_bytes() == b"asset-bytes"
    assert dst_copy.stat().st_ino != src.stat().st_ino
