# 评测工具集

`bench/` 下是一组轻量的无核评测脚本：没有跨运行账本、没有 vault/CAS、没有插件注册表。每个脚本都读取冻结的 JSONL 清单，写出扁平的 `results.jsonl`（以及可选的本地 SQLite LLM 缓存）。

## 脚本一览

| 脚本                                     | 用途                                                                                  |
| ---------------------------------------- | ------------------------------------------------------------------------------------- |
| [`runner.py`](runner.py)                 | 共享清单加载、`$TEXLATE_BENCH_ROOT` 只读路径解析、有界并发、`--resume`、`LLMCache`    |
| [`compile_eval.py`](compile_eval.py)     | 统一的 `hjfy-pdflatex` / `xelatex` 编译评测，支持同批可选 `--fixloop` 救回统计        |
| [`e2e_eval.py`](e2e_eval.py)             | 单入口直调 `texlate.pipeline.tex.run_tex_pipeline`（`mock\|sabotage\|perturb\|real`） |
| [`report.py`](report.py)                 | 对扁平 `results.jsonl` 输出 `summary`、`diff` 与 `triage` 表格                        |
| [`qual_judge.py`](qual_judge.py)         | 盲测 A/B 对偶翻译评审（`mock\|real`），含顺序对调、缺陷标签与 `--worst N` 导出        |
| [`hydrate_corpus.py`](hydrate_corpus.py) | 复用 `texlate.arxiv` 顺序拉取并解压清单中缺失的论文源码                               |
| [`bench_sentmap.py`](bench_sentmap.py)   | 可复现的句级双语定位（`sentmap.json`）性能与重叠度测量                                |
| [`arms/`](arms/)                         | 只读双臂对照辅助脚本（`ph_survival.py`、`arm_driver.py`、`arm_usage.py`）             |

## 冻结清单

- `bench/corpus/dev.jsonl` — 260 篇快速开发/冒烟子集（源自原 `e2e_real_frame.jsonl`）
- `bench/corpus/core.jsonl` — 1,000 篇分层核心评测集（源自原 `manifest.jsonl`）
- `bench/corpus/holdout.jsonl` — 3,020 篇留出评测集（源自原 `manifest_holdout.jsonl`）

## 常用流程

```sh
# 1. 查看缺失论文（不联网）
uv run python bench/hydrate_corpus.py --manifest bench/corpus/dev.jsonl --dry-run

# 2. 编译与可选 fixloop 评测
uv run python bench/compile_eval.py --manifest bench/corpus/dev.jsonl --cond both --fixloop --out tmp/compile-dev

# 3. 端到端 mock 或破坏臂（sabotage）校验
uv run python bench/e2e_eval.py --manifest bench/corpus/dev.jsonl --translator sabotage --engine hjfy-pdflatex --out tmp/e2e-sab

# 4. 真实翻译臂（带本地 SQLite LLM 缓存；只改编译参数重跑时翻译层 100% 命中缓存）
uv run python bench/e2e_eval.py --manifest bench/corpus/dev.jsonl --translator real --engine hjfy-pdflatex --budget-usd 2.0 --out tmp/e2e-real

# 5. 汇总、对比、故障聚类与盲测 A/B 质量评审
python3 bench/report.py summary tmp/compile-dev/results.jsonl --group-by cond,engine
python3 bench/report.py diff tmp/a/results.jsonl tmp/b/results.jsonl
python3 bench/report.py triage tmp/compile-dev/results.jsonl --top 20
python3 bench/qual_judge.py --a tmp/e2e-a --b tmp/e2e-b --judge mock --out tmp/qual-mock --worst 10
```

分层口径与评测边界见 [benchmark.md](../docs/spec/benchmark.md) 和 [运行与维护评测](../docs/dev/bench.md)。
