# 两级配送与循环容器路径优化

[50 单初解稳定性与限时复跑](output/experiments/m6_strict_v4_20261216/README.md)在紧张运力下比较 V3b 和 V4。每种方法用种子 42 在相同预算下跑两遍，分别核验初解、最终成本波动和联合优化收益。[最新交接](project/20261216-初解稳定性与阶段验收-handoff.md)

[50 单一级补货与清洗复用协同调度](output/experiments/m6_strict_v3_20261216/README.md)记录模型 6 在最紧一级运力、四档箱池下的同机新旧对照。主对照为五个 R01 算例，另列其余 30 个 50 单开发算例。[V3 交接](project/20261216-一级补货回流与清洗复用协同-handoff.md)

[紧张运力与锁仓调度改进](output/experiments/m6_strict_v2_20261216/README.md)在严格异址网络上单独复核 M6 的二级送取顺序、锁仓补货和洗净等待。旧版成绩、新版成绩与补充实验分别列示。[V2 交接](project/20261216-紧张运力与锁仓调度改进-handoff.md)

论文主实验采用[雅加达严格异址两级网络](data/jakarta_strict_v1/README.md)。105 个开发例中，每个前置仓都与总仓异址。满箱经前置仓送达，循环箱经同一前置仓返总仓清洗。M1 至 M6 共享同一地理网络。正式比较、负收益和未求得解的记录见[主实验报告](output/experiments/m6_strict_v1_20261216/README.md)、[实验方案](docs/strict_two_echelon_v1.md)与[交接](project/20261216-严格两级网络主实验-handoff.md)。原始同址网络和以下早期实验保留用于方法验证与对照。

| 模型 | 包装与分仓 | 调度规则 | 求解 |
| --- | --- | --- | --- |
| 1 | 一次性包装，固定分仓 | 单批纯配送 | MILP、ALNS |
| 2 | 一次性包装，自由分仓 | 单批纯配送 | MILP、ALNS |
| 3 | 循环箱，固定分仓 | 单批，各前置仓收齐后一次交接 | MILP、ALNS |
| 4 | 循环箱，自由分仓 | 单批，各前置仓收齐后一次交接 | MILP、ALNS |
| 5 | 循环箱，固定分仓 | 优化批次数、批次长度、截点、箱池及路线。原模型 8 | MILP、ALNS |
| 6 | 循环箱，默认固定分仓，可选顾客级自由分仓 | 无批次，两级多趟、分次回收、洗净后可当期复用。原模型 10 | HiGHS 或 Gurobi MILP、ALNS |

模型 3–6 默认由订单释放、顾客送取时间窗、行驶、交接及清洗顺序共同决定作业时间，箱子和车辆须在次日首单释放前复位。模型 5 同时优化首批装车、批次分界和批内回收截点，并按实际周转时刻记录末批结束。使用固定营业窗口可加 `--fixed-work-window`。复现历史日历时选择对应的归档配置。[基准数据与归档](data/basetest/README.md)

模拟基准 `basetest` 包含 27 个算例，小、中、大各 9 例，默认演示使用 S01。雅加达案例集包含 5 个枢纽各 7、20、50 单的嵌套样本，共 15 例，采用中国公开价格构造人民币成本情景。每个算例的六个模型读取同一份未分仓订单、网络和车队。固定分仓模型在加载时按最近前置仓分配顾客，自由分仓模型在求解时选择前置仓。[模拟基准](data/basetest/README.md) · [雅加达数据与成本依据](data/jakarta/README.md)

[自由分仓与日内复用实验](output/experiments/joint_assignment_20261216/README.md)复核了雅加达的 15 个配对算例。小规模验证在外层枚举分仓，内层调用固定仓 M6，比较先按运费选仓与联合优化。

[M6 自由分仓](docs/model6_no_batch.md)在一次 MILP 中联合选择顾客所属仓、两级路线、时刻和箱池。三单样本的 72 个求解点与逐仓枚举一致，见[联合模型复验](output/experiments/m6_free_assignment_20261216/README.md)。

[第四阶段实验](output/experiments/m6_phase4_20261216/README.md)比较了自由分仓下界和 ALNS 分次供货。七单的五个枢纽在两档箱池上限下均找到与下界吻合的方案。20 单和 50 单报告同预算结果及尚余的上下界差距。

[第五阶段实验](output/experiments/m6_phase5_20261216/README.md)为固定最近仓、先按运费选仓再调度、自由分仓联合优化各分配 6 秒。按订单规模和箱池上限分别报告相对两种基准的节省、改仓次数和预算分配敏感性。

[第六阶段敏感性分析](output/experiments/m6_phase6_20261216/README.md)考察清洗时长、箱池上限、两级运费比和同址前置仓如何改变联合优化相对先分仓的收益，并用三单精确解核对清洗时间与费率的临界点。

[第七阶段包装经济性](output/experiments/m6_phase7_20261216/README.md)按相同分仓规则比较一次性纸箱与循环箱。报告列出 7、20、50 单各档箱池的持平单价、最低经济箱量与折算使用期数，分列同预算结果和补充排程。

## 运行

从仓库根目录使用已配置的项目解释器运行。

```sh
# 模型 3 的 S01，按每期总成本求解
python main.py route --model 3 --solver exact --exact-time 60
# 模型 4 的 S01，自由分仓和集中交接
python main.py route --model 4 --solver alns --time 2
# 新模型 5（原模型 8），可变批次
python main.py route --model 5 --solver alns --time 2
# 新模型 6（原模型 10），无批次
python main.py route --model 6 --solver alns --time 2
# 检查 basetest 的 27 张算例表及 162 个算例与模型组合
python -m tools.audit.audit_current_benchmark
# 求解雅加达 CS1 枢纽的 7 单样本
python main.py route --case data/jakarta/small/CS1_007.csv --model 6 --solver alns --time 30
# 在候选仓之间调整顾客分配
python main.py route --case data/jakarta/small/CS4_007.csv --model 6 --free-assignment --solver alns --time 10
```

用 `--case S03` 选择算例表，用 `--model` 选择模型。`--case` 也接受算例的 CSV 路径。六个模型读取所选数据集的共享费率。`basetest` 的模拟运输费为 \(0.1D_1+0.05D_2\)，M1、M2 加当期纸箱费用 \(5Q\)，M3–M6 加箱池日使用费 \(5N\) 和清洗等费用 \(0.01Q\)。其中 \(Q\) 为配送箱次，\(N\) 为当期需要配置的实体循环箱数。[每期费用](docs/model3_cost_comparison.md) · [雅加达默认单期费率](data/jakarta/economic_single_period.json)

模型 1–4 的每期成本对照可用 `compare-single-batch`。当前基准使用共同的固定作业窗口，模型 3、4 按实际收齐时刻集中交接。[每期节省与损耗敏感性](docs/single_batch_comparison.md)

单次运行默认写入 `output/current/model_N/`。已冻结的旧实验按各自当时的输入、目标函数和模型编号解读。[结果索引](output/README.md) · [历史档案](output/history/pre_renumbering_20261113/README.md) · [文档导航](docs/README.md)
