# 术语表与冻结名登记

本仓词汇契约：修改持久化键、协议字段或跨包同名文件前先核对本文 §1 与 §3；编码风格与注释纪律见 [代码约定](../dev/conventions.md)。

## 1. 冻结名（Wire / 持久化数据键）

以下字段已落盘或作为跨端协议使用，修改会导致既有账本、缓存、共享包或客户端失读。**不得直接改名**；若需新语义，另起新名并按需处理迁移。

| 名称                               | 位置                                       | 含义                                                                                                                                    | 落盘 / 消费点                             |
| ---------------------------------- | ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| `arm`                              | bench `events.jsonl` 必填字段              | 评测实验臂（`mock`/`zh`/`perturb` 等评测对照分组）                                                                                      | `events.jsonl` cell/claim/asset 行        |
| `id` / `idc`                       | bench `events.jsonl` 双字段                | 原始拼写 / 归一化拼写                                                                                                                   | cell/asset/claim/tombstone 行             |
| `zone`                             | bench asset/tombstone 字段                 | vault 分区词（`pending`/`verified` 等）                                                                                                 | asset/tombstone 行                        |
| `cat`                              | bench cell 字段                            | 终态细分枚举（`claimed`/`regen_gate`/`upstream-lost` 等）                                                                               | cell 行                                   |
| `status` 词表（bench）             | `cell.status`                              | 终态 `ok`/`partial`/`clean`/`fail`/`reject`/`fault`/`dirty_pdf` + 可重试 `skip`/`error` + 内核态 `dedup`/`claimed`/`lost`/`unpaid_gate` | `bench/py/kernel/events.py`               |
| asset `kind` / `state`             | bench asset 记录                           | kind: `zh`/`splice`/`state`/`layoutqc`/`pdf`/`report`；state: `pending`/`verified`/`tombstone`/`adopted`/`staged`                       | `bench/py/kernel/`                        |
| lake `state`                       | bench `lake_cell.state`                    | `skeleton`/`hydrating`/`hydrated`/`pinned`/`raw_only`/`failed`/`evicted`/`empty`                                                        | `bench/py/kernel/`                        |
| `qc_tier`                          | metrics 键 + `qc.json`                     | 版面质检严重度分级 `clean`/`warn`/`hard`                                                                                                | e2e 评测指标与产物                        |
| `sentry:`                          | 编译失败归因 payload 前缀                  | 失控输出哨兵截杀归因 token（`sentry:<reason>`）                                                                                         | `core/sandbox.py`、`compile/log/judge.py` |
| `spec_hash` / `fp` / `fp_input`    | bench 指纹键                               | spec/cell 指纹材料，变动将使既有评测缓存失效                                                                                            | `run_registered`/`cell_queued` 行         |
| `run_seq` / `seq`                  | 序数双名                                   | run 序 / 段落或评测格序号                                                                                                               | 事件流与 `dual.json`                      |
| `safe_id`                          | bench note / lake 路径                     | 文件系统安全 ID 形式                                                                                                                    | note 行、lake 目录名                      |
| `canon_drift_of` / `import_src`    | bench 事件公共键                           | 归一化漂移 / 导入源标注                                                                                                                 | `COMMON_KEYS`                             |
| `PIPELINE_VERSION` / `cache_scope` | 缓存与共享包键材                           | 管线与提示词版本指纹 / 缓存隔离口径（`shared`/`per_key`）                                                                               | `pipeline/share.py`                       |
| `redirect_model`                   | `channels.json` `channels[].models[]` 字段 | 上游请求模型名（空串表示直发本地 `model` 名）                                                                                           | `channels/schema.py`                      |
| `channels.json` 键面               | `channels[]` / `route` 字段集              | `{id,name,preset,base_url,protocol,models[],priority,max_concurrency,enabled,api_key,key_env,last_probe}` + `route{channel_id,model}`   | `channels/schema.py`（SCHEMA_VERSION=2）  |
| `served_by`                        | 任务 `options` 审计键                      | 非首选候选成功服务时的 `{model@base_url: 次数}` 计数                                                                                    | `server/runner/tex.py`                    |
| `channel_fallback`                 | 任务 warning 码                            | 渠道回退事件告警（按目标 `base_url` 每任务去重）                                                                                        | `server/runner/translators.py`            |
| `KIND_URL` / `URL_KIND`            | 产物 DB kind ↔ 下载 URL 映射               | 后端 OpenAPI 导出至 `web/` 与 `zotero/` 生成枚举                                                                                        | `scripts/export_openapi.py`               |

## 2. 域词一词一义

| 术语             | 规范含义                                                                                  | 说明                                                           |
| ---------------- | ----------------------------------------------------------------------------------------- | -------------------------------------------------------------- |
| `arm`（实验臂）  | 仅指 bench 评测实验对照组（ledger `arm` 字段）                                            | 业务代码中表示普通条件分支或模式时使用“分支/模式/路径”，勿挪用 |
| `cell`（评测格） | bench 单篇论文 × 单实验条件的评测单元                                                     | 对应 ledger `cell` 事件                                        |
| 三区             | `runs`（执行档案）/ `vault`（付费译文与产物）/ `lake`（免费源载荷）                       | 评测存储骨架，见 [bench-trizone.md](bench-trizone.md)          |
| 账三层           | `events.jsonl`（追加事实源）→ `index.sqlite`（可重建投影）→ report（读面）                | 索引损坏可直接重建                                             |
| `hydrate`        | lake 单元从 `skeleton` 物化为 `hydrated`                                                  | 反向操作为 `evict`                                             |
| `claim`          | 付费调用认领记录（`acquire`/`release`/`reap`）                                            | 防止重复烧付费翻译                                             |
| 本地名 / 线名    | 渠道模型条目的展示名 `model` 与实际发往上游的 `wire_model`（`redirect_model \|\| model`） | 探针发线名、报告按本地名归键                                   |
| 哨兵（sentry）   | 编译子进程监控，检测页数或盒子日志失控并终止进程组                                        | 归因使用 `sentry:` 前缀                                        |
| `canon` 双形     | `cat/id` 原始 arXiv ID 与 `cat--id` 文件系统安全形式                                      | 见 [arxiv-id-canon.md](arxiv-id-canon.md)                      |

## 3. 跨包同名模块与多义词登记表

新增跨包同名模块须在两侧 docstring 明确区分职责并登记于此。

| 名称          | 分布位置                                                                                          | 职责区分                                                                    |
| ------------- | ------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| `channels`    | L1 `channels/` vs L3 `server/routers/channels.py` vs L3 `cli/channels.py`                         | 渠道数据层（schema/store/路由/冷却/探针）vs HTTP 路由薄壳 vs 命令行管理入口 |
| `settings`    | `server/settings.py` vs `server/routers/settings.py` vs `server/schemas/settings.py`              | 服务端配置存储与策略 vs HTTP 路由 vs Pydantic DTO                           |
| `share`       | L2 `pipeline/share.py` vs L3 `cli/share.py` vs L3 `server/routers/share.py`                       | 共享包键/打包/校验核心 vs CLI 命令 vs HTTP 路由                             |
| `core`        | L0 `core/` vs `latex/segmenter/core.py` vs `latex/reconstruct/core.py` vs `server/runner/core.py` | 基础公共层 vs 分块器核心 vs 回写器核心 vs 任务运行器核心                    |
| `prose`       | `latex/segmenter/common/prose.py` vs `xlat/validate/prose.py`                                     | LaTeX 散文判定原语 vs 译文散文质量/残英/长度校验规则                        |
| `srccut`      | `server/reader/srccut.py` vs `server/routers/srccut.py` vs `server/schemas/srccut.py`             | 源码切片算法 vs HTTP 路由 vs Pydantic DTO                                   |
| `validate`    | `latex/reconstruct/validate.py` vs `xlat/validate/` vs `server/validate.py`                       | 解析回写结构校验 vs 译文块级规则与拦截网 vs 服务端输入/URL 安全校验         |
| `kernel`      | `bench/py/kernel/` vs `tests/bench_kernel/`                                                       | bench 账本内核 vs 对应测试套件                                              |
| `clean`       | 编译判定 `Verdict.status == "clean"` vs 质检分级 `qc_tier == "clean"`                             | 编译无错误出 PDF vs 版面质检零异常                                          |
| arXiv ID 归一 | Python `arxiv.locate`/`core` vs Web `web/src/` vs Zotero `modules/arxivId.ts`                     | 跨三端共享同一归一化语义，详见 [arxiv-id-canon.md](arxiv-id-canon.md)       |

## 4. 新标识符约定

- 新数据键、epoch、run slug 与产物目录统一使用 `YYYY-MM-DD` 日期戳，禁止无语义的波次或批次代号。
- 功能演进以自说明功能名表达，不在业务文件名、测试名或注释中引入波次编号。
- 修改持久化或跨端名称前：检索全仓引用 → 核对 §1 冻结表与 §3 登记表 → 同步更新代码、OpenAPI 生成契约与文档。
