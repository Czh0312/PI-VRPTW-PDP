# M5 直接 Gurobi 求解

`solver.py` 只调用直接 Gurobi；`strategy="milp"` 为默认，`auto` 为兼容别名。

| 文件 | 职责 |
| --- | --- |
| `model.py` | 完整数学模型入口 |
| [calendar_prefix.py](calendar_prefix.py) | 共享日历、批次数证书、时钟转换与结果映射 |
| [fleet_paths.py](fleet_paths.py) | 同仓二级车辆任务路径、载荷与路线还原，见[等价性说明](../../../../docs/model5_fleet_paths.md) |
| `formulation.py` | 业务约束组装 |
| `parameters.py`、`variables.py` | 输入、变量界与决策变量 |
| `constraints.py`、`objective.py` | 业务约束与目标 |
| `milp_solver.py` | 直接求解、预算和求解器证据 |
| `solution.py` | 路线和业务决策提取 |
| `solver.py`、`__init__.py` | 公开求解入口 |

可变批次数输入默认构建完整 K 域的统一 MILP。`model.py` 的 `batch_count=k` 与 `milp_solver.py` 用于固定 K 诊断。

当输入超过 9 单且同时启用二级任务路径与预处理时，公开入口默认让所有 K 共用一套日历和线路。其余情况沿用每个 K 一个条件模型块的表达。两种方式都只调用一次 Gurobi。显式指定 `shared_calendar=False` 可以复现分块表达，`shared_calendar=True` 要求 `preprocessing=True` 和 `fleet_paths=True`。底层构模接口可使用 `build_model(problem, shared_calendar=True, preprocessing=True, fleet_paths=True)`。

`info.solver_config.formulation_options.shared_calendar` 记录实际选择，`info.clock_groups` 记录共享表达中的时间细分倍数和批次数。共享模型的不同 K 上下文引用相同变量，解码只读取选中的 K。`time_representation` 记录采用计费时钟还是无工时费的时间差约束。详见[等价性与时间精度](../../../../docs/model5_fleet_paths.md)。

默认 `strengthening="physical_time"` 显式加入必要物理条件：每批领箱总量不超过箱池，
整数箱池至少为 `ceil(总箱量/K)` 且不少于最大单笔订单箱量；每个实际批次的一级配送和
回收访问各至少一次（跨全部前置仓和车辆求和）。这些条件不固定订单分批、日历或路线，
也不删减 K 域。另由最短路旅行下界计算每单最晚领箱和最早清洗时刻，
重叠的必然占用区间给出箱池下界；若某单放到后续批次，会因第一批必须先回收其他订单而
错过最晚领箱时刻，则模型显式要求该单属于第一批。没有人工指定订单排序或分组。
`strengthening="physical"` 仅启用前述批量/访问条件，不加入时间推导。
统一分块装配时，所有常数和变量界仍按对应 K 的选择变量缩放。
`strengthening="none"` 关闭这组额外增强。预处理和共享日历各自的必要条件由相应开关单独控制。
结果的 `info.solver_config.formulation_options.strengthening` 记录实际配置。

默认 `preprocessing=True` 根据必要时间条件收紧订单可分配批次：若订单在第b批领箱，
此前b−1个生产性批次必须已经回库至少b−1个整数箱，且来自更早批次所服务的其他订单。
使用乐观回库时间筛出可能的前序订单，按箱量求和，迭代收紧域。分块表达再加入前序回库覆盖不等式。共享表达按所选 K 恢复各自的分配域和箱池下界。
批次—订单匹配检查生成可独立核对的Hall亏缺证书；累计前缀需求还提供必要箱池下界。
构模前有证书的K用选择变量等于0替代，其余K仍装入同一个统一MILP。
`batch_count_candidates` 保留完整输入域，`screened_batch_counts` 保存不可行证书；
通过检查不代表该K可行，不使用ALNS方案或外部目标下界筛选。

默认调用 `solve_exact(problem)` 时，同一前置仓的二级车辆用任务路径表示。相邻任务可以留在同一趟，也可以回仓、周转后再出发。路径起点数决定车辆数。用车费、趟次费、里程、工时和载荷均按实际路线计算。Gurobi 在统一模型内决定所有路径。

`info.solver_config.formulation_options.fleet_paths` 记录是否使用任务路径。默认保留通用配置中的 `compact_e2=True`，区分实际表达时须同时查看 `fleet_paths`。
用 `fleet_paths=False` 可复现原来的车辆趟次表达。未显式设置 `fleet_paths` 时，指定 `milp_options["formulation"]` 为 `compact` 或 `expanded`，或关闭 `vehicle_symmetry`，也会使用车辆趟次表达。其中 `vehicle_symmetry=True` 按每辆同型车首趟首任务编号排序。底层诊断接口 `model.build_model` 沿用原默认值，需显式传入 `fleet_paths=True` 来构造任务路径。
拼接固定 K 的模型块时，仅省略已由变量本身保证的零界行，非零上下界仍和选择变量相乘。所有可行 K 共用一次 Gurobi 优化和一个总时限。

```python
from models.routing.model_5.exact import solve_exact

result = solve_exact(problem, time_limit=300, seed=42, milp_options={"threads": 1})
assert result["info"]["solver_config"]["formulation_options"]["fleet_paths"]
```

`experiments/runs/probe_model5_physical_bounds.py` 对原输入完整允许域执行冷启动对照，
记录建模时间、优化时间、下界和求解器首次整数解事件；只对最终解进行独立业务和两周期审计。
驱动的回调只记录事件，不生成解、割或提示；正式求解入口仍直接调用无回调的 `optimize()`。

不使用回调生成割、列生成、Benders、域树或独立的精确 K 调度。
已退役算法及其专用测试/驱动见[研究归档](../../../../archive/exact_research_20261019/README.md)。
重编号前的配置与数学表达见[直接 Gurobi](../../../../archive/docs/pre_renumbering_20261113/exact_milp_comparison.md)和
[统一批次数 MILP](../../../../archive/docs/pre_renumbering_20261113/unified_batch_count_milp.md)。

## 大规模 M5 的路径下界

`solve_exact` 和 `model.build_model` 共用 `routing_cuts`。默认值 `None` 在共享日历、`physical_time`、至少 50 单且 `2 * floor < total` 时启用。这里的 floor 取输入的箱池下限、单笔最大箱数和时窗强制占用峰值三者的最大值。达到该箱量需要至少三次装载。50 单是基于当前算例规模选择的性能开关。开启时仍保留全部允许的批次数，由 Gurobi 选择实际箱量和批次。

可在共享日历下显式传入 `routing_cuts=True` 或 `False` 作对照。新增行以 `Lazy=-1` 登记为静态用户割，Gurobi 负责挑选。入口只调用一次 `optimize()`，不读取外部方案，不使用自定义回调。查看 `info.solver_config.formulation_options.routing_cuts` 判断是否启用。启用时 `info.routing_cut_counts` 记录构造的两类候选行数，实际加入松弛的行数由求解器决定。见[推导及边界](../../../../docs/model5_fleet_paths.md#箱池与路径的有效不等式)。

## 箱池时序和日历初值

[stock_timing.py](stock_timing.py) 把各批累计领箱量、最早回库和洗净时刻与下一次装载关联。只要库存缺口必须靠上一批填补，批次之间就要留足从截点到回库、卸箱和洗净所需的时间。库存充足时仍允许延后清洗和跨批回收。见[推导](../../../../docs/model5_fleet_paths.md#各批装载时的可用库存)。

[calendar_start.py](calendar_start.py) 根据当前输入生成一份候选日历。它复用二级装车、路线模拟和费用复算函数，不读取历史结果、不调用 ALNS 求解入口。候选方案必须通过独立审计和两周期回放。仅将候选的批次、箱量、任务、时刻和线路写入 Gurobi 的部分 MIP Start。所有变量界、目标及批次数域保持原样，Gurobi 可以完全替换初值。

- `stock_timing=None` 时，在已经启用路径用户割且至少 50 单时自动开启。底层 `model.build_model` 支持同名参数。
- `calendar_start=None` 时，在时序强化开启且至少 50 单时自动尝试。日常单例可用 `--m5-cold-start` 或 `calendar_start=False` 关闭初值。正式批量对比 `experiments.runs.run_current_benchmark` 保留冷启动。
- 两个参数均可显式传布尔值。启用时需要共享日历。初值生成的目标预算为剩余时间的 15%，50 至 100 单最多 3 秒，其他规模最多 1 秒，计入建模与初始化时间。无可用候选时继续冷启动。
- `info.solver_config.formulation_options` 记录实际开关。启用初始化时，`info.calendar_start` 记录构造耗时、候选成本和提交情况。`mip_start_supplied` 表示已提交，是否接受应核对 Gurobi 日志。只公布 Gurobi 返回并通过审计的整数方案。

```python
# 保持相同的路径割和时序条件，分别考察冷启动和使用初值的效果。
cold = solve_exact(problem, time_limit=60, seed=42, shared_calendar=True,
                   stock_timing=True, calendar_start=False)
seeded = solve_exact(problem, time_limit=60, seed=42, shared_calendar=True,
                     stock_timing=True, calendar_start=True, verbose=True)
```

## 运输里程和箱池的联合下界

[transport_bounds.py](transport_bounds.py) 在同一个 Gurobi MILP 中加入连续辅助变量。一级车按距离分层计算必要的送货和回收里程。二级车按订单构造连续的线路松弛，限制客户服务时间、可用箱数和跨时段合趟。两部分与箱池规模共享权重。模型仍由原始线路计费，保留全部允许的批次数。见[约束推导与适用条件](../../../../docs/model5_fleet_paths.md#运输里程与箱池的联合下界)。

`solve_exact` 和 `model.build_model` 接受 `transport_bounds`。

- 默认 `None` 在共享日历、路径割和库存时序都启用时考虑开启。`solve_exact` 还要求日历初值开关打开，显式冷启动默认保留原模型。只构模的 `model.build_model` 没有初值开关。自动规则还要求 50 至 100 单，箱量取值跨度不超过 128，至少三个有占用时刻证据的独立时段，各段订单箱量相差不超过一个箱子。这是控制模型规模和适用场景的经验选择，与算例名称无关。
- `False` 只关闭本组强化。`True` 要求共享日历，显式尝试加入联合下界。当时窗无法安全分组时只保留一级的箱量与距离下界。
- `info.solver_config.formulation_options.transport_bounds` 表示是否实际应用。`info.transport_bounds` 给出箱量下限、该箱量对应的一级里程下界、时段数和二级松弛所用的箱量区间。里程沿用原始数据单位。空的 `bands` 表示只加了一级下界。

```python
common = dict(seed=42, time_limit=60, shared_calendar=True, routing_cuts=True,
              stock_timing=True, calendar_start=True, verbose=True)
base = solve_exact(problem, transport_bounds=False, **common)
joint = solve_exact(problem, transport_bounds=True, **common)
```

比较初值时固定 `transport_bounds`，避免因联动默认设置改变模型。专门比较联合下界的冷启动实验可将上面两个调用的 `calendar_start` 同时设为 `False`，并保持两边各自显式的 `transport_bounds`。正式论文入口未指定该增强时继续使用原冷启动模型。

## 二级送取时窗与初值合趟

启用联合下界且能安全划分时段时，`van_windows.py` 对每个仓内的邻近订单组同时检查送货、取箱和全程三个时间跨度。对 2 至 5 个订单的组再检查单段可行顺序。单组超过 100000 个候选前缀时跳过该组的单段推断。两个箱量区间复用检查结果。新增行沿用原有连续变量，推导见[车辆路径模型](../../../../docs/model5_fleet_paths.md#二级送取时窗的组合约束)。

开启 `calendar_start` 且有 50 至 100 单时，先保留原日历候选，再对每仓每个送货波次中至多 12 单的组尝试按节省里程合趟。[van_savings.py](van_savings.py) 对四单和五单各抽取若干送取顺序，按出发准备时刻、最晚可用时刻、完成时刻和里程筛选候选。仓库供货、车辆周转、容量、日历可行性和两周期回放均通过后才提交部分 Start。整个初值环节仍共用剩余时间的 15% 和 1 秒中较小的预算。正式 MILP 的每趟订单数、跨波次配送和批次数域不受这些候选限制。

## 多段里程、载重和车辆周转

[van_segments.py](van_segments.py) 在已有二级连续投影中添加普通线性行。每个仓、每个独立时段对选取的 3 至 5 单邻域生成多段里程不等式。每段可以只送货、只取箱或同时送取。同一组的任务允许分散到多趟车，也允许被其他订单打断。条件系数只在本次建模的两个箱量区间间复用。对跨时段不停靠的车辆和同一时段多趟作业，另按可用车辆数校验行驶、服务和最短周转耗时。

这些行沿用 `transport_bounds` 的开关和适用条件。未增加变量或回调，不修改 Gurobi 参数、初值策略和费用系数。关闭 `transport_bounds` 会同时关闭此前的联合下界。若仅评价本次增量，应以此前已启用联合下界的版本对照。参见[多段里程推导](../../../../docs/model5_fleet_paths.md#多段里程载重和车辆周转)。

## 精简二级路径与短时求解

[fleet_paths.py](fleet_paths.py) 利用时间窗和非负耗时删去冗余指示约束。通过辅助标号限制每辆车的趟数，解码仍按实际直达弧和回仓弧计趟。[transport_bounds.py](transport_bounds.py) 在不涉及逐箱量访问条件的区间内部只保留一级里程下凸包折点。达到 50 单且箱量下限等于时段需求峰值时，将最低箱量单列一组。共同的计费目标、箱池整数域和完整批次数域保持不变。

共享日历入口支持 `gurobi_presolve=None`。默认情况下，订单数在 50 至 100 之间、预算不超过 60 秒、已提交经审计的初值、联合下界有至少三个分离时段和两个箱量区间时，设置 Gurobi 的 `Presolve=0`。其他情况保留求解器默认值。此选择来自短预算试验，对更长预算和冷启动不作外推。建模阶段的 `preprocessing` 仍按原设置工作。

指定 `gurobi_presolve=-1` 恢复 Gurobi 自动选择。显式设置 `0`、`1`、`2` 可分别试验关闭、保守和积极预处理。这些显式选项仅用于共享日历，实际设置记录在 `info.solver_config.gurobi_presolve`。每次正式求解仅调用一次 Gurobi。

## 五单邻域与最低箱量区间

[van_segments.py](van_segments.py) 按服务时间、最短使用时间和途中载重逐步筛选至多十个送取事件。未完整计算的邻域不产生多段里程下界。其余时窗、车辆周转和容量限制仍保留。局部下界与初值使用各自的路线候选。完整模型对每趟实际服务的订单数不额外设限。

[transport_bounds.py](transport_bounds.py) 在最低箱量所在区间补充三单与四单组合，优先检查回仓代价高、彼此距离短的订单。每个时段各自选组，允许同一单的送货和取箱分属不同车趟。该强化沿用 `transport_bounds`，没有增加变量、求解器调用或回调。

## 跨时段初值与两级占箱

[wave_choices.py](wave_choices.py) 在每个送货波次比较多种一级车顺序和二级车最迟回仓时刻。每个波次有单车布局、每仓每波至多 12 单且总量为 50 至 100 单时，尝试保留多个后续装车时刻和里程费用组合。最大组超过 7 单时保留至多 6 种中间状态，其他情况至多 16 种。生成发车安排后再按实际费用评价。

[van_links.py](van_links.py) 尝试同仓车趟之间移动送货或取箱任务。若后一个波次的车趟只剩取箱任务，可尝试交给较早的车趟接着跑。载有早期空箱的车需给中间批次留下足够库存。只对初始安排中没有复用二级车的仓尝试这些调整，候选按完整日历重新计算。超时或未通过检查时保留已审计的方案。

联合下界在低箱量区间扣除只能送或只能取的路径段。在有两个区间、50 至 100 单、至多 8 个分离时段、6 个前置仓、129 个整数箱量时，高箱量区间另用同一组占箱量检验一级车能否少访问。辅助变量均连续。见[两级占箱推导](../../../../docs/model5_fleet_paths.md#两级运输共用占箱记录)。

## 二级车路径连续性与整时段里程约束

[van_chains.py](van_chains.py) 在已有的 `transport_bounds` 内按仓和时段添加两组必要条件。每组包含该仓在该时段的全部订单。

- 对 6 至 10 单的组，在最低箱量所在区间为订单间直达弧记录离开时刻之和。8 至 10 单时，较高箱量区间也使用时钟。每个订单都需要两次服务。若送取紧邻，则同段还必须留出最短使用时间。分趟时允许分别完成。
- 对 6 或 7 单的组，两个箱量区间都使用时间窗和送取先后关系计算局部里程系数。若即使采用最乐观的到达时刻也无法在一段内完成，至少需要两段。每个集合只保留几个里程支撑式，无需将各条候选路径写成二元变量。

以上规模是生成约束的开销控制条件，不限制实际车辆服务单数。原有批次数域、费用、初值、求解器参数和 Gurobi 调用次数保持不变。详见[时钟与里程下界推导](../../../../docs/model5_fleet_paths.md#二级车时钟与整时段里程下界)。

## 末次取箱、返仓截止与一级回收

[return_windows.py](return_windows.py) 把订单释放、两级送达、最短用箱、取箱返仓、一级回库及清洗折算为服务时窗。共享日历用它收紧真实任务变量并删去无可行时间的弧。运输下界在原始时钟上使用同一推导。最后取箱后，车辆仍可能继续送货。每个取箱任务都关联整趟卸箱完成时刻。

共享日历为每仓每批设置一个连续量，记录该批最晚返仓时刻相对仓库最早可返时刻的余量。它同时受批次截止和一级车在仓库的实际取箱服务时刻限制。运输下界还利用箱量区间上限，判别哪些波次必须有本波结束的车趟。详见[约束与可行性证明](../../../../docs/model5_fleet_paths.md#末次取箱与回收截止)。

这一版将时钟弧和送取配对共用的拆分次数合并，复用跨时段只送、只取的端点量，并精简邻域里程系数。若按最重订单估出的载重上限仍可行，就省去该仓单独的货物流变量。精确求解仍由 Gurobi 在完整模型上进行一次优化。

## 箱量门槛与两级运输联合下界

[stock_envelope.py](stock_envelope.py) 在既有箱量区间内按仓、占箱时刻和方向建立连续变量，记录提前配送或延迟洗净达到各个箱数门槛的程度。二级车进出局部订单集合的次数、一级车跨越仓库集合的次数同时使用这些变量。同一时刻各仓能达到的门槛数还受实际可用箱数限制。

沿用两段共享箱量的启用条件，并将新表限制在总箱数不超过 128 的实例。只保留相邻波次和跨段车辆会用到的门槛。建模不固定任何箱数，不引入整数变量、额外求解或回调。详见[推导与适用范围](../../../../docs/model5_fleet_paths.md#箱量门槛与两级运输联合下界)。

## 最低箱量的二级车趟衔接

[van_covers.py](van_covers.py) 在使用共享箱量表的两个区间内，利用两个相邻占箱时刻的余量限制跨波次送取。当前波用满箱池、下一波仅余一箱时，已有下一波货物的跨波车趟只能先在本波单独取一箱。模型同时检查这次取箱之前能否完成洗净、一级配送和二级出车准备。

当同一车趟既携箱跨波又在下一波送货时，只有出仓后单独取一箱的情形允许两端共用一箱。对每仓每波的四至七单，按已服务任务、末任务和至多三档前缀里程分组，分别保留最早完成、最早可取和里程下界。只有一个取箱任务的片段允许在另一个客户送货后离开，剩余里程按实际出口计价。只增加连续量与线性约束，完整日历、车辆路径与求解入口保持不变。详见[推导与适用范围](../../../../docs/model5_fleet_paths.md#最低箱量的二级车趟衔接)。

## 最低箱量的跨波来源与末波路径

[transport_bounds.py](transport_bounds.py) 限制带送货任务进入下一波的车趟，追溯其已装出的货物或未洗净的回收箱，排除跨过已占满波次的虚假来源。[van_covers.py](van_covers.py) 按更早和更晚客户的有向距离补充三档端点费用。末波某仓有八至十单时，对离仓最远的八单增加一条分段里程约束。[van_chains.py](van_chains.py) 分块生成八单覆盖表，控制临时内存。以上约束沿用既有连续投影，完整模型仍由 Gurobi 一次求解。详见[推导与适用范围](../../../../docs/model5_fleet_paths.md#最低箱量的跨波来源与末波路径)。
