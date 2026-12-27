"""候选目录只归一次构建所有。文件全部写完后才生成可供发布的路径。"""

from __future__ import annotations

import tempfile
from dataclasses import fields
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from texlate.pipeline.config import BuildArtifacts


def new_candidate_dir(work_dir: Path) -> Path:
    """在发布目录所在文件系统上独占一个候选目录。"""
    builds = work_dir / "builds"
    builds.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=builds, prefix=".candidate-"))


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
