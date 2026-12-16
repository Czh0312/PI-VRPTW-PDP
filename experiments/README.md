# 实验入口

M6 初解稳定性对照从 [compare_stability](joint_assignment/compare_stability.py) 进入。[V4 初解构造](joint_assignment/stable_seed.py)按波次定额筛选，保留原有求解预算。[逐单回放](joint_assignment/audit_stability.py)同时核验初解和最终方案。[重复实验、逐对结果与复核命令](../output/experiments/m6_strict_v4_20261216/README.md)

最紧一级运力下的 50 单调度改进从 [compare_reuse](joint_assignment/compare_reuse.py) 进入。[调度器](joint_assignment/dispatch_v3.py)按波次重建补货与回收路线，[库存检查](joint_assignment/wash_schedule.py)联动装车和清洗。[开发集扩展](joint_assignment/development_reuse.py)沿用同一方法。[报告和复核命令](../output/experiments/m6_strict_v3_20261216/README.md)

M6 的调度改进实验从 [compare_dispatch](joint_assignment/compare_dispatch.py) 进入，首轮候选见 [dispatch_v2](joint_assignment/dispatch_v2.py)，紧张运力追加试验见 [capacity_dispatch](joint_assignment/capacity_dispatch.py)。[结果与复核命令](../output/experiments/m6_strict_v2_20261216/README.md)明确区分旧版同机复跑、锁定运费分仓和联合求解。

毕业设计的正式比较使用[严格异址两级网络方案](../docs/strict_two_echelon_v1.md)。先运行 [strict_inputs](joint_assignment/strict_inputs.py) 核对开发集，再用 [strict_experiment](joint_assignment/strict_experiment.py) 运行六模型，并以 [verify_strict](joint_assignment/verify_strict.py) 逐单验收。[复核和新建实验命令](../output/experiments/m6_strict_v1_20261216/README.md)按依赖顺序列出。早期同址脚本只用于复现历史。

| 任务 | 入口 |
| --- | --- |
| 当前六模型单例 | `main.py route --case S03 --model N` |
| 按规模或编号批量运行 | `experiments.runs.run_current_benchmark --models 3 4 5 6 --sizes small --solver alns --seconds 10` |
| 雅加达单期补测与三单联合选仓验证 | `experiments.joint_assignment.small` · [结果与复现](../output/experiments/joint_assignment_20261216/README.md) |
| M6 原生自由分仓与逐仓枚举对照 | `experiments.joint_assignment.verify_free` · [复验记录](../output/experiments/m6_free_assignment_20261216/README.md) |
| M6 自由分仓下界与箱池优化，7、20、50 单 | `experiments.joint_assignment.phase4` · `experiments.joint_assignment.verify_phase4` · [实验与复现](../output/experiments/m6_phase4_20261216/README.md) |
| M6 固定仓、先分仓与联合优化的同预算对照 | `experiments.joint_assignment.phase5` · `experiments.joint_assignment.verify_phase5` · [实验与复现](../output/experiments/m6_phase5_20261216/README.md) |
| M6 清洗时间、箱池上限、运输费率比和同址仓的敏感性 | `experiments.joint_assignment.phase6` · `experiments.joint_assignment.verify_phase6` · `experiments.joint_assignment.phase6_small` · [结果与临界点](../output/experiments/m6_phase6_20261216/README.md) |
| 纸箱与循环箱的持平单价、最低经济箱量和寿命 | `experiments.joint_assignment.phase7` · `experiments.joint_assignment.verify_phase7` · [包装经济性与复现步骤](../output/experiments/m6_phase7_20261216/README.md) |
| 第八阶段清洗、运价比和同址条件 | `experiments.joint_assignment.phase8_sensitivity` · `verify_phase8_sensitivity` · [配对结果、补充回放和复现](../output/experiments/m6_phase8_20261216/sensitivity/README.md) |
| 第八阶段分波、运力和箱池上限 | `experiments.joint_assignment.phase8_caps` · `verify_phase8_caps` · [四档结果、补充验证和复现](../output/experiments/m6_phase8_20261216/caps_final/README.md) |
| 第八阶段配对情景、多箱精确验证和开发集对照 | `experiments.joint_assignment.phase8_scenarios` · `phase8_exact` · `phase8_pilot` · `verify_phase8_pilot` · [假设与索引](../data/jakarta_v2_pairs/README.md) · [结果与复现命令](../output/experiments/m6_phase8_20261216/paired/README.md) |
| 第八阶段互斥抽样、输入核验和开发集试跑 | `tools.data.build_jakarta_v2` · `tools.audit.audit_jakarta_v2` · `experiments.joint_assignment.phase8_smoke` · [算例](../data/jakarta_v2/README.md) · [核验与复现](../output/experiments/m6_phase8_20261216/README.md) |
| 雅加达 M6 分次回收与紧箱池验证 | `experiments.analysis.jakarta_tight` · [报告](../output/experiments/jakarta_tight_20261214/report.md) |
| 雅加达 M5、M6 箱池与时限对照 | `experiments.runs.run_jakarta_pool` · `experiments.analysis.jakarta_pool` |
| 单批四模型经济对照 | `main.py compare-single-batch` |
| 固定箱池方案扫描 | `main.py compare --case S03 --model N`，N 为 1–4 |
| 当前算例 ALNS 诊断 | `experiments.runs.profile_alns_evaluation` |
| 模型 4 强化表达对照复现 | `experiments.runs.run_model4_network_trial` 读取冻结的 v1 算例 |
| 模型 5 路线库与精确求解研究 | `experiments/runs/` 中的 `model5_*` 与相关脚本 |

实验预算、种子和证明范围随结果保存。新实验默认从 `basetest` 读取算例编号对应的 CSV 表和规模配置。旧实验按原有配置与编号阅读和复跑。[基础算例](../data/basetest/README.md) · [旧脚本](../archive/experiments/pre_renumbering_20261113/README.md) · [历史结果](../output/history/pre_renumbering_20261113/README.md)

批跑包含 M6 时，可以向 `experiments.runs.run_current_benchmark` 传 `--m6-free-assignment`。该选项只影响 M6，随 `plan.json` 和复现包保存。默认仍固定分仓。对照两种分仓方式时分两次运行，使用不同输出目录。

批跑同时包含一次性包装（M1、M2）和循环箱（M3–M6）时，自动对齐到数据集营业窗口。只比较循环箱模型时可用 `--fixed-work-window` 指定相同窗口。此设置随 `--replay-bundle` 保存。模拟基准使用 08:00–21:00，雅加达使用 07:00 至次日 07:00。单独运行各模型仍保留原有作业边界。批跑在求解前校验费率哈希，并写入 `plan.json`。固定窗口仍允许 M5 优化批次数和分界，M6 仍按连续时间调度。

```sh
.venv/bin/python -m experiments.runs.run_current_benchmark --models 1 2 3 4 5 6 \
  --cases S01 --solver alns --seconds 5 --fixed-work-window
```

## 雅加达箱池规模与求解时限

[雅加达 720 次冷启动与 30 次补测的结果及成本分析](../output/experiments/jakarta_pool_20261214/report.md)

先在新的本地目录独立冷启动，再从原始清单复核每一份方案。默认用 6 个并行进程轮换 M5、M6 的启动顺序，共运行 15 个算例、3 个种子、4 个上限、2 个时限、2 个模型，合计 720 次。若只试跑一个算例，可在第一条命令后加 `--cases CS1_020 --seeds 42`。绘图脚本需要本机有可用中文字体。

```sh
.venv/bin/python -m experiments.runs.run_jakarta_pool \
  --caps 100 80 60 50 --budgets 5 20 --seeds 42 17 97 \
  --output output/current/jakarta_pool/raw
.venv/bin/python -m experiments.analysis.jakarta_pool output/current/jakarta_pool/raw \
  --output output/current/jakarta_pool/tables
.venv/bin/python -m experiments.analysis.plot_jakarta_pool output/current/jakarta_pool/tables/runs.csv \
  --seconds 20 --output output/current/jakarta_pool/tradeoff.png
```

20 单、11 箱的 30 次补测仅跑 20 秒，写入单独目录，保持四档对照的样本不变。

```sh
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 55 \
  --cases CS1_020 CS2_020 CS3_020 CS4_020 CS5_020 --seeds 42 17 97 \
  --output output/current/jakarta_pool/extra11
.venv/bin/python -m experiments.analysis.jakarta_pool output/current/jakarta_pool/extra11 \
  --output output/current/jakarta_pool/eleven_boxes
```

上限按订单数 Q 乘给定百分比向上取整。按实际方案的最大未洗净领用量核实最小实体箱数 N，统计日内复用箱次 Q−N、复用率 (Q−N)/Q 与每箱平均使用次数 Q/N。限时未找到方案的记录保留在可行解覆盖率分母中，成本字段为空。各组方案单独重放两个周期，复核时使用与运行清单中哈希匹配的源码和算例。程序保留原始输入和清单，不在每一组下重复拷贝源码。

`paired.csv` 给出同一算例、种子、上限和时限下的两模型对照。`summary.csv` 同时列出双方实际用箱数相等时的成本差异。`pool_effects.csv` 以同一模型的 100% 上限为参照。`fixed_panel.csv` 仅含该模型在所有上限和预算下均有解的算例与种子。`time_effects.csv` 分开比较求解覆盖率和已找到方案的成本变化。

`best_compatible.csv` 中的 `direct_*` 是在指定箱池上限下多次冷启动的最好结果。其余方案列还允许选用同一模型、算例和时限下从其他上限找到的方案，在目标上限下重新审计。该表用于查看已知成本上界，不能当成单次冷启动成绩。

## 分次回收与紧箱池对照

从项目根目录运行。前两组包含 20 单 11 箱和 50 单 30、25、40 箱，第三组为 20 单 12 箱参照。每档在同一算例和种子下分别冷启动 M5、M6，默认种子为 42、17、97。输出请用新的目录。

```sh
trial=output/current/jakarta_tight
original=output/experiments/jakarta_pool_20261214
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 55 \
  --cases CS1_020 CS2_020 CS3_020 CS4_020 CS5_020 --output "$trial/medium"
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 60 50 80 \
  --cases CS1_050 CS2_050 CS3_050 CS4_050 CS5_050 --output "$trial/large"
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 60 \
  --cases CS1_020 CS2_020 CS3_020 CS4_020 CS5_020 --output "$trial/twelve"
.venv/bin/python -m experiments.analysis.jakarta_tight "$trial/medium" "$trial/large" \
  --reference "$original/runs.csv" "$original/eleven_boxes/runs.csv" \
  --intermediate output/experiments/jakarta_tight_20261214/intermediate.csv \
  --output "$trial/tables"
.venv/bin/python -m experiments.analysis.jakarta_tight "$trial/twelve" \
  --reference "$original/runs.csv" --output "$trial/tables/twelve_boxes"
.venv/bin/python -m experiments.analysis.plot_jakarta_tight "$trial/tables/paired.csv" \
  --output "$trial/tight.png"
```

分析程序重放新运行，按算例、订单数、种子、秒数和上限匹配已复核的原版 M6。可选参数 `--intermediate` 还可读入分次补箱已启用、连续缺箱修复尚未启用时的对照数据。M5 的费用只取本轮同预算运行。正降幅表示最终版 M6 更低。成本比较只计双方都有解的配对。逐时点的洗净入库、装车领用和剩余清洁库存见 `clean_events.csv`。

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
