# 评测器与分层契约

评测入口为 `bench/` 下的无核脚本，读取冻结 manifest（`bench/corpus/{dev,core,holdout}.jsonl`），输出扁平 `results.jsonl`。完整用法见 [bench/README.md](../../bench/README.md) 与 [运行评测](../dev/bench.md)。

## 评测脚本

| 脚本                      | 覆盖面                                                                                   |
| ------------------------- | ---------------------------------------------------------------------------------------- |
| `bench/hydrate_corpus.py` | 复用 `texlate.arxiv` 顺序补齐 manifest 缺失论文（限速 + 日预算）                         |
| `bench/compile_eval.py`   | `hjfy-pdflatex` / `xelatex` 编译基线、中文注入条件与同批可选 `--fixloop` 救回评测        |
| `bench/e2e_eval.py`       | 单入口调用 `texlate.pipeline.tex.run_tex_pipeline`（`mock\|sabotage\|perturb\|real`）    |
| `bench/report.py`         | 扁平 `results.jsonl` 的 `summary` / `diff` / `triage` 聚合与回归对比                     |
| `bench/qual_judge.py`     | 盲测 A/B 对偶质量评审（顺序对调去位置偏置、短缺陷标签、`--worst N` 导出人工复查）       |
| `bench/bench_sentmap.py`  | 句级双语定位（`sentmap.json`）可复现性能与重叠度测量                                     |
| `bench/arms/`             | 只读双臂对比辅助脚本（如占位符存活率 `ph_survival.py`）                                  |

共享辅助位于 `bench/runner.py`：manifest 读取、`$TEXLATE_BENCH_ROOT/extracted/` 只读路径解析、有界线程并发、原子追加 `results.jsonl`、`--resume`，以及本地 SQLite `LLMCache`（预算上限、401 快速熔断、模型降级守卫）。

## 验证分层

| 层           | 最小可见问题与入口               | 时机                     |
| ------------ | -------------------------------- | ------------------------ |
| L0 单元/断言 | pytest、fixtures 与合成输入      | 提交与 CI                |
| L1 机制覆盖  | 合成破坏臂与对齐脚本             | 解析、归一化或机制变更后 |
| L2 子集回归  | `dev.jsonl` 或 `--ids` 子集运行  | 定向修复与阶段变更后     |
| L3 全量集成  | `core.jsonl` / `holdout.jsonl`   | 需要总体证据时           |

问题应沉淀到能观察它的最低成本层；低层通过只证明该层语义，不能代替真实编译、翻译或浏览器验证。`bench/TIERS.md` 只保留本节入口。

## 判分边界

- 编译评测区分 `baseline`（原文直编）与 `zh`（归一化 + 中文注入），冷 TEXMF 目录按篇隔离；fixloop 救回率须标注分母，有损载荷不能充当完整编译基线。
- 端到端评测内联六族泄漏正则（`leak_*`）与术语一致率（`term_*`，仅 `real` 臂）；`sabotage` 臂要求泄漏与脏标记归零、`leftover_ph == 0`。
- 质量评审与硬契约分离：`qual_judge.py` 强制禁止同型自评（默认拒收 `swe-2-medium` 充当裁判）并对响应执行模型降级校验。
- 历史 `bench/py/` trizone 内核、跨 run 账本与 vault/CAS 已于 Wave 2A 退役；原研究档案保留作历史证据，不代表现行接口。
