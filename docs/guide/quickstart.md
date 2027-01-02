# 快速上手

四步完成从零安装到译出第一篇双语 PDF：选择安装方式 → 启动服务 → 网页填 Key → 试译经典论文 `1706.03762`。不依赖模型配额的本地占位干跑已移至 [CLI 参考](cli.md#run--端到端管线)。

## 第一步：选择安装方式

### 方式一：Docker 单机（零环境依赖，推荐）

```bash
docker run -p 127.0.0.1:8765:8765 -e TEXLATE_MODE=local -e TEXLATE_TRUST_PRIVATE_PEER=1 -v texlate-data:/data ghcr.io/wncfht/texlate:latest
```

镜像已内置前端阅读器、`hjfy-pdflatex`、常用学术宏包（含 `texlive-science` 与 `texlive-pictures`）、`xelatex`、中文字体、`ghostscript` 与 `poppler-utils`；镜像本身默认以 `TEXLATE_MODE=server` 运行，零参数单机启动推荐直接用仓库根目录的 [compose.yml](../../compose.yml)（详见 [Web 服务](web.md#多用户部署与内网访问)）。

### 方式二：本机安装（uv 自动托管 Python 3.12）

未安装 [uv][^uv] 时按官方指引一行安装，无需提前手动配置 Python 3.12：

```bash
uv tool install texlate
```

> 边界说明：`hjfy-pdflatex` 负责原生中文重编译，但仍依赖基础 TeX Live 宏包（如 `article.cls`、`amsmath.sty`）与中文字体；并非只装单文件即可编译任意论文。

| 平台          | 最小 TeX Live 与辅助工具命令                                                                                                                                                                              | 说明                                                                                                      |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| macOS         | `brew install --cask basictex && brew install poppler ghostscript && sudo /Library/TeX/texbin/tlmgr install ctex fandol amsmath`                                                                          | 装后运行 `texlate doctor --fix` 自动安装/升级引擎                                                         |
| Ubuntu/Debian | `sudo apt install -y texlive-latex-base texlive-latex-recommended texlive-fonts-recommended texlive-science texlive-pictures texlive-xetex texlive-lang-chinese fonts-noto-cjk ghostscript poppler-utils` | 覆盖绝大多数 arXiv 论文宏包与中文字体                                                                     |
| Windows       | 首推 Docker Desktop（上方方式一）；次推 WSL2 + Ubuntu 命令                                                                                                                                                | 原生 Windows 暂无 `hjfy-pdflatex` 预编译包，适配跟踪见 [#55](https://github.com/WncFht/texlate/issues/55) |

PDF 文件上传降级通路（可选）单独安装：`uv tool install babeldoc`。

## 第二步：自检并启动 Web 服务

```bash
texlate doctor --fix
texlate web
```

`doctor --fix` 只幂等修复 TeXlate 托管项（创建数据目录、下载/升级经 SHA-256 校验的 `hjfy-pdflatex`），不会代跑 `apt` 或 `brew`。若需手动指定安装目录或重装，用 `texlate tools install-hjfy --dest <dir> --force`。

启动 `texlate web` 后，终端会打印 3 行就绪摘要（服务地址、编译引擎/宏包态、凭据/环境变量覆盖态）；在本地交互终端下浏览器会自动打开 `http://127.0.0.1:8765`。不希望自动弹窗时传 `--no-open`。

> 源码开发用户需先执行 `uv sync` 与 `bash scripts/build-web.sh`，之后命令前加 `uv run`。

## 第三步：网页 30 秒配置 API Key

全新安装默认不预置任何模型渠道。打开首页后：

- 若检测到未安装编译引擎但 TeX 宏包齐全，首页就绪条提供「一键安装 `hjfy-pdflatex`」按钮。
- 若尚未配置凭据，首页就绪条直接展示「服务商预设 + API Key + 保存并验证」一行控件；点击后会写入标准渠道并运行一次短句探针，验证通过即自动收起就绪条。
- 也可进入 `#/settings` 页顶部管理多个渠道（支持 DeepSeek、OpenAI、Anthropic、Qwen、自定义与本地兼容端点）。

> 提示：启动前若设置了 `TEXLATE_BASE_URL` 或 `TEXLATE_MODEL` 环境变量，环境变量会覆盖网页渠道路由，首页与设置页会明确提示当前真实生效的模型。

## 第四步：试译第一篇论文

空论文库首页底部提供示例芯片 `1706.03762 · Attention Is All You Need`：点击预填编号并聚焦「翻译」按钮（不会自动提交扣费），确认后即可提交并实时查看进度。

完成后自动进入双语对照阅读器，常用产物落在数据目录 `tasks/<任务id>/`：中文 PDF（`zh.pdf`）、原文 PDF（`en.pdf`，源编译失败时缺席）、对齐数据（`dual.json`）、译后源码包（`zh-src.zip`）与编译日志（`compile.log`）。

## 常见问题

- **`doctor` 报告缺少 TeX 宏包**：复制对应系统的一行安装命令执行，或改用 Docker 镜像。
- **arXiv 拉取失败**：检查网络或代理；已缓存论文可传 `--offline`。
- **想从命令行提交任务**：运行 `texlate run 1706.03762 --server http://127.0.0.1:8765`。

[^uv]: Astral. uv 安装文档。[docs.astral.sh](https://docs.astral.sh/uv/getting-started/installation/)
