r"""L0 TeX 词法与结构扫描单源 —— 遮盖视图、文档声明、cite/bib 键与条件栈扫描。

整合自 ``mask`` / ``decls`` / ``cite`` / ``ifscan`` 四件套，保精确行为不变。
"""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

# ================================================================ mask


def _mask_comments(text: str) -> str:
    r"""``%`` 到行尾等长空格遮盖；``\`` 后随字符整体跳过。保位不保内容。"""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "%":
            j = i
            while j < n and text[j] not in "\r\n":
                out[j] = " "
                j += 1
            i = j
            continue
        i += 1
    return "".join(out)


# ---------------------------------------------------------------- 逐字/失活环境注册表

#: 逐字族环境基名（三处旧清单的并集）：内容按字面处理，不解析不手术不翻译。
_VERBATIM_BASE: Final = (
    "verbatim",
    "Verbatim",
    "BVerbatim",
    "LVerbatim",
    "lstlisting",
    "lstpython",
    "minted",
    "filecontents",
    "filecontents+",
    "filecontentsheader",
)
#: 逐字族环境全枚举（含 ``*`` 变体）。
VERBATIM_ENVS: Final = frozenset(
    e for base in _VERBATIM_BASE for e in (base, base + "*")
)
#: 失活环境（comment.sty）——内容对 TeX 不可见，遮盖口径同逐字。
DEAD_ENVS: Final = frozenset({"comment", "comment*"})

#: ``\begin{env}`` 识别：环境名需 ``re.escape``——名单含 ``*`` 字面，
#: 直接进 alternation 会把 ``verbatim*`` 解析成 ``verbat``+``im*``（旧实现即此 bug）。
_VERBATIM_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(" + "|".join(re.escape(e) for e in sorted(VERBATIM_ENVS)) + r")\}"
)
_DEAD_BEGIN_RX: Final = re.compile(
    r"\\begin\s*\{(" + "|".join(re.escape(e) for e in sorted(DEAD_ENVS)) + r")\}"
)
#: TeX 控制序列：`\word*` 或单个非字母字符（DOTALL 让 `\.` 能吃 `\`+换行）。
_COMMAND_RX: Final = re.compile(r"\\(?:[a-zA-Z@]+\*?|.)", re.DOTALL)
_INLINE_VERB_RX: Final = re.compile(r"\\(verb\*?|lstinline\*?)(?![A-Za-z@])")
#: ``\lstinline`` 的 ``[opt]`` 前缀段——前导空白只跳水平空白，不跨换行：
#: 跨行 ``\s*`` 会把二遍遮盖产生的空白当真实空白吃，桥到别的 ``\`` 上
#: 产出假 verb span，破坏 ``mask_tex`` 幂等。
_LSTINLINE_OPT_RX: Final = re.compile(r"[ \t]*(?:\[[^\]\n]*\][ \t]*)?")
_NL_RX: Final = re.compile(r"[\r\n]")


def _env_stop(text: str, env: str, pos: int, *, dead: bool) -> int:
    r"""从 pos 找 ``\end{env}``，返回其结束后 offset；找不到返回 len(text)。

    verbatim 族终结是**逐字 token 序列** ``\end{env}``（kernel ``\@xverbatim``
    定界字串 / listings 逐 ``\`` 探测 / filecontents 行内含即终）——行内
    出现即终，但 ``\end {env}`` 空白断序列真实 TeX 不终结。
    comment 族终结是**行锚定整行比对**（comment.sty ``\ifx`` 比行内容 ==
    ``\end{env}``）——行首空格是 catcode-12 字面符不匹配、行尾空格被输入
    层剥除故容许；行内 ``x\end{comment}`` 与 ``\end {comment}`` 均不终结。
    """
    # 锚定 pos 搜索零切片——env 集有界，re 内部编译缓存兜住逐次 compile。
    if dead:
        ending = _dead_end_rx(env).search(text, pos)
    else:
        ending = re.compile(r"\\end\{" + re.escape(env) + r"\}").search(text, pos)
    return ending.end() if ending else len(text)


def _dead_end_rx(env: str) -> re.Pattern[str]:
    r"""``\\end{env}`` 行锚式（comment.sty ``\ifx`` 行比对单一事实源）。"""
    return re.compile(r"(?<=[\r\n])\\end\{" + re.escape(env) + r"\} *(?=[\r\n]|\Z)")


def dead_env_end(text: str, env: str, pos: int) -> int:
    r"""``pos`` 起首个行锚 ``\\end{env}`` 的 ``\\`` 起点；无命中 ``-1``。

    ``_env_stop`` dead 臂同一式——scan 视图（flatten/scanner/segmenter）
    三消费点共用；返回值给的是 ``\\`` 起点（``\\end{env}`` 段长调用方自加）。
    """
    m = _dead_end_rx(env).search(text, pos)
    return -1 if m is None else m.start()


def dead_end_anchored(text: str, env: str, a: int, e: int) -> bool:
    r"""核验 ``[a, e)`` 恰为行锚 ``\\end{env}``——``_env_stop`` dead 臂的 token 侧等价。

    ``a`` = ``\\`` 起点、``e`` = ``}`` 后一字符。字面段须逐字节 ==
    ``\\end{env}``（``\\end {env}``/``\\end{ env }`` 断序列不终结）；
    ``a`` 前列须换行（文件头不算，``(?<=[\r\n])`` 同式）、``e`` 后仅
    `` *`` 到行尾/EOF。
    """
    if text[a:e] != "\\end{" + env + "}":
        return False
    if a == 0 or text[a - 1] not in "\r\n":
        return False
    i = e
    n = len(text)
    while i < n and text[i] == " ":
        i += 1
    return i == n or text[i] in "\r\n"


def _inline_verb_span(text: str, i: int, n: int) -> tuple[int, int, int] | None:
    r"""``\verb``/``\lstinline`` 行内区段 ``(content_a, content_b, end)``。

    不合法形态返回 None（交回主循环逐字符扫）。返回值三分量：只遮
    ``[content_a, content_b)`` 定界符间内容——``\verb`` 本体与定界符原样
    保留（残形 ``\verb`` 也要求可见，test_edge_boundary_semantics 钉），
    ``end`` 是整个 verb 结构消费完的 resume offset。

    ``\lstinline`` 允许 ``[opt]`` 前缀，定界符取首个非空白字符。
    ``\verb``/``\verb*`` 定界符扫描跳过水平空白 token（``\verb |x|`` ≡
    ``\verb|x|``，latex 实证）；紧跟换行时换行本身为定界符、下一整行是
    逐字内容（latex 实证 ``\verb\n|x| after`` 全行 cmtt）。但跳过空白后
    落行尾则**不**定界——等长遮盖下被遮区段留下的空格会桥到行间 ``\r\n``
    上产出假 span、吞掉同一行真实内容，破坏 ``mask_tex`` 幂等。
    ``{`` 定界时配 ``}``；未闭合或跨行不算。

    只遮内容不遮 ``\verb``/定界符是幂等性的结构来源：二遍扫描在同一
    ``\verb`` 上拿到同一定界符与收尾位置，content 已是空格 → 再遮为
    no-op；若连定界符也遮，``\verb``+空格串可桥到任意真定界符对上。
    """
    inline = _INLINE_VERB_RX.match(text, i)
    if not inline:
        return None
    start = inline.end()
    skipped = False
    if inline[1].startswith("lstinline"):
        options = cast("re.Match[str]", _LSTINLINE_OPT_RX.match(text, start))
        start = options.end()
        if start >= n or text[start].isspace():
            return None
    else:
        while start < n and text[start] in " \t":
            start += 1
            skipped = True
        if start >= n:
            return None
    delimiter = text[start]
    if delimiter in "\r\n":
        # ``\r\n`` 对是一个行尾——``\r`` 定界 + 紧邻 ``\n`` 时跨过整个 eol，
        # 逐字内容从下个字开始、到下一行尾终结（latex 实证）。但空白跳过
        # 后落行尾则不定界：被遮区段留下的空格会桥到行间 ``\r\n`` 上产出
        # 假 span 吞掉同行真实内容，破坏 ``mask_tex`` 幂等。
        off = 2 if text[start : start + 2] == "\r\n" else 1
        nl = None if skipped else _NL_RX.search(text, start + off)
        return None if nl is None else (start + off, nl.start(), nl.start() + 1)
    end = text.find("}" if delimiter == "{" else delimiter, start + 1)
    nl = _NL_RX.search(text, start)
    newline = -1 if nl is None else nl.start()
    if end < 0 or (newline >= 0 and newline < end):
        return None
    return (start + 1, end, end + 1)


#: memo 上界：normalize 一次工程内同份文本被 13+ pass 复扫（B14 画像
#: fix#5），内容键 lru_cache 消重——键即输入对象，改写管线 pass 间文本
#: 一旦变动自然换新键，无陈旧命中面。条数封顶 + 单件输入阈值防巨型件
#: pin 双份内存；超阈直调实现，行为不变仅失加速。
_MEMO_MAXSIZE: Final = 512
_MEMO_MAX_INPUT: Final = 2 << 20


def mask_tex(text: str, *, mask_dead: bool = True, keep_verbatim: bool = False) -> str:
    r"""逐字环境 + 失活环境 + ``\verb``/``\lstinline`` + 行内 ``%`` 的等长遮盖视图。

    offset/行号与原文字节级对齐（``\n`` 保留）。顺序敏感：先吃逐字环境
    （``\verb|%|`` 里的 ``%`` 不是注释），再遮行内 ``%``。

    ``\begin{env}`` 只在花括号深度 0 开环境——宏定义体/参数内的字面
    ``\begin{comment}``/``\begin{verbatim}`` 不执行（``\bc``/``\ec`` 别名
    形态），误开会吞到 EOF。

    ``mask_dead=False`` 供 comment.sty 手术自身——``\end{comment}`` 行尾
    空白修复需要看见 comment 环境内部。
    ``keep_verbatim=True`` 供检测类消费（arxiv 定位/嗅探）——逐字环境体
    原样保留（其中 ``%`` 仍不算注释），不遮盖；计数场景需要这些字面量。
    """
    if len(text) > _MEMO_MAX_INPUT:
        return _mask_tex(text, mask_dead=mask_dead, keep_verbatim=keep_verbatim)
    return _mask_tex_memo(text, mask_dead=mask_dead, keep_verbatim=keep_verbatim)


def _mask_tex(  # noqa: C901 -- 深度门新增两分支即语义面
    text: str, *, mask_dead: bool = True, keep_verbatim: bool = False
) -> str:
    chars = list(text)

    def mask(start: int, stop: int) -> None:
        chars[start:stop] = [c if c in "\r\n" else " " for c in text[start:stop]]

    i = 0
    n = len(text)
    depth = 0
    while i < n:
        if text[i] == "%":
            nl = _NL_RX.search(text, i)
            stop = n if nl is None else nl.start()
            mask(i, stop)
            i = stop
            continue
        if text[i] == "{":
            depth += 1
            i += 1
            continue
        if text[i] == "}":
            depth = max(depth - 1, 0)
            i += 1
            continue
        if text[i] != "\\":
            i += 1
            continue
        env = _VERBATIM_BEGIN_RX.match(text, i)
        is_verbatim = env is not None
        if env is None and mask_dead:
            env = _DEAD_BEGIN_RX.match(text, i)
        # 花括号内 ``\begin{env}`` 不是活环境开——宏定义/参数体内的字面
        # 序列（verbatim 本就不能进参；``\newcommand{\bc}{\begin{comment}}``
        # 别名形态若误开环境且无行锚 ``\end{comment}`` 会吞到 EOF，
        # corpus_daily 2609.20015 ``no_main_tex`` 实证）。
        if env is not None and depth == 0:
            stop = _env_stop(text, env[1], env.end(), dead=not is_verbatim)
            if not (keep_verbatim and is_verbatim):
                mask(i, stop)
            i = stop
            continue
        verb = _inline_verb_span(text, i, n)
        if verb is not None:
            content_a, content_b, verb_end = verb
            mask(content_a, content_b)
            i = verb_end
            continue
        command = _COMMAND_RX.match(text, i)
        # match.end() 是绝对 offset——必须赋值不是累加（旧实现 i+=end 会把
        # i 推到 ~2i，大段注释逃逸遮盖）。
        i = command.end() if command else i + 1
    return "".join(chars)


_mask_tex_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_mask_tex)


def mask_comments(text: str) -> str:
    r"""``%`` 到行尾等长空格遮盖；``\`` 后随字符整体跳过。保位不保内容。

    纯函数走 ``mask_tex`` 同一 memo 口径——nets 三网逐段对各调
    ``mask_comments(src)``/``mask_comments(zh)`` 共 6 次 O(n) 复扫，
    内容键 lru_cache 消重；超 ``_MEMO_MAX_INPUT`` 直调实现，行为不变
    仅失加速。
    """
    if len(text) > _MEMO_MAX_INPUT:
        return _mask_comments(text)
    return _mask_comments_memo(text)


_mask_comments_memo = lru_cache(maxsize=_MEMO_MAXSIZE)(_mask_comments)


# ---------------------------------------------------------------- 死尾截断

#: 死尾边界：首个 ``\end{document}``/``\endinput`` 之后引擎不再读本文件——
#: 其后的同形 token 非活 slot，扫它只会报假缺失/假命中。三处旧本地字面量
#: （``compile.probe._DEAD_TAIL_RE``/``judge._DEAD_TAIL_RX``/
#: ``fixloop.builtins.slotrev._DEAD_TAIL_RX``）归并本件。
DEAD_TAIL_RX: Final = re.compile(r"\\end\s*\{document\}|\\endinput\b")


def dead_tail_view(view: str) -> str:
    r"""遮盖视图死尾截断 → ``\end{document}``/``\endinput`` 起前缀即活面。

    等长遮盖视图的前缀切片——截断后 ``m.start()/end()`` 仍可直接回切原文。
    """
    dead = DEAD_TAIL_RX.search(view)
    return view[: dead.start()] if dead is not None else view


def live_tex(src: str) -> str:
    r"""``mask_tex`` 等长视图 + 死尾截断——活 slot 扫描面单源。

    遮盖视图与原文字节 offset 对齐，截断后 ``m.start()/end()`` 仍可直接
    回切 ``src``。
    """
    return dead_tail_view(mask_tex(src))


def iter_depth(rx: re.Pattern[str], vis: str) -> Iterator[tuple[re.Match[str], int]]:
    r"""``rx`` 在遮盖视图上的全部命中 ``(match, 起始位 brace 深度)``。

    花括号配对走查随 finditer 游标推进；``\\`` 双字符跳过不吃配对。
    ``\bgroup``/``[..]`` 非字符花括号不计深度——与 TeX 语义一致。
    depth-0 过滤（``iter_depth0``）与逐深度分派
    （``inject.find_docclass_ends``）共用本走查。

    契约：命中体内部不走配对走查（``pos = m.end()`` 直接越过），故
    ``rx`` 不得匹配含未配对 ``{``/``}`` 的文本——一枚失衡花括号会
    静默偏移其后全部命中的深度。现存消费方正则（``BEGIN_DOC_RX``/
    ``DOCCLASS_RX``/``SUBDOC_CHILD_RX``/``DOCSTYLE_DECL_RX`` 族）皆
    花括号自平衡；``builtins.common`` 类接受调用方 anchor 的入口
    须自行保证同契约。
    """
    depth = 0
    pos = 0
    for m in rx.finditer(vis):
        while pos < m.start():
            c = vis[pos]
            if c == "\\":
                pos += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            pos += 1
        pos = m.end()
        yield m, depth


def iter_depth0(rx: re.Pattern[str], vis: str) -> Iterator[re.Match[str]]:
    r"""``rx`` 在遮盖视图上、起始位置 brace 深度 0 的全部命中。

    ``iter_depth`` 的 depth-0 过滤件——``inject.find_docclass_ends`` 与
    ``latex209._primary_docstyle`` 共用（原逐字复抄，单源后落本模块——
    两层都不能反依赖 compile 层）。
    """
    for m, depth in iter_depth(rx, vis):
        if depth == 0:
            yield m


# ================================================================ decls

#: ``\begin{document}`` 探测（``\begin {document}`` 空白合法）。消费侧一律
#: 在遮盖/剥注释视图上判定——注释/verbatim 内的字面命中不算数。
BEGIN_DOC_RX: Final = re.compile(r"\\begin\s*\{document\}")
#: ``\end{document}`` 探测——``BEGIN_DOC_RX`` 的对端，同视图约定。
END_DOC_RX: Final = re.compile(r"\\end\s*\{document\}")

# ------------------------------------------------------------------
# ``\documentclass``/``\documentstyle`` 声明探测族（单源：audit-2026-09 §2.2
# 「六站三方言」收编）。边界统一 ``@`` 排外——``\makeatletter`` 语境的
# ``\documentclass@foo`` 是异名 cs 而非声明命令；``\b``/``(?![a-zA-Z])`` 旧
# 写法分别误吞 ``@`` 后随、误拒 ``_``/数字后随，均弃。
#: 视图归调用方（visible_tex/mask_tex/剥注释面），本族只管 pattern。
CMD_BOUNDARY: Final = r"(?![a-zA-Z@])"

#: 探测用 cs 名集——token 层（segmenter mainloop）与正则层同源。
DOCCLASS_NAMES: Final = frozenset({"documentclass", "documentstyle"})

#: ``\documentclass``/``\documentstyle`` 命令名探测（无实参约束）。group(1)
#: 为命中命令名。
DOCCLASS_RX: Final = re.compile(r"\\(documentclass|documentstyle)" + CMD_BOUNDARY)
#: ``\documentstyle`` 单名版（209 检出/升级面专用）。
DOCSTYLE_RX: Final = re.compile(r"\\documentstyle" + CMD_BOUNDARY)
#: ``\documentclass`` 单名版。
DOCCLASS_ONLY_RX: Final = re.compile(r"\\documentclass" + CMD_BOUNDARY)

#: 声明实参尾形 ``[opts]{name}``——命令集不同的复合探测（probe/shadow 的
#: ``LoadClass`` 族）拿本片段拼自己的交替，尾形唯一事实源。自带两捕：
#: ``(opts, name)``——拼接方按 offset 读组。
DECL_TAIL: Final = r"\s*(?:\[([^\]]*)\])?\s*\{([^}]*)\}"
#: 完整声明形：``(cmd, opts, name)`` 三组。
DOCCLASS_DECL_RX: Final = re.compile(
    r"\\(documentclass|documentstyle)" + CMD_BOUNDARY + DECL_TAIL
)
DOCSTYLE_DECL_RX: Final = re.compile(r"\\documentstyle" + CMD_BOUNDARY + DECL_TAIL)
#: ``\documentclass`` 选项→``{`` 锚定形（opts 一捕）——svjour stub 与
#: legacy-latin 注入锚同形。
DOCCLASS_OPTS_RX: Final = re.compile(
    r"\\documentclass" + CMD_BOUNDARY + r"\s*(?:\[([^\]]*)\])?\s*\{"
)

#: ``\documentclass[..]{subfiles|standalone}`` —— 子档类标记。母档
#: ``\subfile``/standalone 包补丁下的 ``\input``/``\includestandalone`` 拉入
#: 时子件 ``\documentclass`` 起至 ``\begin{document}`` 区间被吞（standalone
#: 包 subpreambles 收集或跳过），声明行**之前**的文本却在母档 body 语境
#: 执行——前置块里 preamble-only cs（``\PassOptionsTo*``）落 body 即
#: "Can be used only in preamble"（2310.16788 birds_eye_view/side_view
#: :1,14；2609.19210/2609.20069 standalone 图件 :1 实案）。standalone 类
#: 独立编译件会因此失去前导块——图件作主档罕见，代价可受。消费侧同族
#: 约定：遮盖/剥注释视图判定。
SUBDOC_CHILD_RX: Final = re.compile(
    r"\\documentclass"
    + CMD_BOUNDARY
    + r"\s*(?:\[[^\]]*\])?\s*\{\s*(?:subfiles|standalone)\s*\}"
)

#: 包/类加载命令名集——全仓各站现有集合的并集单源化（fixloop actions
#: ``_DEP_DECL_RE`` / normalize ``_PACKAGE_USE_RX``·``_CLASS_USE_RX`` /
#: probe ``_PKG_RE``·``_CLS_RE`` / inject / fixloop.builtins 逐站归并）。
#: ``documentclass``/``documentstyle`` 属文档声明族、``DOCCLASS_NAMES``
#: 已单源，不在此列。
LOADER_CMDS: Final = frozenset(
    {
        "usepackage",
        "RequirePackage",
        "RequirePackageWithOptions",
        "LoadClass",
        "LoadClassWithOptions",
        "PassOptionsToPackage",
        "PassOptionsToClass",
    }
)


#: ``\input`` 族目标扫描（compile probe/inject 同源口径：braced/bare 两形；
#: ``\b`` 词界使 ``\includegraphics`` 不误命中 ``\include``）。named
#: groups——``verb`` 给 ``\InputIfFileExists`` 的 optional 判定，``arg``
#: 是声明文件名；消费方按名取组、位序脱钩。
INPUT_BRACED_RX: Final = re.compile(
    r"\\(?P<verb>input|include|InputIfFileExists)\b\s*\{(?P<arg>[^}]+)\}"
)
INPUT_BARE_RX: Final = re.compile(r"\\input\s+(?P<arg>[^\s{}%\\]+)")
#: 更宽的 ``\input`` 族谱系（subfile/import/subimport/includestandalone/
#: CatchFileBetweenTags/bibliography）刻意不单源成一枚 ``*_RX``——import 系
#: 双参（dir+file）、CatchFileBetweenTags 前导 token 参、bibliography 逗号
#: 分片，per-command 参数组语义单正则承载不了；超集口径仍在
#: ``arxiv.locate._REF_RES``。


def _iter_input_args(vis: str) -> Iterator[tuple[re.Match[str], str | None]]:
    r"""``\input`` 族 braced+bare 两形命中流：``(match, clean_decl_name(arg))``。

    ``_walk_inputs``/probe ``_scan_inputs``/inject ``_input_hop_targets``
    同款扫描——``match["verb"]`` 留给消费方判 ``\InputIfFileExists``
    optional 与 ``\include`` 分流；噪声名（控制序列/括号/注释符）以
    ``None`` 原样 yield，由消费方跳过。
    """
    for match in (
        *INPUT_BRACED_RX.finditer(vis),
        *INPUT_BARE_RX.finditer(vis),
    ):
        yield match, clean_decl_name(match["arg"])


#: 声明名噪声过滤：``\w./+-`` 白名单字符集——含控制序列/括号/注释符的
#: 噪声 token 一律拒（``\input`` 巨参、``\@tempb`` 类误捕；fixloop
#: static_precheck 同款口径）。
DECL_NAME_RX: Final = re.compile(r"^[\w./+-]+$")


def clean_decl_name(raw: str) -> str | None:
    """声明参数 → 干净文件名；含控制序列/括号/注释符的噪声 token → ``None``。"""
    name = raw.strip().strip('"').strip()
    if not name or not DECL_NAME_RX.match(name):
        return None
    return name


# ================================================================ cite

#: ``\cite`` 族命令（\cite/\citet/\citep/\nocite/\citeauthor…）可选参后键表组。
CITE_FAMILY_RE = re.compile(
    r"\\[a-zA-Z@]*cite[a-zA-Z@]*\*?\s*(?:\[[^\]\n]*\]\s*)*\{([^}]*)\}"
)
#: ``\bibitem[<opt>]{key}`` —— .bbl 键定义点。
BIBITEM_KEY_RE = re.compile(r"\\bibitem\s*(?:\[[^\]]*\]\s*)?\{([^}]*)\}")
#: .aux 残留 ``\bibcite{key}{..}``/``\citation{keys}`` —— 陈旧键同源改写。
AUX_CITEKEY_RE = re.compile(r"\\(?:bibcite|citation)\s*\{([^}]*)\}")

# ================================================================ ifscan

#: if-prefixed cs that are NOT TeX conditionals (macro tests, never take ``\fi``)
NONCOND: Final = {
    "iff",
    "ifdef",
    "ifundef",
    "ifcsdef",
    "ifcsundef",
    "ifcsempty",
    "ifcsvoid",
    "ifdefequal",
    "ifdefstring",
    "ifdefempty",
    "ifdefvoid",
    "ifdefparam",
    "ifdefprotected",
    "ifdefexpandable",
    "ifdefcounter",
    "ifdeflength",
    "ifcsstring",
    "ifstrequal",
    "ifstrempty",
    "ifstrblank",
    "ifblank",
    "ifempty",
    "ifnumcomp",
    "ifnumequal",
    "ifnumgreater",
    "ifnumless",
    "ifnumodd",
    "ifdimcomp",
    "ifdimequal",
    "ifdimgreater",
    "ifdimless",
    "ifboolexpr",
    "ifboolexpe",
    "ifbool",
    "ifboollazy",
    "iftoggle",
    "ifinlist",
    "ifinlistcs",
    "ifthenelse",
    "ifnextchar",
}
#: cs whose next N cs-tokens are name/arg positions (not live opens)
#: —— "let" 不在此列：第二 token 是否为名取决于赋值对象形，
#: 由 _let_operands lookahead 特判 (\\let\\sep=, 形第二 cs 是 live)。
#: 预算按 token 计——operand 位花括号 (``\let\X{``/``\let\X}``) 亦抵一枚
#: 且不开闭组; ``\let{`` 名位花括号例外，仍开组不占预算。
CONSUME: Final = {
    "newif": 1,
    "futurelet": 3,
    "string": 1,
    "meaning": 1,
    "newcount": 1,
    "newdimen": 1,
    "newbox": 1,
    "newskip": 1,
    "newmuskip": 1,
    "newtoks": 1,
    "newread": 1,
    "newwrite": 1,
    "newfam": 1,
    "newinsert": 1,
    "newlanguage": 1,
    "chardef": 1,
    "countdef": 1,
    "dimendef": 1,
    "skipdef": 1,
    "muskipdef": 1,
    "toksdef": 1,
    "mathchardef": 1,
    "font": 1,
}
#: cs that scan name+params until {body}; body tokens are frozen (def-tag)
DEFCMD: Final = {
    "def",
    "gdef",
    "edef",
    "xdef",
    # aastex.cls 5.2 caller-supplies-\fi 习语：\@boole@def\@ifx#1{\ifx#1}
    # —— 内层 \ifx 在 def-参组内展开期平衡 (caller 供 \fi), 非 live open;
    # 走 def_params→def 组即按冻结计，消 5 连假开 (aastex61if census)
    "@boole@def",
    "everypar",
    "everymath",
    "everydisplay",
    "everyhbox",
    "everyvbox",
    "everyjob",
    "everycr",
    "everyeof",
    "output",
    "toks",
    "write",
    "special",
    "pdfliteral",
    "directlua",
    "uppercase",
    "lowercase",
    "detokenize",
    "unexpanded",
    "scantokens",
}
#: name (cs or {name}) then {body}
NCCMD: Final = {
    "newcommand",
    "renewcommand",
    "providecommand",
    "DeclareRobustCommand",
    "DeclareMathOperator",
}
#: name then {spec} then {body}
SPECCMD: Final = {
    "DeclareDocumentCommand",
    "NewDocumentCommand",
    "RenewDocumentCommand",
    "ProvideDocumentCommand",
    "DeclareExpandableDocumentCommand",
}
#: {name} then {beg} then {end}
ENVCMD: Final = {"newenvironment", "renewenvironment", "provideenvironment"}
CLOSE: Final = {"fi", "repeat"}
#: operand-taking conditionals —— 紧随的 N 个 cs 是 operand 位非开臂
#: (``\ifx\a\b`` 比较 token; ``\ifnum\X=1`` 的 ``\X`` 是数字 operand;
#: ``\ifdefined\X`` 的 ``\X`` 是名)。预算按"下 N 个 token"计 —— gap
#: 字面字符逐枚抵扣 (``_NON_WS``), 花括号/cs token 各抵一枚; 抵扣中
#: 的 brace operand 不参与开闭组。数值测试只钉首枚 token —— 多 cs
#: 数字原子 (``\count@<\count@@``) 第二枚仍走字面 dispatch, 属残留盲区。
COND_OPS: Final = {
    "if": 2,
    "ifcat": 2,
    "ifx": 2,
    "iffontchar": 2,
    "ifdefined": 1,
    "ifnum": 1,
    "ifdim": 1,
    "ifodd": 1,
    "ifcase": 1,
    "ifeof": 1,
    "ifvoid": 1,
    "ifhbox": 1,
    "ifvbox": 1,
}
#: 控制符号 (``\\``/``\{``/``\%`` …) 整枚成 token——转义花括号非组
#: 开闭; group(1)/group(2) 皆 None, 由 dispatch 早跳 (operand 位仍占
#: 一枚 token 预算：``\ifx\{x`` 的 ``\{`` 是被比较 token)。
TOKEN: Final = re.compile(r"\\([a-zA-Z@]+)|\\.|([{}])")
#: 注入缝边界——``\end{document}`` 段与 decls.END_DOC_RX 同案源 (组
#: 合式拼接待 ``DECL_TAIL`` 族)。
STOP: Final = re.compile(
    END_DOC_RX.pattern + r"|\\endinput\b|\\stop\b|\\end\b(?!\s*\{)"
)
_WS1: Final = re.compile(r"[ \t]*\n?[ \t]*")
_WS_EQ: Final = re.compile(r"[ \t]*\n?[ \t]*=?[ \t]*\n?[ \t]*")
#: operand 位的字面字符 token —— 条件 operand 按"下 N 个 token"计，gap
#: 内每个非空白字符占一枚 operand (``\ifx a\b`` 的 ``a``; ``\ifnum 1=1``
#: 字面量直接占满预算，防 ``\fi`` 被当 operand 吃掉造假亏格)。
_NON_WS: Final = re.compile(r"\S")


def _let_operands(  # noqa: C901, PLR0911 -- <name>/<equals>/<tok> 形态枚举即返回面
    vis: str, pos: int
) -> tuple[int, str | None, str | None, bool]:
    r"""``\let`` 在 ``pos`` 起的 operand 布局 → (消费 token 数, 名 cs, operand cs, 名是 ``{``)。

    ``\let<name><sp*><=><sp*><tok>`` —— name 为紧邻 cs (``\let\X\iftrue``)
    或单字符 (``\let a=\iftrue``) 或 ``{`` (``\let{\iftrue``); operand 仅
    在 gap 纯空白+可选 ``=`` 时是其后 token —— ``\let\sep=,\fi`` 赋的是字符
    ``,``, 其后 ``\fi`` 是 live close 非名 (elsarticle/IEEEtran CONSUME=2
    假开实证); ``\let ab\iftrue`` 名 ``a`` 字符 operand ``b``, 远端 cs live。

    名 cs/operand cs 供调用方做 if-alias 登记 (``\let\ok\iftrue`` → ``\ok``
    得 if_test cmd, 裸用即开臂 —— loop4 批一 事故形); 字符名/``{`` 名
    返回 None (非 cs token, 无 alias 可言)。operand 是花括号 token 时计
    入消费数 (``\let\X{``/``\let\X}`` → 2)——主循环按 operand 位静默吃掉
    不开闭组; 名位本身是 ``{`` 时 flag=True, 该 ``{`` 仍走主循环开组
    (``\let{\iftrue`` 名位形), 不占 operand 预算。
    """
    nm = TOKEN.search(vis, pos)
    if nm is None:
        return (0, None, None, False)
    gap = vis[pos : nm.start()]
    if not _WS1.fullmatch(gap):
        # 非纯空白 gap → 首非空字符为名，余部须 ws+ 可选 ``=`` 才合 <equals>;
        # operand 是 nm 本身 (cs/花括号 token 均占 operand 位吃 1)。
        rest = gap.lstrip()[1:]
        if _WS_EQ.fullmatch(rest):
            if nm.group(1) is not None:
                return (1, None, nm.group(1), False)
            if nm.group(2) is not None:
                return (1, None, None, False)
        return (0, None, None, False)
    if nm.group(1) is not None:  # cs 名
        nm2 = TOKEN.search(vis, nm.end())
        if nm2 is not None and _WS_EQ.fullmatch(vis[nm.end() : nm2.start()]):
            if nm2.group(1) is not None:
                return (2, nm.group(1), nm2.group(1), False)
            if nm2.group(2) is not None:
                # operand 是花括号 token (``\let\X{``/``\let\X}``)——同占
                # operand 位 (预算 2), 主循环抵扣时不开闭组。
                return (2, nm.group(1), None, False)
        return (1, nm.group(1), None, False)
    if nm.group(2) == "{":
        # ``{`` 即名 (begin-group 是合法 \let 名); { 由主循环开组，
        # operand 是组内首个 cs —— ``\let{\iftrue`` 的 \iftrue 被吃。
        nm2 = TOKEN.search(vis, nm.end())
        if (
            nm2 is not None
            and nm2.group(1) is not None
            and _WS_EQ.fullmatch(vis[nm.end() : nm2.start()])
        ):
            return (1, None, nm2.group(1), True)
        return (0, None, None, True)
    return (0, None, None, False)  # ``}`` 不能为 \let 名


@dataclass
class IfScan:
    r"""``scan_ifs`` 结果。

    ``unclosed_live`` 活区亏格 open (name, line, region); ``live_opens``/
    ``live_closes`` 活区开闭计数 (调用方跨件汇总做借用对闸); ``boundary``
    = 最浅 STOP 位 (注入缝); ``phantoms`` 跳读形嫌疑 token
    (name, line, kind)——kind ∈ ``open`` (operand/名位/def 参位/skip 组内
    ``\\if``) / ``close`` (同位 ``\\fi``/``\\repeat``) / ``def-open``
    (活条件内 def 区 open, 已计入 opens 此处仅上报); ``def_unclosed``
    def 体冻结未闭数 (诊断, 不注)。
    """

    unclosed_live: list[tuple[str, int, int]] = field(default_factory=list)
    live_opens: int = 0
    live_closes: int = 0
    boundary: int = 0
    phantoms: list[tuple[str, int, str]] = field(default_factory=list)
    def_unclosed: int = 0


def scan_ifs(text: str) -> IfScan:  # noqa: C901, PLR0912, PLR0915 -- token 分派即分支表 (条件栈字面扫描)
    r"""字面条件栈扫描 —— 活区亏格 + phantom 跳读嫌疑。

    Live = outside frozen def bodies; opens inside def-family bodies are
    counted but never injected (a file-end ``\\fi`` cannot reach a token list).
    Phantom = ``\\if``/``\\fi`` token 在非执行位且外层有活条件帧 —— TeX 跳读
    扫描按其 token 计 (``\\let`` 不执行, operand 不隐身), 字面扫描按执行态
    计 —— 两模分歧位。
    """
    vis = mask_tex(text)
    nl_offs = [
        i for i, ch in enumerate(vis) if ch == "\n"
    ]  # 换行偏移表 —— 行号 bisect 查
    opens: list[tuple[str, int, int]] = []  # (name, line, region) region=0 live
    groups: list[str] = []  # per-{ kind: "grp"|"def"|"skip"
    def_idx: list[
        int
    ] = []  # groups 内 "def" 组的 1-based 位次栈 —— def_depth O(1) 口径
    skip_n = 0  # groups 内 "skip" 组现数 —— 逐 token 线性扫组的 O(1) 替代
    live_open_now = 0  # opens 内 r==0 现数 —— live_cond O(1) 口径
    let_brace_name = (
        False  # \let{ 名位形：紧邻下枚 ``{`` 是名 —— 仍开组不占 operand 预算
    )
    live_opens = live_closes = def_unclosed = 0
    consume = 0
    cond_ops = 0  # COND_OPS operand 预算 —— 下 N 个 token 是 operand 位
    prev_end = 0  # 上一 token 在 vis 的右端 —— cond_ops gap 字面计
    pending: list[str] | None = None  # brace-kind queue after NC/SPEC/ENV heads
    def_params = False
    stops: list[tuple[int, int]] = []  # (pos, live opens depth)
    phantoms: list[tuple[str, int, str]] = []
    # \let 别名表：\let<cs><if 族> → cs 得 if_test cmd, 裸用 = 开臂
    # (loop4 批一 事故形：\let\TeXlateCMUok\iftrue 后 \TeXlateCMUok 裸开
    # —— 名不带 "if" 前缀，字面规则漏计)。值 = 该 if 的 operand 预算
    # (\let\X\ifnum → \X 也吃 1 operand)。登记限 def 体外，但活条件内
    # 的 \let 也登记 (incident 形正是分支内 \let + 分支外裸用); operand
    # 消费完后经 pending_alias 补登 —— 名位/operand 自身须按"前 \let 态"
    # 判 phantom。
    if_alias_ops: dict[str, int] = {}
    close_aliases: set[str] = set()
    pending_alias: tuple[str, str] | None = None  # (name_cs, op_cs)
    def_name = False  # DEFCMD 后首个 cs 是名位 → 销 alias

    def line_at(pos: int) -> int:
        return bisect_left(nl_offs, pos) + 1

    def def_depth() -> int:
        return def_idx[-1] if def_idx else 0

    def live_cond() -> int:
        return live_open_now

    def check_phantom(cs: str, pos: int) -> None:
        # 非执行位 token 在活条件帧内 → 跳读扫描按其计 (phantom)。
        if live_cond() == 0:
            return
        line = line_at(pos)
        if (cs.startswith("if") and cs not in NONCOND) or cs in if_alias_ops:
            phantoms.append((cs, line, "open"))
        elif cs in CLOSE or cs in close_aliases:
            phantoms.append((cs, line, "close"))

    def close_group() -> None:
        nonlocal def_unclosed, skip_n
        kind = groups.pop() if groups else "grp"
        if kind == "def":
            while opens and opens[-1][2] == len(groups) + 1:
                opens.pop()
                def_unclosed += 1
            def_idx.pop()
        elif kind == "skip":
            skip_n -= 1

    def push_group() -> None:
        # ``{``/``\bgroup`` 共用开组分派：pending 列队优先，次 def_params
        # 体组，余皆普通组。
        nonlocal def_params, skip_n
        kind = "grp"
        if pending:
            kind = pending.pop(0)
        elif def_params:
            kind = "def"
            def_params = False
        if kind == "name":
            kind = "skip"  # \newcommand{\foo} name brace: content unscanned
        groups.append(kind)
        if kind == "def":
            def_idx.append(len(groups))
        elif kind == "skip":
            skip_n += 1

    for tm in TOKEN.finditer(vis):
        cs, brace = tm.group(1), tm.group(2)
        if cond_ops:
            # operand 预算按"下 N 个 token"计：gap 内字面字符逐枚抵
            # operand (\ifx a\b 的 a 占一位; \ifnum 1=1 字面量占满)——
            # 耗尽则本 token 回常规 dispatch; 未耗尽则本 token 是
            # operand: cs 静默+phantom 判，brace operand 亦不参与结构
            # (\ifx{ 的 { 是被比较 token 非开组)。
            ngap = len(_NON_WS.findall(vis[prev_end : tm.start()]))
            if ngap >= cond_ops:
                cond_ops = 0
            else:
                cond_ops -= ngap + 1
                if cs is not None:
                    check_phantom(cs, tm.start())
                prev_end = tm.end()
                continue
        prev_end = tm.end()
        if cs is None and brace is None:
            # 控制符号 token (``\\``/``\{``/``\%`` …)——非组非名不占结构位;
            # operand 预算内则同占一枚 (``\string\%`` 的 ``\%`` 是 operand)。
            if consume:
                consume -= 1
            continue
        if brace == "{":
            if let_brace_name:
                # ``\let{`` 名位花括号 (紧邻 \let 的下枚 token, 由
                # _let_operands 报位)——不占 operand 预算，仍按开组。
                let_brace_name = False
            elif consume:
                # operand 位 ``{`` (``\let\X{`` 等) 是被赋 value token——
                # 抵预算一枚，不开组 (cond_ops 同款口径)。
                consume -= 1
                continue
            push_group()
            continue
        if brace == "}":
            if consume:
                # operand 位 ``}`` (``\let\X}``) 同理——抵预算不闭组。
                consume -= 1
                continue
            close_group()
            if def_params and not pending:
                def_params = False
            continue
        # cs token
        if skip_n:
            check_phantom(cs, tm.start())
            continue
        if consume:
            consume -= 1
            check_phantom(cs, tm.start())
            if consume == 0 and pending_alias is not None:
                # \let operand 落定才登 alias —— 名位/operand 按前 \let 态判过。
                name_cs, op_cs = pending_alias
                pending_alias = None
                if_alias_ops.pop(name_cs, None)
                close_aliases.discard(name_cs)
                if (op_cs.startswith("if") and op_cs not in NONCOND) or (
                    op_cs in if_alias_ops
                ):
                    if_alias_ops[name_cs] = COND_OPS.get(
                        op_cs, if_alias_ops.get(op_cs, 0)
                    )
                elif op_cs in CLOSE or op_cs in close_aliases:
                    close_aliases.add(name_cs)
            continue
        if def_params:
            check_phantom(cs, tm.start())
            if def_name:  # \def<name> 名位 —— 重定义即销 alias
                def_name = False
                if_alias_ops.pop(cs, None)
                close_aliases.discard(cs)
            continue  # \def name/params position
        if pending and pending[0] == "name":
            pending.pop(0)  # \newcommand\foo bare cs name
            check_phantom(cs, tm.start())
            if_alias_ops.pop(cs, None)
            close_aliases.discard(cs)
            continue
        if cs == "let":
            consume, name_cs, op_cs, let_brace_name = _let_operands(vis, tm.end())
            if name_cs is not None and def_depth() == 0:
                if op_cs is not None:
                    pending_alias = (name_cs, op_cs)
                else:
                    # \let\X<非 cs operand> —— 重定义即销 alias。
                    if_alias_ops.pop(name_cs, None)
                    close_aliases.discard(name_cs)
            continue
        if cs in CONSUME:
            consume = CONSUME[cs]
            continue
        if cs in DEFCMD:
            def_params = True
            def_name = True
            continue
        if cs in NCCMD:
            pending = ["name", "def"]
            continue
        if cs in SPECCMD:
            pending = ["name", "skip", "def"]
            continue
        if cs in ENVCMD:
            pending = ["skip", "def", "def"]
            continue
        if cs == "bgroup":
            push_group()
            continue
        if cs == "egroup":
            close_group()
            if def_params and not pending:
                def_params = False
            continue
        if cs in ("end", "endinput", "stop") and STOP.match(vis, tm.start()):
            if def_depth() == 0:  # STOP inside a def body is dead text
                stops.append((tm.start(), len(opens)))
            continue
        d = def_depth()
        if (cs.startswith("if") and cs not in NONCOND) or cs in if_alias_ops:
            opens.append((cs, line_at(tm.start()), d))
            if d == 0:
                live_opens += 1
                live_open_now += 1
            elif live_cond() > 0:
                # 活条件内的 def 区 open: 跳读同样计开 (已计入 opens,
                # 此处仅上报 —— 不重复计 live/def 合计)。append 的是
                # def 区 open (r>0), 不影响 live_cond 读数。
                phantoms.append((cs, line_at(tm.start()), "def-open"))
            # operand 预算：\ifx/\ifnum/\ifdefined 等其后 N cs 是 operand
            # 位 —— 走 cond_ops 位静默 + phantom 判，不计开 (跳读扫描按
            # token 计，与 operand 位语义一致地落在 phantom 域)。
            cond_ops = COND_OPS.get(cs) or if_alias_ops.get(cs, 0)
        elif cs in CLOSE or cs in close_aliases:
            if d > 0:
                if opens and opens[-1][2] == d:
                    opens.pop()
            else:
                live_closes += 1
                if opens and opens[-1][2] == 0:
                    opens.pop()
                    live_open_now -= 1
    res = IfScan()
    res.unclosed_live = [o for o in opens if o[2] == 0]
    res.live_opens = live_opens
    res.live_closes = live_closes
    # boundary = min-depth STOP (depth 0 = live \end{document}; >0 = a STOP
    # swallowed inside an unclosed \if — injecting \fi before its line
    # closes the host conditional and lets the STOP execute)
    res.boundary = min(stops, key=lambda s: s[1])[0] if stops else len(text)
    res.phantoms = phantoms
    res.def_unclosed = def_unclosed
    return res
