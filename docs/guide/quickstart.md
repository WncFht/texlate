# 快速上手

顺序是：先装依赖和 TeX 引擎，跑一次不耗配额的 mock 干跑确认链路正常，再配好模型服务做真翻译。全程约十分钟，翻译本身的耗时取决于论文长度与模型端点。

## 前置条件

- Python 3.12 或更高版本。
- [uv][^uv]：包管理器（pipx/pip 亦可，命令同理替换）。
- 一个 TeX 引擎：`hjfy-pdflatex`（推荐，单文件免配置）或系统 TeX Live 的 `xelatex`，二选一，装法见下。
- 真翻译需要任一 OpenAI 兼容端点的 API key（自建网关或 DeepSeek、OpenAI、Anthropic、Qwen 等服务商均可），没有 key 也能跑 mock 干跑。

## 安装

```bash
uv tool install texlate
```

wheel 自带前端阅读器，`texlate web` 开箱即用。开发形态（改代码）走源码：`git clone https://github.com/WncFht/texlate && cd texlate && uv sync`，此后命令前加 `uv run`。

## 装 TeX 引擎

推荐用内置安装器安装钉版 `hjfy-pdflatex`：

```bash
texlate tools install-hjfy
```

它把校验过 sha256 的单文件引擎放进数据目录的 `tools/` 下，不污染系统。也可以用系统包管理器装 TeX Live（需要 `xelatex` 与中文语言包，例如 Debian/Ubuntu 的 `texlive-xetex` + `texlive-lang-chinese`）。两个引擎都在时 TeXlate 会自动按论文特性路由并在必要时回退。

## 自检环境

```bash
texlate doctor
```

输出逐项 `ok`/`warn`/`fail`/`n/a`：Python 版本、`hjfy-pdflatex`、`xelatex`、CJK 字体（ctex/fandol/系统中文字体任一可用）、pdftotext、模型端点连通性、数据目录可写、babeldoc、本地服务实况与渠道状态。出现 `fail` 时按该行提示修好再往下走；`warn`/`n/a` 不阻塞（例如没装 babeldoc 只影响 PDF 上传翻译，不影响 arXiv 主链路）。

## 第一步：mock 干跑

```bash
texlate run 1706.03762 -w texlate-demo --keep
```

这条命令做了管线里除「调模型」以外的所有事：从 arXiv 拉取论文源码、半解析分块、用占位译文代替真翻译、注入中文排版环境、真实调 TeX 引擎编译并自动修复常见错误，最后判定产物。`-w texlate-demo --keep` 保留工作目录，编译出的 PDF 落在 `texlate-demo/` 下，文件名与论文主文档同名（这里是 `main.pdf`）。stdout 打印的 JSON 是判定报告，`status` 为 `clean` 或 `partial` 即链路打通。

mock 译文的每段中文是固定占位文本，作用是使译后论文的篇幅与结构同真翻译一致——拿它确认编译链路。

## 第二步：真翻译

真翻译走任务队列，由 web 服务执行。先配好 key 再起服：

```bash
export TEXLATE_BASE_URL="https://api.example.com/v1"   # 换成你的 OpenAI 兼容端点
export TEXLATE_API_KEY="sk-..."
export TEXLATE_MODEL="模型名"
texlate web
```

浏览器打开 `http://127.0.0.1:8765`，在输入框粘 arXiv id（还是 `1706.03762`）点翻译，等进度条走完就进双语对照阅读器。配 key 的完整细节（网页 Settings 页、请求头、端点要求）见 `byok.md`；想留在命令行，可以用瘦客户端把任务提交给正在运行的服务：

```bash
texlate run 1706.03762 --server http://127.0.0.1:8765 --api-key "sk-..." --model "模型名"
```

命令结束打印任务终态并把产物下载到当前目录下的 `texlate-<id>-<任务前缀>/`。

## 前端界面（可选）

发布产物（PyPI wheel、Docker 镜像）已内置前端，本节只对源码形态有效：仓库不带前端构建产物，要界面先构建一次：

```bash
scripts/build-web.sh
```

不构建时服务照常提供 API，`run --server` 与 curl 都能用，只是浏览器里看不到页面。

## 在独立窗口阅读

用 Chrome 或 Edge 打开本机服务首页，从浏览器菜单安装 TeXlate。以后可以从应用列表打开独立窗口。支持应用快捷方式的系统还可直达「翻译任务」和「发现论文」。安装后仍需保持本机服务运行，论文和译稿由服务管理。

## 拿到的产物

LaTeX 任务的产物包括中文 PDF（`zh.pdf`）、原文 PDF（`en.pdf`，原文源码本地编译失败时缺席）、对齐数据（`dual.json`）、译后源码包（`zh-src.zip`）和编译日志；实际可下载项以任务页为准。PDF 上传任务的原文为上传文件。产物默认位于数据目录的 `tasks/<任务id>/`，清理策略见 [Web 服务](web.md#数据与故障恢复)。

## 卡住了先看这里

`doctor` 有 `fail` 项时按提示修环境；arXiv 拉取失败时检查网络，已缓存论文可使用 `--offline`。编译失败见 [故障恢复](web.md#数据与故障恢复)。本地 mock 会产出占位文本；Web 缺凭据则进入 `needs_auth`，配置见 [BYOK](byok.md)。

[^uv]: Astral. uv 安装文档。[docs.astral.sh](https://docs.astral.sh/uv/getting-started/installation/)
