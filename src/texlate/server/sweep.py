"""产物清扫与保留策略后台维护模块。

包含启动阶段孤儿目录清理（``_sweep_orphan_task_dirs``）与周期性保留策略
（``sweep_once`` / ``retention_loop``），不依赖 FastAPI。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import stat as stat_mod
import time
from contextlib import suppress
from typing import TYPE_CHECKING

from texlate.server._common import slim_terminal_tasks
from texlate.server.store import (
    ACTIVE_STATUSES,
    Store,
    valid_task_id,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable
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
    """按容量上限驱动淘汰顺序的协程生成器。

    每轮产出下一个候选 ``task_id``，调用方执行删除后通过 ``send(freed)``
    反馈释放字节数，直至总占用降至 ``cap_bytes`` 以下或候选耗尽。
    """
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
    slimmed, slim_freed = await slim_terminal_tasks(
        store, tasks_dir, skip=runner.inflight_task_ids()
    )
    if slimmed:
        log.info("slim sweep: %d task(s), freed %d B", slimmed, slim_freed)


async def _sweep_delete(  # noqa: C901 -- 两阶段保留策略淘汰顺序清晰平铺
    store: Store,
    settings_store: SettingsStore,
    tasks_dir: Path,
    *,
    skip: set[str] | frozenset[str] = frozenset(),
    runner: TaskRunner | None = None,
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


async def sweep_once(
    store: Store,
    settings_store: SettingsStore,
    runner: TaskRunner,
    tasks_dir: Path,
) -> None:
    """执行一次保留策略清扫：终态瘦身、超期/超容淘汰、段缓存裁剪与 WAL 检查点。"""
    await _slim_terminal(store, runner, tasks_dir)
    await _sweep_delete(
        store,
        settings_store,
        tasks_dir,
        skip=runner.inflight_task_ids(),
        runner=runner,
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
) -> None:
    """周期性后台清理循环（每 10 分钟执行一次，单次异常仅记录日志）。"""
    while True:
        await asyncio.sleep(600)
        try:
            await sweep_once(store, settings_store, runner, tasks_dir)
        except Exception as e:  # noqa: BLE001 -- 后台清扫失败只记录告警
            log.warning("retention sweep failed: %s", e)
