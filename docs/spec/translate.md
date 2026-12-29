# 翻译编排与缓存契约

范围：`src/texlate/xlat/`（翻译编排、批量协议、占位符、提示词、术语表、重试阶梯、网关客户端与规则校验）、`src/texlate/pipeline/tex.py`（树级翻译装配）与 `src/texlate/pipeline/share.py`（缓存与共享键）。校验细节见 [validate.md](validate.md)；编译、预处理与修复见 [compile.md](compile.md)；上游解析与占位符产出见 [latex-pipeline.md](latex-pipeline.md)。

## 0. 总览

```text
latex.api.scan_tex_tree (chunks[])
  → 保护代码和显式控制空格，合并普通段内折行
  → 断点、缓存命中和篇内去重
  → 文档术语过滤 + 冻结 system 前缀
  → 按角色组织 user 消息，按成员限定标记提示
  → 全量装箱成批 / 超长块切分 → 并发 worker 池 + 重试阶梯 → xlat/validate 即时校验与拦截网
  → reconstruct 回写源码 → compile/prepare 预处理与注入 → 编译 + logfix + fixloop
```

核心原则：**出 PDF 不等于翻译成功**。占位符完整性、残余英文、危险控制序列与中文产出判定独立于编译器运行[^texglot]。

## 1. 编排入口与主流程（`xlat/pipeline/`）

`xlat/pipeline/runner.py::XlatPipeline.run` 驱动树级翻译，经 `pipeline/tex.py` 供 CLI、服务端运行器（`server/runner/tex.py`）与评测共用。

在建立断点和缓存之前，`latex/literals.py` 按原文件区间识别成对的代码围栏、独立缩进的程序清单和带参数的模板声明。纯代码块直接回填。混合段落中的行内代码、标识符和路径使用 `[[VERB_n]]`，显式控制空格使用 `[[CMD_n]]`。两类标记沿用相同的数量校验和源码回填规则。`\texttt` 内的自然语言仍需翻译。

普通段内折行合并为空格。段落边界、注释换行和显式换行命令保留。无译文时按原始内容重建。重放旧稿时先比对原扫描计划摘要，只有一致才沿用旧绑定，随后仍校验入口、目标语言和依赖文件。

执行阶段：

1. **断点恢复**：载入已有状态（仅 `ok`/`partial` 视为已完成，原文或角色变化触发重译，且恢复条目必须通过 `xlat/validate/veto.py` 拦截网复核）。
2. **分流**：纯占位符块直接跳过；`[[BIB_` 前缀块原文透传并记告警；超过长度硬上限（`CHUNK_HARD_LIMIT=6000`）的长块按安全句界切分为子块翻译再拼回。
3. **缓存和术语**。先查询段缓存并去重。开启自动抽词后，只有存在未命中的普通块或切分块时才发起抽词请求。候选文本仍取自全文，优先使用摘要与节标题。随后按论文类目过滤术语表、提取上下文并冻结前缀。
4. **装箱与调度（`xlat/batch.py`、`xlat/pipeline/runner.py` 和 `ledger.py`）**：按 `kind` 分组装箱，首发单个请求预热提示词前缀缓存，随后由并发 worker 池（`DEFAULT_CONCURRENCY=10`）并行消费队列并实时落账。

## 2. 块类型与提示词（`xlat/prompts.py`）

`document_prefix` 统一组装主译与重建前缀。system 包含任务规则、可选的主题参考和按篇过滤的术语表。对 `para`、`caption`、`section_title`、`abstract`、`table_text`、`env_text` 使用同一个前缀。角色说明、批协议和本次源文放在 user。已冻结的修订保留原 system 和缓存键。

`context_guidance` 优先使用任务显式值，其次使用任务创建时的全局设置，默认开启。开启时主题摘录取摘要或开篇，去掉具体标记编号并限制在 460 字符以内。LaTeX 首译只为当前条目额外提示短行内公式、叙述式或括号式引文。提示用成员号和去掉括号的标记名指向正文，不发送文献键。每项最多 8 条，每次请求的提示行合计最多 640 字符。关闭时省略主题摘录和首译对象提示，保留词表和结构校验。纠错仍可使用当前块的错误及受限原值。

`PROMPT_VERSION` 参与产物键与段缓存身份，共享包单独记录 `prompt_ver`。变更后旧产物可阅读，新请求不会沿用旧版提示的普通缓存。实测边界见 [Flash 请求对照](../research/2026-12-28-Flash翻译请求对照.md)。

### Hy-MT3 单段翻译

在 OpenAI 兼容渠道中填写本地推理服务地址和实际模型名，例如 `http://127.0.0.1:19696/v1` 和 `hy-mt3-1.8b`。模型名按最后一个斜杠后的部分识别，兼容 `tencent/Hy-MT3-1.8B-Q8`。地址决定原文发往何处，模型名只决定请求格式。请先启动推理服务并核对地址。

`xlat/hymt.py` 每段只发一条 user 消息，温度为 0，种子为 7。默认输出上限为原段字符数加 150，限制在 300 到 2,048 token 之间。该路径跳过合批、自动抽词、术语表、论文上下文和槽位 JSON，沿用分块、去重、并发限制、用量记录与译文校验。选择依据见[本地提示对照](../research/2026-12-28-占位符上下文与原生定位.md)。

首译用临时 `[[TEX_n]]` 保护短代码、命令和特殊字符。每个临时标记须恰好返回一次，解码后再检查原段的标记和结构。校验失败时改为给段内每个占位符单独编号，换行和紧随的缩进共用一个编号。解码后仍须通过原段校验，失败时再尝试按句拆分。重译只发送原段，编译日志和上轮译文不进入请求。

## 3. 占位符族（`xlat/placeholders.py`）

| 族   | 标记示例                                                                                      | 作用                                             |
| ---- | --------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| 类型 | `[[MATH_n]]`、`[[CITE_n]]`、`[[REF_n]]`、`[[ENV_n]]`、`[[AUTHOR_n]]` 等                       | 保护数学、引用、交叉引用、环境与人名等受保护片段 |
| 换行 | `[[SL]]`（单换行）、`[[PL]]`（连续空行）                                                      | 编码段内换行，发送前编码、返回后对称解码         |
| 间距 | `[[SP]]`、`[[NBSP]]`、`[[THINSP]]`、`[[MEDSP]]`、`[[THICKSP]]`、`[[NEGSP]]`（含 `_RAW` 变体） | 保护脆弱 TeX 间距命令，避免与中文粘连或被吞掉    |
| 哨兵 | `[[__TEXLATE_{tag}_LIT{n}__]]`                                                                | 转义原文本身字面出现的占位符样式文本，支持嵌套   |

`diff()` 执行多重集比对与编辑距离 ≤ 2 的模糊拼错定位；`recover_copied_tokens` 仅在边界精确且全库唯一匹配时将模型抄回的原文还原为占位符。

## 4. 批量协议（`xlat/batch.py`）

`pack_batches` 按同类块装箱，默认 `batch_max_chars=12000`、`batch_max_items=32`、`batch_min_chars=2500`。输入用行首编号，不重复发送全文标记名单。`parse_batch_response` 先按编号校验和归位，再尝试独占行 `@@` 分隔。批截断或协议不完整时二分，已解析的批次只修复验收失败的成员。常规调用仍使用非流式响应，流式恢复必须收到完整终帧。

## 5. 并发、退避、熔断与重试阶梯

- **三级并发作用域（`xlat/pipeline/translator.py`）**：按固定顺序获取 `global`（服务总并发）→ `ch:<channel_id>`（渠道并发上限）→ `ch:<channel_id>:<wire_model>`（模型并发上限）信号量，杜绝跨协程死锁。
- **退避重试（`xlat/retry.py::RetryPolicy`）**：默认最多 5 次尝试，指数退避；对 HTTP 429 与超时施加下限等待，并尊重响应体或响应头中的 `Retry-After`（封顶 60s）[^texglot]。
- **认证熔断（`xlat/authgate.py::AuthGate`）**：连续认证错误达到阈值（默认 3 次）即闩锁熔断，中止剩余请求并抛出 `AuthTrippedError`，避免无效凭据耗尽重试配额。
- **任务内并发**。主译的批、拆批重试、单段和修复共用同一信号量。等待子批时不占许可。渠道的全局、渠道、模型限额继续生效。独立的残英清扫仍使用自己的预算。
- 普通段落在单块预算内依次尝试带错误反馈的修订、按句切分和槽位 JSON。代码混排段落校验失败时，先把可译文字分成槽位，控制序列、分组和标记留在本地。装配后再做整段校验。失败可以继续纠错和按句切分，但不重复调用槽位修复。预算耗尽后保留原文与诊断。

## 6. 拦截网、断点与缓存

`xlat/validate/veto.py` 与 `xlat/validate/main.py::CACHE_VETO_RULES` 共享六类硬否决规则（`leftover_ph`/`placeholder`、`ph_in_cs`、`bare_cs`、`residual_en`、`dangerous_cs`、`unsafe_literal`），统一把关缓存读写、断点恢复、主链产出与单块重译。

| 缓存层级 | 键构成                                                                                                                   | 落点                                      |
| -------- | ------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------- |
| 段级     | `xlat/state.py::segment_key`（角色、原文、上下文开关与当前块引用的标记原值摘要）                                         | 调用方缓存或服务端 `translation_cache` 表 |
| 任务级   | `pipeline/share.py::cache_key_for`（论文 id@版本、模型、`PIPELINE_VERSION`、语言、通道、前置集、产物选项与可选凭据指纹） | 服务端 `tasks.cache_key` 活跃去重索引     |

服务端 v3 段缓存按租户、渠道、规范化端点、协议和实际模型隔离。主译还核对语言、提示模板、词表和生效的论文前缀。启用自动抽词时，服务端按全文查找已保存的自动词表，再用当前模板生成前缀。旧缓存首次运行会失效，缺少相符词表时不能把历史译文当成当前前缀的命中。

当原段不含零宽空格（U+200B）时，所有模型的译文在校验前移除该字符，段缓存命中和断点恢复也做同样处理。

长段拆分后，只有全部子块成功且合并译文通过整段校验与拦截网，才会写入原段缓存。下次整段命中时可直接跳过子块翻译，全文命中时也跳过自动抽词。

`TEXLATE_CACHE_SCOPE=per_key` 时任务级与段级键均混入 API key 摘要实现按凭据隔离，默认 `shared` 共享公开论文译文。服务端只复用同租户的已完成任务。任务键纳入引擎、入口、术语表路径、翻译和修复配置，忽略并发等调度参数。就地修改同路径词表时应请求重新生成。`xlat/state.py` 将断点追加到权限为 0600 的 `state.jsonl`。本地 TeX 和文档导出按模型、管线版本和目标语言过滤运行记录，缺少所需身份的旧记录不会命中。

## 7. 术语表与自动术语抽取（`xlat/glossary.py` + `xlat/autogloss.py`）

术语按四层优先级合并（高层先占先得）：

1. 用户术语表（`~/.texlate/glossary.yaml` 或 `--glossary`）
2. 论文级局部术语表（`glossary.local.yaml`）
3. 学科类目表（`xlat/terms/index.yaml` 映射到对应 CSV，种子来源 LaTeXTrans[^latextrans]）
4. 内建默认表（`xlat/terms/default.csv`）

启动时按文档全文过滤仅保留本文命中的词条，并按固定顺序序列化至 system prompt 末尾以最大化前缀缓存命中。新请求不在词表内附加全篇占位符。

`xlat/autogloss.py` 支持在翻译前抽取论文专有术语（服务端任务通过 `options.auto_glossary` 默认启用；本地 mock/评测链路受 `TEXLATE_AUTO_GLOSSARY` 控制）。

默认取一批样本，优先摘要和短标题。自动抽取阶段的全部请求共用 20 秒预算，抽取器不会在传输失败后重发。超时、空结果或请求失败时继续使用基础提示和已有术语，Hy-MT3 跳过自动抽取。空词表不作为有效抽取结果持久化。实际词表确定后才预热对应的分块缓存，因此连续两次降级仍可复用正文。

## 8. 网关客户端与多渠道回退（`xlat/client.py` + `channels/`）

`xlat/client.py` 拆分为错误型谱（`_errors.py`）、四方言编解码（`_dialects.py`：`auto`/`openai`/`anthropic`/`responses`）、本地/Tailnet 网关模型发现（`_discovery.py`）与流式补发（`stream.py`，由 `TEXLATE_STREAM_FALLBACK` 显式开启）。

- 脱敏函数 `redact()` 统一擦除 Bearer token、常见密钥前缀与当前活跃密钥。
- `xlat/mock.py::MockTranslator` 仅在显式 `--mock` 或 `TEXLATE_TRANSLATOR=mock` 时启用；真实服务路径缺少凭据时抛出认证错误进入 `needs_auth`，绝不静默产出占位译文。
- 选择 `deepseek-v4.1-flash`、`deepseek-v4-flash`、Hy-MT3 或[本机 Agent 渠道](server.md#路由并发与冷却)时，服务端只在原渠道重试该模型，忽略 `retry_model`。Hy-MT3 和本机 Agent 也不会接收其他模型的回退请求。
- 其他主模型的服务端运行器（`server/runner/translators.py`）基于 L1 `channels/` 路由装配 `FallbackTranslator`：优先尝试活动渠道内的其余启用模型，再按优先级降序回退至其他已启用渠道（请求头传入的一次性 BYOK 凭据绝不跨渠道扩散），每次失败通过 `Cooldowns` 记录渠道级或模型级冷却，非首候选成功时记录 `served_by` 与 `channel_fallback` 告警。支持为模型配置 `reasoning_effort`（`low|medium|high|max`）并纳入缓存指纹。

## 9. 状态词表

| 域       | 字段                     | 取值                                                                  | 定义位置                 |
| -------- | ------------------------ | --------------------------------------------------------------------- | ------------------------ |
| 块状态   | `ChunkResult.status`     | `ok` / `partial`（阶梯恢复）/ `fault`（含回退原文）/ `skipped`        | `xlat/pipeline/types.py` |
| 错误类别 | `ChunkResult.error_kind` | `""` / `auth` / `provider` / `crash` / `validate`                     | `xlat/pipeline/types.py` |
| 残余清扫 | `xlat/resid.py`          | 构建前按译块发现残留英文并定向补译（`TEXLATE_NO_RESID_SWEEP=1` 可关） | `xlat/resid.py`          |

### 参考文献

[^texglot]: TeXlate 调研档案：归一化、缓存键、重试阶梯与沙箱实测。[research/2026-10-16-编译与修复实验.md](../research/2026-10-16-编译与修复实验.md)

[^latextrans]: NiuTrans. LaTeXTrans（术语表种子来源，MIT；arXiv 2508.18791）. [github.com/NiuTrans/LaTeXTrans](https://github.com/NiuTrans/LaTeXTrans)
