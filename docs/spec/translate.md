# 翻译编排与缓存契约

范围：`src/texlate/xlat/`（翻译编排、批量协议、占位符、提示词、术语表、重试阶梯、网关客户端与规则校验）、`src/texlate/pipeline/tex.py`（树级翻译装配）与 `src/texlate/pipeline/share.py`（缓存与共享键）。校验细节见 [validate.md](validate.md)；编译、预处理与修复见 [compile.md](compile.md)；上游解析与占位符产出见 [latex-pipeline.md](latex-pipeline.md)。

## 0. 总览

```text
latex.api.scan_tex_tree (chunks[])
  → 断点、缓存命中和篇内去重
  → 术语表四层物化 + 文档级过滤 + 占位符清单行
  → 按 chunk kind 装配 system prompt
  → 全量装箱成批 / 超长块切分 → 并发 worker 池 + 重试阶梯 → xlat/validate 即时校验与拦截网
  → reconstruct 回写源码 → compile/prepare 预处理与注入 → 编译 + logfix + fixloop
```

核心原则：**出 PDF 不等于翻译成功**。占位符完整性、残余英文、危险控制序列与中文产出判定独立于编译器运行[^texglot]。

## 1. 编排入口与主流程（`xlat/pipeline/`）

`xlat/pipeline/runner.py::XlatPipeline.run` 驱动树级翻译，经 `pipeline/tex.py` 供 CLI、服务端运行器（`server/runner/tex.py`）与评测共用。

执行阶段：

1. **断点恢复**：载入已有状态（仅 `ok`/`partial` 视为已完成；原文变化触发重译，且恢复条目必须通过 `xlat/validate/veto.py` 拦截网复核）。
2. **分流**：纯占位符块直接跳过；`[[BIB_` 前缀块原文透传并记告警；超过长度硬上限（`CHUNK_HARD_LIMIT=6000`）的长块按安全句界切分为子块翻译再拼回。
3. **缓存和术语**。先查询段缓存并去重。开启自动抽词后，只有存在未命中的普通块或切分块时才发起抽词请求。候选文本仍取自全文，优先使用摘要与节标题。随后按论文类目过滤术语表、提取上下文并冻结前缀。
4. **装箱与调度（`pipeline/batch.py` / `single.py` / `ledger.py`）**：按 `kind` 分组装箱，首发单个请求预热提示词前缀缓存，随后由并发 worker 池（`DEFAULT_CONCURRENCY=10`）并行消费队列并实时落账。

## 2. 块类型与提示词（`xlat/prompts.py`）

支持六种块类型：`para`、`caption`、`section_title`、`abstract`、`table_text`、`env_text`。`build_system_prompt` 按固定顺序装配：公共指令头、块类型任务句、可选论文上下文、编号约束规则（含范围、保护 LaTeX、转义字符、样式命令、块类型专项约束、输出纯净度、标点与空格、控制序列边界、译文质量、防提示注入、占位符规则、人名保留与批量协议）以及末尾 `<Glossary>` 块[^prompt-gloss]。

- 纠错重译使用专用 `_CORRECTOR_SYSTEM` 与 `[Original]` / `[Translation]` / `[Error]` 三段式用户输入。
- `PROMPT_VERSION` 进入文件级缓存键、服务端段级缓存指纹以及 `pipeline/share.py::PIPELINE_VERSION`，提示词语义变更自动使旧缓存失效。

## 3. 占位符族（`xlat/placeholders.py`）

| 族   | 标记示例                                                                                      | 作用                                             |
| ---- | --------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| 类型 | `[[MATH_n]]`、`[[CITE_n]]`、`[[REF_n]]`、`[[ENV_n]]`、`[[AUTHOR_n]]` 等                       | 保护数学、引用、交叉引用、环境与人名等受保护片段 |
| 换行 | `[[SL]]`（单换行）、`[[PL]]`（连续空行）                                                      | 编码段内换行，发送前编码、返回后对称解码         |
| 间距 | `[[SP]]`、`[[NBSP]]`、`[[THINSP]]`、`[[MEDSP]]`、`[[THICKSP]]`、`[[NEGSP]]`（含 `_RAW` 变体） | 保护脆弱 TeX 间距命令，避免与中文粘连或被吞掉    |
| 哨兵 | `[[__TEXLATE_{tag}_LIT{n}__]]`                                                                | 转义原文本身字面出现的占位符样式文本，支持嵌套   |

`diff()` 执行多重集比对与编辑距离 ≤ 2 的模糊拼错定位；`recover_copied_tokens` 仅在边界精确且全库唯一匹配时将模型抄回的原文还原为占位符。

## 4. 批量协议（`xlat/batch.py`）

- **全量装箱**：`pack_batches`（`BATCH_MAX_CHARS=12000`、`BATCH_MAX_ITEMS=32`、`BATCH_MIN_CHARS=2500`）按真实成员开销（含 `[n]` 编号与 `keep:` 清单长度）均衡切批。
- **请求格式**：行首 `[1]...[n]` 编号；含占位符的成员附带 `keep: <ids> |` 前缀明确必须保留的占位符列表，显著降低高密度占位符块的漏标重译率[^keep-roster]。
- **解析与退化**：`parse_batch_response` 仅识别行首编号与合法 `@@` 分隔，自动剥除模型回显的 `keep:` 协议前缀；若条目数量不符、越界或出现歧义，整批退回逐块单翻。

## 5. 并发、退避、熔断与重试阶梯

- **三级并发作用域（`xlat/pipeline/translator.py`）**：按固定顺序获取 `global`（服务总并发）→ `ch:<channel_id>`（渠道并发上限）→ `ch:<channel_id>:<wire_model>`（模型并发上限）信号量，杜绝跨协程死锁。
- **退避重试（`xlat/retry.py::RetryPolicy`）**：默认最多 5 次尝试，指数退避；对 HTTP 429 与超时施加下限等待，并尊重响应体或响应头中的 `Retry-After`（封顶 60s）[^texglot]。
- **认证熔断（`xlat/authgate.py::AuthGate`）**：连续认证错误达到阈值（默认 3 次）即闩锁熔断，中止剩余请求并抛出 `AuthTrippedError`，避免无效凭据耗尽重试配额。
- **四级语义重试阶梯（`xlat/retry.py::translate_with_ladder`）**：
  1. 整段重试（第 2 次使用纠错提示词或带 `previous_validation_error`）；
  2. 闭合作用域行级拆分翻译（`_stage_lines`），坏行回填原文；
  3. 槽位 JSON 翻译（`_stage_slots`，`⟪S%04d⟫` + `json_object`），按字符严格拒绝残留标记；
  4. 仍不通过则回退原文（`fallback_orig`），块状态落为 `fault`（`error_kind="validate"`）。

## 6. 拦截网、断点与三层缓存

`xlat/validate/veto.py` 与 `xlat/validate/main.py::CACHE_VETO_RULES` 共享六类硬否决规则（`leftover_ph`/`placeholder`、`ph_in_cs`、`bare_cs`、`residual_en`、`dangerous_cs`、`unsafe_literal`），统一把关缓存读写、断点恢复、主链产出与单块重译。

| 缓存层级 | 键构成                                                                                                                   | 落点                                                      |
| -------- | ------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------- |
| 段级     | `xlat/state.py::segment_key`（角色、原文、失效标签与占位符布局快照的 sha256）                                            | 本地 `cache-{file16}.json`；服务端 `translation_cache` 表 |
| 文件级   | `xlat/state.py::file_cache_key`（prompt 版本、端点、模型、语言、术语与上下文指纹前 16 位）                               | 本地缓存文件名                                            |
| 任务级   | `pipeline/share.py::cache_key_for`（论文 id@版本、模型、`PIPELINE_VERSION`、语言、通道、前置集、产物选项与可选凭据指纹） | 服务端 `tasks.cache_key` 活跃去重索引                     |

`TEXLATE_CACHE_SCOPE=per_key` 时任务级与段级键均混入 API key 摘要实现按凭据隔离，默认 `shared` 共享公开论文译文。服务端只复用同租户的已完成任务。任务键纳入引擎、入口、术语表路径、翻译和修复配置，忽略并发等调度参数。就地修改同路径词表时应请求重新生成。`xlat/state.py` 将断点追加到权限为 0600 的 `state.jsonl`。本地 TeX 和文档导出按模型、管线版本和目标语言过滤运行记录，缺少所需身份的旧记录不会命中。

## 7. 术语表与自动术语抽取（`xlat/glossary.py` + `xlat/autogloss.py`）

术语按四层优先级合并（高层先占先得）：

1. 用户术语表（`~/.texlate/glossary.yaml` 或 `--glossary`）
2. 论文级局部术语表（`glossary.local.yaml`）
3. 学科类目表（`xlat/terms/index.yaml` 映射到对应 CSV，种子来源 LaTeXTrans[^latextrans]）
4. 内建默认表（`xlat/terms/default.csv`）

启动时按文档全文过滤仅保留本文命中的词条，并按固定顺序序列化至 system prompt 末尾以最大化前缀缓存命中。文档占位符清单以区间压缩形式（如 `[[MATH_1]]..[[MATH_3]]`）单行输出，避免 O(占位符数 × 调用数) 的重复 token 消耗。

`xlat/autogloss.py` 支持在翻译前抽取论文专有术语（服务端任务通过 `options.auto_glossary` 默认启用；本地 mock/评测链路受 `TEXLATE_AUTO_GLOSSARY` 控制）。

## 8. 网关客户端与多渠道回退（`xlat/client.py` + `channels/`）

`xlat/client.py` 拆分为错误型谱（`_errors.py`）、四方言编解码（`_dialects.py`：`auto`/`openai`/`anthropic`/`responses`）、本地/Tailnet 网关模型发现（`_discovery.py`）与流式补发（`stream.py`，由 `TEXLATE_STREAM_FALLBACK` 显式开启）。

- 脱敏函数 `redact()` 统一擦除 Bearer token、常见密钥前缀与当前活跃密钥。
- `xlat/mock.py::MockTranslator` 仅在显式 `--mock` 或 `TEXLATE_TRANSLATOR=mock` 时启用；真实服务路径缺少凭据时抛出认证错误进入 `needs_auth`，绝不静默产出占位译文。
- 服务端运行器（`server/runner/translators.py`）基于 L1 `channels/` 路由装配 `FallbackTranslator`：优先尝试活动渠道内的其余启用模型，再按优先级降序回退至其他已启用渠道（请求头传入的一次性 BYOK 凭据绝不跨渠道扩散），每次失败通过 `Cooldowns` 记录渠道级或模型级冷却，非首候选成功时记录 `served_by` 与 `channel_fallback` 告警。支持为模型配置 `reasoning_effort`（`low|medium|high|max`）并纳入缓存指纹。

## 9. 状态词表

| 域       | 字段                     | 取值                                                                          | 定义位置                 |
| -------- | ------------------------ | ----------------------------------------------------------------------------- | ------------------------ |
| 块状态   | `ChunkResult.status`     | `ok` / `partial`（阶梯恢复）/ `fault`（含回退原文）/ `skipped`                | `xlat/pipeline/types.py` |
| 阶梯状态 | `LadderResult.status`    | `ok` / `recovered` / `fallback_orig`                                          | `xlat/retry.py`          |
| 错误类别 | `ChunkResult.error_kind` | `""` / `auth` / `provider` / `crash` / `validate`                             | `xlat/pipeline/types.py` |
| 残余清扫 | `xlat/resid.py`          | 回写后扫描译文树中遗漏的成段英文并定向补译（`TEXLATE_NO_RESID_SWEEP=1` 可关） | `xlat/resid.py`          |

### 参考文献

[^texglot]: TeXlate 调研档案：归一化、缓存键、重试阶梯与沙箱实测。[research/2026-10-16-编译与修复实验.md](../research/2026-10-16-编译与修复实验.md)

[^prompt-gloss]: TeXlate 调研档案：prompt 套件与术语表工程规格。[research/2026-10-16-编译与修复实验.md](../research/2026-10-16-编译与修复实验.md)

[^keep-roster]: TeXlate 调研档案：高密度占位符批处理与 keep 清单实验。[research/2026-10-16-编译与修复实验.md](../research/2026-10-16-编译与修复实验.md)

[^latextrans]: NiuTrans. LaTeXTrans（术语表种子来源，MIT；arXiv 2508.18791）. [github.com/NiuTrans/LaTeXTrans](https://github.com/NiuTrans/LaTeXTrans)
