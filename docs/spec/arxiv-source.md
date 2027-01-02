# arXiv 源码获取与投影契约

`src/texlate/arxiv/` 负责 arXiv 源码的下载、限流、缓存、解包、主文件定位、元数据与 HTML 投影。ID 归一化单一事实源位于 `src/texlate/core/ids.py`（见 [arxiv-id-canon.md](arxiv-id-canon.md)）；`arxiv/id.py` 仅作薄重导出，`arxiv/fetch.py` 是完整的在线 HTTP 下载器并在保留旧导入面的同时重导出 ID 符号，`arxiv/__init__.py` 聚合重导出全层公共 API。

## 缓存、状态机与离线零网络保证

`cache.py` 将源码缓存置于 `cache_root() / "src"`，写入采用暂存目录 `.staging-<hex12>` 与回滚目录 `.old-<hex12>` 原子替换，`_MAX_RESOLVED_VERSION = 999_999`。`find_versions` 拒绝通配符、`/` 与 `..`。`acquire.py` 在缓存目录存在但 `meta.json` 不可读时直接返回 `AcquireStatus.ERROR`（`detail="corrupt_cache"`），不静默重下。

`AcquireStatus`（`arxiv/fetch.py`）枚举全部端到端终态：`ok`、`cache_hit`、`not_found`、`pdf_only`、`unknown_format`、`unpack_error`、`too_large`、`parked`、`budget_exhausted`、`error`。当缓存条目自身记录为 `pdf_only` 或 `unknown_format` 且命中 `etag` 时如实透传原状态，不伪装成 `cache_hit`。

离线模式下（`TEXLATE_OFFLINE=1` 或 `acquire_source(..., offline=True)`）提供零网络保证：跳过一切 `HEAD`/`GET` 请求，钉版时精确查询 `{id}v{ver}`，未钉版时取本地已缓存最高版本；未命中缓存时返回 `AcquireStatus.ERROR` 且 `detail="offline_no_cache:{want}"`。

## 下载、条件请求与限流

| 模块           | 关键常量与约束                                                                                                                                                                                                                                                                                                                                                  |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `fetch.py`     | `DEFAULT_HOSTS = ("arxiv.org", "export.arxiv.org")`、`DL_CAP = 150 MiB`、`RETRY_DELAYS = (10.0, 30.0, 90.0)`、`MAX_RETRY_AFTER_S = 300.0`、`TRANSIENT_STATUS = {406, 429, 500, 502, 503, 504}`；所有主机传输层失败且存在环境代理时切直连绕过代理重探一轮；请求头绝不设置 `Accept-Encoding: identity`（否则易触发 WAF 406）；`DEFAULT_UA` 声明项目标识与联系信息 |
| `ratelimit.py` | `GAP_SECONDS = 3.05`、`DAILY_BUDGET = 180`、`PARK_BASE_SECONDS = 1800.0`、`PARK_MAX_SECONDS = 7200.0`、`BREAKER_STRIKES = 2`、`_PARK_STEP_MAX = 60`；按 `(host, path_class)`（`api`/`oai`/`content`/`other`）分桶，节流按 host 全局生效；429/406/403 计入熔断，2xx/3xx/404 重置熔断                                                                             |

在线取源先执行 `HEAD /src/{id}` 预检获取 `resolved_version`、格式提示、`etag`、`last_modified` 与 `content_length`（超 `DL_CAP` 直接返回 `too_large`）；若缓存命中且 `etag` 一致则直接短路返回命中结果（跳过 `GET`）。进入 `GET` 阶段时携带 `If-None-Match` 与 `If-Modified-Since` 条件头，收到 `304 Not Modified` 时复用缓存。

## 解包、嗅探、定位与元数据

- `unpack.py`：`MAX_MEMBERS = 20_000`、`MAX_FILE_BYTES = 100 MiB`、`MAX_TOTAL_BYTES = 512 MiB`、`STUB_SIZE = 100`、`STUB_PREFIX = b"%auto-ignore"`。故意不使用 `tarfile` `filter="data"` 以保留显式拒绝告警，逐成员执行安全红线：拒绝 `..`、绝对路径/盘符前缀、控制字符与 UTF-16 代理区字符、setuid/setgid 位（`0o6000`）、非普通文件（设备/FIFO/socket）、逃逸出包树的符号链接与硬链接，以及尾部非全零损坏 tar 块。树内符号链接保留并经别名对账，第 2 遍物化硬链接，仅大小写不同的路径冲突追加 `~c2` 重命名。
- `sniff.py`：`MAX_INFLATED = 512 MiB`、`WRAPPER_TEXT_CAP = 2048`。`is_wrapper` 要求同时满足含 `\includepdf*`、无章节标题且可见正文小于 2 KB；`is_stub` 不要求 `\includepdf`。
- `locate.py`：解析主文件及其 `\input` 族引用的闭合依赖图。
- `meta.py`：`fetch_metadata` 以 Atom API 为主源获取标题、作者、摘要与规范化版本号（复用 `normalize_arxiv_id`/`req_base_ver`/`valid_id`）；当 Atom 请求失败或缺失 `resolved_version` 时自动回退 OAI-PMH `arXivRaw`（补充完整版本史与 `license`）。

## arXiv HTML 投影

`html.py` 面向上游 LaTeXML HTML：

- `marked_html`：为可译块注入 `data-chunk` 标记。
- `doc_chunks`：按 `TRANSLATE_CTX` 过滤可译片段。
- `editable_html` 与 `HtmlTarget.project`：执行原地文本节点投影，返回状态字面量 `"applied"`、`"source_mismatch"`、`"unchanged"`、`"marker_mismatch"`、`"ambiguous_boundary"` 或 `"protected"`，拒绝破坏 DOM 结构或越界修改保护节点。

实验性离线 TeX → HTML 导出通道（`src/texlate/pipeline/oxide.py`）属于 L2 管线，不在本获取层契约内，见 [architecture.md](architecture.md)。
