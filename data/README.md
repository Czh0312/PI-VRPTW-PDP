# 数据集

| 数据集 | 使用场景 | 算例 |
| --- | --- | --- |
| [jakarta_strict_v1](jakarta_strict_v1/README.md) | 毕设主实验，六模型共享严格异址网络 | 105 个主算例和 630 份配对输入，仅开发集 |
| [jakarta_v2](jakarta_v2/README.md) 与 [jakarta_v2_pairs](jakarta_v2_pairs/README.md) | 历史同址对照与移仓来源 | 保留原始文件，45 个留出例继续封存 |
| [basetest](basetest/README.md) | 模拟基准，使用统一的模拟费率 | 27 例，每种规模 9 例，分别为 7、20、50 位顾客 |
| [jakarta](jakarta/README.md) | 雅加达企业典型日配送数据与中国人民币成本情景 | 15 例，每个枢纽各有 7、20、50 单的嵌套样本。附逐单溯源和成本依据 |

每个数据集在自己的根目录放一份 `economic.json`，供该数据集的所有算例和模型使用。算例 CSV 和车队 `config.json` 放在同一个规模子目录。算例字段、作业约束和计费规则符合现有模型时，可以把 CSV 路径直接传给求解入口。[费率字段示例](basetest/economic.json)

```sh
python main.py route --case data/jakarta/small/CS1_007.csv --model 3 --solver alns --time 30
```

`--case S03` 这样的编号简写默认选用 `basetest`。标为 `calibrated` 的费率通过 `evidence_file` 提供校准依据。

原根目录的演示和实验预设已归档。加载旧配置时，程序仍接受原 `config/...` 路径。[历史配置](../archive/config/20261118_root_config/README.md)
