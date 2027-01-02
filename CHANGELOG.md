# Changelog

格式遵 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵 [SemVer](https://semver.org/lang/zh-CN/)。发版时从 `git log` 提炼面向用户的本版段落，`release.yml` 会自动截取对应 `## [X.Y.Z]` 作为 GitHub Release Notes。

## [0.2.0] - 2027-01-02

### 新增

- **多渠道模型管理**：用 `channels.json` 统一管理多个模型渠道、优先级、并发上限、故障回退与模型名重定向；支持配置推理强度（`reasoning_effort`）及回环无密钥本地服务（如 Ollama、vLLM）。新增 `texlate channels` 命令组（`list`、`test`、`add`、`route`、`set-effort`）和网页端渠道管理界面，测试结果与近期翻译统计直接显示在设置页。
- **单机安装与首次引导**：新增 `compose.yml`（默认本地模式，仅绑定 `127.0.0.1:8765`）；Web 首页增加环境检查与配置引导栏，可检测编译引擎、基础 TeX 宏包和模型凭据，支持一键安装 `hjfy-pdflatex`、选择预设服务商并验证后保存；新增 `texlate doctor --fix`（初始化数据目录并按需安装/升级 `hjfy-pdflatex`，按系统输出依赖安装命令）。
- **本地模型与 Hy-MT3 协议适配**：任何提供 OpenAI 兼容接口的本地推理服务（如 Ollama、vLLM、llama.cpp、LM Studio）均可直接添加为渠道使用；模型名匹配 Hy-MT3 时自动切换为单段纯文本协议并保护 LaTeX 标记（模型权重与推理服务需自行安装）。为单个翻译任务指定渠道与模型时，选中 Flash 或本地模型会固定路线，不再自动切换到云端辅助模型。
- **离线修订与复用**：翻译完成后冻结已验证的译文记录（`revision.json`），支持单段重译以及切换编译引擎重新排版时直接复用已有译文，避免重复调用模型。
- **阅读器交互**：
    - 双语对照支持句级联动高亮（直接基于编译产物中的原生位置标记）与平滑双栏滚动同步。
    - 新增点击图表放大查看（灯箱）、触控板/触摸双指缩放、中英双语全文检索、侧边栏独立滚动与拖拽调宽。
    - 新增引文与图表交叉引用卡片（按需提取出现位置并高亮上下文）、arXiv 编号自动识别（支持站内跳转与返回）、公式点击复制 LaTeX 源码及更干净的多语言文本复制。
- **外观与主题**：新增 8 套界面配色（素墨研靛、经典暖纸、GitHub Primer、Radix Grass、Flexoki、Catppuccin、Rosé Pine、One Dark Pro）和 12 套纸张阅读主题（支持「跟随界面」与实时预览），界面色与纸色独立设置。
- **论文库与发现页**：论文库改为单行列表，同一篇论文的不同 arXiv 版本（`v*`）与不同模型译本折叠到同一行内切换；搜索不到 arXiv 编号时提供直接跳转翻译的入口。首页支持一键继续阅读并选择翻译模型。发现页（alphaXiv）支持多列展示并过滤非 arXiv 条目。
- **进度与用量**：任务进度页显示术语提取与修复阶段耗时、正文预计剩余时间（ETA），以及输入/输出 token 明细与前缀缓存命中率。
- **服务与实验功能**：`texlate web` 新增 `--trust-tailnet`（Tailscale 内网访问）及交互终端下自动打开浏览器（可用 `--no-open` 关闭）；新增实验性 `texlate oxide` 命令（Linux x86_64），可从 TeX 源码和 `dual.json` 离线导出双语 HTML。

### 变更

- **默认编译引擎切换为 `hjfy-pdflatex`**：保留 XeLaTeX 自动兜底，并补充 macOS 预编译引擎支持。Docker 镜像改为内置 `hjfy-pdflatex`、常用 TeX Live 宏包、XeLaTeX 与中文字体，镜像默认仍为面向多用户部署的 `TEXLATE_MODE=server`。
- **翻译与排版质量**：译文拼接后自动扫除并补译残留英文片段；长段落输出截断时先二分重试，上游批量请求临时报错时自动降级为单段请求；放宽浮动体（图、表）及环绕图位置参数，减少中文撑高后图表顺延堆积；改善中文标点与公式、引用、网址相邻时的断行，以及 XeLaTeX 缺失中文字形时的回退。
- **Web 界面与性能**：重排首页、任务进度、论文库和阅读器四个核心页面；阅读器改用原生 PDF.js 渲染并重构滚动与加载链路，加快首屏打开并减少内存占用；移除繁琐的右键菜单，改为直接点击与划词交互；`texlate export`（EPUB/DOCX 双语插译）统一复用 `channels.json`。
- **Zotero 7 插件**：设置面板新增「测试翻译渠道」按钮并切换至新渠道接口；改进多窗口生命周期、任务取消、远程启动保护、快速失败提示、本地化任务标题与任务面板原地更新。

### 修复

- 修复最新 PyPI 依赖 `typer>=0.30` 下新安装的 `texlate` 命令启动即崩溃的问题。
- 修复阅读器快速上下滚动时页面白屏、部分下拉框未套用当前界面主题、双栏跳转后滚动偏移与侧边栏联动滚动的问题。
- 修复术语提取超时卡死、进度页块网格图例重叠、发现页卡片缺失与排版异常，以及 Windows 环境下打包密封时的文件句柄占用问题。
- 修复渠道测试结果被旧探针覆盖、推理模型探活预算过短导致的误报，以及中断产物误写入阅读目录的问题。

### 移除与升级提示

- **移除旧版编译引擎安装入口**：移除 `texlate tools install-tectonic`，请改用 `texlate tools install-hjfy`（或 `texlate doctor --fix`）。
- **移除旧版模型配置与兼容接口**：移除 `settings.json` 中的 `api_key`、`base_url`、`model`、`dialect` 字段、`connections.json`、`GET /api/providers` 与 `POST /api/settings/test`，旧版单套配置不再自动迁移；升级后请在网页端设置页或通过 `texlate channels add` 重新添加渠道（也可继续使用环境变量）。
- **移除旧轮询与未使用接口**：移除兼容旧轮询协议的 `/api/arxivStatus`、`/api/arxivFiles` 与未使用的 `GET /api/discover/og/{arxiv_id}`。
- **历史论文库升级**：新服务启动时会将数据库升级至版本 6。旧稿缺少修订记录时仍可阅读已有 PDF，如需单段重译或原入口重建，请先停止服务并备份整个数据目录，再按 [v0.1.1 迁移指南](docs/upgrade-guide/v0.1.1/revisions/guide.md) 运行恢复脚本。
- **源码开发环境**：`uv.lock` 移除硬编码镜像源及无关大依赖（`onnxruntime`、`numpy`），仅依赖官方 PyPI；国内网络可临时设置环境变量 `UV_DEFAULT_INDEX`。
