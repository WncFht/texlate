# seqpos 解码层契约（`src/texlate/compile/align/`）

定位：[reader-alignment.md](reader-alignment.md) 描述生产侧的编译期 BDC/EMC 锚点注入；本文描述消费侧——`src/texlate/compile/align/` 将带标记 PDF 与 `dual.json` 解码为「`seq` ↔ 双侧 PDF 位置」映射的完整算法链，供阅读器点击定位、滚动同步与 PDF 侧 LaTeX 复制共同消费。

模块分工：`stream.py`（pymupdf 文本层与 pypdf 内容流标记双提取）、`docorder.py`（文档序与阅读序排布）、`landmarks.py`（页眉重放过滤与地标提取）、`match.py`（倒排索引与有界模糊匹配）、`assemble.py`（总装配 `compute_seqpos` 与构建级缓存入口 `align_for_build`）。

## 1. 产出与缓存

```python
align_for_build(en_pdf, zh_pdf, dual_path, cache_path, ...) -> BuildAlignResult | None
# BuildAlignResult.seqpos
# {"seq_str": {"o"?: Pos, "t"?: Pos}}   Pos = {page, fraction, x?, x1?}
```

- `o` 为 `en.pdf` 侧位置，`t` 为 `zh.pdf` 侧位置；单侧命中同样保留，避免在无标记任务上丢失大量可用锚点。
- `fraction` 为行顶页高分位，`x` 为行左缘页宽分位，`x1` 为行右缘分位（由 `_row_extent` 补齐，供前端栏判定消费）。
- 缓存文件 `seqpos.json` 的指纹包含 `SEQPOS_CACHE_VERSION` 和 `dual.json`、`en.pdf`、`zh.pdf` 的 SHA-256。指纹也包含 PyMuPDF 是否可用。指纹变化，或已记录摘要的 `sentmap.json` 缺失、损坏时，`align_for_build` 会重新计算。**算法语义变更时必须递增 `SEQPOS_CACHE_VERSION`**。可使用 `tools/seqpos_warm.py` 幂等预热。
- 缺少 PDF、无块数据或计算异常时返回 `None`，调用方优雅降级，不阻断阅读器打开。

## 2. 装配流水线（`assemble.py::compute_seqpos`）

```text
stream.py 双提取 (en, zh) → 剥除零字形空壳标记 → docorder.py 排针序
  → 中文乱码降级判定 (zh_dead) → 双侧 _mark_trusted 标记可信校验 → dead_seqs 候选集
  → zh 无标段匹配 → en 无标段匹配（按 zh 锚与流长比确定先验带）
  → dead_seqs 碰撞过滤 → 双侧合成 + _row_extent 补齐 x1
```

- **剥除零字形空壳标记**：条件宏吞参或弃置盒可能产生执行了 BDC/EMC 但包裹零字形的标记；提前剥除可避免孤儿匹配把空壳段错误吸附到近似重复段。
- **中文乱码降级（`zh_dead`）**：当 PDF 文本层缺少有效 ToUnicode 导致 CJK 码点错乱时，基于文本层 CJK 密度与针面 CJK 占比判定降级，随后改由 `_interp_t` 基于对齐对插值估算译文侧位置；未译任务（`zh == en`）因针面 CJK 占比极低而不会误触发。

## 3. 双引擎流提取（`stream.py`）

单侧提取返回 `(stream, bounds, marks)` 三元组：

- **`stream` 与 `bounds`**：按阅读序拼接的全文字符串（双栏按左栏先行排列）及行界表 `[(stream_offset, page, frac, x, x1)]`。
- **文本层（PyMuPDF）**：通过 `page.get_text("dict")` 逐 span 提取字形并估算行幅面 `[x, x1]`。
- **标记层（pypdf）**：解析内容流 `BDC`/`EMC` 操作符，将 `/TLXC <</MCID 50000+seq>>`（由 `pdfliteral` 或 `xdvipdfmx` 注入）按文档序收集至 `marks[seq]`（目录与 hyperref 重放位于前，正文真实标记位于后）。

## 4. 标记可信校验链（`assemble.py::_mark_trusted`）

对双侧执行同一套三级校验：

1. **覆盖率门槛**：标内文本对目标针的匹配覆盖率达到 `_MARK_COV`（0.35）视为可信；多个可信出现取末次（避开前置目录重放，同时经 `landmarks.py` 剔除跨多页同纵坐标的运行页眉重放）。
2. **孤儿重定位（snap）**：标记不可信或包裹字形少于 `_ORPHAN_CHARS`（4）且针长达到 `_ORPHAN_MIN_ND`（8）时，在标称页 ±`_ORPHAN_PAGES`（5）页窗口内执行有界文本匹配，命中则更新至真实行界。
3. **实标位置保底**：重定位未命中但标记包裹足量字形时，保留末次锚定位置（低覆盖率常因数学公式或排版符号稀释，而非位置错误）：
   - 主通道：`chars >= _MARK_FALLBACK_CHARS`（48）且具备最低文本覆盖率 `_MARK_FB_COV`（0.10）；
   - 副通道：`chars >= _MARK_FB_CHARS_LO`（8）且 `fraction < _MARK_FB_MAXFRAC`（0.92），排除页脚页码区碎片。

## 5. 有界文本匹配（`match.py`）

- **针构建（`_needles`）**：剥离 LaTeX 命令、花括号与占位符标记并去除空白；中文针最短长度 2，英文针最短长度 4。
- **倒排与打分**：以 6-gram 倒排索引定位候选窗口，按针长分段应用最小覆盖率门槛与锚序单调性约束；verbatim 完全匹配优先评估以避开候选截断。
- **缝隙桥接**：允许跨越匹配块间的非词渲染残片（数字、引用标号、单字母数学符号），禁止跨越 ≥ 3 字母的实词插入。
- **短针纯插入通道**：长度 < 30 的短针除完全匹配外，仅接受针侧全序连续且流侧缝隙不超 `_CITE_GAP`（20）的插入形匹配，拒绝替换型近似以防误锚。

## 6. 行幅面与分栏判定（`assemble.py::_row_extent`）

1. **先按纵坐标圈定同行**：筛选 `|b.frac - frac| <= _ROW_EPS`（0.012，约半行高）的行界；
2. **再按横坐标选定分栏**：在同行候选中选取锚点 `x` 到 `[x, x1]` 距离最小者，距离超过 `_ROW_EPSX`（0.03）视为离群返回 `None`。

上述顺序不可互换：双栏同行左右两栏纵坐标一致，必须先圈定视觉行再按横坐标分栏。

## 7. 死区抑制

双侧均无标记的 `seq` 作为死区候选（例如被条件宏吞掉而未渲染的段落）。文本匹配命中后按落点过滤：落入其他可信标记半开区间 `[a, b)` 内部视为近似重复段误锚并剔除；落于无标记自渲染区域（如 `\maketitle` 延迟排版内容）则保留。半开右端确保紧邻下一段起始位置的合法文本不被误删。

## 8. 度量工具与已知边界

度量工具集中在 `tools/seqpos_*`（`seqpos_warm.py` 缓存预热、`seqpos_audit.py` 字面真值精度审计、`seqpos_clicksim.py` 点击挑选仿真、`seqpos_verify_mask.py` 歧义遮蔽检验、`seqpos_e2e_sim.py` 端到端点击正确率评估）。死区段、未译段、页脚页码碎片以及纯图/公式无锚区属于正当无锚，不计入错误分母。

已知边界：

- 标记包裹不足 8 字形且重定位失败的极短片段保持无锚（宁缺勿错）；
- 译文侧文本层完全乱码时依赖插值回退，精度受双语对位稀疏度限制；
- 紧贴双栏中缝的锚点在字宽估算噪声下存在 `_ROW_EPSX` 容差带；
- 上游段落锚点包裹字形过少的问题须在 `latex/reconstruct/mark.py` 根治，解码层仅通过保底通道兜底。
