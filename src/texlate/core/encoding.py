r"""arXiv 源码字节按文件分档解码（编码判定以字节证据为准，声明仅作先验）。"""

from __future__ import annotations

import codecs
import logging
import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

from texlate.core.texscan import _MEMO_MAX_INPUT, _MEMO_MAXSIZE, mask_tex
from texlate.core.text import in_ranges, is_cjk_cp, merge_intervals

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- 编码判定
_DECLARED_CODECS: Final = {
    "utf8": "utf-8",
    "utf8x": "utf-8",
    "utf-8": "utf-8",
    "ascii": "ascii",
    "latin1": "latin-1",
    "latin2": "iso8859-2",
    "latin3": "iso8859-3",
    "latin4": "iso8859-4",
    "latin5": "iso8859-9",
    "latin6": "iso8859-10",
    "latin9": "iso8859-15",
    "latin10": "iso8859-16",
    "ansinew": "cp1252",
    "cp1252": "cp1252",
    "applemac": "mac_roman",
    "mac": "mac_roman",
    "maccyrillic": "mac_cyrillic",
    "koi8-r": "koi8-r",
    "koi8-u": "koi8-u",
    "gbk": "gbk",
    "gb18030": "gb18030",
    # Python 未注册 cp54936 别名，且 5 位过不了 cp\d{3,4} 通配。
    "cp54936": "gb18030",
    "big5": "big5",
    "euc-jp": "euc_jp",
    "sjis": "shift_jis",
}
_INPUTENC_RX: Final = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*\[([^]]*)\]\s*\{[^}]*\binputenc\b[^}]*\}"
    r"|\\inputencoding\s*\{([^}]+)\}",
    re.IGNORECASE,
)
_MAGIC_RX: Final = re.compile(
    r"%\s*!TEX\s+encoding\s*=\s*(\S+)|-\*-\s*coding:\s*([^\s;]+)",
    re.IGNORECASE,
)
#: 须容纳 5 位 codepage（如 54936=GB18030）。
_CODEPAGE_RX: Final = re.compile(r"CodePage:\s*(\d{3,5})")
_DECL_PRESCAN_RX: Final = re.compile(rb"inputenc|!tex|coding|codepage", re.IGNORECASE)
_DECL_OPTION_RX: Final = re.compile(r"[a-zA-Z0-9_-]+")


@dataclass(frozen=True)
class EncodingVerdict:
    """单文件编码判定结果。"""

    encoding: str
    basis: str
    declared: str | None = None
    note: str = ""


def _declared_name(blob: bytes) -> str | None:
    r"""提取文件自述编码（末位命中生效：CodePage > 魔数 > inputenc 族）。"""
    if not _DECL_PRESCAN_RX.search(blob):
        return None
    view = blob.decode("latin-1")
    active = mask_tex(view)
    names: list[str] = []
    for match in _INPUTENC_RX.finditer(active):
        raw = match[1] if match[1] is not None else match[2]
        found = [o.lower() for o in _DECL_OPTION_RX.findall(raw)]
        names.extend(
            o for o in found if o in _DECLARED_CODECS or re.fullmatch(r"cp\d{3,4}", o)
        )
    for regex in (_MAGIC_RX, _CODEPAGE_RX):
        match = regex.search(view)
        if match:
            value = next(g for g in match.groups() if g)
            names.append(f"cp{value}" if regex is _CODEPAGE_RX else value.lower())
    return names[-1] if names else None


def _declared_codec(name: str) -> str | None:
    """将声明名解析为 python codec；不识别返回 ``None``。"""
    if name in _DECLARED_CODECS:
        return _DECLARED_CODECS[name]
    if re.fullmatch(r"cp\d{3,4}", name):
        try:
            codecs.lookup(name)
        except LookupError:
            return None
        return name
    return None


_CLASS_RANGES: Final = (
    ("latin_ext", ((0xA0, 0x24F), (0x1E00, 0x1EFF))),
    ("cyrillic", ((0x400, 0x52F), (0x2DE0, 0x2DFF))),
    ("greek", ((0x370, 0x3FF), (0x1F00, 0x1FFF))),
    ("boxdraw", ((0x2500, 0x259F),)),
    ("cjk", ((0x3000, 0x33FF),)),
)


def _class_lookup_table() -> tuple[tuple[int, int, str], ...]:
    """构建排序不相交的 ``(lo, hi, name)`` 区间表（重叠归先项）。"""
    out: list[tuple[int, int, str]] = []
    for name, ranges in _CLASS_RANGES:
        for lo, hi in ranges:
            parts = [(lo, hi)]
            for plo, phi, _prev in out:
                nxt: list[tuple[int, int]] = []
                for a, b in parts:
                    if a < plo:
                        nxt.append((a, min(b, plo - 1)))
                    if b > phi:
                        nxt.append((max(a, phi + 1), b))
                parts = nxt
                if not parts:
                    break
            out.extend((a, b, name) for a, b in parts)
    return tuple(sorted(out))


_CLASS_MERGED: Final = _class_lookup_table()
_CLASS_LOS: Final = tuple(lo for lo, _, _ in _CLASS_MERGED)


def _char_class(ch: str) -> str:
    """字符粗分类。"""
    cp = ord(ch)
    i = bisect_right(_CLASS_LOS, cp) - 1
    if i >= 0 and cp <= _CLASS_MERGED[i][1]:
        return _CLASS_MERGED[i][2]
    return "cjk" if is_cjk_cp(cp) else "other"


_TYPO_PUNCT: Final = frozenset("“”‘’‚„‹›«»–—…†‡•′″")
_RUN_CHAR_SCORE: Final = 4.0
_RUN_CHAR_CAP: Final = 20
_SINGLE_LATIN_SCORE: Final = 1.0
_SINGLE_NONLATIN_SCORE: Final = 0.5
_TYPO_SCORE: Final = 2.0
_MATH_SCORE: Final = 1.5
_C1_PENALTY: Final = -15.0
_REPLACEMENT_PENALTY: Final = -25.0
_BOXDRAW_PENALTY: Final = -4.0
_RARE_CYRILLIC_PENALTY: Final = -3.0
_ADJACENT_ASCII_PENALTY: Final = -6.0
_MOJIBAKE_PENALTY: Final = -8.0
_MIDWORD_UPPER_ACC_PENALTY: Final = -6.0
_NONLATIN_MASS_MIN: Final = 12
_NONLATIN_MASS_SCORE: Final = 3.0
_C1_LO: Final = 0x80
_C1_HI: Final = 0x9F
_MATH_PUNCT: Final = frozenset("≤≥≠±×÷·∂∇∫∮∑∏√∞∈∉⊂⊃∪∩∧∨¬≈≡∝←→↑↓↔")
_MOJIBAKE_RX: Final = re.compile(r"[ÃÂ][\u0080-\u00bf]|â€.")
_UTF8_SEQ_RX: Final = re.compile(rb"[\xc2-\xf4][\x80-\xbf]")
#: 排除 ``×``（0xD7），避免误罚合法数学表达式。
_TIMES_SIGN_CP: Final = 0xD7
_UPPER_ACCENTED: Final = frozenset(
    chr(cp) for cp in range(0xC0, 0xDF) if cp != _TIMES_SIGN_CP
)

_COMMON_CYRILLIC: Final = frozenset(
    "абвгдежзийклмнопрстуфхцчшщъыьэюяАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯёЁіІїЇєЄґҐ"
)


def _score_text(text: str) -> float:  # noqa: C901, PLR0912 -- 逐字计分，分支即规则清单
    r"""解码结果的自然文本评分（脚本连排加分、控制符/乱码标记扣分）。"""
    score = 0.0
    run_class = ""
    run_len = 0
    prev = ""
    mass = {"latin_ext": 0, "cyrillic": 0, "greek": 0, "cjk": 0, "boxdraw": 0}

    def flush() -> None:
        nonlocal score
        if run_len > 1:
            score += _RUN_CHAR_SCORE * min(run_len, _RUN_CHAR_CAP)
        elif run_len:
            # 孤立非拉丁单字只给半分，防 cp866 误解抢赢 cp1252 标点。
            score += (
                _SINGLE_LATIN_SCORE
                if run_class == "latin_ext"
                else _SINGLE_NONLATIN_SCORE
            )

    for ch in text:
        cls = _char_class(ch)
        if cls == "other":
            flush()
            run_len = 0
            if ch in _TYPO_PUNCT:
                score += _TYPO_SCORE
            elif ch in _MATH_PUNCT:
                score += _MATH_SCORE
            if _C1_LO <= ord(ch) <= _C1_HI:
                score += _C1_PENALTY
            elif ch == "\ufffd":
                score += _REPLACEMENT_PENALTY
            prev = ch
            continue
        mass[cls] += 1
        if cls == run_class:
            run_len += 1
        else:
            flush()
            run_class = cls
            run_len = 1
        if cls == "boxdraw":
            score += _BOXDRAW_PENALTY
        if cls == "cyrillic" and ch not in _COMMON_CYRILLIC:
            score += _RARE_CYRILLIC_PENALTY
        if cls in ("cjk", "cyrillic", "greek") and prev.isascii() and prev.isalnum():
            score += _ADJACENT_ASCII_PENALTY
        if ch in _UPPER_ACCENTED and prev.islower():
            score += _MIDWORD_UPPER_ACC_PENALTY
        prev = ch
    flush()
    score += _MOJIBAKE_PENALTY * len(_MOJIBAKE_RX.findall(text))
    dominant = max(mass["cyrillic"], mass["cjk"], mass["greek"])
    if dominant >= _NONLATIN_MASS_MIN:
        score += _NONLATIN_MASS_SCORE * dominant
    return score


_HIGH_BYTE: Final = 0x80
_UTF16_HEAD: Final = 4096
_UTF16_MIN_LEN: Final = 16
_UTF16_NUL_DIV: Final = 4
_GATE_MIN_HIGH: Final = 8
_GATE_MIN_ADJACENT: Final = 0.6
_UTF8_BAD_DIV: Final = 8
_CJK_MIN_SCORE: Final = 3.0
_CJK_RUN_MIN: Final = 4
_UTF8_SEQ_MAX: Final = 4
_CYR_MASS_MIN: Final = 8
_CYR_RARE_DIV: Final = 20
_DECLARED_SLACK: Final = 4.0
_MIXED_STRUCT_BONUS: Final = 20.0

_SINGLE_BYTE_CODECS: Final = (
    "cp1252",
    "mac_roman",
    "cp1251",
    "latin-1",
    "cp866",
    "koi8-r",
)
#: 不含 euc_kr：GBK 字节对落在 euc_kr A1-FE 区会产假谚文反杀真 gb18030。
_CJK_CODECS: Final = ("gb18030", "big5", "shift_jis", "euc_jp")
#: 含 cp 别名（codecs.lookup 会原样返回）；cp54936 已在 _DECLARED_CODECS 归一。
_CJK_DECLARED: Final = frozenset(
    (*_CJK_CODECS, "gbk", "cp936", "cp950", "cp932", "cp949")
)
#: 假名/谚文专属面用于区分 SJIS/JP 与 gb18030。
_KANA_HANGUL_RANGES: Final = ((0x3040, 0x30FF), (0x1100, 0x11FF), (0xAC00, 0xD7AF))
_KANA_MERGED: Final = tuple(merge_intervals(_KANA_HANGUL_RANGES, gap=1))
_KANA_LOS: Final = tuple(lo for lo, _ in _KANA_MERGED)
_CJK_CHAR_SCORE: Final = 1.0
_KANA_HANGUL_BONUS: Final = 4.0
_CJK_FFFD_PENALTY: Final = -20.0


def _cjk_decode_score(text: str) -> float:
    """双字节解码质量分（表意字 +1，假名/谚文 +4，FFFD -20）。"""
    score = 0.0
    for ch in text:
        cp = ord(ch)
        if _char_class(ch) == "cjk":
            score += _CJK_CHAR_SCORE
        if in_ranges(cp, _KANA_LOS, _KANA_MERGED):
            score += _KANA_HANGUL_BONUS
        elif ch == "\ufffd":
            score += _CJK_FFFD_PENALTY
    return score


def _decode_high_run(run: bytes) -> tuple[str, str]:  # noqa: C901 -- 局部仲裁平铺
    """高字节连续段局部解码（先试成段 CJK，再退 UTF-8 前缀步进与单字节评分）。"""
    if len(run) >= _CJK_RUN_MIN:
        best_enc, best_text, best_score = "", "", 0.0
        for enc in _CJK_CODECS:
            try:
                text = run.decode(enc)
            except UnicodeDecodeError:
                # 尾字节可能被 UTF-8 分段裁断，带 FFFD 罚分进仲裁。
                text = run.decode(enc, errors="replace")
            score = _cjk_decode_score(text)
            if score > best_score:
                best_enc, best_text, best_score = enc, text, score
        if best_score >= _CJK_MIN_SCORE:
            return best_text, best_enc
    out: list[str] = []
    i = 0
    while i < len(run):
        for width in range(min(_UTF8_SEQ_MAX, len(run) - i), 1, -1):
            try:
                piece = run[i : i + width].decode("utf-8")
            except UnicodeDecodeError:
                continue
            out.append(piece)
            i += width
            break
        else:
            byte = run[i : i + 1]
            best = ""
            best_score = float("-inf")
            for enc in _SINGLE_BYTE_CODECS:
                try:
                    piece = byte.decode(enc)
                except UnicodeDecodeError:
                    continue
                score = _score_text(piece)
                if score > best_score:
                    best, best_score = piece, score
            out.append(best or byte.decode("latin-1"))
            i += 1
    return "".join(out), "mixed"


def _decode_mixed(blob: bytes) -> tuple[str, dict[int, str]]:
    """UTF-8 分段 + 高字节 run 局部解码，返回 ``(文本，{offset: codec})``。"""
    if len(blob) > _MEMO_MAX_INPUT:
        return _decode_mixed_impl(blob)
    return _decode_mixed_memo(blob)


def _decode_mixed_impl(blob: bytes) -> tuple[str, dict[int, str]]:
    parts: list[str] = []
    regions: dict[int, str] = {}
    pos = 0
    n = len(blob)
    while pos < n:
        try:
            parts.append(blob[pos:].decode("utf-8"))
            break
        except UnicodeDecodeError as err:
            start = pos + err.start
            parts.append(blob[pos:start].decode("utf-8"))
            end = start
            while end < n and blob[end] >= _HIGH_BYTE:
                end += 1
            text, how = _decode_high_run(blob[start:end])
            parts.append(text)
            regions[start] = how
            pos = end
    return "".join(parts), regions


_decode_mixed_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_decode_mixed_impl)


def sniff_tex_encoding(blob: bytes) -> EncodingVerdict:
    """分档判定字节编码（BOM → utf16 → strict UTF-8 → CJK → 声明/评分仲裁）。"""
    if len(blob) > _MEMO_MAX_INPUT:
        return _sniff_tex_encoding(blob)
    return _sniff_tex_encoding_memo(blob)


def _sniff_tex_encoding(blob: bytes) -> EncodingVerdict:
    verdict = _sniff_bom(blob)
    if verdict is not None:
        return verdict
    declared_raw = _declared_name(blob)
    declared = _declared_codec(declared_raw) if declared_raw else None
    verdict = (
        _sniff_utf16_nul(blob, declared_raw)
        or _sniff_strict_utf8(blob, declared_raw, declared)
        or _sniff_cjk_family(blob, declared_raw, declared)
    )
    if verdict is not None:
        return verdict
    return _sniff_arbitrate(blob, declared_raw, declared)


def _sniff_bom(blob: bytes) -> EncodingVerdict | None:
    if blob.startswith(b"\xef\xbb\xbf"):
        return EncodingVerdict("utf-8-sig", "bom")
    if blob.startswith((b"\xff\xfe", b"\xfe\xff")):
        return EncodingVerdict("utf-16", "bom")
    return None


def _sniff_utf16_nul(blob: bytes, declared_raw: str | None) -> EncodingVerdict | None:
    # 无 BOM 的 utf-16 可通过 strict UTF-8，须先按 NUL 密度拦截。
    head = blob[:_UTF16_HEAD]
    if head.count(b"\x00") <= len(head) // _UTF16_NUL_DIV or len(head) < _UTF16_MIN_LEN:
        return None
    for enc in ("utf-16-le", "utf-16-be"):
        try:
            blob.decode(enc)
        except UnicodeDecodeError:
            continue
        return EncodingVerdict(enc, "detector", declared_raw, "nul-dense")
    # 两端 strict 皆败时按 NUL 奇偶位选端，免得回落 utf-8 变 NUL 夹心。
    odd_nul = head[1::2].count(0)
    enc = "utf-16-le" if odd_nul * 2 >= head.count(b"\x00") else "utf-16-be"
    return EncodingVerdict(enc, "detector", declared_raw, "nul-dense,bad-tail")


def _sniff_strict_utf8(
    blob: bytes, declared_raw: str | None, declared: str | None
) -> EncodingVerdict | None:
    try:
        blob.decode("utf-8")
    except UnicodeDecodeError as err:
        # 仅当已解码前缀含多字节序列时视作截断 UTF-8，避免误吃 latin-1 尾字节。
        if err.reason == "unexpected end of data" and any(
            b >= _HIGH_BYTE for b in blob[: err.start]
        ):
            return EncodingVerdict(
                "utf-8", "strict-utf8", declared_raw, "truncated utf-8 tail"
            )
        return None
    note = (
        ""
        if declared in (None, "utf-8")
        else f"declared {declared_raw} ignored: bytes are strict utf-8"
    )
    return EncodingVerdict("utf-8", "strict-utf8", declared_raw, note)


def _sniff_cjk_family(
    blob: bytes, declared_raw: str | None, declared: str | None
) -> EncodingVerdict | None:
    runs = [m.end() - m.start() for m in re.finditer(rb"[\x80-\xff]+", blob)]
    n_high = sum(runs)
    adjacent = n_high - len(runs)
    if n_high >= _GATE_MIN_HIGH and adjacent / n_high >= _GATE_MIN_ADJACENT:
        utf8_bad = blob.decode("utf-8", errors="replace").count("\ufffd")
        if utf8_bad * _UTF8_BAD_DIV > n_high:
            best_enc, best_score = "", 0.0
            for enc in _CJK_CODECS:
                try:
                    text = blob.decode(enc)
                except UnicodeDecodeError:
                    text = blob.decode(enc, errors="replace")
                score = _cjk_decode_score(text)
                if score > best_score:
                    best_enc, best_score = enc, score
            if best_score >= _CJK_MIN_SCORE:
                # 纯 cp1251 俄文同样高字节全相邻；除非作者声明 CJK，否则用常见西里尔否决。
                veto = False
                if declared not in _CJK_DECLARED:
                    cyr = blob.decode("cp1251", errors="replace")
                    cyr_chars = [c for c in cyr if _char_class(c) == "cyrillic"]
                    rare = sum(1 for c in cyr_chars if c not in _COMMON_CYRILLIC)
                    veto = len(cyr_chars) >= _CYR_MASS_MIN and rare <= max(
                        1, len(cyr_chars) // _CYR_RARE_DIV
                    )
                if not veto:
                    return EncodingVerdict(
                        best_enc,
                        "detector",
                        declared_raw,
                        f"paired-bytes={adjacent / n_high:.2f}",
                    )
    return None


def _sniff_arbitrate(  # noqa: C901 -- 评分与声明采纳链即规格序
    blob: bytes, declared_raw: str | None, declared: str | None
) -> EncodingVerdict:
    candidates: list[tuple[str, str, float]] = []
    regions: dict[int, str] = {}
    if _UTF8_SEQ_RX.search(blob):
        mixed_text, regions = _decode_mixed(blob)
        candidates.append(
            ("utf-8-mixed", "mixed", _score_text(mixed_text) + _MIXED_STRUCT_BONUS)
        )
    for enc in (*_SINGLE_BYTE_CODECS, *_CJK_CODECS):
        try:
            text = blob.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        candidates.append((enc, "detector", _score_text(text)))
    declared_text_score: float | None = None
    if declared:
        declared_text_score = next(
            (s for e, _basis, s in candidates if e == declared), None
        )
        if declared_text_score is None:
            try:
                declared_text_score = _score_text(blob.decode(declared))
            except (UnicodeDecodeError, LookupError):
                declared_text_score = None
    if declared is not None and declared_text_score is not None:
        best = max(candidates, key=lambda c: c[2], default=None)
        if declared_text_score >= 0.0 and (
            best is None or declared_text_score >= best[2] - _DECLARED_SLACK
        ):
            note = ""
            if best is not None and best[0] != declared:
                note = f"declared {declared_raw} accepted over {best[0]}"
            return EncodingVerdict(declared, "declared", declared_raw, note)
    if candidates:
        enc, basis, _ = max(candidates, key=lambda c: c[2])
        note = ""
        if declared:
            note = f"declared {declared_raw} mismatch" if enc != declared else ""
        if basis == "mixed":
            kinds = sorted(set(regions.values()))
            note = (note + " " if note else "") + f"regions:{','.join(kinds)}"
        return EncodingVerdict(enc, basis, declared_raw, note)
    return EncodingVerdict("latin-1", "fallback", declared_raw)


_sniff_tex_encoding_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_sniff_tex_encoding)


def _eol_norm(text: str) -> str:
    r"""将 ``\r\n``/``\r`` 归一化为 ``\n``（防止 CR-only 注释吞到 EOF）。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


#: cp1252 0x80–0x9F 映射（空洞字节落空后剥除）。
_CP1252_C1: Final = {
    0x80: "€",
    0x82: "‚",
    0x83: "ƒ",
    0x84: "„",
    0x85: "…",
    0x86: "†",
    0x87: "‡",
    0x88: "ˆ",
    0x89: "‰",
    0x8A: "Š",
    0x8B: "‹",
    0x8C: "Œ",
    0x8E: "Ž",
    0x91: "‘",
    0x92: "’",
    0x93: "“",
    0x94: "”",
    0x95: "•",
    0x96: "–",
    0x97: "—",
    0x98: "˜",
    0x99: "™",
    0x9A: "š",
    0x9B: "›",
    0x9C: "œ",
    0x9E: "ž",
    0x9F: "Ÿ",
}
_C1_RX: Final = re.compile(r"[\u0080-\u009f]")
_HIGH_RUN_RX: Final = re.compile(r"[\u0080-\u00ff]+")


def _scrub_c1_mojibake(text: str) -> str:
    r"""还原含 C1 控制码的高字节 run（优先 UTF-8 回解，失败退回 cp1252 映射）。"""
    if not _C1_RX.search(text):
        return text
    out: list[str] = []
    pos = 0
    scrubbed = 0
    for match in _HIGH_RUN_RX.finditer(text):
        run = match[0]
        if not _C1_RX.search(run):
            continue
        out.append(text[pos : match.start()])
        pos = match.end()
        try:
            fixed = run.encode("latin-1").decode("utf-8")
        except UnicodeDecodeError:
            fixed = ""
        if fixed and not _C1_RX.search(fixed) and "\ufffd" not in fixed:
            out.append(fixed)
        else:
            out.append(
                "".join(
                    ch if ord(ch) > _C1_HI else _CP1252_C1.get(ord(ch), "")
                    for ch in run
                )
            )
        scrubbed += 1
    out.append(text[pos:])
    log.debug("c1-mojibake scrub: %d run(s)", scrubbed)
    return "".join(out)


def decode_tex_with(blob: bytes) -> tuple[str, EncodingVerdict]:
    """解码源码并返回判定归因（永不抛，失败回退 latin-1）。"""
    if len(blob) > _MEMO_MAX_INPUT:
        return _decode_tex_with(blob)
    return _decode_tex_with_memo(blob)


def _decode_tex_with(blob: bytes) -> tuple[str, EncodingVerdict]:
    verdict = sniff_tex_encoding(blob)
    if verdict.encoding == "utf-8-mixed":
        text = _decode_mixed(blob)[0]
    else:
        try:
            text = blob.decode(verdict.encoding)
        except UnicodeDecodeError:
            # 零星坏点用 replace 保住其余字符，避免整篇回退 latin-1。
            text = blob.decode(verdict.encoding, errors="replace")
        except LookupError:
            verdict = EncodingVerdict(
                "latin-1", "fallback", verdict.declared, "decode failed"
            )
            text = blob.decode("latin-1")
    return _scrub_c1_mojibake(_eol_norm(text)), verdict


_decode_tex_with_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_decode_tex_with)


def decode_tex(blob: bytes) -> str:
    """解码 arXiv 源码字节。"""
    return decode_tex_with(blob)[0]
