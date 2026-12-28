# 第四章算法与主线②接口

入口：`chapter4_runner.py`。输入：`Chapter4Input`。输出协议：
`interfaces/runtime_manager_v1.schema.json`。

## 输入与正式参数门

`configs/chapter4_test.json` 是具名 DAG 的接口测试配置：SAR 30 节点/32 边、
Hard EO 7 节点/7 边（含 MERGE_UPLOAD）、Soft EO 5 节点/4 边。
拓扑对应当前第四章，Soft 节点名称对应已交付 DAG3；**所有时间、功率、周期均是 TEST_ONLY**。
Hard EO 最新测量图合同在当前 DAG1 目录下未找到，不能把旧部署模型包当作测量合同。
`measurement_inventory.py` 输出原始交付文件、schema、graph_id 和 SHA，不自动将观测最大值转为 WCET。

正式配置使用 `ENGINEERING_ASSUMPTION`，需提供：

- 每项实现的 `bound_basis / activity_basis / power_basis`；上下界以统一整数 tick 表示。
- 每个任务 `graph_contract.path/sha256`，载入时核对节点及边集合，不硬编码节点数。
- 周期、Offset、Deadline、优先级，以及输入数据/共享资源假设。
- RP×RM 功率/兼容表、初始驻留功率、NPU 配套 PL 条件功率。
- 明确共享干扰计量为 `INCLUDED_IN_UPPER_BOUND` 或 `ISOLATED` 并附证据来源。

`configs/chapter4_formal_pending.json` 故意不可执行，记录正式缺项。
节点可用 `implementation_ref` 引用共享参数集；映射相关归并节点用
`mapping_dependent_cases` 指定条件与相应时间、活动合同。每个候选解码后重新构造参数和正式 RTA。
CPU 在线动态分配要求该实现对两个计算核均合法，控制 CPU 不进入资源集合。

## 时间与能耗

上界用于处理需求与干扰，下界用于 EST 与必要后缀，再由 Deadline 构造 LST。
未给下界时保持旧固定时长模式。上界向上取整，下界向下取整；`tick_ns` 明确物理尺度。
保留“RTA 未证明”状态，不把充分检验失败称为真实不可调度。

`Activity` 单独描述 API 内有序、不重叠的计算活动区间及 DPR 的准备/配置过渡/恢复时长。
正式模型当前要求显式声明 `OLD_IDLE_LINEAR_TRANSITION_NEW_IDLE`：准备按旧 RM 驻留功率，
配置加载按旧/新功率线性过渡，恢复按新 RM 驻留功率；三段合计为 DPR API 占用。
这是假设下的设计估算，其他阶段功率模型需单独适配，不能隐式套用。

五项分别为 CPU 计算、NPU 计算（可含明确的持续 PL 基线）、FPGA DPR、非 DPR 区间 RM 驻留、
RM 实际活动动态增量。DPR 的准备和恢复已归入重配置项，不再次计入驻留项；Rec 不额外计费。
CPU 被抢占时活动区间使用已获得处理量坐标，FPGA/NPU 使用各自 API 起点坐标。

基础界保持实际 API 执行期驻留与 API 外 gap；动态工作量按固定活动需求解析累计。
转移边能耗为 `(prepare + transition/2)*old_idle + (restore + transition/2)*new_idle`。
复用原转移频率守恒 LP，M3/M4-A 仅收紧 API 占用之外的 gap。当前界针对**明确给定的固定活动场景**，
不是所有允许时长实现的统一能耗包络。RTA 可以用更大上界，能耗场景时长必须处于其上下界内。
完整规范状态循环继续验证两个后续周期，各分项一致后才输出 EXACT。

## 在线协议

显式使用 `src.unified_runtime.UnifiedRuntimeSimulator`；含 NPU 的 RuntimeSimulator 自动使用统一准入。
历史 CPU/FPGA RuntimeSimulator 默认继续原协议，历史输出不被修改。

完成/释放/就绪和 Hard 提交先处理。之后按 FPGA → NPU 顺序，对每个动作重新生成窗口、
检查所有当前与占用结束前可能释放的 Hard Job 路径，再扣减/预留和重规划。
窗口并集防止同一路径同一时隙重复收费；FPGA 另考虑释放 RP 时的低优先级 Rec carry-in，NPU 无此项。
未来预算以 `(task,release,path)` 保存，Job 续建时继承并移除已转入的预留。
在途 CPU 获得的处理量、FPGA/Rec/NPU 非抢占占用和已有 Soft 动作均保留。

NPU 规模为1，零重配置；效用保留 AoI、进度、队列收益和占用成本，同分按任务/job/节点编号。
Soft 负载均衡枚举四种 CPU/RP 实现组合：CPU 按两核平均、RP 按 e+r、Rec 按 r，
按最大负载、总负载、确定编号选择；它不是准入许可。

## 运行

```powershell
Set-Location 'D:\Workspace\research2-v2'
$script = 'experiments\real_heterogeneous\run_chapter4.ps1'

# 仅检查数据与实验计划
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script -DryRun -AllowTestParameters

# 用户可手动执行的具名 DAG 小闭环
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script `
  -AllowTestParameters -Candidates 6 -ExactBoundaries 500 -RuntimeTicks 600 `
  -Output 'experiments\real_heterogeneous\output\chapter4_test_001'

# 追加 EXACT 事件预算，并将混合运行推进到更长时间
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script `
  -AllowTestParameters -Candidates 6 -ExactBoundaries 2000 -RuntimeTicks 1200 `
  -Output 'experiments\real_heterogeneous\output\chapter4_test_001' -Resume

# 正式参数补齐后的用户运行方式；不要使用 TEST_ONLY 生成正式结论
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script `
  -Config 'path\to\confirmed_chapter4_input.json' -Seed 92001 -Candidates 384 `
  -ExactBoundaries 2000 -RuntimeTicks 100000 `
  -Output 'experiments\real_heterogeneous\output\formal_92001' `
  *>&1 | Tee-Object -FilePath 'experiments\real_heterogeneous\formal_92001.log'
```

输出含 manifest、配置快照、逐候选 CSV/JSON、代际统计、事件日志、候选缓存、
EXACT checkpoint、混合运行 checkpoint 和 RuntimeManager JSON。
`ExactBoundaries` 是本次追加预算，已有 EXACT 自动停止。
`--resume` 重放同种子搜索控制流程并复用已完成候选评价（不重复 RTA/能耗计算），
不是种群/RNG 的中途恢复；EXACT 和混合运行则从真实保存状态继续。
配置、输入来源或关键代码 SHA 改变时拒绝复用同一目录。
实时运行按1000个 tick 及结束时落盘；异常状态和 traceback 留在本次输出目录。

主线②消费 `runtime_interface.json`，调用统一窗口准入与扣减规则，而非仅凭离线 RTA 放行 Soft。
`soft_npu_action`、`npu_action_history` 和 `unified_admission_ledger` 提供动作/预算证据。
所有结果是参数与共享资源假设下的模型验证，不是开发板完整硬实时认证。
