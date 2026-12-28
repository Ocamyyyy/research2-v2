# Ubuntu 主线②：真实任务候选部署交接

**384候选正式搜索后的推荐接口已更新到 `handoff/chapter4/final_eo15/runtime_interface.json`。**
独立四RM功能验证接口为 `handoff/chapter4/final_eo15/function_validation/runtime_interface.json`，
来自Random/91502、Soft周期30s的既有完整Trace；不是能耗主winner，不混用两套映射/RTA/Soft参数。
请优先读取该目录README和mapping_changes.csv：与下文旧64候选方案相比6个节点变化，
Hard RTA改为EO14148/SAR114353ms、各路径余量及Soft实现同步更新，在线核心语义不变。
下文旧候选数值和路径保留为历史对照；新方案仍为模型候选、PARTIAL而非板端认证。

本文件是当前入口，取代旧 TEST_ONLY 交接说明中的正式场景状态。分支：
`chapter4-real-pilot-handoff-20261228`；仓库：<https://github.com/Ocamyyyy/research2-v2>。
历史测试配置和筛选结果不删除。当前方案是模型 RTA 与短期混合仿真通过的候选部署映射，
不是最终 384 候选批量实验结果，不是板端硬实时认证。

## 固定输入与阅读入口

- 输入：`experiments/real_heterogeneous/eo_priority/configs/short_eo15_unconstrained.json`。
- 原测量合同：`experiments/real_heterogeneous/pilot_20261227/contracts/`，冻结版本
  `dagtest-rt-v1-pilot-20261227-r1`。SAR 31/36、Hard EO 8/8、Soft EO 6/5（节点/边）。
- **当前映射接口**：`experiments/real_heterogeneous/eo_priority/results/studies/natural_eo15_search64/soft_60000/runtime_interface.json`。
- **实际执行 Trace**：同级 `../unconstrained_trace/runtime_trace.json` 和 `mixed_runtime.json`。
  注意归档 summary 的 `mixed=[]`；真实执行证据在上述独立 Trace，不能误读为没有仿真。
- Schema：`experiments/real_heterogeneous/interfaces/runtime_manager_v1.schema.json`。
- 调用/公式说明：`analysis/chapter4_full_algorithm_integration.md`、
  `analysis/chapter4_real_pilot_application_validation.md`、`analysis/chapter4_eo_priority_and_large_h_validation.md`。
  这些旧报告的“必须自然四 RM”结论已由本次协议撤销，历史数值保持原样。
- 新验收审计：`handoff/chapter4/main_scene_check.json`；重算命令见下。

| 任务 | 内核 task_id/priority | T/ms | D/ms | Offset/ms |
|---|---:|---:|---:|---:|
| Hard EO | 0 | 15007 | 15000 | 0 |
| Hard SAR | 1 | 120011 | 120000 | 0 |
| Soft EO | 2 | 60000 | 沿用接口 | 7300 |

编号越小优先级越高；RTA 要求 Hard `task_id==priority`。外部节点名通过
`external_node_ids` 转换；不要套用旧 SAR-first 内部编号。Soft 30000/9000 ms 是独立负载对照。
所有资源需求、活动和功率值均保持冻结；经验保守时间不是经证明的 WCET。

## 主线②移植范围与关键接口

| 模块/函数 | 输入 → 输出 | 必须保持的语义 |
|---|---|---|
| `src/model.py`、`platform.py`、`runtime_state.py::RuntimeState` | 任务、资源、Job → 状态 | 活跃 Job、前驱计数、队列、CPU 已处理量、非抢占占用、RP resident、路径余量 |
| `src/runtime.py::initialize_runtime`、`RuntimeSimulator.initialize/step`；`src/unified_runtime.py::UnifiedRuntimeSimulator` | 接口恢复的模型/到达 → 推进结果 | 先完成/释放/就绪/Hard 分派，再 Soft 准入；不要直接把模拟时钟当 Backend 完成通知 |
| `src/unified_admission.py::waiting_windows`、`job_paths` | 当前预测/剩余工作/释放 → 节点等待窗 | 最早时间用有效下界，保留跨 Job 未来释放；不得用实际未发生事件替代 |
| `charges` | 状态、Hard、动作类型/资源/占用、Rec → 路径收费列表或 `None` | 同一路径重叠窗按并集计费；NPU 不收费 Rec；RP 释放额外阻塞按既有条件 |
| `deduct` | 通过的收费列表 → 当前余量扣减/未来预留 | 未来键 `(task_id,release,path_id)`，Job 建立后转入；不能重规划时清零 |
| `select_and_commit` | 当前 Hard/Soft/平台/效用策略 → 动作、状态更新 | CPU 动作、FPGA 准入扣减重规划后，NPU 重新核查；不能共享一份旧余量独立放行 |
| `replan`；`hard_schedule.py::generate_static_hard_schedule` | 当前在途占用、Job、剩余工作 → 新 Hard 预测 | 保留在途 CPU 工作、FPGA/Rec/NPU 与已提交 Soft；超截止期 fail-fast |
| `runtime.py::_process_hard_schedule_end_boundaries`、`_process_soft_schedule_end_boundaries`、`_complete_soft_node_instance` | 完成事件 → 依赖/资源/队列状态 | config_end 更新 resident；节点执行结束释放 RP/NPU；同刻事件顺序与内核一致 |

逻辑 CPU0/1 是两个计算核，控制 CPU2 不参与节点映射；RP0→10、RP1→11、NPU→20、Rec→99。
逻辑编号不是 Linux CPU affinity：物理核心绑定必须与测量条件、主线②线程分配重新核对，不能靠编号推断。
tick 为 1 ms（`tick_ns=1000000`），边界、执行/活动、DPR 分段均按接口整数 tick 解释。
Hard FPGA 每次必重构；Soft FPGA 使用原批处理与同 RM 复用；NPU 非抢占、零重构、不占 Rec。
NPU Session 不禁止 DPR。RP0 仅 FFT/NMS、RP1 仅 M2/ImageMake；不扩大兼容域。
当前 Hard EO FPGA NMS 使用合同限定的输入资格（候选数不超过8192及坐标/面积/排序条件）；
Backend 必须逐 Job 校验，不得将25200候选原输入域静默截断后声称实现等价。

消费接口时核对 schema、SHA、参数/模型版本、节点数量及前驱、合法资源、RTA、初始余量/驻留。
`runtime_handoff`/`interface_for` 是离线导出入口，不是新的运行时准入器；输入结构恢复可以参照
`Chapter4Input`、`pilot_validation.py::mixed_trace`。后者只是模型驱动与 Trace 记录，Backend 应提供真实完成/释放事件。
不要通过反序列化 Windows pickle 接入 Ubuntu；使用 JSON 与明确状态字段。

## 离线保留在主线①

`qha_fixed_mapping.py`、`batch_suite/qha_search.py`、`eo_priority/runner.py` 是离线搜索控制；
`static_mapping_adapter.analyze_static_mapping`、`hard_rta.analyze_hard_task_set` 提供离线 RTA；
`soft_mapping.choose_soft_mapping` 选择 Soft 实现/固定 RP，CPU 实例仍在线分配。
活动能耗、基础/转移 LP/证书界和 `budgeted_long_term_energy` 规范周期检测只用于离线评价。
主线②不需要板端跑 QHA/LP/循环搜索。直接复用 Python 包时仍需保留运行时传递导入依赖；不要手工删掉导入模块。

新批量结果只替换兼容接口中的 Hard 映射、执行/释放/RTA/路径余量和结果版本；需验证 schema 与能力，
不要求主线②重写调度核心。Soft 准入仍必须执行，不能用离线 Hard RTA 代替。

## 验证证据与边界

现有 64 候选搜索 winner 的 Hard RTA 为 EO 12937、SAR 112478 ms；
长期功率界约 [827.533222,834.704576] mW，状态 PARTIAL，不能填成 EXACT。
130001 tick Trace：10 Hard/2 Soft Job 完成，无观察到的 Hard miss；FFT/NMS/ImageMake 计算启动8/9/18次，
RP0跨 RM 切换8次。Soft 复用批次数0，应如实记录，不能声称已展示复用；正式负载对照继续统计。
该场景无需 M2，也不要求两个 RP 都切换。配置覆盖不参与搜索、排名或 winner 替换。

五项模型能耗为 CPU、NPU、DPR、RM 驻留、RM 活动动态增量；API 占用与活动区间分开。
NPU 功率是配套 PL 条件估算，不是完整 NPU 硬核实测功率。活动时长/相间 DPR 参数仍有显式假设。
DEVICE_IO_LOCK、Buffer 租约、SDK 输入、DMA/CDMA/DDR 干扰、模型切换和数值等价性需板端独立验证。
RTA 与短 Trace 未证明这些硬件条件。不能把没有观测到 miss 当成无限期安全认证。

## Ubuntu 获取和轻量核查

```bash
git clone --branch chapter4-real-pilot-handoff-20261228 --single-branch \
  https://github.com/Ocamyyyy/research2-v2.git research2-v2-chapter4
cd research2-v2-chapter4
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export MPLBACKEND=Agg
python -m handoff.chapter4.check_main_scene --check-rta
python -m experiments.real_heterogeneous.eo_priority.runner \
  --suite experiments/real_heterogeneous/eo_priority/configs/natural_eo15_formal.json \
  --output experiments/real_heterogeneous/output/eo15_formal --dry-run
python -m pytest handoff/chapter4/test_handoff.py \
  experiments/real_heterogeneous/eo_priority/test_deployment_assessment.py -q
```

已有仓库：`git fetch origin` 后切换此分支，`git pull --ff-only`；保留自己的 Backend 工作，不强制覆盖。
没有在本机运行 Ubuntu 或硬件测试；上述是便携接口与用户执行入口。
