"""四层术语表（用户 > 论文级 > category > 默认）与文档级前缀稳定过滤。"""

from __future__ import annotations

import csv
import logging
import re
import string
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from texlate.core.fs import (
    data_root,
    safe_is_file,
    safe_resolve,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

log = logging.getLogger(__name__)

DEFAULT_TERMS_DIR = Path(__file__).resolve().parent
LOCAL_GLOSSARY_NAME = "glossary.local.yaml"


def user_glossary_path() -> Path:
    """按当前 ``data_root()`` 现算用户级术语表路径，避免冻结运行期 env。"""
    return data_root() / "glossary.yaml"


USER_GLOSSARY_PATH: Path | None = None


def _default_user_path() -> Path:
    """``Glossary.load`` 缺省 user 层路径：显式覆盖优先，否则按 env 现算。"""
    override = getattr(sys.modules[__name__], "USER_GLOSSARY_PATH", None)
    return override if override is not None else user_glossary_path()


_ASCII_WORD = frozenset(string.ascii_letters + string.digits + "_")
_SEAM = frozenset("~ \t\n\r\f\v")
_TERM_SPLIT_RX = re.compile(r"[~\s]+")


def _afold(s: str) -> str:
    """仅折叠 ASCII 大小写，等价于 ``re.IGNORECASE | re.ASCII``。"""
    return "".join(c.upper() if "a" <= c <= "z" else c for c in s)


def _seam_match(words: list[str], fc: str, i: int) -> int:
    r"""从 ``fc[i]`` 起贪心扫词与 ``[~\s]+`` 缝；命中返回尾位，否则 -1。"""
    j = i + len(words[0])
    for w in words[1:]:
        k = j
        while k < len(fc) and fc[k] in _SEAM:
            k += 1
        if k == j or not fc.startswith(w, k):
            return -1
        j = k + len(w)
    return j


def _zero_width_hit(fc: str) -> bool:
    r"""空/纯缝 en 的 ``(?<!\w)(?!\w)`` 零宽断言——逐位扫描。"""
    for i in range(len(fc) + 1):
        pre_ok = i == 0 or fc[i - 1] not in _ASCII_WORD
        post_ok = i == len(fc) or fc[i] not in _ASCII_WORD
        if pre_ok and post_ok:
            return True
    return False


def _term_hit(en: str, fc: str) -> bool:
    """在已折叠 ``fc`` 上做词边界命中判定（空/纯缝术语退化为零宽扫描）。"""
    words = [_afold(w) for w in _TERM_SPLIT_RX.split(en.strip()) if w]
    if not words:
        return _zero_width_hit(fc)
    first, start = words[0], 0
    while True:
        i = fc.find(first, start)
        if i < 0:
            return False
        j = _seam_match(words, fc, i)
        pre_ok = i == 0 or fc[i - 1] not in _ASCII_WORD
        post_ok = j >= 0 and (j == len(fc) or fc[j] not in _ASCII_WORD)
        if j >= 0 and pre_ok and post_ok:
            return True
        start = i + 1


@dataclass
class TermEntry:
    """一条术语：en→zh + 来源层（provenance 供 term_dict.json 落盘追溯）。"""

    en: str
    zh: str
    source: str  # "user" | "local" | "category:<cat>" | "default"


@dataclass
class Glossary:
    """合并后的术语表。`terms` 保插入序；渲染时稳定排序见 `doc_filter`。"""

    terms: dict[str, TermEntry] = field(default_factory=dict)

    @classmethod
    def load(
        cls,
        *,
        user_path: Path | None = None,
        local_path: Path | None = None,
        categories: Iterable[str] = (),
        terms_dir: Path = DEFAULT_TERMS_DIR,
        include_default: bool = True,
    ) -> Glossary:
        """按优先级（user > local > category > default）装载四层，先写者胜。"""
        g = cls()
        u = user_path if user_path is not None else _default_user_path()
        if safe_is_file(u):
            g._merge(load_table(u), "user")
        if local_path is not None and safe_is_file(local_path):
            g._merge(load_table(local_path), "local")
        # 拒绝越出 terms_dir 的路径或 symlink
        index = load_index(terms_dir / "index.yaml")
        tdir = safe_resolve(terms_dir)
        for cat in categories:
            for fname in index.get(cat, []):
                cand = safe_resolve(terms_dir / fname)
                if (
                    tdir is None
                    or cand is None
                    or not cand.is_relative_to(tdir)
                    or not safe_is_file(cand)
                ):
                    continue
                g._merge(load_table(cand), f"category:{cat}")
        if include_default:
            default = terms_dir / "default.csv"
            if safe_is_file(default):
                g._merge(load_table(default), "default")
        return g

    def _merge(self, table: Mapping[str, str], source: str) -> None:
        for en, zh in table.items():
            self.terms.setdefault(en, TermEntry(en, zh, source))

    def doc_filter(self, texts: Iterable[str]) -> dict[str, str]:
        """筛出文本实际出现的术语并按忽略大小写字典序返回，保证前缀字节稳定。"""
        corpus = _afold("\n".join(texts))
        real: list[TermEntry] = [
            entry for en, entry in self.terms.items() if _term_hit(en, corpus)
        ]
        real.sort(key=lambda e: e.en.lower())
        return {e.en: e.zh for e in real}

    def as_dict(self) -> dict[str, str]:
        """`{en: zh}` 平铺（term_dict.json 落盘用）。"""
        return {e.en: e.zh for e in self.terms.values()}


def load_table(path: Path) -> dict[str, str]:
    """按扩展名分发 CSV/YAML 加载。"""
    if path.suffix == ".csv":
        return load_csv(path)
    if path.suffix in (".yaml", ".yml"):
        return load_yaml(path)
    msg = f"unsupported glossary format: {path} (expect .csv/.yaml)"
    raise ValueError(msg)


def _csv_data_lines(f: Iterable[str]) -> Iterator[str]:
    """剥除原始行上的 ``#`` 注释行（跟踪引号跨行，保留引号内 ``"#tag"`` 数据）。"""
    in_quotes = False
    for line in f:
        if not in_quotes and line.lstrip().startswith("#"):
            continue
        yield line
        i = 0
        while i < len(line):
            if line[i] == '"':
                if in_quotes and line.startswith('"', i + 1):
                    i += 1  # "" 转义对，不改变引号态
                else:
                    in_quotes = not in_quotes
            i += 1


def load_csv(path: Path) -> dict[str, str]:
    """两列无表头 `en,zh`（LaTeXTrans 语料兼容）。空行/# 注释行跳过。"""
    out: dict[str, str] = {}
    # _csv 默认 128KiB 会拒载大字段，临时抬至平台上限并在 finally 还原
    old_limit = csv.field_size_limit()
    new_limit = sys.maxsize
    while True:
        try:
            csv.field_size_limit(new_limit)
        except OverflowError:  # win32 C long 上限
            new_limit //= 10
        else:
            break
    try:
        # utf-8-sig 剥除 Excel BOM，防首行键名黏上 U+FEFF
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.reader(_csv_data_lines(f)):
                if not row:
                    continue
                en = row[0].strip()
                zh = row[1].strip() if len(row) > 1 else ""
                if en:
                    out[en] = zh or en  # 单列行视为"保原语"条目
    finally:
        csv.field_size_limit(old_limit)
    return out


def load_yaml(path: Path) -> dict[str, str]:
    """YAML 术语表：`en: zh` 平表 或 ieeA 结构体 `en: {target, context, ...}`。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return flatten_terms(data, name=str(path))


def load_index(path: Path) -> dict[str, list[str]]:
    """读取 ``index.yaml``（cat → 逗号串或单层 list；不复用拒绝 list 的 ``flatten_terms``）。"""
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        msg = f"{path}: index must be a mapping, got {type(data).__name__}"
        raise TypeError(msg)
    out: dict[str, list[str]] = {}
    for cat, files in data.items():
        if isinstance(files, str):
            out[str(cat)] = [f.strip() for f in files.split(",") if f.strip()]
        elif isinstance(files, list):
            out[str(cat)] = [str(f).strip() for f in files if str(f).strip()]
        else:
            msg = (
                f"{path}: index entry {cat!r} must be a string or list, "
                f"got {type(files).__name__}"
            )
            raise TypeError(msg)
    return out


def flatten_terms(data: object, *, name: str) -> dict[str, str]:
    """将术语结构归一为 ``{en: zh}``；YAML 空值按保原语处理，避免注入 ``"None"``。"""
    if data is None:
        return {}
    if not isinstance(data, dict):
        msg = f"{name}: glossary must be a mapping, got {type(data).__name__}"
        raise TypeError(msg)
    if "terms" in data and isinstance(data["terms"], dict):
        data = data["terms"]
    out: dict[str, str] = {}
    for k, v in data.items():
        en = str(k).strip()
        if not en:
            continue
        if isinstance(v, dict):
            t = v.get("target")
            zh = en if t is None else (str(t).strip() or en)
        elif isinstance(v, list):
            msg = f"{name}: term {en!r} has list value, expected string or mapping"
            raise TypeError(msg)
        elif v is None:
            zh = en
        else:
            zh = str(v).strip() or en
        out[en] = zh
    return out
