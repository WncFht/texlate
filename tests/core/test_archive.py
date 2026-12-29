"""L0 ``core/archive.py`` 有界流、HTTP 响应、zip 与 ``BlobArchive`` 单元测试。"""

from __future__ import annotations

import io
import struct
import tarfile
import zipfile
from typing import TYPE_CHECKING

import pytest

from texlate.core.archive import (
    BlobArchive,
    ZipCapError,
    bounded_zip_read,
    norm_archive_rel,
    read_http_capped,
    read_stream_bounded,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


class _FakeHttpResp:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.yielded = 0

    def iter_bytes(self, chunk_size: int | None = None) -> Iterator[bytes]:
        _ = chunk_size
        for chunk in self._chunks:
            self.yielded += 1
            yield chunk


def _make_forged_size_zip(member_name: str, payload: bytes, forged_size: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member_name, payload)
    raw = bytearray(buf.getvalue())
    raw[22:26] = struct.pack("<I", forged_size)
    cd = raw.index(b"PK\x01\x02")
    raw[cd + 24 : cd + 28] = struct.pack("<I", forged_size)
    return bytes(raw)


def test_read_stream_bounded_cases() -> None:
    """``read_stream_bounded`` 覆盖正常、等界、超界、零上限与负上限。"""
    assert read_stream_bounded(io.BytesIO(b"hello"), 10, chunk_size=2) == b"hello"
    assert read_stream_bounded(io.BytesIO(b"hello"), 5, chunk_size=2) == b"hello"
    assert read_stream_bounded(io.BytesIO(b"hello"), 4, chunk_size=2) is None
    assert read_stream_bounded(io.BytesIO(b""), 0) == b""
    assert read_stream_bounded(io.BytesIO(b"x"), 0) is None
    assert read_stream_bounded(io.BytesIO(b"x"), -1) is None


def test_read_http_capped_short_circuits_on_overflow() -> None:
    """``read_http_capped`` 超限即停，不继续消费后续 chunk，并忽略空块。"""
    ok = _FakeHttpResp([b"ab", b"", b"cd"])
    assert read_http_capped(ok, 4) == b"abcd"

    exact = _FakeHttpResp([b"ab", b"cd"])
    assert read_http_capped(exact, 4) == b"abcd"

    over = _FakeHttpResp([b"ab", b"cde", b"never-read"])
    assert read_http_capped(over, 4) is None
    assert over.yielded == 2  # noqa: PLR2004 -- 第二块已超限，不得拉取第三块

    assert read_http_capped(_FakeHttpResp([b"a"]), -1) is None


def test_bounded_zip_read_detects_declared_and_inflated_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``bounded_zip_read`` 同时拦截声明超限、伪造 ``file_size`` CRC 失败与流解压超限。"""
    forged = _make_forged_size_zip("bomb.txt", b"A" * 4096, forged_size=1)
    with (
        zipfile.ZipFile(io.BytesIO(forged)) as zf,
        pytest.raises(zipfile.BadZipFile, match="CRC-32"),
    ):
        bounded_zip_read(zf, "bomb.txt", 128)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("small.txt", b"B" * 10)
        zf.writestr("big.txt", b"C" * 200)
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf:
        with pytest.raises(ZipCapError, match="declared size exceeds cap") as exc_info:
            bounded_zip_read(zf, "big.txt", 64)
        assert exc_info.value.reason == "declared_size"

        monkeypatch.setattr(zf, "open", lambda _info: io.BytesIO(b"D" * 200))
        with pytest.raises(ZipCapError, match="inflated size exceeds cap") as exc_info:
            bounded_zip_read(zf, "small.txt", 64)
        assert exc_info.value.reason == "inflated_size"


def test_norm_archive_rel() -> None:
    """``norm_archive_rel`` 归一化 ``./`` 并拒绝穿越、绝对路径、控制字符与空串。"""
    assert norm_archive_rel("./dir/main.tex") == "dir/main.tex"
    assert norm_archive_rel("../escape.tex") is None
    assert norm_archive_rel("/abs/main.tex") is None
    assert norm_archive_rel("bad\x00name.tex") is None
    assert norm_archive_rel("") is None


def test_blob_archive_tar_zip_and_raw(tmp_path: Path) -> None:
    """``BlobArchive`` 统一读取 tar / zip / 裸文件，并严格遵守单成员上限。"""
    tar_path = tmp_path / "src.tar"
    with tarfile.open(tar_path, "w") as tf:
        payload = b"hello-tar"
        info = tarfile.TarInfo("./sub/a.tex")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    with BlobArchive(tar_path) as arc:
        assert arc.member("sub/a.tex") == b"hello-tar"
        assert arc.member("sub/a.tex", cap=4) is None
        assert list(arc.iter_texts((".tex",))) == [("./sub/a.tex", "hello-tar")]

    zip_path = tmp_path / "src.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("./b.bib", b"@misc{k}")
    with BlobArchive(zip_path) as arc:
        assert arc.member("b.bib") == b"@misc{k}"
        assert arc.member("b.bib", cap=4) is None
        assert list(arc.iter_texts((".bib",))) == [("./b.bib", "@misc{k}")]

    raw_path = tmp_path / "paper.tex"
    raw_path.write_bytes(b"raw-tex")
    with BlobArchive(raw_path) as arc:
        assert arc.member("nested/paper.tex") == b"raw-tex"
        assert arc.member("nested/paper.tex", cap=3) is None
        assert list(arc.iter_texts((".tex",), raw_name="alias.tex")) == [
            ("alias.tex", "raw-tex")
        ]
