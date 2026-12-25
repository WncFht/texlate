# syntax=docker/dockerfile:1
# TeXlate 服务端形态（docs/guide/web.md）：
#   阶段 1 node 构建 SPA → 阶段 2 python:3.12-slim + 最小 TeX Live +
#   hjfy-pdflatex（官方 release + sha256 钉死，不支持架构回退 xelatex）+
#   uv sync + fonts-noto-cjk。
#
#   构建:  docker build -t texlate .   （需 buildx/BuildKit：`COPY --from=<外部镜像>`
#   是 BuildKit-only；代理宿主的 RUN 要走宿主网络：`--network=host`）
#   运行:  docker run -p 8765:8765 -v texlate-data:/data texlate
#   其他子命令: docker run --rm texlate fetch 1706.03762
#
# 镜像已预装 hjfy-pdflatex 与 xelatex，`route_project` 的
# [hjfy-pdflatex, xelatex] 双引擎序即自动生效。如需额外宏包，可在 runtime
# 阶段 `USER texlate` 之前追加 `texlive-latex-extra` 等 apt 包。

ARG NODE_VERSION=22
ARG PYTHON_VERSION=3.12

# ---------------------------------------------------------------- web SPA
FROM node:${NODE_VERSION}-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# ------------------------------------------------------------- 运行时
FROM python:${PYTHON_VERSION}-slim AS runtime

ARG HJFY_VERSION=0.1.4
ARG HJFY_SHA256_AMD64=380a6d9d807efb4b82103db8a69fae79009c95739d1cc48c28f01d82f860ad42
ARG HJFY_SHA256_ARM64=dee337b571ab21a674dab626d08f27fe37db03740db0d726dcafc90eeddc0428

# 最小 TeX Live（hjfy-pdflatex 依赖宏包与 xelatex 兜底）+ ghostscript（EPS 预转）
# + fonts-noto-cjk / fontconfig + poppler-utils（judge 的 pdftotext CJK 核验）。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl \
        texlive-latex-base texlive-latex-recommended texlive-fonts-recommended \
        texlive-xetex texlive-lang-chinese \
        ghostscript fonts-noto-cjk fontconfig poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && set -eu; \
    arch="$(uname -m)"; \
    case "$arch" in \
        x86_64) sha="$HJFY_SHA256_AMD64" ;; \
        aarch64) sha="$HJFY_SHA256_ARM64" ;; \
        *) echo "skip hjfy-pdflatex on unsupported arch: $arch (fallback to xelatex)" >&2; sha="" ;; \
    esac; \
    if [ -n "$sha" ]; then \
        curl -fsSL -o /tmp/hjfy-pdflatex.tar.gz \
            "https://github.com/nwind/hjfy-pdflatex/releases/download/v${HJFY_VERSION}/hjfy-pdflatex-v${HJFY_VERSION}-linux-${arch}.tar.gz"; \
        echo "${sha}  /tmp/hjfy-pdflatex.tar.gz" | sha256sum -c -; \
        tar -xzf /tmp/hjfy-pdflatex.tar.gz --strip-components=1 \
            -C /usr/local/bin "hjfy-pdflatex-v${HJFY_VERSION}-linux-${arch}/hjfy-pdflatex"; \
        rm -f /tmp/hjfy-pdflatex.tar.gz; \
        hjfy-pdflatex --version | head -1; \
    fi

COPY --from=ghcr.io/astral-sh/uv:0.11.29 /uv /uvx /usr/local/bin/

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

# web/dist → server/static 约定（web-package 的 wheel force-include 同款落位；
# 镜像内 editable 安装直接以 src 树为包根，static 即装即用）。
COPY --from=web /web/dist ./src/texlate/server/static

RUN uv sync --frozen --no-dev

# BabelDOC sidecar 未随镜像分发（AGPL 进程边界 + 2GB 体积）——
# 如需 PDF 上传通路，另行 `uv pip install babeldoc` 或挂宿主二进制。

RUN useradd --create-home --uid 10001 texlate \
    && mkdir -p /data \
    && chown -R texlate:texlate /data /app
USER texlate

# TEXLATE_MODE=server：跳过 local_only CSRF 中间件（正式部署应前置反代做
# CORS allowlist）；tenant 按 key 指纹分槽。Redis 队列后端（REDIS_URL）
# 规格留了位但尚未实现——当前为单进程 SQLite 队列。
ENV PATH="/app/.venv/bin:${PATH}" \
    TEXLATE_DATA_DIR=/data \
    TEXLATE_MODE=server

VOLUME /data
EXPOSE 8765

ENTRYPOINT ["texlate"]
CMD ["web", "--host", "0.0.0.0", "--port", "8765"]
