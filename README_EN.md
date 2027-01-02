# TeXlate

[中文](README.md)

[![CI](https://github.com/WncFht/texlate/actions/workflows/ci.yml/badge.svg)](https://github.com/WncFht/texlate/actions/workflows/ci.yml) [![PyPI](https://img.shields.io/pypi/v/texlate)](https://pypi.org/project/texlate/) [![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

Translate arXiv LaTeX papers into well-typeset Chinese PDFs and read them in a side-by-side or single-column web reader.

![TeXlate bilingual side-by-side PDF reader (light)](shots/reader-split.webp)

## Key Features

- **Native Chinese `pdfLaTeX` compilation**: Powered by [`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex) to preserve original templates, packages, and math typesetting, with automatic XeLaTeX fallback.
- **Bilingual and immersive reading**: Synchronized split-view highlighting, single-column Chinese reading, citation and figure cross-reference cards, figure lightbox, pinch-to-zoom, bilingual search, and LaTeX source copying.
- **Token-efficient and resumable**: Structured placeholders protect formulas, citations, and macros; chunk-level caching resumes cleanly after interruptions or cancellations.
- **Multi-channel BYOK and ecosystem**: Manage DeepSeek, OpenAI, Anthropic, Qwen, or local OpenAI-compatible servers (Ollama, vLLM, llama.cpp, LM Studio) in the Web UI, alongside the Zotero 7 plugin, DOCX/EPUB bilingual export, PDF sidecar translation, and shareable translation packs.

## Screenshots

<table>
  <tr>
    <td width="50%" align="center">
      <img src="shots/home.webp" alt="TeXlate home: translate input and continue reading" />
      <br /><sub><b>Home</b> · Translate box, model selector & resume reading</sub>
    </td>
    <td width="50%" align="center">
      <img src="shots/reader-zh.webp" alt="TeXlate immersive single-column Chinese reader" />
      <br /><sub><b>Translated View</b> · Distraction-free single-column reading</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="shots/library.webp" alt="TeXlate library with version and edition switcher" />
      <br /><sub><b>Library</b> · Single-row papers with <code>v*</code> & edition picker</sub>
    </td>
    <td width="50%" align="center">
      <img src="shots/discover.webp" alt="TeXlate Discover page powered by alphaXiv" />
      <br /><sub><b>Discover</b> · Browse alphaXiv papers & translate in one click</sub>
    </td>
  </tr>
</table>

## 30-Second Quickstart

### Option 1: Docker (zero local setup, recommended)

The image bundles the Web UI, `hjfy-pdflatex`, common academic TeX Live packages, XeLaTeX, and CJK fonts (BabelDOC for PDF upload is installed separately):

```bash
docker run -p 127.0.0.1:8765:8765 -e TEXLATE_MODE=local -e TEXLATE_TRUST_PRIVATE_PEER=1 -v texlate-data:/data ghcr.io/wncfht/texlate:latest
```

Open `http://127.0.0.1:8765`, pick a provider preset, paste your API key, verify, and translate your first paper. For zero-flag local startup use [compose.yml](compose.yml). The container image itself defaults to `TEXLATE_MODE=server` for safe shared deployments.

### Option 2: Local install (macOS / Linux / WSL2)

```bash
uv tool install texlate
texlate doctor --fix               # Initialize data dir and install hjfy-pdflatex
texlate web                        # Opens the browser automatically in interactive terminals
```

`uv` manages Python 3.12 automatically. `hjfy-pdflatex` still requires base TeX Live packages and CJK fonts; see the [quickstart guide (Chinese)](docs/guide/quickstart.md) for OS-specific commands and Windows (Docker / WSL2) guidance.

> Local mode is designed for loopback access only. Use `TEXLATE_MODE=server` for shared or public deployments.

## Documentation & Links

Detailed documentation is maintained in Chinese as the single source of truth:

- **Guides**: [Docs index](docs/README.md) · [Quickstart](docs/guide/quickstart.md) · [BYOK & channels](docs/guide/byok.md) · [Web & deployment](docs/guide/web.md) · [CLI reference](docs/guide/cli.md)
- **Zotero plugin**: [zotero/README.md](zotero/README.md)
- **Development**: [CONTRIBUTING.md](CONTRIBUTING.md) · [Development guide](docs/dev/development.md) · [CHANGELOG.md](CHANGELOG.md)
- **Migration**: [v0.1.1 revision migration guide](docs/upgrade-guide/v0.1.1/revisions/guide.md)

## Themes (8 Palettes × Light & Dark)

Includes Studio, Classic, GitHub Primer, Radix Grass, Flexoki, Catppuccin, Rosé Pine, and One Dark Pro, with independent interface and paper theme controls.

<table>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/studio-light.webp" alt="Studio Light" />
      <br /><sub>Studio · Light</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/classic-light.webp" alt="Classic Light" />
      <br /><sub>Classic · Light</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/primer-light.webp" alt="GitHub Primer Light" />
      <br /><sub>GitHub Primer · Light</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/radix-light.webp" alt="Radix Grass Light" />
      <br /><sub>Radix Grass · Light</sub>
    </td>
  </tr>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/flexoki-light.webp" alt="Flexoki Light" />
      <br /><sub>Flexoki · Light</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/cat-light.webp" alt="Catppuccin Light" />
      <br /><sub>Catppuccin · Light</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/rose-light.webp" alt="Rosé Pine Light" />
      <br /><sub>Rosé Pine · Light</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/onedark-light.webp" alt="One Dark Pro Light" />
      <br /><sub>One Dark Pro · Light</sub>
    </td>
  </tr>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/studio-dark.webp" alt="Studio Dark" />
      <br /><sub>Studio · Dark</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/classic-dark.webp" alt="Classic Dark" />
      <br /><sub>Classic · Dark</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/primer-dark.webp" alt="GitHub Primer Dark" />
      <br /><sub>GitHub Primer · Dark</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/radix-dark.webp" alt="Radix Grass Dark" />
      <br /><sub>Radix Grass · Dark</sub>
    </td>
  </tr>
  <tr>
    <td width="25%" align="center">
      <img src="shots/themes/flexoki-dark.webp" alt="Flexoki Dark" />
      <br /><sub>Flexoki · Dark</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/cat-dark.webp" alt="Catppuccin Dark" />
      <br /><sub>Catppuccin · Dark</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/rose-dark.webp" alt="Rosé Pine Dark" />
      <br /><sub>Rosé Pine · Dark</sub>
    </td>
    <td width="25%" align="center">
      <img src="shots/themes/onedark-dark.webp" alt="One Dark Pro Dark" />
      <br /><sub>One Dark Pro · Dark</sub>
    </td>
  </tr>
</table>

## License & Credits

Licensed under Apache-2.0; third-party packages keep their original licenses. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Inspired by hjfy.top, powered by [`hjfy-pdflatex`](https://github.com/nwind/hjfy-pdflatex).
