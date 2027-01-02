# 阅读器前端契约

`web/src/reader/` 以单向无环 DAG 组织：`readerStore → overlayHost → navController → commandBus / alignController`（`ReaderShell.tsx`，分栏比例持久化键 `SPLIT_PCT_KEY = "texlate.reader.splitPct"`）。窗格实现包括 `PdfPane`、`HtmlPane`、`DomPane` 与 `GuidePane`，浮层统一经 `ReaderOverlayHost` 挂载。

## 翻译进行中视图边界

任务未达终态前，`ReaderShell.tsx` 仅渲染 `TaskProgress`（`chrome/TaskProgress.tsx`）展示阶段步进、进度、排队位次、统计计数与棋盘格状态，不订阅也不轮询 `/api/task/{id}/chunks` 正文；仅在任务进入终态后加载阅读器与 `dual.json` 正文，或在用户显式触发单块重译时按游标定点轮询单个块。

## 工具栏、文献抽屉与引用卡

`chrome/Toolbar.tsx` 的外观选择器在原生 `<Dialog>` 内渲染 `<section class="paper-dialog">` 与 `<PaperPicker />` 并实时预览 `paperName(paperTheme.get())`。

`cards/RefsPanel.tsx` 与 `cards/CiteCard.tsx` 共用服务端 `bib.json` 构建的单一索引（`cite/citations.ts::createBibIndex`，`canonRefId = canonArxivKey`）。抽屉提供 `all`/`kept` 双页签、超 5 条时启用搜索、收藏切换（`onToggleKeep`）、`.bib` 导出（`exportBibUrl`）、`canonArxivKey` 去重与逐条 `RefTaskChip`；批量翻译（`cite/citeTranslate.ts`，`REF_WARN_BIG = 15`）先走预检确认与鉴权提示，关闭流程（`confirm → authBox → close`）接入 `EscStack`。

## 选择、命令、浮栏与键盘栈

`cmd/commands.ts` 的 `Registry<CmdCtx>` 注册 6 条内建命令：`sel.copy`、`sel.copyPair`、`sel.find`、`cite.card`、`cite.jump` 与 `chunk.retx`；`state/copyLatexHost.ts` 另行注册 `sel.copyTex`。阅读器保留浏览器原生文本选区与原生右键菜单，不劫持 `contextmenu`；`FloatBar` 仅展示 `bar: true` 的命令。

`cmd/keymap.ts` 由 `ESC_ORDER = ["lightbox", "help", "refs", "card", "find", "sidebar", "sel", "sent"]` 与 `LAYER_SPEC` 单源定义各层模态性、输入内 Esc 行为、快捷键/查找屏蔽及抑制关系；已打开的原生 `<dialog open>` 拥有最高键盘所有权。

## 公式与 LaTeX 复制

`cite/copyLatex.ts` 定义三级公式提取（`mathTexSync` 依次读 `chunk.ph`、`math[alttext]`、`.katex annotation[encoding='application/x-tex']`；皆无时懒加载 `mathml-to-latex` 并标 `approx: true`）与选区映射。安全红线：公式与 LaTeX 源码展示必须走纯文本渲染（`textContent` / Solid 文本节点插值，如 `LatexCard.tsx` 的 `<pre class="latex-src">{body()}</pre>`），`copyLatex.ts` 仅产出纯字符串，绝不使用 `innerHTML` 注入以防 XSS。

选区映射方面：PDF 视图在存在 `sentmap v2` 时走 `pdfGeomapLatexForSelection` O(1) 直取（同公式无视 `sent`/`whole` 档位，句模式合并 `eo` 区间并展开占位符），否则回退 `pdfSeqsForText` token 模糊锚定后调用 `POST /api/task/{id}/latex`（`srccut`，见 [server.md](server.md)）。中文译文选区无法将 UTF-16 偏移量可靠映回英文 TeX 源码，因此在 HTML/DOM 译文侧（`zhSide`）与无 `geomap v2` 的 PDF 回退路径中一律强制降级为 `mode = "whole"`（整段返回）。`copyLatexHost.ts` 提供单例悬停公式微标、点击弹出 `LatexCard` 与 `Alt` 点击直拷；`copyText` 按 `navigator.clipboard.writeText` → 隐藏 `textarea` `execCommand` 降级。

## PDF 会话、叠加层、导航与缩放

| 模块                                        | 核心契约                                                                                                                                                                                 |
| ------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pdf/pdfSession.ts`                         | 封装 `pdfjs-dist@6.3`（禁用 `enableDetailCanvas` 防双 canvas 闪烁，按原/译分槽复用 `PDFWorker`，首屏后懒拉大纲/元数据）                                                                  |
| `pdf/pdfDestIndex.ts`                       | 3 级懒加载命名目标与页内引用站点（Tier 1 视口 `±2` 页、Tier 2 单目标按需解析、Tier 3 `ensureAllPages`/`ensureAllDestPoints`），`CONTEXT_CONCURRENCY = 6`                                 |
| `pdf/pdfAnchors.ts`                         | 串行导航队列（`createPdfNav` 拒绝将源 PDF 显式坐标数组直接传给对侧，必须经 `mapper` 转换）、⌘/Ctrl 检视（`createPdfInspect`）与落点闪烁（`createDestFlash`）                             |
| `pdf/pdfCards.ts`                           | `CiteCard` 与 `UsagesCard` 经 `overlayHost` 统一渲染，按页/栏/坐标去重（`dedupeDestSites`），无文献源（`bibSource === "none"`）时不弹空卡，随 `bibIndex` 到达原地刷新 `aria-label`       |
| `pdf/pdfSentOverlay.ts`                     | 位于 `<canvas>` 之上、`.textLayer` 之下的纯几何百分比层，兼容 `v: 1` `beads` 与 `v: 2` `sents`/`maths`（五槽：`hot`/`peer`/`active`/`flash`/`math`）                                     |
| `pdf/pdfArxivOverlay.ts`                    | 只读扫描 `.textLayer` 渲染 `.arxiv-overlay` 链接，与原生 PDF arXiv 链接双向去重（`OVERLAP_RATIO = 0.35`，`data-arxiv-native="1"`），跳过旋转页                                           |
| `pdf/pdfPinchHost.ts`、`logic/pinchZoom.ts` | `ZOOM_STEPS = [50, 75, 100, 125, 150, 200, 250, 300]`；`wheel`/`gesture*`/`touch*` 三路互斥（80 ms 尾抑制，忽略纯 `metaKey` 滚轮）；捏合采用 CSS `transform` 预览 + 结束时原子重排两阶段 |

`state/navController.ts` 持有单一配对 `NavStack`、1 s 防抖位置保存（含 `pagehide` `keepalive` 刷盘）、漂移跳回（`JUMPBACK_PX = 500`）以及单栏模式切回时的跨侧 `mapper` 回退。

## 外观与 PDF 渲染主题

`web/src/theme/catalog.ts` 定义 8 套 `UI_PALETTES`（`studio`、`classic`、`primer`、`radix`、`flexoki`、`cat`、`rose`、`onedark`）与 14 项 `PAPER_THEME_IDS`（`auto`、`none` + 6 浅色 `paper`/`sepia`/`flexoki`/`dawn`/`jade`/`snow` + 5 深色混合 `dark`/`onedark`/`github`/`mocha`/`rose` + `invertImages` 反色 `black`）。

`web/src/theme/preferences.ts` 持久化 `texlate-ui-palette`、`texlate-ui-theme` 与 `texlate-paper-theme`，通过 `watchAppearance` 同步跨标签页与 bfcache `pageshow`，并从 `--bg-canvas` 与 `--fg` 读取界面配色。`palette.ts` 的 `paperRenderMode` 输出 4 模式（`none`/`css-multiply`/`css-invert`/`dark-blend`），`readerPalette` 确保辅助色对比度 ≥ 4.5:1。

`pdf/pdfTheme.ts` 与 `pdf/blender.ts` 仅在 `dark-blend` 模式下给实例 `ctx` 挂载 `DarkBlender`（不污染全局 Canvas 原型，主 canvas 不开 `willReadFrequently`），利用模块级 64×64 CPU 探测画布区分彩色图（覆盖层 0.85）、双色图（背景/前景替换）与全页浅色扫描（反色）；其余模式全部走纯 CSS 合成。
