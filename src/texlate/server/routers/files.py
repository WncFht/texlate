"""产物文件路由：清单 + kind 白名单下载（``?version=sha256`` 内容寻址）。

URL kind → media_type 表与 ``src.tar`` 物理 mime 嗅探随本域内聚。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import stat as stat_mod
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Request, Response  # noqa: TC002 -- FastAPI 注册期解析端点签名注解
from fastapi.responses import FileResponse

from texlate.core.fs import safe_filename
from texlate.pipeline.config import front_matter_of, zh_slot
from texlate.server.common import confine_task_path, published_input_root
from texlate.server.http import ApiError
from texlate.server.runner import KIND_URL, URL_KIND
from texlate.server.schemas.files import FileManifestResponse
from texlate.server.store import row_json

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fastapi import FastAPI
    from starlette.types import Receive, Scope, Send

    from texlate.server.routers.deps import AppDeps

log = logging.getLogger(__name__)

#: src.tar 类型随任务 kind 变化，交 _src_tar_media 判定
_MEDIA = {
    "en.pdf": "application/pdf",
    "zh.pdf": "application/pdf",
    "dual.pdf": "application/pdf",
    "dual.json": "application/json",
    "zh-src.zip": "application/zip",
    "compile.log": "text/plain; charset=utf-8",
    "md": "application/zip",
    "zh.docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
    "zh.epub": "application/epub+zip",
    "src.html": "text/html; charset=utf-8",
    "en.html": "text/html; charset=utf-8",
    "zh.html": "text/html; charset=utf-8",
    "share.zip": "application/zip",
}

_SRC_TAR_KIND_MEDIA = {
    "upload_pdf": "application/pdf",
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "epub": "application/epub+zip",
}


def _src_tar_media(task_kind: str, path: Path) -> str:
    """返回 ``src.tar`` 实际 MIME（``upload_tex`` 按魔数嗅探，未知回退 ``octet-stream``）。"""
    if task_kind in ("arxiv", "share"):
        return "application/gzip"
    fixed = _SRC_TAR_KIND_MEDIA.get(task_kind)
    if fixed is not None:
        return fixed
    if task_kind == "upload_tex":
        with path.open("rb") as fh:
            head = fh.read(263)
        if head[:2] == b"\x1f\x8b":
            return "application/gzip"
        if head[:4] == b"PK\x03\x04":
            return "application/zip"
        if head[257:262] == b"ustar":
            return "application/x-tar"
    return "application/octet-stream"


class _TempDirFileResponse(FileResponse):
    """发送临时文件后在 ``finally`` 中清理宿主目录，避免 ``Range`` 错误或断连泄漏。"""

    def __init__(self, tmp_root: Path, path: Path, **kwargs: Any) -> None:  # noqa: ANN401 -- 透传 FileResponse 关键字参数
        """绑定待清理的临时目录并透传 ``FileResponse`` 参数。"""
        super().__init__(path, **kwargs)
        self._tmp_root = tmp_root

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """发送响应并在任意退出路径清理临时目录。"""
        try:
            await super().__call__(scope, receive, send)
        finally:
            shutil.rmtree(self._tmp_root, ignore_errors=True)


def _build_zh_src_zip_temp(
    base_dir: Path,
    main_tex: str,
    translations: Mapping[str, str],
    prior_build_dir: Path | None,
    front_matter: frozenset[str],
) -> tuple[Path, Path] | None:
    """从 ``base/`` 与已译分块按需重建临时 ``zh-src.zip``，返回 ``(tmp_root, zip_path)``。"""
    from texlate.pipeline.tex.artifacts import (  # noqa: PLC0415 -- 仅在缺失回退时惰性加载 TeX 管线
        splice_zh_tree,
        zip_zh_sources,
    )
    from texlate.pipeline.tex.base import (  # noqa: PLC0415 -- 仅在缺失回退时惰性加载 TeX 管线
        parse_base,
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="texlate-zh-src-"))
    try:
        zh_dir = tmp_root / "zh"
        zip_path = tmp_root / "zh-src.zip"
        parsed = parse_base(
            base_dir,
            main_tex,
            front_matter=front_matter,
            prior_build_dir=prior_build_dir,
        )
        splice_zh_tree(
            base_dir,
            zh_dir,
            parsed.scans,
            translations,
            seq_marks=False,
        )
        zip_zh_sources(zh_dir, zip_path)
        shutil.rmtree(zh_dir, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 -- 回退重建失败按产物缺失返回 404
        log.warning("on-demand zh-src.zip rebuild failed: %s", exc)
        shutil.rmtree(tmp_root, ignore_errors=True)
        return None
    else:
        return tmp_root, zip_path


async def _rebuild_missing_zh_src_zip(
    deps: AppDeps,
    task_id: str,
    row: Mapping[str, Any],
    *,
    headers: dict[str, str] | None,
    media: str,
) -> Response | None:
    """磁盘缺失 ``zh-src.zip`` 时按需重建并随响应结束清理临时目录。"""
    task_dir = deps.task_dir(task_id)
    base_dir = published_input_root(task_dir, row) / "base"
    main_tex = str(row.get("main_tex") or "")
    if not main_tex or not base_dir.is_dir():
        return None
    if confine_task_path(base_dir, main_tex, must_exist=True) is None:
        return None
    rows = deps.store.all_chunks(task_id)
    translations = {
        str(r["chunk_id"]): zh
        for r in rows
        if r.get("status") == "ok" and (zh := zh_slot(r))
    }
    if not translations:
        return None
    prior_build_dir: Path | None = None
    dual_rec = deps.store.files.file_record(task_id, "dual_json")
    if dual_rec is not None:
        dual_rel = str(dual_rec.get("path") or "")
        if "/" in dual_rel:
            prior_build_dir = confine_task_path(
                task_dir, dual_rel.rsplit("/", 1)[0], must_exist=False
            )
    front_matter = front_matter_of(row_json(row, "options_json"))
    rebuilt = await asyncio.to_thread(
        _build_zh_src_zip_temp,
        base_dir,
        main_tex,
        translations,
        prior_build_dir,
        front_matter,
    )
    if rebuilt is None:
        return None
    tmp_root, zip_path = rebuilt
    try:
        stat_res = zip_path.stat()
    except OSError:
        shutil.rmtree(tmp_root, ignore_errors=True)
        return None
    return _TempDirFileResponse(
        tmp_root,
        zip_path,
        media_type=media,
        headers=headers,
        stat_result=stat_res,
    )


def _download_headers(
    row: Mapping[str, Any], task_id: str, kind: str, download: int
) -> dict[str, str] | None:
    if not download:
        return None
    # 旧式 arxiv_id 含 '/'（如 hep-th/9901001），白名单化防畸形响应头
    stem = safe_filename(str(row.get("arxiv_id") or task_id), strip_dirs=False)
    return {"Content-Disposition": f'attachment; filename="texlate-{stem}-{kind}"'}


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901 -- 嵌套端点分支计入
    """挂载产物文件端点。"""

    @app.get("/api/files/{task_id}", response_model=FileManifestResponse)
    async def files_list(request: Request, task_id: str) -> dict[str, Any]:
        """产物清单（db kind → bytes/sha256/created_at/url）。"""
        deps.get_task(request, task_id)
        out = {
            kind: {
                "bytes": rec["bytes"],
                "sha256": rec["sha256"],
                "created_at": rec["created_at"],
                "url": f"/api/files/{task_id}/{KIND_URL.get(kind, kind)}",
            }
            for kind, rec in deps.store.files.list_files(task_id).items()
        }
        return {"artifacts": out}

    @app.get("/api/files/{task_id}/{kind}")
    async def file_get(  # noqa: C901 -- 校验阶梯每层一个早退 raise/return
        request: Request,
        task_id: str,
        kind: str,
        download: int = 0,
        version: str = "",
    ) -> Response:
        """产物下载：kind 白名单 + ``?version=`` sha256 校验 + download=1。"""
        row = deps.get_task(request, task_id)
        db_kind = URL_KIND.get(kind)
        if db_kind is None:
            raise ApiError(404, f"unknown kind {kind!r}", "not_found")
        rec = deps.store.files.file_record(task_id, db_kind)
        if rec is None:
            raise ApiError(404, f"no artifact {kind}", "not_found")
        if version and rec.get("sha256") and version != rec["sha256"]:
            raise ApiError(
                409,
                f"version mismatch: have {rec['sha256'][:12]}",
                "version_mismatch",
            )
        headers = _download_headers(row, task_id, kind, download)
        path = confine_task_path(
            deps.task_dir(task_id), str(rec["path"]), must_exist=False
        )
        stat_res = None
        if path is not None:
            try:
                cand_stat = path.stat()
                if stat_mod.S_ISREG(cand_stat.st_mode):
                    stat_res = cand_stat
            except OSError:
                stat_res = None
        if path is None or stat_res is None:
            if kind == "zh-src.zip" and not version:
                rebuilt_resp = await _rebuild_missing_zh_src_zip(
                    deps,
                    task_id,
                    row,
                    headers=headers,
                    media=_MEDIA[kind],
                )
                if rebuilt_resp is not None:
                    return rebuilt_resp
            raise ApiError(404, "artifact file missing", "not_found")
        try:
            media = (
                _src_tar_media(str(row["kind"]), path)
                if kind == "src.tar"
                else _MEDIA.get(kind, "application/octet-stream")
            )
        except OSError as e:
            # src.tar 魔数嗅探 open() 竞删——与 stat 同归 404
            raise ApiError(404, "artifact file missing", "not_found") from e
        if media.startswith("text/html"):
            # 同源 HTML 产物挂 CSP sandbox 禁用脚本（服务端纵深兜底）
            headers = {**(headers or {}), "Content-Security-Policy": "sandbox"}
        if version and rec.get("sha256"):
            request.state.cache_control = "private, max-age=31536000, immutable"
        # 直传 stat_result 避免 starlette 惰性 stat 的 TOCTOU 500
        return FileResponse(
            path, media_type=media, headers=headers, stat_result=stat_res
        )
