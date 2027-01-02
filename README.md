# TeXlate

[English](README_EN.md)

[![CI](https://github.com/WncFht/texlate/actions/workflows/ci.yml/badge.svg)](https://github.com/WncFht/texlate/actions/workflows/ci.yml) [![PyPI](https://img.shields.io/pypi/v/texlate)](https://pypi.org/project/texlate/) [![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

输入 arXiv 编号或本地 LaTeX 源码，重编译排版完好的中文 PDF，并在双栏或单栏阅读器中对照阅读。

![TeXlate 双栏 PDF 阅读器（浅色）](shots/reader-split.webp)

## 核心特性

- **原生中文 `pdfLaTeX` 重编译**：基于 [`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex) 保留论文原模板、宏包和公式排版，并保留 XeLaTeX 自动兜底。
- **双语对照与沉浸阅读**：支持双栏同步高亮、单栏译文阅读、引用与图表交叉跳转、点击放大图表、双指缩放、双语检索和公式 LaTeX 源码复制。
- **省 Token、可断点续传**：结构化占位符保护公式、引用和宏，按块缓存译文；失败、取消或重启后均从断点续跑。
- **多渠道模型与完整生态**：网页内管理 DeepSeek、OpenAI、Anthropic、Qwen 或本地 OpenAI 兼容服务（Ollama、vLLM、llama.cpp、LM Studio），配合 Zotero 7 插件、DOCX/EPUB 双语插译、PDF 侧车翻译与译文共享包使用。

## 界面预览

<table>
  <tr>
    <td width="50%" align="center">
      <img src="shots/home.webp" alt="TeXlate 首页：翻译入口与继续阅读" />
      <br /><sub><b>首页</b> · 翻译入口、模型选择与继续阅读</sub>
    </td>
    <td width="50%" align="center">
      <img src="shots/reader-zh.webp" alt="TeXlate 单栏沉浸译文阅读" />
      <br /><sub><b>沉浸译文</b> · 单栏专注阅读中文 PDF</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="shots/library.webp" alt="TeXlate 论文库与多译本切换" />
      <br /><sub><b>论文库</b> · 单行收拢、<code>v*</code> 版本与多译本切换</sub>
    </td>
    <td width="50%" align="center">
      <img src="shots/discover.webp" alt="TeXlate 发现页（alphaXiv）" />
      <br /><sub><b>发现页</b> · 浏览 alphaXiv 热门论文并一键翻译</sub>
    </td>
  </tr>
</table>

## 30 秒快速开始

### 方式一：Docker 单机（零环境依赖，推荐）

镜像内置前端、`hjfy-pdflatex`、常用学术 TeX Live 宏包、XeLaTeX 与中文字体（PDF 上传所需的 BabelDOC 侧车需另装）：

```bash
docker run -p 127.0.0.1:8765:8765 -e TEXLATE_MODE=local -e TEXLATE_TRUST_PRIVATE_PEER=1 -v texlate-data:/data ghcr.io/wncfht/texlate:latest
```

打开 `http://127.0.0.1:8765`，在首页选择服务商并填入 API Key，验证通过即可翻译第一篇论文。零参数启动可直接用 [compose.yml](compose.yml)；镜像本身默认安全 `server` 模式，团队多用户部署直接映射端口或按 [Web 服务与部署](docs/guide/web.md) 配置即可。

### 方式二：本机安装（macOS / Linux / WSL2）

```bash
uv tool install texlate
texlate doctor --fix               # 初始化数据目录并按需安装 hjfy-pdflatex
texlate web                        # 交互终端下自动打开浏览器
```

`uv` 会自动托管 Python 3.12。`hjfy-pdflatex` 仍依赖基础 TeX Live 宏包与中文字体，各系统一行安装命令及 Windows 分层建议见[快速上手](docs/guide/quickstart.md)。打开网页后直接填写预设与 API Key 即可开始。

> 本地模式仅绑定本机回环地址使用；对外提供服务请设置 `TEXLATE_MODE=server`，并按[部署指南](docs/guide/web.md)配置认证与配额。

## 文档与生态

- **使用指南**：[文档入口](docs/README.md) · [快速上手](docs/guide/quickstart.md) · [渠道与密钥](docs/guide/byok.md) · [Web 服务](docs/guide/web.md) · [CLI 参考](docs/guide/cli.md)
- **Zotero 插件**：自动回挂中文 PDF 到文献条目，见 [zotero/README.md](zotero/README.md)
- **评测与基准**：端到端样本评测见[评测报告](docs/research/2026-10-16-端到端评测.md)，Token 成本实测见[token 实测](docs/research/evidence/token-economy/README.md)（历史实验口径与限制见各文正文）；句级对位回归可使用 `bench/bench_sentmap.py` 复现。
- **源码开发与迁移**：见 [CONTRIBUTING.md](CONTRIBUTING.md) · [开发与验证](docs/dev/development.md)（国内网络可用临时环境变量 `UV_DEFAULT_INDEX`）· [CHANGELOG.md](CHANGELOG.md) · [v0.1.1 迁移指南](docs/upgrade-guide/v0.1.1/revisions/guide.md)

## 界面配色（8 套配色 × 明暗双模）

内置 Studio、Classic、GitHub Primer、Radix Grass、Flexoki、Catppuccin、Rosé Pine 和 One Dark Pro，界面色与阅读纸色可独立切换。

<table>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/studio-light.webp" alt="Studio 浅色" />
      <br /><sub>Studio · 浅色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/classic-light.webp" alt="Classic 浅色" />
      <br /><sub>Classic · 浅色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/primer-light.webp" alt="GitHub Primer 浅色" />
      <br /><sub>GitHub Primer · 浅色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/radix-light.webp" alt="Radix Grass 浅色" />
      <br /><sub>Radix Grass · 浅色</sub>
    </td>
  </tr>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/flexoki-light.webp" alt="Flexoki 浅色" />
      <br /><sub>Flexoki · 浅色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/cat-light.webp" alt="Catppuccin 浅色" />
      <br /><sub>Catppuccin · 浅色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/rose-light.webp" alt="Rosé Pine 浅色" />
      <br /><sub>Rosé Pine · 浅色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/onedark-light.webp" alt="One Dark Pro 浅色" />
      <br /><sub>One Dark Pro · 浅色</sub>
    </td>
  </tr>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/studio-dark.webp" alt="Studio 深色" />
      <br /><sub>Studio · 深色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/classic-dark.webp" alt="Classic 深色" />
      <br /><sub>Classic · 深色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/primer-dark.webp" alt="GitHub Primer 深色" />
      <br /><sub>GitHub Primer · 深色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/radix-dark.webp" alt="Radix Grass 深色" />
      <br /><sub>Radix Grass · 深色</sub>
    </td>
  </tr>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/flexoki-dark.webp" alt="Flexoki 深色" />
      <br /><sub>Flexoki · 深色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/cat-dark.webp" alt="Catppuccin 深色" />
      <br /><sub>Catppuccin · 深色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/rose-dark.webp" alt="Rosé Pine 深色" />
      <br /><sub>Rosé Pine · 深色</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/onedark-dark.webp" alt="One Dark Pro 深色" />
      <br /><sub>One Dark Pro · 深色</sub>
    </td>
  </tr>
</table>

## 许可与致谢

主项目采用 Apache-2.0 许可，第三方宏包保留原许可，见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。产品设计受「幻觉翻译」启发，中文编译后端基于 [`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex)，部分实现模式参考 ieeA。
