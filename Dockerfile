# syntax=docker/dockerfile:1
# TeXlate 单镜像双模（默认 local 单机模式，可通过 TEXLATE_MODE=server 切团队模式）：
#   阶段 1 node 构建 SPA → 阶段 2 python:3.12-slim + 常用学术 TeX Live +
#   uv sync + hjfy-pdflatex（以 toolchain.py 的 HJFY_PDFLATEX_SPEC 为唯一事实源）。
#
#   构建:  docker build -t texlate .   （需要 BuildKit；代理宿主可传 --network=host）
#   单机:  docker run -p 127.0.0.1:8765:8765 -v texlate-data:/data ghcr.io/wncfht/texlate:latest
#   团队:  docker run -p 8765:8765 -e TEXLATE_MODE=server -v texlate-data:/data ghcr.io/wncfht/texlate:latest
#   子命令: docker run --rm texlate fetch 1706.03762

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

# 最小完备学术 TeX Live（hjfy-pdflatex 依赖宏包与 xelatex 兜底，含高频公式/绘图宏包）
# + ghostscript（EPS 预转）+ fonts-noto-cjk / fontconfig + poppler-utils（pdftotext 核验）。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        texlive-latex-base texlive-latex-recommended texlive-fonts-recommended \
        texlive-science texlive-pictures \
        texlive-xetex texlive-lang-chinese \
        ghostscript fonts-noto-cjk fontconfig poppler-utils \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11.29 /uv /uvx /usr/local/bin/

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

# web/dist → server/static 约定（wheel artifacts 同款落位）
COPY --from=web /web/dist ./src/texlate/server/static

RUN uv sync --frozen --no-dev \
    && case "$(uname -m)" in \
        x86_64|aarch64) \
            TEXLATE_NO_DOWNLOAD=0 /app/.venv/bin/texlate tools install-hjfy --dest /usr/local/bin \
            && /usr/local/bin/hjfy-pdflatex --version | head -1 ;; \
        *) echo "skip hjfy-pdflatex on unsupported arch: $(uname -m) (fallback to xelatex)" >&2 ;; \
    esac

# BabelDOC sidecar 未随镜像分发（AGPL 进程边界 + 2GB 体积）——
# 如需 PDF 上传通路，另行 `uv tool install babeldoc` 或挂载宿主二进制。

RUN useradd --create-home --uid 10001 texlate \
    && mkdir -p /data \
    && chown -R texlate:texlate /data /app
USER texlate

# 默认 local 模式开箱即用；TEXLATE_TRUST_PRIVATE_PEER=1 仅放行容器桥接 NAT 私有对端，
# 仍严格校验 Host 为回环与 Origin/Sec-Fetch-Site 同源。团队部署请设 TEXLATE_MODE=server。
ENV PATH="/app/.venv/bin:${PATH}" \
    TEXLATE_DATA_DIR=/data \
    TEXLATE_MODE=local \
    TEXLATE_TRUST_PRIVATE_PEER=1

VOLUME /data
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:8765/api/health', timeout=3).read()"]

ENTRYPOINT ["texlate"]
CMD ["web", "--host", "0.0.0.0", "--port", "8765"]
