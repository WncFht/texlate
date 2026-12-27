"""仅当原文、类型和有序数学对象可唯一核对时，复用冻结译文。"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from bs4 import BeautifulSoup

from texlate.arxiv.html import TRANSLATE_CTX
from texlate.core.models import normalize_kind
from texlate.core.nets import PH_RX
from texlate.pipeline.config import delivered_db

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.arxiv.html import HtmlBlock, HtmlTarget

type _Object = tuple[str, str, str]
type _Key = tuple[str, tuple[str, ...], tuple[_Object, ...]]
type _Locations = dict[tuple[int, int], list[_Object]]

_REFERENCE = re.compile(
    r"\\(?:(cite[a-zA-Z]*)|ref|eqref|autoref|cref|Cref)(?:\[[^{}\[\]]*\]){0,2}\{[^{}]+\}"
)
_POSITION = re.compile(r"(\d+):(\d+):(\d+)-\1:\2:\3")


def _locations(sources: dict[str, str]) -> _Locations:
    # 此版本 oxide 的简单引用定位到命令闭括号后的单点。HTML 未提供可靠的
    # 文件编号表，所有源文件在同一行列必须只有一个候选，还需核对译稿文件名与原值。
    found: _Locations = defaultdict(list)
    for name, source in sources.items():
        for n, line in enumerate(source.splitlines(), 1):
            for match in _REFERENCE.finditer(line.partition("%")[0]):
                role = "CITE" if match[1] else "REF"
                found[n, match.end() + 1].append((role, name, match[0]))
    return found


def _fold(text: str) -> str:
    return " ".join(text.split())


def _key(kind: str, text: str, objects: list[_Object]) -> _Key:
    return kind, tuple(map(_fold, PH_RX.split(text))), tuple(objects)


def _html_key(block: HtmlBlock, positions: _Locations) -> _Key | None:
    objects = []
    for token in PH_RX.findall(block.text):
        if token not in block.ph or not token.startswith(
            ("[[MATH_", "[[CITE_", "[[REF_")
        ):
            return None
        obj = BeautifulSoup(block.ph[token], "lxml")
        if not token.startswith("[[MATH_"):
            element = obj.find(["cite", "a"])
            pos = (
                _POSITION.fullmatch(str(element.get("data-sourcepos")))
                if element
                else None
            )
            if not pos:
                return None
            candidates = positions.get((int(pos[2]), int(pos[3])), [])
            if len(candidates) != 1 or not token.startswith(f"[[{candidates[0][0]}_"):
                return None
            objects.append(candidates[0])
            continue
        annotation = obj.select(
            'math[display="inline"] annotation[encoding="application/x-tex"]'
        )
        if len(annotation) != 1 or not annotation[0].text.strip():
            return None
        objects.append(("MATH", "", annotation[0].text.strip()))
    return _key(normalize_kind(block.context), block.text, objects)


_BOLD = re.compile(r"^\s*\\textbf\{([^{}\\\[\]]+)\}")
_ESCAPED = re.compile(r"\\([%&#_$])")


def _prose(text: str) -> str:
    """只解释确定的 TeX 标点与转义字符。"""
    return (
        _ESCAPED.sub(r"\1", text)
        .replace("~", "\u00a0")
        .replace("---", "—")
        .replace("--", "–")
        .replace("``", "“")
        .replace("''", "”")
        .replace("'", "’")
    )


def _tex_key(row: dict[str, Any]) -> _Key | None:
    objects = []
    ph = row.get("ph") or {}
    for token in PH_RX.findall(row["en"]):
        value = ph.get(token)
        if token.startswith(("[[CITE_", "[[REF_")) and isinstance(value, str):
            objects.append(
                (
                    "CITE" if token.startswith("[[CITE_") else "REF",
                    row["src_file"],
                    value,
                )
            )
            continue
        if (
            not token.startswith("[[MATH_")
            or not isinstance(value, str)
            or not re.fullmatch(r"\$[^$]+\$", value)
        ):
            return None
        objects.append(("MATH", "", value[1:-1].strip()))
    return _key(row["kind"], _prose(_BOLD.sub(r"\1", row["en"])), objects)


def _with_label(target: HtmlTarget, label: str, translated: str, remainder: str) -> str:
    # 开头的加粗短语在两份 TeX 中都有明确边界。HTML 也必须是同一独立节点。
    first = target.slots[0]
    if not first or not translated.strip():
        return "ambiguous_boundary"
    node = first[0]
    if (
        node.decomposed
        or not node.parent
        or node.find_parent(["math", "svg", "pre", "code"])
        or "ltx_font_bold" not in (node.parent.get("class") or [])
        or len(node.parent.contents) != 1
        or _fold(node) != _fold(_prose(label))
    ):
        return "ambiguous_boundary"
    rest = replace(target, slots=[first[1:], *target.slots[1:]])
    result = rest.project(target.block.text, remainder)
    if result == "applied":
        node.replace_with(str(node).replace(node.strip(), translated.strip(), 1))
    return result


def _apply(target: HtmlTarget, row: dict[str, Any], sources: dict[str, str]) -> str:
    en, zh = row["en"], row["zh"]
    if not delivered_db(row["status"], zh) or not zh.strip() or zh == en:
        return "undelivered"
    before, after = _BOLD.match(en), _BOLD.match(zh)
    if bool(before) != bool(after):
        return "ambiguous_boundary"
    text = _prose(zh[after.end() :] if after else zh)
    if PH_RX.findall(en) != PH_RX.findall(zh) or re.search(r"[\\{}$]", text):
        return "unsupported_translation"
    ph = row.get("ph") or {}
    original = _fold(PH_RX.sub(lambda m: ph[m[0]], en))
    if not original or sources.get(row["src_file"], "").count(original) != 1:
        return "source_unverified"
    markers = iter(target.block.ph)
    mapped = PH_RX.sub(lambda _m: next(markers), text)
    if before and after:
        return _with_label(target, before[1], _prose(after[1]), mapped)
    return target.project(target.block.text, mapped)


def project_frozen(
    targets: dict[str, HtmlTarget], files: dict[str, Path], chunks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """仅从当前工程核对文件，不按译稿提供的路径打开文件。返回逐块降级原因。"""
    sources = {
        k: v.read_text(encoding="utf-8", errors="replace")
        for k, v in files.items()
        if k.lower().endswith(".tex")
    }
    positions = _locations(sources)
    sources = {k: _fold(v) for k, v in sources.items()}
    rows: dict[_Key, list[dict[str, Any]]] = defaultdict(list)
    for row in chunks:
        if (
            not isinstance(row, dict)
            or not all(
                isinstance(row.get(k), str)
                for k in ("en", "zh", "status", "chunk_id", "src_file", "kind")
            )
            or not isinstance(row.get("ph") or {}, dict)
        ):
            msg = "dual.json 中的块字段不完整"
            raise ValueError(msg)
        key = _tex_key(row)
        if key is not None:
            rows[key].append(row)
    keys = {
        k: _html_key(t.block, positions)
        for k, t in targets.items()
        if t.block.text and t.block.context in TRANSLATE_CTX
    }
    counts = Counter(keys.values())
    units = []
    for k, key in keys.items():
        target = targets[k]
        unit = {"anchor": k, "kind": normalize_kind(target.block.context)}
        if key is None:
            status = "unsupported_object"
        elif not rows.get(key):
            status = "no_match"
        elif counts[key] != 1 or len(rows[key]) != 1:
            status = "ambiguous"
        else:
            row = rows[key][0]
            unit["chunk_id"] = row["chunk_id"]
            status = _apply(target, row, sources)
        units.append({**unit, "status": status})
    return units
