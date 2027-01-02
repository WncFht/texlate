# LaTeX 管线契约

`src/texlate/latex/` 将多文件 LaTeX 源码确定性地切分为可翻译片段并回填重建，供翻译、重建与编译锚点共用。

## 核心不变量：`identity` 与 `splice-safe`

无译文重建 `reconstruct(res, None)`（等价于 `reconstruct(res)`）保持 `identity`：关闭 `glue_latin` 与 `post_fix`，逐字节还原 `res.vtex`（未发生宏展开的单文件输入即逐字节还原原始源码）。分段器单遍正向扫描且不抛异常；任何退路与兜底路径（未知命令、`body_arg_replay`、`unpaired_dollar`、未闭合环境、`ph_collision` 或动态 `\input`）都必须原样保留源字节而不破坏 `identity`。重建输出额外经 `emit.py::splice_emit_issues` 做只读一致性检查，确保回填不会静默吞掉正文或失衡花括号/环境。

## 分层与数据流

| 阶段         | 模块                                 | 输入 → 输出                               | 核心职责                                              |
| ------------ | ------------------------------------ | ----------------------------------------- | ----------------------------------------------------- |
| 词法         | `mouth.py`                           | 源码文本 → `Tok` 流                       | 3 态（S/M/N）词法切分与可撤销 `CatTable`              |
| 参数与注册表 | `argspec.py`, `tables/`              | 内置定义 / CTAN 数据 → `REGISTRY`         | 唯一 `ArgSpecIR` 与零遮蔽 `SemanticRegistry`          |
| 游标         | `cursor.py`                          | `TokenSource` / 展开切片 → `BoundArgs`    | `ArgStream`/`TokCursor`/`BridgeCursor` 与 `read_args` |
| 展开         | `gullet/`, `inputs.py`               | `Mouth` → 展开后 `Tok` 流                 | 用户宏、条件分支、声明追踪与受限 `\input`             |
| 分段         | `segmenter/`, `prose.py`, `dmath.py` | 展开流 → `ScanResult`                     | `PhType` 占位、块切分、表格拆格与投影表面             |
| 树扫描入口   | `api.py`                             | 源码目录 → `TexTreeScan`                  | `parse_tex`、`parse_file` 与 `scan_tex_tree` 分流     |
| 重建与校验   | `reconstruct/`                       | `ScanResult` + 译文 → `ReconstructResult` | 单遍 DAG 展开、锚点注入、CJK 后处理与告警             |

## 单一参数规格与语义注册表

`argspec.py` 定义唯一参数中间表示：`ParamKind` 含 14 类（`MAND`/`OPT`/`STAR`/`TEST`/`DELIM_OPT`/`DELIM_REQ`/`VERB`/`NAME`/`EMBEL`/`UNTIL`/`OPT_GROUP`/`UNTIL_GROUP`/`BODY`/`LITERAL`），`ArgRole` 含 6 类（`SKIP`/`KEY`/`COLSPEC`/`TEXT`/`OPT_TEXT`/`VERBATIM`），`SlotIdentKind` 含 4 类（`STRICT`/`LOOSE`/`SPEC`/`KVNL`），由 `ArgParam` 与 `ArgSpecIR`（及 `EMPTY_SPEC`）承载。`compile_xparse(..., strict, lex_defaults)` 编译 xparse 签名，`compile_tex_params(ptext)` 解析 TeX 参数串并强制 `#1`–`#9` 合法范围。

`tables/registry.py` 通过 `CmdFlags`、`EnvFlags`、`CmdEntry`（经 `cmd_policy` 派生 `literal`/`boundary`/`chunk-arg`/`verbatim`/`transparent`/`key`/`protect`）与 `EnvEntry`（派生 `body_role`：`math`/`verbatim`/`text`/`protect`）构建 `SemanticRegistry`。对外提供 `lookup_cmd`、`lookup_cmd_ci`、`fallback_cmd`、`lookup_env`、`cmds_with`、`envs_with` 与 `slot_specs`。`build_ctan_cmds`、`build_ctan_envs` 与 `build_registry` 强制零遮蔽：CTAN 条目与内置定义冲突或跨包重复时直接抛出 `ValueError`。

内置语义写在 `tables/builtins.py`（`BUILTIN_CMDS`、`BUILTIN_ENVS`、`ACCENT_CHARS`、`IMPORT2_CMDS`、`FILENAME_CHARS`、`COND_RX_PAT`），CTAN 扩展数据在 `tables/ctan_data.py`，列规格判定在 `tables/colspec.py`（`looks_like_colspec`）。`tables/__init__.py` 导出全局 `REGISTRY` 与只读派生视图（如 `CHUNK_ARG_NAMES`、`CITE_NAMES`、`DIMEN_TAIL_KIND`），并集中固定全局阈值：`CHUNK_MIN = 20`、`CHUNK_MAX = 4000`、`BUDGET = 100_000`、`MAX_GEN = 32`、`MAX_INPUTS = 8`。

## 词法、游标与 `read_args`

`mouth.py` 的 `CatTable` 维护 catcode 撤销栈、版本时钟与正则缓存。`Tok(kind, text, pos=(fid, start, end), gen, origin, xprotect)` 以 `.src = origin or pos` 保留源码归属；`Mouth` 支持 `from_tokens`、`resync` 与 `skip_text`。

`cursor.py` 用 `ArgStream`（`peek`/`next`/`mark`/`rewind`）统一 Gullet 与 Segmenter 的取参协议；`TokCursor` 在此基础上提供 `file_texts`、`is_stream`、`commit`、`skip_to_byte`、`scope_push` 与 `scope_pop`。3 个实现分别覆盖：

- `StreamCursor`：包装主流 `TokenSource`，保留字节级零拷贝定位。
- `SliceCursor`：承载 `gen > 0` 的宏展开切片或递归子扫描。
- `BridgeCursor`：当 `SliceCursor` 耗尽时无缝桥接 `StreamCursor` 中 `gen == 0` 且同 `origin_fid` 的尾随 token，供跨宏边界尾参吸收；结束时经 `finalize(abort=...)` 提交或回滚。

`read_args(stream, spec, strict=..., allow_single_token=..., star_ws=..., stop_on_par=..., fid=..., pos0=..., unmatched_open=...)` 返回 `BoundArgs`。Gullet 路径使用 `strict=True`（失配抛 `ArgMismatch` 并注入 xparse 默认值）；Segmenter 路径使用 `strict=False`（失配以 `matched=False` 停止，不注入默认值）。

## 宏展开与作用域所有权

`gullet/` 以混入栈 `Gullet` 组织（仅 `transparent_expand` 自动展开，不含 `env_begin`/`env_end`）。`next_expanded(eager=False)` 按“用户宏优先 → `IfCond`/`IfSetter`/`Tok`/`str` 别名 → 原语或 `if*` 分支”推进，受 `MAX_GEN = 32` 与 `BUDGET = 100_000` 约束。

- 分类：全匹配 `\begin{X}` 判为 `env_begin`，非文本前缀后尾匹配 `\end{X}` 或 `\csname endX\endcsname` 判为 `env_end`；含 `@` 的控制序列归为 `opaque`；无自然文本时按裸控制序列/数学/不透明分流；剥除 `#n` 后含自然文本则判为 `transparent_expand`，否则为 `transparent_inline`。
- 定义与声明：支持 `\def`/`\edef`/`\gdef`/`\xdef`（含 `\long`/`\outer`/`\global`/`\protected` 与 `##` 折叠），以及 `\newcommand`/`\renewcommand`/`\providecommand`/`\DeclareRobustCommand`、`\newenvironment`/`\renewenvironment`（记录 `EnvDef.body_role`）、`\newtheorem`、`\DeclareMathOperator`、xparse `*DocumentCommand`（拒绝 `n`/`v`/`b` 参数）、`\let`、`\newif` 与 `\catcode`。
- 扩展与条件：处理 `\expandafter`、`\csname`、`\noexpand`、`\ifundefined`/`@ifundefined`/`@ifxundefined`、`\romannumeral`（上限 3999）与 `\uppercase`/`\lowercase`。可求值条件覆盖 `iftrue`/`iffalse`/`ifmmode`/`ifhmode`/`ifvmode`/`ifinner`、`ifeof`/`ifvoid`/`ifhbox`/`ifvbox`、`ifnum`/`ifdim`/`ifodd`/`ifcase`、`if`/`ifcat`/`ifx` 与 `ifdefined`/`ifcsname`：可求值条件由 `process_if` 收集并选中目标分支推回流中，并以 `if:name`/`fi:name` 消费标记包裹被跳过的条件壳与分支；不可求值条件回退已预读 token 并原样保留 `\if*`/`\else`/`\fi` 字面边界 token，交由 Segmenter 同时扫描两侧分支。`ifundefined` 不计入条件嵌套深度。
- 文件引入（`latex/inputs.py`）：覆盖 `input`、`@input`、`include`、`subfile`、`includestandalone`、`import`、`subimport`、`InputIfFileExists` 与裸/加引号文件名，拒绝含 `\` 的动态路径。查找顺序为 `file_dir → root_dir → top_dir`，`resolve_tex_input` 将 `realpath` 限制在 `roots` 内，祖先栈仅断开真实环路，`MAX_INPUTS = 8`，`read_input_blob` 拒绝伪装成 tar 的二进制块；`subfile`/`includestandalone` 会剥离独立子文档外壳。
- 作用域单源：Segmenter 负责 `{`/`}` 与 `\begin`/`\end` 的 `scope_push`/`scope_pop`，Gullet 直接负责 `\begingroup`/`\bgroup`/`\endgroup`/`\egroup`，避免双重入栈。

## 模型、数学与分段器

`model.py` 定义 18 项 `PhType`（`MATH`、`DMATH`、`VERB`、`ENV`、`CITE`、`REF`、`LABEL`、`URL`、`GRAPHICS`、`BIB`、`CMD`、`HREF`、`MACRO`、`AUTHOR`、`COMMENT`、`COND`、`ENVTAG`、`EXPAND`）、6 位 `SiteFlags`（`IN_PREAMBLE`、`IN_ENV_ARGS`、`IN_ALIGN_PRE`、`IN_SOUL_CS`、`IN_NONTEXT_CS`、`IN_MOVING_CTX`）、`PhMeta`（`inner_start`、`body_start`、`close_start`、`tail_punct`、`punct_insert_pos`、`is_subequations`）、`Piece`、`Chunk`、`ScanResult`（含 `input_dyn`、`doc_begin`、`ph_meta`）与 `ScanState`。`dmath.py` 的 `build_dmath_meta` 与 `dmath_inner_mark_pos` 统一计算行间公式内部锚点位置与尾标点插入位（锚点宏契约见 [reader-alignment.md](reader-alignment.md)）。`prose.py` 提供 `PROSE_CONTEXTS`、`FUNCWORDS`（至少 3 个互异虚词）与纯词法判据 `is_translatable_cell`（至少 4 词且 18 个 ASCII 字母，剔除高数字占比、逗号词表、人名、标识符与 `technical_payload`）。

`segmenter/` 组合扫描状态、主流分派、环境拆格与散文挖掘：

- 状态与表面：维护虚拟全文账本、双轨 run（仅在 run 固化为 chunk 时惰性写入 `ph_map`/`ph_meta`）与展开组 `BridgeCursor`；`surface.py::project_chunk_surface` 将声明、缩进代码、等宽行、行内代码与软换行投影为译文表面。
- 主流分派与尾参：前言模式、消费标记与展开组启停由分派循环驱动；`tail_scan.py` 提供确定性 LL(1) 尾参扫描（`TAIL_CAP = 512`），覆盖 `dimen`/`count`/`assign`/`boxspec`/`rule`/`font`/`arith` 7 类及 `\dimexpr`/`\glueexpr`/`\numexpr`/`\muexpr`，以及 `scan_bsbs_opt`、`is_bsbs_opt_content`、`scan_foreach_tail_cursor`（`FOREACH_NAMES`：`foreach`、`pgfplotsforeachungrouped`）与 `scan_tikz_tail_cursor`。
- 表格与散文：表格环境（`tabular`/`tabular*`/`longtable`）在花括号深度 0 原生拆出可译单元格（`context="table_text"`）并重编序号；未知命令经尾参扫描、`keyarg_tail`、`FOREACH_NAMES`、`REGISTRY.fallback_cmd`、`ommmmmm` 探测（含 `body_arg_replay` 守卫）后回退原样字面量。未配对 `$` 记为 `CMD` 并报 `unpaired_dollar`。
- `api.py::scan_tex_tree`：跳过点文件、`.rtx.tex` 与伪装 tar 的二进制输入，将 `.code.tex` 归为 `support`，经 `file_has_prose` 过滤后按主文件 `\input` 闭包裁剪不可达文件（存在 `input_dyn` 或解析失败时 fail-open 保留）。

## 重建、后处理与校验

`reconstruct/core.py` 的 `reconstruct_doc`、`reconstruct_with_spans`、`reconstruct` 与 `make_snippet_expander` 返回 `ReconstructResult(text, chunk_spans, dangling_ph)`：按 `trans_map → ph_map → chunks → literal` 单遍 DAG 展开，原地折叠 `DMATH` 尾标点，并在启用译文时执行 `apply_post_fixes_mapped`。

`reconstruct/fix.py` 基于单遍 `TexMask.build(s)`（`src/texlate/core/texscan.py`）按优先级执行双花括号清理、CJK 与宏间距、标点闭合与断行（插入 `\hskip 0pt\relax` 并屏蔽 PDF 字符串/URL/引用参数）、CJK 黏合及混排括号修正；`transform_zh_chunk` 依次恢复行首命令、修正 Unicode 数学字符并处理拉丁条目。跨度同步由 `apply_post_fixes_mapped` 与 `src/texlate/core/text.py::apply_edits_mapped` 维护。句级与公式级 `\Tlx*` 锚点协议（`sent_mark.py`、`math_mark.py`、`mark.py`）统一归口于 [reader-alignment.md](reader-alignment.md)。

`emit.py::splice_emit_issues` 对输入/输出各建一次 `TexMask`，仅报告不改写：花括号失衡 `emit_brace_skew`、环境未配对 `emit_env_unpaired`、译文命中低于 90% 的 `emit_trans_dropped`、`emit_fffd` 与 `emit_c1_ctrl`。`validate.py` 提供 `validate_translation`（`TranslationVerdict`）与 `validate_result`。

## 扩展点与失败边界

| 场景                     | 扩展入口或行为                                             | 失败边界                                                                  |
| ------------------------ | ---------------------------------------------------------- | ------------------------------------------------------------------------- |
| 新增内置命令/环境        | 修改 `tables/builtins.py` 并复用 `CmdFlags`/`EnvFlags`     | CTAN 重复或遮蔽内置条目抛 `ValueError`                                    |
| 新增复杂命令参数         | 在 `argspec.py` 语义下填写 `ArgSpecIR`，不绕开 `read_args` | `compile_tex_params` 拒绝越界参数号；xparse 声明拒绝 `n`/`v`/`b`          |
| 动态 `\input` 或异常展开 | `input_dyn` 触发不可达裁剪 fail-open                       | 路径逃逸 `roots`、成环或超 `MAX_INPUTS`/`MAX_GEN`/`BUDGET` 时截断并记告警 |
| 未知命令含体参误吞       | 未知命令 `ommmmmm` 探测                                    | 触发 `body_arg_replay` 时回退字面量并保留正文                             |
