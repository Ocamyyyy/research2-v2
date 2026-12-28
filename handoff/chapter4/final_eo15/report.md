# 第四章正式真实异构任务实验结果

## 完整性与评价口径

12/12搜索完成，4608个唯一候选；窗口状态：{'COMPLETE': 18, 'NOT_RUN_NO_RTA_PROVEN_MAPPING': 18}。
EO优先的18个窗口均完成；SAR优先的18个窗口因六次搜索均无RTA可证明映射而未运行，保留全部失败候选。
这不是SAR优先真实系统必然不可调度的证明。没有静默删除或补造36个成功窗口。
6个能耗评价均为PARTIAL，EXACT=0。Hard-only长期安全界、有限混合窗口指标分别报告。
旧exception.log属于已恢复的历史路径故障；以最终summary和窗口完成标记判断当前状态，原日志保留。

## 方法对比（每方法两次配对搜索，描述性统计）

|优先级|方法|候选RTA通过率/%|平均上界/mW|上界总体标准差/mW|
|---|---|---:|---:|---:|
|EO_FIRST|QHA|68.620|826.2166258804559|0.04789978168395237|
|EO_FIRST|RANDOM|1.823|847.0220302665145|3.4620175196304785|
|EO_FIRST|LLH_ONLY|84.635|831.9154343642431|2.7891411674551705|
|SAR_FIRST|QHA|0.000|None|None|
|SAR_FIRST|RANDOM|0.000|None|None|
|SAR_FIRST|LLH_ONLY|0.000|None|None|

QHA平均训练上界最低；只表示当前候选预算内训练目标表现。安全区间互不相交时才证明长期支配，详见comparisons.csv。
无足够独立Task Seed，不能据两次搜索声称统计显著优于其他算法。收敛横轴为唯一候选评价次数；SAR优先无有限评分，不绘造收敛曲线。

## 推荐场景与能耗

按训练上界选择 `EO_FIRST_d15000_free_QHA_s91502`，不读取Soft验证功率或功能覆盖选优。
功率界[819.906151,826.168726] mW，状态PARTIAL；不宣称全局最优。
对TIME_FIRST，上界评分下降4.3548%；由安全界推导的模型长期功率下降范围[4.3548%,5.0799%]。
该范围依赖固定活动/功率及RTA模型假设，不是板级实测节能百分比，也不是完整状态循环EXACT结果。
能耗图将CPU、NPU配套PL、FPGA动态增量的解析固定项与驻留/DPR范围区分；分项上界叠加只是保守包络，不应冒充实际能耗分解。
相对TIME_FIRST，CPU计算功率下降约43.054mW，RM动态增量增加约11.633mW；驻留基线和重构变化见power_deltas.csv。
NPU配套PL功率项保持约555.247mW；因此不能把优化收益归因于NPU功率变化。

## 最终映射的混合调度表现

|Soft周期/ms|完成/释放|窗口完成率/%|平均响应/ms|Hard miss|重构启动|Soft复用批次|
|---:|---:|---:|---:|---:|---:|---:|
|60000|6/6|100.000|3299.000|0|51|0|
|30000|12/12|100.000|3299.000|0|51|0|
|9000|39/40|97.500|3310.692|0|51|0|

9s负载的窗口末尾未完成Job是右删失，不能直接解释为丢弃或稳态失败。Hard实际响应与RTA上界分别在job_responses.csv/hard_rta.csv。
推荐方案Soft选择CPU/NPU实现，Soft FPGA批次数为0；不能据此展示批处理收益或配置复用收益。其他方法的候选可能有复用，保留为对照，不替换主winner。
观察到的正常跨RM切换不依赖M2；不增加四RM门槛。硬件功能验证可另用实际四RM对照，但不是能耗最优主方案。

## TIME_FIRST与旧交接映射

TIME_FIRST长期固定项/安全界已从原候选缓存提取；混合Trace对照状态：PENDING_MANUAL_TARGETED_CHECK。
若仍为PENDING，只为推荐场景提供三个Soft负载的手动补充命令（README），不自动执行耗时仿真。补充前不报告优化前后Soft性能改善。
若已导入补充Trace，逐负载对照见baseline_comparison.csv；只比较共同完整窗口，不推断长期收敛。
与旧交接候选的映射变化6个节点，详见delivery/mapping_changes.csv。
主线②应更新Hard映射/RTA与各路径初始余量、Soft实现、对应活动参数及接口哈希；不修改在线调度核心。
delivery/runtime_interface.json保留原schema与语义，仅经SHA校验把跨Windows工作树来源路径转成仓库根相对路径。

## 剩余边界

- SAR-first failure is absence of an RTA proof within evaluated mappings, not proof of true infeasibility.
- All reported power intervals are Hard-only; mixed runtime statistics include Soft.
- Only two search seeds; no statistical significance/generalization claim.
- Current-resume wall times exclude historical failed attempts; cannot infer full cold-start cost.
- Unfinished Soft releases at the right window boundary are censored, not automatically dropped.
- 模型RTA/短期仿真不等于开发板硬实时认证；共享设备锁、Buffer、DDR、模型切换与活动假设仍按合同执行。
