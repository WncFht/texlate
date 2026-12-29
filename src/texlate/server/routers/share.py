"""share 域路由：``.share.zip`` 导入（校验解包→建行）与终态任务事后打包发布。

原 ``create_app`` share 导入/导出两端点 + manifest key_parts 白名单闸
+ share.zip 任务目录镜像登记（产物面 ``share.zip`` kind）。
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

# FastAPI 注册期 eval_str 解析端点签名注解——Request/Response 须驻运行时
from fastapi import Request, Response  # noqa: TC002
from fastapi.responses import JSONResponse

from texlate.arxiv.fetch import normalize_arxiv_id, valid_id
from texlate.channels.validate import validate_model
from texlate.pipeline.config import FRONT_MATTER_NAMES
from texlate.pipeline.share import (
    REQUIRED_ARTIFACTS,
    ShareError,
    cache_key_for,
    index_lookup,
    share_key,
    share_pack_publish,
    unpack_share,
)
from texlate.server.http import (
    _accepted,
    _api_error,
    _discard_part,
    _form_options,
    _json_error,
    _options_json_checked,
    _parse_multipart,
    _require_file_part,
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
from texlate.server.store import new_task_id, row_json

if TYPE_CHECKING:
    from fastapi import FastAPI

    from texlate.pipeline.share import ShareManifest
    from texlate.server.routers.deps import AppDeps

log = logging.getLogger(__name__)


def _share_parts_checked(
    parts: dict[str, str],
) -> tuple[str, str, str, str, int | None]:
    """Manifest key_parts → ``(base, ver_s, model, lang, ver)`` 白名单校验。

    ``arxiv_id`` 必须裸 id（版本只走 ``version`` 键，嵌 ``vN`` 后缀即
    400）；``target_lang`` ∈ TARGET_LANGS；``model`` 过 ``validate_model``；
    ``version`` 仅接受 ``vN`` 形式或空串（非数字形式在此直接拒绝）。所有违例返回 ``share_invalid``。
    """
    base, embedded = normalize_arxiv_id(parts["arxiv_id"])
    if embedded is not None or not valid_id(base):
        raise _api_error(
            400, f"key_parts.arxiv_id 非法: {parts['arxiv_id']!r}", "share_invalid"
        )
    lang = parts["target_lang"]
    if lang not in TARGET_LANGS:
        raise _api_error(
            400, f"key_parts.target_lang ∈ {sorted(TARGET_LANGS)}", "share_invalid"
        )
    try:
        model = validate_model(parts["model"])
    except ValueError as e:
        raise _api_error(400, f"key_parts.model: {e}", "share_invalid") from e
    ver_s = parts["version"]  # "v5" 钉版 / "" latest 别名
    if ver_s and not re.fullmatch(r"v\d{1,3}", ver_s):
        raise _api_error(
            400, f"key_parts.version 须为 vN 钉版形: {ver_s!r}", "share_invalid"
        )
    return base, ver_s, model, lang, (int(ver_s[1:]) if ver_s else None)


def _copy_share_hit(
    out_dir: Path, key: str, tmp: Path, expected_sha: str | None
) -> tuple[str, int, str] | None:
    """同一共享键下的包可能已被其他任务替换，校验本次实际复制的文件。"""
    try:
        hit = index_lookup(out_dir / "index.jsonl", key)
        name = str((hit or {}).get("url") or "")
        if name in ("", ".", "..") or any(c in name for c in "/\\\x00"):
            return None
        shutil.copyfile(out_dir / name, tmp)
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
    )
    async def share_import(request: Request) -> Response:
        """``.share.zip`` → 校验解包 → ``kind="share"`` 任务入队。

        端点只做机械校验（``unpack_share``：format/share_key 自洽/逐产物
        sha256 对账）+ key_parts 白名单（arxiv_id 形态、target_lang ∈
        TARGET_LANGS、model 合法性、version 钉版形 ``vN``）；译文可信度
        由 worker ``_run_share`` 全链重跑承担（2026-09-16-shared-cache.md §5）。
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
                # 逐成员 sha256+ 解压跑满 CPU 秒级——卸出事件循环（share_pack 同口径）
                mf = await asyncio.to_thread(_stage)
                parts = mf.key_parts
                base, ver_s, model, lang, ver = _share_parts_checked(parts)
                options = _form_options(form)
                options.pop("channel_id", None)  # 共享包使用清单元数据，不指定本地渠道
                # 审计载荷强制覆盖——调用方 options 不得伪造 share 来源字段；
                # 注入后再次校验序列化大小上限。
                options["share"] = {
                    "share_key": mf.share_key,
                    "contributor": mf.contributor,
                    "created_at": mf.created_at,
                    "key_parts": dict(parts),
                }
                # 任务 fm 锁定为包内容集——对账面要求本地扫描集与生产者
                # 同料（多扫必 miss、少扫留 extra）；同时让 cache_key/
                # 扫描/manifest 三面对同一显式 dict 自洽。调用方自带
                # front_matter 在此被覆盖（∩NAMES 挡包内脏串）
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
                _options_json_checked(options)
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
                    cache_key=cache_key_for(
                        arxiv_id=base,
                        version=ver,
                        model=model,
                        target_lang=lang,
                        api_key=auth.api_key,
                        source="eprint",
                        # 包内容随生产者 fm 定形——导入任务须与后续同 fm
                        # 请求同桶（key_parts 缺键 = 前置全盖过的历史包）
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
                raise _api_error(
                    400, f"share bundle invalid: {e}", "share_invalid"
                ) from e
            except sqlite3.IntegrityError:
                # reuse 语义下并发同键撞 ACTIVE 唯一索引——归 duplicate_active
                await deps.drop_task_dir(tid)
                raise _api_error(
                    409, "active task exists", "duplicate_active"
                ) from None
            except Exception:
                # 落盘/解包/校验/建行/入队任何失败（含 _ApiError 与非预期异常）
                # ——task 目录一并收掉，不留孤儿（upload 端点 B4 同口径）
                await deps.drop_task_dir(tid)
                raise
            if str(row["id"]) != tid:
                # reuse/idempotent 命中旧行——本次解包现场作废（行从未建）
                await deps.drop_task_dir(tid)
            return _accepted(row, status, extra)
        finally:
            _discard_part(file)

    @app.post("/api/task/{task_id}/share/pack", response_model=SharePackResponse)
    async def share_pack(request: Request, task_id: str) -> Response:  # noqa: C901, PLR0911 -- 守卫阶梯平铺
        """终态任务事后打 ``.share.zip``（2026-09-16-shared-cache.md §6「完成后提示分享」服务端面）。

        与 worker ``_maybe_share_pack`` 完成钩同口径：key_parts 由
        ``worker.share_pack_manifest`` 从任务行现值派生，产物取
        ``tasks/{id}/`` 下 ``REQUIRED_ARTIFACTS``（zh.pdf 缺席落 partial
        包）。已发布任务只复用本版登记过且摘要相同的包。``kind=share``（导入产物不自包）/``arxiv_html``
        （html 链产不出 zh-src.zip，且 HTML chunk 与 share 包 TeX chunk
        不对版不可比对）与 reuse 命中任务（产物物化自他任务、生效术语表
        不可知）→ 422；非 done/partial → 409；缺必需产物 → 422。
        响应 ``{share_key, url, bytes}``——``url`` 与 index 行同口径
        （包文件名）。
        """
        row = deps.get_task(request, task_id)
        if str(row["kind"]) in ("share", "arxiv_html"):
            return _json_error(
                422,
                f"kind={row['kind']} 任务不打共享包（产物形态不参与共享寻址）",
                "share_pack_rejected",
            )
        opts = row_json(row, "options_json")
        if opts.get("reuse_hit"):
            return _json_error(
                422,
                f"reuse 命中任务（产物物化自 {opts['reuse_hit']}）不打共享包",
                "share_pack_rejected",
            )
        if row["status"] not in ("done", "partial"):
            return _json_error(
                409,
                f"任务状态 {row['status']}：仅 done/partial 终态可打包",
                "invalid_state",
            )
        task_root = deps.task_dir(task_id)
        manifest = await asyncio.to_thread(share_pack_manifest_for_row, task_root, row)
        if manifest is None:
            return _json_error(
                422,
                "任务无 arxiv_id（不参与共享寻址）",
                "share_pack_rejected",
            )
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
            return _json_error(409, "译稿已更新，请重新打包", "invalid_state")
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
                    return _json_error(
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
                    return _json_error(409, "译稿已更新，请重新打包", "invalid_state")
                tmp.replace(task_root / "share.zip")
                deps.store.files.put_file(
                    task_id, "share_zip", "share.zip", size=size, sha256=sha, rev=rev
                )
        except (OSError, ShareError) as e:
            return _json_error(422, f"share 打包失败: {e}", "share_pack_failed")
        return JSONResponse({"share_key": key, "url": name, "bytes": size})
