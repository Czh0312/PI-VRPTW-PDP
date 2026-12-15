# M3 直接 Gurobi 求解

`solver.py` 只调用直接 Gurobi；`strategy="milp"` 为默认，`auto` 为兼容别名。

| 文件 | 职责 |
| --- | --- |
| `model.py` | 完整数学模型入口 |
| `formulation.py` | 业务约束组装 |
| `parameters.py`、`variables.py` | 输入、变量界与决策变量 |
| `constraints.py`、`objective.py` | 业务约束与目标 |
| `milp_solver.py` | 直接求解、预算和求解器证据 |
| `route_partition.py` | 分仓下界、安全的限时枚举与新生成的完整调度初解 |
| `route_bounds.py` | 多项式弧流下界、容量趟数下界与确定性车次候选 |
| `network_cuts.py`、`precedence_cuts.py` | 有效容量/连通切割、因果弧冲突与提升时间联系 |
| `resource_flows.py` | 原二级载荷传播的等价配送/回收流表达 |
| `route_candidates.py` | 有预算的确定性初解候选改进 |
| `solution.py` | 路线和业务决策提取 |
| `solver.py`、`__init__.py` | 公开求解入口 |

`preprocessing/model_bounds.py` 与 `domains.py` 仅提供数学模型变量界、合法弧和分仓域。

默认 `route_strengthening=True`，所有订单规模使用同一处理，没有总订单数开关：

- 默认共享二级内部弧（`compact`），保留任务到具体车辆/趟次的归属联系；显式 `expanded` 请求仍受尊重。
- 每趟配送及回收的重量/体积与趟次启用相连，并按原需求与容量向上取整推导各仓必要趟数。
- 默认用按容量归一化的配送/回收弧流替代二级大M载荷传播；重量、体积和原整数时钟保持原定义。
- 将原配送→回收关系导致的弧冲突、可收紧系数的时间提升联系直接加入主模型。
正式入口默认 `partition_presolve=False`，只把以上静态约束交给一个 Gurobi 模型。未被必要条件提前排除且建模完成时，执行一次无回调的 `optimize()`，不额外调用辅助 LP 或候选调度副本。

以下历史研究功能需要显式指定 `partition_presolve=True` 且保持 `route_strengthening=True`。它会额外求解辅助问题，论文直接求解组不启用。

- 按仓先算合法弧、覆盖和必要趟数的LP下界，再在同一准备预算内尝试完整车次枚举。
  完整枚举的仓可用整数集合划分下界；未完成的仓保留LP或解析下界。各仓下界相加仍是全局有效下界。
- LP预算内分离连通/容量子集，已验证有效的子集行也加入完整主模型。后续LP中断只保留此前最优LP下界。
- 部分枚举只能生成初解候选，不能当作完整车次集合计算下界。确定性时间排序插入法提供候选分组和路径；
  完整模型副本先尝试生成的车辆/路径分配，失败且有预算时解除这些固定，仅保留候选分组再求。
- 初解候选在原窗口、容量及跨路线配送/回收时序下做重定位、交换和路线尾部交换；不复用历史方案。

原主模型保留全部原始物理选择。最终最优状态、上下界及业务审计全部来自完整主模型，
不会把候选调度副本或松弛的最优状态当作原问题最优证明。

下界准备与初解阶段各最多使用当时剩余预算的25%，且各不超过5秒；全部计入总预算。
准备预算自动在仓间分配，枚举另受50万搜索前缀的工作量保护；保护不改变业务可行域，
也不需要按7/20/50单重新设置。未完成仓不影响已完成仓的有效下界。
不读取历史方案、历史上下界或实验目录。`info.route_strengthening`、`internal_start` 和
`preparation_time` 分别记录新下界、内部初解与总准备开销，`mip_start_supplied` 如实标记实际初解。
公开 Python 入口 `solve_exact(..., route_strengthening=False)` 可复现原expanded冷启动基线；
`build_model` 仍只构建原完整模型，不隐式求解下界或构造初解。

不包含自定义回调、列生成、Benders、域树或精确 K 调度。
已退役算法及其专用测试/驱动见[研究归档](../../../../archive/exact_research_20261019/README.md)。
重编号前的配置与数学表达见[直接 Gurobi](../../../../archive/docs/pre_renumbering_20261113/exact_milp_comparison.md)和
[统一批次数 MILP](../../../../archive/docs/pre_renumbering_20261113/unified_batch_count_milp.md)。
通用加强的有效性、限时回退和证明口径见
[不依赖顾客数门槛的通用加强](../../../../docs/model3_general_acceleration.md)。
载荷流、容量切割及因果时间联系的等价性见
[网络加强说明](../../../../docs/model3_network_strengthening.md)。
