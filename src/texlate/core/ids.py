"""L0 arXiv ID 与 DOI 规范化单源（零网络、零上层包依赖）。

供 ``compile/bib.py``、``arxiv/id.py`` 与 ``server/`` 共同复用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote

_VER_RE: Final = re.compile(r"^(?P<base>.+?)[vV](?P<ver>\d{1,3})$", re.ASCII)
_NEW_ID_RE: Final = re.compile(r"^(\d{4})\.(\d{4,5})$", re.ASCII)
_OLD_ID_RE: Final = re.compile(
    r"^([A-Za-z-]+)(?:\.[A-Za-z][A-Za-z-]*)?/(\d{7})$", re.ASCII
)

#: canon 前缀剥壳表（循环至不动点——``doi.org/`` 后再落 ``10.48550/arXiv.``）。
_PREFIX_RES: Final = (
    re.compile(
        r"^(?:https?://)?(?:[\w.-]+\.)?arxiv\.org/"
        r"(?:abs|pdf|src|e-print|html|format)/+",
        re.IGNORECASE,
    ),
    re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE),
    re.compile(r"^doi:\s*", re.IGNORECASE),
    re.compile(r"^10\.48550/arXiv\.", re.IGNORECASE),
    re.compile(r"^oai\s*:\s*arxiv\.org\s*:\s*", re.IGNORECASE),
    re.compile(r"^arxiv\s*[:.]\s*", re.IGNORECASE),
)
#: ar5iv/alphaXiv 显式 host 白名单分支：须带 http(s) scheme，动词白名单收窄。
_MIRROR_PREFIX_RE: Final = re.compile(
    r"^https?://(?:[\w.-]+\.)?(?:ar5iv|alphaxiv)\.org/(?:abs|pdf|html)/+",
    re.IGNORECASE,
)
_EXT_RE: Final = re.compile(r"\.(?:pdf|ps|eps|dvi|gz|tgz|tar\.gz)$", re.IGNORECASE)
_TAILNOTE_RE: Final = re.compile(r"\s*\[[^\]]{1,20}\]\s*$", re.ASCII)

#: 自由文本 arXiv id 抽取器单源（``findall`` 友好：唯一捕获组 = 裸 id base）。
ARXIV_ID_FIND_RX: Final = re.compile(
    r"\b([A-Za-z-]+(?:\.[A-Za-z][A-Za-z-]*)?/\d{7}|\d{4}\.\d{4,5})"
    r"(?:[vV]\d{1,3})?\b",
    re.ASCII,
)

_DOI_PREFIX_RX: Final = re.compile(
    r"^(?:(?:https?://)?(?:dx\.|www\.)?doi\.org/|doi:\s*)", re.IGNORECASE
)
_DOI_RX: Final = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)


class CanonError(ValueError):
    """canon 拒收——``reason`` ∈ bad_shape|bad_month|bad_era|bad_version|unsafe。"""

    def __init__(self, reason: str, raw: str) -> None:
        """原因码入 ``reason`` 属性（服务端 400 detail 派生源）；raw 留原始输入。"""
        self.reason = reason
        super().__init__(f"{reason}: {raw!r}")


@dataclass(frozen=True, slots=True)
class CanonId:
    """canon 规范形：``base``（新 ``YYMM.NNNNN``/旧 ``archive/YYMMNNN`` 裸形）。"""

    base: str
    version: int | None = None
    scheme: str = "new"  # "new" | "old"

    def __str__(self) -> str:
        """渲染 ``base`` 或 ``{base}v{version}``——幂等回喂 canon 得自身。"""
        return f"{self.base}v{self.version}" if self.version else self.base

    def safe(self) -> str:
        """单层存储拼写（``/``→``--``）——``benchlib.safe_id`` 同形。"""
        return self.base.replace("/", "--")


def _old_era(yymm: str) -> bool:
    """YYMM ∈ 旧形时代窗（9107–9912 ∪ 0000–0703，世纪回绕）。"""
    return yymm >= "9107" or yymm <= "0703"


def _canon_strip(raw: str) -> str:
    """剥离管线（绝不抛）：空白 → ``--``→``/`` → 前缀循环 → ``?#`` 截断 → 尾注/扩展名循环。"""
    s = raw.strip().replace("--", "/")
    prev = None
    while prev != s:
        prev = s
        for rx in _PREFIX_RES:
            s = rx.sub("", s)
        s = _MIRROR_PREFIX_RE.sub("", s)
        s = s.strip()
    s = s.split("?", 1)[0].split("#", 1)[0].strip("/").strip()
    prev = None
    while prev != s:
        prev = s
        s = _TAILNOTE_RE.sub("", s)
        s = _EXT_RE.sub("", s)
    return s


def _peel_ver(s: str, orig: str) -> tuple[str, int | None]:
    """``vN`` 钉版剥离——``v0``/``v00`` 判非法不静默去钉。"""
    m = _VER_RE.match(s)
    if m is None:
        return s, None
    v = int(m.group("ver"))
    if v < 1:
        raise CanonError(reason="bad_version", raw=orig)
    return m.group("base"), v


def _canon_semantic_gate(yymm: str, orig: str, *, old: bool, strict_era: bool) -> None:
    """MM∈[01,12] + strict_era 时代窗闸（新形须旧时代窗外、旧形反之）。"""
    if not 1 <= int(yymm[2:4]) <= 12:  # noqa: PLR2004 -- 月份上下界自明
        raise CanonError(reason="bad_month", raw=orig)
    if strict_era and old != _old_era(yymm):
        raise CanonError(reason="bad_era", raw=orig)


def canon(raw: str, *, strict_era: bool = True) -> CanonId:
    """任意常见 arXiv 形态 → ``CanonId``；不可识别抛 ``CanonError``。"""
    orig = raw
    s = _canon_strip(raw)
    if ".." in s:
        raise CanonError(reason="unsafe", raw=orig)
    if not s:
        raise CanonError(reason="bad_shape", raw=orig)
    s, version = _peel_ver(s, orig)
    m = _OLD_ID_RE.match(s)
    if m:
        _canon_semantic_gate(m.group(2), orig, old=True, strict_era=strict_era)
        base = f"{m.group(1).lower()}/{m.group(2)}"
        return CanonId(base=base, version=version, scheme="old")
    m = _NEW_ID_RE.match(s)
    if m:
        _canon_semantic_gate(m.group(1), orig, old=False, strict_era=strict_era)
        return CanonId(base=s, version=version, scheme="new")
    raise CanonError(reason="bad_shape", raw=orig)


def try_canon(raw: str, *, strict_era: bool = True) -> CanonId | None:
    """``canon`` 不抛变体——不可识别归 ``None``。"""
    try:
        return canon(raw, strict_era=strict_era)
    except CanonError:
        return None


def normalize_arxiv_id(raw: str) -> tuple[str, int | None]:
    """任意 arXiv 形态 → ``(id, ver)``；拒收时返回 ``(剥离剩件, None)`` 不抛。"""
    try:
        c = canon(raw)
    except CanonError:
        return _canon_strip(raw), None
    return c.base, c.version


def valid_id(base: str) -> bool:
    """校验 base 为 canon 规范形 id（新 ``YYMM.NNNNN`` / 旧 ``archive/NNNNNNN``）。"""
    c = try_canon(base)
    return c is not None and c.version is None and c.base == base


def req_base_ver(arxiv_id: str, version: int | None = None) -> tuple[str, int | None]:
    """归一化 + 钉版合并 + 校验 → ``(base, ver)``；非法 id/版本抛 ``ValueError``。"""
    try:
        c = canon(arxiv_id)
    except CanonError as e:
        msg = f"bad arxiv id: {arxiv_id!r} ({e.reason})"
        raise ValueError(msg) from e
    ver = version if version is not None else c.version
    if ver is not None and ver < 1:
        msg = f"bad arxiv id: {arxiv_id!r} (bad_version)"
        raise ValueError(msg)
    return c.base, ver


def norm_doi(raw: object) -> str | None:
    """归一化 DOI（去前缀、解码、截断查询/锚点并转小写）；非法返回 ``None``。"""
    if not isinstance(raw, str):
        return None
    d = _DOI_PREFIX_RX.sub("", raw.strip())
    d = unquote(d).split("?", 1)[0].split("#", 1)[0].strip().rstrip(".,;)]}")
    return d.lower() if _DOI_RX.match(d) else None


__all__ = [
    "ARXIV_ID_FIND_RX",
    "CanonError",
    "CanonId",
    "canon",
    "norm_doi",
    "normalize_arxiv_id",
    "req_base_ver",
    "try_canon",
    "valid_id",
]
