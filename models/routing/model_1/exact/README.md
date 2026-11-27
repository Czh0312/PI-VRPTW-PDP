# M1 直接 Gurobi 求解

`solver.py` 只调用直接 Gurobi；`strategy="milp"` 为默认，`auto` 为兼容别名。

M1 从实例读取固定分仓，通过本模型的入口使用 [单批 MILP 共用实现](../../exact/single_batch/)。

| 文件 | 职责 |
| --- | --- |
| `model.py` | 完整数学模型入口 |
| `formulation.py` | 调用共用构建器并传入 M1 类型 |
| `parameters.py`、`variables.py` | M1 的参数和变量类型 |
| `constraints.py`、`solution.py` | 共用约束与结果提取接口 |
| `milp_solver.py` | 提供 M1 编号、构建器和独立审计 |
| `solver.py`、`__init__.py` | 公开求解入口 |

`preprocessing/model_bounds.py` 与 `domains.py` 提供共用的变量界、合法弧和分仓域。

不包含构造初解、自定义割、列生成、Benders、域树或精确 K 调度。
已退役算法及其专用测试/驱动见[研究归档](../../../../archive/exact_research_20261019/README.md)。
重编号前的配置与数学表达见[直接 Gurobi](../../../../archive/docs/pre_renumbering_20261113/exact_milp_comparison.md)和
[统一批次数 MILP](../../../../archive/docs/pre_renumbering_20261113/unified_batch_count_milp.md)。
