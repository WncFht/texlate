# 校验与日志归因契约

范围：`src/texlate/xlat/validate/`（纯 Python 规则校验与缓存拦截网）、`src/texlate/core/texlog.py`（编译日志解析与红线告警单源）、`src/texlate/pipeline/tex/logfix.py`（编译日志归因与点名重译）、`src/texlate/latex/reconstruct/validate.py`（解析与回写结构校验）。翻译编排归 [translate.md](translate.md)；编译引擎与修复循环归 [compile.md](compile.md)；解析与占位符语义归 [latex-pipeline.md](latex-pipeline.md)。

## 0. 总则

校验链的基本立场是**“出 PDF 不等于成功”**：占位符大面积丢失仍可能零错误编译而静默删除正文，也可能产出无中文字节的异常 PDF[^texglot]，因此校验必须独立于编译运行。

共同原则：

- **原文 - 译文相对判定**：译文不得比原文更差；原文自带的语法不平衡允许继承，仅拦截译文引入的新增损伤。
- **纯 Python 零外部运行时依赖**：块级校验完全由标准库实现的静态规则与拦截网完成（不依赖外部 Node/tree-sitter 子进程），保证 CLI、服务端、评测与 Zotero 本地自启行为一致且无环境漂移。
- **跨层正交验证**：解析回写校验、块级规则校验、编译日志归因与成品文字层判定分属不同层次，互为补充。

## 1. 解析与回写层校验（`latex/reconstruct/validate.py`）

上游解析与回写层提供两项基础校验（完整语义见 [latex-pipeline.md](latex-pipeline.md)）：

- `validate_result(res)`：验证切片无缝覆盖原始文档（无 `pieces_gap`），检查保护模板到占位符与子块的引用完整性（无悬空占位符、孤儿块或死引用）。
- `validate_translation(chunk, text)`：验证 `chunk.placeholders` 多重集在译文中完整保留，输出缺失与多余集合。

## 2. 块级规则校验（`xlat/validate/`）

`xlat/validate/main.py::validate_pair(src, zh) -> RulesReport` 整合以下子模块：`ph.py`（占位符与行锚）、`struct.py`（花括号、环境与数学定界符）、`cs.py`（控制序列、危险宏与粘连）、`prose.py`（回声、长度比例、残余英文与标点）、`guard.py`（协议回显与注释/EOF 边界）、`lex.py`（词法扫描原语）与 `report.py`（`RulesReport` 与结构化反馈）。

`report.ok` 为 `True` 时译文进入回写；为 `False` 时经 `pair_feedback(src, zh)` 生成结构化纠错提示，注入重试阶梯的 `previous_validation_error` 字段。

| 检查项           | 校验内容                                                                                  | 级别                                 |
| ---------------- | ----------------------------------------------------------------------------------------- | ------------------------------------ |
| 占位符与行锚     | `[[TYPE_n]]` 多重集比对、编辑距离 ≤ 2 拼错配对、BIBITEM/COMMENT 行锚保护与注释区多余检测  | 缺失/多余/拼错/锚错→error；乱序→warn |
| 花括号平衡       | 转义 `\{\}` 与 `%` 注释豁免后的 `{}` 前缀深度与净余额（相对原文）                         | 失衡→error；净额一致但次数异→warn    |
| 环境配对         | `\begin`/`\end` 栈配对与环境名多重集相对比对                                              | 未闭合/错配/新增环境→error           |
| 引用与标签键     | `\cite*`、`\*ref`、`\label`、`\bibitem`、`\bibliography` 键集合比对                       | 漏键→error；新增键→warn              |
| 数学定界符       | 未转义 `$` 与 `\(...\)`/`\[...\]` 相对配对检查                                            | 数量不匹配→error                     |
| 原文回声         | 归一化后译文几乎等同原文（豁免极短段、参考文献与专名列）                                  | error                                |
| 长度与中文占比   | 译文/原文长度比边界及 CJK 占比下限                                                        | 越界→error；低 CJK→warn              |
| 残余英文         | 译文中大段未翻译英文净量检测                                                              | error                                |
| 控制序列完整性   | 新增未知控制序列（含非 ASCII 融合）、结构宏损坏及脆弱间距命令（`\`/`\,`/`\;`/`~` 等）丢失 | 新增/关键丢失→error；其余丢失→warn   |
| 列表粘连         | `\item` 与后续正文异常粘连                                                                | warn                                 |
| 占位符入控制序列 | 占位符与控制序列融合（如 `\cmd[[MATH_1]]`）                                               | error                                |
| 裸控制序列       | 数学控制序列泄露至文本模式或命令粘连                                                      | error                                |
| 危险控制序列     | 净增 IO/定义覆写/catcode/外部执行等 `DANGEROUS_CS`                                        | error                                |
| 字面内容         | 新增网址或普通文本中新增未转义下划线                                                      | error                                |
| 协议回显         | 拦截纠错提示模板段标（`[Original]`/`[Translation]`/`[Error]`）及内部校验报错词回显到译文  | error                                |
| 注释与 EOF 边界  | 行尾 `%` 注释截断或 EOF 异常吞并                                                          | error                                |

`CACHE_VETO_RULES`（`xlat/validate/main.py`）定义缓存写入与读取的六类硬否决规则：`placeholder`、`ph_in_cs`、`bare_cs`、`residual_en`、`dangerous_cs`、`unsafe_literal`。实测验证见 [解析与校验实验](../research/2026-10-16-解析与校验实验.md)[^rules-lab]。

新译、段缓存与断点共用占位符错误检查。缺失、额外重复、拼错和结构锚点损坏都拒绝复用。仅涉及合法语序调整的警告不阻止交付。结构合格仍需独立检查数学变量和引用归属。

## 3. 拦截网（`xlat/validate/veto.py`）

`veto.py` 定义统一拦截注册表（`VetoNet`），与 `CACHE_VETO_RULES` 保持六项镜像：`leftover_ph`、`ph_in_cs`、`bare_cs`、`residual_en`、`dangerous_cs`、`unsafe_literal`。公开入口：

- `has_veto(src, zh) -> bool`：用于段级缓存命中/写入过滤，阻止异常译文进入或污染缓存。
- `check_veto(src, zh) -> tuple[str, str, str] | None`：返回命中的网名、告警代码与诊断摘要，供重译与日志归因调用。
- `apply_veto(r: ChunkResult) -> bool`：在翻译编排收尾与断点续跑恢复时对 `ChunkResult` 执行兜底拦截，命中则标记失败并回退原文。

## 4. 编译日志解析与告警（`core/texlog.py`）

`core/texlog.py` 统一承担 `.log` 文本解析与告警抽取，供 `compile/log/judge.py`、`compile/log/taxonomy.py`、`compile/fix/fixloop.py` 与 `pipeline/tex/logfix.py` 共享：

- **双格式错误识别**：同时识别传统 `^!` 行与 `-file-line-error` 输出的 `file:line:` 行，并排除各类 `Warning` 与汇总尾行。
- **文件栈与 EOF 归因**：按括号栈跟踪出错时的活动文件；面对 `File ended while scanning` 等弹栈错误，从错误行前邻近弹出的文件恢复肇事文件（`eof_file`）。
- **关键警告扫描**：识别非法 UTF-8、U+FFFD 替换符、缺失字形（排除 `nullfont` 试排，区分 CJK 码位）、缺失图片、overfull hbox 与超大浮动体，并将来自系统 texmf 或 DOS-EPS 的噪声降级为系统观察项（`warnings_sys`），不误罚论文工程。

## 5. 日志归因与点名重译（`pipeline/tex/logfix.py`）

当首次编译报错时，`pipeline/tex/logfix.py` 在确定性 `fixloop` 之前先尝试把编译错误定位回具体译文块并点名重译（避免 `fixloop` 的源码改写被重回写覆盖）：

1. **跨度映射（`chunk_spans`）**：重建各源文件与译文块的字符/行偏移索引。
2. **错误归因（`LogAttr` / `attr_localize`）**：将日志错误定位到目标文件与行号窗口，并应用豁免规则：
   - 基础设施类错误（缺失宏包/字体/图片等）不归罪于译文；
   - 原文基线已存在的错误签名（`err_signatures`）予以豁免；
   - 单轮受控重译块数设上限（`LOGFIX_MAX_CHUNKS`）。
3. **重译与重回写（`retranslate_hits` / `resplice_files`）**：对命中块带编译错误上下文定向重译（每块至多一次，失败或校验不通过则回退原文），随后重新回写并重新执行预处理与中文注入。
4. **回退验证**：若重译后效果不及预期或回退原文，重新编译判定以确保交付树状态准确。环境变量 `TEXLATE_NO_LOGFIX=1` 可关闭该阶段。

## 6. 修复链顺序与状态词表

L2 编排层（`pipeline/tex/run.py`）的编译修复顺序固定为：**`precheck` → `logfix` 日志归因重译 → `fixloop`（含可选 `llmfix` 升级）→ 跨引擎回退（`hjfy-pdflatex` → `xelatex`）**。跨阶段比较使用单调等级防退化，确保最终交付不劣于已获得的更优编译结果。

| 域       | 字段                      | 取值                                             | 定义位置                  |
| -------- | ------------------------- | ------------------------------------------------ | ------------------------- |
| 规则校验 | `RulesReport.ok` / 严重级 | `error` / `warn`                                 | `xlat/validate/report.py` |
| 拦截网   | `check_veto`              | 5 类硬否决网（命中即拒绝缓存/回退原文）          | `xlat/validate/veto.py`   |
| 日志解析 | `ParsedLog`               | `n_errors`、`errors`、`warnings`、`warnings_sys` | `core/texlog.py`          |
| 编译判决 | `Verdict.status`          | `clean` / `partial` / `fail`                     | `compile/log/judge.py`    |

### 参考文献

[^texglot]: TeXlate 调研档案：归一化、缓存键、重试阶梯与沙箱实测。[research/2026-10-16-编译与修复实验.md](../research/2026-10-16-编译与修复实验.md)

[^rules-lab]: TeXlate 调研档案：校验规则设计与对抗实测。[research/2026-10-16-解析与校验实验.md](../research/2026-10-16-解析与校验实验.md)
