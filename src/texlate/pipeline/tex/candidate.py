"""候选目录只归一次构建所有。文件全部写完后才生成可供发布的路径。"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import fields
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from texlate.pipeline.config import BuildArtifacts, PipelineCallbacks


def new_candidate_dir(work_dir: Path) -> Path:
    """在发布目录所在文件系统上独占一个候选目录。"""
    builds = work_dir / "builds"
    builds.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=builds, prefix=".candidate-"))


# 候选目录共享正在写入的线程池 future 集合（跨 asyncio.create_task 共享引用），
# 调用方在 shield 前即登记，确保任何取消窗口下都能待全部写线程收尾后再 rmtree。
_pending_writes: ContextVar[set[asyncio.Future[object]] | None] = ContextVar(
    "candidate_writes", default=None
)


async def candidate_write[**P, T](
    func: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """像 to_thread 一样传递上下文，保留真实的线程完成信号。"""
    writer = asyncio.get_running_loop().run_in_executor(
        None, copy_context().run, partial(func, *args, **kwargs)
    )
    writes = _pending_writes.get()
    if writes is not None:
        writes.add(writer)
    try:
        res = await asyncio.shield(writer)
    except asyncio.CancelledError:
        if writes is not None and writer.done():
            writes.discard(writer)
            if not writer.cancelled():
                writer.exception()
        raise
    else:
        if writes is not None:
            writes.discard(writer)
        return res


@contextmanager
def candidate_dir(work_dir: Path) -> Iterator[Path]:
    """取消时由最后一个写入者清理，避免已删除的目录被后台线程重建。"""
    path = new_candidate_dir(work_dir)
    writes: set[asyncio.Future[object]] = set()
    token = _pending_writes.set(writes)

    try:
        yield path
    finally:
        _pending_writes.reset(token)
        pending: list[asyncio.Future[object]] = []
        for w in list(writes):
            if w.done():
                if not w.cancelled():
                    w.exception()  # 统一回收已完成 future 的异常
            else:
                pending.append(w)
        if not pending:
            shutil.rmtree(path, ignore_errors=True)
        else:
            remaining = len(pending)

            def _remove_when_done(writer: asyncio.Future[object]) -> None:
                nonlocal remaining
                if not writer.cancelled():
                    writer.exception()  # 取消已交给调用方，取回线程结束时的异常。
                remaining -= 1
                if remaining == 0:
                    shutil.rmtree(path, ignore_errors=True)

            for w in pending:
                w.add_done_callback(_remove_when_done)


def seal_candidate(artifacts: BuildArtifacts) -> None:
    """原子改名，并将交付清单的所有路径字段同步指向封存目录。"""
    staging = artifacts.build_dir
    token = staging.name.removeprefix(".candidate-")
    final = staging.with_name(f"rev-{artifacts.rev}-{artifacts.engine}-{token}")
    paths = {
        descriptor.name: final / path.relative_to(staging)
        for descriptor in fields(artifacts)
        if isinstance((path := getattr(artifacts, descriptor.name)), Path)
    }
    staging.rename(final)
    for name, path in paths.items():
        setattr(artifacts, name, path)


def publish_candidate(artifacts: BuildArtifacts, callbacks: PipelineCallbacks) -> None:
    """发布回调成功后交出目录所有权。回调拒绝时只清理本次封存目录。"""
    if callbacks.cancelled():
        raise asyncio.CancelledError
    seal_candidate(artifacts)
    if callbacks.on_publish is not None:
        sealed = artifacts.build_dir
        try:
            callbacks.on_publish(artifacts.rev, artifacts.engine, artifacts)
        except BaseException:
            shutil.rmtree(sealed, ignore_errors=True)
            raise
