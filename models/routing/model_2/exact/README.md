# M2 直接 Gurobi 求解

`solver.py` 只调用直接 Gurobi；`strategy="milp"` 为默认，`auto` 为兼容别名。

M2 由 MILP 为每个顾客选择可行前置仓，通过本模型的入口使用 [单批 MILP 共用实现](../../exact/single_batch/)。

| 文件 | 职责 |
| --- | --- |
| `model.py` | 完整数学模型入口 |
| `formulation.py` | 调用共用构建器并传入 M2 类型 |
| `parameters.py`、`variables.py` | M2 的参数和变量类型 |
| `constraints.py`、`solution.py` | 共用约束与结果提取接口 |
| `milp_solver.py` | 提供 M2 编号、构建器和独立审计 |
| `solver.py`、`__init__.py` | 公开求解入口 |

`preprocessing/model_bounds.py` 与 `domains.py` 提供共用的变量界、合法弧和分仓域。

按占用工时计费时，M2 用行驶、服务和返场卸载的合计时间为每趟设置时长下界。配送准备与车次启用相连，一级出发时刻由固定批次和装载时间确定。compact 表达在二级总时长中将共享内部弧各计一次。这些约束可由整数路线的时序推出，加入的路线数和共享弧数记录在 `info.solver_config.work_time_bounds`。

不包含构造初解、自定义割、列生成、Benders、域树或精确 K 调度。
已退役算法及其专用测试/驱动见[研究归档](../../../../archive/exact_research_20261019/README.md)。
重编号前的配置与数学表达见[直接 Gurobi](../../../../archive/docs/pre_renumbering_20261113/exact_milp_comparison.md)和
[统一批次数 MILP](../../../../archive/docs/pre_renumbering_20261113/unified_batch_count_milp.md)。
