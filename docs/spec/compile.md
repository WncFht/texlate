# 编译、修复与文献抽取契约

`src/texlate/compile/` 负责双引擎路由、安全编译、分层自动修复及参考文献抽取，通过 `src/texlate/core/sandbox.py` 隔离 TeX 子进程。

## 总修复链与策略拒收（单源）

TeX 编排（`src/texlate/pipeline/tex/compile.py`、`pipeline/tex/run.py`、`pipeline/config.py`）对单个候选目录固定按以下顺序执行：

1. `splice_zh_tree` 与 `prepare_build`（注入共享版面与锚点；不可升级文档抛 `InjectRejectError` 并置 `reject_at="inject"`）。
2. 首轮 `compile` + `judge`；若已 `clean` 则直接进入产物打包。
3. `precheck`：当 `policy.fixloop` 开启时独立执行 4 条 `PRECHECK_RULES`（有改动时重编一次）。
4. `logfix`：当 `policy.logfix` 开启且非 `share_sourced` 时执行日志级译文挽救。
5. `fixloop`：当 `policy.fixloop` 开启时运行 `run_fixloop`（`share_sourced` 时禁用 `llm_hook`）。
6. 引擎回退：若主引擎为 `hjfy-pdflatex`、`xelatex` 在候选列表中且未触发 `inject_rejected`，当发生 Gate 强制回退、无 PDF、被信号杀死、`fail` 判定或非 `clean` 且存在被丢弃 flags 时，零重译复用 `base/` 回退到 `xelatex`。

策略拒收统一使用 `reject:<rid>` 裁决（由 `reject_verdict` 判定），输出 `status="partial"` 与 `reject_at ∈ {"route", "inject", "fixloop", "share_verify"}`：`route` 表示路由/无主文件拒收（`pipeline/tex/run.py`），`inject` 表示注入拒收（`InjectRejectError`），`fixloop` 表示修复循环拒收且未被跨引擎回退接管，`share_verify` 表示共享包对账拒收（`server/runner/`）。CLI 遇非空 `reject_at` 以退出码 `2` 结束。

## 双引擎路由与 `Engine` 协议

`compile/engine/base.py` 定义 `Engine` 协议：属性 `name`、`family`（`"pdftex"` 或 `"xetex"`）、`caps`，方法 `detect`、`prepare`、`compile`、`probe_file`、`install_file`、`rebuild_fontmaps`、`env`、`filemap`。默认常量为 `DEFAULT_TIMEOUT = 240.0`、`MAX_PASSES = 2` 与 `ADAPTIVE_PASS_CAP = 4`。`compiled_dependencies` 从 `.fls` 的 `INPUT` 记录抽取依赖（仅接受 `TEX_SOURCE_SUFFIXES` 且要求主文件在集合内）；`_natbib_restart_ready` 在冷启动作者 - 年份冲突时借用第 2 遍重排。

`compile/engine/route.py::route_project(root, prefer="auto", hjfy_enabled=True, main_rel=None)` 默认只扫描顶层主文件（无主文件时回退全部 `.tex`/`.ltx`），识别条件分支内的 Unicode 包并推迟到运行时 Gate G2。`prepare_build` 会拒绝无法升级的 LaTeX 2.09 文档（`InjectRejectError("latex209")`），依次执行 `eng.prepare` 与共享版面/锚点注入。

| 引擎                 | 模块                | 核心行为                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| -------------------- | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `HjfyPdflatexEngine` | `engine/hjfy.py`    | 6 个 CJK 字体槽（`HJFY_CJK_SERIF`/`SERIF_BOLD`/`SANS`/`SANS_BOLD`/`MONO`/`ITALIC`），`HJFY_CJK_DEFAULT_SCALE = "0.92"`，`HJFY_CJK_DEFAULT_LANG = "SC"`（`zh-TW`/`zh-HK`/`zh-Hant`/`tc` → `TC`）；fmt 缓存于 `<cache_root>/hjfy-fmt/<bin_sha12>-<tl_sha8>/pdflatex.fmt` 并以 `fcntl.flock` 串行化；Ghostscript 预转 EPS/PS；轻量本地化并剥除 `xetex` 驱动选项                                                                                |
| `XelatexEngine`      | `engine/xelatex.py` | `_adapt_xetex_text` 基于单遍 `TexMask` 适配 pdfTeX 输出控制、`\DisableLigatures`、microtype 不兼容选项、`px` 尺寸、移除 `inputenc`/`fontenc`/`CJK`/`CJKutf8`、将 `pdftex` 改写为 `xetex` 并注入 `PIXEL_COMPATIBILITY`/`XETEX_EARLY_DEFS`；`inject_xetex_cjk` 默认用 `ctex`（回退 `xeCJK`），附带 `CJK_FONT_FALLBACK`（已装时用 Noto Sans CJK SC）、`CJK_FIRST_USE_WARMUP`、`TIE_ACCENT_FIX` 与 `CJK_MATH_FALLBACK`，支持 1 跳 `\input` 前言 |

## 共享版面与锚点

`compile/project/layout.py::apply_shared_layout` 对 pdfTeX/hjfy 启用 `float_wrapfloats`，对 XeLaTeX 执行 `demote_wrapfloats` 与定理锚点垫片，并在 `expect_cjk=True` 时对双引擎同时注入 `OVERFLOW_MITIGATION`（`\emergencystretch=1.5em`）。`geomap v2` 侧车坐标机制、`\Tlx*` 宏集合与定理锚点垫片细节见 [reader-alignment.md](reader-alignment.md)。

## 工程图与前言补丁

- `compile/project/graph.py`：`ProjectGraph` 统一缓存源码、`TexMask` 与 `filecontents` 虚拟成员，提供 `iter_refs`、`iter_closure` 与 `deps_diff`（`DepsDiff`）。
- `compile/project/preamble.py`：`PreamblePatcher` 以 `Anchor`（`BEFORE_DOCCLASS`/`AFTER_DOCCLASS`/`BEFORE_DOCUMENT`）与 `sentinel_wrap` 执行幂等注入并返回 `PatchResult`；主文件不含 `\documentclass` 后的完整前言时支持 1 跳 `\input` 前言回退。
- `compile/project/prepare.py`、`mainfile.py`、`probe.py`：分别提供 `prepare_common`、主文件识别与无主文件归因（`find_main_tex`/`classify_no_main`）以及目标探针（`target_probe`）。

## 工具链、安全守卫与取消契约

`compile/toolchain.py` 的 `HJFY_PDFLATEX_SPEC` 固定版本 `0.1.4`（支持 Linux x86_64/arm64 与 Darwin arm64/x86_64）。`resolve_tool` 解析顺序为：`HJFY_PDFLATEX_BIN` → 系统 `PATH`/macOS TeX 目录 → `<数据目录>/tools/`（即 `data_root() / "tools"`，与仓库根目录无关）。`download_allowed()` 优先遵循 `TEXLATE_NO_DOWNLOAD`，否则在 `CI` 环境下默认关闭自动下载。

`src/texlate/core/sandbox.py` 强制设置 `openin_any=p`、`openout_any=p`、`shell_escape=f` 与 `max_print_line=10000`（调用方 `extra` 不得覆盖这些安全阀），默认资源限额为 `_RLIMIT_AS_BYTES = 4 GiB`、`_RLIMIT_NOFILE = 1024`、`_RLIMIT_CPU_FLOOR = 600`；失控保护阈值为 `RUNAWAY_VBOX_MIN = 30`、`RUNAWAY_VBOX_DENSITY = 4` 与 `RUNAWAY_PAGE_MAX = 10_000`。支持 4 种模式：Linux `bwrap`、macOS `sandbox-exec`、`env` 降级与 `off`。此外提供 `isolated_bwrap_wrap`（`--unshare-all`、`--clearenv`）与 `prlimit_wrap` 供实验性 `oxide` 路径复用。

- 引擎 `flags` 安全过滤（`compile/engine/base.py`）：`_split_flags` 丢弃 `-output-directory`、`-aux-directory`、`-jobname`（不含 `=` 时连同下一个参数一并丢弃）并记入 `flags_dropped`；命令行总是前置 `-no-shell-escape`；在无 OS 隔离的 `sandbox_mode == "env"` 下，额外剥除 `_SHELL_ESCAPE_FLAGS`（`-shell-escape`、`--shell-escape`、`-enable-write18`、`--enable-write18`）并记入 `flags_dropped`。
- 协作取消与进程组强杀（`core/sandbox.py`）：`run_process` 通过 `start_new_session=True` 隔离进程组，循环轮询 `should_cancel`（间隔 0.5 s），命中时抛出 `asyncio.CancelledError`；超时或任意 `BaseException`（含取消）都会执行 `os.killpg(proc.pid, signal.SIGKILL)`（不可用时退化 `proc.kill()`）并 `proc.wait()` 回收子进程树。
- `LlmHook` / `LlmFixer` 四重守卫（`src/texlate/pipeline/tex/llmfix.py`）：仅接受工作目录内的相对路径（拒绝绝对路径、`..` 与 `safe_resolve` 越界）；仅允许修改 `.tex`/`.sty`/`.cls` 文件；拒绝包含 `\write18`、`\pdfsystem`、`\directlua`、`\input|` 管道以及文件加载宏内绝对/`.`/`..` 路径的补丁；`old` 必须在目标文件中精确命中 1 次。

## 日志解析、分类与判定

日志解析、错误分类、判定阈值与 `tofu_veto` 规则统一归口于 [validate.md](validate.md)。

## 文献抽取子包 `compile/bib/`

`compile/bib/` 为纯 L1 子包（不依赖 `server`/`arxiv`/`pipeline`），产出 `BIB_SCHEMA_VERSION = 1` 的 `BibDoc`。权威顺序固定为 5 级：`.bbl`（classic 或 `biblatex`） > `.tex` 内联 `\bibitem`（绝不读取 `zh-src.zip`） > `.bib`（无 `\nocite{*}` 时按引用序过滤） > LaTeXML `en.html` > `none`。

| 模块         | 职责与主要符号                                                                                                                                                                             |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `bibtex.py`  | `parse_bib`、`RawBibEntry`、`ParsedBib`、`expand_bib_value`、`entry_uses_strings`、`string_closure`、`extract_struct_meta`、`bib_struct_fields`、`synthesize_entry_text`                   |
| `build.py`   | `BIB_SCHEMA_VERSION = 1`、`BibDoc`、`extract_bib`、`build_bib_json`、`load_raw_bib`（原稿优先：`base_dir` → `src_tar` → `zh_dir` → `zh_src_zip`）                                          |
| `extract.py` | `canon_cite_key`（剥离 `cite.(N@)?`/`bib.` 并解码 TeX `^^xx`）、`canonical_bib_lookup`、`extract_ref_ids`（复用 `core.ids`，禁止把裸 `YYMM.NNNNN` 误判为 arXiv ID）、`RefIds`、`apply_ids` |
| `parsers.py` | `parse_classic_bbl`、`parse_biblatex_bbl`、`parse_aux_file`（`\@input` 深度上限 8 且防环）、`parse_latexml_html`（标准库 `html.parser`）                                                   |
| `tex.py`     | `strip_tex_comments_protect_urls`、`tex_to_plain`、`unescape_url` 与花括号/方括号读参器                                                                                                    |

## 分层修复循环

`compile/fix/` 由纯 Python 规则组成：3 条 `GATE_RULES`（`gates.py`：G1 `hjfy_sigsegv_fallback`、G2 `hjfy_unicode_pkg_fallback`、G3 `hjfy_missing_glyph_fallback`）、4 条 `PRECHECK_RULES`（`precheck.py`：`tar_blob_extract`、`subfile_docclass_strip`、`slot_arg_revert`、`build_directive_harvest`）以及 41 条 `LOOP_RULES`（`loop.py`，调用 `ops_fs`/`ops_graphics`/`ops_pkg`/`ops_bib`/`ops_layout`；其中 `restore_support_from_src` 声明 `categories=()` 以便按条件兜底触发）。

`fixloop.py` 默认 `max_rounds = 8`、`clean_err_max = 3`、`compile_timeout = 120.0`。连续 3 轮遇到相同 `(category, payload)` 且未请求 `needs_pass` 时提前以 `stuck` 退出；收尾前先按 `_needs_final_pass` 补足交叉引用，若无可用 PDF 则在未取消时补跑一次 `best_effort` 编译；同时维护 `floor snapshot` 回归守卫——若最终 PDF 字节数跌破循环前快照的 50%，自动回滚恢复旧快照。
