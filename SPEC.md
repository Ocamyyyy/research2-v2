# 项目规范与研究说明

## 1. 项目目标

本项目服务于 2026 中国自动化大会 6 页英文会议论文的仿真实验，且只关注“星载可重构异构计算平台上的 hard/soft DAG 调度仿真”。当前工程目标是逐步实现并固化以下能力：

- hard RTA；
- hard 调度表初始化与运行时重规划；
- soft FPGA batch 的 hard-safe admission；
- soft CPU 候选动作生成；
- soft 在线调度策略 \(\Pi^S\)；
- 运行时状态机与执行轨迹记录；
- baseline 对比；
- 指标统计、实验自动化与论文图表生成。

## 2. 当前研究内容摘要

本项目研究星载可重构异构计算平台上的硬实时/软实时混合 DAG 任务运行时调度问题。平台由多个 CPU、多个 FPGA 可重构分区 RP，以及一个全局 FPGA 配置口 Rec 构成。CPU 支持可抢占执行；FPGA RP 上执行不可抢占；Rec 在同一时刻只能服务一个需要重构的 hard/soft FPGA 节点或 soft FPGA batch。

任务集合记为 \(\mathcal T=\mathcal T^H\cup\mathcal T^S\)。hard 任务采用 fixed-priority typed DAG 模型；soft 任务也采用 DAG 模型，但在运行时行为不同：soft CPU 节点机会式执行，soft FPGA 节点在满足 hard-safe admission 条件时组成 batch 执行。

离线阶段需要对 hard 任务进行路径级响应时间分析，并直接使用任务相对截止期 \(D_i^H\) 作为分析窗口。若某条路径 \(p\) 的响应时间上界不超过截止期，则得到任务级基础路径安全余量 \(\Delta_i^{base}(p)\)。运行时每个 hard job 在进入调度表时继承该余量模板，形成 job 级路径安全余量 \(\Delta_i^h(p,t)\)。

运行时 soft FPGA batch 接纳基于 hard 调度窗口和 job 级路径安全余量进行。系统需同时分析 batch 对 Rec 方向和目标 RP 方向的潜在推迟，并据此形成 hard-safe 候选集合 \(\mathcal C^{S,F}(t)\)。soft CPU 候选动作集合 \(\mathcal C^{S,C}(t)\) 由空闲 CPU 与 soft CPU ready 队列生成。

soft 在线调度策略记为 \(\Pi^S\)，其根据当前安全候选集合与运行时状态 \(\Sigma(t)\) 选择实际动作。运行时状态 \(\Sigma(t)\) 当前已经覆盖：hard 调度表、soft FPGA 调度表、soft job 集合、soft CPU/FPGA ready 队列、CPU/RP/Rec 占用状态、RP resident bitstream 状态，以及执行历史 trace。

补充说明：论文研究内容原始材料位于仓库根目录 `state machine.tex`。工程实现以本 `SPEC.md` 的同步设计为准；需要严格回看公式时，再对照论文原稿。

## 3. 项目构建进度

按论文章节与工程主线划分当前进度：

| 状态 | 模块 | 对应论文 |
| --- | --- | --- |
| ✅ | 基础设施：项目骨架、数据结构、平台模型 | §任务模型、§平台模型 |
| ✅ | workload 生成器（hard / soft / mixed） | — |
| ✅ | 论文导向 workload 生成器（`generate_experiment_mixed_task_set(...)`） | §实验设置 |
| ✅ | 离线 hard RTA（路径分析、干扰、阻塞、\(\Delta_i^{base}\)） | §硬实时任务可调度性分析 |
| ✅ | 初始 hard 调度表生成（`generate_static_hard_schedule(...)`） | §运行时状态初始化 |
| ✅ | 运行时初始化（`initialize_runtime(...)`） | §运行时状态初始化 |
| ✅ | Σ₁：调度表推进（`advance_schedule_stage(...)`，`F_exec`） | §状态转移规则 |
| ✅ | Σ₂：hard job renew（`renew_hard_jobs_stage(...)`，`F_renew`） | §状态转移规则 |
| ✅ | Σ₃：soft job 到达（`soft_job_arrival_stage(...)`，`F_arr^S`） | §状态转移规则 |
| ✅ | soft CPU 候选生成（`generate_soft_cpu_action_candidates(...)`） | §soft CPU 候选动作集合 |
| ✅ | hard-safe soft FPGA batch 候选生成（`generate_safe_soft_fpga_batch_candidates(...)`） | §基于 job 级路径安全余量的接纳集合 |
| ✅ | Static-Window baseline admission | §实验对比方法 |
| ✅ | soft 在线调度策略 Π^S 打分与选择（`select_soft_schedule_actions(...)`） | §在线动作选择策略 |
| ✅ | Σ₄：soft 动作提交——CPU / FPGA batch commit + hard replan | §状态转移规则 |
| ✅ | soft CPU 区间推进、完成传播与 `latest_valid_release_times` 更新 | §在线调度目标 |
| ✅ | runtime 全步进主链、trace 与 full-runtime inspection | §实验检查 |
| ✅ | Experiment 1 / RQ2：pilot、正式运行、恢复、聚合、绘图 | §实验结果 |
| ✅ | Experiment 2 / batching-efficiency：三方法 paired run、恢复、聚合、绘图 | §实验结果 |
| ✅ | Experiment 3 / hard-timing safety validation：三方法 paired run、硬安全指标、恢复、聚合、绘图 | §实验结果 |
| 🔲 | hard 重规划完整闭环（不可调度闭包、回滚等） | §硬实时任务可调度性分析 |
| 🟡 | baseline 扩展（FIFO-Safe、Non-batch Greedy Safe、Unsafe Greedy） | §实验对比方法 |
| 🔲 | 其他实验主题与最终论文结果固化 | §实验结果 |

### 已完成内容

#### 基础设施与数据结构

- 已建立 `src/`、`tests/`、`scripts/`、`results/` 等基本工程结构；
- `src/model.py` 已实现 `Node`、`Task`、`NodeInstance`、`Job`、`TaskStaticAnalysis`、`PathStaticAnalysis` 等核心模型；
- `src/platform.py` 已实现 CPU / RP / Rec 抽象与平台对象；
- `src/runtime_state.py` 已实现 `ActiveSoftJob`、`ExecutionRef`、`RuntimeState` 等运行时容器；
- `src/soft_schedule.py` 与 `src/hard_schedule.py` 已实现 soft / hard 调度条目、区间结构与调度表表示；
- 对应基础测试已具备。

#### 离线分析与静态规划

- `src/hard_rta.py` 已实现 hard DAG 的路径级响应时间分析、阻塞与干扰建模、\(\Delta_i^{base}(p)\) 计算；
- `src/hard_schedule.py` 已实现静态 hard schedule 生成，支持 `validation_mode="full"` 与 `validation_mode="remaining"`；
- 当前 `remaining` 校验已对齐运行时语义：未完成 hard CPU 节点只需保留“剩余区间”，不要求总长度等于原始全执行时间。

#### 运行时状态机

- `initialize_runtime(...)` 已完成 first hard job 初始化、soft 模板状态初始化与 `path_slack` 模板注入；
- `advance_schedule_stage(...)` 已完成 hard/soft 边界投影、soft completion 传播、resident bitstream 更新、soft job 清理；
- `renew_hard_jobs_stage(...)` 已完成 completed hard job 检测、下一周期释放与 future hard schedule 重建；
- `soft_job_arrival_stage(...)` 已完成周期性 soft arrival、容量控制与 source node 入队；
- `soft_schedule_selection_stage(...)` 已完成 soft CPU commit、soft FPGA batch commit 与提交后 hard replan；
- `soft_cpu_progress_stage(...)` 已完成区间 `[t,t+1)` 的 soft CPU 执行推进。

#### runtime 主链、trace 与 inspection

- `RuntimeSimulator.step()` 已成为完整仿真主链，固定顺序为：
  `advance_schedule_stage -> renew_hard_jobs_stage -> soft_job_arrival_stage -> soft selection/commit -> execution snapshot -> soft_cpu_progress_stage`
- `RuntimeStepResult` 已记录：当前时刻、下一时刻、是否发生 renew、选中的 soft CPU actions、选中的 soft FPGA batch、实际提交的 `SoftFPGABatch`、以及 `[t,t+1)` 执行快照；
- `src/runtime_trace.py` 已实现 `RuntimeTrace`，用于独立记录 hard CPU、hard FPGA、soft CPU、soft FPGA batch 与 Rec 的执行历史；
- trace 合并已按 `(resource_id, resource_kind)` 进行，避免不同资源类型但同数值 id 的错误并段；
- `scripts/inspect_full_runtime.py` 已提供 mixed 端到端运行时检查；
- `scripts/inspect_experiment_full_runtime.py` 已提供 paper workload 下的 full-runtime 检查，并默认观察到 `30` 个 completed hard jobs。

#### 论文导向 workload 与 Experiment 1

- `src/workload.py` 已新增 `ExperimentWorkloadConfig`、`ExperimentWorkloadMetadata`、`ExperimentWorkload` 与 `generate_experiment_mixed_task_set(...)`；
- 正式 workload 当前采用 timing-first 流程、bottleneck-based period 赋值、period-aware remapping、唯一 bitstream 约束与 `1 ms` 时间单位；
- 默认正式实验参数已经收敛为：`node_count_range=(5, 10)`，baseline node time 为截断正态 `mean=200 ms, std=100 ms, [20, 400]`；
- `src/metrics.py` 已实现 soft job 指标收集，并新增 `HardSafetyMetrics` 与 `HardSafetyMetricsCollector`，用于统一收集 hard deadline miss ratio、minimum residual path slack、maximum normalized path-slack consumption 与 maximum hard sink finish shift；
- `src/baselines.py` 与 `src/admission.py` 已支持 `Static-Window` 基线；
- `src/experiments/experiment1.py` 已实现 Experiment 1 的 pilot、正式运行、恢复、聚合与绘图；`scripts/experiment1_plot.py` 额外提供独立论文主图入口，只读取各点 `valid_results.csv` 重新计算动态 Student's t 95% CI，生成 2×3 的 soft performance 主图到 `plots/experiment/`，且不重跑仿真、不覆盖 `results/experiment1/test3` 内任何结果；
- `src/experiments/tightness.py` 已实现 hard tightness 指标、tight/medium/loose 分类与 frozen thresholds 读写。
- `src/baselines.py` 已扩展 `SchedulingMethod.NO_BATCH_SAFE`、`SchedulingMethod.GREEDY_MAX_BATCH` 与 `method_uses_hard_replanning(...)`；
- `src/admission.py` 已新增 `generate_no_batch_safe_soft_fpga_batch_candidates(...)`，用于在 hard-safe candidate 集合层面约束 `No-Batch Safe` 只能提交 `batch_size == 1`；
- `src/runtime_state.py` 已新增 `soft_fpga_enqueue_times` ledger；`src/runtime.py` 已新增 `submitted_fpga_instance_wait_times` 与 `get_minimum_active_hard_path_slack(...)`，用于 Experiment 2 的结构化运行时观测；
- `src/experiments/experiment2.py` 与 `scripts/run_experiment2.py` 已实现 Experiment 2 的正式运行、paired comparison、断点恢复、聚合、绘图与 `plot-only` 重绘；当前 Experiment 2 图像输出格式为 `.png`，并支持在提高 `VALID_SAMPLE_TARGET` 后按追加模式继续采样而不重跑已完成 attempts。`scripts/experiment2_plot.py` 额外提供独立论文主图入口，只读取根目录 `summary.csv` 生成 Experiment 2 正文图并输出到 `plots/experiment/`，不运行仿真、不修改 `src/experiments/experiment2.py`、不覆盖 `results/experiment2/test3/figures/`；
- `src/experiments/experiment3.py` 与 `scripts/run_experiment3.py` 已实现 Experiment 3 的正式运行、append-only attempts、method-level 恢复、point-level `valid_attempts.csv` 重建、root 聚合、`plot-only` 重绘与增量增加实验点；正式输出聚焦 hard timing safety summary、slack utilization 与 controlled hard delay / slack-enabled admission 三类结果。`scripts/experiment3_plot.py` 额外提供独立论文绘图入口，只读取根目录 `summary.csv` / `manifest.json` / `summary_metadata.json` 重新生成 Experiment 3 正文图与 metadata，不运行仿真、不调用 `run_experiment3()`、不修改 `src/experiments/experiment3.py`、不覆盖 `results/experiment3/test1` 下原始图表与数据。
- 当前 Experiment 2 进一步支持可配置的 hard tightness 接纳模式：`separated` 模式按指定 level 建点，`all-valid` 模式将所有通过 hard RTA 且无 theory violation 的 tightness level 合并到 `all_levels` 目录标签下；两种模式都保持 paired workload、公平性约束与断点续跑语义不变。
- 当前 Experiment 2 还支持一次选择多个 `separated` 主 tightness levels（如 `tight + medium` 或 `tight + medium + loose`）联合运行；绘图会按 tightness 分目录输出，并在多 level 场景下额外生成类似 Experiment 1 的 combined figures。
- 当 Experiment 2 选择多个 `separated` 主 tightness levels 时，除了保留各 level 自身统计与图表外，还会额外对所选 levels 做 pooled aggregation，并在根 `figures/` 下输出“合成结果图”；其中 `tight + medium + loose` 的 pooled 主图语义上对应于 `all-valid` 风格的整体图，只是样本组织方式仍来自 separated runs 后的合成。
- Experiment 2 的重配置效率主指标已更新为 `reconfiguration_time_per_submitted_fpga_instance = total_soft_reconfiguration_time / submitted_soft_fpga_instance_count`；旧的 `reconfiguration_time_per_completed_soft_job` 不再作为正式输出指标。
- Experiment 1 与 Experiment 2 现共享动态 Student’s t summary helper；置信区间随实际 `sample_count` 自动切换 `df` 与 `t_critical_95`，不再固定使用 `df=29`。
- `src/policy.py` 当前已完成一轮 feature-scaling 修订：CPU 与 FPGA 的 AoI gain 在各自当前 candidate set 内独立归一化到 `[0,1]`；FPGA queue gain 仅反映 ready-queue backlog、不再乘以 `batch_size`；FPGA progress gain 改为 `node_progress_fraction * log1p(batch_size) / log1p(B_max)` 的凹函数形式，用于削弱对最大 batch 的重复线性奖励；本轮仍刻意保留 `Proposed` 的 max-batch-first tie-break 不变，便于将“评分特征缩放变化”和“tie-break 变化”分开评估。

#### 诊断与失败复现工具链

- `src/runtime.py` 已提供 `PathSlackUpdateRecord`、`HardPathSlackFailureDiagnostics`、`HardPathSlackReplanError`；
- `src/admission.py` 已提供 `SoftFPGAAdmissionPathDiagnostic`、`SoftFPGAAdmissionCandidateDiagnostic` 与 `analyze_soft_fpga_batch_candidate_admission(...)`；
- `src/runtime_debug.py` 已提供 `old schedule` / `replan-only` / `soft+replan` 三分支 counterfactual 比较；
- `scripts/reproduce_admission_failure.py` 已提供离线失败复现入口。
- `scripts/benchmark_replanning_overhead.py` 已提供 renew-triggered 与 soft-batch-triggered hard replanning 开销测量脚本，可自动搜索一个既发生 hard renew replan 又发生 soft FPGA batch replan 的正式 mixed workload，并输出 wall-clock 统计。

### 当前待完成内容

1. 补齐 hard 重规划完整闭环：包括不可调度闭包处理、完整回滚或更强的一致性保障。
2. 将其余 baseline 收敛为与当前论文主线兼容的正式实验入口。
3. 完成 Experiment 3 正式 6 个点的全量结果采样与论文图表固化。
4. 基于 Experiment 1/2/3 正式结果完成 CAC 2026 论文图表、文字结论与威胁分析固化。

## 4. 实验计划
### 正式工作负载约束

1. 单次生成器调用只产生一个可复现 mixed task set，不内部做重复试采样、hard RTA 过滤、样本聚合或画图。
2. baseline 对比必须共享同一个生成样本。
3. hard 与 soft load level 表示逐任务采样区间，不是整套任务集总利用率的直接约束。
4. 正式负载定义采用 bottleneck-load：
   `W_i = max{ L_i, C_i^C / m_C, max_q C_{i,q}^F, C_i^{Rec} }`，
   `T_i = ceil(W_i / u_i)`。
5. `aggregate_work_ratio = sum(node occupancy) / period` 只作为描述性统计量，不得当作论文正式负载。
6. 不同 FPGA task-node 必须使用不同 bitstream；只有同一 task-node 的不同 job 实例自然复用 bitstream。
7. 论文实验时间单位固定为 `1 ms`。
8. 当前正式 soft per-task load ranges 为 `[0.40,0.55]`、`[0.55,0.70]`、`[0.70,0.85]`、`[0.85,1.00]`。

### Tightness 分组

1. 分组依据为 `delta_base(path) / deadline`。
2. 对每个 fully schedulable hard task set，计算 `lambda_min`、`lambda_p10`、`lambda_mean`。
3. 正式分组仅由 `lambda_p10` 决定。
4. `lambda_p10` 使用 nearest-rank percentile。
5. frozen thresholds 来自 pilot 数据：
   `tight_upper = Q33(lambda_p10)`，
   `medium_upper = Q67(lambda_p10)`。
6. paper run 禁止静默回退到旧占位阈值 `0.10 / 0.25`。

### Experiment 1 / RQ2

研究问题：
`利用 hard path slack 是否提升 soft workload throughput？`

当前正式实验已经固定为：

1. 工作负载统一由 `generate_experiment_mixed_task_set(...)` 生成；
2. 对比方法为 `Proposed` 与 `Static-Window`，且二者除 soft FPGA admission 规则外必须共享完全相同的 `TaskSet`、timing、period、deadline、phase、priority、mapping、初始 `rp_state` 与仿真时长；
3. 点设计为 `4 soft-load x 3 hard-tightness x 2 methods`；
4. 每个 `(soft load, tightness)` 点收集 `30` 个 valid samples；
5. 单个 valid sample 的仿真时长为 `20 * max(T_i^H)`；
6. 结果目录采用 `results/experiment1/test1/soft_loadK/{tight,medium,loose}/attemptN/`；
7. 运行前必须先通过 `python scripts/run_experiment1.py --pilot` 生成并冻结 tightness thresholds。
8. 论文正文使用的 Experiment 1 主图由 `python scripts/experiment1_plot.py` 独立生成：默认从 `results/experiment1/test3/soft_loadK/{tight,medium,loose}/valid_results.csv` 读取 12 个正式点，按 `Tight | Medium | Loose` 列顺序绘制 “drop ratio(%) / mean response time(s)” 2×3 主图，并输出到 `plots/experiment/`；`Static-Window` 与 `Proposed` 固定使用 `RGB(223,122,94)` 和 `RGB(60,64,91)`；L4 improvement annotation 必须始终位于各自子图内部，优先放在两个 L4 均值之间，必要时移到上下安全区，使用 `ha="right"`、`clip_on=True` 和白色半透明底框避免越界及与 error bar 重叠；同一脚本输出的 `experiment1_soft_performance_main.txt` 除 load-level 说明和 sample count 外，还必须记录 12 个点的 drop-ratio / mean-response-time 均值与 95% CI；该脚本不得调用仿真流程、不得依赖旧 `summary.json`、不得修改任何 `results/experiment1/test3` 原始结果。

### Experiment 1 指标集合

- 核心指标：`soft_throughput`、`soft_job_completion_ratio`、`soft_job_drop_ratio`、`mean_soft_job_response_time`
- 诊断指标：`pending_soft_job_ratio`、`median_soft_job_response_time`、`p95_soft_job_response_time`、`submitted_soft_fpga_batch_count`、`slack_enabled_batch_count`、`slack_enabled_batch_ratio`

### Experiment 2 / batching-efficiency

研究问题：
`FPGA batching 与在线选择策略能否提高 soft workload 的执行效率并降低 soft job 延迟？`

当前正式实验已经固定为：

1. 主实验点为 `4 soft-load x 1 hard-tightness(medium) x 3 methods`；
2. 三种方法固定为 `No-Batch Safe`、`Greedy Max-Batch`、`Proposed`；
3. 每个实验点默认收集 `30` 个 valid samples，并复用 Experiment 1 的随机种子规则、仿真时长规则、frozen tightness thresholds 与断点恢复机制；
4. 同一个 valid sample 中，三种方法必须共享完全相同的 workload、hard RTA、初始 `rp_state`、policy weights 与 simulation horizon；
5. 若任一方法发生 theory violation，则整个 paired attempt 作废，不允许只保留其余两种方法；
6. 默认输出目录为 `results/experiment2/test1/`，并支持 `plot-only` 与 `--sensitivity`。
7. Experiment 2 的 hard tightness 接纳模式需要可配置：既支持 `separated` 模式下仅接受特定 tightness level，也支持 `all-valid` 模式下将所有通过 hard RTA 且无 theory violation 的 tightness level 合并为同一实验点；
8. `separated` 模式下主实验默认仍使用 `medium`，敏感性实验保持在最高 soft-load 上分别考察 `tight` 与 `loose`；`all-valid` 模式下不再按 hard tightness 分层，结果目录标签统一为 `all_levels`。
9. `separated` 模式应支持一次选择多个主 tightness levels；此时不同 level 的 attempts 仍分别落在各自目录下，聚合结果统一写回根目录汇总文件，而 figures 需按 tightness 子目录拆分，并额外提供 combined-by-tightness 主图。
10. 对于多 `separated` levels，还应提供一组 pooled root figures：按每个 `soft_load` 将所选 levels 的 valid rows 合并后重新计算 mean / sample std / 95% CI，用于观察整体趋势。
11. 论文正文图可由 `python scripts/experiment2_plot.py` 独立生成：图 1 为仅 `medium` tightness 的 `mean_admitted_batch_size` grouped bar 图，且图例直接放置在图内，图 2 为仅 `medium` tightness 的 `1×2` 延迟图，左图绘制 `mean_soft_job_response_time` 柱状图，右图绘制 `mean_soft_fpga_queue_waiting_time` 折线图；新脚本只消费根目录 `summary.csv` 中 `sensitivity=False` 的正式汇总行，并统一将显示标签写为 `No-Batching / Max-Batch / Utility-Based`。

### Experiment 2 指标集合

- 主要性能指标：`soft_throughput`、`soft_job_completion_ratio`、`soft_job_drop_ratio`、`mean_soft_job_response_time`
- 效率与机制指标：`reconfiguration_time_per_submitted_fpga_instance`、`mean_admitted_batch_size`、`mean_soft_fpga_queue_waiting_time`
- 安全性指标：`hard_deadline_miss_ratio`、`minimum_residual_path_slack`、`theory_violation_count`
- Experiment 2 禁止输出：`slack_enabled_batch_ratio`
- Experiment 1 与 Experiment 2 的 95% CI 统一采用动态 Student’s t 区间：`df = sample_count - 1`，不再固定绑定 `df=29`；Experiment 2 的 `summary.csv` / `summary.json` 会显式记录 `degrees_of_freedom` 与 `t_critical_95` 便于审计。

### Experiment 3 / hard-timing safety validation

研究问题：
`在持续执行 soft workloads 时，path-slack-aware admission、hard schedule replanning 和 job-level path-slack accounting 是否始终保证 hard timing safety？`

当前正式实验已经固定为：

1. 方法固定为 `Hard-only`、`Static-Window`、`Proposed`；
2. `Hard-only` 与另外两种方法共享同一 hard workload、hard RTA、priority、phase、mapping、初始 RP state 与 simulation horizon，仅在传入 simulator 时将 `soft_tasks=[]`；
3. `Static-Window` 使用 `SchedulingMethod.STATIC_WINDOW + SAFE_RUNTIME_FALLBACK`；
4. `Proposed` 使用 `SchedulingMethod.PROPOSED + THEORY_FAIL_FAST`；
5. 实验点固定为 `2 soft-stress levels x 3 hard-tightness levels = 6 points`：
   `medium__tight`、`medium__medium`、`medium__loose`、`high__tight`、`high__medium`、`high__loose`；
6. 单个 valid sample 的仿真时长固定为 `50 * max(T_i^H)`；
7. 每个 point 默认收集 `30` 个 valid samples，并支持 append-only attempt、断点续跑、旧 point 保持不重跑与增量增加新 points；
8. 任一 `Proposed` run 出现 `HardPathSlackReplanError`、`AnalyticalAdmissionDeadlineViolation` 或 `ActualHardDeadlineMiss` 时，必须写出 theory-violation snapshot，当前 formal run 立即停止，不能继续静默采样补足样本。

### Experiment 3 指标集合

- hard safety 主指标：`hard_deadline_miss_ratio`、`minimum_residual_path_slack`、`maximum_normalized_path_slack_consumption`、`maximum_hard_sink_finish_shift`
- 机制指标：`submitted_soft_fpga_batch_count`、`slack_enabled_batch_count`、`slack_enabled_batch_ratio`
- 运行有效性指标：`theory_violation_count`
- Experiment 3 不输出 soft throughput / completion / response-time / reconfiguration / batch-size / FPGA queue waiting time 等 Experiment 2 性能指标。

### 其他实验主题排期

| 实验主题 | 当前状态 | 说明 |
| --- | --- | --- |
| Experiment 1 / RQ2：soft load × hard tightness | ✅ 已实现 | 当前论文主线 |
| Experiment 2 / batching-efficiency | ✅ 已实现 | `No-Batch Safe` / `Greedy Max-Batch` / `Proposed` |
| Experiment 3 / hard-timing safety validation | ✅ 已实现 | `Hard-only` / `Static-Window` / `Proposed` |
| 更丰富 baseline 对比 | 🟡 部分完成 | 已收敛为与论文主线直接相关的三方法 paired comparison |
| FPGA 重构开销变化 | 🔲 规划中 | 关注 batch 与 bitstream reuse 收益 |
| RP 数量变化 | 🔲 规划中 | 关注 admission 空间与并行性 |
| 目标函数消融 | 🔲 规划中 | 关注 AoI / progress / backlog / reuse 等项 |
| DAG 规模变化 | 🔲 规划中 | 关注扩展性与开销 |

## 5. 常见测试与检查指令

- 运行全部测试：`pytest`
- 运行 workload 相关测试：`pytest tests/test_workload.py`
- 运行 experiment workload 测试：`pytest tests/test_experiment_workload.py`
- 运行 hard RTA 相关测试：`pytest tests/test_hard_rta.py`
- 运行 hard schedule 相关测试：`pytest tests/test_hard_schedule.py`
- 运行 runtime 初始化与主链测试：`pytest tests/test_runtime.py`
- 运行 policy 评分与选择测试：`pytest tests/test_policy.py`
- 运行 runtime trace 测试：`pytest tests/test_runtime_trace.py`
- 运行 hard renew 相关测试：`pytest tests/test_hard_job_renew.py`
- 运行 soft arrival / progress / commit 相关测试：`pytest tests/test_soft_job_arrival.py`、`pytest tests/test_soft_cpu_progress.py`、`pytest tests/test_soft_schedule_commit.py`
- 运行 inspection script 相关测试：`pytest tests/test_inspection_scripts.py`
- 运行随机 workload 检查：`python scripts/inspect_workload.py`
- 运行 hard RTA 检查：`python scripts/inspect_hard_rta.py`
- 运行 hard-only runtime 初始化检查：`python scripts/inspect_hard_runtime_inital.py`
- 运行 mixed runtime 初始化检查：`python scripts/inspect_runtime_initial.py`
- 运行逐时刻 schedule advancement 检查：`python scripts/inspect_schedule_advancement.py`
- 运行 hard renew 检查：`python scripts/inspect_renew_hard_jobs.py`
- 运行 mixed full-runtime 检查：`python scripts/inspect_full_runtime.py`
- 运行 paper workload 检查：`python scripts/inspect_experiment_workload.py`
- 运行 paper workload 的 full-runtime 检查：`python scripts/inspect_experiment_full_runtime.py`
- 运行 Experiment 1 pilot：`python scripts/run_experiment1.py --pilot`
- 运行 Experiment 1 正式流程：`python scripts/run_experiment1.py`
- 只重画 Experiment 1 图表：`python scripts/run_experiment1.py --plot-only`
- 生成 Experiment 1 论文 2×3 主图：`python scripts/experiment1_plot.py`
- 指定输入/输出目录生成 Experiment 1 论文主图：`python scripts/experiment1_plot.py --results-dir results/experiment1/test3 --output-dir plots/experiment`
- 运行 Experiment 2 正式流程（默认 `separated + medium`）：`python scripts/run_experiment2.py`
- 运行 Experiment 2 并显式指定主 tightness level：`python scripts/run_experiment2.py --tightness-mode separated --main-tightness-level medium`
- 运行 Experiment 2 的其他单一 tightness level：`python scripts/run_experiment2.py --tightness-mode separated --main-tightness-level tight`、`python scripts/run_experiment2.py --tightness-mode separated --main-tightness-level loose`
- 一次运行 Experiment 2 的两个或三个主 tightness levels：`python scripts/run_experiment2.py --tightness-mode separated --main-tightness-level tight medium`、`python scripts/run_experiment2.py --tightness-mode separated --main-tightness-level tight medium loose`
- 对两个或三个 separated levels 运行后，根 `figures/` 下的主图为所选 levels 的 pooled 结果，`figures/<tightness>/` 下保留各 level 自身图，`*_by_tightness.png` 用于横向对照。
- 运行 Experiment 2 的 all-valid 合并模式：`python scripts/run_experiment2.py --tightness-mode all-valid`
- 只重画 Experiment 2 图表：`python scripts/run_experiment2.py --plot-only`
- 只重画 Experiment 2 的多 level 分离图表：`python scripts/run_experiment2.py --plot-only --tightness-mode separated --main-tightness-level tight medium`
- 只重画 Experiment 2 的 all-valid 图表：`python scripts/run_experiment2.py --plot-only --tightness-mode all-valid`
- 运行 Experiment 2 敏感性实验：`python scripts/run_experiment2.py --sensitivity`
- 生成 Experiment 2 论文正文图：`python scripts/experiment2_plot.py`
- 指定输入/输出目录生成 Experiment 2 论文正文图：`python scripts/experiment2_plot.py --results-dir results/experiment2/test3 --output-dir plots/experiment`
- 运行 Experiment 3 正式流程：`python scripts/run_experiment3.py`
- 只重画 Experiment 3 表格与图：`python scripts/run_experiment3.py --plot-only`
- 允许 Experiment 3 在 points 未收齐时先对已有完整 points 聚合绘图：`python scripts/run_experiment3.py --plot-only --allow-incomplete-plots`
- 测量一次 renew replan 与一次 soft-batch replan 的调度开销：`python scripts/benchmark_replanning_overhead.py`
- 生成 Experiment 3 论文正文图：`python scripts/experiment3_plot.py`
- 指定输入/输出目录生成 Experiment 3 论文正文图：`python scripts/experiment3_plot.py --results-dir results/experiment3/test1 --output-dir plots/experiment`
- 复现 soft FPGA admission 失败：`python scripts/reproduce_admission_failure.py`

## 6. 每次进入新聊天窗口时使用的恢复 prompt

”请先阅读本仓库中的 SPEC.md，并根据其中的项目目标、当前研究内容摘要、项目构建进度和实验计划恢复上下文。接下来所有实现都服务于一篇 6 页英文会议论文，目标会议为 2026 中国自动化大会。请严格区分本项目与其他 ESP 实习项目；本项目只关注星载可重构异构计算平台上的 hard/soft DAG 调度仿真。每次修改工程后，都必须同步更新 SPEC.md 中的项目构建进度、已完成内容、待完成内容和必要的设计说明；新增信息应直接融合进前文对应章节，不要在文档末尾追加临时 update 节。若修改涉及 Experiment 3，也必须同步维护其 hard-safety 指标口径、正式输出、point 配置、断点续跑/append-only 语义与 CLI 用法说明。请先总结当前项目状态，再继续根据我的指令修改代码。”

## 7. 代码实现约定

- 本项目的所有实现都服务于“星载可重构异构计算平台上的 hard/soft DAG 调度仿真”这一单一论文目标，不与其他 ESP 实习项目混用语义。
- 每次修改工程后，都必须同步更新 `SPEC.md` 中的项目构建进度、已完成内容、待完成内容、设计说明与新增脚本入口。
- 论文符号尽量保留在代码注释和文档中，例如 \(\Delta_i^{base}\)、\(\Delta_i^h\)、\(\mathcal C^{S,F}(t)\)、\(\Pi^S\)。
- 除非设计语义确实变化，否则不要随意覆盖已有中文注释；如需修改，应尽量保留原表达并同步最新语境。
- 正式实验入口统一走 `generate_experiment_mixed_task_set(...)` 与 `src/experiments/experiment1.py`；旧 `generate_random_*` helper 仅保留给兼容脚本与局部检查。
- baseline 对比必须共享同一个 generated `TaskSet` 及其全部静态属性。
- 诊断 admission-failure 时，只允许增加 debug helper、failure snapshot、offline reproduction 与测试；不得顺手修改 hard RTA 数学、`delta_base` 语义、接纳规则、policy scoring、runtime stage order 或 soft-batch 选择结果。

## 8. 当前关键设计决定

- 不添加 `NodeInstanceState`；节点实例状态仅通过 `started` 与 `completed` 两个布尔字段表达。
- 所有任务、节点、资源、batch ID 统一使用 `int`；`BitstreamId` 使用 `int | str`；`PathId` 仅在单个 `Task` 内唯一，全局路径由 `(task_id, path_id)` 确定。
- `Task` 不单独维护 `edges`；DAG 结构由 `Node.predecessors` / `Node.successors` 表达；静态派生数据缓存于 `Task.static_analysis`，原始字段改动后必须显式重建。
- `Job.path_slack` 使用 `dict[PathId, float]`；运行时恢复完整路径时，通过 `task.static_analysis.paths[path_id].nodes` 查询。
- soft runtime 不复用完整 `Job / NodeInstance` 状态对象；`active_soft_jobs` 使用 `dict[int, dict[int, ActiveSoftJob]]`，soft CPU ready queue 保存 `SoftCPUReadyEntry`，soft FPGA ready queue 保存 `SoftNodeInstanceRef`。
- soft CPU 与 soft FPGA ready queue 在同一 `(task_id, node_id)` 下都必须保持按 `job_id` 升序的 FIFO 语义，抢占回队也必须维持该顺序。
- `soft_cpu_progress_stage(...)` 只推进当前运行中的 soft CPU 节点 `remaining_time`，不直接完成节点、不释放 CPU、不传播后继。
- `advance_schedule_stage(...)` 中的边界处理顺序固定为：`hard end -> submitted soft FPGA batch end -> soft CPU completion -> completed soft job cleanup -> hard start`。
- `RuntimeSimulator.step()` 是完整运行时主链，阶段顺序固定为：
  `advance_schedule_stage -> renew_hard_jobs_stage -> soft_job_arrival_stage -> soft selection/commit -> execution snapshot -> soft_cpu_progress_stage`。
- `RuntimeStepResult.snapshot` 的采样位置位于 soft selection/commit 之后、soft CPU progress 之前，因此代表区间 `[t,t+1)` 的真实资源占用。
- `RuntimeState.hard_schedule` 始终表示“剩余 hard schedule”，不承载历史；历史执行记录统一交给 `RuntimeTrace`、事件日志或 metrics。
- `RuntimeTrace` 的合并键必须包含 `(resource_id, resource_kind)`；slice identity 保留 `job_id` 与 `phase`，避免不同 job 或不同执行阶段被错误并段。
- `generate_static_hard_schedule(..., validation_mode="full")` 继续要求 CPU interval 总长度等于 `execution_time`；`validation_mode="remaining"` 仅要求 `0 < remaining <= execution_time`。
- soft FPGA batch commit 只在提交时更新 `soft_fpga_schedule`、`resource_executions` 和可能的 `rec_execution`；`rp_state` 一般只在配置结束边界更新。若出现零重构时间 soft FPGA batch，则提交时立即同步 resident bitstream，且不得让 `Rec` 保持虚假 busy。
- hard replan 只固定“当前时刻已经启动”的 hard CPU/FPGA 区间，并只重排严格未来的 hard intervals；同时恢复全部 active soft FPGA batches 参与 temporary planning occupancy。
- 根据 `state machine.tex` 中“接纳后的 hard 调度表更新与安全余量扣减”的最新版本，soft FPGA batch 提交后的每条 hard path slack 更新统一采用 `slack := slack - min(observed_delay, slack)`；该扣减规则对 `SAFE_RUNTIME_FALLBACK` 与 `THEORY_FAIL_FAST` 两种模式一致，二者差别只在于是否额外执行更严格的 fail-fast deadline / theory validation。
- 正式 workload 采用 timing-first + bottleneck-period 流程；正式负载定义是 `bottleneck_work / period`，`aggregate_work_ratio` 仅为附加统计量。
- 当前正式 Experiment 1 紧致度分组由 `lambda_p10` 决定，正式阈值必须来自 pilot 生成的 frozen threshold 文件。
- `scripts/experiment1_plot.py` 只允许读取 Experiment 1 各点 `valid_results.csv` 重建主图统计；其默认输出为 `plots/experiment/experiment1_soft_performance_main.{png,pdf,txt}`，统计口径必须复用 `_compute_summary_stats(...)` 的动态 Student's t 95% CI；论文主图中 `Static-Window` 与 `Proposed` 的折线/图例颜色固定为 `RGB(223,122,94)` 和 `RGB(60,64,91)`，全局横轴统一写为 `Per-task offered load`，以匹配 hard/soft tasks 共用的 workload 生成口径；L4 improvement annotation 使用子图内定位、`ha="right"`、`clip_on=True` 和白色半透明底框；`txt` 输出需显式列出 12 个实验点的具体均值与 95% CI，且不得通过 `run_experiment1(..., plot_only=True)` 间接重画旧全套图表。
- `scripts/experiment2_plot.py` 只允许读取 Experiment 2 根目录 `summary.csv` 中 `sensitivity=False` 的正式汇总行；其默认输出为 `plots/experiment/experiment2_mean_batch_size.{png,pdf}`、`plots/experiment/experiment2_response_time.{png,pdf}`、`plots/experiment/experiment2_queue_waiting.{png,pdf}` 与 `plots/experiment/experiment2_plot_metadata.txt`。其中 `experiment2_plot_metadata.txt` 除输入目录、样本数、方法标签、颜色映射与输出路径外，还必须显式记录两组论文图的全部绘图点数值：`plot1_points` 记录 `medium` tightness 下 `mean_admitted_batch_size` 的 12 个柱高，`plot2_points` 分别记录 `mean_soft_job_response_time` 与 `mean_soft_fpga_queue_waiting_time` 在 `medium` tightness 下的全部 24 个绘图点，且延迟指标按秒写出。Experiment 2 论文图的横轴统一写为 `Per-task offered load`，以匹配 hard/soft tasks 共用的 workload 生成口径。`experiment2_mean_batch_size` 现固定只绘制 `medium` tightness 单面板 grouped bar 图、图内不显示 `Medium` 标题，并使用图内方法图例；整套 Experiment 2 论文图都不再叠加上下 95% CI 区间线。`experiment2_response_time` 保持仅绘制 `medium` tightness，使用单面板柱状图显示 `Mean soft job response time (s)`，纵轴从 `2.0 s` 起标；`experiment2_queue_waiting` 保持仅绘制 `medium` tightness，使用单面板折线图显示 `Mean soft FPGA queue waiting time (s)`；两张图的图例统一放在左上角，并继续显示 `No-Batching / Max-Batch / Utility-Based`。方法颜色固定为 `#DF7A5E / #3C405B / #82B29A`，且不得调用 `run_experiment2(...)`、不得修改原实验 CSV 或 `results/experiment2/test3/figures/`。
- `scripts/experiment3_plot.py` 只允许读取 Experiment 3 根目录 `summary.csv`、`manifest.json` 与 `summary_metadata.json` 中的正式汇总信息；其默认输出为 `plots/experiment/experiment3_slack_utilization.{png,pdf}`、`plots/experiment/experiment3_controlled_delay.{png,pdf}`、`plots/experiment/experiment3_slack_enabled_ratio.{png,pdf}` 与 `plots/experiment/experiment3_plot_metadata.txt`。该脚本必须复用 `EXPERIMENT3_POINTS` 的六个稳定 `point_id` 顺序，默认从 `manifest.json -> valid_sample_target` 继承 `--require-sample-count`，并验证 `static_window` 的 `maximum_normalized_path_slack_consumption == 0`、`hard_only` / `static_window` 的 `maximum_hard_sink_finish_shift == 0` 后再绘图；Experiment 3 论文图中 soft stress 不再写作 `Medium / High`，而是显式映射为 per-task offered-load levels `L2=[0.55,0.70]` 与 `L4=[0.85,1.00]`。`experiment3_slack_utilization` 现改为单面板 Proposed-only 柱状图，六个横轴点按 `L2-T / L2-M / L2-L / L4-T / L4-M / L4-L` 固定顺序排列；`experiment3_controlled_delay` 为 Proposed-only 单图，绘制 `maximum_hard_sink_finish_shift` 并按秒显示；`experiment3_slack_enabled_ratio` 为 Proposed-only 单图，绘制 `slack_enabled_batch_ratio` 并按百分数显示；三张图的横轴统一为 `L2-T / L2-M / L2-L / L4-T / L4-M / L4-L`，且当前不显示 `(a)` / `(b)` panel labels。`experiment3_plot_metadata.txt` 必须记录输入目录、六个实验点、每点样本数、`L2/L4` 与 hard tightness 的映射、三项绘图指标、baseline 零值验证结果、输出路径，以及三项 plotted metrics 在各点上的均值与 95% CI。该脚本不得运行 Experiment 3、不得调用 `run_experiment3()`、不得修改 `summary.csv` / safety summary / `results/experiment3/test1` 下任何原始图表或数据。
- `slack_enabled_batch_count` 仅对 `Proposed` 定义，表示“该 batch 在 slack-aware 规则下被接纳，但按 `Static-Window` 零 hard-delay 检查会被拒绝”。
- Experiment 2 复用 Experiment 1 的 workload 生成参数、随机种子规则、valid sample target、仿真时长规则与 frozen tightness thresholds。
- Experiment 2 的三种方法必须共享同一 workload、同一 hard RTA、同一 `workload_hash` 与同一 `initial_rp_state_hash`；任一方法出现 theory violation 时，整个 paired attempt 作废。
- `NO_BATCH_SAFE` 与 `GREEDY_MAX_BATCH` 必须继续走 hard-safe admission 与 hard replanning 主链，不允许退化到 `STATIC_WINDOW` 路径。
- Experiment 2 的续跑策略必须优先恢复未完成 attempt；若当前点不存在未完成 attempt，则从现有最大 `attempt_id + 1` 继续追加，不得因提高 `VALID_SAMPLE_TARGET` 而回头重跑已完成 attempts。
- Experiment 2 的 hard tightness 过滤策略必须显式配置：`separated` 模式要求给定一个或多个 target levels 并保留 level 分目录；`all-valid` 模式不再按 hard tightness 分层，所有 valid workloads 统一汇入 `all_levels` 点，但仍需复用同一套 frozen thresholds 来计算和记录 `actual_tightness`。
- Experiment 2 的 `separated` 模式支持一次选择多个主 tightness levels；单 level 运行时继续在根 `figures/` 下保留兼容图表，多 level 运行时必须按 `figures/<tightness>/` 输出分离图，并额外生成 `*_by_tightness.png` combined 图以对齐 Experiment 1 的阅读方式。
- 当 Experiment 2 选择多个 `separated` levels 时，根 `figures/` 主图必须基于 pooled summary rows 绘制，而不是默认取第一个 level；对应 pooled label 应在 manifest 中显式记录，便于和分层图、`all-valid` 图区分。
- Experiment 2 的重配置效率指标必须使用 `submitted FPGA instances` 作为分母，而不是 `completed soft jobs`；这样分子和分母严格对应同一批已提交 batch/instance 对象，避免受到仿真尾部 pending jobs 的额外影响。
- 当前 `Proposed` soft scheduling policy 的评分特征采用两阶段计算：先对当前 CPU / FPGA candidate set 计算 raw features，再分别在 CPU 集和 FPGA 集内做 AoI 归一化；其中 FPGA queue gain 统一定义为对应 `(task_id, node_id)` ready queue 的 backlog，FPGA progress gain 统一定义为 `c(v) / sum_u c(u)` 乘以 `log1p(batch_size) / log1p(B_max)`，以避免 batch size 同时在线性 progress gain 与线性 queue gain 中被重复奖励。
- `_compute_summary_stats(...)` 已统一改为动态 Student’s t helper：单样本时 `std=0, CI=[mean, mean]`；多样本时使用 `statistics.stdev` 与 `scipy.stats.t.ppf(0.975, n-1)` 计算 95% CI。
- Experiment 2 禁止输出 `slack_enabled_batch_ratio`；正式主指标改为 throughput、completion/drop ratio、response time、reconfiguration efficiency、admitted batch size、FPGA queue waiting time 以及三项安全性指标。
- 若 Experiment 1 出现 `HardPathSlackReplanError`，失败方法目录必须保留 `failure_snapshot.json`、`path_slack_history.csv` 与可用时的 `admission_diagnostics.json`，然后再把 attempt 标记为 `failed`。

## 9. src 模块索引


| 文件 | 关键数据结构或函数 |
| --- | --- |
| `src/__init__.py` | 包入口，当前无核心算法定义 |
| `src/model.py` | `Node`、`Task`、`NodeInstance`、`Job`、`TaskStaticAnalysis`、`PathStaticAnalysis` |
| `src/platform.py` | `ResourceType`、`Resource`、`Platform` |
| `src/workload.py` | `TaskSet`、`HardTaskSetConfig`、`SoftTaskSetConfig`、`ExperimentWorkloadConfig`、`ExperimentWorkloadMetadata`、`generate_random_*`、`generate_experiment_mixed_task_set(...)` |
| `src/hard_rta.py` | `PathAnalysisResult`、`TaskRTAResult`、`HardRTAResult`、`analyze_hard_task(...)`、`analyze_hard_task_set(...)` |
| `src/hard_schedule.py` | `CPUExecutionInterval`、`FPGAExecutionInterval`、`HardSchedule`、`StaticHardScheduleTemporaryState`、`generate_static_hard_schedule(...)` |
| `src/runtime_state.py` | `ActiveSoftJob`、`ExecutionKind`、`ExecutionRef`、`RuntimeState` |
| `src/soft_schedule.py` | `SoftNodeInstanceRef`、`SoftCPUReadyEntry`、`SoftCPUActionCandidate`、`SoftFPGABatchCandidate`、`SoftFPGABatch`、`SoftFPGASchedule`、`submit_batch_candidate(...)` |
| `src/admission.py` | `generate_soft_cpu_action_candidates(...)`、`generate_safe_soft_fpga_batch_candidates(...)`、`generate_static_window_soft_fpga_batch_candidates(...)`、`analyze_soft_fpga_batch_candidate_admission(...)` |
| `src/policy.py` | `SoftSchedulingPolicy`、`SoftScheduleDecision`、`CPUCandidateScoreFeatures`、`FPGACandidateScoreFeatures`、`select_soft_schedule_actions(...)` |
| `src/runtime.py` | `initialize_runtime(...)`、`advance_schedule_stage(...)`、`renew_hard_jobs_stage(...)`、`soft_job_arrival_stage(...)`、`soft_schedule_selection_stage(...)`、`RuntimeSimulator`、`HardPathSlackReplanError` |
| `src/runtime_trace.py` | `RuntimeExecutionSlice`、`RuntimeTrace`、执行历史记录与 timeline 可视化 |
| `src/runtime_debug.py` | `HardPathFinishComparison`、`SoftBatchCounterfactualResult`、`collect_predicted_hard_path_finish_times(...)`、`run_soft_batch_counterfactual_validation(...)` |
| `src/metrics.py` | `nearest_rank_percentile(...)`、`SoftJobMetrics`、`SoftJobMetricsCollector`、`HardSafetyMetrics`、`HardSafetyMetricsCollector` |
| `src/baselines.py` | `SchedulingMethod`、`BaselineConfig`、baseline 候选提供器选择 |
| `src/experiments/__init__.py` | experiments 子包入口 |
| `src/experiments/tightness.py` | `HardTightnessLevel`、`HardTightnessThresholds`、`HardTightnessMetrics`、`compute_hard_tightness_metrics(...)` |
| `src/experiments/experiment1.py` | `Experiment1Point`、`PilotSample`、`run_experiment1_pilot(...)`、`run_experiment1(...)`、结果聚合与绘图 |
| `src/experiments/experiment2.py` | `Experiment2Point`、`Experiment2Metrics`、`Experiment2MetricsCollector`、`run_experiment2(...)`、paired comparison 聚合与绘图 |
| `src/experiments/experiment3.py` | `Experiment3Point`、`Experiment3Method`、`Experiment3Metrics`、`Experiment3MetricsCollector`、`aggregate_experiment3_results(...)`、`plot_experiment3_results(...)`、`run_experiment3(...)` |
