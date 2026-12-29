"""产物文件路由：清单 + kind 白名单下载（``?version=sha256`` 内容寻址）。

URL kind → media_type 表与 ``src.tar`` 物理 mime 嗅探随本域内聚。
"""

from __future__ import annotations

import stat as stat_mod
from typing import TYPE_CHECKING

from fastapi import Request, Response  # noqa: TC002 -- FastAPI 注册期解析端点签名注解
from fastapi.responses import FileResponse, JSONResponse

from texlate.core.fs import safe_filename
from texlate.server.common import confine_task_path
from texlate.server.http import _json_error
from texlate.server.runner import KIND_URL, URL_KIND
from texlate.server.schemas.files import FileManifestResponse

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps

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


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901 -- 嵌套端点分支计入
    """挂载产物文件端点。"""

    @app.get("/api/files/{task_id}", response_model=FileManifestResponse)
    async def files_list(request: Request, task_id: str) -> Response:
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
        return JSONResponse({"artifacts": out})

    @app.get("/api/files/{task_id}/{kind}")
    async def file_get(  # noqa: C901, PLR0911 -- 校验阶梯每层一个早退 return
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
            return _json_error(404, f"unknown kind {kind!r}", "not_found")
        rec = deps.store.files.file_record(task_id, db_kind)
        if rec is None:
            return _json_error(404, f"no artifact {kind}", "not_found")
        if version and rec.get("sha256") and version != rec["sha256"]:
            return _json_error(
                409,
                f"version mismatch: have {rec['sha256'][:12]}",
                "version_mismatch",
            )
        if version and rec.get("sha256"):
            request.state.cache_control = "private, immutable"
        path = confine_task_path(
            deps.task_dir(task_id), str(rec["path"]), must_exist=False
        )
        if path is None:
            return _json_error(404, "artifact file missing", "not_found")
        try:
            stat_res = path.stat()
        except OSError:
            return _json_error(404, "artifact file missing", "not_found")
        if not stat_mod.S_ISREG(stat_res.st_mode):
            return _json_error(404, "artifact file missing", "not_found")
        headers = None
        if download:
            # 旧式 arxiv_id 含 '/'（如 hep-th/9901001），白名单化防畸形响应头
            stem = safe_filename(str(row.get("arxiv_id") or task_id), strip_dirs=False)
            headers = {
                "Content-Disposition": (f'attachment; filename="texlate-{stem}-{kind}"')
            }
        try:
            media = (
                _src_tar_media(str(row["kind"]), path)
                if kind == "src.tar"
                else _MEDIA.get(kind, "application/octet-stream")
            )
        except OSError:
            # src.tar 魔数嗅探 open() 竞删——与 stat 同归 404
            return _json_error(404, "artifact file missing", "not_found")
        if media.startswith("text/html"):
            # 同源 HTML 产物挂 CSP sandbox 禁用脚本（服务端纵深兜底）
            headers = {**(headers or {}), "Content-Security-Policy": "sandbox"}
        # 直传 stat_result 避免 starlette 惰性 stat 的 TOCTOU 500
        return FileResponse(
            path, media_type=media, headers=headers, stat_result=stat_res
        )
