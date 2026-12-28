"""seqpos.assemble — 双侧位置合成 + 句级几何缓存装配 (seqpos 子包叶)。

原生 ``tlxs.*`` 双侧构建直接从 ``pypdf`` ``named_destinations`` 推导 ``seqpos``
（零 PyMuPDF ``rawdict``、零字符流扫描、零 ``sentmap``）；非原生构建走单次
``_char_stream`` 遍历同时产出 ``seqpos`` 与 ``sentmap``。``align_for_build`` 是
唯一缓存入口，按 ``SEQPOS_CACHE_VERSION = 8`` 原子写入 ``seqpos.json`` 与可选
``sentmap.json``。
"""

from __future__ import annotations

import bisect
import hashlib
import importlib.util
import json
import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from texlate.compile.align.docorder import _doc_order
from texlate.compile.align.landmarks import _dest_page, _dest_yfrac, _page_height
from texlate.compile.align.match import (
    _CITE_GAP,
    _COL_SPLIT_X,
    _MARK_HEAD_LEAD,
    _MARK_HEAD_N,
    _gram_index,
    _head_ok,
    _match_bounded,
    _match_side,
    _offset_at,
    _sm_cov,
    _text_cov,
)
from texlate.compile.align.sentmap import build_sentmap
from texlate.compile.align.stream import (
    _char_stream,
    _font_cache_ctx,
    _norm_chars,
    _tex_strip,
)
from texlate.core.fs import atomic_json, sha256_file
from texlate.core.nets import PH_RX
from texlate.core.sent_split import PROSE_KINDS, TLXS_SEQ_STRIDE
from texlate.core.text import is_cjk_cp

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

log = logging.getLogger(__name__)

_CACHE = "seqpos.json"
_SENTMAP = "sentmap.json"
_TLXS_NAME_PREFIX: Final = "tlxs."
SEQPOS_CACHE_VERSION: Final = 8


def _page_width(page: Any) -> float | None:  # noqa: ANN401 -- pypdf PageObject 懒载
    """单页 mediabox 宽度；畸形或非正值返回 ``None``。"""
    try:
        w = float(page.mediabox.width)
    except Exception:  # noqa: BLE001 -- 单页 mediabox 损坏仅省略 x 坐标
        return None
    return w if math.isfinite(w) and w > 0 else None


def _dest_xfrac(dest: Any, width: float | None, mb_left: float = 0.0) -> float | None:  # noqa: ANN401 -- pypdf Destination 懒载
    """``/Left`` → 归一化横坐标 ``0..1``；缺省或畸形返回 ``None``。"""
    if width is None:
        return None
    try:
        left = dest.get("/Left")
        if left is None:
            return None
        x = (float(left) - mb_left) / width
    except Exception:  # noqa: BLE001 -- 畸形 /Left 仅省略 x 坐标，不作废锚点
        return None
    if not math.isfinite(x):
        return None
    return round(min(1.0, max(0.0, x)), 5)


_CROP_TOL: Final = 0.5


def _page_dims(page: Any) -> tuple[float, float | None, float, float, bool]:  # noqa: ANN401 -- pypdf PageObject 懒载
    """提取单页 ``(height, width, mb_left, mb_bottom, unrotated_uncropped)``。"""
    try:
        mb = page.mediabox
        mb_left = float(mb.left)
        mb_bottom = float(mb.bottom)
        if not math.isfinite(mb_left):
            mb_left = 0.0
        if not math.isfinite(mb_bottom):
            mb_bottom = 0.0
        rot = int(getattr(page, "rotation", 0) or 0) % 360
        cb = getattr(page, "cropbox", None)
        uncropped = cb is None or (
            abs(float(cb.left) - mb_left) < _CROP_TOL
            and abs(float(cb.bottom) - mb_bottom) < _CROP_TOL
            and abs(float(cb.right) - float(mb.right)) < _CROP_TOL
            and abs(float(cb.top) - float(mb.top)) < _CROP_TOL
        )
        clean_box = rot == 0 and uncropped
    except Exception:  # noqa: BLE001 -- 畸形页面盒保守回退启发式对位
        return _page_height(page), _page_width(page), 0.0, 0.0, False
    return _page_height(page), _page_width(page), mb_left, mb_bottom, clean_box


def _dest_yfrac_origin(dest: Any, height: float, mb_bottom: float) -> float | None:  # noqa: ANN401 -- pypdf Destination 懒载
    """含非零 ``mediabox.bottom`` 偏移的 ``/Top`` 归一化纵坐标（底边 0，顶边 1）。"""
    if mb_bottom == 0.0:
        return _dest_yfrac(dest, height)
    try:
        top = dest.get("/Top")
        if top is None or height <= 0:
            return None
        y = (float(top) - mb_bottom) / height
    except Exception:  # noqa: BLE001 -- 畸形 /Top 交由调用方回退 0.0
        return None
    if not math.isfinite(y):
        return None
    return min(1.0, max(0.0, y))


def _tlxs_entry_pos(
    reader: Any,  # noqa: ANN401 -- pypdf PdfReader 懒载
    dest: Any,  # noqa: ANN401 -- pypdf Destination 懒载
    pages: Any,  # noqa: ANN401 -- pypdf PageList 懒载
    dims: dict[int, tuple[float, float | None, float, float, bool]],
) -> tuple[dict[str, Any] | None, bool]:
    """解析单条 ``tlxs.<id>`` 目标 → ``(pos | None, clean_box)``。"""
    try:
        page_idx = _dest_page(reader, dest)
        if page_idx is None or not (0 <= page_idx < len(pages)):
            return None, True
        h, w, mb_left, mb_bottom, clean_box = dims.setdefault(
            page_idx, _page_dims(pages[page_idx])
        )
        if not clean_box:
            return None, False
        yfrac = _dest_yfrac_origin(dest, h, mb_bottom)
        pos: dict[str, Any] = {
            "page": page_idx + 1,
            "fraction": round(1.0 - yfrac, 5) if yfrac is not None else 0.0,
        }
        x = _dest_xfrac(dest, w, mb_left)
        if x is not None:
            pos["x"] = x
    except Exception as exc:  # noqa: BLE001 -- 单条畸形目标跳过，不作废整份 PDF
        log.debug("tlxs dest parse failed: %s", exc)
        return None, True
    return pos, True


def _read_pdf_tlxs(pdf_path: Path) -> dict[int, dict[str, Any]]:
    """使用 ``pypdf`` 单次读取 PDF 原生 ``tlxs.<id>`` 命名目标坐标 ``{tid: Pos}``。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415 -- 重依赖惰性加载

        reader = PdfReader(str(pdf_path))
    except Exception:  # noqa: BLE001 -- 缺依赖或探测失败保守回退启发式对位
        return {}
    out: dict[int, dict[str, Any]] = {}
    pfx_len = len(_TLXS_NAME_PREFIX)
    try:
        named = reader.named_destinations
        if not isinstance(named, dict):
            return {}
        pages = reader.pages
        dims: dict[int, tuple[float, float | None, float, float, bool]] = {}
        for name, dest in named.items():
            if not isinstance(name, str) or not name.startswith(_TLXS_NAME_PREFIX):
                continue
            suffix = name[pfx_len:]
            if not (suffix.isascii() and suffix.isdigit()):
                continue
            pos, clean_box = _tlxs_entry_pos(reader, dest, pages, dims)
            if not clean_box:
                return {}
            if pos is not None:
                out[int(suffix)] = pos
    except Exception:  # noqa: BLE001 -- /Names 树畸形时保守回退启发式对位
        return {}
    finally:
        try:
            reader.close()
        except Exception as exc:  # noqa: BLE001 -- close 失败不掩已提取锚点
            log.debug("PdfReader close failed for %s: %s", pdf_path, exc)
    return out


def pdf_has_native_tlxs(pdf_path: Path) -> bool:
    """检查单个 PDF 是否包含原生 ``tlxs.<id>`` 命名目标（零 ``pymupdf`` 依赖）。"""
    return bool(_read_pdf_tlxs(pdf_path))


def _native_tlxs_covered(
    en_dests: dict[int, dict[str, Any]],
    zh_dests: dict[int, dict[str, Any]],
    chunks: list[dict[str, Any]],
) -> bool:
    """已读取的双侧 ``tlxs.<id>`` 共享目标是否覆盖 ≥50% 已译散文块。"""
    if not en_dests or not zh_dests:
        return False
    shared = en_dests.keys() & zh_dests.keys()
    if not shared:
        return False
    prose_seqs = {
        int(c["seq"])
        for c in chunks
        if isinstance(c.get("seq"), int)
        and c.get("zh")
        and str(c.get("kind") or "para") in PROSE_KINDS
    }
    if not prose_seqs:
        return False
    covered_seqs = {tid // TLXS_SEQ_STRIDE for tid in shared}
    return len(covered_seqs & prose_seqs) * 2 >= len(prose_seqs)


def _has_native_tlxs(
    en_pdf: Path,
    zh_pdf: Path,
    chunks: list[dict[str, Any]],
) -> bool:
    """双侧 PDF 含共享 ``tlxs.<id>`` 目标且覆盖 ≥50% 已译散文块时返回 ``True``。"""
    en_dests = _read_pdf_tlxs(en_pdf)
    if not en_dests:
        return False
    return _native_tlxs_covered(en_dests, _read_pdf_tlxs(zh_pdf), chunks)


def _first_tlxs_by_seq(dests: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """按 ``seq = tid // TLXS_SEQ_STRIDE`` 归并，取各块首个句锚（最小 ``tid``）。"""
    by_seq: dict[int, tuple[int, dict[str, Any]]] = {}
    for tid, pos in dests.items():
        seq = tid // TLXS_SEQ_STRIDE
        prev = by_seq.get(seq)
        if prev is None or tid < prev[0]:
            by_seq[seq] = (tid, pos)
    return {seq: pos for seq, (_tid, pos) in by_seq.items()}


def _seqpos_from_tlxs(
    en_dests: dict[int, dict[str, Any]],
    zh_dests: dict[int, dict[str, Any]],
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """直接从双侧原生 ``tlxs.<id>`` 命名目标构造 ``seqpos`` 映射（零字符流解析）。"""
    en_by_seq = _first_tlxs_by_seq(en_dests)
    zh_by_seq = _first_tlxs_by_seq(zh_dests)
    valid_seqs = {
        int(c["seq"])
        for c in chunks
        if isinstance(c.get("seq"), int) and (c.get("en") or c.get("zh"))
    }
    out: dict[str, Any] = {}
    for seq in sorted((en_by_seq.keys() | zh_by_seq.keys()) & valid_seqs):
        entry: dict[str, Any] = {}
        if seq in en_by_seq:
            entry["o"] = en_by_seq[seq]
        if seq in zh_by_seq:
            entry["t"] = zh_by_seq[seq]
        if entry:
            out[str(seq)] = entry
    return out


@dataclass(slots=True)
class BuildAlignResult:
    """``align_for_build`` 单次对位产物：``seqpos`` + 可选 ``sentmap.json`` 路径与哈希。"""

    seqpos: dict[str, Any]
    sentmap_sha256: str | None = None
    sentmap_path: Path | None = None


#: 孤儿 snap 判据：BDC 裹字形数下限（页断沉底错锚）/ 针长下限 / 双向寻位页窗
_ORPHAN_CHARS = 4
_ORPHAN_MIN_ND = 8
_ORPHAN_PAGES = 5
#: mark 校验 SM 覆盖阈——occurrence 标内文本对 zh needle 低于则不可信
_MARK_COV = 0.35
#: 实标兜底：裹字形数下限（目录/LOF 重放行达不到的量级）与针覆盖地板
#: （防 splice 错位裹进全无关段）。snap 寻不到针时末锚定标按位兜底。
_MARK_FALLBACK_CHARS = 48
_MARK_FB_COV = 0.10
#: 小碎片兜底副车道：页中区（f<0.92，folio 区之上）裹 ≥8 字形的锚定标
#: 免针地板——十几字形内针覆盖噪声过高；folio 区小碎片多为页码残件，不兜。
_MARK_FB_CHARS_LO = 8
_MARK_FB_MAXFRAC = 0.92
#: 页眉页脚 replay 剔出：同 fraction 跨 ≥3 页的 occurrence 视作模板运行头
#: 逐页同位重打（如 ``\title`` 注锚被页眉每页回放，淹没真标）；周期性与前缀长度无关。
_MARK_REPLAY_PAGES = 3

# ---------------------------------------------------------------- 装配


def _needles(chunks: list[dict[str, Any]], side: str) -> list[tuple[int, str]]:
    # zh 侧单字信息量高——2 字 CJK needle（「推理」式 \textit 短题）在
    # 邻位夹逼窗内仍有辨识度；en 侧 4 以下几乎必误锚
    min_len = 2 if side == "zh" else 4
    out: list[tuple[int, str]] = []
    for c in chunks:
        seq = c.get("seq")
        if not isinstance(seq, int):
            continue
        txt = c.get(side) or ""
        if not txt:
            continue
        nd = _norm_chars(_tex_strip(txt))
        if len(nd) >= min_len:
            out.append((seq, nd))
    return out


def _nd_unmatchable(nd: str, *, starved: bool) -> bool:
    """CJK 重针在错码点饥荒流上必死——剔出免拖垮夹逼界（半译混合档）。"""
    if not starved:
        return False
    return sum(1 for ch in nd if is_cjk_cp(ord(ch))) > max(4, len(nd) // 2)


def _pos_at(
    bounds: list[tuple[int, int, float, float, float]],
    off: int,
) -> dict[str, Any] | None:
    """流 offset → 所在行界 Pos（针首字位 x + 行右缘 x1）。offset 落行内——上取该行。"""
    i = bisect.bisect_right([b[0] for b in bounds], off) - 1
    if i < 0:
        return None
    b = bounds[i]
    x = b[3]
    if i + 1 < len(bounds):
        ln = bounds[i + 1][0] - b[0]
        if ln > 0 and b[4] > b[3]:
            # 针首字按行内字位内插：同视觉行多 seq 锚（如 TOC 行/行内多标）
            # 若行级 x0 并列会导致 x 序失效、向最右吸错邻。
            # 栏身份固定行左缘：col0 行内插越中缝会把通栏行针记成 col1。
            xi = x + (off - b[0]) / ln * (b[4] - b[3])
            x = min(xi, _COL_SPLIT_X - 0.001) if b[3] < _COL_SPLIT_X else xi
    return {"page": b[1], "fraction": b[2], "x": x, "x1": b[4]}


_ROW_EPS = 0.012  # 同视觉行判定：锚=行顶 frac、点击/标位=字形带中 → ~半行高容差
_ROW_EPSX = 0.03  # 行幅面 x 容差（est_w 估宽噪声 + 标首字形未必贴左缘）


def _row_extent(
    bounds: list[tuple[int, int, float, float, float]],
    page: int,
    frac: float,
    x: float | None,
) -> tuple[float, float] | None:
    """(page,frac) 最近行界 → (行左缘 x0, 行右缘 x1)——mark 锚补行幅面。

    锚行须同页且 |Δfrac|≤半行级容差；mark 自带 x 时还要求 x 落回该行
    ``[x0,x1]`` 内（防把标记 snap 到同 frac 的异行）。
    """
    cands = [b for b in bounds if b[1] == page]
    if not cands:
        return None
    # 先按 frac 收窄到同视觉行（双栏同线左右段常同 frac），行集里再按
    # x 行距（到 [x0,x1] 幅面距离）定栏，防左栏行 x1+eps 吸住右栏标；
    # x 全行不认领（>eps）即拒，避免把标记吸附到同 frac 的异行。
    near = [b for b in cands if abs(b[2] - frac) <= _ROW_EPS]
    if not near:
        return None
    if x is not None:
        b = min(near, key=lambda b: max(b[3] - x, x - b[4], 0.0))
        if max(b[3] - x, x - b[4], 0.0) > _ROW_EPSX:
            return None
    else:
        b = min(near, key=lambda b: abs(b[2] - frac))
    return b[3], b[4]


def _interp_t(
    pairs: list[dict[str, Any]] | None, o_pos: dict[str, Any]
) -> dict[str, Any] | None:
    """O Pos → t Pos 分段线性插值（``alignment.pairs`` 地标杆）。

    zh.pdf textLayer 无 ToUnicode 时 CJK 全错码点、文本匹配是死路——
    pairs 的 (original,translated) 点列按 page+frac 线性化后分段映射。
    低于首地标取首值；超出末地标 → None（钳位会把整尾 seq 塌缩到
    同一锚——单侧 emit 兜底比假锚强）。
    """
    pts: list[tuple[float, float]] = []
    for p in pairs or []:
        o, t = p.get("original"), p.get("translated")
        if not isinstance(o, dict) or not isinstance(t, dict):
            continue
        try:
            pts.append(
                (
                    float(o["page"]) + float(o["fraction"]),
                    float(t["page"]) + float(t["fraction"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    if not pts:
        return None
    pts.sort()
    x = float(o_pos["page"]) + float(o_pos["fraction"])
    if x > pts[-1][0]:
        return None
    if x <= pts[0][0]:
        y = pts[0][1]
    elif x >= pts[-1][0]:
        y = pts[-1][1]
    else:
        i = bisect.bisect_right(pts, (x, 1e9)) - 1
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        y = y0 + (y1 - y0) * (x - x0) / max(1e-9, x1 - x0)
    page = int(y)
    frac = y - page
    if frac < 0:
        page, frac = page - 1, frac + 1
    t_pos: dict[str, Any] = {
        "page": max(1, page),
        "fraction": round(min(0.999, max(0.0, frac)), 5),
    }
    # zh_dead 无字形可锚——沿用 o_pos 的 x 近似栏位（同模板栏结构）
    if o_pos.get("x") is not None:
        t_pos["x"] = o_pos["x"]
    return t_pos


def _mark_trusted(  # noqa: C901, PLR0912, PLR0913 -- 双侧共用校验件，参面=校验输入全集
    marks: dict[int, list[dict[str, Any]]],
    nd_map: dict[int, str],
    stream: str,
    bounds: list[tuple[int, int, float, float, float]],
    *,
    dead: bool = False,
    n_needles: int = 0,
    out_pools: dict[int, list[dict[str, Any]]] | None = None,
) -> tuple[dict[int, dict[str, Any]], dict[str, list[int]] | None]:
    """Validate marked seqs → trusted anchor occurrences（双侧同件：zh/en 共用校验+snap 链）。

    mark 校验：occurrence 先过周期性 replay 剔出——同 fraction 跨
    ≥``_MARK_REPLAY_PAGES`` 页的是页眉页脚模板重打（正文锚不周期）；
    再对 needle SM 覆盖 + 针头验收——cov≥阈 之外还要求针起点投影贴
    标头（``start ≤ _MARK_HEAD_LEAD``）且头窗实裹针头：深嵌标腹的
    occurrence（引文汤裹标题 verbatim、粗标跨块裹整段）标顶≠针位，
    剔出可信集落 snap 路寻真起点。同 MCID 重放（hyperref/TOC）首
    occurrence 常落目录页；可信集取末个（TOC 在前真标在后）；
    全低分/无锚 → 不可信，留待 snap/needle 路。

    孤儿 snap：标记不可信/裹字形过少（页断沉底 + fr≤0.85 中页错锚）
    → 语义匹配在标称页 ±5 页双向寻真位；命中同样过针头验收，防止尾锚
    投影起点的异文命中覆盖真位；救不回的留 needle 路。返回 ``(trusted, gidx)``——
    gidx 供调用方复用于 ``_match_side``（未命中 needle 补缺同索引），无需时为 None。
    """
    trusted: dict[int, dict[str, Any]] = {}
    pools: dict[int, list[dict[str, Any]]] = {}
    for seq, occs in marks.items():
        anchored = [o for o in occs if o["fraction"] is not None]
        if not anchored:
            continue
        per: dict[float, set[int]] = {}
        for o in anchored:
            per.setdefault(round(o["fraction"], 2), set()).add(o["page"])
        replay = {f for f, pgs in per.items() if len(pgs) >= _MARK_REPLAY_PAGES}
        pool = [o for o in anchored if round(o["fraction"], 2) not in replay]
        pools[seq] = pool
        nd = nd_map.get(seq) or ""
        if len(pool) == 1 and (pool[0].get("chars") or 0) >= _ORPHAN_CHARS:
            # 唯一非 replay 且非孤儿的 TeX BDC 锚点直接可信（数学密集块免受文本覆盖稀释误杀）
            good = pool
        elif nd and not dead:
            good = []
            for o in pool:
                m = _norm_chars(o["text"])
                cov, start, _e, _b = _sm_cov(m, 0, len(m), nd)
                if cov >= _MARK_COV and start <= _MARK_HEAD_LEAD and _head_ok(m, nd):
                    good.append(o)
        else:
            good = pool
        if good:
            trusted[seq] = good[-1]

    suspects = [
        seq
        for seq in marks
        if seq not in trusted or trusted[seq]["chars"] < _ORPHAN_CHARS
    ]
    gidx = (
        _gram_index(stream)
        if not dead and (suspects or n_needles > len(trusted))
        else None
    )
    if gidx is not None:
        for seq in suspects:
            nd = nd_map.get(seq) or ""
            if len(nd) >= _ORPHAN_MIN_ND:
                occ = trusted.get(seq) or (pools.get(seq) or marks[seq])[-1]
                lo = next(
                    (b[0] for b in bounds if b[1] >= occ["page"] - _ORPHAN_PAGES),
                    0,
                )
                hi = next(
                    (b[0] for b in bounds if b[1] > occ["page"] + _ORPHAN_PAGES),
                    len(stream),
                )
                p, _cov, _e = _match_bounded(nd, stream, gidx, lo, hi)
                if p >= 0 and _head_ok(
                    stream[p : p + _MARK_HEAD_LEAD + _MARK_HEAD_N + _CITE_GAP],
                    nd,
                ):
                    pos = _pos_at(bounds, p)
                    if pos is not None:
                        trusted[seq] = {
                            "page": pos["page"],
                            "fraction": pos["fraction"],
                            "x": pos["x"],
                            "chars": occ["chars"],
                            "text": occ.get("text", ""),
                        }
                        continue
            # 实标兜底：snap 寻不到针（如数学符号/引文渲染汤切碎针体导致 need_blk 不可达）
            # 或针过短时，裹足量字形的末锚定 occurrence 按位兜底——
            # BDC/EMC 落点随字形走，cov 低是针被稀释而非位置错。TOC/LOF
            # 重放落文档前序故取末锚定即正文；裹字过少的小碎片（如页断沉底）
            # 无位置证据不兜，针覆盖地板防裹进全无关段；兜底池已剔除页眉 replay。
            if seq not in trusted:
                anch = pools.get(seq, [])
                if anch:
                    last = anch[-1]
                    n_ch = last.get("chars") or 0
                    if (
                        n_ch >= _MARK_FALLBACK_CHARS
                        and (
                            not nd
                            or _text_cov(last.get("text") or "", nd) >= _MARK_FB_COV
                        )
                    ) or (
                        n_ch >= _MARK_FB_CHARS_LO
                        and last["fraction"] < _MARK_FB_MAXFRAC
                    ):
                        trusted[seq] = {
                            "page": last["page"],
                            "fraction": last["fraction"],
                            "x": last.get("x"),
                            "chars": last["chars"],
                            "text": last.get("text", ""),
                        }
    if out_pools is not None:
        out_pools.update(pools)
    return trusted, gidx


def _ph_counts(chunks: list[dict[str, Any]], side: str) -> dict[int, int]:
    """统计每个分块对应侧源码中的占位符数量（用于数学密集块窗口放宽）。"""
    out: dict[int, int] = {}
    for c in chunks:
        seq = c.get("seq")
        if not isinstance(seq, int):
            continue
        txt = c.get(side) or ""
        if txt:
            out[seq] = len(PH_RX.findall(txt))
    return out


def _float_seqs(chunks: list[dict[str, Any]]) -> set[int]:
    """识别浮动体/短块（``caption``/``table_text``），供 ±3 页搜索与消歧。"""
    return {
        c["seq"]
        for c in chunks
        if isinstance(c.get("seq"), int)
        and str(c.get("kind") or "") in ("caption", "table_text")
    }


def _trusted_span(
    occ: dict[str, Any],
    bounds: list[tuple[int, int, float, float, float]],
) -> tuple[int, int]:
    """提取可信标记在归一流中的 ``(lo, hi)`` 区间，优先使用几何回填 ``stream_span``。"""
    sp = occ.get("stream_span")
    if (
        isinstance(sp, tuple)
        and len(sp) == 2  # noqa: PLR2004 -- stream_span 为 (lo, hi) 二元组
        and isinstance(sp[0], int)
        and isinstance(sp[1], int)
        and sp[1] >= sp[0]
    ):
        return sp[0], sp[1]
    o0 = _offset_at(bounds, occ["page"], occ["fraction"], occ.get("x"))
    txt = occ.get("text")
    ln = (
        len(_norm_chars(txt))
        if isinstance(txt, str) and txt
        else int(occ.get("chars") or 0)
    )
    return o0, o0 + max(0, ln)


def _compute_alignment(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- 单遍抽取→marks→匹配→seqpos+sentmap
    en_pdf: Path,
    zh_pdf: Path,
    chunks: list[dict[str, Any]],
    task_dir: Path | None = None,
    pairs: list[dict[str, Any]] | None = None,
    *,
    source_root: Path | None = None,
    with_sentmap: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """单次 PDF 遍历同时计算 ``(seqpos, sentmap)``。"""
    with _font_cache_ctx():
        en_cs = _char_stream(en_pdf, collect_marks=True)
        zh_cs = _char_stream(zh_pdf, collect_marks=True)

    en_stream, en_bounds, en_marks, en_geom = (
        en_cs.text,
        en_cs.bounds,
        en_cs.marks,
        en_cs.geom,
    )
    zh_stream, zh_bounds, zh_marks, zh_geom = (
        zh_cs.text,
        zh_cs.bounds,
        zh_cs.marks,
        zh_cs.geom,
    )

    en_marks = {
        s: occs for s, occs in en_marks.items() if any(o.get("chars") for o in occs)
    }
    zh_marks = {
        s: occs for s, occs in zh_marks.items() if any(o.get("chars") for o in occs)
    }

    doc_root = source_root if source_root is not None else task_dir
    order = _doc_order(doc_root, chunks) if doc_root is not None else {}
    en_needles = _needles(chunks, "en")
    zh_needles = _needles(chunks, "zh")
    if order:
        big = 1 << 30
        en_needles.sort(key=lambda sn: order.get(sn[0], big + sn[0]))
        zh_needles.sort(key=lambda sn: order.get(sn[0], big + sn[0]))

    zh_nd = dict(zh_needles)
    en_nd = dict(en_needles)
    en_ph = _ph_counts(chunks, "en")
    zh_ph = _ph_counts(chunks, "zh")
    fl_seqs = _float_seqs(chunks)

    zh_cjk = sum(1 for ch in zh_stream if is_cjk_cp(ord(ch)))
    zh_starved = zh_cjk < max(100, len(zh_stream) // 20)
    zh_nd_len = sum(len(nd) for _s, nd in zh_needles)
    zh_nd_cjk = sum(1 for _s, nd in zh_needles for ch in nd if is_cjk_cp(ord(ch)))
    zh_dead = zh_starved and zh_nd_cjk > max(100, zh_nd_len // 4)

    zh_pools: dict[int, list[dict[str, Any]]] = {}
    trusted, zh_gidx = _mark_trusted(
        zh_marks,
        zh_nd,
        zh_stream,
        zh_bounds,
        dead=zh_dead,
        n_needles=len(zh_needles),
        out_pools=zh_pools,
    )
    en_pools: dict[int, list[dict[str, Any]]] = {}
    en_trusted, en_gidx = _mark_trusted(
        en_marks,
        en_nd,
        en_stream,
        en_bounds,
        n_needles=len(en_needles),
        out_pools=en_pools,
    )

    if en_marks or zh_marks:
        dead_seqs = {
            s for s, _nd in en_needles if s not in en_marks and s not in zh_marks
        }
    else:
        dead_seqs = set()

    chunks_by_seq = {c.get("seq"): c for c in chunks if isinstance(c.get("seq"), int)}
    zh_off_known = {
        seq: _offset_at(zh_bounds, occ["page"], occ["fraction"], occ["x"])
        for seq, occ in trusted.items()
    }
    zh_unmarked = [
        (seq, nd)
        for seq, nd in zh_needles
        if seq not in trusted and not _nd_unmatchable(nd, starved=zh_starved)
    ]
    zh_matched = (
        _match_side(
            zh_unmarked,
            zh_stream,
            lo_known=zh_off_known,
            order=order,
            gidx=zh_gidx,
            ph_counts=zh_ph,
            bounds=zh_bounds,
            float_seqs=fl_seqs,
        )
        if zh_unmarked and not zh_dead
        else {}
    )

    en_off_known = {
        seq: _offset_at(en_bounds, occ["page"], occ["fraction"], occ["x"])
        for seq, occ in en_trusted.items()
    }
    scale = len(en_stream) / max(1, len(zh_stream))
    en_prior = {seq: int(off * scale) for seq, off in zh_off_known.items()}
    for seq, (off, _end) in zh_matched.items():
        en_prior[seq] = int(off * scale)
    en_unmarked = [(seq, nd) for seq, nd in en_needles if seq not in en_trusted]
    en_matched = (
        _match_side(
            en_unmarked,
            en_stream,
            en_prior,
            lo_known=en_off_known or None,
            order=order,
            gidx=en_gidx,
            ph_counts=en_ph,
            bounds=en_bounds,
            float_seqs=fl_seqs,
        )
        if en_unmarked
        else {}
    )

    if dead_seqs:
        zh_spans = [(s, *_trusted_span(occ, zh_bounds)) for s, occ in trusted.items()]
        en_spans = [
            (s, *_trusted_span(occ, en_bounds)) for s, occ in en_trusted.items()
        ]
        zh_matched = {
            s: se
            for s, se in zh_matched.items()
            if s not in dead_seqs
            or not any(s2 != s and a <= se[0] < b for s2, a, b in zh_spans)
        }
        en_matched = {
            s: se
            for s, se in en_matched.items()
            if s not in dead_seqs
            or not any(s2 != s and a <= se[0] < b for s2, a, b in en_spans)
        }

    out: dict[str, Any] = {}
    for seq in sorted(
        set(en_matched) | set(en_trusted) | set(trusted) | set(zh_matched)
    ):
        c = chunks_by_seq.get(seq) or {}
        if not c.get("en") and not c.get("zh"):
            continue
        if seq in en_trusted:
            m = en_trusted[seq]
            o_pos = {"page": m["page"], "fraction": m["fraction"]}
            if m.get("x") is not None:
                o_pos["x"] = m["x"]
            ext = _row_extent(en_bounds, m["page"], m["fraction"], m.get("x"))
            if ext is not None:
                o_pos["x1"] = ext[1]
        elif seq in en_matched:
            o_pos = _pos_at(en_bounds, en_matched[seq][0])
        else:
            o_pos = None
        if seq in trusted:
            m = trusted[seq]
            t_pos = {"page": m["page"], "fraction": m["fraction"]}
            if m.get("x") is not None:
                t_pos["x"] = m["x"]
            ext = _row_extent(zh_bounds, m["page"], m["fraction"], m.get("x"))
            if ext is not None:
                t_pos["x1"] = ext[1]
        elif seq in zh_matched:
            t_pos = _pos_at(zh_bounds, zh_matched[seq][0])
        elif zh_dead and o_pos:
            t_pos = _interp_t(pairs, o_pos)
        else:
            t_pos = None
        entry: dict[str, Any] = {}
        if o_pos is not None:
            entry["o"] = o_pos
        if t_pos is not None:
            entry["t"] = t_pos
        if entry:
            out[str(seq)] = entry

    def _keep_near_anchor_occs(
        pool: list[dict[str, Any]], t_page: int
    ) -> list[dict[str, Any]]:
        """保留与 ``t_page`` 邻近的跨页簇（断层 > 2 页视作 TOC/LOF 前序重放）。"""
        ordered = sorted(pool, key=lambda o: int(o.get("page") or 0))
        if t_page <= 0:
            return ordered
        kept: list[dict[str, Any]] = []
        anchor_hi = t_page
        for occ in reversed(ordered):
            op = int(occ.get("page") or 0)
            if op <= t_page and anchor_hi - op > 2:  # noqa: PLR2004 -- 断层超过 2 页视作 TOC/LOF 前序重放
                break
            kept.append(occ)
            anchor_hi = min(anchor_hi, op)
        return kept

    def _collect_exact_ivs(
        trusted_map: dict[int, dict[str, Any]],
        pools_map: dict[int, list[dict[str, Any]]],
    ) -> dict[int, list[tuple[int, int]]]:
        """汇总可信 ``seq`` 经 replay/TOC 剔除后的连续 ``/TLXC`` 流区间。"""
        out_ivs: dict[int, list[tuple[int, int]]] = {}
        for s, t_occ in trusted_map.items():
            pool = pools_map.get(s, [])
            if not pool:
                continue
            kept = _keep_near_anchor_occs(pool, int(t_occ.get("page") or 0))
            raw: list[tuple[int, int]] = []
            for occ in kept:
                sps = occ.get("stream_spans")
                if isinstance(sps, list):
                    raw.extend((a, b) for a, b in sps if b > a)
                elif isinstance(occ.get("stream_span"), tuple):
                    a, b = occ["stream_span"]
                    if b > a:
                        raw.append((a, b))
            if not raw:
                continue
            raw.sort()
            merged = [raw[0]]
            for a, b in raw[1:]:
                pa, pb = merged[-1]
                if a <= pb:
                    merged[-1] = (pa, max(pb, b))
                else:
                    merged.append((a, b))
            out_ivs[s] = merged
        return out_ivs

    sentmap: dict[str, Any] | None = None
    if with_sentmap and (en_geom is not None or zh_geom is not None):
        en_exact_ivs = _collect_exact_ivs(en_trusted, en_pools)
        zh_exact_ivs = _collect_exact_ivs(trusted, zh_pools)
        # 仅纳入有真实连续 /TLXC 流区间的可信标记，避免空文本回退坐标在表格头聚簇重叠
        en_all_spans = {
            **{s: (ivs[0][0], ivs[-1][1]) for s, ivs in en_exact_ivs.items()},
            **en_matched,
        }
        zh_all_spans = {
            **{s: (ivs[0][0], ivs[-1][1]) for s, ivs in zh_exact_ivs.items()},
            **zh_matched,
        }
        sentmap = build_sentmap(
            chunks,
            en_stream,
            en_geom,
            en_all_spans,
            zh_stream,
            zh_geom,
            zh_all_spans,
            en_trusted_seqs=set(en_exact_ivs),
            zh_trusted_seqs=set(zh_exact_ivs),
            en_exact_ivs=en_exact_ivs,
            zh_exact_ivs=zh_exact_ivs,
        )
    return out, sentmap


def compute_seqpos(  # noqa: PLR0913 -- 对外保持简洁签名
    en_pdf: Path,
    zh_pdf: Path,
    chunks: list[dict[str, Any]],
    task_dir: Path | None = None,
    pairs: list[dict[str, Any]] | None = None,
    *,
    source_root: Path | None = None,
) -> dict[str, Any]:
    """两侧位置合成 → ``{"seq": {"o"?: Pos, "t"?: Pos}}``（seq 字符串键）。"""
    seqpos, _sentmap = _compute_alignment(
        en_pdf,
        zh_pdf,
        chunks,
        task_dir=task_dir,
        pairs=pairs,
        source_root=source_root,
        with_sentmap=False,
    )
    return seqpos


def _sha256_file(path: Path) -> str:
    """流式计算文件 sha256 十六进制摘要；不可读返回空串。"""
    try:
        return sha256_file(path)
    except OSError:
        return ""


def _load_dual_dict(
    dual_path: Path, dual: dict[str, Any] | None
) -> dict[str, Any] | None:
    if dual is not None:
        return dual
    try:
        loaded = json.loads(dual_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _read_align_cache(
    cache_path: Path,
    sentmap_path: Path,
    fingerprint: dict[str, Any],
) -> BuildAlignResult | None:
    try:
        if not cache_path.is_file():
            return None
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(cached, dict)
        or cached.get("fingerprint") != fingerprint
        or not isinstance(cached.get("seqpos"), dict)
    ):
        return None
    sm_sha = cached.get("sentmap_sha256")
    if isinstance(sm_sha, str) and sm_sha:
        # 校验 sentmap.json 实体文件存在且摘要一致，防止截断/损坏文件继续命中缓存
        if not sentmap_path.is_file() or _sha256_file(sentmap_path) != sm_sha:
            return None
        return BuildAlignResult(
            seqpos=cached["seqpos"],
            sentmap_sha256=sm_sha,
            sentmap_path=sentmap_path,
        )
    return BuildAlignResult(seqpos=cached["seqpos"])


def _build_fingerprint(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    *,
    loaded_dual: dict[str, Any] | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> dict[str, Any]:
    """构造 ``seqpos.json`` 缓存指纹；``known_shas`` 非空时跳过重复磁盘哈希。"""
    k_en, k_zh, k_dual = known_shas if known_shas is not None else (None, None, None)
    en_sha = k_en if isinstance(k_en, str) and k_en else _sha256_file(en_pdf)
    zh_sha = k_zh if isinstance(k_zh, str) and k_zh else _sha256_file(zh_pdf)
    if isinstance(k_dual, str) and k_dual:
        dual_sha = k_dual
    elif dual_path.is_file():
        dual_sha = _sha256_file(dual_path)
    elif loaded_dual is not None:
        dual_sha = hashlib.sha256(
            json.dumps(loaded_dual, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
    else:
        dual_sha = ""
    return {
        "v": SEQPOS_CACHE_VERSION,
        "en_sha256": en_sha,
        "zh_sha256": zh_sha,
        "dual_sha256": dual_sha,
        # 安装几何提取器后必须重算，旧的仅段落缓存没有句子坐标。
        "geometry": importlib.util.find_spec("pymupdf") is not None,
    }


def sentmap_absent_in_fresh_cache(
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> bool:
    """``seqpos.json`` 指纹匹配且明确无 ``sentmap_sha256``（如原生 ``tlxs.*`` 构建）时返回 ``True``。"""
    try:
        if not cache_path.is_file():
            return False
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(cached, dict) or not isinstance(cached.get("seqpos"), dict):
        return False
    if cached.get("sentmap_sha256") or cached.get("sentmap_skipped") != "native_tlxs":
        return False
    fp = _build_fingerprint(en_pdf, zh_pdf, dual_path, known_shas=known_shas)
    if not (fp["en_sha256"] and fp["zh_sha256"] and fp["dual_sha256"]):
        return False
    return cached.get("fingerprint") == fp


def _write_align_cache(  # noqa: PLR0913 -- 双产物落盘参数显式传入
    cache_path: Path,
    sentmap_path: Path,
    fingerprint: dict[str, Any],
    seqpos: dict[str, Any],
    sentmap: dict[str, Any] | None,
    *,
    native_skipped: bool,
) -> BuildAlignResult:
    sentmap_sha: str | None = None
    out_sm_path: Path | None = None
    if sentmap is not None:
        try:
            atomic_json(sentmap_path, sentmap, compact=True)
            sha = _sha256_file(sentmap_path)
            if sha:
                sentmap_sha = sha
                out_sm_path = sentmap_path
        except OSError as exc:
            log.debug("sentmap: cache write failed: %s", exc)

    cache_payload: dict[str, Any] = {
        "v": SEQPOS_CACHE_VERSION,
        "fingerprint": fingerprint,
        "seqpos": seqpos,
    }
    if sentmap_sha:
        cache_payload["sentmap_sha256"] = sentmap_sha
    elif native_skipped:
        cache_payload["sentmap_skipped"] = "native_tlxs"
    try:
        atomic_json(cache_path, cache_payload, compact=True)
    except OSError as exc:
        log.debug("seqpos: cache write failed: %s", exc)
    return BuildAlignResult(
        seqpos=seqpos,
        sentmap_sha256=sentmap_sha,
        sentmap_path=out_sm_path,
    )


def align_for_build(  # noqa: PLR0913 -- 指纹校验与双产物原子落盘同流，显式路径契约签名
    en_pdf: Path,
    zh_pdf: Path,
    dual_path: Path,
    cache_path: Path,
    *,
    dual: dict[str, Any] | None = None,
    source_root: Path | None = None,
    known_shas: tuple[str | None, str | None, str | None] | None = None,
) -> BuildAlignResult | None:
    """懒算并缓存 ``seqpos.json``（原生 ``tlxs.*`` 零 ``pymupdf``，非原生单遍产出 ``sentmap.json``）。

    ``known_shas`` 可传入已计算的 ``(en_sha, zh_sha, dual_sha)`` 跳过重复磁盘哈希；
    当 ``seqpos.json`` 指纹命中但引用的 ``sentmap.json`` 缺失时自动重算补齐。
    """
    loaded_dual = _load_dual_dict(dual_path, dual)
    chunks = loaded_dual.get("chunks") if loaded_dual is not None else None
    if (
        loaded_dual is None
        or not isinstance(chunks, list)
        or not chunks
        or not en_pdf.is_file()
        or not zh_pdf.is_file()
    ):
        return None
    fingerprint = _build_fingerprint(
        en_pdf, zh_pdf, dual_path, loaded_dual=loaded_dual, known_shas=known_shas
    )
    sentmap_path = cache_path.with_name(_SENTMAP)
    if (hit := _read_align_cache(cache_path, sentmap_path, fingerprint)) is not None:
        return hit
    al = loaded_dual.get("alignment")
    pairs = al.get("pairs") if isinstance(al, dict) else None
    en_dests = _read_pdf_tlxs(en_pdf)
    zh_dests = _read_pdf_tlxs(zh_pdf) if en_dests else {}
    native_skipped = False
    try:
        if _native_tlxs_covered(en_dests, zh_dests, chunks):
            seqpos = _seqpos_from_tlxs(en_dests, zh_dests, chunks)
            sentmap: dict[str, Any] | None = None
            native_skipped = True
        else:
            seqpos, sentmap = _compute_alignment(
                en_pdf,
                zh_pdf,
                chunks,
                source_root=source_root,
                pairs=pairs,
                with_sentmap=True,
            )
    except Exception as exc:  # noqa: BLE001 -- 对位失败降级不炸 reader
        log.warning("seqpos: compute failed for %s: %s", cache_path.parent.name, exc)
        return None
    return _write_align_cache(
        cache_path,
        sentmap_path,
        fingerprint,
        seqpos,
        sentmap,
        native_skipped=native_skipped,
    )
