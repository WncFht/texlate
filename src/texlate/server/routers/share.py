"""share 路由：``.share.zip`` 导入与终态任务事后打包发布。"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import Request, Response  # noqa: TC002 -- FastAPI 注册期解析端点签名注解

from texlate.arxiv.fetch import normalize_arxiv_id, valid_id
from texlate.llm.channels.validate import validate_model
from texlate.pipeline.config import FRONT_MATTER_NAMES
from texlate.pipeline.share import (
    REQUIRED_ARTIFACTS,
    ShareError,
    resolve_share_bundle,
    share_key,
    share_pack_publish,
    task_cache_key,
    unpack_share,
)
from texlate.server.http import (
    ApiError,
    _discard_part,
    _form_options,
    _parse_multipart,
    _require_file_part,
    build_accepted,
)
from texlate.server.runner import (
    share_artifact_paths,
    share_pack_manifest_for_row,
)
from texlate.server.runner.state import file_meta
from texlate.server.schemas.common import TARGET_LANGS
from texlate.server.schemas.share import SharePackResponse
from texlate.server.schemas.tasks import AcceptedResponse
from texlate.server.settings import share_dir
from texlate.server.store import new_task_id
from texlate.server.store.capabilities import share_pack_reject_reason

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.pipeline.share import ShareManifest
    from texlate.server.routers.deps import AppDeps

log = logging.getLogger(__name__)


def _share_parts_checked(
    parts: dict[str, str],
) -> tuple[str, str, str, str, int | None]:
    """校验 manifest ``key_parts``（裸 ``arxiv_id``、合法语言/模型、``vN`` 或空版本）。"""
    base, embedded = normalize_arxiv_id(parts["arxiv_id"])
    if embedded is not None or not valid_id(base):
        raise ApiError(
            400, f"key_parts.arxiv_id 非法: {parts['arxiv_id']!r}", "share_invalid"
        )
    lang = parts["target_lang"]
    if lang not in TARGET_LANGS:
        raise ApiError(
            400, f"key_parts.target_lang ∈ {sorted(TARGET_LANGS)}", "share_invalid"
        )
    try:
        model = validate_model(parts["model"])
    except ValueError as e:
        raise ApiError(400, f"key_parts.model: {e}", "share_invalid") from e
    ver_s = parts["version"]  # "v5" 钉版 / "" latest 别名
    if ver_s and not re.fullmatch(r"v\d{1,3}", ver_s):
        raise ApiError(
            400, f"key_parts.version 须为 vN 钉版形: {ver_s!r}", "share_invalid"
        )
    return base, ver_s, model, lang, (int(ver_s[1:]) if ver_s else None)


def _copy_share_hit(
    out_dir: Path, key: str, tmp: Path, expected_sha: str | None
) -> tuple[str, int, str] | None:
    """同一共享键下的包可能已被其他任务替换，校验本次实际复制的文件。"""
    try:
        resolved = resolve_share_bundle(out_dir, key)
        if resolved is None:
            return None
        name, bundle = resolved
        shutil.copyfile(bundle, tmp)
        size, sha = file_meta(tmp)
    except (OSError, UnicodeDecodeError) as e:
        log.warning("share index or bundle unreadable for %s, repacking: %s", key, e)
        return None
    if expected_sha is not None and sha != expected_sha:
        return None
    return name, size, sha


def register(app: FastAPI, deps: AppDeps) -> None:  # noqa: C901, PLR0915 -- 端点面平铺
    """挂载 share 域端点（导入 + 事后打包）。"""

    @app.post(
        "/api/share/import",
        response_model=AcceptedResponse,
        response_model_exclude_none=True,
        responses={202: {"model": AcceptedResponse}},
    )
    async def share_import(request: Request, response: Response) -> AcceptedResponse:
        """``.share.zip`` → 校验解包 → ``kind="share"`` 任务入队。

        端点只做机械校验（``unpack_share``：format/share_key 自洽/逐产物
        sha256 对账）+ key_parts 白名单（arxiv_id 形态、target_lang ∈
        TARGET_LANGS、model 合法性、version 钉版形 ``vN``）；译文可信度
        由 runner ``run_tex_or_share`` 全链重跑承担。
        model/lang/arxiv_id/version 一律取 manifest key_parts（内容生产
        者口径）——与上传者自身 model 设置不同**不拒**：包自描述，任务行
        记 manifest 真值，上传者配置不进寻址。``cache_key`` 按钉版形态
        重算——后来的 ``id@vN`` 请求经 ``find_reusable`` 真命中本产物。
        """
        form = await _parse_multipart(request, deps.spool_dir)
        file = _require_file_part(form)
        try:
            tid = new_task_id()
            tdir = deps.task_dir(tid)

            def _stage() -> ShareManifest:
                bundle_dir = tdir / "upload"
                bundle_dir.mkdir(parents=True, exist_ok=True)
                bundle = bundle_dir / "bundle.share.zip"
                file.path.replace(bundle)  # spool → 任务目录同 fs rename
                return unpack_share(bundle, tdir / "share")

            try:
                mf = await asyncio.to_thread(_stage)
                parts = mf.key_parts
                base, ver_s, model, lang, ver = _share_parts_checked(parts)
                options = _form_options(form)
                options.pop("channel_id", None)  # 共享包使用清单元数据，不指定本地渠道
                # 强制覆盖防调用方伪造 share 来源；注入后重验大小上限
                options["share"] = {
                    "share_key": mf.share_key,
                    "contributor": mf.contributor,
                    "created_at": mf.created_at,
                    "key_parts": dict(parts),
                }
                # 锁定为包内 front_matter（∩NAMES 过滤脏串），保持对账与 cache_key 一致
                bundle_fm = (
                    frozenset(
                        x.strip()
                        for x in str(parts.get("front_matter") or "").split(",")
                        if x.strip()
                    )
                    & FRONT_MATTER_NAMES
                )
                options["front_matter"] = {
                    k: k in bundle_fm for k in ("abstract", "title", "author")
                }
                auth = deps.auth(request)
                effort = deps.reasoning_effort_for(request, model)
                if effort:
                    options["reasoning_effort"] = effort
                row, status, extra = deps.create_and_enqueue(
                    request,
                    kind="share",
                    arxiv_id=f"{base}{ver_s}",
                    source_name=file.filename or "bundle.share.zip",
                    title="",
                    model=model,
                    target_lang=lang,
                    options=options,
                    prefer="reuse",
                    cache_key=task_cache_key(
                        arxiv_id=base,
                        version=ver,
                        model=model,
                        target_lang=lang,
                        api_key=auth.api_key,
                        source="eprint",
                        front_matter=bundle_fm,
                        reasoning_effort=effort,
                        options=options,
                        config={
                            **auth.settings,
                            "base_url": auth.base_url,
                            "dialect": auth.dialect,
                        },
                        glossary_hash=parts["glossary_hash"],
                    ),
                    task_id=tid,
                    incoming_bytes=file.size,
                )
            except ShareError as e:
                await deps.drop_task_dir(tid)
                raise ApiError(
                    400, f"share bundle invalid: {e}", "share_invalid"
                ) from e
            except sqlite3.IntegrityError:
                await deps.drop_task_dir(tid)
                raise ApiError(409, "active task exists", "duplicate_active") from None
            except Exception:
                await deps.drop_task_dir(tid)
                raise
            if str(row["id"]) != tid:
                # 命中旧行，清理未消费的解包目录
                await deps.drop_task_dir(tid)
            response.status_code = status
            return build_accepted(row, extra)
        finally:
            _discard_part(file)

    @app.post("/api/task/{task_id}/share/pack", response_model=SharePackResponse)
    async def share_pack(request: Request, task_id: str) -> SharePackResponse:
        """终态任务事后打 ``.share.zip``。

        与 runner ``maybe_share_pack`` 完成钩同口径：资格判定与 ``TaskCore.shareable``
        共享 ``share_pack_reject_reason``。
        """
        row = deps.get_task(request, task_id)
        rejected = share_pack_reject_reason(row)
        if rejected is not None:
            status_code, detail, code = rejected
            raise ApiError(status_code, detail, code)
        task_root = deps.task_dir(task_id)
        manifest = await asyncio.to_thread(share_pack_manifest_for_row, task_root, row)
        assert manifest is not None  # noqa: S101 -- share_pack_reject_reason 已校验 valid_id(base)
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
        out_dir = share_dir(deps.root)
        rev = row["published_rev"]
        if (deps.store.get(task_id) or {}).get("published_rev") != rev:
            raise ApiError(409, "译稿已更新，请重新打包", "invalid_state")
        mirror = deps.store.files.file_record(task_id, "share_zip")
        expected_sha = mirror["sha256"] if mirror and mirror["rev"] == rev else None
        art_paths = share_artifact_paths(deps.store, task_id, task_root)
        missing = [
            n
            for n in REQUIRED_ARTIFACTS
            if n not in art_paths and not (task_root / n).is_file()
        ]
        # 无本地产物的未发布任务只能从共享目录恢复。
        index_only = (
            not rev and not art_paths and len(missing) == len(REQUIRED_ARTIFACTS)
        )
        try:
            task_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=task_root) as scratch:
                tmp = Path(scratch) / "share.zip"
                hit = None
                if expected_sha or index_only:
                    hit = await asyncio.to_thread(
                        _copy_share_hit, out_dir, key, tmp, expected_sha
                    )
                if hit:
                    name, size, sha = hit
                elif missing:
                    raise ApiError(
                        422, f"缺必需产物: {missing}", "share_pack_artifacts"
                    )
                else:
                    bundle, _ = await asyncio.to_thread(
                        share_pack_publish,
                        task_root,
                        manifest,
                        out_dir,
                        artifact_paths=art_paths or None,
                        mirror_path=tmp,
                    )
                    name = bundle.name
                    size, sha = await asyncio.to_thread(file_meta, tmp)
                if (deps.store.get(task_id) or {}).get("published_rev") != rev:
                    raise ApiError(409, "译稿已更新，请重新打包", "invalid_state")
                tmp.replace(task_root / "share.zip")
                deps.store.files.put_file(
                    task_id, "share_zip", "share.zip", size=size, sha256=sha, rev=rev
                )
        except (OSError, ShareError) as e:
            raise ApiError(422, f"share 打包失败: {e}", "share_pack_failed") from e
        return SharePackResponse(share_key=key, url=name, bytes=size)
