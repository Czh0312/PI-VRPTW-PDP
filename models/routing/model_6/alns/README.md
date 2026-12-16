# M6 ALNS

公开入口 `solve_alns(problem, max_time=120, max_iterations=5000, seed=42, *, initial_result=None, pool_search=True)`。

`solver.py` 将初解、候选评价和无批次接受策略接入[共用 ALNS 主循环](../../alns/engine.py)。

`problem.with_options(free_assignment=True)` 启用[顾客级分仓搜索](assignment.py)。输入分仓、最近仓和各单仓方案提供起点，随后尝试合并、移动和交换。每个候选调用固定仓 ALNS 重建两级路线。探索多种分仓时预留一半预算用于继续改善最好方案，全部尝试共用一个总时限和迭代上限。`assignment_candidates` 统计不同分仓数，`searches` 包含后续精修，`feasible_searches` 只计找到可行解的搜索。`incumbent_history` 记录各次搜索结束时对全局最好解的改善。下文构造器和算子统计针对固定仓求解。

自由分仓且预算允许多次试探时，默认先用至多 22% 的时间、上限 2 秒尝试[分次供货与提前回收](supply.py)。构造时同时考虑仓、二级配单、清洗和再次领用，最终以完整排程及独立审计筛选。该步骤只向常规 ALNS 提供候选初解。`info.supply_evaluations`、`info.supply_pool`、`info.supply_objective` 记录构造评价次数和入选初解。传 `pool_search=False` 可关闭此步骤，固定分仓流程保持原样。[7、20、50 单对照](../../../../output/experiments/m6_phase4_20261216/README.md)

- [state.py](state.py) 定义路线、车辆和清洗等待。
- [construction.py](construction.py) 按一级实际供货时刻构造二级送取路线，尝试分时供货和提前收回空箱。初解还包括[跨仓整趟和单次补货](consolidation.py)、[分次回收与清洗后补箱](replenishment.py)及按时间跨度拆趟的方案。[warm_start.py](warm_start.py) 读取已审计的 M6 解。
- [neighborhoods.py](neighborhoods.py) 预先计算路线的载荷峰值、时间窗余量和插入代价，只枚举实际改变同车趟序的插入位置。搜索包括整仓访问顺序调整、同仓二级车趟调整、成对送取、车辆复用、订单破坏与修复，也检查可缩短里程的并趟、换序和跨趟搬移。
- [evaluator.py](evaluator.py) 排时、评价箱池和运输成本，对候选和最终结果执行独立审计。清洗等待按车趟去重，优先处理缺箱和能错开库存峰值的等待，可连续修复多处同高度的峰值。

总成本模式下，宽松箱池也会根据必需用箱时段的近似重叠数尝试少箱补货初解，数量记为 `info.lean_seed_count`。该估计只生成候选，评价仍使用原始上限。跨仓共同配送可按相反次序回收，单仓配送与回收也可分别迁入两趟。重新排时后再判断是否需要等候清洗。修复过程只在当前层、当前次修复内缓存没有改变的路线，插入后立即失效。

冷启动不传 `initial_result`。结果的 `info.initial_objective` 和 `info.initial_e1_trips` 记录进入搜索循环时最好可行解的目标和一级趟数。若构造阶段没有可行解，这两个值为空。自适应算子的尝试与刷新最好解次数分别见 `info.operator_attempts` 和 `info.operator_improvements`。一次破坏和修复会同时记在两个算子上。

## 按送达时窗协调回收和清洗

[window_seeds.py](window_seeds.py) 仅用本次输入构造可选初解。总成本模式下，至少 10 单、2 至 12 个相互分离的送达时段、至多 5 个有订单的前置仓时，尝试保留或合并相邻时段。每组尝试一辆或两辆一级车依次配送、逆序取回。由下一次最晚领箱时刻倒推每个前置仓最晚可收齐空箱的时刻，再向前排二级车趟。优先试预计箱费与一级运输费较低的组合，最后按原始每期总成本择优。

候选生成最多分配总预算的 12%，上限 1.2 秒，与其他构造器共用时限。分组和临时最晚回仓时间只用于生成候选，不进入可行性约束。未生成候选时沿用原有构造器。搜索中仍可改变车辆、配送与回收的组合和清洗等待。每一份可行解经原有独立审计。没有调用其他模型、精确求解器或历史路线。

结果中的 `info.wave_seed_count`、`info.wave_seed_feasible`、`info.wave_seed_best` 分别记录已评价的新增候选数、可行数和最低可行成本。无可行候选时最后一项为空。已有的 `initial_objective` 同时考虑所有初解和开局精修。二级车趟搬移先检查受影响的有向边，再按完整路线复算候选里程与载荷。

[无批次模型规则](../../../../docs/model6_no_batch.md)
