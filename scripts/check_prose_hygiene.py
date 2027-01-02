#!/usr/bin/env python3
"""Scan Python (and optional TS/JS) prose for bare noqa tags and session residue.

Default target is ``src/texlate/``. Pass explicit files or directories (including
``web/src/``) to narrow or expand the scan. Exit 0 when clean, 1 on findings.
"""

from __future__ import annotations

import argparse
import ast
import io
import os
import pathlib
import re
import sys
import tokenize
from typing import NamedTuple

NOQA_RX = re.compile(r"#\s*noqa\b(.*)$", re.IGNORECASE)
NOQA_REASON_RX = re.compile(r"--\s*\S")

RESIDUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ticket-id", re.compile(r"\bP[0-3]\s*#\d+\b")),
    ("task-id", re.compile(r"\bt_[0-9a-f]{4}\b")),
    ("review-note", re.compile(r"审阅(?:中|要求|决定|意见|结论)")),
)

PY_SUFFIXES = frozenset({".py", ".pyi"})
JS_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
SKIP_DIRS = frozenset(
    {".git", ".venv", "node_modules", "__pycache__", "static", "dist"}
)

# Best-effort JS/TS lexer: handles strings, simple regex literals, and skips word-internal apostrophes,
# but does not model full JS expression grammar (e.g. regex literals after keywords like `return`).
JS_COMMENT_RX = re.compile(
    r"""(?:"(?:\\.|[^"\\\n])*"|(?<![A-Za-z])'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`|(?:^|[=(,:\[!&|?{};])[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n])+/[a-z]*)|(?P<line>//[^\n]*)|(?P<block>/\*[\s\S]*?\*/)""",
    re.MULTILINE,
)


class Finding(NamedTuple):
    path: str
    line: int
    kind: str
    detail: str


def _iter_files(targets: list[pathlib.Path]) -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()
    for target in targets:
        if target.is_file():
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(target)
            continue
        if not target.is_dir():
            continue
        for folder, dirs, names in os.walk(target, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            folder_path = pathlib.Path(folder)
            for name in sorted(names):
                path = folder_path / name
                if path.suffix not in (PY_SUFFIXES | JS_SUFFIXES) or not path.is_file():
                    continue
                resolved = path.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(path)
    return files


def _check_residue(rel: str, lineno: int, text: str, findings: list[Finding]) -> None:
    for kind, rx in RESIDUE_PATTERNS:
        match = rx.search(text)
        if match is not None:
            snippet = text.strip()
            findings.append(
                Finding(rel, lineno, kind, f"{match.group(0)!r} in: {snippet[:100]}")
            )


def _docstring_spans(source: str) -> list[tuple[int, str]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    spans: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        if not node.body:
            continue
        first = node.body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            spans.append((first.lineno, first.value.value))
    return spans


def _scan_python(path: pathlib.Path, rel: str) -> list[Finding]:
    source = path.read_text(encoding="utf-8", errors="replace")
    findings: list[Finding] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type != tokenize.COMMENT:
                continue
            comment = tok.string
            noqa = NOQA_RX.search(comment)
            if noqa is not None and NOQA_REASON_RX.search(noqa.group(1)) is None:
                findings.append(
                    Finding(rel, tok.start[0], "bare-noqa", comment.strip())
                )
            _check_residue(rel, tok.start[0], comment, findings)
    except tokenize.TokenError:
        pass
    for start_line, doc in _docstring_spans(source):
        for offset, line in enumerate(doc.splitlines()):
            _check_residue(rel, start_line + offset, line, findings)
    return findings


def _scan_js(path: pathlib.Path, rel: str) -> list[Finding]:
    source = path.read_text(encoding="utf-8", errors="replace")
    findings: list[Finding] = []
    for match in JS_COMMENT_RX.finditer(source):
        comment = match.group("line") or match.group("block")
        if comment is None:
            continue
        start_line = source.count("\n", 0, match.start()) + 1
        for offset, line in enumerate(comment.splitlines()):
            _check_residue(rel, start_line + offset, line, findings)
    return findings


def _display_path(path: pathlib.Path, root: pathlib.Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        help="Files or directories to scan (default: src/texlate/).",
    )
    parser.add_argument(
        "--include-web",
        action="store_true",
        help="Also scan web/src/ when no explicit paths are provided.",
    )
    args = parser.parse_args(argv)

    root = pathlib.Path.cwd().resolve()
    if args.paths:
        targets = [pathlib.Path(p) for p in args.paths]
        missing = [t for t in targets if not t.exists()]
        if missing:
            for path in missing:
                print(
                    f"prose-hygiene: path does not exist: {path}",
                    file=sys.stderr,
                )
            return 2
    else:
        targets = [root / "src" / "texlate"]
        if args.include_web:
            targets.append(root / "web" / "src")

    files = _iter_files(targets)
    findings: list[Finding] = []
    for path in files:
        rel = _display_path(path, root)
        if path.suffix in PY_SUFFIXES:
            findings.extend(_scan_python(path, rel))
        elif path.suffix in JS_SUFFIXES:
            findings.extend(_scan_js(path, rel))

    for item in findings:
        print(f"{item.path}:{item.line}: [{item.kind}] {item.detail}")

    by_kind: dict[str, int] = {}
    for item in findings:
        by_kind[item.kind] = by_kind.get(item.kind, 0) + 1
    summary = ", ".join(f"{k}={v}" for k, v in sorted(by_kind.items())) or "clean"
    print(
        f"prose-hygiene: {len(findings)} finding(s) across {len(files)} file(s) ({summary})"
    )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
