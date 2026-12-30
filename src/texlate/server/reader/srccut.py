"""将选区 ``seqs`` 映射为原始 ``.tex`` 切片（``base/`` → ``src.tar``+校验头 → ``dual.json`` 近似）。

``byte_start``/``byte_end`` 为 ``decode_tex`` 后的字符偏移，非原始字节偏移。
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

from texlate.core.archive import BlobArchive, norm_archive_rel
from texlate.core.encoding import decode_tex
from texlate.core.models import PH_RX
from texlate.core.texscan import is_escaped_bs, mask_tex
from texlate.llm.protocol.batch import sentence_ends
from texlate.server.http.errors import ApiError

if TYPE_CHECKING:
    from pathlib import Path

    from texlate.server.schemas.common import ErrorCode

SEQS_MAX = 300
ANCHOR_MAX = 400
OUT_CAP = 256 << 10
_TAR_HEAD_MIN = 8
_ANCHOR_MIN_CONF = 0.6
_ANCHOR_MIN_LEN = 4
_UNMASK_ROUNDS = 100
_EDGE_MAX = 512
_EDGE_BLANK = re.compile(r"(?:\n[ \t]*){2,}")
_ENV_RX = re.compile(r"\\(begin|end)\s*\{\s*([^}\s]+)\s*\}")
_ENV_TAIL_MAX = 64 << 10


class SrcCutError(ApiError):
    """源码切片 HTTP 语义错误（直接继承公共 ``ApiError``）。"""

    def __init__(self, status: int, detail: str, code: ErrorCode) -> None:
        """记录 HTTP 状态码、错误详情与强类型错误码。"""
        super().__init__(status, detail, code)


@dataclass(frozen=True, slots=True)
class LatexRequest:
    """``POST /latex`` 请求参数对象（由路由层 Pydantic DTO 构造）。"""

    seqs: tuple[int, ...]
    head: str
    tail: str
    mode: str  # "sent"|"whole"
    gaps: bool


_norm_rel = norm_archive_rel
_BlobSrc = BlobArchive


def _norm_cmp(s: str) -> str:
    """校验头用粗归一：全空白折叠成单空格 + strip。"""
    return re.sub(r"\s+", " ", s).strip()


def _head_ok(frag: str, src_text: str) -> bool:
    """验证 ``src_text`` 首个达标字面量段是否为 tar 切片归一化前缀。"""
    hay = _norm_cmp(frag)
    for piece in PH_RX.split(src_text):
        needle = _norm_cmp(piece)
        if len(needle) >= _TAR_HEAD_MIN:
            return hay.startswith(needle)
    return False


def _unmask(text: str, ph: dict[str, str]) -> str:
    """``[[TYPE_n]]`` → ph 体递归展开 ≤``_UNMASK_ROUNDS`` 轮，并展开 ``[[SL]]``/``[[PL]]``。"""
    for _ in range(_UNMASK_ROUNDS):
        new = PH_RX.sub(lambda m: ph.get(m.group(0), m.group(0)), text)
        if new == text:
            break
        text = new
    return text.replace("[[PL]]", "\n\n").replace("[[SL]]", "\n")


def _dual_map(dual_path: Path | None) -> dict[int, dict[str, Any]]:
    """``dual.json`` → ``{seq: chunk 行}``；缺席/坏 JSON/非表 → ``{}``。"""
    if dual_path is None:
        return {}
    try:
        data: Any = json.loads(dual_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    chunks = data.get("chunks") if isinstance(data, dict) else None
    out: dict[int, dict[str, Any]] = {}
    if isinstance(chunks, list):
        for c in chunks:
            if isinstance(c, dict) and isinstance(c.get("seq"), int):
                out[int(c["seq"])] = c
    return out


#: 渲染文本→LaTeX 字符归一（智能引号/撇号/破折号/连字符/NBSP/连字）
_ANCHOR_MAP = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        "‐": "-",
        "‑": "-",
        "‒": "-",
        "−": "-",
        "\u00a0": " ",
        "ﬁ": "fi",
        "ﬂ": "fl",
        "ﬀ": "ff",
        "ﬃ": "ffi",
        "ﬄ": "ffl",
        "ﬅ": "st",
        "ﬆ": "st",
    }
)


def _fold_char(ch: str) -> str:
    """先做 NFKD 兼容分解，再经 ``_ANCHOR_MAP`` 折叠引号/破折号/NBSP/连字。"""
    return unicodedata.normalize("NFKD", ch).translate(_ANCHOR_MAP)


def _norm_anchor(s: str) -> str:
    """Anchor 归一：NFKD + 引号/破折号/NBSP/连字归一 + 空白折叠 + strip。"""
    folded = "".join(_fold_char(c) for c in s)
    return re.sub(r"\s+", " ", folded).strip()


def _norm_mapped(s: str) -> tuple[str, list[int]]:
    """返回归一化字符串及字符到原文偏移的映射表（末位为 ``len(s)``）。"""
    out: list[str] = []
    pos: list[int] = []
    prev_ws = False
    for i, raw_c in enumerate(s):
        for c in _fold_char(raw_c):
            if c.isspace():
                if prev_ws:
                    continue
                prev_ws = True
                out.append(" ")
                pos.append(i)
                continue
            prev_ws = False
            out.append(c)
            pos.append(i)
    if out and out[0] == " ":
        out.pop(0)
        pos.pop(0)
    pos.append(len(s))
    return "".join(out), pos


def _anchor_span(piece: str, anchor: str) -> tuple[int, int] | None:
    """用 difflib 定位 anchor 的原文区间；置信不足时返回 ``None`` 以退回 whole 档。"""
    na = _norm_anchor(anchor)
    if len(na) < _ANCHOR_MIN_LEN:
        return None
    np_, pos = _norm_mapped(piece)
    if not np_:
        return None
    sm = difflib.SequenceMatcher(None, np_, na, autojunk=False)
    best = max(sm.get_matching_blocks(), key=lambda b: b.size)
    if best.size < _ANCHOR_MIN_CONF * len(na):
        return None
    lo_n = max(0, min(best.a - best.b, len(np_)))
    hi_n = max(0, min(best.a - best.b + len(na), len(np_)))
    return pos[lo_n], pos[hi_n]


def _snap_lo(piece: str, cut: int) -> int:
    """``cut`` 所在句的句首：``sentence_ends`` 界 ≤cut 最右者 + 后随空白跳过。"""
    lo = 0
    for b in sentence_ends(piece):
        if b <= cut:
            lo = b
        else:
            break
    while lo < len(piece) and piece[lo] in " \t\n":
        lo += 1
    return lo


def _snap_hi(piece: str, cut: int) -> int:
    """``cut`` 所在句的句终：``sentence_ends`` 界 ≥cut 最左者（无界 → 文末）。"""
    for b in sentence_ends(piece):
        if b >= cut:
            return b
    return len(piece)


@dataclass(slots=True)
class _Piece:
    """单块切片产物 + run 合并/壳边扩展所需的同源坐标。"""

    seq: int
    src_file: str
    text: str
    approx: bool
    #: ``base:file`` / ``tar:file`` / ``""``（跨 arm 坐标不互通）
    src_key: str = ""
    span_start: int = 0
    span_end: int = 0
    #: sent 档已裁剪端拼接时跳过壳边扩展
    clip_lo: bool = False
    clip_hi: bool = False


def _decode_file(path: Path) -> str | None:
    """``path.read_bytes`` → ``decode_tex``；IO 败 → ``None``。"""
    try:
        return decode_tex(path.read_bytes())
    except OSError:
        return None


class _Cutter:
    """单次 ``cut_latex`` 调用的解析上下文：源文本缓存 + 切片/拼接件。"""

    def __init__(
        self, task_dir: Path, src_tar: Path | None, dual_path: Path | None
    ) -> None:
        """钉产物路径；dual 表与 blob 索引惰性。"""
        self._base_root = (task_dir / "base").resolve()
        self._blob = _BlobSrc(src_tar) if src_tar is not None else None
        self._dual = _dual_map(dual_path)
        self._texts: dict[str, tuple[str | None, str]] = {}
        self._masked: dict[str, str] = {}

    def close(self) -> None:
        """释放 ``_BlobSrc`` 持有的归档句柄。"""
        if self._blob is not None:
            self._blob.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def resolve(self, src_file: str) -> tuple[str | None, str]:
        """``src_file`` → ``(decode_tex 文本，arm)``；``arm ∈ {base,tar,""}``。"""
        if src_file in self._texts:
            return self._texts[src_file]
        out: tuple[str | None, str] = (None, "")
        rel = _norm_rel(src_file)
        if rel is not None:
            cand = (self._base_root / rel).resolve()
            if cand.is_relative_to(self._base_root) and cand.is_file():
                # base/ 是权威坐标系——切片不校验（spans 本就按它产出）
                text = _decode_file(cand)
                if text is not None:
                    out = (text, "base")
            elif self._blob is not None:
                raw = self._blob.member(rel)
                if raw is not None:
                    out = (decode_tex(raw), "tar")
        self._texts[src_file] = out
        return out

    def slice(self, row: dict[str, Any]) -> _Piece | None:
        """单块三级回落：base 直切 → tar+ 校验头 → dual approx → ``None``。"""
        seq = int(row["seq"])
        src_file = str(row["src_file"])
        s, e = int(row["byte_start"]), int(row["byte_end"])
        text, arm = self.resolve(src_file)
        if text is not None and 0 <= s <= e <= len(text):
            frag = text[s:e]
            if arm == "base" or _head_ok(frag, str(row["src_text"])):
                return _Piece(
                    seq=seq,
                    src_file=src_file,
                    text=frag,
                    approx=False,
                    src_key=f"{arm}:{src_file}",
                    span_start=s,
                    span_end=e,
                )
        d = self._dual.get(seq)
        if d is None:
            return None
        en = d.get("en")
        if not isinstance(en, str) or not en:
            return None
        ph = d.get("ph")
        ph_map = {str(k): str(v) for k, v in ph.items()} if isinstance(ph, dict) else {}
        return _Piece(
            seq=seq,
            src_file=src_file,
            text=_unmask(en, ph_map),
            approx=True,
        )

    def masked_text(self, src_file: str) -> str | None:
        """返回注释与逐字环境等长遮盖视图（按文件缓存）。"""
        if src_file in self._masked:
            return self._masked[src_file]
        text, _arm = self.resolve(src_file)
        if text is None:
            return None
        masked = mask_tex(text)
        self._masked[src_file] = masked
        return masked

    def edge_lo(self, src_file: str, start: int) -> int:
        r"""回扫 ``_EDGE_MAX`` 至最近空白行界右端（纳入 ``\section{`` 等壳头）。"""
        text, _arm = self.resolve(src_file)
        if text is None:
            return start
        ms = list(_EDGE_BLANK.finditer(text, max(0, start - _EDGE_MAX), start))
        return ms[-1].end() if ms else start

    def edge_hi(self, src_file: str, end: int, opened: list[str] | None = None) -> int:
        r"""前探至空白行界；``opened`` 非空时追配对 ``\end``，否则在孤儿 ``\begin`` 前截断。"""
        text, _arm = self.resolve(src_file)
        if text is None:
            return end
        masked = self.masked_text(src_file) or text
        m = _EDGE_BLANK.search(text, end, min(len(text), end + _EDGE_MAX))
        hi = m.start() if m else end
        if opened:
            need = list(opened)
            far = min(len(text), end + _ENV_TAIL_MAX)
            for tag, env, _pos in _iter_env_tokens(masked, end, far):
                if tag == "begin":
                    need.append(env)
                elif need and env == need[-1]:
                    need.pop()
                    if not need:
                        # Re-locate exact end offset only on closing match
                        mm_end = _ENV_RX.match(masked, _pos)
                        hi = max(hi, mm_end.end() if mm_end else hi)
                        break
            return hi
        stack: list[tuple[str, int]] = []
        for tag, env, pos in _iter_env_tokens(masked, end, hi):
            if tag == "begin":
                stack.append((env, pos))
            elif stack and stack[-1][0] == env:
                stack.pop()
        return stack[0][1] if stack else hi


def _sent_clips(
    rows: list[dict[str, Any]], pieces: list[_Piece | None], req: LatexRequest
) -> tuple[dict[int, tuple[int, int]], set[int], set[int]]:
    """计算 sent 档边界块裁剪区间与实裁侧集合（按命中首末块裁剪）。"""
    clips: dict[int, tuple[int, int]] = {}
    lo_cut: set[int] = set()
    hi_cut: set[int] = set()
    if not rows:
        return clips, lo_cut, hi_cut
    first = pieces[0]
    if req.head and first is not None:
        span = _anchor_span(first.text, req.head)
        if span is not None:
            clips[0] = (_snap_lo(first.text, span[0]), len(first.text))
            lo_cut.add(0)
    li = len(rows) - 1
    last = pieces[li]
    if req.tail and last is not None:
        span = _anchor_span(last.text, req.tail)
        if span is not None:
            clips[li] = (clips.get(li, (0, 0))[0], _snap_hi(last.text, span[1]))
            hi_cut.add(li)
    return clips, lo_cut, hi_cut


def _apply_sent_clips(
    rows: list[dict[str, Any]], pieces: list[_Piece | None], req: LatexRequest
) -> bool:
    """应用 sent 档裁剪并同步 span 坐标与 ``clip_lo``/``clip_hi`` 旗标。"""
    if req.mode != "sent":
        return False
    clipped = False
    clips, lo_cut, hi_cut = _sent_clips(rows, pieces, req)
    for i, (lo, hi) in clips.items():
        p = pieces[i]
        if p is not None and lo < hi:
            s = p.span_start + lo
            p.span_end = p.span_start + hi
            p.span_start = s
            p.text = p.text[lo:hi]
            clipped = True
            p.clip_lo = i in lo_cut
            p.clip_hi = i in hi_cut
    return clipped


def _iter_env_tokens(masked: str, lo: int, hi: int) -> list[tuple[str, str, int]]:
    return [
        (mm.group(1), mm.group(2), mm.start())
        for mm in _ENV_RX.finditer(masked, lo, hi)
        if not is_escaped_bs(masked, mm.start())
    ]


def _open_envs(masked: str, lo: int, hi: int) -> list[str]:
    r"""返回 ``masked[lo:hi]`` 内未闭合环境名栈（跳过注释/verb 与转义反斜杠）。"""
    stack: list[str] = []
    for tag, env, _pos in _iter_env_tokens(masked, lo, hi):
        if tag == "begin":
            stack.append(env)
        elif stack and stack[-1] == env:
            stack.pop()
    return stack


def _run_hi(cutter: _Cutter, masked: str, src_file: str, lo: int, piece: _Piece) -> int:
    r"""Run 尾界：已裁剪侧取 span，否则外扩并配平 env（不追 ``document`` 帧以免拉入全文件尾）。"""
    if piece.clip_hi:
        return piece.span_end
    opened = _open_envs(masked, lo, piece.span_end)
    if "document" in opened:
        opened = []
    return cutter.edge_hi(src_file, piece.span_end, opened)


def _is_contained(span: tuple[int, int], emitted: list[tuple[int, int]]) -> bool:
    s, e = span
    return any(elo <= s and e <= ehi for elo, ehi in emitted)


def _emit_entry(
    out: list[str],
    files_seen: list[str] | None,
    src_file: str,
    last_file: str | None,
    body: str,
) -> str:
    if last_file is not None and src_file != last_file:
        # 跨文件界标（LaTeX 注释形——不粘进语义，防异文件静默串接）
        out.append(f"% ── file: {src_file} ──")
    if files_seen is not None and src_file not in files_seen:
        files_seen.append(src_file)
    out.append(body)
    return src_file


def _join_pieces(
    cutter: _Cutter,
    rows: list[dict[str, Any]],
    pieces: list[_Piece | None],
    req: LatexRequest,
) -> tuple[str, list[str]]:
    """合并连续同源 run（含壳边扩展、包含去重）并插入跨文件注释界标，返回 ``(latex, files)``。"""
    out: list[str] = []
    files_seen: list[str] = []
    emitted_by_key: dict[str, list[tuple[int, int]]] = {}
    last_emitted_file: str | None = None
    i = 0
    while i < len(rows):
        piece = pieces[i]
        src_file = str(rows[i]["src_file"])
        if piece is None:
            last_emitted_file = _emit_entry(
                out,
                None,
                src_file,
                last_emitted_file,
                f"% [seq {rows[i]['seq']}: source unavailable]",
            )
            i += 1
            continue
        if not piece.src_key:
            # approx 重构体无文件坐标——不能进 run 也不能壳边扩展
            last_emitted_file = _emit_entry(
                out, files_seen, src_file, last_emitted_file, piece.text
            )
            i += 1
            continue
        emitted = emitted_by_key.setdefault(piece.src_key, [])
        if _is_contained((piece.span_start, piece.span_end), emitted):
            i += 1
            continue
        j = i
        end_piece = piece
        if req.gaps:
            while (
                j + 1 < len(rows)
                and (nxt := pieces[j + 1]) is not None
                and nxt.src_key == piece.src_key
                and str(rows[j + 1]["src_file"]) == src_file
                and int(rows[j + 1]["seq"]) == int(rows[j]["seq"]) + 1
                and (
                    end_piece.span_end <= int(rows[j + 1]["byte_start"])
                    or (
                        piece.span_start <= nxt.span_start
                        and nxt.span_end <= end_piece.span_end
                    )
                )
            ):
                j += 1
                if nxt.span_end > end_piece.span_end:
                    end_piece = nxt
        text, _arm = cutter.resolve(src_file)
        if text is None:
            chunk_text = piece.text
            lo, hi = piece.span_start, end_piece.span_end
        else:
            lo = (
                piece.span_start
                if piece.clip_lo
                else cutter.edge_lo(src_file, piece.span_start)
            )
            masked = cutter.masked_text(src_file) or text
            hi = _run_hi(cutter, masked, src_file, lo, end_piece)
            chunk_text = text[lo:hi]
        if not _is_contained((lo, hi), emitted):
            last_emitted_file = _emit_entry(
                out, files_seen, src_file, last_emitted_file, chunk_text
            )
            emitted.append((lo, hi))
        i = j + 1
    return "\n\n".join(out), files_seen


def cut_latex(
    *,
    task_dir: Path,
    src_tar: Path | None,
    dual_path: Path | None,
    rows: list[dict[str, Any]],
    req: LatexRequest,
) -> dict[str, Any]:
    """三级回落切片并拼接 LaTeX；全块失败抛 ``SrcCutError(422)``。"""
    if not rows:
        raise SrcCutError(422, "源全不可得：seqs 无命中 chunk", "no_source")
    with _Cutter(task_dir, src_tar, dual_path) as cutter:
        pieces = [cutter.slice(row) for row in rows]
        resolved = sum(1 for p in pieces if p is not None)
        if resolved == 0:
            raise SrcCutError(422, "源全不可得", "no_source")

        clipped = _apply_sent_clips(rows, pieces, req)
        latex, files_seen = _join_pieces(cutter, rows, pieces, req)

    data = latex.encode("utf-8")
    truncated = len(data) > OUT_CAP
    if truncated:
        latex = data[:OUT_CAP].decode("utf-8", errors="ignore")
    resp: dict[str, Any] = {
        "latex": latex,
        "chunks": resolved,
        "files": files_seen,
        "mode_used": "sent" if clipped else "whole",
    }
    if any(p is not None and p.approx for p in pieces):
        resp["approx"] = True
    if truncated:
        resp["truncated"] = True
    return resp
