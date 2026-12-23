# 实验入口

第八阶段 [V14 三进程全量验收](../output/experiments/m6_v14_fair_20261219/README.md)保持数学模型、6 秒总预算和 3 秒运费上限不变。[运行入口](joint_assignment/run_v14.py)在同一批中独立启动三种方法。[搜索实现](joint_assignment/v14_search.py)在满箱池纯运费构造中按实际路线费用提前排除劣解，并将原导出预留的 0.15 秒仅用于末轮调度。

[主验收复核](joint_assignment/audit_v14.py)检查全部原始事件、阶段预算、候选与费用。[等待试验](joint_assignment/v14_pressure.py)对 14 组历史任务独立复测，见[额外等待报告](../output/experiments/m6_v14_load_20261219/README.md)。[冻结判断](joint_assignment/report_v14.py)比较两份已复核记录。[绘图程序](joint_assignment/plot_v14.py)输出节省率和三组重点任务的计时图。[测试](../tests/routing/test_v14.py)覆盖平价筛选、车队状态隔离、截止时刻和异常记录。

## V13 实验

第八阶段 [V13 三进程复验](../output/experiments/m6_v13_reclaim_20261219/README.md)使用[复验入口](joint_assignment/v13_reclaim.py)重跑全部 1,260 组的正序和逆序。[调度搜索](joint_assignment/v13_search.py)为跨仓配对和末轮调度分别留出时间，按所有保留排程优化后的总成本决选。复验版仅在本次求解内复用完全相同的时刻表，提前释放重复排程的末轮预留。[首版入口](joint_assignment/run_v13.py)和[首版结果](../output/experiments/m6_v13_fair_20261219/README.md)独立保留。

[复核程序](joint_assignment/audit_v13.py)校验三种方法的逐批启动、各阶段截止时刻、候选决选及车辆和库存记录。[绘图程序](joint_assignment/plot_v13.py)输出分层节省率与阶段耗时。[三进程复查](joint_assignment/v13_recheck.py)对两版出现截断的基础输入[重跑全部箱池档位](../output/experiments/m6_v13_recheck_20261219/README.md)。[额外等待试验](joint_assignment/v13_pressure.py)单列[历史异常的复测结果](../output/experiments/m6_v13_load_20261219/README.md)。复现命令见各自报告，边界检查见 [V13 测试](../tests/routing/test_v13.py)。

## V12 实验

第八阶段 [V12 三进程公平验收](../output/experiments/m6_v12_fair_20261218/README.md)将三种方法放在同批独立进程中，从原始输入重跑 1,260 组的正序和逆序。[运行程序](joint_assignment/run_v12.py)固定负载准入、启动、轮换和计时。[求解程序](joint_assignment/v12_search.py)将独立运费分仓及末轮调度计入同一预算。[复核程序](joint_assignment/audit_v12.py)核对每次运费决策、候选、库存、终解以及工作量。[绘图程序](joint_assignment/plot_v12.py)输出分层节省率和紧张运力 50 单耗时。

[额外等待试验](joint_assignment/v12_pressure.py)与[预留时间调整](joint_assignment/v12_reserve.py)针对 V11 的 6 组截断任务。[异常复验](joint_assignment/v12_recheck.py)独立重跑正式验收中的 13 组异常，比较候选分别优化再决选的影响。补测不覆盖主验收。复现和核对命令见各自报告及[测试](../tests/routing/test_v12.py)。

## V11 及此前实验

第八阶段 [V11 双候选分仓与同仓调度验收](../output/experiments/m6_joint_v11_acceptance_20261218/README.md)从头重跑 980 组联合优化的正序和逆序。[运行程序](joint_assignment/run_v11.py)在同一 6 秒内调用[联合搜索](joint_assignment/v11_search.py)、[备用分仓生成](joint_assignment/v11_proposal.py)与[配对和出发顺序优化](joint_assignment/v11_pairs.py)。[复核程序](joint_assignment/audit_v11.py)对照上一轮联合终解及先分仓终解，[分步图](../output/experiments/m6_joint_v11_acceptance_20261218/candidates.png)与[同仓调度图](../output/experiments/m6_joint_v11_acceptance_20261218/dispatch.png)由[绘图程序](joint_assignment/plot_v11.py)生成。

[候选预试验](../output/experiments/m6_joint_v11_20261218/README.md)和[构造暂停试验](../output/experiments/m6_v11_pressure_20261218/README.md)分开报告。[逐组派单程序](joint_assignment/guard_v11.py)在同预算下对 170 组做[负载复验](../output/experiments/m6_v11_guard_20261218/README.md)。[锁仓对照程序](joint_assignment/v11_control.py)给原先分仓方案加入相同的末轮调度优化，另见[对照敏感性分析](../output/experiments/m6_v11_locked_20261218/README.md)。

第八阶段 [跨规模、跨运力统一验收](../output/experiments/m6_joint_panel_20261218/README.md)覆盖 1,260 组开发算例，每轮分别检查固定最近仓、先分仓后调度和联合优化。[运行入口](joint_assignment/panel_acceptance.py)复用三个已验收分组的归档，其余 3,080 个任务按方向从头运行。[分仓与调度](joint_assignment/panel_search.py)共用 6 秒预算。[整体验收](joint_assignment/audit_panel_acceptance.py)从原始路线重建两轮配对、费用、负载与回归清单。[分组图](joint_assignment/plot_panel_acceptance.py)取两轮中较低的节省率。[计时复验](joint_assignment/recheck_panel_time.py)另跑 49 个波动任务，[单独报告](../output/experiments/m6_panel_retest_20261218/README.md)并保留正式成绩。

第八阶段 [20 单最近仓的五组回归修复](../output/experiments/m6_nearest_refine_20261218/README.md)保留上轮补解流程，再[联动生成送货和提前回收方案](joint_assignment/turnover_search.py)，在同一时钟内选择总成本较低的可行解。[运行程序](joint_assignment/nearest_refine.py)重跑普通运力 20 单固定最近仓的正逆序各 140 组。[复核程序](joint_assignment/audit_nearest_refine.py)同时对照本次重算的上一版、其归档终解与工作量，以及历史 V1 路线。

第八阶段 [20 单固定最近仓补解](../output/experiments/m6_nearest_recovery_20261218/README.md)覆盖普通运力下 35 份开发输入的全部四档箱池。[求解和三进程派单](joint_assignment/nearest_recovery.py)在同一组 6 秒内保留 V5 已得方案，缺少初解时从原 M6 构造候选，重新安排清洗库存和一级车辆停靠。[复核程序](joint_assignment/audit_nearest_recovery.py)独立回放 V5、各入选候选与终解，并在求解后核对 V1 历史记录。

第八阶段 [50 单运费分仓稳定性复验](../output/experiments/m6_freight_stable_20261218/README.md)保持 V10 联合算法和 V9 锁仓调度不变。[运费分仓](joint_assignment/stable_freight.py)用固定搜索配额替换按时间推进的构造和降温。[三进程入口](joint_assignment/run_stable_freight.py)独立运行正逆序各 70 次分仓和 280 次锁仓调度。[核验](joint_assignment/audit_stable_freight.py)区分 V10 的节省、新旧先分仓的费用变化和事后逐组取最低价的敏感性分析。[分档费用图](joint_assignment/plot_stable_freight.py)只比较两版先分仓后调度。

第八阶段 [V10 双候选分仓验收](../output/experiments/m6_joint_v10_20261217/README.md)继续使用 [fair_panel](joint_assignment/fair_panel.py) 的两轮独立运费分仓，在[三进程入口](joint_assignment/run_retained.py)中运行 [V10 联合优化](joint_assignment/retained_search.py)和原 V9 先分仓后调度。V10 首次排车时保留成本最低的两套不同分仓，分别改进调度，与同次求解的 V9 方案取优。[逐组复核](joint_assignment/audit_retained.py)同时对照当轮先分仓、上轮先分仓和上轮联合终解。[绘图入口](joint_assignment/plot_retained.py)展示原 7 组的改善过程和全量计时分布。

V10 的两次计时复验分别保存。[调整派单](joint_assignment/guard_retained.py)让 80% 箱池独占批次，[首次复验](../output/experiments/m6_joint_v10_guarded_20261217/README.md)仍有截断。[三进程复用计算](joint_assignment/run_cached.py)在[单次求解内](joint_assignment/cache_retained.py)复用二级路线和时间窗等计算。[复验检查](joint_assignment/audit_guard_retained.py)将[复验结果](../output/experiments/m6_joint_v10_cached_20261218/README.md)与原试验的候选、阶段快照、工作量和终解逐组对照。每次复验都从头运行正逆序共 560 次联合优化，沿用并重新核验原试验的先分仓对照。

第八阶段 [V9 同预算比较与逐组分析](../output/experiments/m6_fair_v9_20261217/README.md)在普通运力和多箱 50 单的 280 组上比较两种方法。[fair_panel](joint_assignment/fair_panel.py) 正逆序分别重算运费分仓。[run_fair](joint_assignment/run_fair.py) 对每个箱池档位全额计入分仓时间和工作量，运行 [V9 固定分仓调度](joint_assignment/locked_repair.py) 与原版 V9 联合搜索。[audit_fair](joint_assignment/audit_fair.py) 核对逐单归属、两周期可行性、成本与用时。[逐组回放](joint_assignment/probe_fair.py)和[两套候选分仓的补充计时试验](joint_assignment/check_shortlist.py)独立于正式成绩。

第八阶段 [V9 退步修复与负载控制](../output/experiments/m6_joint_repair_20261217/README.md)在 [V8 终解上继续搜索](joint_assignment/repair_search.py)，检查更深的补货方案、不同时窗的分仓及[跨仓换单后的重新配对](joint_assignment/repair_pairs.py)。[run_repair](joint_assignment/run_repair.py) 按负载派发 280 组联合优化任务，正逆序各一轮，持续过载时保留进度。[audit_repair](joint_assignment/audit_repair.py) 独立复核两周期可行性、成本、工作量和派单顺序。[候选深度诊断](joint_assignment/probe_repair.py)和[一级车辆时间线](joint_assignment/plot_repair.py)单独读取归档，供事后分析。

第八阶段 [V8 二级配对与出车顺序](../output/experiments/m6_joint_vans_20261217/README.md)沿用 V7 的分仓、一级车分路和分批回收候选。[run_vans](joint_assignment/run_vans.py) 在普通运力与多箱 50 单的 280 组开发输入上，按正逆两序分别运行联合优化和付费锁仓调度。[van_dispatch](joint_assignment/van_dispatch.py) 统一候选数，[van_queue](joint_assignment/van_queue.py) 调整同仓配对与车次，[van_screen](joint_assignment/van_screen.py) 筛选交接和洗箱时刻。[audit_vans](joint_assignment/audit_vans.py) 独立复验各阶段保留方案、两周期台账和终解指纹。

计时复核分开保存。[verify_van_timing](joint_assignment/verify_van_timing.py) 重跑全部异常及目标 6 组，[guarded_vans](joint_assignment/guarded_vans.py) 重新运行全部 280 组，按批记录启动前负载与等待。见[计时异常复核](../output/experiments/m6_vans_timing_20261217/README.md)和[全量独立验收](../output/experiments/m6_vans_guarded_20261217/README.md)。

第八阶段 [V7 一级运输、回收与同分仓调度](../output/experiments/m6_joint_routes_20261217/README.md)重点复核 37 组持续更贵的开发算例。用 [run_routes](joint_assignment/run_routes.py) 在 280 组上两次从头运行 [route_search](joint_assignment/route_search.py)，用 [probe_routes](joint_assignment/probe_routes.py) 检查先分仓也获得新增调度步骤后的结果。[audit_routes](joint_assignment/audit_routes.py) 独立校验各阶段保留的完整方案和洗箱台账。[guard_routes](joint_assignment/guard_routes.py) 单独检验计时余量，保留原始超时记录。

第八阶段[普通运力和多箱 180 组成本诊断](../output/experiments/m6_joint_gap_20261217/README.md)使用 [gap_panel](joint_assignment/gap_panel.py) 统一部分回收规则，重做 280 组对照。[run_gap](joint_assignment/run_gap.py) 和 [repeat_gap](joint_assignment/repeat_gap.py) 按逆序、正序分别运行 [V6 联合搜索](joint_assignment/gap_search.py)。[audit_gap](joint_assignment/audit_gap.py) 核验路线并[重建 V5 分仓筛选](joint_assignment/diagnose_gap.py)。[满箱池补充实验及剩余 37 组](../output/experiments/m6_joint_full_20261217/README.md)由 [run_full_load](joint_assignment/run_full_load.py) 执行，[audit_full_load](joint_assignment/audit_full_load.py) 按箱池档位汇总，未逐组择优。

第八阶段[整仓全取与部分回收](../output/experiments/m6_partial_20261217/README.md)使用 [compare_collection](joint_assignment/compare_collection.py) 在同样的 V5 三进程预算下交错求解 1,260 组联合优化任务。[audit_collection](joint_assignment/audit_collection.py) 复核两周期库存和成本，逐仓记录取箱前后的库存，并交叉验证两种回收规则。

第八阶段 [V5 三进程统一验收与冻结评估](../output/experiments/m6_strict_v5_acceptance_20261217/README.md)覆盖普通运力、紧张运力和多箱的 315 份开发输入。用 [acceptance_panel](joint_assignment/acceptance_panel.py) 核实输入并准备首阶段，用 [run_acceptance](joint_assignment/run_acceptance.py) 执行三策略四档两轮验收，用 [audit_acceptance](joint_assignment/audit_acceptance.py) 核对初解、终解、锁仓、库存和计时。原有 50 单紧张运力两策略沿用 V5 原入口，其他任务的适配见 [acceptance_search](joint_assignment/acceptance_search.py)。

M6 最终解稳定性实验使用 [compare_search](joint_assignment/compare_search.py) 同机交错运行 V4b 和 V5。用 [search_control_run](joint_assignment/search_control_run.py) 单独复验三进程 V5，再用 [audit_search](joint_assignment/audit_search.py) 核对严格两级交接、初解和终解、阶段成本及计时。[23 组历史负收益、复跑和复核命令](../output/experiments/m6_strict_v5_20261217/README.md)覆盖同一批 35 个 50 单开发例。

M6 初解稳定性对照从 [compare_stability](joint_assignment/compare_stability.py) 进入。[V4 初解构造](joint_assignment/stable_seed.py)按波次定额筛选，保留原有求解预算。[逐单回放](joint_assignment/audit_stability.py)同时核验初解和最终方案。[重复实验、逐对结果与复核命令](../output/experiments/m6_strict_v4_20261216/README.md)

最紧一级运力下的 50 单调度改进从 [compare_reuse](joint_assignment/compare_reuse.py) 进入。[调度器](joint_assignment/dispatch_v3.py)按波次重建补货与回收路线，[库存检查](joint_assignment/wash_schedule.py)联动装车和清洗。[开发集扩展](joint_assignment/development_reuse.py)沿用同一方法。[报告和复核命令](../output/experiments/m6_strict_v3_20261216/README.md)

M6 的调度改进实验从 [compare_dispatch](joint_assignment/compare_dispatch.py) 进入，首轮候选见 [dispatch_v2](joint_assignment/dispatch_v2.py)，紧张运力追加试验见 [capacity_dispatch](joint_assignment/capacity_dispatch.py)。[结果与复核命令](../output/experiments/m6_strict_v2_20261216/README.md)明确区分旧版同机复跑、锁定运费分仓和联合求解。

毕业设计的正式比较使用[严格异址两级网络方案](../docs/strict_two_echelon_v1.md)。先运行 [strict_inputs](joint_assignment/strict_inputs.py) 核对开发集，再用 [strict_experiment](joint_assignment/strict_experiment.py) 运行六模型，并以 [verify_strict](joint_assignment/verify_strict.py) 逐单验收。[复核和新建实验命令](../output/experiments/m6_strict_v1_20261216/README.md)按依赖顺序列出。早期同址脚本只用于复现历史。

| 任务 | 入口 |
| --- | --- |
| 当前六模型单例 | `main.py route --case S03 --model N` |
| 按规模或编号批量运行 | `experiments.runs.run_current_benchmark --models 3 4 5 6 --sizes small --solver alns --seconds 10` |
| 雅加达单期补测与三单联合选仓验证 | `experiments.joint_assignment.small` · [结果与复现](../output/experiments/joint_assignment_20261216/README.md) |
| M6 原生自由分仓与逐仓枚举对照 | `experiments.joint_assignment.verify_free` · [复验记录](../output/experiments/m6_free_assignment_20261216/README.md) |
| M6 自由分仓下界与箱池优化，7、20、50 单 | `experiments.joint_assignment.phase4` · `experiments.joint_assignment.verify_phase4` · [实验与复现](../output/experiments/m6_phase4_20261216/README.md) |
| M6 固定仓、先分仓与联合优化的同预算对照 | `experiments.joint_assignment.phase5` · `experiments.joint_assignment.verify_phase5` · [实验与复现](../output/experiments/m6_phase5_20261216/README.md) |
| M6 清洗时间、箱池上限、运输费率比和同址仓的敏感性 | `experiments.joint_assignment.phase6` · `experiments.joint_assignment.verify_phase6` · `experiments.joint_assignment.phase6_small` · [结果与临界点](../output/experiments/m6_phase6_20261216/README.md) |
| 纸箱与循环箱的持平单价、最低经济箱量和寿命 | `experiments.joint_assignment.phase7` · `experiments.joint_assignment.verify_phase7` · [包装经济性与复现步骤](../output/experiments/m6_phase7_20261216/README.md) |
| 第八阶段清洗、运价比和同址条件 | `experiments.joint_assignment.phase8_sensitivity` · `verify_phase8_sensitivity` · [配对结果、补充回放和复现](../output/experiments/m6_phase8_20261216/sensitivity/README.md) |
| 第八阶段分波、运力和箱池上限 | `experiments.joint_assignment.phase8_caps` · `verify_phase8_caps` · [四档结果、补充验证和复现](../output/experiments/m6_phase8_20261216/caps_final/README.md) |
| 第八阶段配对情景、多箱精确验证和开发集对照 | `experiments.joint_assignment.phase8_scenarios` · `phase8_exact` · `phase8_pilot` · `verify_phase8_pilot` · [假设与索引](../data/jakarta_v2_pairs/README.md) · [结果与复现命令](../output/experiments/m6_phase8_20261216/paired/README.md) |
| 第八阶段互斥抽样、输入核验和开发集试跑 | `tools.data.build_jakarta_v2` · `tools.audit.audit_jakarta_v2` · `experiments.joint_assignment.phase8_smoke` · [算例](../data/jakarta_v2/README.md) · [核验与复现](../output/experiments/m6_phase8_20261216/README.md) |
| 雅加达 M6 分次回收与紧箱池验证 | `experiments.analysis.jakarta_tight` · [报告](../output/experiments/jakarta_tight_20261214/report.md) |
| 雅加达 M5、M6 箱池与时限对照 | `experiments.runs.run_jakarta_pool` · `experiments.analysis.jakarta_pool` |
| 单批四模型经济对照 | `main.py compare-single-batch` |
| 固定箱池方案扫描 | `main.py compare --case S03 --model N`，N 为 1–4 |
| 当前算例 ALNS 诊断 | `experiments.runs.profile_alns_evaluation` |
| 模型 4 强化表达对照复现 | `experiments.runs.run_model4_network_trial` 读取冻结的 v1 算例 |
| 模型 5 路线库与精确求解研究 | `experiments/runs/` 中的 `model5_*` 与相关脚本 |

实验预算、种子和证明范围随结果保存。新实验默认从 `basetest` 读取算例编号对应的 CSV 表和规模配置。旧实验按原有配置与编号阅读和复跑。[基础算例](../data/basetest/README.md) · [旧脚本](../archive/experiments/pre_renumbering_20261113/README.md) · [历史结果](../output/history/pre_renumbering_20261113/README.md)

批跑包含 M6 时，可以向 `experiments.runs.run_current_benchmark` 传 `--m6-free-assignment`。该选项只影响 M6，随 `plan.json` 和复现包保存。默认仍固定分仓。对照两种分仓方式时分两次运行，使用不同输出目录。

批跑同时包含一次性包装（M1、M2）和循环箱（M3–M6）时，自动对齐到数据集营业窗口。只比较循环箱模型时可用 `--fixed-work-window` 指定相同窗口。此设置随 `--replay-bundle` 保存。模拟基准使用 08:00–21:00，雅加达使用 07:00 至次日 07:00。单独运行各模型仍保留原有作业边界。批跑在求解前校验费率哈希，并写入 `plan.json`。固定窗口仍允许 M5 优化批次数和分界，M6 仍按连续时间调度。

```sh
.venv/bin/python -m experiments.runs.run_current_benchmark --models 1 2 3 4 5 6 \
  --cases S01 --solver alns --seconds 5 --fixed-work-window
```

## 雅加达箱池规模与求解时限

[雅加达 720 次冷启动与 30 次补测的结果及成本分析](../output/experiments/jakarta_pool_20261214/report.md)

先在新的本地目录独立冷启动，再从原始清单复核每一份方案。默认用 6 个并行进程轮换 M5、M6 的启动顺序，共运行 15 个算例、3 个种子、4 个上限、2 个时限、2 个模型，合计 720 次。若只试跑一个算例，可在第一条命令后加 `--cases CS1_020 --seeds 42`。绘图脚本需要本机有可用中文字体。

```sh
.venv/bin/python -m experiments.runs.run_jakarta_pool \
  --caps 100 80 60 50 --budgets 5 20 --seeds 42 17 97 \
  --output output/current/jakarta_pool/raw
.venv/bin/python -m experiments.analysis.jakarta_pool output/current/jakarta_pool/raw \
  --output output/current/jakarta_pool/tables
.venv/bin/python -m experiments.analysis.plot_jakarta_pool output/current/jakarta_pool/tables/runs.csv \
  --seconds 20 --output output/current/jakarta_pool/tradeoff.png
```

20 单、11 箱的 30 次补测仅跑 20 秒，写入单独目录，保持四档对照的样本不变。

```sh
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 55 \
  --cases CS1_020 CS2_020 CS3_020 CS4_020 CS5_020 --seeds 42 17 97 \
  --output output/current/jakarta_pool/extra11
.venv/bin/python -m experiments.analysis.jakarta_pool output/current/jakarta_pool/extra11 \
  --output output/current/jakarta_pool/eleven_boxes
```

上限按订单数 Q 乘给定百分比向上取整。按实际方案的最大未洗净领用量核实最小实体箱数 N，统计日内复用箱次 Q−N、复用率 (Q−N)/Q 与每箱平均使用次数 Q/N。限时未找到方案的记录保留在可行解覆盖率分母中，成本字段为空。各组方案单独重放两个周期，复核时使用与运行清单中哈希匹配的源码和算例。程序保留原始输入和清单，不在每一组下重复拷贝源码。

`paired.csv` 给出同一算例、种子、上限和时限下的两模型对照。`summary.csv` 同时列出双方实际用箱数相等时的成本差异。`pool_effects.csv` 以同一模型的 100% 上限为参照。`fixed_panel.csv` 仅含该模型在所有上限和预算下均有解的算例与种子。`time_effects.csv` 分开比较求解覆盖率和已找到方案的成本变化。

`best_compatible.csv` 中的 `direct_*` 是在指定箱池上限下多次冷启动的最好结果。其余方案列还允许选用同一模型、算例和时限下从其他上限找到的方案，在目标上限下重新审计。该表用于查看已知成本上界，不能当成单次冷启动成绩。

## 分次回收与紧箱池对照

从项目根目录运行。前两组包含 20 单 11 箱和 50 单 30、25、40 箱，第三组为 20 单 12 箱参照。每档在同一算例和种子下分别冷启动 M5、M6，默认种子为 42、17、97。输出请用新的目录。

```sh
trial=output/current/jakarta_tight
original=output/experiments/jakarta_pool_20261214
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 55 \
  --cases CS1_020 CS2_020 CS3_020 CS4_020 CS5_020 --output "$trial/medium"
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 60 50 80 \
  --cases CS1_050 CS2_050 CS3_050 CS4_050 CS5_050 --output "$trial/large"
.venv/bin/python -m experiments.runs.run_jakarta_pool --budgets 20 --caps 60 \
  --cases CS1_020 CS2_020 CS3_020 CS4_020 CS5_020 --output "$trial/twelve"
.venv/bin/python -m experiments.analysis.jakarta_tight "$trial/medium" "$trial/large" \
  --reference "$original/runs.csv" "$original/eleven_boxes/runs.csv" \
  --intermediate output/experiments/jakarta_tight_20261214/intermediate.csv \
  --output "$trial/tables"
.venv/bin/python -m experiments.analysis.jakarta_tight "$trial/twelve" \
  --reference "$original/runs.csv" --output "$trial/tables/twelve_boxes"
.venv/bin/python -m experiments.analysis.plot_jakarta_tight "$trial/tables/paired.csv" \
  --output "$trial/tight.png"
```

分析程序重放新运行，按算例、订单数、种子、秒数和上限匹配已复核的原版 M6。可选参数 `--intermediate` 还可读入分次补箱已启用、连续缺箱修复尚未启用时的对照数据。M5 的费用只取本轮同预算运行。正降幅表示最终版 M6 更低。成本比较只计双方都有解的配对。逐时点的洗净入库、装车领用和剩余清洁库存见 `clean_events.csv`。

## 保存与复跑当前基准

`--replay-bundle` 让批跑从冻结的源码和输入执行，并在结果目录生成 `replay.zip`。包内含该批次的一份源码、所选算例、配置和成本依据，以及原始结果和审计。根目录的 `replay.json` 记录运行参数、Python 和依赖版本及逐文件 SHA-256。

```sh
.venv/bin/python -m experiments.runs.run_current_benchmark \
  --dataset data/jakarta --cases CS1_007 --models 1 6 --solver alns --seconds 1 \
  --replay-bundle --output output/current/benchmark/jakarta_cs1_replay

.venv/bin/python -m tools.data.benchmark_bundle output/current/benchmark/jakarta_cs1_replay/replay.zip \
  --restore output/current/benchmark/jakarta_cs1_restored --rerun
```

仅传 ZIP 路径可校验全部文件。加 `--restore` 会在校验通过后恢复到新目录，`--rerun` 用当前解释器执行恢复出的源码，结果写入 `rerun/`，原始结果见 `original/`。复跑时参考包内的依赖版本，精确求解所需的许可证按对应后端准备。带时限的搜索可能找到不同的可行方案，可对照两份 `summary.json` 的审计和证明状态。
