# arXiv 源获取层规范

本层（`src/texlate/arxiv/`）负责将 arXiv 标识符（含可选 `vN` 钉版）转化为本地可用的解包源码树与元数据，涵盖限速纪律、HEAD 预检、魔数判别、安全解包、主文件定位、钉版缓存、元数据拉取与降级裁决。本文是现行实现的契约说明，与代码冲突时以代码为准；历史实测见 [获取与语料实验](../research/2026-10-16-获取与语料实验.md)。

## 0. 定位与消费方

获取层属于 L1 上游模块，只负责获取源码并定位主文档，不向上导入翻译、编译或服务层。

| 消费方                                 | 入口                                          | 使用能力                                                          |
| -------------------------------------- | --------------------------------------------- | ----------------------------------------------------------------- |
| CLI（`texlate fetch` / `texlate run`） | `cli/fetch.py` / `cli/run.py`                 | `acquire_source` 全链与 `--offline` 离线缓存模式                  |
| Web 任务（LaTeX 路径）                 | `server/runner/tex.py`                        | `acquire_source` + `fetch_metadata`（学科类目喂术语层）           |
| Web 任务（HTML 路径 `arxiv_html`）     | `server/runner/other.py` / `pipeline/html.py` | `arxiv/html.py::fetch_html` 与 DOM 分块                           |
| 降级裁决                               | `arxiv/meta.py::degrade`                      | L2 HTML / L3 PDF 探测（产品 L3 经 `pipeline/pdf.py` 交 BabelDOC） |

批量语料抓取驻留在 `bench/` 侧，不通过本层高频访问 `arxiv.org`（见 §6）。

## 1. 在线获取：端点与请求纪律

### 1.1 端点表

实现仅使用官方端点；下载链路在 `arxiv.org` 与 `export.arxiv.org` 间故障转移（`fetch.py::DEFAULT_HOSTS`），代理传输全失败时具备直连回退。

| 用途           | 路径                                                          | 代码位置                                                       |
| -------------- | ------------------------------------------------------------- | -------------------------------------------------------------- |
| e-print 源码包 | `/src/{id}[vN]`（与 `/e-print/` 同义）                        | `fetch.py::Fetcher.head_src` / `get_src`                       |
| HTML 版        | `/html/{id}[vN]`                                              | `Fetcher.head_path` / `get_path`（`html.py::fetch_html` 消费） |
| PDF            | `/pdf/{id}[vN]`                                               | `Fetcher.head_path` / `get_path`（降级探测与 PDF 路径取件）    |
| abs 页         | `/abs/{id}[vN]`                                               | 归 `content` 限流类；当前产品链未作为元数据源消费              |
| Atom 元数据    | `export.arxiv.org/api/query?id_list={id}`                     | `meta.py::_atom_meta`（单篇查询）                              |
| OAI-PMH        | `oaipmh.arxiv.org/oai?verb=GetRecord&metadataPrefix=arXivRaw` | `meta.py::_oai_meta`（Atom 缺版本史或失败时回退）              |

### 1.2 请求纪律（硬约束）

- **User-Agent**：`Fetcher` 以 `DEFAULT_UA` 标明项目名称、版本与联系信息[^arxiv-api]。
- **限速桶（`ratelimit.py::RateLimiter`）**：按 `(host, path_class)` 分桶（`api`/`oai`/`content`/`other`），同 host 全局串行、任意两请求间隔 ≥ 3.05s。
- **日预算与持久化**：单实例日预算 180 次请求（`DAILY_BUDGET`），超限抛出 `BudgetExhaustedError`[^layer]；桶状态与计数持久化到 `ratelimit.json`，进程重启不丢失熔断与预算状态。
- **HEAD 预检与条件请求**：GET 前先执行 `HEAD /src/{id}` 获取解析版本号、格式提示、体积上限校验（拒绝 > 150MB）与 `etag`；支持 `If-None-Match` / `If-Modified-Since` 条件重验证（304 → `FetchStatus.NOT_MODIFIED`）[^probes]。
- **重试与断路器**：对 406/429/5xx 瞬时错误最多重试 3 次（10s→30s→90s + 确定性 jitter，尊重 `Retry-After` 上限 300s）；404 直接返回 `not_found`。同桶连续 2 次命中 429/406/403 触发熔断 park（初始 30 分钟，指数退避上限 2 小时）[^arxiv-sanity]；`ParkedError` 与 `BudgetExhaustedError` 直接向上抛出，不静默切 host 续打。

### 1.3 版本语义

- `{id}` 表示最新版本，`{id}v{N}` 表示固定版本。ID 归一化规则（含 URL/前缀剥离与新旧式校验）详见 [arxiv-id-canon.md](arxiv-id-canon.md)。
- 缓存目录始终按解析后的确定版本号落位。命中缓存时若元数据表明上游存在更新版本，仅附加 `stale:v{N} available` 告警，不自动替换缓存版本。

### 1.4 `acquire_source` 主流程（`acquire.py` / `fetch.py`）

在线路径按 HEAD 预检（含 etag 短路）→ GET 与魔数解包 → `SourceCache.commit` 原子提交三段执行；`offline=True` 或 `TEXLATE_OFFLINE=1` 时完全零网络：钉版精确查缓存，未钉版取本地最高版本，缺失时返回 `offline_no_cache`，绝不悄悄回退联网。

返回状态集 `AcquireStatus`：`ok`、`cache_hit`、`not_found`、`pdf_only`、`unknown_format`、`unpack_error`、`too_large`、`parked`、`budget_exhausted`、`error`。终态条目（`pdf_only`/`unknown_format`）命中缓存时透传原终态，缓存目录元数据损坏时返回 `corrupt_cache` 而不静默重下。

## 2. 魔数判别、安全解包与主文件定位

### 2.1 三态判别（`sniff.py`）

以字节魔数优先判定输入载荷为 `TAR`（gzip 封装或未压缩 tar，用 `tarfile` 实测打开而非仅查 `ustar` 偏移）、`SINGLE`（单 `.tex` 压缩文件）、`PDF`（`%PDF` 头，无源码走 L3）或 `UNKNOWN`。源码包内若正文仅为 `\includepdf`/`\pdfpages` 包装壳（`check_pdf_wrapper`），视为不可翻译源码壳并转入降级链[^layer]。

### 2.2 路径安全与成员规范（`unpack.py`）

逐成员执行安全校验，拒绝 `..` 路径穿越、绝对路径与盘符、指向包外的符号/硬链接、设备/管道/套接字文件、setuid/setgid 权限位、控制字符与 UTF-16 代理字符。约束解压总大小 ≤ 512MB、成员数 ≤ 20,000、单文件 ≤ 100MB；对同名成员采用 last-wins 并在收尾对经符号链接写穿的别名执行元数据对账；对大小写折叠冲突自动改名并记录告警；对截断坏头整包拒绝。

每个解包目录落盘 `raw.*` 原始字节、`extracted/` 过滤源码树、`files.txt` 与记录路径/大小/sha256/类型的 `mtree.txt`。极小成员（< 100B）或带 `%auto-ignore` 头者标记为 `stub`。

### 2.3 主文件定位与引用拓扑（`locate.py`）

1. 在 `.tex`/`.ltx`/`.latex` 候选中（剥除注释后）筛选含 `\documentclass` 或 `\documentstyle` 的文件（正则单源位于 `core/texscan.py`）。
2. 多候选按含 `\begin{document}`、引用图根节点、常见主文件名先验与目录深度排序；多个独立根标记 `multi_doc` 并保留候选清单。
3. 零候选视为非 LaTeX 文档（plain TeX/ConTeXt 等），不强行猜测。
4. 识别 `\input`/`\include`/`\InputIfFileExists`/`\subfile`/`\import`/`\subimport`/`\includestandalone`/`\CatchFileBetweenTags` 与 `\bibliography`，带绝对路径环检测防死循环。最终展开语义权威以 `latex/gullet` 为准（见 [latex-pipeline.md](latex-pipeline.md)）。

## 3. 元数据层（`meta.py`）

`fetch_metadata(id, fetcher)` 优先请求 Atom API，缺少版本号或失败时回退 OAI-PMH `GetRecord`（`arXivRaw`）[^oai-pmh]。`PaperMeta` 字段包含标识、解析版本与最新版本、标题、作者、摘要、主类目与全类目（供术语表按学科匹配）、发布/更新时间、DOI、期刊信息、备注、许可链接与版本列表。`license` 字段随元数据保存，当前产品链不设许可拦截门。

## 4. 钉版缓存（`cache.py::SourceCache`）

缓存按 `{cache_root}/{id}v{ver}/` 组织，使用 `.staging` 临时目录原子重命名提交；覆盖同版时经 `.old` 备份支持失败回滚；不存在的版本记录 `.bad-version` 哨兵防止重复请求。

缓存键分两层：

- **源码层（本层）**：`arxiv_id @ resolved_version`，跨任务、跨语言、跨模型共享；
- **产物层（L2 `pipeline/share.py::cache_key_for`）**：由 `arxiv_id@ver`、模型、`PIPELINE_VERSION`、目标语言、取源通道、前置翻译集与可选凭据指纹组成，解析器或提示词升级只使产物层失效而不重下源码。

## 5. 降级链（`meta.py::degrade` + `html.py`）

```text
L1 e-print 源码 ── parse_failed / compile_failed ──► L2 arXiv HTML（LaTeXML DOM）
       │
       └── pdf_only / not_found / stub ───────────► L3 官方 PDF（BabelDOC sidecar）
```

- **L2 HTML（`arxiv/html.py`）**：`fetch_html` 直接拉取 `/html/{id}[vN]`；404 或无 `ltx_document` 节点抛出 `HtmlNotAvailableError`。`parse_arxiv_html` 将 `ltx_para`/`ltx_title`/`ltx_caption`/`ltx_note` 拆分为 `ChunkIn`，数学/引用/图表等行内节点编码为 `[[TYPE_n]]` 占位符，并用 `data-chunk` 标记块与阅读器 1:1 对齐。
- **L3 PDF**：取官方 `/pdf/{id}[vN]` 经 `pipeline/pdf.py` 交 BabelDOC 独立子进程翻译；引擎保留独立进程与依赖边界，详见 [architecture.md](architecture.md) 与 [格式边界决策](../../.agents/notes/implemented/architecture/2026-09-15-技术栈与格式边界.md)。

### HTML 回填与本地 TeX 导出

官方 HTML 与本地转换都在原树上写入纯文本。公式、引用、代码和图形保留原节点。每两个保护对象之间只允许一个可写文本节点，标记顺序或边界无法核对时整块保留原文。官方 HTML 的 `dual.json` 在每行 `projection` 记录写入结果。原始译稿仍保留在 `zh` 中，实际写入以 `applied` 为准。

已有 TeX 任务可用原文工程和同次构建的 `dual.json` 离线生成独立阅读页。命令不会调用翻译模型或改动 PDF。当前仅支持 Linux x86_64，需安装 `bwrap`、`prlimit` 并提供 `latexml_oxide 0.8.0-b954c9e5162`，二进制 SHA-256 为 `8f002a235fd58e680721459c995605a0845fd6ba6edeb10c9d3ba8c16bf8a248`。可执行文件在 PATH 时可省略 `--binary`。

```bash
texlate oxide ./base --main main.tex --dual ./dual.json --out ./html --binary ./latexml_oxide
```

`--main` 相对原文工程，`--out` 必须是工程外尚不存在的目录。工程禁止链接和特殊文件，最多 10,000 个目录项、256 MiB。转换进程禁网并只读挂载原文，超时 135 秒。校验失败时不发布目录。成功后打开 `en.html` 或 `zh.html`，本地 PNG、JPEG 和 SVG 以图片内嵌。无法核对的图片在 `manifest.json` 的 `assets` 中标为 `omitted`。

译文只复用状态为 `ok` 且能在原文和 DOM 唯一核对的块。行内数学核对 TeX 注解，简单引用核对源码行列、原命令和文件，段首加粗短语另验两侧边界。其余块可能仍显示原文。清单的 `coverage` 分列可译 HTML 块和正文块的复用数，`units` 记录逐块原因，`structure` 记录重读两页后的结构、公式和链接检查。覆盖率不代表译文质量或浏览器显示效果。

## 6. 批量渠道与边界声明

主体评测语料通过 `bench/` 侧批量渠道获取，不进入产品获取层（详见 [corpus.md](corpus.md)）[^arxiv-bulk]。产品层暂不实现 OAI `ListRecords` 翻页、RSS 订阅、DataCite 版本反查与自动许可拦截门。

### 参考文献

[^arxiv-api]: arXiv. arXiv API User's Manual. [info.arxiv.org/help/api/user-manual.html](https://info.arxiv.org/help/api/user-manual.html)

[^arxiv-bulk]: arXiv. arXiv Bulk Data Access. [info.arxiv.org/help/bulk_data.html](https://info.arxiv.org/help/bulk_data.html)

[^arxiv-sanity]: karpathy/arxiv-sanity issue #80：arXiv denied.html 机器人封禁口径。[github.com/karpathy/arxiv-sanity](https://github.com/karpathy/arxiv-sanity/issues/80)

[^layer]: TeXlate 调研档案：[获取与语料实验](../research/2026-10-16-获取与语料实验.md)（速率桶、406 配额、三态比例与版本语义）。

[^probes]: TeXlate 调研档案：[获取与语料实验](../research/2026-10-16-获取与语料实验.md)（HEAD 预检与条件请求）。

[^oai-pmh]: TeXlate 调研档案：[获取与语料实验](../research/2026-10-16-获取与语料实验.md)（OAI-PMH 限流桶与元数据字段）。
