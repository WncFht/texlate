# TeXlate 文档

TeXlate 将 arXiv LaTeX 源码翻译并重编译成中文 PDF，提供双语阅读器。使用从[快速开始](guide/quickstart.md)进入，开发从[开发与验证](dev/development.md)进入。本文是统一导航；维护要求见[文档维护契约](MAINTENANCE.md)。

## 使用

| 文档                                | 任务                             |
| ----------------------------------- | -------------------------------- |
| [快速开始](guide/quickstart.md)     | 安装、自检与首次翻译             |
| [命令行](guide/cli.md)              | 取源、翻译、工具管理与远端调用   |
| [Web 服务](guide/web.md)            | 启动、阅读、上传、部署与故障恢复 |
| [渠道与密钥](guide/byok.md)         | 配置模型渠道、凭据和配额         |
| [导出与共享](guide/export-share.md) | EPUB、DOCX 与共享译文包          |

升级本地论文库前，参见[历史译稿迁移指南](upgrade-guide/v0.1.1/revisions/guide.md)。

## 当前契约

| 文档                                                                                           | 内容                           |
| ---------------------------------------------------------------------------------------------- | ------------------------------ |
| [架构](spec/architecture.md)                                                                   | 管线、模块责任与部署边界       |
| [前后端与执行架构审计](research/2026-10-18-前后端与执行架构审计.md)                            | 重构边界、技术选型与迁移依据   |
| [arXiv 获取](spec/arxiv-source.md) · [ID 归一化](spec/arxiv-id-canon.md)                       | 源码、版本、缓存与安全解包     |
| [解析](spec/latex-pipeline.md) · [翻译](spec/translate.md) · [校验](spec/validate.md)          | 块、占位符、重试与回写         |
| [编译与修复](spec/compile.md)                                                                  | 引擎、判定、规则与沙箱         |
| [服务端](spec/server.md)                                                                       | 任务、凭据、渠道、上传与留存   |
| [阅读器](spec/reader.md) · [对齐](spec/reader-alignment.md) · [解码器](spec/seqpos-decoder.md) | 导航、引用、源码复制与双语定位 |
| [语料](spec/corpus.md) · [评测](spec/benchmark.md)                                             | 样本、分层、指标与评测器       |
| [评测账本与资产](spec/bench-trizone.md) · [版面质检](spec/layoutqc.md)                         | 持久性、付费边界、判分与归因   |
| [术语与冻结名](spec/glossary.md)                                                               | 数据键、协议名称与同名对象     |

## 开发

[开发与验证](dev/development.md)说明环境、检查和诊断；[代码约定](dev/conventions.md)说明命名、注释和测试替换位置；[运行评测](dev/bench.md)说明计划、成本、恢复与存储。决策理由按主题维护在 [Agent Notes](../.agents/notes/README.md)，不另建 ADR 或工程日志目录。

## 实验与依据

[译文修订、构建与原生定位计划](../.agents/notes/proposed/architecture/2026-12-27-译文修订与双语阅读.md)列出实施顺序、退出条件与回滚方式。模型、结构保护、预算和修复循环的取舍见[整篇翻译与构建消融](research/2026-12-27-整篇翻译与构建消融.md)。

[Flash 翻译请求对照](research/2026-12-28-Flash翻译请求对照.md)记录新版上下文、合批与流式请求的费用、匿名复测与编译结果。

[占位符上下文、oxide 保真与原生定位实验](research/2026-12-28-占位符上下文与原生定位.md)记录 420 次本地提示对照、30 篇 HTML 回填与双语 PDF 目标核对。

[三十篇论文端到端基准](research/2026-12-28-三十篇论文端到端基准.md)记录本地全文构建、DeepSeek 配对抽样、盲评与跨引擎回放。

[PDF 选区与文档架构实验](research/2026-12-27-PDF选区与文档架构.md)记录 PDF.js 原生复制对照、引擎来源覆盖和双语句组复用的边界。

应用服务、运行粒度、数据库模型与发布一致性的重构建议见[应用服务与执行层设计提案](research/2026-10-18-应用服务与执行层设计.md)。该文描述待验证方案，不代表当前实现。

以下报告归并历史实验，测量日期、样本与限制写在各篇正文中，不代表当前版本重新跑出的结果。

| 报告                                                                               | 内容                                    |
| ---------------------------------------------------------------------------------- | --------------------------------------- |
| [获取与语料](research/2026-10-16-获取与语料实验.md)                                | 获取渠道、抽样与许可                    |
| [解析与校验](research/2026-10-16-解析与校验实验.md)                                | identity、泄漏、展开与破坏检测          |
| [编译与修复](research/2026-10-16-编译与修复实验.md)                                | 引擎覆盖、修复规则与失败恢复            |
| [对齐与阅读器](research/2026-10-16-对齐与阅读器实验.md)                            | 锚点、文本复制、主题和引用交互          |
| [端到端评测](research/2026-10-16-端到端评测.md)                                    | 交付分母、去重、失败归因与版面回放      |
| [评测方法](research/2026-10-16-评测方法.md)                                        | 抽样、质量评审与 token 成本的解释边界   |
| [DeepSeek-V4.1-Flash 推理档](research/2026-10-17-DeepSeek-V4.1-Flash推理档实测.md) | 单篇论文三档 effort 的真实 token 与费用 |
| [存储经验](research/2026-10-16-评测存储经验.md)                                    | 付费字节、恢复、硬链接与备份            |
| [产品路线依据](research/2026-10-16-产品路线依据.md)                                | 已采用的机制与尚未实施的方向            |

原始证据包保留[三臂对照](research/evidence/translation-baseline/README.md)、[token 实测](research/evidence/token-economy/README.md)、[早期评测报告](research/evidence/metrics-history/README.md)和[引用调研数据](research/evidence/citation-ux/README.md)。报告需要的结构化数据、图表、脚本和 LaTeX 源码随包维护。
