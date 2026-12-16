# 模型编号与代码

六个模型的论文主比较均使用[同一严格两级网络](strict_two_echelon_v1.md)。总仓和前置仓异址，一级车不服务顾客，二级车不访问总仓。每位顾客在一个前置仓完成全部配送及适用的回收。模型 1、2 是无回收的纸箱对照。

| 当前编号 | 原编号 | 定义 |
| --- | --- | --- |
| 1 | 1 | 固定分仓，一次性包装，单批配送 |
| 2 | 2 | 顾客级自由分仓，一次性包装，单批配送 |
| 3 | 3 | 固定分仓，单批循环箱，各仓集中交接 |
| 4 | 4 | 顾客级自由分仓，单批循环箱，各仓集中交接 |
| 5 | 8 | 固定分仓，可变批次和逐批独立截点 |
| 6 | 10 | 固定分仓，无批次，按实际回收、清洗和领用排程 |

公共入口由 `models/routing/catalog.py` 和 `models/routing/service.py` 管理。各模型在 `models/routing/model_N/` 提供 `exact/` 和 `alns/` 入口，ALNS 共用 `models/routing/alns/` 的搜索框架。业务规则、每期计费和审计在 `models/common/`。单批成本对照在 `experiments/analysis/`。[求解器目录](../models/routing/README.md) · [每期计费](../models/common/period_cost.py) · [单批成本对照](../experiments/analysis/single_batch_cost.py)

模型 4 在模型 3 的集中交接规则上增加自由分仓，同一顾客的所有订单由同一前置仓配送和回收。一级车在所服务订单已释放后装货，在对应仓的最后一次二级卸箱完成后取回全部空箱。各仓交接时间独立。箱子回总仓清洗，车辆完成周转，最迟在次日首单释放时恢复初始状态。

旧模型 5、6、7、9 的求解器已归档。[退役源码](../archive/models/pre_renumbering_20261113/README.md) · [历史结果](../output/history/pre_renumbering_20261113/README.md)
