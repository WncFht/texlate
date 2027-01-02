# 术语表与冻结名登记

本仓词汇契约：修改持久化键、协议字段或跨包同名模块前先核对本文 §1 与 §3；编码风格与注释纪律见[代码约定](../dev/conventions.md)。

## 1. 冻结名（Wire / 持久化数据键）

以下名称已落盘或作为跨端协议使用，修改会导致既有缓存、共享包、数据库或客户端失读。**不得直接改名**；若需新语义，另起新名并按需处理迁移。

| 名称                                | 归属与当前值                                                      | 含义与消费点                                                                                                                                                                                                             |
| ----------------------------------- | ----------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `PIPELINE_VERSION`                  | `pipeline/share.py`（`PIPELINE_SCHEMA = "texlate-p2"`）           | 共享包与任务去重协议指纹；与包版本号 `__version__` 解耦，仅在产物协议演进时升级                                                                                                                                          |
| `PROMPT_VERSION`                    | `llm/protocol/prompts.py`（`"xlat-prompt-2026-1228-sentgroups"`） | 提示词版本指纹，参与段级翻译缓存键计算                                                                                                                                                                                   |
| `CACHE_SCHEMA_VERSION`              | `server/runner/state.py`（`"v3"`）                                | 服务端段级翻译缓存键前缀版本                                                                                                                                                                                             |
| `SHARE_FORMAT`                      | `pipeline/share.py`（`"texlate-share/1"`）                        | 共享译文包 `manifest.json["format"]` 格式标识（不参与 `share_key` 哈希计算）                                                                                                                                             |
| `cache_scope`                       | `pipeline/share.py`（`"shared"` / `"per_key"`）                   | 缓存隔离口径，由 `TEXLATE_CACHE_SCOPE` 控制；`per_key` 仅隔离 `cache_key_for`（任务去重键）与服务端段缓存，不影响与密钥无关的公开 `share_key` / 共享包                                                                   |
| `GEOMAP_VERSION`                    | `compile/align/geomap.py`（`2`）                                  | `geomap v2` 双语对位旁车格式版本                                                                                                                                                                                         |
| `SEQPOS_CACHE_VERSION`              | `compile/align/assemble.py`（`10`）                               | 对齐缓存格式版本                                                                                                                                                                                                         |
| `BIB_SCHEMA_VERSION`                | `compile/bib/build.py`（`1`）                                     | 参考文献索引 JSON 顶层版本字段 `v`，由 `server/routers/{reader,refs}.py` 校验                                                                                                                                            |
| `channels.json`（`SCHEMA_VERSION`） | `llm/channels/schema.py`（`2`）                                   | `ChannelsFile{version, channels[], route}`；`ChannelRecord` 含 `id/name/preset/base_url/protocol/models/priority/max_concurrency/enabled/api_key/key_env/clear_credentials/last_probe`；`RouteConfig{channel_id, model}` |
| `redirect_model`                    | `llm/channels/schema.py`                                          | `ModelEntry{model, redirect_model, enabled, max_concurrency, reasoning_effort}` 的上游线名（空串时直发本地 `model`）                                                                                                     |
| `served_by`                         | `server/runner/{tex,translate}.py`                                | 任务 `options` 系统审计键（`RESERVED_OPTION_KEYS` 之一），记录 `{model@base_url: 次数}`                                                                                                                                  |
| `channel_fallback`                  | `server/runner/translators.py`                                    | 渠道回退任务 warning 码（按目标 `base_url` 每任务去重）                                                                                                                                                                  |
| `KIND_URL` / `URL_KIND`             | `server/schemas/common.py`                                        | 产物 DB `kind` ↔ HTTP 下载后缀双向映射；由 `scripts/export_openapi.py` 导出至 `contracts/`、`web/src/api/` 与 `zotero/src/generated/`                                                                                    |
| `kept_refs`                         | `server/store/kept.py`、`server/routers/refs.py`                  | SQLite 收藏引用表（`task_id`, `ref_key`, `payload`），单条 payload 上限 65,536 字节                                                                                                                                      |
| `_SCHEMA_VERSION`                   | `server/store/common.py`（`7`）                                   | 服务端 SQLite 任务库 DDL 模式版本                                                                                                                                                                                        |
| `sentry:`                           | `core/sandbox.py`、`compile/log/judge.py`                         | 失控输出哨兵截杀归因前缀（`sentry:<reason>`）                                                                                                                                                                            |
| `cell_id`                           | `bench/runner.py`、`bench/{compile,e2e}_eval.py`                  | 扁平 `results.jsonl` 行标识与 `--resume` 去重键（`{id}\|{cond}\|{engine}` 或 `{id}\|{translator}\|{engine}`）                                                                                                            |
| `fp_input`                          | `bench/corpus/dev.jsonl`                                          | 冻结清单可选输入指纹字段                                                                                                                                                                                                 |

## 2. 域词一词一义

| 术语                | 规范含义                                                                                         | 说明                                     |
| ------------------- | ------------------------------------------------------------------------------------------------ | ---------------------------------------- |
| 本地名 / 线名       | 渠道模型条目的展示名 `model` 与实际发往上游的 `wire_model`（`redirect_model \|\| model`）        | 探针发线名、报告按本地名归键             |
| 哨兵（`sentry`）    | 编译子进程监控，检测页数或盒子日志失控并终止进程组                                               | 归因使用 `sentry:` 前缀                  |
| `canon` 双形        | `core/ids.py::CanonId` 的规范形 `base`（`cat/id` 或 `YYMM.NNNNN`）与安全形 `safe()`（`cat--id`） | 跨端规则见[ID 归一化](arxiv-id-canon.md) |
| `cell_id`（评测格） | 单篇论文 × 单条件/翻译臂 × 单引擎的扁平评测单元                                                  | 见[评测契约](benchmark.md)               |
| `published_rev`     | 任务已对外发布的构建修订号                                                                       | 候选构建失败或重编译未过时不推进         |

## 3. 跨包同名模块与多义词登记表

新增跨包同名模块须在两侧 docstring 明确区分职责并登记于此。

| 名称          | 分布位置                                                                                                                 | 职责区分                                                                     |
| ------------- | ------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------- |
| `cache`       | `core/cache.py` vs `arxiv/cache.py` vs `server/store/cache.py`                                                           | 通用 LRU/TTL 缓存 vs arXiv 钉版源码缓存 vs 服务端分块翻译缓存仓储            |
| `channels`    | `llm/channels/` vs `server/routers/channels.py` vs `cli/channels.py`                                                     | 渠道数据层（schema/store/路由/冷却/探针）vs HTTP 路由薄壳 vs 命令行管理入口  |
| `core`        | `core/` vs `latex/gullet/core.py` vs `latex/segmenter/core.py` vs `latex/reconstruct/core.py` vs `server/runner/core.py` | 基础公共层 vs 宏展开核心 vs 分块器核心 vs 回写器核心 vs 任务运行器核心       |
| `engine`      | `compile/engine/` vs `llm/engine/`                                                                                       | LaTeX 编译引擎与路由 vs 翻译管线执行引擎与状态修复                           |
| `probe`       | `compile/project/probe.py` vs `llm/channels/probe.py`                                                                    | 目标文档编译探测 vs 渠道模型连通性探针                                       |
| `prose`       | `latex/prose.py` vs `llm/validate/prose.py`                                                                              | LaTeX 散文判定原语 vs 译文散文质量、残英与长度校验规则                       |
| `settings`    | `server/settings.py` vs `server/routers/settings.py` vs `server/schemas/settings.py`                                     | 服务端配置存储与策略 vs HTTP 路由 vs Pydantic DTO                            |
| `share`       | `pipeline/share.py` vs `cli/share.py` vs `server/routers/share.py` vs `server/schemas/share.py`                          | 共享包键/打包/校验核心 vs CLI 命令 vs HTTP 路由 vs Pydantic DTO              |
| `srccut`      | `server/reader/srccut.py` vs `server/routers/srccut.py` vs `server/schemas/srccut.py`                                    | 源码切片算法 vs HTTP 路由 vs Pydantic DTO                                    |
| `state`       | `llm/engine/state.py` vs `server/runner/state.py`                                                                        | 翻译断点检查点状态 vs 服务端运行器任务/缓存辅助                              |
| `tex`         | `compile/bib/tex.py` vs `llm/validate/tex.py` vs `server/runner/tex.py` vs `pipeline/tex/`                               | BibTeX TeX 工具 vs 译文 TeX 结构校验 vs 服务端 TeX 任务驱动 vs L2 TeX 主管线 |
| `validate`    | `latex/reconstruct/validate.py` vs `llm/channels/validate.py` vs `llm/validate/`                                         | 解析回写结构校验 vs 渠道参数校验 vs 译文块级规则与拦截网                     |
| arXiv ID 归一 | `core/ids.py` / `arxiv/id.py` vs `web/src/arxivId.ts` vs `zotero/src/modules/arxivId.ts`                                 | 跨三端共享同一归一化语义，详见[ID 归一化](arxiv-id-canon.md)                 |

## 4. 新标识符约定

- 新数据键、run slug 与产物目录统一使用 `YYYY-MM-DD` 日期戳，避免无语义的波次或批次代号。
- 功能演进以自说明功能名表达，不在业务文件名、测试名或注释中引入波次编号。
- 修改持久化或跨端名称前：检索全仓引用 → 核对 §1 冻结表与 §3 登记表 → 同步更新代码、`scripts/export_openapi.py` 生成契约与文档。
