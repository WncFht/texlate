# 服务端与渠道契约

`src/texlate/server/` 提供任务调度、阅读数据、文献元数据、分享包与本地配置接口；渠道注册与探测位于 `src/texlate/llm/channels/`。SQLite 持久化模式版本为 `_SCHEMA_VERSION = 7`（`server/store/common.py`）。

## 运行模式、网络边界、认证与隔离

`TEXLATE_MODE` 支持 `local`（默认）与 `server`。`server/http/security.py` 在 `local` 模式下默认仅放行回环地址与本机 `Host`：

- `TEXLATE_TRUST_TAILNET`：额外信任 Tailnet 网段（`100.64.0.0/10`、`fd7a:115c:a1e0::/48`、`*.ts.net`）。
- `TEXLATE_TRUST_PRIVATE_PEER`：置为 `1`/`true`/`yes`/`on` 时自动解析 `/proc/net/route` 的默认 IPv4 网关；也可传入逗号分隔的私有/链路本地 IP 或 CIDR，拒绝 `0.0.0.0/0`、公网及多播地址，并在 `app.py` 启动时记告警。

认证与租户面使用 `BYOK_FIELDS`（`x-texlate-key`、`x-texlate-base-url`、`x-texlate-model`、`x-texlate-dialect`）、首次启动原子创建的 `server_salt`（`0600`、`O_CREAT|O_EXCL`）以及 `tenant_for`（`local` 或 `k_<sha256[:12]>`）。上传与解压上限固定于 `server/settings.py`：`UPLOAD_CAP = 80 MiB`、`INFLATED_CAP = 300 MiB`、`MAX_FILES = 4000`。

- `server` 模式多租户隔离：所有 `/api` 写操作（`POST`/`PUT`/`DELETE`/`PATCH`）强制要求 `X-Texlate-Key`（缺省返 401 `auth_required`）；`get_task` 按 `row["tenant"] == auth.tenant` 校验归属，失配一律返 404（仅知晓 `task_id` 零访问权）；`/api/channels*` 全部关闭（403），`/api/settings` 写路由关闭（403）且读视图剥除 `cors_origins`/`glossary_dir`。
- BYOK 凭据脱敏：一次性请求头凭据仅存于内存 `Secrets` 中，绝不以明文落盘至 SQLite、事件流、日志或错误载荷（经 `install_log_scrub` 与 `scrub`/`scrub_deep` 全链路脱敏）。段级缓存的跨租户隔离策略统一见 [translate.md](translate.md)。
- 渠道固定与禁止回退：仅 `local` 模式允许传入 `options.channel_id` 绑定渠道与线上模型（不得同时携带 BYOK 头或 `TEXLATE_BASE_URL`/`TEXLATE_MODEL`/`TEXLATE_DIALECT` 环境变量覆盖）；一旦绑定（`secrets.pinned` 非空），执行期间禁用自动渠道回退，且 `POST /api/task/{id}/retry` 拒绝切换 `channel_id`（400）。

## 任务状态机、去重与 SSE 重放

任务生命周期由 11 个状态组成（定义于 `server/schemas/common.py` 与 `core/contracts.py`）：

- 活跃态（`ACTIVE_STATUSES`）：`queued`、`fetching`、`parsing`、`translating`、`compiling`。
- 终态（`TERMINAL_STATUSES`）：`done`、`partial`、`fault`、`cancelled`、`interrupted`、`needs_auth`。
- 可重试终态（`RETRYABLE_STATUSES`）：`fault`、`partial`、`cancelled`、`interrupted`、`needs_auth`（`done` 仅在 `mock_run`/`is_mock` 下允许强制重试）。
- 启动恢复（`recover_startup`）：遗留的非 `queued` 活跃任务按凭据源转为 `needs_auth`（`auth_source == "header"`）或 `interrupted`；`queued` 且 `auth_source == "header"` 的任务同样转为 `needs_auth`。

建任务去重（`deps.py::_check_cache_key_reuse`）：部分唯一索引 `uq_tasks_cachekey_active` 覆盖 `(*ACTIVE_STATUSES, "interrupted")`；命中同 `cache_key` 的占槽任务时返回 HTTP 409（`duplicate_active`，响应体携带 `task_id` 供调用方收编/订阅），`prefer == "reuse"` 时可复用本租户 `done` 或 `needs_auth` 行。

SSE 事件流（`server/events.py`）：支持通过 `Last-Event-ID` 或 `?after=` 按递增 `seq` 重放；冷重放截断至最新 `round` 边界之后并过滤内部 `round` 帧与旧轮 `done` 帧；重放存在缺口时先发射 `resync` 帧；单订阅队列有界（`_SUB_QUEUE_MAX = 512`），积压溢出时断流以便客户端凭游标重连补齐。

## 核心路由契约

| 路由                                            | 契约与关键边界                                                                                                                                                                                                                                                                                               |
| ----------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `GET /api/health`                               | `server` 模式返回 `{mode, ok, db, queue_depth}`（探活异常时 `db=false` 仍返 200）；`local` 模式返回 `{mode, ok, version, commit, started_at, compilers, env_override, ready: {compiler, credential}, platform, data_dir}`                                                                                    |
| `POST /api/tools/install-hjfy`                  | 仅 `local` 模式可用，触发 `<数据目录>/tools/` 工具链安装                                                                                                                                                                                                                                                     |
| `GET /api/discover/feed`                        | 代理榜单（`compact=true` 仅下发卡片字段）；无 `og` 路由                                                                                                                                                                                                                                                      |
| `GET /api/discover/search`                      | 代理快搜（`q` 限 1–200 字符）                                                                                                                                                                                                                                                                                |
| `GET /api/discover/overview/{arxiv_id:path}`    | 导读（zh 优先/en 兜底），负结果缓存以防穿透上游三步链                                                                                                                                                                                                                                                        |
| `GET /api/task/{id}/reader`、`align`、`sentmap` | `reader` 仅做缓存探测（缺对齐时标 `align_pending`）；`align` 单飞合并；`sentmap` 按 `v=2` 惰性升级，`?version=` 不可变冲突返 409                                                                                                                                                                             |
| `PUT /api/task/{id}/reader/position`            | 写入 `reading.json` 并单调推进 `last_read_at`；`document_version` 失配返 409                                                                                                                                                                                                                                 |
| `GET /api/task/{id}/bib`                        | 单飞懒构建 `build_bib_json`，`?version=` 失配返 409                                                                                                                                                                                                                                                          |
| `GET /api/task/{id}/refs/meta`                  | S2 批量查询（450 条/批）与 Crossref 回退（并发 4、上限 24）；S2 未命中或瞬时故障不写入 `DOI:` 负缓存                                                                                                                                                                                                         |
| `GET`/`PUT /api/task/{id}/refs/kept`            | 经 `canonical_bib_lookup` 归一化旧键，取消收藏时删除历史别名；`kept_put(task_id, payload.key, {})` 落库                                                                                                                                                                                                      |
| `GET /api/task/{id}/refs.bib`                   | `reader/bibexport.py` 三通道（原 `.bib` > 远端 DOI/arXiv > `meta_to_bib`），上限 400 条、`REMOTE_DEADLINE_S = 20.0`、`REMOTE_CONCURRENCY = 4`、`CROSSREF_MIN_OVERLAP = 0.5`，通过 `X-Refs-Degraded`/`X-Refs-Truncated` 提示降级而非返回 502                                                                  |
| `POST /api/task/{id}/latex`                     | `reader/srccut.py` 源码切片（`arxiv_html` 返 422 `no_latex_source`）；三级回退（`base/` → `src.tar` 头校验 → `dual.json` 近似），`ANCHOR_MAX = 400`、`OUT_CAP = 256 KiB`，支持 `sent`/`whole` 与 `gaps`                                                                                                      |
| 任务修订与重译                                  | 维护 `execution_no` 与 `published_rev`（不可用返 409 `revision_unavailable`）；重译响应带 `X-Texlate-Retranslate-Cursor`（`execution_no:seq:after`），`GET /chunks?seqs=N` 仅在 `after` 后出现 `status == "ok"` 时回显（旧 `execution_no` 返 409）；已发布 TeX 任务仅改 `options.engine` 时走 `rebuild_only` |
| 版本、瘦身与分享                                | `GET /api/arxiv/{id}/versions`、`POST /api/tasks/slim`、`POST /api/task/{id}/share/pack` 与 `POST /api/share/import`                                                                                                                                                                                         |

## 渠道注册表与探测（`src/texlate/llm/channels/`）

`channels.json`（v2）以 `0600` 原子写入，约束 `MAX_CHANNELS = 16`、`MAX_MODELS_PER_CHANNEL = 8`、`PRIORITY_STEP = 10`、`MAX_CONCURRENCY_CAP = 64`，支持 `reasoning_effort` 且强制 `api_key` 与 `key_env` 互斥，变更 `base_url` 时清空旧凭据。

`routing.py::Cooldowns` 按错误类别执行冷却：`AuthError`/`BillingError` 渠道级 300 s，传输错误（`-1`）渠道级 60 s，`EndpointNotFoundError`/不可重试错误模型级 600 s，可重试错误模型级 60 s，`ContentFilterError`/`LengthTruncatedError`/`EmptyContentError` 为 0 s。`probe.py` 设定 `DIRECTORY_TIMEOUT_S = 8`、`MODEL_TIMEOUT_S = 25`、`_PROBE_CONCURRENCY = 4`，持久化 `last_probe` 时剥除 `sample`，配置漂移时返回 409 `channel_changed`。`server/channel_runtime.py` 仅在 `local` 模式下保留每渠道/模型最近 20 个任务的运行观测。

## 后台维护（`sweep.py`）

后台清理每 600 s 执行一轮：终态任务瘦身、`src.tar` 硬链接去重（`dedup_live_src_tars`）、按 `retention_days`/`retention_max_gb` 过期删除、缓存裁剪（90 天或 10 万行）与 SQLite WAL checkpoint；服务启动时额外清扫孤儿任务目录与 `upload-spool`。
