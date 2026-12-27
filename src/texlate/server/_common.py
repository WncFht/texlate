"""``texlate.server`` 顶层共享件——app/routers/server 叶双侧消费的同口径小件。

``slim_terminal_tasks``：``create_app`` retention loop 与
``POST /api/tasks/slim`` 端点的同一套终态瘦身扫描——两头曾各写一份
逐字节同构的循环（keep 白名单/keep_dirs/竞窗收窄口径漂移即双份维护
事故）。``src_tar_path``/``norm_doi``：routers refs/srccut 与
bibexport 三叶的私有拷贝单源化（``norm_doi`` 收编 bibexport 的
unquote 严格超集口径）。落点不选 ``store/_common``（其约定是「不依赖
任何叶」的常量 + 纯 FS 底料，async 编排进不去）也不选 ``worker/_common``
（worker 域内件，app/routers 拉它别扭）。轻依赖纪律同包 ``__init__``：
运行时只 import ``store`` 与 stdlib——fastapi 件一概不进本叶。
"""

from __future__ import annotations

import re
from functools import partial
from typing import TYPE_CHECKING
from urllib.parse import unquote

from texlate.server.store import TERMINAL_STATUSES, slim_task_dir

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
    from typing import IO

    from texlate.server.routers.deps import AppDeps
    from texlate.server.runner import TaskRunner
    from texlate.server.store import Store

# 任务目录里的本地状态件：不是可服务产物（不进 files 表），但 sweep
# 必须留——reading.json 是用户阅读位置（删了每拍静默丢进度），
# seqpos.json / sentmap.json 是对位与句级几何缓存（删了 reader 首开重付
# ~11s+ 重解析，撞上前端 15s 超时即 "signal timed out"），
# export-state/prefix.json 供单块重译复用冻结前缀（KV 缓存命中）。
_TASK_LOCAL_KEEP = frozenset(
    {"reading.json", "seqpos.json", "sentmap.json", "export-state/prefix.json"}
)


def published_input_root(task_root: Path, row: Mapping[str, object]) -> Path:
    """首译使用任务根，重新取译使用发布事务选中的独占目录。"""
    name = row.get("published_input")
    return task_root / str(name) if name else task_root


async def slim_terminal_tasks(
    store: Store,
    tasks_dir: Path,
    *,
    runner: TaskRunner,
    tenant: str | None = None,
    dry: bool = False,
) -> tuple[int, int]:
    """终态任务瘦身扫描 → ``(slimmed, freed_bytes)``。

    白名单 = files 表登记路径（``file_get`` 可服务面）+ ``_TASK_LOCAL_KEEP``
    本地状态件。保留已发布稿的修订快照、修复补丁与 ``base`` 整树。
    单块重译（``_ensure_scans`` 重解析 base/ + resplice 写 zh/）与
    share 打包的 glossary 指纹都读活树。``dry=True`` 同口径只算不删——
    给 UI 出「约可释放 X」预估。

    每个任务独立复核在途状态，清理期间由 runner 拒绝同任务重试或重译。
    """
    slimmed = 0
    freed = 0
    for tid in store.tasks.terminal_task_ids(tenant):
        row = store.get(tid)
        if row is None or str(row["status"]) not in TERMINAL_STATUSES:
            continue
        files = store.files.list_files(tid)
        keep = {str(rec["path"]) for rec in files.values()} | _TASK_LOCAL_KEEP
        keep_dirs_list: list[str] = []
        if row["published_rev"] or str(row["status"]) in ("done", "partial"):
            root = tasks_dir / tid
            inputs = published_input_root(root, row).relative_to(root)
            keep_dirs_list.append((inputs / "base").as_posix())
            keep.add((inputs / "export-state/prefix.json").as_posix())
            dual_rec = files.get("dual_json")
            if dual_rec is not None:
                dual_rel = str(dual_rec["path"])
                if "/" in dual_rel:
                    build_rel = dual_rel.rsplit("/", 1)[0]
                    keep.add(f"{build_rel}/revision.json")
                    keep.add(f"{build_rel}/seqpos.json")
                    keep.add(f"{build_rel}/sentmap.json")
                    # 重译时原文 PDF 会被复用，清理编译目录后仍需核对同版源键。
                    keep.add(f"{build_rel}/en.refs.json")
                    keep.add(f"{build_rel}/zh.refs.json")
                    keep_dirs_list.append(f"{build_rel}/fix-overlay")
        walk = partial(
            slim_task_dir, tasks_dir / tid, keep, tuple(keep_dirs_list), dry=dry
        )
        n = await runner.slim_if_idle(tid, walk, dry=dry)
        if n:
            slimmed += 1
            freed += n
    return slimmed, freed


_DOI_PREFIX_RX = re.compile(
    r"^(?:(?:https?://)?(?:dx\.|www\.)?doi\.org/|doi:\s*)", re.IGNORECASE
)
_DOI_RX = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)


def norm_doi(raw: object) -> str | None:
    """归一化 DOI：去除前缀、百分号解码、截断查询/锚点并转小写。

    非法形态或非 ``str`` 输入统一返回 ``None``。
    """
    if not isinstance(raw, str):
        return None
    d = _DOI_PREFIX_RX.sub("", raw.strip())
    d = unquote(d).split("?", 1)[0].split("#", 1)[0].strip().rstrip(".,;)]}")
    return d.lower() if _DOI_RX.match(d) else None


def confine_task_path(
    task_root: Path, rel: str, *, must_exist: bool = True
) -> Path | None:
    """将相对路径 ``rel`` 严格约束在 ``task_root`` 目录内；越界或缺失时返回 ``None``。"""
    if not rel:
        return None
    root_r = task_root.resolve()
    cand = (root_r / rel).resolve()
    if not cand.is_relative_to(root_r):
        return None
    if must_exist and not cand.is_file():
        return None
    return cand


def task_file_path(
    deps: AppDeps, task_id: str, kind: str, *, must_exist: bool = True
) -> Path | None:
    """解析 ``files`` 表中登记的 ``(task_id, kind)`` 路径，并限制在任务目录内。"""
    rec = deps.store.files.file_record(task_id, kind)
    if rec is None:
        return None
    return confine_task_path(
        deps.task_dir(task_id), str(rec.get("path") or ""), must_exist=must_exist
    )


def src_tar_path(deps: AppDeps, task_id: str) -> Path | None:
    """``src_tar`` 登记 blob 落盘定位：files 表登记 + resolve/is_relative_to 防逃逸。"""
    return task_file_path(deps, task_id, "src_tar", must_exist=True)


def read_stream_bounded(
    stream: IO[bytes], cap: int, *, chunk_size: int = 65536
) -> bytes | None:
    """按块有界读取二进制流，累计超出 ``cap`` 字节立即中止并返回 ``None``。"""
    if cap < 0:
        return None
    chunks: list[bytes] = []
    seen = 0
    while True:
        to_read = min(chunk_size, max(1, cap - seen + 1))
        chunk = stream.read(to_read)
        if not chunk:
            break
        seen += len(chunk)
        if seen > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)
