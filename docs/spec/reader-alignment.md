# 双语位置、源码锚定与对齐解码契约

范围：`src/texlate/core/sent_split.py`（中英文分句与句组规范化）、`src/texlate/latex/reconstruct/{mark,sent_mark,math_mark}.py`（TeX 注锚与校验）、`src/texlate/compile/project/layout.py`（`\pdfsavepos`/`\savepos` 导言宏）、`src/texlate/compile/align/{assemble,geomap,fallback,landmarks,references}.py`（`.pos` 旁车配对、`sentmap.json` `v=2` 装配、单调插值兜底与 PDF 引用配对）及 `src/texlate/pipeline/tex/{artifacts,pdf_refs}.py`（产物打包与 SHA-256 索引绑定）。上游句标协议见 [translate.md](translate.md)。

## 0. 总览

```text
core/sent_split.py (PROSE_KINDS, split_en_source, normalize_sent_groups)
  → latex/reconstruct/{sent_mark,math_mark}.py 注入 \TlxSB/\TlxSE{} 与 \TlxMB/\TlxME/\TlxDE/\TlxDM
  → compile/project/layout.py 注入 ANCHOR_PREAMBLE（\pdfsavepos 或 \savepos）
  → 编译写出 texlate-geomap.pos（10 字段）与主 .aux
  → pipeline/tex/pdf_refs.py 按 PDF SHA-256 绑定 .pos 与 .refs.json
  → compile/align/landmarks.py + references.py → dual.json["alignment"]
  → compile/align/assemble.py + geomap.py + fallback.py → sentmap.json (v=2) + seqpos.json
```

位置证据粒度随来源保留，绝不把页级插值冒充为逐句精确坐标。PDF 命名目的地仅在本文件内有效，双侧同名目的地可能指向不同对象，见[图号漂移实例](../research/2026-12-28-占位符上下文与原生定位.md#pdf-原生落点)。

## 1. 分句原语与句组编码（`core/sent_split.py`）

- **散文资格**：`PROSE_KINDS = frozenset({"para", "abstract", "caption", "env_text"})` 为跨翻译、重建与对齐的唯一单源集合。
- **命名空间**：句组全局 ID 按 `id = seq * TLXS_SEQ_STRIDE + group_idx` 编码（`TLXS_SEQ_STRIDE = 1000`，`1 <= group_idx <= MAX_SENT_GROUPS = 999`），超限尾折并防串块。
- **分句与保护**：`split_sentences(text, kind, lang="en"|"zh")`（英文快捷入口 `split_en_source`）跳过 `section_title`、`table_text`、`bibitem` 与 `[[BIB_` 块，通过 `build_protected_mask` 禁止在占位符和数学定界符内部切句，并识别标签/学术缩写与尾随引用。
- **规范化**：`normalize_sent_groups` 校验单调、非负、不越界的 `[en_s, en_e, zh_s, zh_e]` 四元组列表，非法输入返回 `None`。

## 2. 编译期 TeX 注锚（`latex/reconstruct/`、`compile/project/layout.py`）

- **句级注锚（`sent_mark.py`）**：`resolve_chunk_tlxs_groups` 对 `TLXS_NON_PROSE_CTX`（含 `MOVING_CTX`、`SKIP_MARK_CTX`、`table_text`）或空源串返回 `[]`；原文回退块（`zh_text is None`）走 `compute_en_atomic_groups` 产出 1-based 原子句标；译块走 `compute_tlxs_groups`，若任一侧花括号深度失衡则合并邻组，块尾仍失衡则放弃注标，并拒绝跨 `\par`/空行/展示数学/块环境与悬挂参数的危险区间。`apply_tlxs_marks` 逆序插入 `\TlxSB{id}...\TlxSE{}`。
- **公式注锚（`math_mark.py`）**：`collect_math_marks` 按源 AST 顺序为 `[[MATH_n]]`/`[[DMATH_n]]` 分配双侧共享的单调 `mid` 并展开源码为五元组 `(mid, seq, tok, display, tex)`；`inject_display_inner_mark` 在展示公式首行安全位置注入 `\TlxDM{mid}`（跳过 `subequations`）。
- **配对校验（`mark.py`）**：`seq_mark_issues` 检查 `\TlxSB`/`\TlxSE{}` 与 `\TlxMB`/`\TlxME`/`\TlxDE`/`\TlxDM` 数量与 ID 唯一性；失衡时 `resplice_files` 告警并调用 `strip_seq_marks` 剥除注锚。
- **导言宏与引擎差异（`layout.py`）**：`prepare_build` 在 `seq_marks=True` 时经 `inject_anchor_preamble` 幂等注入 `ANCHOR_PREAMBLE`（`apply_layout=True` 时经 `apply_shared_layout`，否则直调），向 `GEOMAP_POS_FILE = "texlate-geomap.pos"` 写出位置样本；`hjfy-pdflatex`（pdfTeX）绑定 `\pdfsavepos`/`\pdflastxpos`/`\pdflastypos`/`\pdfhorigin`，`xelatex`（XeTeX）回退绑定 `\savepos`/`\lastxpos`/`\lastypos`/`\horigin`，二者均缺少时退化为空操作。`\TlxSB` 在垂直模式下延迟到 `para/begin` 钩子记录，`\TlxSE` 维护全局栈支持空参弹栈，`\TlxDM` 跳过测量态（`ifmeasuring@`），`hyperref` 书签中全部宏被禁用为 `\@gobble`。`THEOREM_ANCHOR_SHIM` 仅在 `apply_shared_layout` 的 `expect_cjk=True` 且引擎族为 `xelatex`/`xetex` 时经 `inject_shared_preamble` 注入，为共享计数器定理环境补发 twin named-dest（`hjfy-pdflatex` 路径不注入）。

## 3. `.pos` 旁车解码与 `geomap v2`（`compile/align/geomap.py`）

- **旁车格式**：每行固定 10 个空白分隔字段 `kind item_id page x_sp y_sp baselineskip_sp hsize_sp textwidth_sp leftmargin_sp hmode`，`kind` 限 `MB`/`ME`/`DM`/`SB`/`SE`，坐标单位为 TeX `sp`（左下角原点）。若文件头含 `POS_EN_ATOMIC_HEADER = "# texlate-pos mode=en-atomic"`，表示英文侧为译前原子单句标模式。
- **归一化与版式推断**：`load_pdf_page_dims` 通过 `pypdf` 读取每页 `mediabox`（缺失时回退 Letter `612×792` bp），将坐标转为顶向下 `[0, POS_SCALE]`（`POS_SCALE = 10000`），按页推断单/双栏（`_TWO_COL_HSIZE_RATIO = 0.6`）、`body_top`/`body_bot` 与栏界。
- **构框规则**：`MB`/`ME`（非展示公式）与 `SB`/`SE` 走 `_inline_rects`（同行单框，跨行/跨栏拆为尾行 + 整栏 + 首行）；展示公式走 `_display_rects`，优先参考内锚 `DM` 修正起点与单公式终点。
- **元数据旁车与原子归并**：`load_paired_pos` 持久化/读取同目录 `geomap.meta.json`（含 `maths` 五元组、`sg` 句组偏移与可选嵌套 `atoms` 覆盖）。在 `en_atomic=True` 且存在对应 `zh.pos` 的分块上，`_merge_grouped_sents` 按 `sg` 区间直接取覆盖到的英文原子句首尾采样点重算合并框，与原生跨句框等价；缺 `zh.pos` 的分块禁止用原子序号误索引分组 `sg`。
- **`sentmap.json` `v=2` 载荷**：`GEOMAP_VERSION = 2`，顶层含 `v`、`pdf_sha`（`en`/`zh`）、`dual_sha`、`sents`（每项 `s`、`e`、`z` 与可选 `eo`/`zo`）和 `maths`（每项 `id`、`s`、`tok`、`d`、`t`、`e`、`z`）。仅当 `pos_covers_chunks`（双侧共享句框覆盖 `>=50%` 已译 `PROSE_KINDS` 块）或 `paired.has_samples` 为真时产出 `sentmap.json`。

## 4. 缓存装配与单调插值兜底（`assemble.py`、`fallback.py`）

- **缓存入口与指纹（`assemble.py`）**：`align_for_build` 计算并原子写出 `seqpos.json` 与 `sentmap.json`。指纹包含 `v = SEQPOS_CACHE_VERSION`（当前 `10`）、`en_sha256`、`zh_sha256`、`dual_sha256`。**任何改变解码或 `sentmap` 语义的修改必须递增 `SEQPOS_CACHE_VERSION`**。缓存含 `sentmap_sha256` 时，标准读路径通过 `read_sentmap_state` 校验磁盘文件摘要与 `v == 2`；热路径 `read_align_cache_fast` 仅校验指纹与文件存在性；无 `.pos` 样本的降级构建在 `seqpos.json` 写入 `sentmap_absent: true` 并由 `sentmap_absent_in_fresh_cache` 识别。缺 PDF、无块数据或计算异常时返回 `None`，不阻断阅读器。
- **`seqpos.json` 形态与实测优先**：键为 `str(seq)`，值为 `{"o"?: Pos, "t"?: Pos}`，`Pos = {"page": 1-based, "fraction": 0..0.99999, "x"?: 0..1}`。`seqpos_from_pos` 先取双侧 `.pos` 每块首个句框作为实测锚点。
- **缺锚插值与地标投影（`fallback.py::interpolate_seqpos`）**：实测有效锚点原样保留，绝不覆写。存在部分实测锚点时，以累积字符权重与最长非降子序列（`_lnds_knots`）构建分段线性单调骨架填充空洞；若某侧完全无实测锚点但存在另一侧锚点与 `alignment.pairs`，则对称经 `alignment.pairs` 的 LNDS 节点投影到目标侧。

## 5. PDF 引用与 `dual.json["alignment"]`（`references.py`、`landmarks.py`、`pdf_refs.py`）

- **`.aux` 索引绑定（`references.py`、`pdf_refs.py`）**：`read_labels` 仅解析最后一趟成功编译的主 `.aux`（上限 8 MiB、20,000 条）中的 `\newlabel`（取第 4 组目的地，忽略 `@cref`）与 `\bibcite`（映射 `cite.<key>`）；遇 `\@input{` 子辅助文件、重复键或重复目的地名则放弃对应项或整表。`copy_build_pdf` 将验收后 PDF 无损 Linearize（`linearize_pdf`），同步拷贝 `.pos` 旁车并把 `{pdf_sha256, labels}` 写入 `.refs.json`；`pdf_labels` 仅在 SHA-256 严格一致时返回索引。
- **跨侧配对与防漂移（`landmarks.py::build_alignment`）**：传入 `labels` 时启用 `strict=True`，`_valid_point` 过滤旋转页、裁切页（`cropbox != mediabox`）与越界/`(0, 0)` 目标点；`pair_labels` 按唯一 `(kind, key)` 配对，允许编号和页码变化。`alignment.references` 每条含 `key`、`kind`、`original` 与 `translated`（各有 `dest`、`page`、`fraction` 及由 `_index_links` 收集的可选 `links: [{page, rect}]`，保留 PDF 原生矩形且允许重复引用）。
- **`pairs` 与 `regions`**：`pairs` 对共同锚点按原文顺序求加权最长非降子序列（`section=12`、`figtable=10`、`equation=4`、`cite=2`、`footnote=1`、`other=1`）；`regions` 仅扫 `figure.`/`subfigure.`，用 Form/Image 内容流 SHA-256（解引用间接对象，忽略 `/Length`）与图注容差（`0.065`）唯一配对，允许浮动图出序。无共同锚点或 `pypdf` 不可用时退回 `{"kind": "pages", "heights"?: ...}`。省略 `labels` 的旧调用仅按同名估算几何，不生成 `references`。

## 6. 前端消费与边界

- **双态加载与版本失效（`web/src/reader/`）**：阅读器加载 `info.seqpos` 与 `sentmap_url`（`sentmapIndex`）；`align_pending: true` 时先渲染页面，后台 `/align` 完成后 patch `seqpos` 并拉取 `sentmap.json`。`sentmapIndex` 变更时立即清空双侧陈旧叠加框与悬停状态。
- **降级与隔离**：无 `sentmap` 时退回 `posAtPoint → mapPos → jump → flashAtPos` 坐标兜底；`?seq=N` 深链经 `seqpos` 解析。滚动同步区分用户滚动与程序导航，防止双栏循环驱动；无证据的死区或未译段保持无锚，不强行吸附到邻段。
- **已知边界**：缺少 `.pos` 旁车或有效样本为空的构建没有句/公式框叠加；旋转页或含 `\@input{` 子 `.aux` 的工程不参与 `alignment.references` 跨侧引用配对；双栏中缝与复杂浮动环境仍受 TeX `\pdfsavepos` 锚点落点限制。

## 7. 回归评测

句级对位与缓存体积回归入口为 `bench/bench_sentmap.py`（只读任务库，产物写入临时目录，不修改 `~/.texlate/tasks/`）：

```bash
uv run python bench/bench_sentmap.py --limit 6
```

脚本经公开接口 `align_for_build` 汇总 `ms`、`gz_kb`、`sents`、`maths`、`emE`/`emZ`（单侧空框）、`ovE`/`ovZ`（同页 IoMin `>= 0.25` 重叠框）与 `seqpos` 计数，支持 `--json` 与 `--compare` 对比回归。历史实验归档见 [对齐与阅读器实验](../research/2026-10-16-对齐与阅读器实验.md)。
