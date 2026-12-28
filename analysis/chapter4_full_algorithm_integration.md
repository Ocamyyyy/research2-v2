# 第四章算法接入与具名任务模型验证

## 实现状态与数据边界

已实现 API/活动分离能耗、保守上下时长窗口、具名任务输入、四算子固定映射、
Soft 负载映射、统一 FPGA/NPU 准入与未来 Job 预留、主线②机器接口。
本次使用第四章结构的测试合同，不以随机任务作为主要闭环对象。
真实任务正式数值实验仍待测量合同/保守时间策略/周期等参数确认。
NPU Session 驻留不作为禁止 DPR 的规则。

只读资料核查：DAG2 找到 planner_parameters 与 node_timing_58；DAG3 找到 graph、capability、execution_parameters；
DAG1 当前目录主要是模型/部署验证包，未发现按这些名称交付的最新版 Hard EO 测量图/WCET 文件。
该结论是当前命名文件调查，不声称穷尽证明整个磁盘没有其他交付。
Hard EO 新 MERGE_UPLOAD 及 SAR 布局转换节点依据正式 chapter4.tex 纳入接口测试。
测试合同 SAR 30/32、Hard EO 7/7、Soft EO 5/4；生产适配器不硬编码这些数量。
所有当前接口测试时间、功率及周期都标记 TEST_ONLY，来源文件只用于结构核查与溯源，
不把观察到的最大值或表格均值自动解释为 WCET。

## 公式—代码对应

| 论文对象 | 实现 |
|---|---|
| c 上界、EST 必要工作下界、必要后缀与 LST | model.Node.minimum_occupancy_time / Task.compute_est / compute_lb / compute_node_windows |
| HP 与自干扰按上界、NPU 非抢占 ILP | hard_rta 原资源工作量与 compute_lp_npu_blocking；可变模式 FPGA 连续排除增加依赖条件 |
| 输入版本与映射相关执行参数 | real_heterogeneous.inputs.Chapter4Input / parameter_builder；每次解码重新 analyze_static_mapping |
| CPU/NPU/FPGA 活动区间与五项积分 | activity_energy.Activity / ActivityEvaluator._integrate |
| 线性配置过渡及准备/恢复 | 旧驻留×prepare + ramp 积分 + 新驻留×restore，全归 DPR 项 |
| 长期基础界与转移流量 | calculate_activity_bounds；复用 solve_rp_transition_bound，允许显式广义边代价 |
| 驻留证书与有效交集 | 原 M3/M4-A gap 改善量保留，替换配置分项后 safe_intersection |
| LLH5 | 输入活动合同形成资源级局部代理表；固定活动量，不以完整 API 乘动态增量 |
| Soft 名义负载/字典序选择 | soft_mapping.choose_soft_mapping，Fraction 精确比较四种组合 |
| 统一等待窗口/并集延迟 | unified_admission.waiting_windows / union_length / charges |
| 当前路径扣减与未来预留 | deduct；RuntimeState.future_path_reservations；renew 时继承 |
| FPGA 在前、NPU 在后，重新检查 | unified_admission.select_and_commit |
| NPU 效用 | 同模块归一化 AoI、进度、队列、占用项及确定平局 |
| 在途资源与预测表重建 | unified_admission.replan，调用正式 hard_schedule，保留 CPU、FPGA、NPU 与已提交 Soft 占用 |
| 主线②合同 | interfaces/runtime_manager_v1.schema.json 与 runtime_interface.json |

## 能耗界修订依据

对配置前驱 u、后继 v，阶段时长分别为 p_v、d_v、s_v，
完整配置占用 r_v=p_v+d_v+s_v。边能耗为
`(p_v+d_v/2)*idle(u) + (s_v+d_v/2)*idle(v)`。
因此旧 min/max 配置界将旧端点替换为各 RP 配置功率极值；流量 LP 保持原行列频率守恒，
只改变代价系数。p=s=0 时精确退化为旧线性 ramp 公式。
计算期驻留按整个 API 计入，动态增量只乘实际活动区间总长；CPU/NPU 同样只计指定计算活动。
固定活动需求的频率项直接解析累计；NPU 持续配套 PL 基线只放在 NPU 项。
gap 仍严格是完整配置 API 和执行 API 占用之外的时间，不将准备/恢复重复算入 gap。
故 M3/M4-A 对 gap 的保证在固定映射、已完成 Job、RTA 有效的前提下保持适用。

这些界对应明确给定的固定活动场景，未声称包住上下界内所有逐 Job 随机时长的能耗。
活动 API 可以小于 RTA 上界，但须在下界与上界之间；其 EXACT 仿真使用声明的 API 场景。
配置线性过渡是显式条件功率模型，不代表真实器件 ramp 已测量。

## 可变执行时间的安全窗口

执行/重构上界继续用于路径需求、HP/自干扰和最大占用；有效下界用于 EST 与必要后缀。
LST 为 D 减必要后缀，下界减小只扩大开始窗。候选占用的结束端继续使用上界，
carry-in 仍按原保守扩张构建，NPU 不进入 FPGA/Rec 候选。
因而与把上界直接当 EST 相比，不会据过晚的最早时刻删除潜在阻塞。
连续同资源排除仅在全部其他前驱已属于前一节点祖先时启用；一般汇合继续保守计入。
固定模式未提供下界时与历史结果兼容。

这是给定持续时间范围、独立专用资源和共享等待已包络条件下的扩展；
DMA/CDMA/DDR/Buffer 的未建模竞争不被这些窗口自动消除。正式输入需显式提供包络或隔离依据。
小整数上下界枚举用于核对实现覆盖，不替代所有实际硬件执行的数学证明或 WCET 标定。

## 在线预算安全与历史差异

旧 CPU/FPGA 准入基于预测首配置时刻、Rec/RP 方向延迟及未释放裕量；没有实现最新论文的
完整未来 Job 累计预留。它作为历史协议继续保留，历史输出不改写。
UnifiedRuntimeSimulator 显式启用新协议；含 NPU 的输入自动启用新协议。

新版对未开始节点构造 `[ready_lower, release+LST+1)`，在途非抢占节点使用固定完成时刻，
CPU 使用扣除已处理量后的剩余需求；可变 CPU 场景采用更保守的零残余下界。
FPGA 在同 RP 按完整批次占用、其他 RP 按配置占用取交，再取路径并集；
RP 释放可能暴露的低优先级 Rec 阻塞另作最大值预留。NPU 只产生专用资源直接并集延迟。
覆盖当前 Job 及占用结束前可能释放的未来 Job。提交按同一 cost 扣减/预留，后续动作重新分析。
新建 Job 使用 base 减已有预留，并将该预留从未来表转入 Job；已有扣减不会因重规划恢复。

该机制的安全性仍依赖等待窗覆盖、正确处理需求与共享干扰假设；短窗口零 miss 不能单独证明无限安全。

## 已执行结果

- 具名 DAG 测试闭环：2 个唯一候选、2 个 RTA 通过。
- winner 在测试模型下确认 EXACT：循环500 tick（测试 tick=1ms），功率7.202mW；上界覆盖。
- 同场景600 tick混合运行：完成2个Hard Job和8个Soft Job。该数字是测试参数结果。
- 另测含实际 Hard FPGA 活动的具名映射，DPR/动态分项均非零，EXACT被界覆盖。
- 全 FPGA 候选保留为 RTA_UNPROVEN，未删掉或调整任务以让其通过。
- 定向测试覆盖：跨 ramp 分割守恒、CPU 抢占后活动坐标、映射相关 MERGE、
  Soft 四组合、FPGA扣减后NPU重新拒绝、未来预算不重复使用与续建继承。
- 最终相关联合回归179 passed（无失败）；补充的输入检查4 passed。
- PowerShell 入口 Dry-run 通过。具名 DAG CLI 续跑核查：候选缓存命中2次、重新评价0次；
  EXACT继续确认7.202mW，混合运行从200 tick继续到600 tick，完成计数为Hard 2、Soft 8。
  接口必填字段与JSON规范化SHA校验通过。
- 没有执行384候选正式搜索或正式大规模混合仿真。

## 交付与剩余工作

主线②接口包含三任务合同、Hard映射、Soft类别/目标RP、资源ID与控制核、释放参数、
RTA路径余量、上下时长、实际活动场景、初始配置、功率、模型/来源版本及动作预算协议。
NPU action、完成推进、预算与重规划已有模型实现，不再长期标为不可接入。

正式数值实验仍需填充最新图合同与参数、固定正式周期/Deadline/Offset、确认共享通路包络。
当前没有将测试数据冒充这些正式参数。开发板 Backend、真实完成通知及板端时序认证仍属于主线②。
来源清单、活动能耗与界的有效性范围、未来预留账本和在线数据/模型就绪条件应随接口一并由主线②核对；
模型内就绪队列默认代表数据及模型条件已经满足，不替代 Backend 的 Buffer/租约检查。
运行/续跑命令和输出约定见 `experiments/real_heterogeneous/CHAPTER4_README.md`。
