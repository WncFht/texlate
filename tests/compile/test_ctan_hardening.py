"""远端包/归档加固回归：ctan tree overlay 穿越 + 容量上限 + unpack dir casefold。

ctan 侧全部离线——fetcher 注入内存构造的 tar.xz；audit-2026-09-16
codehealth H3（overlay="tree" 只挡 ``../`` 前缀、解压无上限）与
「tar dir 成员不做 casefold 碰撞检查」两条发现的回归面。
"""

import lzma
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from conftest import MIRROR, make_tar, make_tarxz, tar_dir, tar_reg

from texlate.arxiv.unpack import unpack_tar
from texlate.compile.engine.ctan import (
    CtanFetchError,
    FetchCaps,
    _http_get,
    fetch_package,
    fetch_tlpdb,
)


# ---------------------------------------------------------------- 成员名穿越（tree 档主战场，flat 档同口径拒收）
@pytest.mark.parametrize(
    "evil",
    [
        "texmf-dist/tex/../../evil.sty",  # 中段 .. —— 旧实现只挡前缀 ../ 漏过
        "../evil.sty",
        "/abs/evil.sty",
        "C:/win/evil.sty",  # 盘符
        "tex\\win/evil.sty",  # 反斜杠（Windows 语义分隔符）
        "texmf-dist/tex/./../x.sty",
    ],
)
def test_tree_overlay_rejects_traversal(tmp_path: Path, evil: str) -> None:
    body = make_tarxz({evil: b"x", "texmf-dist/tex/ok.sty": b"ok"})
    with pytest.raises(CtanFetchError, match="unsafe member name"):
        fetch_package(
            "p", tmp_path, mirror=MIRROR, overlay="tree", fetcher=lambda _u: body
        )
    assert not (tmp_path / "ok.sty").exists()  # 整包拒收：无部分落盘


def test_flat_overlay_also_rejects_traversal(tmp_path: Path) -> None:
    body = make_tarxz({"a/../../evil.sty": b"x"})
    with pytest.raises(CtanFetchError, match="unsafe member name"):
        fetch_package("p", tmp_path, mirror=MIRROR, fetcher=lambda _u: body)


def test_tree_overlay_legit_members_land(tmp_path: Path) -> None:
    body = make_tarxz(
        {
            "texmf-dist/tex/latex/foo/foo.sty": b"s",
            "texmf-dist/fonts/tfm/foo.tfm": b"t",  # texmf-dist/ 前缀同剥
            "./texmf-dist/tex/latex/foo/dot.sty": b".",  # ./ 段规范化
        }
    )
    landed = fetch_package(
        "foo", tmp_path, mirror=MIRROR, overlay="tree", fetcher=lambda _u: body
    )
    assert (tmp_path / "tex/latex/foo/foo.sty").exists()
    assert sorted(landed) == [
        "fonts/tfm/foo.tfm",
        "tex/latex/foo/dot.sty",
        "tex/latex/foo/foo.sty",
    ]


# ---------------------------------------------------------------- 容量上限
def test_member_size_cap(tmp_path: Path) -> None:
    body = make_tarxz({"texmf-dist/tex/big.sty": b"0123456789"})
    caps = FetchCaps(max_member_bytes=4)
    with pytest.raises(CtanFetchError, match="member too large"):
        fetch_package("p", tmp_path, mirror=MIRROR, fetcher=lambda _u: body, caps=caps)


def test_total_size_cap(tmp_path: Path) -> None:
    body = make_tarxz(
        {"texmf-dist/tex/a.sty": b"aaaaaa", "texmf-dist/tex/b.sty": b"bbbbbb"}
    )
    caps = FetchCaps(max_total_bytes=8)
    with pytest.raises(CtanFetchError, match="extract total exceeds"):
        fetch_package("p", tmp_path, mirror=MIRROR, fetcher=lambda _u: body, caps=caps)
    assert not (tmp_path / "a.sty").exists()


def test_member_count_cap(tmp_path: Path) -> None:
    body = make_tarxz({"texmf-dist/tex/a.sty": b"a", "texmf-dist/tex/b.sty": b"b"})
    caps = FetchCaps(max_members=1)
    with pytest.raises(CtanFetchError, match="too_many_members"):
        fetch_package("p", tmp_path, mirror=MIRROR, fetcher=lambda _u: body, caps=caps)


def test_xz_bomb_rejected(tmp_path: Path) -> None:
    bomb = lzma.compress(b"0" * 100_000)
    caps = FetchCaps(max_inflated=1024)
    with pytest.raises(CtanFetchError, match="inflated exceeds"):
        fetch_package("p", tmp_path, mirror=MIRROR, fetcher=lambda _u: bomb, caps=caps)


def test_truncated_xz_rejected(tmp_path: Path) -> None:
    good = lzma.compress(b"payload")
    caps = FetchCaps()
    with pytest.raises(CtanFetchError, match="truncated xz"):
        fetch_package(
            "p",
            tmp_path,
            mirror=MIRROR,
            fetcher=lambda _u: good[: len(good) // 2],
            caps=caps,
        )


def test_download_cap_on_injected_fetcher(tmp_path: Path) -> None:
    caps = FetchCaps(max_download=16)
    with pytest.raises(CtanFetchError, match="download exceeds"):
        fetch_package(
            "p",
            tmp_path,
            mirror=MIRROR,
            fetcher=lambda _u: b"x" * 32,
            caps=caps,
        )


def test_http_get_enforces_streaming_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ctan._http_get`` 直接复用 ``core.archive.read_http_capped`` 在流式超限时报错。"""

    class _FakeResp:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks
            self.yielded = 0

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self, chunk_size: int | None = None) -> Iterator[bytes]:
            _ = chunk_size
            for chunk in self._chunks:
                self.yielded += 1
                yield chunk

    resp = _FakeResp([b"01234", b"56789", b"never"])

    @contextmanager
    def _fake_stream(*_args: object, **_kwargs: object) -> Iterator[_FakeResp]:
        yield resp

    monkeypatch.setattr(httpx, "stream", _fake_stream)
    with pytest.raises(CtanFetchError, match="download exceeds 8 bytes"):
        _http_get("https://example.invalid/pkg.tar.xz", cap=8)
    assert resp.yielded == 2  # noqa: PLR2004 -- 第二块超限立即中止


def test_not_a_tar_rejected(tmp_path: Path) -> None:
    body = lzma.compress(b"this is not a tar")
    with pytest.raises(CtanFetchError, match="not a tar stream"):
        fetch_package("p", tmp_path, mirror=MIRROR, fetcher=lambda _u: body)


def test_tlpdb_caps_applied(tmp_path: Path) -> None:
    caps = FetchCaps(max_download=8)
    with pytest.raises(CtanFetchError, match="download exceeds"):
        fetch_tlpdb(
            MIRROR, tmp_path, fetcher=lambda _u: lzma.compress(b"x" * 64), caps=caps
        )


# ---------------------------------------------------------------- arXiv unpack tar：dir casefold 缺口回归
def test_unpack_dir_casefold_collision_warns(tmp_path: Path) -> None:
    payload = make_tar(
        [
            (tar_dir("Foo/"), b""),
            (tar_dir("foo/"), b""),
        ]
    )
    res = unpack_tar(payload, tmp_path)
    assert any(w.startswith("casefold_dir:Foo~foo") for w in res.warnings)
    dirs = [m.path for m in res.members if m.kind == "dir"]
    assert dirs == ["Foo"]  # 冲突目录不进 mtree


def test_unpack_dir_then_lower_file_renames(tmp_path: Path) -> None:
    """dir ``Foo/`` 后到的 file ``foo``：不覆盖既有目录，走 casefold 改名。"""
    payload = make_tar(
        [
            (tar_dir("Foo/"), b""),
            (tar_reg("foo", 3), b"abc"),
        ]
    )
    res = unpack_tar(payload, tmp_path)
    assert (tmp_path / "Foo").is_dir()
    assert (tmp_path / "foo~c2").is_file()
    assert any(w.startswith("casefold_rename:foo->foo~c2") for w in res.warnings)


def test_unpack_file_member_hitting_dir_skips(tmp_path: Path) -> None:
    """同名 dir+file 成员并存：file 落点是目录 → reject_dir_clash 而非崩溃。"""
    payload = make_tar(
        [
            (tar_dir("d/"), b""),
            (tar_reg("d", 3), b"abc"),
        ]
    )
    res = unpack_tar(payload, tmp_path)
    assert (tmp_path / "d").is_dir()
    assert any(w.startswith("reject_dir_clash:d") for w in res.warnings)


def test_unpack_dup_dir_member_idempotent(tmp_path: Path) -> None:
    payload = make_tar([(tar_dir("a/"), b""), (tar_dir("a/"), b"")])
    res = unpack_tar(payload, tmp_path)
    assert [m.path for m in res.members] == ["a"]  # 重复目录成员不重复记
    assert res.warnings == []
