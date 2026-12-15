# 雅加达单期成本对照

[现行结果](单期成本与节省报告.md) · [逐例核算](15例成本与节省明细.csv) · [原始限时记录](60次Gurobi限时记录.csv) · [新旧规则对照](模型6新旧规则对照.csv)

本实验使用 [15 个典型日算例](../../../data/jakarta/case_index.csv) 和[国内单期费率](../../../data/jakarta/economic_single_period.json)。同一枢纽的 7、20 和 50 单样本有重叠。每个模型每例采用种子 42，Gurobi 求解限时 30 秒。主表包含限时求解外的补充搜索，20 单和 50 单的 M5、M6 均未证明最优。

一级车同一趟先送后取。M6 取箱时收齐该前置仓当时已卸回且尚未取走的空箱。[早期结果](earlier/单期成本与节省报告.md)用于复核规则变化。早期 15 份 M6 入选路线中有 7 份不符合现行规则。

## 复核已保存的结果

在仓库根目录使用项目所需的 Python 环境依次执行以下命令。脚本读取保存的求解记录，重新生成入选路线和报表，无需重新求解。

```sh
python output/experiments/jakarta_single_period_20261215/audit.py
python output/experiments/jakarta_single_period_20261215/verify_day.py
python output/experiments/jakarta_single_period_20261215/report.py
python output/experiments/jakarta_single_period_20261215/check_export.py
```

`native` 保留 60 次原始调用。其余路线来自单批构造、分批搜索、调整回收时点和期初一次领齐对照，分别保存在 `reference`、`split`、`event` 和 `control`。审计会复核每个算例的文件哈希、费率和路线，入选结果放在 `selected`。核验基于单个运营日。

重新求解时另建实验目录，保留脚本与 `earlier`，依次执行 `run_native.py`、`routes.py`、`split_route.py`、`events.py`、`bounds.py`，再运行上面的复核脚本。原始求解脚本会跳过已有记录。限时解可能随运行环境变化，报告中的历史次数与个例说明仅对应本次归档。
