# 实验结果

新运行默认保存到 `current/model_N/`。结果文件包括方案、审计、求解状态及输入和源码快照。Gurobi 或 HiGHS 的最优性声明按结果里的预算、模型范围及审计状态解读。

| 入口 | 内容 |
| --- | --- |
| [雅加达 M6 紧箱池补箱验证](experiments/jakarta_tight_20261214/report.md) | 分次回收、洗净补箱和初解改进，重点对照 20 单 11 箱、50 单 25 和 30 箱的同预算冷启动 |
| [雅加达箱池、复用率与日成本](experiments/jakarta_pool_20261214/report.md) | M5、M6 的 5 秒和 20 秒对照，四档箱池 720 次冷启动及 11 箱 30 次补测 |
| [雅加达 M6 冷启动与 M5 对比](experiments/jakarta_m6_cold_20261214/report.md) | 同时限冷启动、初解与邻域的分项对照、收紧箱池后的补测 |
| [雅加达排程与 M6 热启动验证](experiments/jakarta_timing_20261214/report.md) | 六模型固定路线重排、限时冷启动和 M6 热启动的逐例对照 |
| [重编号前的记录](history/pre_renumbering_20261113/README.md) | 旧编号的正式结果和本机试跑 |
| [当前算例](../data/README.md) | 27 个基础算例、六个模型的入口 |
| [大文件分片](large_artifacts/README.md) | 旧冻结实验的大文件恢复说明 |

旧正式实验的清单、结果及原有路径保留，用于按当时的源码和输入复现。新旧两版的模型 5 和模型 6 对应不同模型定义。
