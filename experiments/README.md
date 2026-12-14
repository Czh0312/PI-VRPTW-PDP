# 实验入口

| 任务 | 入口 |
| --- | --- |
| 当前六模型单例 | `main.py route --case S03 --model N` |
| 按规模或编号批量运行 | `experiments.runs.run_current_benchmark --models 3 4 5 6 --sizes small --solver alns --seconds 10` |
| 单批四模型经济对照 | `main.py compare-single-batch` |
| 固定箱池方案扫描 | `main.py compare --case S03 --model N`，N 为 1–4 |
| 当前算例 ALNS 诊断 | `experiments.runs.profile_alns_evaluation` |
| 模型 4 强化表达对照复现 | `experiments.runs.run_model4_network_trial` 读取冻结的 v1 算例 |
| 模型 5 路线库与精确求解研究 | `experiments/runs/` 中的 `model5_*` 与相关脚本 |

实验预算、种子和证明范围随结果保存。新实验默认从 `basetest` 读取算例编号对应的 CSV 表和规模配置。旧实验按原有配置与编号阅读和复跑。[基础算例](../data/basetest/README.md) · [旧脚本](../archive/experiments/pre_renumbering_20261113/README.md) · [历史结果](../output/history/pre_renumbering_20261113/README.md)

## 保存与复跑当前基准

`--replay-bundle` 让批跑从冻结的源码和输入执行，并在结果目录生成 `replay.zip`。包内含该批次的一份源码、所选算例、配置和成本依据，以及原始结果和审计。根目录的 `replay.json` 记录运行参数、Python 和依赖版本及逐文件 SHA-256。

```sh
.venv/bin/python -m experiments.runs.run_current_benchmark \
  --dataset data/jakarta --cases CS1_007 --models 1 6 --solver alns --seconds 1 \
  --replay-bundle --output output/current/benchmark/jakarta_cs1_replay

.venv/bin/python -m tools.data.benchmark_bundle output/current/benchmark/jakarta_cs1_replay/replay.zip \
  --restore output/current/benchmark/jakarta_cs1_restored --rerun
```

仅传 ZIP 路径可校验全部文件。加 `--restore` 会在校验通过后恢复到新目录，`--rerun` 用当前解释器执行恢复出的源码，结果写入 `rerun/`，原始结果见 `original/`。复跑时参考包内的依赖版本，精确求解所需的许可证按对应后端准备。带时限的搜索可能找到不同的可行方案，可对照两份 `summary.json` 的审计和证明状态。
