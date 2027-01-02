#!/usr/bin/env python3
"""从 CHANGELOG.md 提取指定版本的 Release Notes，并附加 Full Changelog 比较链接。"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

_VERSION_HEADING = re.compile(
    r"^##\s+(?:\[(?P<bracket>[^\]]+)\]|(?P<plain>\S+))(?:\s|$)"
)


def extract_section(text: str, version: str) -> str:
    """提取 ``## [version]`` 或 ``## version`` 到下一个 ``## `` 标题之间的正文。"""
    target = version.lstrip("v")
    lines: list[str] = []
    found = False
    for line in text.splitlines():
        if line.startswith("## "):
            if found:
                break
            match = _VERSION_HEADING.match(line)
            heading_ver = (
                (match.group("bracket") or match.group("plain")) if match else ""
            )
            if heading_ver.lstrip("v") == target:
                found = True
            continue
        if found:
            lines.append(line)
    if not found:
        msg = f"CHANGELOG.md 中未找到版本 {target} 的段落（期望 '## [{target}]'）"
        raise ValueError(msg)
    body = "\n".join(lines).strip()
    if not body:
        msg = f"CHANGELOG.md 中版本 {target} 的段落为空"
        raise ValueError(msg)
    return body


def previous_version_tag(current_tag: str, *, cwd: Path) -> str | None:
    """返回排除当前 tag 与非 ``v*`` tag（如 floating ``release``）后的上一版本 tag。"""
    result = subprocess.run(
        ["git", "tag", "--list", "v*", "--sort=-v:refname"],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=True,
    )
    for tag in (line.strip() for line in result.stdout.splitlines()):
        if tag and tag != current_tag:
            return tag
    return None


def build_release_notes(
    changelog_path: Path,
    version: str,
    *,
    repo: str | None = None,
    git_dir: Path | None = None,
) -> str:
    """构造完整 GitHub Release Notes 文本。"""
    clean_ver = version.lstrip("v")
    tag = f"v{clean_ver}"
    body = extract_section(changelog_path.read_text(encoding="utf-8"), clean_ver)
    if repo:
        prev = previous_version_tag(tag, cwd=git_dir or changelog_path.resolve().parent)
        if prev:
            body += f"\n\n**Full Changelog**: https://github.com/{repo}/compare/{prev}...{tag}"
    return body + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version", required=True, help="版本号或 tag（如 0.2.0 / v0.2.0）"
    )
    parser.add_argument(
        "--changelog", type=Path, default=Path("CHANGELOG.md"), help="CHANGELOG.md 路径"
    )
    parser.add_argument(
        "--repo", help="GitHub 仓库（如 WncFht/texlate），用于生成 compare 链接"
    )
    parser.add_argument("--out", type=Path, help="输出文件路径；省略时写入 stdout")
    args = parser.parse_args(argv)
    try:
        notes = build_release_notes(args.changelog, args.version, repo=args.repo)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(notes, encoding="utf-8")
    else:
        sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
