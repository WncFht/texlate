"""验证维护包的技能结构与 Markdown 本地文件链接，不访问外网。"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml
from markdown_it import MarkdownIt

SKILLS = {
    "maintain-docs",
    "maintain-prose",
    "maintain-decision-notes",
}
IGNORED = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".ruff_cache",
    ".claude",
    ".crossnote",
    "tmp",
    ".zcode",
}


def markdown_files(root: Path, *, exclude_dirs: frozenset[Path] = frozenset()):
    """剪枝依赖、符号链接、``docs/local/`` 及指定目录，避免进入大型临时树。"""
    root = root.resolve()
    excluded = set(exclude_dirs)
    excluded.add(root / "docs" / "local")
    for folder, dirs, names in os.walk(root, followlinks=False):
        folder_path = Path(folder)
        dirs[:] = [
            name
            for name in dirs
            if name not in IGNORED
            and not name.startswith(".venv")
            and not (folder_path / name).is_symlink()
            and (folder_path / name) not in excluded
        ]
        for name in sorted(names):
            path = folder_path / name
            if name.endswith(".md") and not path.is_symlink():
                yield path


def _local_links(md: MarkdownIt, path: Path) -> list[str]:
    """提取 Markdown 中非外链、带路径部分的本地链接目标。"""
    targets: list[str] = []
    for token in md.parse(path.read_text(encoding="utf-8")):
        for child in token.children or []:
            target = (
                child.attrGet("href")
                if child.type == "link_open"
                else child.attrGet("src")
                if child.type == "image"
                else None
            )
            if not target:
                continue
            url = urlsplit(target)
            if url.scheme or url.netloc or not url.path:
                continue
            targets.append(target)
    return targets


def _resolve_doc_target(destination: Path, pages: set[Path]) -> Path | None:
    """将文档链接或目录链接（``<dir>/README.md``）映射到已收录页面。"""
    if destination in pages:
        return destination
    if destination.is_dir():
        readme = (destination / "README.md").resolve()
        if readme in pages:
            return readme
    return None


def check_docs_navigation(
    docs_root: Path,
    parser: MarkdownIt | None = None,
    *,
    repo_root: Path | None = None,
    pages: set[Path] | None = None,
    edges: dict[Path, set[Path]] | None = None,
) -> list[str]:
    """验证 ``docs/`` 入口可达性；独立调用时同时校验本地链接与越界路径。"""
    docs_root = docs_root.resolve()
    boundary = (repo_root or docs_root).resolve()
    errors: list[str] = []
    if pages is None or edges is None:
        md = parser or MarkdownIt()
        pages = set(
            markdown_files(docs_root, exclude_dirs=frozenset({docs_root / "local"}))
        )
        raw_targets: dict[Path, list[Path]] = {}
        for page in sorted(pages):
            raw_targets[page] = []
            for target in _local_links(md, page):
                destination = (page.parent / unquote(urlsplit(target).path)).resolve()
                if not destination.is_relative_to(boundary) or not destination.exists():
                    errors.append(
                        f"{page.relative_to(docs_root)}：本地链接不存在或越出仓库：{target}"
                    )
                else:
                    raw_targets[page].append(destination)
        edges = {
            page: {
                resolved
                for dest in dests
                if (resolved := _resolve_doc_target(dest, pages)) is not None
            }
            for page, dests in raw_targets.items()
        }
    readme = docs_root / "README.md"
    pending = [readme]
    reached: set[Path] = set()
    while pending:
        page = pending.pop()
        if page in reached:
            continue
        reached.add(page)
        pending.extend(edges.get(page, ()))
    if readme not in pages:
        errors.append("缺少统一入口 README.md")
    errors.extend(
        f"{page.relative_to(docs_root)}：无法从 README.md 导航到此页面"
        for page in sorted(pages - reached)
    )
    print(f"docs 页面 {len(pages)} 份，入口可达 {len(pages & reached)} 份")
    return errors


def check(root: Path) -> list[str]:
    root = root.resolve()
    errors = []
    skills = root / ".agents/skills"
    found = {p.parent.name for p in skills.glob("*/SKILL.md")}
    if found != SKILLS:
        errors.append(
            f"技能集合不符：缺少 {sorted(SKILLS - found)}；"
            f"多出 {sorted(found - SKILLS)}"
        )
    for name in sorted(found):
        path = skills / name / "SKILL.md"
        parts = path.read_text(encoding="utf-8").split("---", 2)
        try:
            metadata = (
                yaml.safe_load(parts[1]) if len(parts) == 3 and not parts[0] else None
            )
            if not isinstance(metadata, dict) or metadata.get("name") != name:
                raise ValueError("frontmatter name 与目录不符")
            if (
                not isinstance(metadata.get("description"), str)
                or not metadata["description"].strip()
            ):
                raise ValueError("description 为空")
            ui = yaml.safe_load(
                (path.parent / "agents/openai.yaml").read_text(encoding="utf-8")
            )
            if (
                not ui["interface"]["display_name"]
                or not ui["interface"]["short_description"]
            ):
                raise ValueError("界面元数据为空")
        except (ValueError, TypeError, KeyError, OSError, yaml.YAMLError) as exc:
            errors.append(f"{path.relative_to(root)}：{exc}")
    parser = MarkdownIt()
    files = 0
    links = 0
    docs_root = (root / "docs").resolve()
    docs_pages: set[Path] = set()
    docs_raw_targets: dict[Path, list[Path]] = {}
    for path in sorted(markdown_files(root)):
        relative = path.relative_to(root)
        if relative.parts[:3] == (
            ".agents",
            "notes",
            "archived",
        ):
            continue
        files += 1
        in_docs = docs_root.is_dir() and path.is_relative_to(docs_root)
        if in_docs:
            docs_pages.add(path)
            docs_raw_targets[path] = []
        for target in _local_links(parser, path):
            links += 1
            destination = (path.parent / unquote(urlsplit(target).path)).resolve()
            if not destination.is_relative_to(root) or not destination.exists():
                errors.append(f"{relative}：本地链接不存在或越出仓库：{target}")
            elif in_docs:
                docs_raw_targets[path].append(destination)
    if docs_root.is_dir():
        docs_edges = {
            page: {
                resolved
                for dest in dests
                if (resolved := _resolve_doc_target(dest, docs_pages)) is not None
            }
            for page, dests in docs_raw_targets.items()
        }
        errors.extend(
            check_docs_navigation(
                docs_root,
                parser,
                repo_root=root,
                pages=docs_pages,
                edges=docs_edges,
            )
        )
    if not files:
        errors.append("没有扫描到 Markdown 文件")
    print(f"Markdown {files} 份，本地文件链接 {links} 条，技能 {len(found)} 个")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path())
    args = parser.parse_args()
    errors = check(args.root.resolve())
    for error in errors:
        print(error)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
