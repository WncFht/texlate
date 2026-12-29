"""TeX 源码获取、隐式共享缓存查找与任务后打包发布。"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import logging
import os
import shutil
import stat
import tarfile
import tempfile
import zlib
from typing import TYPE_CHECKING, Any, Final

from texlate.arxiv.acquire import acquire_source
from texlate.arxiv.fetch import AcquireStatus, Fetcher
from texlate.arxiv.meta import fetch_metadata
from texlate.arxiv.ratelimit import RateLimiter
from texlate.arxiv.sniff import GZIP_MAGIC, MAX_INFLATED, PDF_MAGIC
from texlate.arxiv.unpack import (
    UnpackError,
    unpack_single,
    unpack_tar_fileobj,
)
from texlate.core.fs import copytree_asset_links
from texlate.pipeline.config import StageError
from texlate.pipeline.share import (
    OPTION_FALSE_WORDS,
    ShareError,
    resolve_share_bundle,
    share_key,
    share_pack_publish,
    unpack_share,
)
from texlate.server.runner.state import (
    PROGRESS,
    Secrets,
    file_meta,
    share_artifact_paths,
    share_pack_manifest_for_row,
)
from texlate.server.settings import share_dir
from texlate.server.store import row_json
from texlate.server.upload import (
    _is_tar_path,
    _looks_text,
    _safe_name,
    unpack_zip_path,
)

if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from texlate.server.runner.core import TaskRunner

log = logging.getLogger(__name__)

_FETCH_NO_RETRY: Final = frozenset(
    {
        AcquireStatus.PDF_ONLY,
        AcquireStatus.UNKNOWN_FORMAT,
        AcquireStatus.TOO_LARGE,
        AcquireStatus.NOT_FOUND,
    }
)


def _link_or_copy(src: Path, dst: Path) -> None:
    """优先硬链接 ``src`` 至 ``dst``，跨文件系统或受限时回退复制。"""
    src_st = src.stat()
    try:
        dst_st = os.lstat(dst)
    except FileNotFoundError:
        dst_st = None
    if (
        dst_st is not None
        and stat.S_ISREG(dst_st.st_mode)
        and (src_st.st_dev, src_st.st_ino) == (dst_st.st_dev, dst_st.st_ino)
    ):
        return
    if dst_st is not None:
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


async def fetch_tex_source(  # noqa: C901, PLR0913, PLR0915, PLR0917 -- arXiv 与上传双路取源
    runner: TaskRunner,
    task_id: str,
    row: dict[str, Any],
    secrets: Secrets,
    task_root: Path,
    cancel_flag: threading.Event,
) -> None:
    """获取 arXiv 源码包或解包上传的 TeX 工程至 ``src/``。"""
    src_dir = task_root / "src"
    if (src_dir / ".fetch-done").is_file():
        return
    runner.emit_stage(task_id, "fetching", "取源", PROGRESS["fetching"][0])
    if row["kind"] in ("arxiv", "share"):
        arxiv_id = str(row["arxiv_id"])

        def _do_arxiv() -> tuple[Any, list[str], str]:
            own = runner.fetcher is None
            cache = runner.source_cache()
            fetcher = runner.fetcher or Fetcher(
                RateLimiter(cache.root / "ratelimit.json")
            )
            try:
                res = acquire_source(arxiv_id, fetcher=fetcher, cache=cache)
                cats: list[str] = []
                title = ""
                resolved = res.entry
                if resolved and res.status in (AcquireStatus.OK, AcquireStatus.HIT):
                    with contextlib.suppress(Exception):
                        meta = fetch_metadata(
                            f"{resolved.arxiv_id}v{resolved.resolved_version}",
                            fetcher=fetcher,
                        )
                        if meta is not None:
                            title = meta.title.strip()
                            cats = [
                                c
                                for c in dict.fromkeys(
                                    [meta.primary_category, *meta.categories]
                                )
                                if c
                            ]
                return res, cats, title
            finally:
                if own:
                    fetcher.close()

        res, cats, title = await asyncio.to_thread(_do_arxiv)
        if cancel_flag.is_set():
            raise asyncio.CancelledError
        if res.status not in (AcquireStatus.OK, AcquireStatus.HIT):
            code = (
                "no_latex_source"
                if res.status in (AcquireStatus.PDF_ONLY, AcquireStatus.UNKNOWN_FORMAT)
                else "arxiv_fetch"
            )
            raise StageError(
                code,
                res.detail or res.status.value,
                retryable=res.status not in _FETCH_NO_RETRY,
                stage="fetching",
            )
        entry = res.entry
        assert entry is not None  # noqa: S101 -- OK/HIT 分支保证 entry 非空
        extra: dict[str, object] = {
            "arxiv_id": f"{entry.arxiv_id}v{entry.resolved_version}",
            "title": title or row.get("title") or str(entry.meta.get("title") or ""),
        }
        if cats:
            runner.merge_options(
                task_id, row, extra_fields=extra, arxiv_categories=cats
            )
        else:
            runner.store.tasks.update_fields(task_id, **extra)
            row.update(extra)

        runner.bind_resolved_cache_key(
            task_id, row, secrets, entry.arxiv_id, entry.resolved_version
        )
        if src_dir.exists():
            shutil.rmtree(src_dir)
        await asyncio.to_thread(copytree_asset_links, entry.extracted_dir, src_dir)
        if entry.raw_path is not None and entry.raw_path.is_file():
            dst_tar = task_root / "src.tar"
            await asyncio.to_thread(_link_or_copy, entry.raw_path, dst_tar)
            size, sha = await asyncio.to_thread(file_meta, dst_tar)
            runner.store.files.put_file(
                task_id, "src_tar", "src.tar", size=size, sha256=sha
            )
    else:
        uploads = sorted((task_root / "upload").glob("*"))
        if not uploads:
            code, msg = "internal", "upload payload missing"
            raise StageError(code, msg, stage="fetching")
        blob_path = uploads[0]

        def _do_upload() -> None:
            src_dir.mkdir(parents=True, exist_ok=True)
            with blob_path.open("rb") as fh:
                head = fh.read(65536)
            if head[:4] == PDF_MAGIC:
                code = "unsupported_format"
                msg = f"unrecognized upload format: {blob_path.name}"
                raise StageError(code, msg, stage="fetching")
            if head[:4] == b"PK\x03\x04":
                unpack_zip_path(blob_path, src_dir)
                return
            if head[:2] == GZIP_MAGIC:
                _unpack_gzip_path(blob_path, src_dir)
                return
            if _is_tar_path(blob_path):
                with blob_path.open("rb") as fh:
                    unpack_tar_fileobj(fh, src_dir)
                return
            if blob_path.name.lower().endswith(
                (".tex", ".ltx", ".latex", ".txt")
            ) or _looks_text(head):
                shutil.copyfile(blob_path, src_dir / _safe_name(blob_path.name))
                return
            code = "unsupported_format"
            msg = f"unrecognized upload format: {blob_path.name}"
            raise StageError(code, msg, stage="fetching")

        await asyncio.to_thread(_do_upload)
        size, sha = await asyncio.to_thread(file_meta, blob_path)
        runner.store.files.put_file(
            task_id, "src_tar", f"upload/{blob_path.name}", size=size, sha256=sha
        )

    (src_dir / ".fetch-done").write_text("", encoding="utf-8", newline="")
    runner.emit_stage(task_id, "fetching", "取源完成", PROGRESS["fetching"][1])


def _unpack_gzip_path(blob_path: Path, src_dir: Path) -> None:
    """流式解压 gzip 上传包至临时文件后分派 tar 或单文件解包，避免 80MB 整读。"""
    with tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024) as tmp:
        total = 0
        try:
            with gzip.GzipFile(filename=blob_path, mode="rb") as gz:
                while True:
                    chunk = gz.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_INFLATED:
                        msg = f"inflated_too_large:{total}"
                        raise UnpackError(msg)
                    tmp.write(chunk)
        except (OSError, EOFError, zlib.error) as e:
            code = "unsupported_format"
            msg = f"unrecognized upload format: {blob_path.name}"
            raise StageError(code, msg, stage="fetching") from e
        tmp.seek(0)
        if _is_tar_tmpfile(tmp, total):
            tmp.seek(0)
            unpack_tar_fileobj(tmp, src_dir)
        else:
            tmp.seek(0)
            unpack_single(tmp.read(), src_dir, stem_hint=blob_path.name)


def _is_tar_tmpfile(fh: Any, size: int) -> bool:  # noqa: ANN401 -- SpooledTemporaryFile
    """判定已解压临时流是否为 tar（包含非空全零空包）。"""
    if size > 0:
        fh.seek(0)
        all_zero = True
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            if chunk.count(0) != len(chunk):
                all_zero = False
                break
        if all_zero:
            return True
    fh.seek(0)
    try:
        with tarfile.open(fileobj=fh, mode="r:"):
            return True
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return False


def try_implicit_share_lookup(
    runner: TaskRunner, task_id: str, task_root: Path, row: dict[str, Any]
) -> bool:
    """在本地共享包目录中查找匹配且校验通过的 ``.share.zip`` 缓存包。"""
    try:
        manifest = share_pack_manifest_for_row(task_root, row)
        if manifest is None:
            return False
        key = share_key(
            str(manifest["arxiv_id"]),
            str(manifest["version"]),
            str(manifest["model"]),
            str(manifest["prompt_ver"]),
            str(manifest["target_lang"]),
            str(manifest["glossary_hash"]),
            str(manifest["pipeline_ver"]),
            front_matter=str(manifest.get("front_matter") or ""),
        )
    except ShareError:
        return False
    out_dir = share_dir(runner.data_dir)
    try:
        resolved = resolve_share_bundle(out_dir, key)
    except (OSError, UnicodeDecodeError):
        return False
    if resolved is None:
        return False
    _name, bundle = resolved
    dest = task_root / "share"
    try:
        mf = unpack_share(bundle, dest)
    except (ShareError, OSError):
        shutil.rmtree(dest, ignore_errors=True)
        return False
    runner.on_loop(
        runner.merge_options,
        task_id,
        row,
        share={
            "share_key": mf.share_key,
            "contributor": mf.contributor,
            "created_at": mf.created_at,
            "key_parts": dict(mf.key_parts),
        },
        reuse_hit=f"share:{mf.share_key}",
    )
    return True


async def maybe_share_pack(  # noqa: PLR0911 -- 前置条件早退检查
    runner: TaskRunner,
    task_id: str,
    task_root: Path,
    secrets: Secrets,
    *,
    share_sourced: bool,
) -> None:
    """当任务开启 ``options.share_pack`` 且非复用/共享来源时，打包发布 ``.share.zip``。"""
    row = runner.store.get(task_id)
    if row is None or share_sourced:
        return
    opts = row_json(row, "options_json")
    if opts.get("reuse_hit"):
        return
    opt_v = opts.get("share_pack")
    if opt_v is None:
        return
    if isinstance(opt_v, bool):
        if not opt_v:
            return
    elif str(opt_v).strip().lower() in OPTION_FALSE_WORDS:
        return
    if str(row["status"]) not in ("done", "partial", "fault"):
        return
    try:
        manifest = await asyncio.to_thread(share_pack_manifest_for_row, task_root, row)
        if manifest is None:
            return
        art_paths = share_artifact_paths(runner.store, task_id, task_root)
        out_dir = share_dir(runner.data_dir)
        bundle, _mf = await asyncio.to_thread(
            share_pack_publish,
            task_root,
            manifest,
            out_dir,
            artifact_paths=art_paths or None,
        )
        runner.emit_log(
            task_id,
            f"share pack: {bundle.name} -> {out_dir}",
            secrets.api_key,
            force=True,
        )
    except Exception as e:  # noqa: BLE001 -- 共享打包失败仅告警不影响主任务
        runner.emit_warning(
            task_id,
            "share_pack",
            f"共享打包失败（任务不受影响）: {e}",
            secrets.api_key,
            force=True,
        )


__all__ = [
    "fetch_tex_source",
    "maybe_share_pack",
    "try_implicit_share_lookup",
]
