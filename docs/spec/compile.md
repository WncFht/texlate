# 编译引擎与自动修复契约

范围：`src/texlate/compile/` 全目录——引擎路由与双引擎（`hjfy-pdflatex` / `xelatex`）、工具链安装、沙箱与子进程、预处理与中文注入、LaTeX 2.09 升级、判定与探测、日志分类、纯 Python 自动修复循环（`compile/fix/`）。翻译编排与规则校验归 [translate.md](translate.md) 与 [validate.md](validate.md)；双语对齐解码（`compile/align/`）归 [seqpos-decoder.md](seqpos-decoder.md)；解析与锚点注入归 [latex-pipeline.md](latex-pipeline.md)。

## 0. 总览

```text
reconstruct 回写树
  → compile/project/prepare.py (prepare_common：非 UTF-8 转码、LaTeX 2.09 升级、路径与注释规整)
  → compile/engine/route.py (route_project 静态路由)
  → engine.prepare (引擎专属预处理 + 中文支持注入 + 版式保护)
  → 沙箱编译 (engine.compile) → compile/log/judge.py 判定
  → precheck → pipeline/tex/logfix.py 日志归因重译 → compile/fix/fixloop.py (+ pipeline/tex/llmfix.py)
  → 跨引擎回退 (hjfy-pdflatex → xelatex，必要时) → zh.pdf
```

`pipeline/tex/revise.py` 在在线阶段把补译落实到译块，再调用 `pipeline/tex/compile.py` 构建。日志归因仍可在在线阶段按需请求修复。构建目录内的私有 `revision.json` 保存入口、目标语言、扫描计划摘要、配套源码摘要、译块和提示词前缀。它不进入下载清单或共享包。`replay_revision` 重扫原始输入并核对上述身份，使用冻结译稿重建，不建立翻译客户端。没有清单的旧构建无法直接离线回放。

首译和单块重译共用候选目录、回填与预处理、编译判定、打包和封存逻辑。取消后若文件线程仍在写入，清理等线程完成再执行。发布回调失败只回收该候选。模型修复钩子只由在线主引擎显式传入，离线回放与后备引擎不继承。

引擎中断可能留下非空 PDF。原文编译中途终止或译文判决为 `fail` 时，打包器排除对应 PDF，避免索引半成品。译文 PDF 缺失时保留 Markdown、源码与编译诊断，已有发布稿不被失败候选替换。

自适应编译仅在冷启动第一趟未生成 PDF、唯一错误是主辅助文件的 natbib 作者年份冲突，并且新辅助文件指定 `plain` 和数字模式、本地完整文献表覆盖引用键时，才借用第二趟恢复。该路径不依赖 fixloop，不改变显式趟数的行为。

编译判决三值为 `clean`（有 PDF 且无阻塞错误）、`partial`（有 PDF 但含残余错误、缺字或降级）与 `fail`（无 PDF、超时/崩溃或零中文输出）。策略性拒绝统一按 `partial` + `reject_at ∈ {route, inject, fixloop, share_verify}` 记录，不作为未处理崩溃[^f3-note]。

## 1. 双引擎与路由（`compile/engine/`）

### 1.1 `Engine` 协议（`engine/base.py`）

`Engine` 定义统一编译与依赖管理接口：属性 `name`、`family`（`EngineFamily`）、`anchor_style`（`AnchorStyle.PDFLITERAL` 或 `AnchorStyle.XDVIPDFMX`）、`caps`；方法 `detect()`、`prepare(...)`、`compile(...)`、`probe_file(...)`、`install_file(...)`、`rebuild_fontmaps()`、`filemap(...)`、`parse_log(...)`。

`compile(wdir, main, *, passes=None, timeout=DEFAULT_TIMEOUT, outdir=None, sandbox=True, env_extra=None, best_effort=False, flags=None, should_cancel=None) -> CompRes`：

- `passes=None` 采用自适应多遍编译（依据 rerun 提示与文献构建续跑，受 `MAX_PASSES` 上限约束）；显式整数按上限遍数执行。
- `best_effort=True` 移除 `-halt-on-error` 以尽量产出 PDF。
- `flags` 经安全过滤，禁止覆盖输出目录、作业名或绕过 `-no-shell-escape`（被拒项记入 `flags_dropped`）。
- `should_cancel` 定期轮询，触发时终止子进程树并抛出 `CancelledError`。
- `CompRes` 记录 `engine`、`ok`、`pdf`、`log_path`、`log`、`log_text`、`timed_out`、`sentry_reason`、`passes`、`rc`、`killed_signal`、`bib_ran`、`stdout_tail`、`deps`、`sandbox_mode`、`flags_applied`、`flags_dropped`。

两个具体引擎均继承 `_TeXLiveBase`，共享 TeX Live 风格的 `kpsewhich` / `tlmgr` / `updmap`、`.fls` 依赖记录与 `bibtex`/`biber` 中间遍逻辑。

### 1.2 静态路由（`engine/route.py`）

`route_project(root, *, prefer="auto", hjfy_enabled=True) -> RouteDecision`：

- 显式指定 `prefer ∈ {"hjfy-pdflatex", "xelatex"}`：以指定引擎为首选，另一引擎作回退候选。
- 默认 `prefer="auto"`：在 `visible_tex` 遮蔽视图上扫描 `.tex`/`.ltx`/`.sty`/`.cls`：
    - 命中 `UNICODE_ENGINE_PKG_RX`（`fontspec`、`unicode-math`、`xeCJK`、`polyglossia`、`xunicode`、`xltxtra`、`\set*font` 等原生 Unicode 引擎依赖）→ 路由到 `("xelatex",)`。
    - 其余论文默认 `("hjfy-pdflatex", "xelatex")`（未启用或不可用 `hjfy-pdflatex` 时退回 `("xelatex",)`）。

当首选 `hjfy-pdflatex` 触发跨引擎门控（如运行期发现 Unicode 宏包、严重缺字或段错误）或修复循环耗尽仍未产出合格 PDF 时，编排层自动切到 `xelatex` 零重译重试。

### 1.3 `HjfyPdflatexEngine`（`engine/hjfy.py`）

主力引擎，基于原生 pdfTeX 内核并透明支持 UTF-8 CJK：

- **格式预热**：沙箱外按 `fcntl.flock` 串行预热 `pdflatex.fmt` 并原子落位，编译期以 `HJFY_NO_AUTO_FMT=1`、`TEXFORMATS` 与只读挂入方式复用。
- **确定性中文字体**：显式解析 `HJFY_CJK_SERIF` / `HJFY_CJK_SERIF_BOLD`（默认缩放 `HJFY_CJK_SCALE=0.92`），字体目录以只读方式挂入沙箱，避免系统字体匹配漂移。
- **PS/EPS 预处理**：沙箱外使用 Ghostscript 将 `.eps`/`.ps`/`.epsf`/`.epsi` 预转为同目录 `.pdf` 并清理显式 PS 后缀引用。
- **轻量汉化**：`expect_cjk=True` 时注入轻量的中文标题与图表名宏定义，不引入 `ctex`/`xeCJK`/`fontspec`，最大限度保留论文原始版式与字体。
- **PDF 锚点风格**：使用 `AnchorStyle.PDFLITERAL`（`\pdfliteral` 写 `/TLXC` marked-content）。

### 1.4 `XelatexEngine`（`engine/xelatex.py`）

兼容与回退引擎，面向需要 Unicode 字体链或触发 `hjfy-pdflatex` 回退的论文：

- **编译命令**：`xelatex -no-shell-escape -interaction=nonstopmode -file-line-error -recorder -output-directory=out`（非 `best_effort` 时加 `-halt-on-error`）。
- **中文支持注入**：根据论文兼容性注入 `ctex`（默认，含 `fontset=fandol,UTF8,zihao=false` 与若干防溢出/浮动体保护块）或回退到 `xeCJK` + `fontspec`。若已安装 Noto Sans CJK SC，注入的 Fandol 正文、无衬线和等宽字族通过 xeCJK 自动补缺字。已有中文排版配置的论文沿用作者的字体设置。
- **依赖与宏包**：结合 `kpsewhich`、离线 `ctan.TlpdbIndex` 与 `tlmgr --usermode install`（带文件锁与持久化查找缓存 `TEXLATE_TLMGR_CACHE`）补齐缺失宏包与字体映射（`updmap-user`）。
- **PDF 锚点风格**：使用 `AnchorStyle.XDVIPDFMX`（`\special{pdf:content ...}` 写 `/TLXC` marked-content）。

### 1.5 工具链分发（`compile/toolchain.py`）

`toolchain.py` 管理 `hjfy-pdflatex` 的发现与安装：解析顺序为 `HJFY_PDFLATEX_BIN` → 系统 `PATH` → 数据目录托管路径（`tools/`）。`texlate tools install-hjfy` 依据 `HJFY_PDFLATEX_SPEC` 按平台下载压缩包、校验固定 sha256 并原子替换落位；`TEXLATE_NO_DOWNLOAD=1` 或 CI 环境默认禁止自动下载（`TEXLATE_NO_DOWNLOAD=0` 可显式开启）。

## 2. 沙箱与子进程（`core/sandbox.py`）

编译子进程环境变量采用严格白名单透传（`core/config.py::filtered_env`），并强制注入安全参数（如 `openin_any=p`、`openout_any=p`、`shell_escape=f`、`max_print_line=10000`），调用方 `env_extra` 不得覆盖强制项。

沙箱隔离分为四种模式：

- **Linux `bwrap`**：隔离 PID/IPC/UTS/网络命名空间，丢弃全部 capability，以只读方式挂载系统与字体/格式目录，仅对工程工作目录、输出目录及受限 texmf 缓存开放写权限；设置 `TEXLATE_NO_BWRAP=1` 可在受限容器环境下显式关闭。
- **macOS `sandbox-exec`**：按 SBPL 规则拒绝读取 `$HOME` 与全局写入，白名单放行工程、输出、缓存与字体路径，并禁用网络。
- **`env` 降级模式**：无 OS 级沙箱时保留环境变量白名单与 `rlimit` 资源上限。
- **`off`**：仅限测试或显式关闭沙箱的场景。

子进程执行强制独立进程组（POSIX `start_new_session`）、资源限制（地址空间、打开文件数、CPU 时间）、有界输出读取、取消轮询以及失控输出哨兵（检测页数暴涨 `page_flood` 与 `vbox_flood`）。超时、哨兵触发、取消或异常退出均清理整棵进程组。

## 3. 预处理、版式与 LaTeX 2.09

### 3.1 通用预处理（`compile/project/prepare.py`）

`prepare_common` 在回写源码后、引擎编译前执行无条件规整，所有源码正则定位均运行在 `compile/project/mask.py::visible_tex` 等长遮蔽视图（遮盖 verbatim、注释等原样区域）上并逆序应用编辑以保持行号稳定：

- 剥离文件头异常字节与非法控制字符，将非 UTF-8 源码及 `.bib`/`.bbl`/`.bst`/`.aux` 辅助文件统一转码为 UTF-8（并截除可能被缓冲劈断的尾部残行）。
- 仅在此处统一执行一次 LaTeX 2.09 升级（`compile/project/latex209.py`：`upgrade_209` 将 `\documentstyle` 升级为对应 `\documentclass` 与兼容垫片，修复旧式数学字体切换与数学内裸引用），引擎层不再重复调用。
- 清理或中和已知的损坏中间产物与越界相对路径，复用随稿打包的 `.bbl`，并在 `xelatex` 路径下处理遗留拉丁字体与冲突驱动选项。

### 3.2 版式保护（`compile/project/layout.py`）

`apply_shared_layout` 在双引擎前施加共享的保守版式保护：

- 超高浮动体缩放保护（检测高度超过 `\textheight` 时安全缩放）。
- 将易引发图文错位的 `wrapfigure`/`wraptable` 降级为常规浮动体。
- 为缺失 `p` 选项的常规浮动体位置参数补齐 `p`，降低密集图表论文顺延堆积至文末的风险。

### 3.3 主文件定位、依赖权威与静态探测

- `compile/project/mainfile.py::find_main_tex`：在顶层深度识别含 `\documentclass` 且在 `\input` 闭包内含 `\begin{document}` 的主文件，按辅助文件降权、常见主名、目录深度与正文体量排序；无主文件时通过 `classify_no_main` 区分 LaTeX 2.09、plain TeX 与非源码。
- `compile/engine/base.py::compiled_dependencies`：以编译器实测记录（`.fls` `INPUT` 行）作为工程实际参与编译的文件集合权威，静态 `\input` 扫描仅用于首次编译失败前的兜底估算。
- `compile/project/probe.py`：提供静态 preamble 依赖探测作为诊断辅助，不阻塞主编译链。

## 4. 判定与日志分类（`compile/log/judge.py` + `compile/log/taxonomy.py`）

### 4.1 编译判定（`compile/log/judge.py`）

`judge(res, *, expect_cjk, log_text) -> Verdict` 综合退出状态、PDF 存在性、错误分类与文字层探针给出 `clean` / `partial` / `fail`：

- 超时、失控哨兵（`runaway_output`）、信号终止、驱动致命错误或无 PDF 输出均按规则降级或判 `fail`。
- `expect_cjk=True` 时经 `pdftotext` 检查 CJK 字符产出：零中文字节直接触发 `tofu_veto` 判 `fail`，避免“有 PDF 但全是豆腐块或漏译”的静默故障；少量缺字或非阻塞警告落入 `partial` 并记录 `reasons`/`notes`。
- 检查缺失字符计数（排除 `nullfont` 试排与良性扫描）、机位占位符审计与定理重述宏风险。

### 4.2 日志解析与错误分类（`core/texlog.py` + `compile/log/taxonomy.py`）

`core/texlog.py` 是 `.log` 解析的唯一底层实现，统一提取 `^!` 与 `file:line:` 错误记录、括号文件栈（含 EOF 弹出栈顶归因）及关键警告（如非法 UTF-8、U+FFFD、缺字、缺图、overfull hbox、超大浮动体）。

`compile/log/taxonomy.py` 将解析后的日志映射为规范化的 `(category, payload)` 错误类别，供判定器与修复循环消费，并支持多候选错误提取（`err_candidates`）用于首错无法直接修复时的次级匹配。

## 5. 纯 Python 自动修复循环（`compile/fix/`）

编译自动修复循环完全由类型化 Python 规则实现（无 YAML/DSL 解析器），按三阶段组织：

- **Gate 阶段（`fix/gates.py`）**：每轮分类后优先评估跨引擎与策略门控（如 `hjfy-pdflatex` 遇到段错误、Unicode 宏包冲突或大量缺字时立即中止本引擎并交由编排层切至 `xelatex`）。
- **Precheck 阶段（`fix/precheck.py`）**：编译前一次性清理明确结构问题（伪装 tar blob 展开、子文件多余 `\documentclass` 剥离、机位参数回退 `fix/slotrev/`、构建指令提取）。
- **Loop 阶段（`fix/loop.py` + `fix/shims.py`）**：在 `max_rounds`（默认 8 轮）内每轮按顺序匹配首条适用规则、应用单一修复并重编，覆盖：
    - 缺失文件与宏包：主包装提升、工程内文件归位、TikZ/PGF 库与 Babel 语言文件补装、TeX Live 宏包/TFM 安装、常见旧期刊最小垫片（`shims.py`）。
    - 图形与资产：EPS→PDF 转换与后缀松绑、大小写文件名链接、坏 PDF 资产净化、缺失图片占位。
    - 编码与中间产物：非 UTF-8 重编码、截断 `.aux`/`.toc` 清理再生。
    - 宏包与语法冲突：选项冲突合并与 `\PassOptionsToPackage` 提升、`minted` frozencache、重定义冲突修正、非 `\long` 宏遇 `\par`、全角定界符修复、`cite`/`natbib` 冲突清理。
    - 参考文献：`.bbl` 再生、版本不匹配重跑、未定义引用清缓存、`biber`/`bibtex` 后端调整。
    - 版面与溢出：基于过满警告的段落松弛、大浮动体降级、宽表自适应与长 URL 断行。

### 收敛与安全护栏

- **去重与停滞检测**：按 `(rule_id, payload)` 去重；同一错误签名连续出现达到上限且本轮无有效变更时提前退出为 `stuck`。
- **入口保底（floor snapshot）**：修复前备份入口已存在的 PDF；若修复耗尽导致无 PDF 且非策略拒绝，则恢复入口 PDF 并标记回退，防止修复使结果劣化。
- **LLM 升级钩子（`pipeline/tex/llmfix.py::LlmFixer`）**：当确定性规则无法覆盖当前错误且配置了可用模型时，作为低优先级兜底被调用。补丁应用前经过四重校验：工作目录相对路径限制、仅允许 `.tex`/`.sty`/`.cls`、禁止危险原语（`\write18`/`\directlua`/管道输入等）以及精确单次匹配替换。
- **病例沉淀（`compile/log/cases.py`）**：按需记录每轮分类、动作与终态，供离线回归与评测分析。

### 参考文献

[^f3-note]: TeXlate. [编译与修复决策](../../.agents/notes/implemented/architecture/2026-09-15-编译与修复.md). 路由、降级与回退理由。
