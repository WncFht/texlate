# 运行与维护评测

评测契约见 [benchmark.md](../spec/benchmark.md)，脚本清单见 [bench/README.md](../../bench/README.md)。

## 入口与环境

评测工具已收敛为 `bench/` 下 7 个无核脚本（无账本、无 vault/CAS）及 `bench/arms/` 辅助脚本，依赖 `texlate.*` 的脚本通过 `uv run python` 运行：

```sh
uv run python bench/hydrate_corpus.py --manifest bench/corpus/dev.jsonl --dry-run
uv run python bench/compile_eval.py --help
uv run python bench/e2e_eval.py --help
uv run python bench/bench_sentmap.py --help
python3 bench/report.py --help
python3 bench/qual_judge.py --help
```

- `bench/bench_sentmap.py` 复测句级双语对位（`geomap v2` / `sentmap.json`），只读访问任务库并将临时产物写入临时目录。
- `bench/arms/` 提供只读对照臂辅助脚本（`arm_driver.py`、`arm_usage.py`、`ph_survival.py`）。

语料根目录默认读取 `$TEXLATE_BENCH_ROOT`（缺省 `~/.local/share/texlate-bench`），从 `<root>/extracted/<safe_id>` 只读读取解压源码；每个脚本只写出扁平 `results.jsonl`（与可选本地 SQLite `LLMCache`），支持 `--resume` 断点续跑。

## 常用流程

- `mock` / `sabotage` / `perturb` 臂仅验证管线与校验拦截，不消耗模型费用。
- `real` 臂经 `runner.LLMCache` 按 `(model, prompt_sha, input_sha)` 本地缓存，支持 `--budget-usd` 硬上限、401 快速熔断与模型降级拒收；切换编译参数重跑时翻译层命中 100% 缓存。
- 汇总、对比与聚类统一走 `bench/report.py` 的 `summary` / `diff` / `triage`。
- 翻译质量人工抽检走 `bench/qual_judge.py` 的盲测 A/B 对偶比较与 `--worst N` 导出。

不同终态不能互换：翻译完成不保证完整中文 PDF，编译成功不保证版面无缺陷，fixloop 救回率须标注分母。实验报告应保留源码版本、冻结 manifest、命令行参数与结果文件摘要。最新历史记录见 [端到端评测](../research/2026-10-16-端到端评测.md)，历史读数不代表当前 HEAD 验收。
