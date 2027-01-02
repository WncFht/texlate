# texlate web

SolidJS + Vite 阅读器前端（双语对照 PDF + chunk 列表 + 滚动锚点同步）。

## 入口

- `npm ci` 装依赖（版本以 `package-lock.json` 为准）。
- `npm run dev` —— Vite 开发服（<http://localhost:5199>），`/api` 自动代理到 `http://127.0.0.1:8765`；先起 `uv run texlate web`（或 `TEXLATE_TRANSLATOR=mock uv run texlate web` 免消耗 token）。
- `npm run build` —— 产物 `dist/`（含 `dist/pdfjs/` 静态资源与 `THIRD_PARTY_LICENSES.txt`）。
- `npm test` / `npm run typecheck` / `npm run lint` —— vitest + tsc + eslint。
- `node scripts/smoke.mjs` —— playwright-core e2e 冒烟（打真实后端 + Vite dev 端口 5199）：先 `npm ci --prefix scripts` 装 playwright-core，起后端与 `npm run dev` 后再跑；`WEB_BASE` 覆盖端口、`PW_EXE` 覆盖 chromium 路径，默认不落盘截图（加 `--shots` 写入临时目录），失败 exit 1。
- `node scripts/floor_verify.mjs` —— 验收地板（errors/overflow/tokens/ground/landmark/live 六腿 × 4 路由，PASS/WARN/FAIL 分立不求总分）：同 smoke 前置条件；`--reader [taskId]` 追加阅读器腿（容器结构、缩略图按需挂载、双栏同步滚动单调性、`?`/Esc 浮层塌层、纸面色板切换与零溢出）；`--theme` 追加真实浏览器计算的 `color-mix()` 派生令牌 RGB、表面亮度单调性与 `meta[name="theme-color"]` 校验（也可经 `npm --prefix scripts run floor:full` 组合运行）。

## 构建交付

`texlate web` 起服后 `/` 出本 SPA 的前提是产物进了 `src/texlate/server/static/`——该目录是 **gitignored 构建产物**，clone 后不存在，须先构建：

- `scripts/build-web.sh` —— 一条龙：`npm ci --prefix web` → `vite build` → 清空并拷入 `src/texlate/server/static/`；`--no-install` 跳过 `npm ci`（已装依赖时的快速重建）。
- 打包：wheel 经 pyproject `[tool.hatch.build] artifacts` 携带该目录——`uv tool install texlate` 后 `texlate web` 直接可用，无需 node。
- 开发直挂：产物不落盘也能联调——`vite build --watch` 跑着，另起 `TEXLATE_SPA_DIR=web/dist uv run texlate web` 即让后端直挂 `web/dist`（`src/texlate/server/staticfiles.py` 的 env 覆盖）。
- 产物缺席时 `/` 保持 404（API 照常）；前端是 hash 路由（`#/`、`#/reader/:id`、`#/settings`），服务端无需 SPA fallback。

## API 面

前端只打 `/api/...`（`src/api/client.ts`）：`translate` 202、`task` snapshot + SSE events、`files/{kind}` 白名单下载、`upload` multipart、`reader` 视图聚合、`settings` BYOK。契约见 `docs/` web-layer 规格与 `src/texlate/server/app.py`。
