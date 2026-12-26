"""LaTeX 源码复制路由：将选区 ``seqs`` 切片为原始 ``.tex`` 片段。

``POST /api/task/{task_id}/latex``：接收 ``seqs`` 及可选首尾锚点，返回
``{latex, chunks, files, mode_used, approx?, truncated?}``。
核心切片逻辑位于 :mod:`texlate.server.srccut`，本模块负责租户校验、任务类型校验、
请求体绑定与通过 ``asyncio.to_thread`` 卸载文件 I/O。

只读接口：终态任务的分块行与 ``base/`` 源码树不可变，翻译进行中的任务在分块落库后
亦可直接调用。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

# FastAPI 注册期 eval_str 解析端点签名注解——Request 须驻运行时
from fastapi import Depends, Request

from texlate.server import srccut
from texlate.server._common import src_tar_path, task_file_path
from texlate.server.http import _api_error, json_body_guard
from texlate.server.schemas.srccut import LatexCutRequest, LatexCutResponse

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.server.routers.deps import AppDeps


_JSON_GUARD_DEP = Depends(json_body_guard)


def register(app: FastAPI, deps: AppDeps) -> None:
    """挂 ``POST /api/task/{task_id}/latex``。"""

    @app.post(
        "/api/task/{task_id}/latex",
        response_model=LatexCutResponse,
        response_model_exclude_none=True,
        dependencies=[_JSON_GUARD_DEP],
    )
    async def task_latex(
        request: Request, task_id: str, payload: LatexCutRequest
    ) -> dict[str, Any]:
        """选区 → 原始 LaTeX 切片（三级回落 + 句级裁剪 + 间隙回收）。

        400 seqs 非法/超限；404 task（租户隔离）；
        422 ``arxiv_html``（无 tex 源）或源码均不可得。
        """
        row = deps.get_task(request, task_id)
        if str(row["kind"]) == "arxiv_html":
            raise _api_error(422, "arxiv_html 链无 LaTeX 源", "no_latex_source")
        req = srccut.LatexRequest(
            seqs=tuple(payload.seqs),
            head=(payload.head or "")[: srccut.ANCHOR_MAX],
            tail=(payload.tail or "")[: srccut.ANCHOR_MAX],
            mode=payload.mode,
            gaps=payload.gaps,
        )
        rows = deps.store.chunks.spans_by_seqs(task_id, list(req.seqs))
        task_dir = deps.task_dir(task_id)
        try:
            # 文件 IO（base 树读/tar 成员拆/dual.json 解析）卸出事件循环
            return await asyncio.to_thread(
                srccut.cut_latex,
                task_dir=task_dir,
                src_tar=src_tar_path(deps, task_id),
                dual_path=task_file_path(deps, task_id, "dual_json"),
                rows=rows,
                req=req,
            )
        except srccut.SrcCutError as e:
            raise _api_error(e.status, e.detail, e.code) from e
