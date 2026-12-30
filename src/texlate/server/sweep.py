"""产物清扫与保留策略后台维护（启动孤儿清理与周期淘汰）。"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import stat as stat_mod
import time
import uuid
from contextlib import suppress
from typing import TYPE_CHECKING

from texlate.core.fs import sha256_file
from texlate.server.common import confine_task_path, slim_terminal_tasks
from texlate.server.store import (
    ACTIVE_STATUSES,
    Store,
    valid_task_id,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable
    from pathlib import Path

    from texlate.server.runner import TaskRunner
    from texlate.server.settings import SettingsStore

log = logging.getLogger(__name__)


def dir_size(d: Path) -> int:
    """统计目录树内常规文件的总字节数；目录不存在或单文件不可读时安全忽略。"""
    total = 0
    try:
        for p in d.rglob("*"):
            with suppress(OSError):
                st = p.stat()
                if stat_mod.S_ISREG(st.st_mode):
                    total += st.st_size
    except OSError:
        pass
    return total


def retention_drop_order(
    candidates: Iterable[str], *, total_bytes: int, cap_bytes: int
) -> Generator[str, int, None]:
    """按容量上限逐个产出待淘汰 ``task_id``，调用方经 ``send(freed)`` 回传释放字节。"""
    for tid in candidates:
        if total_bytes <= cap_bytes:
            break
        freed = yield tid
        total_bytes -= freed


def _sweep_orphan_task_dirs(store: Store, root: Path) -> int:
    """启动清扫：删除 ``tasks/{id}`` 中无对应数据库记录的孤儿目录并返回清理数量。"""
    tasks_root = root / "tasks"
    if not tasks_root.is_dir():
        return 0
    known = set(store.tasks.task_ids())
    n = 0
    for d in tasks_root.iterdir():
        if not (valid_task_id(d.name) and d.name not in known):
            continue
        if d.is_dir() and not d.is_symlink():
            shutil.rmtree(d, ignore_errors=True)
        else:
            with suppress(OSError):
                d.unlink()
        n += 1
    return n


async def _slim_terminal(store: Store, runner: TaskRunner, tasks_dir: Path) -> None:
    """对所有终态任务目录清理未登记的中间文件。"""
    slimmed, slim_freed = await slim_terminal_tasks(store, tasks_dir, runner=runner)
    if slimmed:
        log.info("slim sweep: %d task(s), freed %d B", slimmed, slim_freed)


async def _sweep_delete(  # noqa: C901, PLR0913 -- 两阶段保留策略淘汰顺序清晰平铺
    store: Store,
    settings_store: SettingsStore,
    tasks_dir: Path,
    *,
    skip: set[str] | frozenset[str] = frozenset(),
    runner: TaskRunner | None = None,
    on_delete: Callable[[str], None] | None = None,
) -> None:
    """按 ``retention_days`` 与 ``retention_max_gb`` 策略淘汰过期或超容的终态任务。"""
    st = settings_store.load()
    days = int(st.get("retention_days") or 0)
    max_gb = int(st.get("retention_max_gb") or 0)
    if days <= 0 and max_gb <= 0:
        return
    removed: list[str] = []
    freed_bytes = 0

    async def _drop(tid: str) -> int:
        """跳过排队/执行中的在途任务后，条件删除数据库记录并移除任务目录。"""
        inflight = runner.inflight_task_ids() if runner is not None else ()
        if tid in skip or tid in inflight:
            return 0
        if not store.tasks.delete_task_guard(tid, blocked=ACTIVE_STATUSES):
            return 0
        if on_delete is not None:
            on_delete(tid)
        sz = await asyncio.to_thread(dir_size, tasks_dir / tid)
        await asyncio.to_thread(shutil.rmtree, tasks_dir / tid, ignore_errors=True)
        removed.append(tid)
        return sz

    if days > 0:
        cutoff = time.time() - days * 86400
        for tid in store.tasks.retention_candidates(cutoff):
            freed_bytes += await _drop(tid)
    if max_gb > 0:
        cap = max_gb * (1 << 30)
        total = await asyncio.to_thread(dir_size, tasks_dir)
        if total > cap:
            order = retention_drop_order(
                store.tasks.terminal_oldest_first(),
                total_bytes=total,
                cap_bytes=cap,
            )
            try:
                tid = next(order)
                while True:
                    sz = await _drop(tid)
                    freed_bytes += sz
                    tid = order.send(sz)
            except StopIteration:
                pass
    if removed:
        log.info(
            "retention sweep: %s",
            {"removed": removed, "freed_bytes": freed_bytes},
        )


def _collect_src_tar_refs(
    store: Store, *, skip: set[str] | frozenset[str] = frozenset()
) -> list[tuple[str, str, int, str]]:
    """收集非跳过任务的 ``src_tar`` 登记项 ``(task_id, rel, bytes, sha256)``。"""
    refs: list[tuple[str, str, int, str]] = []
    for tid in store.tasks.task_ids():
        if tid in skip or not valid_task_id(tid):
            continue
        rec = store.files.file_record(tid, "src_tar")
        if rec is None:
            continue
        rel = str(rec.get("path") or "")
        size = int(rec.get("bytes") or 0)
        sha = str(rec.get("sha256") or "")
        if rel and size > 0 and sha:
            refs.append((tid, rel, size, sha))
    return refs


def _dedup_src_tar_entries(  # noqa: C901, PLR0912 -- 安全校验、分组与原子换链平铺可读
    refs: Iterable[tuple[str, str, int, str]], tasks_dir: Path
) -> tuple[int, int]:
    """按 ``(dev, sha256, size)`` 硬链接去重重复 ``src.tar``，返回 ``(deduped, freed_bytes)``。"""
    groups: dict[tuple[int, str, int], list[tuple[Path, os.stat_result]]] = {}
    for tid, rel, expected_bytes, sha in refs:
        task_root = tasks_dir / tid
        confined = confine_task_path(task_root, rel, must_exist=False)
        if confined is None:
            continue
        raw_path = task_root / rel
        try:
            lst = raw_path.lstat()
        except OSError:
            continue
        if not stat_mod.S_ISREG(lst.st_mode) or lst.st_size != expected_bytes:
            continue
        groups.setdefault((lst.st_dev, sha, lst.st_size), []).append((confined, lst))

    deduped = 0
    freed = 0
    remaining_links: dict[tuple[int, int], int] = {}
    for (_dev, sha, size), items in groups.items():
        if len(items) < 2 or len({st.st_ino for _p, st in items}) < 2:  # noqa: PLR2004 -- 至少两个不同 inode 才需去重
            continue
        canon_path, canon_st = min(
            items, key=lambda x: (-x[1].st_nlink, x[0].as_posix())
        )
        try:
            if sha256_file(canon_path) != sha:
                continue
        except OSError:
            continue
        for cand_path, cand_st in items:
            if cand_st.st_ino == canon_st.st_ino:
                continue
            try:
                cur_st = cand_path.lstat()
                if (
                    not stat_mod.S_ISREG(cur_st.st_mode)
                    or cur_st.st_dev != cand_st.st_dev
                    or cur_st.st_ino != cand_st.st_ino
                    or cur_st.st_size != size
                    or sha256_file(cand_path) != sha
                ):
                    continue
            except OSError:
                continue
            tmp = cand_path.parent / f".{cand_path.name}.dedup-{uuid.uuid4().hex[:8]}"
            try:
                os.link(canon_path, tmp)
                tmp.replace(cand_path)
            except OSError:
                with suppress(OSError):
                    tmp.unlink()
                continue
            deduped += 1
            old_key = (cand_st.st_dev, cand_st.st_ino)
            rem = remaining_links.get(old_key, cur_st.st_nlink) - 1
            remaining_links[old_key] = rem
            if rem == 0:
                freed += size
    return deduped, freed


def dedup_live_src_tars(
    store: Store,
    tasks_dir: Path,
    *,
    skip: set[str] | frozenset[str] = frozenset(),
) -> tuple[int, int]:
    """对存活任务目录内内容相同的 ``src.tar`` 执行硬链接去重，返回 ``(deduped, freed_bytes)``。"""
    return _dedup_src_tar_entries(_collect_src_tar_refs(store, skip=skip), tasks_dir)


async def sweep_once(
    store: Store,
    settings_store: SettingsStore,
    runner: TaskRunner,
    tasks_dir: Path,
    *,
    on_delete: Callable[[str], None] | None = None,
) -> None:
    """执行一次保留策略清扫：终态瘦身、源包去重、超期/超容淘汰、段缓存裁剪与 WAL 检查点。"""
    await _slim_terminal(store, runner, tasks_dir)
    refs = _collect_src_tar_refs(store, skip=runner.inflight_task_ids())
    deduped, dedup_freed = await asyncio.to_thread(
        _dedup_src_tar_entries, refs, tasks_dir
    )
    if deduped:
        log.info("src.tar dedup: %d file(s), freed %d B", deduped, dedup_freed)
    await _sweep_delete(
        store,
        settings_store,
        tasks_dir,
        skip=runner.inflight_task_ids(),
        runner=runner,
        on_delete=on_delete,
    )
    pruned = 0
    while True:
        step = store.cache.prune_step()
        pruned += step
        if step == 0:
            break
        await asyncio.sleep(0)
    if pruned:
        log.info("cache prune: removed %d stale/overflow entry(ies)", pruned)
    store.wal_checkpoint()


async def retention_loop(
    store: Store,
    settings_store: SettingsStore,
    runner: TaskRunner,
    tasks_dir: Path,
    *,
    on_delete: Callable[[str], None] | None = None,
) -> None:
    """周期性后台清理循环（每 10 分钟执行一次，单次异常仅记录日志）。"""
    while True:
        await asyncio.sleep(600)
        try:
            await sweep_once(
                store, settings_store, runner, tasks_dir, on_delete=on_delete
            )
        except Exception as e:  # noqa: BLE001 -- 后台清扫失败只记录告警
            log.warning("retention sweep failed: %s", e)
