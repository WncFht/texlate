"""从最后一趟 TeX 主辅助文件提取唯一的 label 和 bibkey。"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_MAX_AUX = 8 << 20
_MAX_ENTRIES = 20_000
_KEY = re.compile(r"[^\s{}\\%\x00-\x1f]{1,512}")
_TOKENS = re.compile(r"\\.|[{}]")


def _groups(text: str) -> list[str]:
    """只读完整的连续花括号组。忽略嵌套标题内的分组和转义括号。"""
    groups = []
    depth = start = end = 0
    for match in _TOKENS.finditer(text):
        if match[0] == "{":
            if not depth:
                if text[end : match.start()].strip():
                    return []
                start = match.end()
            depth += 1
        elif match[0] == "}":
            depth -= 1
            if depth < 0:
                return []
            if not depth:
                groups.append(text[start : match.start()])
                end = match.end()
    return [] if depth or text[end:].strip() else groups


def read_labels(aux: Path) -> dict[str, str]:
    """返回目的地到源键的单射。子文件、别名和复用键缺少唯一性证据。"""
    with aux.open("rb") as file:
        data = file.read(_MAX_AUX + 1)
    if len(data) > _MAX_AUX:
        return {}
    rows = []
    for raw in data.decode("utf-8").splitlines():
        line = raw.lstrip()
        if line.startswith(r"\@input{"):
            return {}
        command, _, args = line.partition("{")
        if command not in (r"\newlabel", r"\bibcite"):
            continue
        fields = _groups("{" + args)
        if len(fields) != 2:  # noqa: PLR2004 -- \newlabel/\bibcite 固定两参
            return {}
        key, body = fields
        if command == r"\bibcite":
            dest = "cite." + key if body else ""
        else:
            if key.endswith("@cref"):
                continue
            parts = _groups(body)
            dest = parts[3] if len(parts) >= 4 else ""  # noqa: PLR2004 -- \newlabel 第 4 组为目的地
            if dest.startswith("cite."):
                return {}
        rows.append((dest, key, command))
        if len(rows) > _MAX_ENTRIES:
            return {}
    keys = Counter((cmd, key) for _, key, cmd in rows)
    names = Counter(name for name, _, _ in rows)
    return {
        name: key
        for name, key, cmd in rows
        if keys[cmd, key] == names[name] == 1
        and _KEY.fullmatch(key)
        and _KEY.fullmatch(name)
        and "." in name
    }


def pair_labels(original: dict[str, str], translated: dict[str, str]) -> dict[str, str]:
    """按目的地类别与源键配对，允许图号和页码变化。"""

    def unique(labels: dict[str, str]) -> dict[tuple[str, str], str]:
        ids = [(name.partition(".")[0], key) for name, key in labels.items()]
        counts = Counter(ids)
        return {
            obj: name for obj, name in zip(ids, labels, strict=True) if counts[obj] == 1
        }

    other = unique(translated)
    return {
        name: peer
        for obj, name in unique(original).items()
        if (peer := other.get(obj)) is not None
    }
