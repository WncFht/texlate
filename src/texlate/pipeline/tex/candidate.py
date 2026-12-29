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


# 每个候选目录串行写入。取消协程不能停止正在运行的文件线程。
_pending_write: ContextVar[asyncio.Future[object] | None] = ContextVar(
    "candidate_write", default=None
)


async def candidate_write[**P, T](
    func: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """像 to_thread 一样传递上下文，保留真实的线程完成信号。"""
    writer = asyncio.get_running_loop().run_in_executor(
        None, copy_context().run, partial(func, *args, **kwargs)
    )
    try:
        return await asyncio.shield(writer)
    except asyncio.CancelledError:
        _pending_write.set(writer)
        raise


@contextmanager
def candidate_dir(work_dir: Path) -> Iterator[Path]:
    """取消时由最后一个写入者清理，避免已删除的目录被后台线程重建。"""
    path = new_candidate_dir(work_dir)
    token = _pending_write.set(None)

    def remove_after_write(writer: asyncio.Future[object]) -> None:
        if not writer.cancelled():
            writer.exception()  # 取消已交给调用方，取回线程结束时的异常。
        shutil.rmtree(path, ignore_errors=True)

    try:
        yield path
    finally:
        pending = _pending_write.get()
        _pending_write.reset(token)
        if pending is None:
            shutil.rmtree(path, ignore_errors=True)
        else:
            pending.add_done_callback(remove_after_write)


def seal_candidate(artifacts: BuildArtifacts) -> None:
    """原子改名，并将交付清单的所有路径同步指向封存目录。"""
    staging = artifacts.build_dir
    token = staging.name.removeprefix(".candidate-")
    final = staging.with_name(f"rev-{artifacts.rev}-{artifacts.engine}-{token}")
    paths = {
        descriptor.name: final / path.relative_to(staging)
        for descriptor in fields(artifacts)
        if isinstance((path := getattr(artifacts, descriptor.name)), Path)
    }
    files = {
        kind: final / path.relative_to(staging)
        for kind, path in artifacts.files.items()
    }
    staging.rename(final)
    for name, path in paths.items():
        setattr(artifacts, name, path)
    artifacts.files = files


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
