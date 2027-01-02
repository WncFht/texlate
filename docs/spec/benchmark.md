# 评测器与分层契约

评测入口为 `bench/` 下的无核脚本，读取冻结 manifest（`bench/corpus/{dev,core,holdout}.jsonl`），输出扁平 `results.jsonl`。完整用法见 [bench/README.md](../../bench/README.md) 与[运行评测](../dev/bench.md)。

## 评测脚本

| 脚本                      | 覆盖面                                                                                |
| ------------------------- | ------------------------------------------------------------------------------------- |
| `bench/hydrate_corpus.py` | 复用 `texlate.arxiv` 顺序补齐 manifest 缺失论文（限速 + 日预算）                      |
| `bench/compile_eval.py`   | `hjfy-pdflatex` / `xelatex` 编译基线、中文注入条件与同批可选 `--fixloop` 救回评测     |
| `bench/e2e_eval.py`       | 单入口调用 `texlate.pipeline.tex.run_tex_pipeline`（`mock\|sabotage\|perturb\|real`） |
| `bench/report.py`         | 扁平 `results.jsonl` 的 `summary` / `diff` / `triage` 聚合与回归对比                  |
| `bench/qual_judge.py`     | 盲测 A/B 对偶质量评审（顺序对调去位置偏置、短缺陷标签、`--worst N` 导出人工复查）     |
| `bench/bench_sentmap.py`  | 句级双语定位（`sentmap.json`）可复现性能与重叠度测量                                  |
| `bench/arms/`             | 只读双臂对比辅助脚本（`ph_survival.py`、`arm_driver.py`、`arm_usage.py`）             |

共享辅助位于 `bench/runner.py`：manifest 加载与 ID 归一、只读语料目录查找、有界线程并发、原子追加 `results.jsonl`、`--resume`，以及本地 SQLite `LLMCache`（预算上限、401 快速熔断、模型降级守卫）。`compile_eval.py` 与 `e2e_eval.py` 均以 `cell_id` 作为 `--resume` 去重键，格式分别为 `{id}|{cond}|{engine}` 与 `{id}|{translator}|{engine}`。

## 冻结清单与语料目录

- 清单文件位于 `bench/corpus/`，仅追踪轻量 JSONL：`dev.jsonl`（260 篇开发/冒烟集）、`core.jsonl`（1,000 篇核心分层集）、`holdout.jsonl`（3,020 篇留出集）。
- `bench/runner.py::load_manifest` 要求每行含非空 `id` 或 `arxiv_id`，经 `texlate.core.ids.try_canon` 归一为规范 `id`（若原串带版本且行内未显式指定 `version`，则自动回填）。其余可选元数据随清单来源保留：`layer`、`cat_group`、`era`、`stratum_cell`、`archive`、`yymm`、`cluster_id`、`channel`、`item`、`member`、`blob_sha256`、`main_tex_sha256`、`license_class`、`format`、`n_files`、`n_tex`、`bytes`、`mech_tags`、`pick_reason`、`fp_input`。
- 物化源码树驻仓外，默认只读查找顺序由 `bench/runner.py::corpus_root` 决定：显式参数 → `$TEXLATE_BENCH_ROOT` → `~/.local/share/texlate-bench`。`paper_src_dir` 使用 `safe_paper_id`（拒绝空串、空字节、首尾分隔符与 `.`/`..` 遍历段），依次只读探测 `extracted/<safe_id>`、无分隔符时的 `extracted/<raw_id>`、`src/<safe_id>/extracted` 与 `<safe_id>/extracted`。

## 验证分层

| 层           | 最小可见问题与入口              | 时机                     |
| ------------ | ------------------------------- | ------------------------ |
| L0 单元/断言 | pytest、fixtures 与合成输入     | 提交与 CI                |
| L1 机制覆盖  | 合成破坏臂与对齐脚本            | 解析、归一化或机制变更后 |
| L2 子集回归  | `dev.jsonl` 或 `--ids` 子集运行 | 定向修复与阶段变更后     |
| L3 全量集成  | `core.jsonl` / `holdout.jsonl`  | 需要总体证据时           |

问题应沉淀到能观察它的最低成本层；低层通过只证明该层语义，不能代替真实编译、翻译或浏览器验证。

## 判分边界

- 编译评测区分 `baseline`（原文直编）与 `zh`（归一化 + 中文注入），冷 TEXMF 目录按篇隔离；fixloop 救回率须标注分母，有损载荷不能充当完整编译基线。
- 端到端评测内联六族泄漏正则（`leak_*`）与术语一致率（`term_*`，仅 `real` 臂）；`sabotage` 臂要求泄漏与脏标记归零、`leftover_ph == 0`。六族正则以 `bench/e2e_eval.py::LEAK_PATTERNS` 为唯一定义源，语义边界为：`dollar`（未遮盖的 `$`）、`cite_family`（`\cite*` 命令族）、`ref_family`（`\ref` 与 `eq`/`auto`/`c`/`page`/`name`/`sub` 前缀引用命令，含非字母边界）、`begin_env`（`\begin{` 环境起始）、`conditional`（`\if*`/`\else`/`\fi` 条件命令，含非字母边界）、`input_include`（`\input{`/`\include{` 文件引入）。

- 质量评审与硬契约分离：`qual_judge.py` 强制禁止同型自评（默认拒收 `swe-2-medium` 充当裁判）并对响应执行模型降级校验。
- 历史跨 run 账本、vault/CAS、语料湖与版面质检规格已退役，仅保留在历史研究报告与 Git 历史中，不代表现行接口。
