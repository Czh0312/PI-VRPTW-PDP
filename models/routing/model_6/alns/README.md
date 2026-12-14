# M6 ALNS

公开入口 `solve_alns(problem,max_time=120,max_iterations=5000,seed=42,initial_result=None)`。

`solver.py` 将初解、候选评价和无批次接受策略接入[共用 ALNS 主循环](../../alns/engine.py)。

- [state.py](state.py) 定义路线、车辆和清洗等待。
- [construction.py](construction.py) 组合[跨仓整趟和单次补货](consolidation.py)、[分次回收与清洗后补箱](replenishment.py)及按时间跨度拆趟的初解。[warm_start.py](warm_start.py) 读取已审计的 M6 解。
- [neighborhoods.py](neighborhoods.py) 实现整仓访问顺序、同仓二级车趟、成对送取、车辆复用以及订单破坏和修复等调整。
- [evaluator.py](evaluator.py) 排时、评价箱池和运输成本，并调用独立审计。清洗等待按车趟去重，可连续修复多处同高度的库存峰值。

冷启动不传 `initial_result`。结果的 `info.initial_objective` 和 `info.initial_e1_trips` 记录进入搜索循环时最好可行解的目标和一级趟数。若构造阶段没有可行解，这两个值为空。自适应算子的尝试与刷新最好解次数分别见 `info.operator_attempts` 和 `info.operator_improvements`。一次破坏和修复会同时记在两个算子上。

[无批次模型规则](../../../../docs/model6_no_batch.md)
