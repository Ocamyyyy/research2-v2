# 第四章真实应用参数接入与候选场景验证

## 本轮交付范围

接入 `D:\Workspace\SARTest\DPR_references\DAG` 的 `dagtest-rt-v1-pilot-20261227-r1`，执行小规模场景筛选、冻结四算子搜索、规范循环能耗及混合实时 Trace。没有改动 src、正式 RTA/调度规则/能耗公式，未运行正式批量优化，历史冻结版本及输出保留。

**结论是经验参数假设下的模型级可行性。合同自身的 `deterministic_RTA_input_ready=false`、`proven_WCET=false` 仍然有效，没有被适配器改成硬件认证。**

## 来源与转换

| 内容 | 原文件/字段 | 接入规则 |
|---|---|---|
| DAG/边/规模 | 各应用 graph.json | SAR 31/36、Hard EO 8/8、Soft EO 6/5；保留实际 ID 和数据合同 |
| 资格 | node_capabilities.json entries | 真实资源白名单；不假设任意 RM 可上任意 RP |
| 保守执行需求 | optimizer_parameters.json proposed_scheduling_demand_ns | 全部有效观察极值加 25% 的经验候选；向上离散化 |
| 均值 | parameter_classes.statistics.mean_ns | 原值保留，不代替保守处理需求 |
| SAR 参数共享 | execution_parameter_keys/node_aliases | 按正式参数键复用，不按节点编号猜测 |
| 重配置 | DPR proposed_scheduling_demand_ns | 每个 Hard 实例必需；异构重构时间不合并 |
| DPR 阶段 | dpr_statistics.json mean prepare/load/restore | 归一化到总预算，作为显式设计假设，不当成实测活动时长 |
| 活动时长 | timing_components.json 与 pure_RM_compute_ns=null | 不默认为零；1/4、1/2、1 API 占用比例仅作敏感性假设；默认 1/2 不声称准确 |
| 功率 | chapter4.tex 两张功率表及文字，哈希见 power_assumptions.json | CPU 500 mW 模型假设；RP—RM 基线/增量逐项导入；NPU 仅计配套 PL |
| 初始 RP | 明确模型假设 | RP0/1 初始 Bypass，基线 0.154/0.304 mW；不冒称测量启动状态 |

20 个选定合同先按原 MANIFEST SHA-256 校验再复制，没有执行外部交付脚本，没有复制模型/bitstream。源文件没有被修改。适配器校验快照哈希、版本、节点/边数量；原始后端/Buffer/工作负载条件随包交付。

场景扫描采用 0.1 ms tick，短 CPU 节点向上取整；混合运行和交接示例采用 1 ms tick，较短 CPU 节点至少占 1 tick，新增舍入是保守模型代价。两套离散化结果不混作相同输入。当前确定时长模式令上下界相等；不是把经验上界当作可变时长 BCET。SAR 四个源节点可被现有枚举/分析直接处理，不需要增加物理虚拟节点。

测量 affinity 为工作核 0/1、控制核 2、housekeeping 核 3。逻辑资源为 CPU0/1、RP10/11、NPU20、Rec99。主线②物理核分配尚待确认，不声称已经证明两边一致。

## 输入资格和部署边界

Hard EO InputUpload 是独立的 NPU 节点，后继 NPU 使用同一资源。25200 候选原输入域不能采用最多 8192 的 RP0 NMS；适配器默认排除。覆盖场景显式限定候选数 ≤8192，并要求整数坐标、面积 ≤0x7fffff、排序和定点阈值满足合同；CPU 的原保守参数保持不变。每 Job 的资格仍须 Backend 校验，不允许静默截断。

当前设备接口的 DEVICE_IO_LOCK 序列化 RP/NPU/CDMA，缺少并行设备/DDR 干扰界、通知和控制开销、跨模型切换预算。InputUpload 的 SDK INPUT 必须持有跨节点租约；同资源事件顺序证明不等于跨 Job Buffer 所有权已落实。SAR 任意 CPU/FPGA 链数值等价、FFT 异构返回后的算术及全部 RM 转换尚不具备完整证据。因此所有输出都标为 `MODEL_ONLY_NOT_DEPLOYMENT_APPROVED`。NPU Session 不被用作 DPR 禁止条件。

## 第一阶段：单应用能力

使用独立宽松能力探测周期（按节点最大资源需求和推导），每个应用单独调用正式 RTA、规范调度和 EXACT；不同应用的探测周期不同，不是最终应用需求。下表单位 ms，采用 1 ms 模型。

| 应用 | 参考映射 | 单 Job 完成时间 | RTA 响应界 |
|---|---|---:|---:|
| SAR | CPU 优先/执行时间优先 | 19144 | 19600 |
| SAR | 局部能耗代理 | 59660 | 60944 |
| SAR | FPGA 优先 | 298955 | 387748 |
| Hard EO（限定输入域） | CPU 优先 | 42111 | 42111 |
| Hard EO（限定输入域） | 执行时间优先 | 5540 | 5540 |
| Hard EO（限定输入域） | 局部能耗代理/FPGA 优先 | 6163 | 6163 |

完整探测周期、能耗和分项见 `results/capacity/capacity.json`。SAR FPGA API 明显更慢：例如 S2 约 8.174 s、S3 约 24.513 s，而对应 CPU 约 0.83 s、0.24 s。因此不能假设无约束搜索必然利用全部 RM。局部能耗代理也不是全局长期功率。

## 第二阶段：场景网格

根据最快实现总需求构建公倍数周期网格，所有 Hard 任务 D=T，Offset=0。0.1 ms 模型下原输入域的松/中/紧周期为 248/124/62 s；限定输入域为 100/50/25 s。每组 4 个参考映射共 24 个，其中 **9 个 RTA 通过、15 个未证明可调度**；不删除失败记录。正式 RTA/能耗计算累计约 9.57 s。任务逐项的 CPU/RP/NPU/Rec 需求、关键路径和响应界见 reference_scan.json/CSV。

Soft 到达周期另外准备 120/60/30 s 三档，记录同一 Hard 覆盖映射下的正式负载均衡选择与名义负载；该三档结果是负载分析，不冒称全部完成了混合 Trace。同步、7.1/7.3/7.4 s Soft 偏移均有独立配置和已运行的定向 Trace。Hard 任务共同周期使 H 可控，没有展开巨大超周期。

## 第三阶段：推荐联合模型候选

| 任务 | T/ms | D/ms | Offset/ms | Hard 优先级 |
|---|---:|---:|---:|---:|
| Hard SAR | 120000 | 120000 | 0 | 0 |
| Hard EO，候选≤8192且硬件资格满足 | 120000 | 120000 | 0 | 1 |
| Soft EO | 60000 | — | 7300 | — |

这是**待系统需求确认的候选参数**，不是擅自冻结真实到达要求。采用四 RM 覆盖附加约束，与无覆盖优化分别报告。Hard SAR 的 S2_0→RP0 FFT、S3_0→RP1 M2；Hard EO ImageMake_0→RP1、NMS→RP0；两个连续 NPU 节点→NPU20。其余合法 CPU 分配及逐路径余量见 `results/integrated/runtime_interface.json`。

使用冻结 fixed-uniform LLH1/2/4/5、population16、iterations12、elitism0.125，**只评价 4 个唯一候选**，1 个满足 RTA/覆盖和有效界。不是正式 384 预算，也不声称全局最优。覆盖约束只限制候选评价，不修改节点 capability。

| Hard 任务 | 关键路径/ms | RTA/ms | D−RTA/ms |
|---|---:|---:|---:|
| SAR | 37835 | 49267 | 70733 |
| Hard EO | 5841 | 108013 | 11987 |

规范完整状态循环由既有评价器确认：起点 8483 ms、长度 120000 ms、kH=1；未预设循环长度。完整能耗为 **711.545481 mW**，位于交集 **[699.836428,715.934777] mW** 内。五项平均功率为 CPU 98.583333、NPU（含持续 PL 基线）554.439375、FPGA 重构 0.236975、RM 驻留基线 54.988284、RM 执行增量 3.297514 mW。基线覆盖执行期，不重复计 Rec。

在相同限定输入和 120 s 周期下，4 候选无覆盖搜索取得 712.976349 mW 的模型 EXACT。两边只是小预算已评价结果，不能据此得出覆盖约束改善全局最优值的结论。原始 25200 输入域、0.1 ms、124 s 场景另取得 803.079117 mW；其输入域/周期/离散化不同，不能拿来计算覆盖方案节能百分比。

同映射将活动比例设为 1/4、1/2、1 时，EXACT 分别为 709.837884、711.545481、714.961728 mW，均被各自适用安全界包含。这是给定活动假设的敏感性；不是实际 RM 活动范围，也不是板级测量。

## 混合运行 Trace

推荐候选 `results/integrated` 请求运行至 120001 ms，执行到 **90651 ms 时达到 30 s 墙钟预算停止**。记录真实已模拟跨度，不声称完成整个请求窗口。两个已完成 Hard Job：EO 9222 ms、SAR 48329 ms，均早于 120000 ms；Soft 两个 Job 完成于 9283/69000 ms。短 Trace 无 miss 不能替代长期安全性证明。

- 实际计算实例开始次数：FFT 1、M2 1、ImageMake 1、NMS 3（不是初始化计数）。
- RP0 FFT→NMS、RP1 ImageMake→M2 各发生一次实际计算功能切换。
- 4 次 Rec 操作均来自 Hard every-job 重构；两个 Soft NMS 批次复用驻留配置，实际少发生 2 次对应重构。
- Soft NPU [8555,8738)，随后 Hard InputUpload [8738,8851)、Hard NPU [8851,8882)；账本对 EO 两条路径各扣 107 ms。不同路径是分别记账，不应把 214 ms 解释成同一路径阻塞。
- 此场景没有观测到 FPGA 和 NPU 对同一路径均发生正扣费；同步 `results/coverage` 有 FPGA 正扣费，联合共享预算的正确性继续由原正式回归覆盖，不宣称本 Trace 覆盖了所有准入分支。
- `results/coverage` 的另一配置实际完成 120001 ms、同样四 RM 覆盖，2 Hard/2 Soft 完成、1 次 Soft 复用；其 Soft 固定 FPGA 方案是功能覆盖对照，区别于推荐候选采用的正式 Soft 负载均衡。

所有 CPU/RP/NPU/Rec 半开区间见 runtime_trace.json；输入参数、映射、RTA、初始配置及机器接口均已保存。Hard-only EXACT 不含 Soft 能耗，不能把它当作整个混合运行的长期功耗。

## 验证与交接

联合回归 **193 通过、0 失败**（原 181 加本轮 12）。还执行了真实合同 Dry-run、小规模能力/场景及闭环测试；未启动正式批量实验。

Ubuntu 阅读入口：`experiments/real_heterogeneous/pilot_20261227/README.md`，随后读取 `results/integrated/runtime_interface.json` 和 contracts 的 backend/buffer/workload/DPR 限制。原 `handoff/chapter4/README.md` 所列在线/离线模块边界继续有效。

下一步需要用户确认真实周期/截止期、实际 CPU affinity、8192 输入域适用性、活动时长假设，以及主线②设备锁/输入租约/模型切换和共享干扰处理。解决后再由用户手动运行正式公平对比；本轮不自动扩展搜索或修改算法。
