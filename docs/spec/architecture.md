# 管线与责任边界

TeXlate 的 LaTeX 主路径是获取源码、解析可译段、调用模型、回写源码、编译并生成阅读产物。当前代码是行为依据；各层契约随实现同步更新。

## 主管线

```text
arxiv / upload → latex.gullet + latex.segmenter
  → core.models (ChunkIn / PhIssuer)
  → llm.engine.XlatPipeline + llm.validate → latex.reconstruct
  → compile.project + compile.engine.route → hjfy-pdflatex / xelatex
  → compile.fix.precheck / pipeline.tex.logfix / compile.fix.fixloop (+ pipeline.tex.llmfix)
  → compile.log.judge
  → zh.pdf + compile.align (geomap v2 / sentmap.json) + compile.bib + server/store
```

`pipeline/` 是 L2 统一编排层，供 `cli/`、`server/runner/` 与 `bench/` 共享同一套阶段契约、编译修复链与共享包逻辑；构建隔离、修订快照与单块重译分别落在 `pipeline/tex/candidate.py`、`pipeline/tex/revision.py` 与 `pipeline/tex/retranslate.py`。修改公共管线语义前须核对 CLI、服务端与评测三类消费者，避免各自维护分叉的失败与重试逻辑。

## 四层 DAG 与模块所有权

代码库遵循四层单向依赖 DAG（`L0 ← L1 ← L2 ← L3`），下层不得向上导入上层：

| 层级 | 包 / 目录   | 责任与契约                                                                                                                                                                                                                                                      |
| ---- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| L0   | `core/`     | 配置与环境变量、日志脱敏、文件系统与压缩包安全、arXiv ID 与 DOI 归一（`core/ids.py`）、领域模型（`core/models.py`）、共享契约常量、TeX 扫描与分句、子进程沙箱与失控输出哨兵                                                                                     |
| L1   | `arxiv/`    | 限速获取、钉版缓存、安全解包、HTML 降级抓取、元数据与来源探测；[获取契约](arxiv-source.md) · [ID 归一化](arxiv-id-canon.md)                                                                                                                                     |
| L1   | `latex/`    | `gullet/` 宏展开、`segmenter/` 切块、占位符与 `reconstruct/` 回写（含锚点注入）；[解析契约](latex-pipeline.md)                                                                                                                                                  |
| L1   | `llm/`      | `gateway/` 协议客户端与模型发现、`channels/` 渠道 schema/持久化/凭据/路由/冷却/探针、`protocol/` 提示词/合批/占位符/适配、`terms/` 术语表、`engine/` 调度/状态/修复、`validate/` 规则校验与拦截网；[翻译契约](translate.md) · [校验契约](validate.md)           |
| L1   | `compile/`  | `engine/` 双引擎与路由（`hjfy-pdflatex` / `xelatex`）、`project/` 预处理与中文注入、`bib/` 参考文献提取与构建、`log/` 日志解析与判定、`fix/` 纯 Python 修复循环、`align/` 对齐解码与 `geomap v2` 旁车；[编译契约](compile.md) · [对齐契约](reader-alignment.md) |
| L1   | `formats/`  | EPUB/DOCX 双语插译、安全过滤与 DRM 检查；[导出与共享](../guide/export-share.md)                                                                                                                                                                                 |
| L2   | `pipeline/` | `tex/` 主管线（编排、logfix、llmfix、修订、候选与单块重译）、`html.py`、`pdf.py`（BabelDOC 子进程）、`doc.py`、`share.py` 共享包、`chunks.py`、`xlat_support.py`；实验性离线 HTML 导出 `oxide.py` / `oxide_projection.py`（仅 Linux x86_64，不替代主路径）      |
| L3   | `cli/`      | Typer 命令行入口（`fetch`、`parse`、`run`、`web`、`service`、`export`、`oxide`、`share`、`channels`、`doctor`、`tools`、`version`）                                                                                                                             |
| L3   | `server/`   | FastAPI `app.py`、`routers/`、`schemas/`、`http/`、SQLite `store/`、执行器 `runner/`、`reader/`（源码切片与 BibTeX 导出）、`events.py` 与产物授权；[服务契约](server.md)                                                                                        |
| 前端 | `web/`      | SolidJS + `pdfjs-dist` 双语阅读器，消费 REST/SSE 与 OpenAPI 生成类型；[阅读器契约](reader.md)                                                                                                                                                                   |
| 插件 | `zotero/`   | Zotero 7 插件，消费与 `web/` 同源生成的 OpenAPI 契约调用服务端 REST API，不内置独立翻译管线                                                                                                                                                                     |
| 评测 | `bench/`    | 无核评测脚本（拉取、编译、端到端、汇总、盲评、句级定位），语料数据驻仓外；[评测契约](benchmark.md)                                                                                                                                                              |

`core/` 定义跨层原语（如 `core/models.py` 的 `ChunkIn`/`PH_RX`/`PhIssuer`、`core/ids.py` 的 `CanonId`/`canon`/`try_canon`）。各子包统一静态导出公开接口。`scripts/export_openapi.py` 负责离线生成 `contracts/{openapi,enums}.json` 以及 `web/src/api/` 与 `zotero/src/generated/` 下的同源 TypeScript 类型与枚举。编码风格与测试替换约定见[代码约定](../dev/conventions.md)。

## 入口与产物归属

CLI 本地执行经 `cli/` 调用 `pipeline/`；`texlate run --server` 以瘦客户端形态向服务端提交任务并下载校验产物。服务端经 `server/app.py` 暴露 REST/SSE API 并可挂载 `web/` 构建产物；Zotero 插件是远端客户端。

LaTeX 任务保留源树、分块与翻译状态，产出中文源码包、PDF 与对齐数据；实际暴露文件由服务产物清单与 `KIND_URL`/`URL_KIND` 白名单控制。候选构建写入独立目录，完成校验后才推进 `published_rev`；翻译交付、编译交付与版面检查分别判定，占位符还原与内容完整性检查不得因 PDF 编译成功而跳过，失败任务仍可能含不可再生的付费译文。

HTML 路径（`pipeline/html.py`）以 DOM 分块与回插替代 LaTeX 编译；PDF 路径（`pipeline/pdf.py`）通过独立子进程调用 BabelDOC；EPUB/DOCX（`pipeline/doc.py` 与 `formats/`）复用翻译器插译，DRM 拒绝没有放行开关。实验性 `texlate oxide`（`pipeline/oxide.py` / `pipeline/oxide_projection.py`）为仅限 Linux x86_64 的离线 TeX→HTML 导出器，经 `isolated_bwrap_wrap` 与 `prlimit` 沙箱调用固定摘要的 `latexml_oxide`（`0.8.0-b954c9e5162`），仅消费既有原文工程与版本 1 `dual.json`（上限 10,000 条目、256 MiB、135 s 超时与 64 MiB 单文件），仅将 PNG/JPEG/SVG 内嵌为 `data:` URI（其余省略），校验 `en.html`/`zh.html` 结构与公式一致后原子发布，不调用模型也不改动 PDF。降级路径不承诺 LaTeX 源码复制能力。

共享包与任务去重共同消费 `pipeline/share.py` 的 `PIPELINE_VERSION`，任务去重与服务端段缓存另受 `cache_scope()` 隔离（公开共享包始终密钥无关），客户端不得自行拼算替代键。凭据的运行期所有权与可复用终态见[服务端](server.md)，缓存隔离见[翻译契约](translate.md)（§8“缓存层级、持久化与残英清扫”）。具体命令参数与 HTTP 字段以 `texlate <cmd> --help`、`/openapi.json` 及实现为准。
