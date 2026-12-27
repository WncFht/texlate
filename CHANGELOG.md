# Changelog

格式遵 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵 [SemVer](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added

- TeX 译稿支持离线重建和原子发布。升级历史论文库时请先[核对旧稿](docs/upgrade-guide/v0.1.1/revisions/guide.md)。
- Flash 使用精简上下文和段内公式、引文提示。新增 Hy-MT3 本地翻译协议。
- 新构建的 PDF 保留源码引用键与两侧实际落点。阅读器按修订刷新文档和选区。
- 新增实验性 `texlate oxide` 命令，可从 TeX 工程和已交付的双语块离线导出 HTML。
- arXiv LaTeX 源码经段落翻译后由 hjfy-pdflatex 编译为双语 PDF。
- 分发三通道：PyPI wheel（内置 SPA，`uv tool install texlate` 即用）、ghcr 双架构镜像、Zotero xpi（Releases + update feed 自更新）。
- CLI 命令包括 `fetch`/`parse`/`run`/`web`/`export`/`share`/`doctor`/`version`/`tools`。
- `run --server` 瘦客户端、`share pack/unpack` 内容寻址译文共享包、`export` EPUB/DOCX 双语插译。
- fixloop 编译修复引擎：262 条规则 / 121 类错误。
- Web 阅读器：双语对照句级对位、滚动同步、引用悬浮卡、暗色图元级改色。
- `TEXLATE_MODE=server` 多用户部署形态（`X-Texlate-Key` 鉴权 + 配额 + 保留期清扫）。

### Notes

- server 依赖（fastapi/uvicorn/sse-starlette/python-multipart）在 core——无 extras 面，`uvx texlate web` 裸装即用。
- BabelDOC sidecar 不随发布物分发（AGPL 进程边界），PDF 上传通路需另行 `pipx install babeldoc`。
