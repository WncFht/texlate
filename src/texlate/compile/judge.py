r"""clean 判定三件套（docs/spec/compile.md，判据非修复）：

    clean = ① 有 pdf
          ∧ ② `!`≤3 且首错非 missing_*/undefined_cs
          ∧ ③ log warning 扫描零命中（Invalid UTF-8 byte——限工程文件
               产生者，系统 texmf/bundle 件降 notes 观察项 /
               Missing character.*U+FFFD / tectonic `File.*not found` 降级行 /
               missing_graphic 红线）
          ∧ ④ 中文实际渲染检查（`expect_cjk` 时）

    partial = 有 pdf 但 dirty；fail = 无 pdf / 超时 / 引擎缺失。

铁律"出 PDF ≠ 成功"（docs/spec/compile.md）：2501.14787 在 1519 个 `!` 错误下照样吐
1MB pdf；hep-th 出 8 页 PDF 但 0 中文字节——校验必须独立于编译。

中文渲染检查选 **pdftotext**（poppler，子进程边界）：
- PyMuPDF 是 AGPL——只能走 sidecar 进程边界，为一次计数引它进来不划算；
- pypdf 是 BSD 但对 Identity-H/Adobe-GB1 无 ToUnicode 的 CJK 字体抽取不可靠
  （正是 embed_cjk_mappings 要修的场景）；
- pdftotext 零依赖、GPL 二进制走子进程不染库、对 CID 字体抽取最稳。
pdftotext 缺席时降级为 log 判据：`Missing character:` 计数==0。
"""

from __future__ import annotations

import contextlib
import re
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from texlate.core.diagnostic import (
    REDLINES_BY_ID,
    name_pattern,
)
from texlate.core.sandbox import (
    find_tool,
    run_process,
)
from texlate.core.texlog import misschar_sweep_hits
from texlate.core.texscan import (
    CITE_FAMILY_RE,
    CMD_BOUNDARY,
    live_tex,
)
from texlate.core.text import CJK_RX

from .engine import CompRes, _driver_fatal, classify_error

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from texlate.core.diagnostic import LayerSpec

#: `!` 错误容忍上限（docs/spec/compile.md）。
CLEAN_ERR_MAX = 3

#: 首错命中这些类别 → 即使有 pdf 也判 dirty（出 pdf ≠ 内容完整）。
DIRTY_FIRST_CATEGORIES = {
    "missing_file",
    "missing_tfm",
    "missing_pfb",
    "missing_graphic",
    "fontspec_missing",
    "undefined_cs",
    "ps_image",
    "latex209",
}

#: CJK 渲染下限：译文 PDF 至少这么多 CJK 字符才算"中文真的渲染了"。
CJK_MIN_CHARS = 20

#: CJK 计数面单源在 ``texlate.textutil.CJK_RX``（扩 A+ 基本 + 兼容 + 〇 + 扩 B~F）。
_CJK_RE = CJK_RX


@dataclass
class Verdict:
    """`judge` 产物：终态 + 判据明细（落盘可审计）。"""

    status: str  # "clean" | "partial" | "fail"
    reasons: list[str] = field(default_factory=list)  # dirty/fail 判据
    notes: list[str] = field(default_factory=list)  # 信息性记录（不污染 status）
    n_errors: int = 0
    category: str | None = None
    payload: str | None = None
    #: 逐错误行 cat 构成（``res.log.errors`` 全量分类计数）——首错 cat
    #: 遮 bulk 的纠偏原料（quant-ph/9703040:110 错中 108 syntax
    #: 而 category=illegal_unit）；标记聚合取众数用。
    error_cats: dict[str, int] = field(default_factory=dict)
    #: cat → 首见 payload（``error_cats`` 同键子集，仅非空 payload 收录）。
    error_pay: dict[str, str] = field(default_factory=dict)
    cjk_chars: int = -1  # -1 = 未测
    dead_chars: int = -1  # 抽取层 U+FFFD 计数（死字形面），-1 = 未测
    missing_chars: int = 0
    warnings_hit: list[str] = field(default_factory=list)


def pdf_text_stats(pdf: Path, *, timeout: float = 60) -> tuple[int, int] | None:
    """``pdftotext`` 抽全文一趟出 ``(CJK 字符数，U+FFFD 死字形数)``；缺席/失败 → None。

    死文本层信号（c32920 实证：fontspec 套件内核 skew → CJK 字体永不配 →
    抽取层 12741 个 U+FFFD / 0 个真 CJK）：pdftotext 把 notdef/无
    ToUnicode 字形归一成 U+FFFD——``Missing character`` 告警计数够不到
    的「字形在但映射死」形态（Identity-H 断 CMap）也由这一面曝。

    ``merge_stderr=False``：poppler ``Syntax Warning`` 告警行并入 stdout
    会落在多字节 UTF-8 序列中间（t_e9fbf860 实证：17 条 EMC 告警劈出
    21 个假 U+FFFD、抽取全净的交付件被误判 partial）——stderr 分离让
    计数只反映抽取文本本身。
    """
    tool = find_tool("pdftotext")
    if tool is None or not pdf.is_file():
        return None
    rc, out, _, to = run_process(
        [tool, "-enc", "UTF-8", str(pdf), "-"],
        cwd=pdf.parent,
        env={},
        timeout=timeout,
        merge_stderr=False,
    )
    if to or rc != 0:
        return None
    return len(_CJK_RE.findall(out)), out.count("\ufffd")


def pdf_cjk_chars(pdf: Path, *, timeout: float = 60) -> int:
    """用 pdftotext 抽全文计 CJK 字符数；pdftotext 缺席/失败返回 -1。"""
    st = pdf_text_stats(pdf, timeout=timeout)
    return -1 if st is None else st[0]


#: 门控缺字形计数：排除 `in font nullfont`——试排/测量盒吞字是良性
#: （37 纯 nullfont 格零 CJK 实证见 bench/results/nullfont-scout-2026-09-17/）。
#: 两 pattern + reason 词干单源在 ``texlate.redlines``（★2，与 engine
#: missing_chars/rules missing_char/logattr missing_glyph 同概念行）。
_MISSCHAR_GATE = name_pattern(REDLINES_BY_ID["missing_char"].judge)
_MISSCHAR_NULLFONT = name_pattern(REDLINES_BY_ID["missing_char_nullfont"].judge)
_MISSCHAR_GATE_RX = re.compile(_MISSCHAR_GATE[1])
_MISSCHAR_NULLFONT_RX = re.compile(_MISSCHAR_NULLFONT[1])
#: C0 测量扫掠豁免 notes 词干——pattern=None 的算法型登记行，只取 name
#: （判定在 ``texlog.misschar_sweep_hits``，picinpar ``\computeilg`` 类）。
# ``missing_char_sweep`` 登记行恒有 judge 位（pattern=None 的算法型行也
# 带 name）——cast 只向 ty 声明登记契约，None 时 .name 照旧 AttributeError。
_MISSCHAR_SWEEP = cast("LayerSpec", REDLINES_BY_ID["missing_char_sweep"].judge).name

#: thm-restate ``restatable`` 观察探针（``restatable_loss`` 行，单源
#: ``texlate.redlines``）：包加载痕迹 → notes。env-name 参被译 → 存体
#: ``\csname #2\endcsname`` 打未定义 env 名 → ``\csname`` 自动 \relax
#: **零消息**（silentthm 车道实证 ``{定理}{main}``：0 个 ``!`` 行、定理头
#: 静默丢、body 照排）——log 面无事件可挂，presence 是 log 侧最大诚实信号。
_THM_RESTATE = name_pattern(REDLINES_BY_ID["restatable_loss"].judge)
_THM_RESTATE_RX = re.compile(_THM_RESTATE[1])
#: vtex 源面判定信号（source 介质，不入 registry——judge LayerSpec 语义是
#: log regex）：``\begin{restatable}[?]{env}{cskey}`` 双机位参（env 名 +
#: csname 键）非 ASCII ≈ 参被译文污染=静默丢失真条件（纸真 CJK env 名
#: 合法 → note 不判红）。cskey 缺席的退化头仍收 env 参。
_RESTATABLE_HDR_RX = re.compile(
    r"\\begin\s*\{restatable\*?\}\s*(?:\[[^\]]*\])?\s*"
    r"\{([^{}]*)\}(?:\s*\{([^{}]*)\})?"
)
_HDR_NONASCII_RX = re.compile(r"[^\x00-\x7f]")

#: doc 级机位参数审计面（``_machine_slot_probe`` 消费）：逐 ``*.tex`` 在
#: ``mask_tex`` 视图上匹配机位实参——注释/verbatim/死区同形 token 非活
#: 机位（参定位在原文字节偏移上，报文回切原文）。每行 ``(kind, rx)``，
#: rx 捕获组全为机位实参候选（任一组非 ASCII 即记 note）。可选位一律先
#: 被 ``\[...\]``/``\*?`` 吃掉不命中；``\section{中文}`` 等文位结构上就
#: 不在此表。ph_map 字节同一性靠构造保住，本表盯的活口是未标机参进
#: ``[[CHUNK_n]]`` zh 面——restatable env 参被译（``\csname<undef>
#: \endcsname``→``\relax`` 零 ``!`` 行）是实证锚点。
_MACHINE_SLOT_RXS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # \begin/\end env 名
    ("env", re.compile(r"\\(?:begin|end)\s*\{([^{}\n]*)\}")),
    # \begin{restatable}[?]{env}{cskey} 双机位参
    ("restatable", _RESTATABLE_HDR_RX),
    # \label/\ref/\eqref/\pageref/\autoref 键（star 形同收）
    (
        "ref",
        re.compile(r"\\(?:label|ref|eqref|pageref|autoref)\*?\s*\{([^{}\n]*)\}"),
    ),
    # \bibliography/\addbibresource 文献路径
    (
        "bib",
        re.compile(
            r"\\(?:bibliography|addbibresource)\s*"
            r"(?:\[[^\]\n]*\]\s*)?\{([^{}\n]*)\}"
        ),
    ),
    # \csname...\endcsname 体（跨行体 DOTALL）
    (
        "csname",
        re.compile(r"\\csname" + CMD_BOUNDARY + r"\s*(.*?)\\endcsname", re.DOTALL),
    ),
    # \include/\includegraphics 必填路径（可选位排除）
    (
        "path",
        re.compile(
            r"\\(?:include|includegraphics)\*?\s*"
            r"(?:\[[^\]\n]*\]\s*)*\{([^{}\n]*)\}"
        ),
    ),
    # \input 三形态：花括号/引号/裸 token（\inputlineno 系被 CMD_BOUNDARY 挡）
    (
        "input",
        re.compile(
            r"\\input"
            + CMD_BOUNDARY
            + r"\s*(?:\{([^{}\n]*)\}|\"([^\"\n]*)\"|([^\s{}%\\]+))"
        ),
    ),
)
#: 机位审计 note 封顶——防巨型工程 notes 刷屏。
_MACHINE_SLOT_MAX = 20


def _gate_and_sweep(log_text: str) -> tuple[int, int]:
    """缺字门控命中数与 C0 扫掠豁免量一趟出 → ``(净缺字，扫掠)``。

    扫掠 ⊆ 门控域（nullfont 窗口语义在 ``redlines._MISSCHAR_WINDOW``
    单源，``misschar_sweep_hits`` 跳过同窗口的 nullfont 行）——零门控
    命中蕴涵零扫掠，主导的无缺字路径省掉 ``misschar_sweep_hits`` 的
    全文折行拼回 + 逐消息解析。
    """
    gate = len(_MISSCHAR_GATE_RX.findall(log_text))
    if not gate:
        return 0, 0
    sweep = misschar_sweep_hits(log_text)
    return gate - sweep, sweep


def count_missing_chars(log_text: str) -> int:
    r"""统计 log 里 `Missing character` 行数（缺字形告警=中文静默丢失信号）。

    `in font nullfont` 命中不计入——良性试排吞字非正文丢字；同字体
    ≥25 条严格升序 C0+DEL 缺字消息属测量盒扫掠（``misschar_sweep_hits``，
    picinpar ``\computeilg`` tcl=0..127 逐码位试排丢盒），亦不计入。
    """
    return _gate_and_sweep(log_text)[0]


def _missing_char_check(v: Verdict, full_log: str, *, expect_cjk: bool) -> None:
    """缺字形门控计数（nullfont/扫掠双豁免）+ 良性命中进 notes 观察项。"""
    v.missing_chars, sweep = _gate_and_sweep(full_log)
    nf_misses = len(_MISSCHAR_NULLFONT_RX.findall(full_log))
    if nf_misses:
        v.notes.append(f"{_MISSCHAR_NULLFONT[0]}×{nf_misses}")
    if sweep:
        v.notes.append(f"{_MISSCHAR_SWEEP}×{sweep}")
    if expect_cjk and v.missing_chars > 0:
        v.reasons.append(f"{_MISSCHAR_GATE[0]}×{v.missing_chars}")


def _thm_restate_probe(v: Verdict, full_log: str) -> None:
    """thm-restate 观察项：包加载痕迹记 note；参审计并入 ``_machine_slot_probe``。"""
    if _THM_RESTATE_RX.search(full_log):
        v.notes.append(_THM_RESTATE[0])


#: 引擎 ``\end`` 前致命中止标记（10-taxonomy ``emergency`` 同词素）——
#: 截断残件 pdf 照样印 ``Output written``（deadgate 车道截断 repro 实
#: 测：``\input`` 缺件 → Emergency stop → ``Output written (1 page)``），
#: 「出完/出半截」唯一可靠分界是这个标记本体。``makes \d+ errors`` =
#: errorlimit 硬顶中止（web2c 缺省 100 错强停，e116 实证：error 级联
#: 顶满即停、无 Emergency stop 词素、pdf 截在死点）。
_DIED_MID_DOC_RX = re.compile(
    r"Emergency stop|cannot \\read|Fatal error|job aborted|makes \d+ errors"
)


def log_died_mid_doc(full_log: str) -> str | None:
    """Log 全文查致命中止标记 → 命中词素/None。

    judge 探针与 worker en 臂收编闸的单源（en 臂不走 judge，直查本函数）。
    """
    m = _DIED_MID_DOC_RX.search(full_log)
    return m.group(0) if m else None


def _died_probe(v: Verdict, res: CompRes, full_log: str) -> None:
    """引擎死在中途 → 出半截 pdf 判红理由。

    ``has_pdf`` 臂才调——无 pdf 时早退路径已按 no_pdf/timeout 归 fail，
    标记是冗余证据。
    """
    if not res.has_pdf:
        return
    if hit := log_died_mid_doc(full_log):
        v.reasons.append("died_mid_doc")
        v.notes.append(f"died:{hit}")


def _iter_slot_groups(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> Iterator[tuple[str, re.Match[str], int]]:
    """活视图上逐 ``(kind, rx)`` 命中 → ``(kind, match, 组号)`` 三元组流。

    只产非 None 捕获组；match 锚在 ``live_tex`` 等长视图上——消费端按
    ``m.start(i)/m.end(i)`` 回切 ``src`` 取原文字节、按 ``m.group(i)``
    取遮盖面文本做判定。``_slot_scan``/``_slot_args``/
    ``fixloop.builtins.slotrev._slot_spans`` 三路组迭代同形，只差
    yield 映射（非 ASCII 过滤 / 全组入列 / 保 offset）。
    """
    view = live_tex(src)
    for kind, rx in rxs:
        for m in rx.finditer(view):
            for i, g in enumerate(m.groups(), start=1):
                if g is not None:
                    yield kind, m, i


def _slot_scan(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> list[tuple[str, str]]:
    """单文件源文机位命中 → ``(kind, arg)`` 序对（遮盖视图 + 死尾截断）。"""
    hits: list[tuple[str, str]] = []
    seen: re.Match[str] | None = None  # 已记命中的 match——每 match 只收首个非 ASCII 组
    for kind, m, i in _iter_slot_groups(src, rxs):
        if m is not seen and _HDR_NONASCII_RX.search(m.group(i)):
            hits.append((kind, src[m.start(i) : m.end(i)]))
            seen = m
    return hits


def machine_slot_audit(workdir: Path) -> list[str]:
    r"""机位审计独立入口：``workdir`` 下 ``.tex/.ltx`` 源机位实参非 ASCII → note 串。

    judge() 内 ``_machine_slot_probe`` 只兜 has_pdf 路径——编译挂死早退
    时本函数仍给 splice 后调用面（e2e ``_translate_tree``/worker splice/
    ``repair._resplice``）留污染证据。note 形与探针同：
    ``machine_slot_nonascii:<kind>:<file>:<arg>`` + ``capped`` 截断标记
    （确有丢弃才挂——恰好满额不虚报）。
    """
    rxs = (*_MACHINE_SLOT_RXS, ("cite", CITE_FAMILY_RE))
    # ``_iter_files``/``_read_tex`` 一单源收三面：``.ltx``/``.TEX`` 后缀覆盖、
    # ``decode_tex`` 判定读件（原 ``read_text(errors=…)`` 吃 locale 默认编码
    # 且照扫 tar 伪装件）、``os.walk`` 不跟目录软链（rglob 跟链且无环检测）。
    from .mainfile import _MAIN_TEX_SUFFIXES  # noqa: PLC0415 -- 循环，惰载
    from .normalize import _iter_files, _read_tex  # noqa: PLC0415 -- 循环，惰载

    hits: list[str] = []
    for tex in sorted(_iter_files(workdir, _MAIN_TEX_SUFFIXES)):
        src = _read_tex(tex)
        if src is None:
            continue
        hits.extend(
            f"machine_slot_nonascii:{kind}:{tex.name}:{arg!r}"
            for kind, arg in _slot_scan(src, rxs)
        )
        if len(hits) >= _MACHINE_SLOT_MAX:
            break
    notes = hits[:_MACHINE_SLOT_MAX]
    if len(hits) > _MACHINE_SLOT_MAX:
        notes.append(f"machine_slot_nonascii:capped@{_MACHINE_SLOT_MAX}")
    return notes


def _machine_slot_probe(v: Verdict, res: CompRes) -> None:
    r"""Doc 级机位审计：workdir ``*.tex`` 机位实参非 ASCII → note 观察项。

    未标机位参进 zh chunk 面=静默丢失真条件（``\label{中文}`` 断链、
    ``\cite{中文}`` undefined citation、restatable env 参 ``\relax``
    零 ``!`` 行），但纸真 CJK env 名/label 合法 → 只记 note 不判红。
    本体在 ``machine_slot_audit``（splice 后调用面复用同一扫描）。
    """
    if res.workdir is not None:
        v.notes.extend(machine_slot_audit(res.workdir))


def _full_log_text(res: CompRes, log_text: str) -> str:
    """Judge 用 log 全文：实参优先，缺席回退 log_path 读盘。"""
    if log_text:
        return log_text
    if res.log_path and res.log_path.exists():
        try:
            return res.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    return ""


def _log_probes(v: Verdict, res: CompRes, full_log: str, *, expect_cjk: bool) -> None:
    """log/源面观察探针束：缺字形门控 + thm-restate 包在场 note + 机位审计 + 截断闸。"""
    _missing_char_check(v, full_log, expect_cjk=expect_cjk)
    _thm_restate_probe(v, full_log)
    _machine_slot_probe(v, res)
    _died_probe(v, res, full_log)


def _signal_attribution(res: CompRes) -> int | None:
    """引擎被杀的信号号（无则 None）。

    ``killed_signal`` 覆盖任一 pass（res.rc 只记末 pass，mid-loop 死亡会被
    掩盖——2211.13013 实证）；``rc<0`` 兜底手工构造的 CompRes。
    """
    if res.killed_signal is not None:
        return res.killed_signal
    if res.rc is not None and res.rc < 0:
        return -res.rc
    return None


#: 抽取层 U+FFFD 死字形判红下限——合法译文几乎不产 FFFD（作者手输
#: 入稿是孤例），死层实证动辄万级；20 留足噪声带宽不误报。
DEAD_GLYPH_MIN = 20


def _post_embed_text_stats(pdf: Path) -> tuple[int, int] | None:
    """交付态复测：``embed_cjk_mappings`` 打临时副本再抽一趟 → ``(CJK, U+FFFD)``。

    判据口径对齐交付件——GB1 无 ToUnicode 是交付链末端例行补救的形态
    （worker ``_embed_tounicode``/e2e ``tounicode_fonts``/retranslate
    同件恒注），raw 抽取出的死字形里注得活的部分非内容缺陷；c32920
    型真死层注不活，复测后照旧计红。副本失败 → None → 按原始测量判。
    """
    try:
        from .cjkmap import embed_cjk_mappings  # noqa: PLC0415 -- 冷路径惰载
    except ImportError:
        return None
    tmp: Path | None = None
    try:
        from pathlib import Path  # noqa: PLC0415 -- 同上冷路径惰载

        # 副本落 pdf 同目录而非系统 /tmp——同文件系统同配额域，
        # /tmp tmpfs 的 EDQUOT 与跨盘 copyfile 都不沾边
        with tempfile.NamedTemporaryFile(
            suffix=".pdf", dir=pdf.parent, delete=False
        ) as fh:
            tmp = Path(fh.name)
        shutil.copyfile(pdf, tmp)
        embed_cjk_mappings(tmp)
        return pdf_text_stats(tmp)
    except Exception:  # noqa: BLE001 -- 复测是增强件，失败按原始测量判
        return None
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()


def _cjk_render_check(v: Verdict, res: CompRes) -> None:
    """中文渲染检查（expect_cjk 时）：pdftotext 一趟出 CJK+ 死字形，缺席降级 log 判据。"""
    st = pdf_text_stats(res.pdf) if res.pdf else None
    cjk = -1 if st is None else st[0]
    dead = -1 if st is None else st[1]
    if (
        st is not None
        and res.pdf is not None
        and (dead >= DEAD_GLYPH_MIN or cjk < CJK_MIN_CHARS)
    ):
        st2 = _post_embed_text_stats(res.pdf)
        if st2 is not None and st2 != st:
            v.notes.append(
                f"tounicode_embed:cjk {st[0]}→{st2[0]},ufffd {st[1]}→{st2[1]}"
            )
            cjk, dead = st2
    v.cjk_chars = cjk
    if dead >= 0:
        v.dead_chars = dead
        # 部分死层（Identity-H 断 CMap/字体子集缺 glyph 抽取成 FFFD）：
        # 视觉在但复制/搜索/对位锚全死——cjk>0 逃过 tofu 否决，此门补判。
        if dead >= DEAD_GLYPH_MIN:
            v.reasons.append(f"dead_glyphs:ufffd×{dead}")
    if cjk == 0:
        # hep-th 教训：8 页 PDF、0 中文字节——全线最坏静默失败。
        v.reasons.append("cjk_chars=0")
    elif 0 < cjk < CJK_MIN_CHARS:
        v.reasons.append(f"cjk_chars<{CJK_MIN_CHARS} ({cjk})")
    elif cjk < 0:
        # pdftotext 缺席：降级判据 = log Missing character 计数。
        # 无负信号不判 dirty（工具缺席是环境限制，不是文档问题）。
        if v.missing_chars > 0:
            v.reasons.append("cjk_unverified+missing_chars")
        else:
            v.notes.append("cjk_unverified(pdftotext absent)")


def _error_composition(
    v: Verdict, res: CompRes, first_cat: str | None, first_pay: str | None
) -> None:
    """逐错误行分类 → ``v.error_cats`` 构成 + ``v.error_pay`` 首见 payload。

    首错复用 ``(first_cat, first_pay)`` 权威对（带 ctx/tail 分类更准）；
    其余行裸行分类——只能靠 ctx 命中的类别会落 ``other``，构成仍忠实。
    """
    if not res.log.errors:
        return
    cats: dict[str, int] = {}
    pays: dict[str, str] = {}
    for i, ln in enumerate(res.log.errors):
        cat, pay = (
            (first_cat, first_pay)
            if i == 0
            else classify_error(ln, None, "", timed_out=False)
        )
        if not cat or cat == "clean":
            cat = "other"
        cats[cat] = cats.get(cat, 0) + 1
        if pay and cat not in pays:
            pays[cat] = str(pay)
    v.error_cats = cats
    v.error_pay = pays


def _timeout_verdict(v: Verdict, res: CompRes, log_text: str) -> Verdict:
    """超时/截杀编译的早退判定：fail + category 细分（runaway_output/timeout）。

    活哨截杀留有行程内原因（``CompRes.sentry_reason`` 显式字段，或未经
    归位的 str 形 ``timed_out``）——记录值优先于文本重扫：截断窗口数
    不出全程标记密度（1003.2165 实证误归泛 timeout）。无记录原因退回
    文本证据：全量 .log（页洪标记只在全文计数够得着
    ``_RUNAWAY_PAGE_MAX``）+ stdout_tail 兜底窗。
    """
    v.reasons.append("timeout")
    sentry_reason = getattr(res, "sentry_reason", None)
    if sentry_reason is None and isinstance(res.timed_out, str):
        sentry_reason = res.timed_out
    if sentry_reason is not None:
        v.notes.append(f"sentry:{sentry_reason}")
        v.category = "runaway_output"
        if res.log.errors:
            # 洪前已分类错误构成落 error_cats/error_pay——runaway_output
            # 不再遮蔽底层可修机理（killsem2:2311.04163 洪是上游
            # undefined_cs 的下游症状，机理只在 error_* 字段可见）。
            fcat, fpay = classify_error(
                res.log.first_error,
                res.log.error_ctx,
                res.log.tail,
                timed_out=False,
            )
            _error_composition(v, res, fcat, fpay)
        return v
    # 超时编译细分 category（taxonomy 单源）：\output 期 Overfull \vbox
    # 刷屏 → runaway_output（输出例程暴走），否则泛 timeout——triage/
    # 账本据 category 分流（gr-qc/0104075:73,595 页暴走烧满预算）。
    cat, _pay = classify_error(
        res.log.first_error,
        res.log.error_ctx,
        res.log.tail,
        timed_out=True,
    )
    if cat == "timeout":
        from texlate.compile.logparse import (  # noqa: PLC0415  # 冷路径惰载
            _is_runaway_output,
        )

        blob = _full_log_text(res, log_text)
        if _is_runaway_output(blob) or _is_runaway_output(res.stdout_tail):
            cat = "runaway_output"
    v.category = cat
    return v


def judge(  # noqa: C901, PLR0912 — 判定树逐支平铺（tofu 否决为末位支）
    res: CompRes,
    *,
    expect_cjk: bool = False,
    log_text: str = "",
    baseline_pdf_bytes: int | None = None,
) -> Verdict:
    """CompRes → 终态判定。`expect_cjk` 打开中文渲染检查（zh 条件必开）。

    `log_text`：调用方若已读 log 全文可传入；否则读 res.log_path
    （Missing character 计数需要全文，parse_log 只留了结构化字段）。
    `baseline_pdf_bytes`：调用方持有的基线字节数（fixloop 逐轮峰值∪入口
    快照）——缺席时 Guard B 内容腰斩闸不启用，standalone 调用面不变。
    """
    v = Verdict(status="fail", n_errors=res.log.n_errors)
    v.warnings_hit = list(res.log.warnings_hit)
    if res.timed_out:
        return _timeout_verdict(v, res, log_text)
    # 引擎被信号杀死：死进程产出不可信，有 pdf 也判 dirty，
    # 并把真凶写进 reasons/notes（截断 aux 的下游症状不再顶包归因）。
    sig = _signal_attribution(res)
    if sig is not None:
        v.notes.append(f"engine_killed:SIG{sig}")
        v.reasons.append(f"killed_by_signal:{sig}")
    # 下游驱动 fatal = killed 否决够不到的第二形态：``*: fatal:`` 只走
    # 合并 stdout 不进 .log，xelatex rc=1 非信号退出 → .log 零 `!` 错
    # 照出残 pdf（1907.00277 xdvipdfmx ``pdf_link_obj`` fatal + 908KB
    # 残 pdf 曾判 clean）。驱动死产出未证，与信号杀同一否决语义。
    fatal = _driver_fatal(res)
    if fatal is not None:
        v.reasons.append(f"driver_fatal:{fatal}")
    if not res.has_pdf:
        v.reasons.append("no_pdf")
        cat, pay = classify_error(
            res.log.first_error,
            res.log.error_ctx,
            res.log.tail,
            timed_out=res.timed_out,
        )
        # 无 log 可分类（引擎缺席/启动失败）时 classify 返回 "clean"——
        # 与 status=fail 矛盾，账本归 "other"；驱动 fatal 在场时它是
        # 无 pdf 的近因，归因优先于笼统 other。
        v.category, v.payload = ("other", None) if cat == "clean" else (cat, pay)
        if fatal is not None and v.category in (None, "other"):
            v.category = "driver_fatal"
        _error_composition(v, res, v.category, v.payload)
        return v

    # —— 有 pdf：进入 clean/partial 分界判定 ——
    cat, pay = classify_error(
        res.log.first_error,
        res.log.error_ctx,
        res.log.tail,
        timed_out=res.timed_out,
    )
    v.category, v.payload = cat, pay
    if fatal is not None and cat in (None, "clean", "other"):
        v.category = "driver_fatal"
    _error_composition(v, res, cat, pay)

    if res.log.n_errors > CLEAN_ERR_MAX:
        v.reasons.append(f"errors>{CLEAN_ERR_MAX} ({res.log.n_errors})")
    # Guard A (adjudication #10): halt_on_error 截断 log——n_errors 是下界
    # 非测量值，证不了 errors≤CLEAN_ERR_MAX; 测量缺陷非内容缺陷但同否 clean。
    if getattr(res, "log_truncated", False):
        v.reasons.append("log_truncated")
    # 出货闸 (qc-impl 批二，2026-09-28): 输入未吃活到 \end{document}——残尾/顶层
    # \endinput 截停的 pdf 腰斩出货，best_effort 下无 error 可计。
    if getattr(res, "input_truncated", False):
        v.reasons.append("input_truncated")
    # Guard B: 供了 baseline 时终产物腰斩 <50% 记内容回归——0 错编译同样
    # 可丢内容 (误删附录类), clean 不豁免。
    if baseline_pdf_bytes and res.pdf_bytes < baseline_pdf_bytes * 0.5:
        v.reasons.append(f"content_regressed:{res.pdf_bytes / baseline_pdf_bytes:.3f}")
    if cat in DIRTY_FIRST_CATEGORIES:
        v.reasons.append(f"first_error={cat}:{pay}")
    v.reasons.extend(f"warn:{hit}" for hit in res.log.warnings_hit)
    # 系统 texmf/bundle 件产生的红线（老 CTAN 包自带坏字节）——观察项
    # 留痕不阻断 clean（fixer-utf8 归因：96% invalid_utf8 属此类）。
    v.notes.extend(f"sys_warn:{hit}" for hit in res.log.warnings_sys)

    _log_probes(v, res, _full_log_text(res, log_text), expect_cjk=expect_cjk)

    if expect_cjk:
        _cjk_render_check(v, res)
        # tofu 否决：出 pdf 但 0 中文字节是 zh 臂最坏静默失败（hep-th 8 页
        # 英文残影；soak-2026-09-18 两格 \documentclass 藏一跳 \input 子件
        # 未注入同型）。partial 在账本仍计可交付、bench onfail 也不派
        # fixloop（_want_fix 只接 fail）——cjk_chars=0 必须落 fail。
        # cjk=-1（pdftotext 缺席）不可测不否决；expect_cjk=False 的 0-chunk
        # 编排壳 cjk_chars=0 是正确终态，到不了这层。
        if v.cjk_chars == 0:
            v.notes.append("tofu_veto")
            v.status = "fail"
            return v

    v.status = "clean" if not v.reasons else "partial"
    return v


# ------------------------------------------------------------------ 配对机位 diff

#: 逗号键表归一的机位类：``\cite{a,b}``↔``\cite{b,a}`` 键序重排合法，
#: ``\bibliography``/``\addbibresource`` 多文件表同理——按键多重集比对。
#: 其余类原子比对（``\ref{a,b}`` 合并即缺陷）。
_SLOT_KEYLIST_KINDS = frozenset({"cite", "bib"})


def _slot_args(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> list[tuple[str, str]]:
    r"""单文件源文机位实参全量命中 → ``(kind, arg)`` 序对。

    ``_slot_scan`` 同口径的 ``mask_tex`` 视图 + 死尾截断（迭代面在
    ``_iter_slot_groups``），但无非 ASCII 过滤、每 match 全部非 None
    捕获组各自入列（restatable 双参都收，``\\input`` 三形态只中一支）
    ——arg 按视图命中区间回切原文字节。
    """
    return [
        (kind, src[m.start(i) : m.end(i)]) for kind, m, i in _iter_slot_groups(src, rxs)
    ]


def _slot_arg_multiset(
    src: str, rxs: tuple[tuple[str, re.Pattern[str]], ...]
) -> Counter[tuple[str, str]]:
    """机位命中归一成 ``(kind, key)`` 多重集：keylist 类逗号拆键去空白。"""
    ms: Counter[tuple[str, str]] = Counter()
    for kind, arg in _slot_args(src, rxs):
        if kind in _SLOT_KEYLIST_KINDS:
            for raw in arg.split(","):
                key = raw.strip()
                if key:
                    ms[(kind, key)] += 1
        else:
            ms[(kind, arg)] += 1
    return ms


def paired_slot_diff(src_tex: str, zh_tex: str, rel: str) -> list[str]:
    r"""src/zh 机位实参配对 diff：splice 后逐文件对账 → note 串。

    ``res.vtex``（post-normalize 源，与落盘 src 字节同一）对 zh 重建文做
    ``(kind, arg)`` 多重集 diff——``src−zh`` 记 ``slot_arg_missing``（丢参/
    译参），``zh−src`` 记 ``slot_arg_extra``（幻影参：LLM 臆造 ``\cite`` →
    undefined citation 前兆）。cite/bib 逗号键表归一后比对；其余类原子。
    当前 chunk 面零机位 token 使本探针日常空转——价值在捕获下一个扫描
    缺口把机位参漏上 LLM 面（silentthm 事故类）+ 重建侧参字节腐烂。
    """
    rxs = (*_MACHINE_SLOT_RXS, ("cite", CITE_FAMILY_RE))
    src_ms = _slot_arg_multiset(src_tex, rxs)
    zh_ms = _slot_arg_multiset(zh_tex, rxs)
    notes = [
        f"slot_arg_missing:{kind}:{rel}:{arg!r}"
        for (kind, arg), n in sorted((src_ms - zh_ms).items())
        for _ in range(n)
    ]
    notes.extend(
        f"slot_arg_extra:{kind}:{rel}:{arg!r}"
        for (kind, arg), n in sorted((zh_ms - src_ms).items())
        for _ in range(n)
    )
    if len(notes) > _MACHINE_SLOT_MAX:
        notes = notes[:_MACHINE_SLOT_MAX]
        notes.append(f"slot_arg_missing:capped@{_MACHINE_SLOT_MAX}")
    return notes
