# 校验与日志归因契约

范围：`src/texlate/latex/reconstruct/validate.py`（解析与回写结构校验）、`src/texlate/llm/validate/`（纯 Python 规则校验与否决网）、`src/texlate/compile/log/`（单遍日志解析、判决、分类表与 case 沉淀）与 `src/texlate/pipeline/tex/logfix.py`（日志归因与点名重译）。翻译编排归 [translate.md](translate.md)；编译引擎与修复循环归 [compile.md](compile.md)；解析与占位符语义归 [latex-pipeline.md](latex-pipeline.md)。

## 0. 总则

校验链坚持**“出 PDF 不等于成功”**：占位符丢失可能零错误编译而静默删正文，也可能产出无中文字节的异常 PDF[^texglot]，因此块级校验独立于编译器执行。

- **原文 - 译文相对判定**：译文不得比原文更差；原文自带的失衡允许继承，仅拦截译文引入的新增损伤。
- **纯 Python 零外部运行时依赖**：块级校验仅用标准库静态词法与正则，保证 CLI、服务端与评测口径一致。
- **跨层正交**：结构回写校验、块级规则校验、编译日志解析裁决与成品 PDF 文本统计互为补充。

## 1. 解析与回写层校验（`latex/reconstruct/validate.py`）

- `validate_result(res)`：检查 `pieces` 无缝覆盖 `res.vtex`（无 `pieces_gap`），从 `protected_tex` 做可达性闭包校验（无 `dangling_chunk_ref`、`dangling_ph`、`orphan_chunk`、`dead_ph`）。
- `validate_translation(chunk, text)`：以 `PH_RX` 核对 `chunk.placeholders`（缺省从 `chunk.content` 提取）的多重集，返回 `TranslationVerdict(ok, missing, extra)`。

## 2. 块级规则校验与否决网（`llm/validate/`）

模块构成：`__init__.py`（`RULES`/`PROSE_RULES`/`VETO_NETS`/`PROSE_VETO_NETS`/`veto_nets_for` 注册与入口）、`base.py`（`Severity`、`Issue`、`RulesReport`、词法扫描与惰性上下文视图）、`tex.py`（占位符与 TeX 结构/控制序列/字面规则）、`prose.py`（回声、长度、残英、注释 EOF 与协议回显）、`tables.py`（`MATH_CS`、`DANGEROUS_CS`、`STRUCT_CMDS`、`FRAGILE_BS`、`FRAGILE_CHARS`、`ECHO_SIGS` 与阈值常量）。

`validate_pair(src, zh, *, domain="latex") -> RulesReport` 按表序执行检查；`report.ok` 仅在无 `Severity.ERROR` 时为真（`WARN` 不阻塞）。`pair_feedback(src, zh, domain=...)` 仅拼接 `ERROR` 消息注入重试提示。

| 顺序 | 规则             | `prose` 域 | 校验内容                                                                                                                      | 严重度                                                                     |
| ---- | ---------------- | ---------- | ----------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| 1    | `placeholder`    | 启用       | `PH_ANY_LIKE_RX` 多重集差分（`fold_core=True`，零豁免）、Kuhn `lev<=2` 拼错配对、注释区臆造、`BIBITEM`/`COMMENT` 行锚         | 缺失/多余/拼错/注释臆造/锚错→error；仅乱序→warn                            |
| 2    | `brace`          | 跳过       | 注释豁免后的 `{}` 最小前缀深度与净余额（相对原文）                                                                            | 透支/净余额不等→error；仅开闭次数异→warn                                   |
| 3    | `env`            | 跳过       | `\begin`/`\end` 栈配对、未闭合与环境名多重集相对差分                                                                          | 多余 `\end`/错配/未闭合/新增或丢失 `\begin`→error；净多 `\end`→warn        |
| 4    | `key`            | 跳过       | `cite`/`ref`/`label`/`bibitem`/`bibliography*`/`add*bib` 键多重集                                                             | 漏键→error；新增键→warn                                                    |
| 5    | `math`           | 跳过       | 未转义 `$`、`\(...\)`、`\[...\]` 相对计数一致性                                                                               | 计数不等→error；继承奇数 `$`→warn                                          |
| 6    | `same_source`    | 启用       | 剥占位符/控制序列归一化后 `src==zh` 且拉丁主导（`est_src>=10`，豁免 `[[BIB_`、专名列与纯非语言串）                            | error                                                                      |
| 7    | `length`         | 启用       | `est_src>=10` 时 token 代理比超出 `[0.30, 3.00]`（专名列上限 `4.00`）；`lat>=8` 时 CJK 占比 `<0.30`                           | 比例越界→error；低 CJK→warn                                                |
| 8    | `residual_en`    | 启用       | `residual_en_net`：仅在含 CJK 译文中检测 Tier-A（`est>=10` 且见于原文）与 Tier-B（`>=8` 词、`>=40` 拉丁且不见于原文）         | error                                                                      |
| 9    | `macro`          | 跳过       | 控制序列双向差分与脆弱间距（`FRAGILE_BS`: 反斜杠 + 空格 `\,` `\;` `\:` `\!`，`FRAGILE_CHARS`: `~`）                             | 新增（含非 ASCII 熔合/结构宏）/间距命令丢失→error；`~` 或非结构宏丢失→warn |
| 10   | `item_glue`      | 跳过       | `\item` 与大写字母粘合成非法控制序列（相对原文净增）                                                                          | warn                                                                       |
| 11   | `ph_in_cs`       | 跳过       | `\cs名[[..]]字母` 双侧夹持标记净增                                                                                            | error                                                                      |
| 12   | `bare_cs`        | 跳过       | 数学域外新增 `MATH_CS` 或与原文前缀（长度 `>=3`）粘合且含大写的新增控制序列                                                   | error                                                                      |
| 13   | `dangerous_cs`   | 跳过       | 新增 `DANGEROUS_CS`（IO/定义覆写/catcode/装包/模式切换，数学域不豁免）                                                        | error                                                                      |
| 14   | `protocol_echo`  | 启用       | 净增 `ECHO_SIGS` 或 `UNTRUSTED_TAG_RX`（`<untrusted_source[_hex]>`）                                                          | error                                                                      |
| 15   | `comment_eof`    | 跳过       | 译文尾段净增未终结 `%` 注释或尾置 `[[COMMENT_n]]`                                                                             | error                                                                      |
| 16   | `unsafe_literal` | 跳过       | 新增 URL 或文本域新增未转义特殊字符（`_`、`^`、`&`、`#`，豁免数学及 `\url`/`\href`/`\path`/`\ensuremath`/`\detokenize` 参数） | error                                                                      |

`residual_en_net` 统一豁免 `[[BIB_`、`technical_payload` 与 `keep_verbatim_run`（人名/地址列）；对见于原文的 Tier-A 片段另豁免 `\ttfamily` 块、小写逗号标识符清单（`ident_list_run`）与代码声明片段。实测边界见 [解析与校验实验](../research/2026-10-16-解析与校验实验.md)[^rules-lab]。

### 否决网（`VETO_NETS`）

`VETO_NETS` 为固定 6 条否决网枚举面，`CACHE_VETO_RULES = frozenset(n.mirror_rule for n in VETO_NETS)` 为其对应的固定 6 元镜像集合；运行时由 `veto_nets_for(domain)` 选择 `VETO_NETS`（6 条）或 `PROSE_VETO_NETS`（2 条）：

| 网名（`name`）   | `mirror_rule`    | `prose` 域 | 命中行为                                               |
| ---------------- | ---------------- | ---------- | ------------------------------------------------------ |
| `leftover_ph`    | `placeholder`    | 启用       | 拒写/驱逐缓存，或 `apply_veto` 降为 `fault` 并回退原文 |
| `ph_in_cs`       | `ph_in_cs`       | 跳过       | 同上                                                   |
| `bare_cs`        | `bare_cs`        | 跳过       | 同上                                                   |
| `residual_en`    | `residual_en`    | 启用       | 同上                                                   |
| `dangerous_cs`   | `dangerous_cs`   | 跳过       | 同上                                                   |
| `unsafe_literal` | `unsafe_literal` | 跳过       | 同上                                                   |

`latex` 域启用全部 6 网，`prose` 域（`PROSE_VETO_NETS`）仅启用 `leftover_ph` 与 `residual_en`。公开入口：`has_veto`（缓存读写过滤）、`check_veto`（返回首条命中的 `(net_name, warn, reason)`）、`apply_veto(r, domain=...)`（仅拦截 `ok`/`partial`，命中时置 `status="fault"`、回退 `source` 并在 `attempts>0` 时补 `error_kind="validate"`）。

## 3. 编译日志解析、裁决与分类（`compile/log/`）

### 单遍日志解析（`texlog.py`）

`parse_log_text` / `parse_log_file` / `parse_comp_log` 基于 `iter_log_events` 单遍扫描 `.log` 产出 `ParsedLog`（缓存于 `CompRes.parsed_log`）：

- **双格式错误识别**：`match_error_line` 同时识别 `^!` 行与 `-file-line-error` 的 `file:line: msg` 行（排除 `LaTeX|Package|Class ... Warning` 与 `==>` 尾行）。最多留存 `MAX_STORED_ERRORS=200` 条记录（`CTX_LINES=8` 上下文，`attribution_dict()` 导出前 `MAX_ATTR_ERRORS=50` 条错误与每类至多 `MAX_WARN_SAMPLES=5` 条告警），末尾 30 行存为 `tail`。
- **文件栈与 EOF 归因**：`update_file_stack` 与 `patch_graphic_top` 维护输入文件与图形栈（豁免 `Missing character: There is no (` 中的字面括号）；`File ended while scanning` 在 `EOF_POP_WINDOW=16` 行内恢复最近弹栈文件为 `eof_file`。
- **告警枚举与产生者归因**：`WarningKind` 统一 14 类信号（`INVALID_UTF8`、`FFFD_GLYPH`、`MISSING_CHAR`、`MISSING_CHAR_NULLFONT`、`MISSING_CHAR_CJK`、`MISSING_GRAPHIC`、`DEGRADED_FILE`、`OVERFULL_HBOX`、`OVERFULL_VBOX`、`FLOAT_TOO_LARGE`、`UNDEF_REF`、`BBL_VERSION`、`RERUN`、`THM_RESTATE`）。`invalid_utf8` 按工程文件归属（`is_project_file`）与 DOS-EPS 判定（`is_dos_eps`）将系统 texmf 与 DOS-EPS 噪声分流至 `warnings.sys_hits`，不误罚工程。`Missing character:` 向后最多拼 2 行续行，单列 `nullfont` 试排、C0/DEL 连续扫描（25+ 连续命中）、`U+FFFD` 与 CJK 码点，净门控计数写入 `misschar_gate`。
- **暴走与中途终止**：`is_runaway_output` 检测页码暴走与 `\vbox`/`\output` 密度超限；解析器另捕获 `Emergency stop`、`Fatal error` 等中途退出。

### 终态裁决（`judge.py`）

`judge_compile`（别名 `judge`）只消费 `ParsedLog`，阈值：`CLEAN_ERR_MAX=3`、`CJK_MIN_CHARS=20`、`DEAD_GLYPH_MIN=20`。终态判定要点：

- 超时（含失控哨兵 `sentry:`）、无 PDF 一律提前返回 `fail`（`killed_by_signal`、`driver_fatal` 等理由同步记录）。
- 有 PDF 时，检查 `n_errors > 3`、`log_truncated`、相对 `baseline_pdf_bytes` 体积缩水 `<50%`、`cat in DIRTY_FIRST_CATEGORIES`、`warnings.engine_hits`、净缺失字形（扣除 `baseline_missing_chars`）与 `died_mid_doc`；任一命中计入 `reasons`。
- `expect_cjk=True` 时调用 `pdf_text_stats`（`pdftotext`）抽取 `(cjk_chars, dead_chars)`：`dead_chars >= DEAD_GLYPH_MIN`（`20`）追加 `dead_glyphs:ufffd×{dead}` 理由；`cjk_chars == 0` 追加 `cjk_chars=0`、记录 `tofu_veto` 备注并直接强制判 `fail`；`0 < cjk_chars < CJK_MIN_CHARS`（`1..19`）仅追加 `cjk_chars<20 ({cjk})` 理由而不触发 `tofu_veto`，因此降为 `partial`；`pdftotext` 缺失或失败时 `cjk_chars = -1`，不会触发 `tofu_veto`（无净缺失字形记备注 `cjk_unverified(pdftotext absent)`，存在净缺失字形则追加理由 `cjk_unverified+missing_chars`）。
- 其余情形下，零理由为 `clean`，否则为 `partial`。

### 错误分类与 case 沉淀（`taxonomy.py`、`taxonomy_rules.py`、`cases.py`）

`classify_parsed_log` 按 `timeout`/`runaway_output` → `TAXONOMY_HEAD`（含 `capacity`/`undefined_cs` 专用扫描与 `pdftex_prim` 子分类）→ `TAXONOMY_TAIL`（支持 `preempts` 抢占弱分类）→ `WARN_TAXONOMY_PRIORITY` 顺序归类。`DIRTY_FIRST_CATEGORIES` 为 `judge.py` 与 `fixloop.py` 共享的脏首错单源。`classify_logfix_bucket` 将错误映射至 `infra`（绝对优先）、`struct`、`filelevel` 或 `None`。`CaseSink` 提供带线程锁与 `append_jsonl` 文件锁的 `cases.jsonl` 追加落盘。

## 4. 日志归因与点名重译（`pipeline/tex/logfix.py`）

首次编译未获 `clean` 且开启 `logfix`（`TEXLATE_NO_LOGFIX=1` 可关）时，`alogfix_round` 在 `fixloop` 之前尝试将错误归因回译文块并点名重译：

1. **跨度映射（`LogAttr` / `chunk_spans`）**：懒加载源文件文本、行偏移与 `chunk_db_id` 字节区间；若磁盘文本已含锚点或注入偏移，自动剥离双侧 `SEQ_MARK_RX` 重对齐。
2. **错误归因（`attr_localize`）**：跳过 `baseline_sigs`（原文基线已存在的 `head|culprit` 签名），最多扫描前 50 条错误；`infra` 桶直接豁免，携带自原文的 `Undefined control sequence` 豁免；`struct` 桶禁用近邻窗口（仅精确匹配），其余按 4000 字符近邻窗口归因；EOF 或 `filelevel` 且块数 `<= LOGFIX_MAX_CHUNKS`（`10`）时全文件归因（EOF 超限只取末块）。
3. **重译与重回写（`retranslate_hits` / `resplice_files`）**：最多并发 4、总量封顶 `cap`（默认 `LOGFIX_MAX_CHUNKS=10`）调用 `pipe.retranslate_chunk`；候选通过校验记 `retranslated` 并清掉该块 `sent_groups`，失败则弹出译文回退原文，传输异常保留原译。`resplice_files` 经 `candidate_write` 隔离写入受影响文件；改动主文件时重新 `prepare_build` 且在 `finally` 中失效主文件旧字节区间。
4. **顽固块回退**：重编译后若仍非 `clean`，对仍被归因且属于本轮采纳集合（`adopted`）的分块自动弹出译文回退原文并再重拼重编译一次。

## 5. 修复链入口与状态词表

`pipeline/tex/compile.py::build_revision` 的整体修复链顺序与 `reject` 策略拒收语义见[编译契约](compile.md)；阶段间胜负比较统一使用 `pipeline/tex/logfix.py::VERDICT_RANK`（`{"clean": 3, "partial": 2, "fail": 1, "reject": 0}`）。

| 域       | 字段/常量                | 取值                                                             | 定义位置                               |
| -------- | ------------------------ | ---------------------------------------------------------------- | -------------------------------------- |
| 规则校验 | `Severity`               | `error` / `warn`                                                 | `src/texlate/llm/validate/base.py`     |
| 否决网   | `CACHE_VETO_RULES`       | 固定 6 元集合（镜像 `VETO_NETS`）                                | `src/texlate/llm/validate/__init__.py` |
| 域选择   | `veto_nets_for(domain)`  | `VETO_NETS`（6 条，`latex`）/ `PROSE_VETO_NETS`（2 条，`prose`） | `src/texlate/llm/validate/__init__.py` |
| 日志解析 | `ParsedLog`              | `n_errors`、`errors`、`warnings`（含 `redlines`/`sys_hits`）     | `src/texlate/compile/log/texlog.py`    |
| 编译判决 | `Verdict.status`         | `clean` / `partial` / `fail`                                     | `src/texlate/compile/log/judge.py`     |
| 归因桶   | `classify_logfix_bucket` | `infra` / `struct` / `filelevel` / `None`                        | `src/texlate/compile/log/taxonomy.py`  |

### 参考文献

[^texglot]: TeXlate 调研档案：归一化、缓存键、重试阶梯与沙箱实测。[research/2026-10-16-编译与修复实验.md](../research/2026-10-16-编译与修复实验.md)

[^rules-lab]: TeXlate 调研档案：校验规则设计与对抗实测。[research/2026-10-16-解析与校验实验.md](../research/2026-10-16-解析与校验实验.md)
