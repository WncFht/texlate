"""``_support_digest`` 文件哈希缓存测试。"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from texlate.core.cache import LruTtlCache
from texlate.pipeline.tex import revision

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_support_digest_memoizes_and_invalidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    fig = base / "fig.pdf"
    sty = base / "macros.sty"
    fig.write_bytes(b"%PDF-fig-v1")
    sty.write_text("\\newcommand{\\foo}{bar}\n", encoding="utf-8")
    main = base / "main.tex"
    main.write_text("\\documentclass{article}", encoding="utf-8")
    scans = {"main.tex": object()}

    cache: LruTtlCache[tuple[str, int, int, int, int], str] = LruTtlCache(
        max_entries=4096
    )
    monkeypatch.setattr(revision, "_SUPPORT_HASH_CACHE", cache)
    calls: list[Path] = []
    real_sha = revision.sha256_file

    def _spy(path: Path) -> str:
        calls.append(path)
        return real_sha(path)

    monkeypatch.setattr(revision, "sha256_file", _spy)

    d1 = revision._support_digest(base, scans)  # type: ignore[arg-type] # noqa: SLF001
    assert sorted(p.name for p in calls) == ["fig.pdf", "macros.sty"]

    calls.clear()
    d2 = revision._support_digest(base, scans)  # type: ignore[arg-type] # noqa: SLF001
    assert d2 == d1
    assert calls == []

    # 改写大小改变 → 仅重算 fig.pdf
    fig.write_bytes(b"%PDF-fig-v2-longer")
    d3 = revision._support_digest(base, scans)  # type: ignore[arg-type] # noqa: SLF001
    assert d3 != d1
    assert [p.name for p in calls] == ["fig.pdf"]

    # 仅改变 mtime_ns → 同样失效并仅重算 fig.pdf
    calls.clear()
    st = fig.stat()
    os.utime(fig, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    d4 = revision._support_digest(base, scans)  # type: ignore[arg-type] # noqa: SLF001
    assert d4 == d3
    assert [p.name for p in calls] == ["fig.pdf"]


def test_support_digest_cache_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache: LruTtlCache[tuple[str, int, int, int, int], str] = LruTtlCache(max_entries=2)
    monkeypatch.setattr(revision, "_SUPPORT_HASH_CACHE", cache)

    paths = [tmp_path / f"f{i}.pdf" for i in range(3)]
    for i, p in enumerate(paths):
        p.write_bytes(f"data-{i}".encode())
        revision._cached_sha256_file(p)  # noqa: SLF001

    assert len(cache) == 2  # noqa: PLR2004 -- 验证上限驱逐
    remaining_paths = {k[0] for k in cache._d}  # noqa: SLF001
    assert str(paths[0]) not in remaining_paths
    assert str(paths[1]) in remaining_paths
    assert str(paths[2]) in remaining_paths
