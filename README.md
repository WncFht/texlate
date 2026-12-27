# TeXlate

[![CI](https://github.com/WncFht/texlate/actions/workflows/ci.yml/badge.svg)](https://github.com/WncFht/texlate/actions/workflows/ci.yml) [![PyPI](https://img.shields.io/pypi/v/texlate)](https://pypi.org/project/texlate/) [![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

输入一个 arXiv ID 或本地 LaTeX 源码，用原生中文 `pdfLaTeX` 引擎（[`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex)）重编译出排版完好的中文 PDF，并在双语阅读器中实现**零 LLM 句级联动对照**。

![TeXlate 双栏 PDF 阅读器与零 LLM 句级联动高亮](shots/reader-split.png)

已有本地论文库的用户，升级前请阅读[历史译稿迁移指南](docs/upgrade-guide/v0.1.1/revisions/guide.md)。

## 核心特性

- **原生中文 `pdfLaTeX` 编译**：保留论文原有模板、宏包和版面，不改源码也能直接排中文，大幅避开 XeLaTeX / LuaLaTeX 宏兼容性问题（仍保留 XeLaTeX 兜底）。
- **零 LLM 句级双语对位（`sentmap.json`）**：单遍 PDF 内容流扫描 + 源码级 DP 分句 + 几何吸附，生成轻量级句级坐标映射（实测 12 篇论文均值 ~37 KB/篇、冷启动总计 ~28 s）。双栏点击高亮联动、跨页不丢、支持 `v/j/k/t/c` 键盘句游标与引用跳转返回栈。
- **译稿可复用**。TeX 任务保存译块、占位符绑定和修订记录。换引擎重建可以复用译文。[实验性 HTML 导出](docs/spec/arxiv-source.md)只写回能核对的内容，未匹配处保留原文。
- **模型可选**。支持通过兼容 API 使用 DeepSeek Flash 或本地 [Hy-MT3](docs/guide/byok.md)。选择本地模型后，翻译失败不会触发云端模型重试。
- **省 Token、可断点续传**：结构化占位符保护公式、引用和宏，只翻译正文段落；按块保存进度，失败、取消或服务重启后均可继续。
- **完整阅读与协作生态**：BYOK 多渠道配置、双栏 Web 阅读器（暗色/纸色主题、滚动同步、引用卡片、源码复制）、Zotero 7 插件、本地源码上传、PDF/EPUB/DOCX 侧车翻译与译文共享包。

## 工作原理

![获取、解析、翻译、编译与零 LLM 对位管线](shots/bench-pipeline.png)

```mermaid
flowchart LR
    A["arXiv / 本地 TeX"] --> B["解析与宏保护"]
    B --> C["增量翻译 (BYOK)"]
    C --> R["冻结译稿与来源"]
    R --> D["hjfy-pdflatex 双侧编译"]
    D --> H["双语块与公式绑定 (dual.json)"]
    H --> I["Oxide 离线 HTML（部分复用）"]
    D --> E["单遍流扫描 + 零 LLM 对位 (sentmap.json)"]
    E --> F["双栏 PDF 阅读器 / Zotero"]
```

## 快速开始

需要 Python 3.12+，以及 `hjfy-pdflatex` 或带中文支持的 XeLaTeX。

### 方式一：本地安装 Web 服务（推荐）

```bash
uv tool install texlate
texlate tools install-hjfy
texlate doctor

export TEXLATE_BASE_URL="https://api.example.com/v1"
export TEXLATE_API_KEY="your-api-key"
export TEXLATE_MODEL="your-model"
texlate web
```

打开 `http://127.0.0.1:8765` 即可提交论文（也可在页面内管理多个模型渠道，或直接通过 CLI 提交：`texlate run 1706.03762 --server http://127.0.0.1:8765`）。不带 `--server` 的本地 `texlate run` 使用占位译文，用于快速验证抓取与编译链路。

### 方式二：Docker（开箱即用）

镜像内置前端、`hjfy-pdflatex`、XeLaTeX 与中文字体（BabelDOC 侧车需另装）：

```bash
docker run -p 8765:8765 -v texlate-data:/data ghcr.io/wncfht/texlate:latest
```

### 方式三：源码开发

```bash
uv sync
bash scripts/build-web.sh
uv run texlate web
```

> 本地模式仅用于本机。对外提供服务时请设置 `TEXLATE_MODE=server`，并按[部署指南](docs/guide/web.md)配置认证、来源白名单、配额与数据保留策略。

## 文档与生态

- **使用指南**：[文档入口](docs/README.md) · [快速开始](docs/guide/quickstart.md) · [渠道与密钥](docs/guide/byok.md) · [CLI 指南](docs/guide/cli.md)
- **Zotero 插件**：把中文 PDF 自动回挂到文献条目，见 [zotero/README.md](zotero/README.md)
- **评测与报告**：端到端样本评测见[评测报告](docs/research/2026-10-16-端到端评测.md)，Token 成本实测见[token 实测](docs/research/evidence/token-economy/README.md)（历史实验口径与限制见各文正文）；句级对位回归可使用 `scripts/bench_sentmap.py` 复现。

## 目录结构

```text
src/texlate/   # 后端核心：解析、翻译调度、编译、零 LLM 对位 (compile/align/)、Web API
web/           # SolidJS 双栏双语阅读器与管理界面
zotero/        # Zotero 7 插件
scripts/       # 构建、契约导出与 bench_sentmap.py 基准脚本
docs/          # 使用指南、规范契约与调研报告（docs/local/ 忽略不入库）
```

参与贡献与检查命令见 [CONTRIBUTING.md](CONTRIBUTING.md)，架构决策记录见 [Agent Notes](.agents/notes/README.md)。

## 许可与致谢

主项目采用 Apache-2.0 许可，第三方宏包与素材保留原许可，见 [LICENSE](LICENSE)、[NOTICE](NOTICE) 与[维护材料来源](.agents/来源与取舍.md)。

产品设计受「幻觉翻译」启发，中文编译后端基于 [`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex)，部分实现模式参考 ieeA。
