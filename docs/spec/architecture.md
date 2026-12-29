# 管线与责任边界

TeXlate 的 LaTeX 主路径是获取源码、解析可译段、调用模型、回写源码、编译并生成阅读产物。当前代码是行为依据；各层契约随实现更新。

## 管线

```text
arxiv / upload → latex.gullet + segmenter
  → chunks + placeholders → xlat.pipeline + xlat.validate → reconstruct
  → compile.prepare + engine.route → hjfy-pdflatex / xelatex
  → precheck / pipeline.logfix / compile.fixloop (+ pipeline.llmfix) → judge
  → PDF + compile.align (seqpos) + registered artifacts
```

`pipeline/` 是 L2 统一编排层，供 CLI、服务端运行器（`server/runner/`）与评测共享同一套阶段契约、编译修复链与共享包逻辑；编译日志归因重译在 `pipeline/logfix.py`，LLM 修复钩子在 `pipeline/llmfix.py`，纯 Python 编译修复循环在 `compile/fixloop.py` 与 `compile/fixops/`。修改公共管线语义前须核对 CLI、服务端与评测三类消费者，避免各自维护分叉的失败与重试逻辑。

## 四层 DAG 与模块所有权

代码库遵循严格的四层单向依赖 DAG（`L0 ← L1 ← L2 ← L3`），下层不得向上导入上层：

| 层级 | 包 / 目录   | 责任与契约                                                                                                                                   |
| ---- | ----------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| L0   | `core/`     | 配置与环境变量、日志脱敏、文件系统安全、文本与编码、诊断、沙箱与 TeX 日志原语                                                                |
| L1   | `arxiv/`    | arXiv ID 归一、限速获取、钉版缓存、安全解包、HTML 降级与元数据；[获取契约](arxiv-source.md)                                                  |
| L1   | `channels/` | 渠道配置 schema、持久化存储、凭据解析、路由与冷却、两段探针；[服务契约](server.md)                                                           |
| L1   | `latex/`    | gullet 展开、segmenter 切块、占位符与源码回写（含锚点注入）；[解析契约](latex-pipeline.md)                                                   |
| L1   | `xlat/`     | 组批、网关客户端、术语表、规则校验与拦截网（`xlat/validate/`）、重试阶梯与断点；[翻译契约](translate.md)                                     |
| L1   | `compile/`  | `hjfy-pdflatex` / `xelatex` 双引擎、预处理与中文注入、修复循环（`fixloop.py`/`fixops/`）、对齐解码（`align/`）与判定；[编译契约](compile.md) |
| L1   | `formats/`  | EPUB/DOCX 双语插译、安全过滤与版权检查；[用户操作](../guide/export-share.md)                                                                 |
| L2   | `pipeline/` | LaTeX/HTML/PDF/文档端到端编排、单块重译、logfix/llmfix 修复与共享包（`share.py`）                                                            |
| L3   | `cli/`      | Typer 命令行入口（`fetch`/`parse`/`run`/`web`/`service`/`export`/`share`/`channels`/`doctor`/`tools`）                                       |
| L3   | `server/`   | FastAPI 路由、Pydantic schema、SQLite `store/`、任务执行器 `runner/`、事件总线与产物授权；[服务契约](server.md)                              |
| 前端 | `web/`      | SolidJS + 直接 `pdfjs-dist` 双语阅读器，消费 REST/SSE 与定位数据；[阅读器契约](reader.md)                                                    |
| 插件 | `zotero/`   | Zotero 7 插件，通过生成的 OpenAPI 契约调用服务端 REST API，不内置独立翻译管线                                                                |
| 评测 | `bench/py/` | 评测框架与账本，数据驻仓外；[评测存储契约](bench-trizone.md)                                                                                 |

核心领域模型（如 `ChunkIn`）定义在 L0 `core/models.py`，跨层共享的环境变量、日志脱敏与 TeX 扫描原语统一收口在 `core/`。各子包统一静态导出公开接口，不再使用 PEP 562 惰性门面；编码风格与测试替换约定见[代码约定](../dev/conventions.md)。

## 入口与产物

CLI 本地执行经 `cli/` 调用 `pipeline/`；`run --server URL` 以瘦客户端形态向服务端提交任务并下载校验产物。服务端经 `server/app.py` 暴露 REST/SSE API，并可挂载 `web/` 构建产物；Zotero 插件是远端客户端。

LaTeX 任务保留源树、分块与翻译状态，生成中文源码、PDF 和对齐数据；实际暴露文件由服务产物清单控制。占位符还原与内容完整性检查不能因 PDF 编译成功而跳过。翻译交付、编译交付与版面质量分别判定，失败任务仍可能含不可再生的付费译文。

HTML 路径以 DOM 分块与回插替代 LaTeX 解析编译；PDF 路径经 `pipeline/pdf.py` 调用 BabelDOC 子进程；EPUB/DOCX 经 `pipeline/doc.py` 与 `formats/` 复用翻译器进行插译。降级路径不承诺 LaTeX 源码复制能力。BabelDOC 保持独立进程边界；EPUB 的 DRM 拒绝没有放行开关。

共享包与任务去重共同消费 `pipeline/share.py` 的缓存键与 `PIPELINE_VERSION`，客户端不得自行拼算替代键。凭据的运行期所有权、缓存隔离与可复用终态见[服务端](server.md)。具体命令参数与 HTTP 字段以 `texlate <cmd> --help`、`/openapi.json` 及实现为准。
