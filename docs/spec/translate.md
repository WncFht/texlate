# 翻译编排与缓存契约

范围：`src/texlate/llm/`（`engine/`、`protocol/`、`gateway/`、`terms/`、`mock.py`、`translator.py`、`types.py`）、`src/texlate/pipeline/tex/run.py`（树级翻译装配）、`src/texlate/pipeline/share.py`（产物与任务缓存键）及 `src/texlate/server/runner/`（多渠道回退与段缓存隔离）。校验与日志归因见 [validate.md](validate.md)；编译与修复循环见 [compile.md](compile.md)；上游解析与占位符产出见 [latex-pipeline.md](latex-pipeline.md)。

## 0. 总览

```text
chunks[] (ChunkIn)
  → 断点恢复（仅 ok/partial，经 veto 复核）与路由分流（纯占位符 / [[BIB_ / 非词法直通 / 超长切分）
  → 段缓存命中 + 篇内 seg_key 去重
  → 自动术语抽取（仅 supports_system 且存在未命中项）+ 四层词表过滤 + 冻结 system 前缀
  → 按 kind 装箱成批（仅 para 按 concurrency 拆批）→ 最短非空项单飞热身 → 并发 worker 池
  → 重试阶梯 / 自适应预二分与截断二分 → llm/validate 校验与 veto → state.jsonl 落盘
  → 残余英文清扫（resid，独立预算）→ reconstruct / compile / logfix / fixloop
```

核心原则：**出 PDF 不等于翻译成功**。占位符完整性、残余英文、危险控制序列、文本域特殊字符与中文产出判定均独立于编译器运行[^texglot]。

## 1. 编排入口、路由与去重（`llm/engine/runner.py`）

`XlatPipeline.run(chunks)` 驱动翻译编排，经 `pipeline/tex/run.py::run_tex_pipeline` 供 CLI、服务端运行器与评测复用。

执行阶段按以下顺序推进：

1. **断点恢复**：`StateStore.load()` 回放既有 `state.jsonl`，对译文先做 `clean_generated_spaces`（原文不含 `\u200b` 时剥除），再经 `apply_veto` 复核；仅 `ok`/`partial` 且 `source`、`kind` 未漂移的记录视作已完成，`skipped`/`fault` 自动重译。
2. **路由分流**：按顺序执行 `is_placeholder_only` 直通（`ok`）、`"[[BIB_"` 文献域直通（`ok`，记 `bib_passthrough` 告警）、`_is_non_lexical`（剥除 `ANY_PH_RX` 后无任何字母/汉字）直通（`ok`，记 `non_lexical_passthrough` 告警）；其余块用 `split_long_chunk` 按 `PipelineConfig.hard_limit`（默认 `CHUNK_HARD_LIMIT=6000`）切分，多片块生成 `WorkItem("split", (parent, subs))`，子块 ID 形如 `{chunk_id}~{i}`。
3. **缓存预热与篇内去重**：`_prewarm_and_dedup` 先查 `seg_key` 段缓存，命中毒条目时当场剔除并回退重译；未命中项按 `seg_key` 合并，代表块完成后的结果通过 `_clone_for_duplicate` 扇出克隆（`attempts=0`，不重复计入 `AuthGate`）。
4. **自动抽词与前缀冻结**：未传入 `prefix` 时，仅当 `adapter.supports_system` 为真且存在未命中翻译项才调用 `auto_glossary_fn`（候选按 `abstract` → `section_title` → 其余排序），随后由 `prompts.document_prefix` 冻结 `PaperPromptPrefix`；单段专协议模型使用空 `system` 与空 `cache_key`。
5. **装箱、热身与并发消费**：支持批协议时按 `kind` 分组调用 `pack_batches`，仅 `kind == "para"` 传 `workers=concurrency`，其余 `kind` 传 `1` 以免碎片化。`_drain` 先单飞执行最短非空工作项预热前缀缓存，再起 `concurrency` 个 worker 消费队列；worker 捕获 `BaseException` 入 `_FatalLedger`，避免任务死亡导致 `queue.join()` 死锁，收敛后重抛首笔致命异常。
6. **长段合回与落盘**：`split` 项逐片执行，仅当全部子块为 `ok` 且合并译文通过 `validator(parent.content, merged)` 时才回写父块段缓存；任一片为 `fault`/`skipped` 则父块记 `fault` 并回退原文（告警保留前 200 字符试译摘要）。

`seg_key` 由 `state.py::segment_key(source, role, invalidation_tags=..., masked_snapshot=...)` 生成 SHA-256；`XlatPipeline.seg_key` 将 `context_guidance` 与当前块引用的 `(token, ph_fragments.get(token))` 绑定纳入 `masked_snapshot`，单段专协议模型额外将 `(model, tgt_lang, prompt_domain)` 纳入 `invalidation_tags`。

## 2. 提示词、句级标记与模型适配（`llm/protocol/`）

### 前缀与消息构造（`prompts.py`）

`PROMPT_VERSION = "xlat-prompt-2026-1228-sentgroups"`。`document_prefix` 为 `para`、`caption`、`section_title`、`abstract`、`table_text`、`env_text` 六类块生成同一份冻结 `PaperPromptPrefix`，`system` 顺序固定为：领域头（`latex`/`prose`）→ 固定编号核心规则 → 可选主题摘录（`PAPER_CTX_MAX_CHARS = 460`，优先 `abstract`，否则 `fallback_paper_ctx`，已剥除 `ANY_PH_RX` 为 `…`）→ 忽略大小写排序的 `<Glossary>`。`cache_key` 为 `texlate:` 加 `system` SHA-256 前 24 位十六进制。

`context_guidance` 默认开启；关闭时省略主题摘录与首译对象提示，但保留词表、结构校验与纠错反馈。`compose_user_message` 用 `<untrusted_source>`/`</untrusted_source>` 隔离源文，若源文已含该标签则派生带 SHA-256 nonce 的配对标签防逃逸。`binding_hints` 仅在 `latex` 首译且开启 `context_guidance` 时注入短行内公式与 `\citet`/`\textcite`/`\citep`/`\parencite` 语法提示，不发送文献键，单条上限 8 项（`_MAX_HINTS_PER_ITEM`），单请求合计上限 640 字符（`_HINT_CHAR_BUDGET`）。`render_value_context` 仅用于纠错与 `logfix`，跳过 `[[VERB_*`，单项截断 200 字符、整块上限 2000 字符。

### 译期句级标记（`sent_groups.py`）

仅在 `adapter.supports_sent_groups` 为真且 `prompt_domain == "latex"` 时启用。对 `PROSE_KINDS`（`para`、`abstract`、`caption`、`env_text`）中句数位于 `2..MAX_SENT_GROUPS`（`999`）且原文不含 `⟨n⟩` 的分块，在句首注入 `⟨1⟩`、`⟨2⟩`……；`parse_sentence_groups` 校验单调全覆盖（允许 `⟨a-b⟩` 合句与相邻重复标记 1:N 拆句）及每组 `TYPED_PH_RX` 多重集守恒，并无条件剥除标记（原文自带同形字面时保留），任一检查失败返回 `(clean_zh, None)` 而不阻断翻译。

### 模型能力适配与 Hy-MT3（`adapters.py`、`hymt.py`）

`adapter_for(model)` 按模型名末段（`rsplit("/", 1)[-1]`）分派能力：

| 适配器                | 匹配模型                                   | 关键能力标志                                                                                     | 请求覆盖                                                                     |
| --------------------- | ------------------------------------------ | ------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------- |
| `DEFAULT_ADAPTER`     | 默认                                       | 全能力开启（`system`/`batch`/`sent_groups`/`slots`/`fallback`）                                  | 无                                                                           |
| `NO_FALLBACK_ADAPTER` | `deepseek-v4.1-flash`、`deepseek-v4-flash` | 仅 `allow_fallback=False`                                                                        | 无                                                                           |
| `HYMT_ADAPTER`        | `hy[-_]?mt3(?:[-_.:].+)?`（忽略大小写）    | `supports_system`/`supports_batch`/`supports_sent_groups`/`supports_slots`/`allow_fallback` 全关 | `fixed_temperature=0.0`、`fixed_extra=(("seed", 7),)`、`max_tokens_cap=2048` |

Hy-MT3 仅接收单条 `user` 消息，输出预算钳位在 `min(cfg.max_tokens, 2048, max(300, len(text) + 150))`，跳过合批、自动抽词、术语表、上下文提示、句级标记与槽位 JSON。首译用临时 `[[TEX_n]]` 保护短 `\texttt{...}`、`\textsuperscript{\textdagger}`、命令与特殊字符（已有 `[[...]]` 保持原样）；重试时改为给每个占位符及 `[[SL]]`/`[[PL]]` 连同紧随缩进单独编号。`decode` 要求每个临时标记恰好出现一次，否则判失败并交由常规校验或按句二分；`retranslate_chunk` 对该路径只重发原段，不附加编译日志或旧译文，也不读写常规段缓存。

## 3. 占位符族与 decode 对账（`placeholders.py`、`retry.py`）

| 族   | 正则/标记                                                                                                                                    | 作用                                                            |
| ---- | -------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------- |
| 类型 | `TYPED_PH_RX`（即 `core.models.PH_RX`，如 `[[MATH_n]]`、`[[CITE_n]]`）与 `BARE_PH_RX`（裸全大写）                                            | 保护数学、引文、引用、环境、代码（`[[VERB_n]]`）等片段          |
| 换行 | `[[SL]]`（单换行）、`[[PL]]`（每两个连续换行）及其 `_RAW`                                                                                    | 发送前无损编码（`k` 个换行拆为 `k//2` 个 `PL` + `k%2` 个 `SL`） |
| 间距 | `[[SP]]`（反斜杠 + 空格）、`[[NBSP]]`（`~`）、`[[THINSP]]`（`\,`）、`[[MEDSP]]`（`\:`）、`[[THICKSP]]`（`\;`）、`[[NEGSP]]`（`\!`）及 `_RAW` | 保护脆弱 TeX 间距命令，解码后还原                               |
| 哨兵 | `[[__TEXLATE_{tag}_LIT{n}__]]`（level 2 无数字，level `k≥3` 用 `k-1`）                                                                       | 任意深度无损转义原文字面碰撞                                    |

`encode_newlines` 先自顶向下升层转义字面哨兵，再替换脆弱间距与换行；`decode_newlines` 先经 `EOL_RX` 归一裸行界（含 VT/FF/NEL/U+2028/U+2029），再还原换行、间距与转义链。`bare_token_audit` 在 decode 前核对八族 token（`SL`、`PL`、`SP`、`NBSP`、`THINSP`、`MEDSP`、`THICKSP`、`NEGSP`）多重集，仅豁免 `[[NBSP]]` 丢失（`in > out`），凭空新增任何 token 一律报错。

`assess_answer` 在 decode 后依次执行：`clean_generated_spaces`（原文无 `\u200b` 时剥除）、`_PUNCT_RUN_RX` 将 20 个以上连排标点折叠为 `.`、`recover_copied_tokens`（按原值长度降序、边界守卫且全块唯一命中时把抄回原文换回占位符）、再返回 `audit_err or validate_fn(src, zh)`。`match_placeholders` 使用迭代 Kuhn 最大二分匹配检测 `lev<=2` 拼错候选；轻量 `diff()` 默认 `benign_extra={"NBSP"}`，而交付校验 `llm/validate` 传 `frozenset()` 且不豁免缺失或多余。

## 4. 批量协议与句界切分（`batch.py`）

默认常量：`BATCH_MAX_CHARS=12000`、`BATCH_MAX_ITEMS=32`、`BATCH_MIN_CHARS=2500`、`BATCH_ITEM_OVERHEAD=8`、`CHUNK_HARD_LIMIT=6000`。`pack_batches` 按序等大装箱，目标批数在硬上限约束下向 `workers` 的整数倍取整。`encode_batch_members` 先编码换行再拼为 `[1] ...`。`parse_batch_response` 优先按行首 `[n]` 校验序号多重集恰为 `{1..n}` 且段段非空（剥除残余 `@@` 行），失败时回退独占行 `@@` 分隔（丢弃纯 `[n]` 桩段，并拒绝段内泄漏 `1..n` 序号 `[k]`）。

多成员批执行通过 `no_contract_retry()` 设置 `NO_CONTRACT_RETRY`，使 `EmptyContentError`/`MalformedResponseError` 跳过同尺寸退避重试而立即交由 `_bisect_batch` 二分。`LengthTruncatedError`、`ContentFilterError` 或解析失败同样触发二分；批级瞬时 provider/传输错误（`is_transient_provider_error`）则降级并发单块重试并补发 `credit_pre_bisect(len(send))`。首次多成员批截断后（`_ADAPTIVE_SHRINK_MIN_EVENTS=1`）按 `_ADAPTIVE_SHRINK_RATIO=0.75` 下调 `_effective_batch_chars`（不低于 `max(batch_min_chars, batch_max_chars // 4)`），后续超限批在调用前本地预二分。

## 5. 并发、预算、退避与修复阶梯

- **三级跨协程并发作用域（`llm/translator.py::_ScopePool`）**：按 `(id(loop), scope)` 分桶并固定按 `global` → `ch:<channel_id>` → `ch:<channel_id>:<wire_model>` 顺序获取信号量，避免跨 loop 绑定与死锁。
- **任务内并发（`XlatPipeline._slots`）**：主译的批、拆批、单块与修复共用同一 `Semaphore(concurrency)`（`DEFAULT_CONCURRENCY=10`），父批在二分前释放许可防死锁。
- **调用预算（`BudgetGuard`）**：默认 `base = max(24, 3 * n_initial_work_items + 12)`，`hard_cap = max(base, 2 * total_chunks + 24)`（缺 `total_chunks` 时为 `4 * base`），可用 `PipelineConfig.max_calls` 显式覆写；仅本地预二分与瞬时批降单允许经 `credit_pre_bisect` 在 `hard_cap` 内补额。
- **HTTP 退避（`retry.py::RetryPolicy`）**：默认 `max_tries=5`、`base_delay=1.0`、`rate_limit_floor=5.0`、`timeout_floor=10.0`、`max_delay=180.0`；HTTP 429 使用 `3**attempt`（优先响应体 `error.retry_after` 再读响应头 `Retry-After`，`errors.py::MAX_RETRY_AFTER_S=60.0`），超时或 `status<0` 使用 `2**attempt` 并守住 `timeout_floor`。
- **认证熔断（`engine/authgate.py::AuthGate`）**：连续 `auth`（401/403）失败达到 `threshold`（默认 `3`）即闩锁 `tripped`（`threshold <= 0` 仅禁用飞行中与收尾的连续熔断判定，不影响 `all_failed` 属性），未发请求的缓存命中（`attempts==0` 且无 `error_kind`）不清零也不计分母；运行收尾若 `auth_gate.tripped` 为真则抛 `AuthTrippedError`，而 `auth_gate.all_failed`（`self.tripped or (self.auth_failures > 0 and self.non_auth == 0)`）用于标识本轮存在 auth 失败且零非 auth 请求。
- **单块修复阶梯（`engine/repair.py`）**：每块上限 `MAX_REPAIR_CALLS_PER_CHUNK=5`：
    - 普通块首译校验失败 → 热前缀带错重试（附 `render_value_context` 与上轮草稿/错误）→ 深度 1 对称配额并发句界二分（`_VALIDATION_BISECT_DEPTH=1`）→ 热前缀 `slots` JSON（`SLOTS_PER_BATCH=8`、`SLOT_MAX_CHARS=1500`，禁用槽位/占位符括号及象形括号变形回显，零宽字符不视作有效文本）。
    - 含 `"[[VERB_"` 且非专协议模型时先走 `lock_tex=True` 的 `slots` 修复（本地锁死控制序列、花括号与占位符，槽值禁含 `_TEX_BOUNDARY`），失败再继续带错重试与二分，不重复调用 `slots`。
    - `K==1` 截断（`LengthTruncatedError`）优先按句/空白界并发二分（`MAX_BISECT_DEPTH=2`），不可分且非专协议模型时单次抬高预算至 `SINGLE_TRUNC_FALLBACK_MAX_TOKENS=16384`。全部耗尽则标 `fault`、`error_kind="validate"`（截断耗尽为 `"provider"`）并回退原文。

## 6. 术语表与自动抽词（`llm/terms/`）

术语按四层合并，先写者胜（高层覆盖低层）：

1. 用户术语表（显式 `--glossary`/配置，缺省 `data_root() / "glossary.yaml"`）。
2. 论文级局部术语表（`glossary.local.yaml`）。
3. 学科类目表（`llm/terms/index.yaml` 将 18 个 arXiv 类目映射至 7 个 CSV：`cond-mat.csv`、`cs.AI.csv`、`cs.CV.csv`、`cs.LG.csv`、`cs.ML.csv`、`cs.RO.csv`、`quant-ph.csv`，拒绝越出 `terms_dir` 的路径或软链；种子来源 LaTeXTrans[^latextrans]）。
4. 内建默认表（`llm/terms/default.csv`）。

启动时 `doc_filter` 在折叠 ASCII 大小写后的全文上按词边界与 `[~\s]+` 缝筛选命中词条并确定性排序。人工词表覆盖自动抽词结果。

`autogloss.py` 由 `core.contracts.DEFAULT_AUTO_GLOSSARY=True` 控制（本地受 `TEXLATE_AUTO_GLOSSARY` 覆盖，任务受 `options.auto_glossary` 覆盖）。默认参数：`EXTRACT_BATCH_CHARS=12000`、`EXTRACT_MAX_BATCHES=1`、`EXTRACT_TIMEOUT_S=45.0`、`EXTRACT_TEMPERATURE=0.1`、`EXTRACT_MAX_TOKENS=REASONING_MIN_MAX_TOKENS`（`8192`）。采样优先收录短标题（`<=160` 字符、单行，配额 `cap // 5`）与开篇，余量等距抽样；提示词限定最多提取 24 条术语，解析期过滤 `src` 长度 `>=100`、短原语回显（`src==tgt` 且长度 `<3`）与含 `"[["` 的词条。抽取失败、空结果或超时仅告警降级为空词表并继续正文翻译；Hy-MT3 跳过自动抽词。

## 7. 网关客户端、错误谱系与回退（`llm/gateway/`、`server/runner/translators.py`）

`gateway/client.py` 统一封装三方言（`openai`、`anthropic`、`responses`；`auto` 仅按可信 API host 将 `anthropic` 映射到 `anthropic`，其余默认 `openai`），默认 `DEFAULT_BASE_URL="http://127.0.0.1:3033"`、`DEFAULT_MODEL="swe-2-medium"`、`DEFAULT_TIMEOUT=httpx.Timeout(180.0, connect=10.0, read=300.0)`。`REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "max")`；开启思考时剥离 `temperature` 并抬高输出下限至 `REASONING_ACTIVE_MIN_MAX_TOKENS=16384`（基础 `REASONING_MIN_MAX_TOKENS=8192`）。

遇到 HTTP 400 可选参数拒收时，客户端按 `(base_url, model)` 维护进程级能力降级缓存（TTL `1800s`，上限 `256` 项）：低档 `reasoning_effort` 值拒收按 `none → minimal → low → ""` 单调退让，参数名不支持则剥离 `prompt_cache_key`、`reasoning_effort` 或 `temperature` 重试。用量经 `usage_stage` `ContextVar` 与 `UsageSinkChain` 记账（HTTP 200 的 `ok`/`truncated`/`empty`/`filtered` 终态均记账）。脱敏统一走 `core.text.scrub(text, api_key, strict=True)`。`discovery.py` 提供 `normalize_base_url`、`LOOPBACK_HOSTS`、`TAILNET_V4` 与 `/v1/models` 枚举。

| 异常类（`gateway/errors.py`） | 触发条件                                   | `retryable` | `max_tries` |
| ----------------------------- | ------------------------------------------ | ----------- | ----------- |
| `AuthError`                   | HTTP 401/403                               | `False`     | —           |
| `BillingError`                | HTTP 402                                   | `False`     | —           |
| `EndpointNotFoundError`       | HTTP 404                                   | `False`     | —           |
| `ClientRejectedError`         | 其余非重试 4xx                             | `False`     | —           |
| `RetryableHTTPError`          | 408/409/425/429/5xx 与可重试传输异常       | `True`      | 策略默认    |
| `ContentFilterError`          | `finish_reason=content_filter` 或 400 标记 | `True`      | `1`         |
| `LengthTruncatedError`        | `finish_reason=length`                     | `True`      | `1`         |
| `EmptyContentError`           | HTTP 200 但正文为空                        | `True`      | `2`         |
| `MalformedResponseError`      | 非 JSON 或响应结构不符合方言契约           | `True`      | `2`         |

`llm/mock.py::MockTranslator`（固定串 `MOCK_ZH="这是译文"`，剥除 `<untrusted_source[_nonce]>` 并保留占位符/控制序列/批编号/JSON 槽位）仅在显式 mock（如 `TEXLATE_TRANSLATOR=mock`）下启用；服务端真实路径缺少凭据时抛 `AuthError`，不静默回退占位译文。

服务端 `FallbackTranslator`（`FALLBACK_ARM_MAX=4`）在 `secrets.pinned` 为空且 `adapter_for(model).allow_fallback` 为真时启用：`retry_model`（须满足 `supports_system`）优先，其次在 `server_mode() == "local"` 且非请求头一次性 BYOK（`secrets.source != "header"`）下按渠道优先级遍历启用模型（跳过冷却中节点与不支持 `system` 的模型）。切换时记录 `channel_fallback` 告警，失败记入 `cooldowns`，成功时上报 `served_by`。

## 8. 缓存层级、持久化与残英清扫

| 层级           | 构造位置                                              | 隔离与键要素                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| -------------- | ----------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 本地断点       | `llm/engine/state.py::StateStore`                     | `STATE_VERSION="1.0"`；`0o600` + `flock` 追加 `state.jsonl`（另落 `chunks_map.json`、`placeholders_map.json`、`term_dict.json`、`errors_report.json`），按 `(model, pipeline_version, target_lang)` 过滤回放区间，全坏时隔离文件                                                                                                                                                                                                                                                       |
| 服务端段缓存   | `server/runner/state.py::make_segment_cache`          | `CACHE_SCHEMA_VERSION="v3"`；按 `(tenant, channel_id, normalize_base_url, dialect, wire_model)` + `PROMPT_VERSION`、`model`、`target_lang`、`context_guidance`、`glossary_hash`、`auto_glossary`、`reasoning_effort` 隔离                                                                                                                                                                                                                                                              |
| 残英段缓存     | `server/runner/state.py::make_resid_segment_cache`    | `CACHE_SCHEMA_VERSION="v3"` + `PROMPT_VERSION` + `resid` + `model` + `target_lang`（不含 `ghash`/`ag`/`re`）                                                                                                                                                                                                                                                                                                                                                                           |
| 任务去重缓存键 | `pipeline/share.py::task_cache_key` / `cache_key_for` | 统一入口 `task_cache_key` 封装 `cache_key_for`（缺省从 `options` 派生 `source`/`front_matter`/`reasoning_effort`）；SHA-256 材料含 `arxiv_id@v{ver}`、`model`、`PIPELINE_SCHEMA="texlate-p2"`、`PROMPT_VERSION`、`target_lang`、非默认 `source`、可选 `front_matter`、`reasoning_effort`，以及显式参数时拼入的 `output` JSON（含产物影响项 `_artifact_options`、`glossary_hash`，且 `options.get("channel_id")` 非空时额外绑定 `channel_id`/`base_url`/`dialect`；忽略并发等调度参数） |
| 公开共享包键   | `pipeline/share.py::share_key`                        | `SHARE_FORMAT="texlate-share/1"` 仅写入 `manifest.json["format"]`，不参与 `share_key` SHA-256；哈希按 `\|` 连接：`arxiv_id`、`version`、`model`、`prompt_ver`、`target_lang`、`glossary_hash`、可选非空 `front_matter`（位于 `glossary_hash` 与 `pipeline_ver` 之间）、`pipeline_ver`                                                                                                                                                                                                  |

`TEXLATE_CACHE_SCOPE=per_key` 时，仅 `cache_key_for`/`task_cache_key` 与服务端段缓存前缀混入 API key SHA-256 前 16 位；默认 `shared`，两种口径均不影响与密钥无关的公开 `share_key` 与共享包。写入/命中段缓存均须通过 `llm/validate` 否决网（见 [validate.md](validate.md)），否则拒绝写入或当场驱逐旧毒条目。

`llm/engine/resid.py::sweep_chunks` 在构建前对已译块执行残余英文补译（`TEXLATE_NO_RESID_SWEEP=1` 可关，英文目标为 no-op）：默认 `RESID_BATCH_MAX_CHARS=4000`、`RESID_BATCH_MAX_ITEMS=32`、`SweepOpts(concurrency=8, span_timeout=300.0)`，调用固定 `reasoning_effort="none"`，`_CACHE_ROLE="resid"`。生产 `protected=True` 模式下遮盖 `PH_RX` 与 `CJK_RX`，跳过含裸 `\`、`{`、`}` 的块，回译经 `_clean_zh`（禁空、禁 `\{}&$%#^_~`/`[[`、须含 CJK）后按偏移降序回写。仅在合同违约类错误（截断/空响应/过滤/畸形）下二分；遇 `AuthError`/`BillingError` 立即中止本轮清扫。独立文件树入口 `sweep_tree` 以 `protected=False` 运行。

## 9. 状态词表

| 域       | 字段                     | 取值                                                           | 定义位置                   |
| -------- | ------------------------ | -------------------------------------------------------------- | -------------------------- |
| 块状态   | `ChunkResult.status`     | `ok` / `partial`（阶梯恢复）/ `fault`（含回退原文）/ `skipped` | `src/texlate/llm/types.py` |
| 错误类别 | `ChunkResult.error_kind` | `""` / `auth` / `provider` / `crash` / `validate`              | `src/texlate/llm/types.py` |

### 参考文献

[^texglot]: TeXlate 调研档案：归一化、缓存键、重试阶梯与沙箱实测。[research/2026-10-16-编译与修复实验.md](../research/2026-10-16-编译与修复实验.md)

[^latextrans]: NiuTrans. LaTeXTrans（术语表种子来源，MIT；arXiv 2508.18791）。[github.com/NiuTrans/LaTeXTrans](https://github.com/NiuTrans/LaTeXTrans)
