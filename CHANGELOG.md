# Changelog

格式遵 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵 [SemVer](https://semver.org/lang/zh-CN/)。发版时从 `git log` 提炼面向用户的本版段落，`release.yml` 会自动截取对应 `## [X.Y.Z]` 作为 GitHub Release Notes。

## [0.2.0] - 2027-01-02

### 安装与首次上手

- 新增 `compose.yml` 与首页内联 `ReadinessBar` 引导：检查编译器、基础 TeX 宏包与模型凭据，支持一键安装 `hjfy-pdflatex`、配置预设渠道（含回环无 Key 本地模型如 Ollama/vLLM）并先探后存；`texlate web` 在交互终端自动打开浏览器并打印环境摘要。
- 新增 `texlate doctor --fix`（幂等修复数据目录与托管 `hjfy-pdflatex`，按操作系统给出安装命令）、`texlate channels add`；`texlate export` 统一复用 `channels.json`。
- 重写 `README.md`、`README_EN.md` 与 `docs/guide/quickstart.md`。
- 修复最新 PyPI `typer>=0.30` 移除 `TyperPath` 与 `click_type=` 导致新装 CLI 启动崩溃的问题，统一改为兼容 `parser=`。

### 翻译、编译与架构

- 支持离线译稿修订与原子发布（`revision.json`）：换引擎重建可复用已验证译文；支持本地 Hy-MT3 协议与 Flash 渠道固定路由，本地模式绝不回退云端模型。
- 全量完成 Phase 4 架构重构并瘦身仓库：退役 `pymupdf` 与旧三区评测内核（`bench/` 精简为无核脚本套件）、解散 `tools/`、移除未调用的 `GET /api/discover/og/{arxiv_id}` 路由。
- 新增实验性 `texlate oxide` 命令（Linux x86_64），可从 TeX 工程与已交付 `dual.json` 离线导出双语 HTML。

### Web 阅读器与发现页

- 全新语义 Design Token 与 8 套明暗主题（新增 One Dark Pro），刷新四大核心页并懒加载 Discover / Settings 样式；全局 `<select>` 默认启用 `base-select` 定制弹层皮肤，修复部分下拉框退回原生样式的问题。
- 统一引用卡片与 `bib` 解析（`UsagesCard` 按需提取与高亮、`CiteCard` / `RefsPanel` 协同交互），新增双指缩放、图表点击放大灯箱、arXiv ID 自动识别与返回栈、单行论文库与 `v*` 多版本切换。
- 优化快速滚动白屏与首屏加载性能，引入 `geomap v2` 句级对位与更干净的 LaTeX / 多语言文本复制；加固 alphaXiv Discover 分页与错误兜底。

### 破坏性变更与升级提示

- **Docker 镜像默认模式改为安全的 `TEXLATE_MODE=server`**（避免误暴露无鉴权端口）；单机开箱请使用 `compose.yml` 或显式传入 `-p 127.0.0.1:8765:8765 -e TEXLATE_MODE=local -e TEXLATE_TRUST_PRIVATE_PEER=1`。
- 移除 `pymupdf` 可选依赖与 `/api/health` 中对应的死字段，移除 `GET /api/discover/og/{arxiv_id}`；升级历史论文库前请先阅读 [v0.1.1 迁移指南](docs/upgrade-guide/v0.1.1/revisions/guide.md)。
- `uv.lock` 清除硬编码镜像源、`onnxruntime` 与 `numpy`，仅依赖官方 PyPI（国内网络可用临时环境变量 `UV_DEFAULT_INDEX`）。
