# TeXlate

[中文](README.md)

[![CI](https://github.com/WncFht/texlate/actions/workflows/ci.yml/badge.svg)](https://github.com/WncFht/texlate/actions/workflows/ci.yml) [![PyPI](https://img.shields.io/pypi/v/texlate)](https://pypi.org/project/texlate/) [![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

Translate arXiv LaTeX papers into well-typeset Chinese PDFs and read them side by side in a bilingual web reader.

![TeXlate bilingual side-by-side PDF reader](shots/reader-split.png)

## Key Features

- **Native Chinese `pdfLaTeX` compilation**: Powered by [`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex) to preserve original templates, packages, and math typesetting, with automatic XeLaTeX fallback.
- **Bilingual side-by-side reading**: Paragraph-level navigation works out of the box. Install the optional `texlate[align]` extra (PyMuPDF, AGPL-3.0) to unlock sentence-level synchronized highlighting, citation jumps, and LaTeX source copying.
- **Token-efficient and resumable**: Structured placeholders protect formulas, citations, and macros; chunk-level caching resumes cleanly after interruptions or cancellations.
- **Bring your own model (BYOK)**: Configure DeepSeek, OpenAI, Anthropic, Qwen, or local OpenAI-compatible servers in the Web UI, alongside the Zotero 7 plugin, DOCX/EPUB bilingual export, PDF sidecar translation, and shareable translation packs.

## 30-Second Quickstart

### Option 1: Docker (zero local setup, recommended)

The image bundles the Web UI, `hjfy-pdflatex`, common academic TeX Live packages, XeLaTeX, and CJK fonts (BabelDOC for PDF upload is installed separately):

```bash
docker run -p 127.0.0.1:8765:8765 -e TEXLATE_MODE=local -e TEXLATE_TRUST_PRIVATE_PEER=1 -v texlate-data:/data ghcr.io/wncfht/texlate:latest
```

Open `http://127.0.0.1:8765`, pick a provider preset, paste your API key, verify, and translate your first paper. For zero-flag local startup use [compose.yml](compose.yml). The container image itself defaults to `TEXLATE_MODE=server` for safe shared deployments.

### Option 2: Local install (macOS / Linux / WSL2)

```bash
uv tool install texlate            # For sentence highlighting: uv tool install 'texlate[align]'
texlate doctor --fix               # Initialize data dir and install hjfy-pdflatex
texlate web                        # Opens the browser automatically in interactive terminals
```

`uv` manages Python 3.12 automatically. `hjfy-pdflatex` still requires base TeX Live packages and CJK fonts; see the [quickstart guide (Chinese)](docs/guide/quickstart.md) for OS-specific commands and Windows (Docker / WSL2) guidance.

> Local mode is designed for loopback access only. Use `TEXLATE_MODE=server` for shared or public deployments.

## Documentation & Links

Detailed documentation is maintained in Chinese as the single source of truth:

- **Guides**: [Docs index](docs/README.md) · [Quickstart](docs/guide/quickstart.md) · [BYOK & channels](docs/guide/byok.md) · [Web & deployment](docs/guide/web.md) · [CLI reference](docs/guide/cli.md)
- **Zotero plugin**: [zotero/README.md](zotero/README.md)
- **Development**: [CONTRIBUTING.md](CONTRIBUTING.md) · [Development guide](docs/dev/development.md)
- **Migration**: [v0.1.1 revision migration guide](docs/upgrade-guide/v0.1.1/revisions/guide.md)

## License & Credits

Licensed under Apache-2.0; third-party packages and optional extras keep their original licenses (`[align]` pulls in PyMuPDF under AGPL-3.0). See [LICENSE](LICENSE) and [NOTICE](NOTICE). Inspired by hjfy.top, powered by [`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex).
