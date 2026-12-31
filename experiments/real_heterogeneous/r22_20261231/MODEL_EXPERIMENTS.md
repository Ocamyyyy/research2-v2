# r22 论文抽象模型实验入口

本文件是本轮模型实验的入口。原 README 的 preparation 阶段结果和命令属于历史审查，完整保留，不作为当前模型实验的部署门禁。

## 已冻结的口径

- 配置：`model_config.json`。主输入为已审核参数 A，SHA256 `a470710891444d346453b48346a31f02e1a933bcc899afc55132703977b24049`。经验预留预算不是理论 WCET；零下界不是实测 BCET。
- Hard EO：周期 60001 ms、截止期 60000 ms、高优先级；Hard SAR：周期 180001 ms、截止期 180000 ms、低优先级；均 Offset 0。
- 两个 Soft EO：周期 15000/60000 ms、Offset 7300/14800 ms。固定窗口 `[0,300001)` ms。不展开超周期。
- BUDGET 使用完整预留需求；MEASURED_REFERENCE 使用独立保存的服务/API参考需求，完成事件发生后才反馈。参考模式不是随机真实执行分布，更不是板测结果。
- 50%计算活动模型保持不变，活动时长独立于预算裕量。搜索为 Hard-only 长期安全上界；混合窗口结果单独报告，不充当 EXACT。
- 每个候选必须具有 Hard FPGA 节点及三种计算 RM 的名义资格；最终 winner 在固定混合 Trace 中再次核验实际计算事件。FFT/IFFT 合并，Bypass、初始化和仅配置不计数。不合格 winner 保留，不事后换成次优映射。
- 所有方法相同初始化、合法域、场景和预算。原 TIME_FIRST 可能不满足新增实验资格，单独保留；公共可行参考映射由统一参考池生成，计入候选预算。不声称是全映射空间的最优参考。
- QHA 四算子 fixed uniform，population16、iterations12、phase1、elitism0.125；唯一预算384、最大请求预算有限。Random/LLH-only 共用评价器。

## Bypass 驻留功耗

两个 RP 初始均为 Bypass。无 FPGA 执行时仍持续计入 RP0 **0.154 mW**、RP1 **0.304 mW**，合计 **0.458 mW**。一个 RP 无任务也不能漏记。加载新 RM 后按实际驻留状态计量，空闲或窗口开始不自动恢复 Bypass。配置过渡按原模型处理，避免重复计量。

## 模块及安全边界

- `model_protocol.py`：实验资格、门禁、上下文缓存、真实计算覆盖检查、NPU等待观测。
- `feedback.py`：可选因果完成反馈；已发生的节省才可回收，超额占用逐步扣减，保留在途动作及未来 Hard 预算承诺。使用保守剩余工作包络限制新增 Soft 动作，不引入硬件全局锁。
- `model_suite.py`：screen/search/formal/stats，实时进度及恢复。
- `model_parameter_sets.py`：分别生成 A/B 参数及清单，不混用；B 为独立敏感性输入。
- `model_stats.py`：读取完成结果，生成 CSV/JSON 和中文600dpi JPG、矢量PDF；未完成正式搜索时不伪造统计或图。

生产接口仅增加默认关闭的钩子；原理论运行模式保留。Hard 仍按每节点每 Job 重构的保守口径，Soft 复用沿用原规则。反馈预测只使用预算及已经观测的事实，不向规划器提供未来真实完成时间。超预算意味着经验需求假设被违反；记录失败并暂停相应 Soft 准入，不能宣称仍获原硬实时保证。

`MODEL_EXPERIMENT_READY=true` 与 `DEPLOYMENT_APPROVED=false` 可以同时成立。模型场景已经通过可行性筛选，允许用户启动论文模型实验；物理共享域、设备保护及并行板测证据仍须部署侧核验，不自动生成或替换认证合同。不启用真实/虚拟设备保底方案。

## 已实际完成

当前输出：`experiments/real_heterogeneous/output/r22_model_004/`。

27个参考映射资格评价、一份合格参考映射的两种完整窗口、一次2候选 QHA Smoke。两模式均实际计算 FFT 2、NMS 25、ImageMake 25 次；Hard 完成7、deadline miss0；两个Soft流完成20/20、5/5，无丢弃，NPU就绪至提交等待最大0ms。这不代表物理 NPU 无等待，也不是长期保证。BUDGET DPR6次，参考反馈模式5次。

尚未执行384候选正式搜索及30次对照。参考映射的安全界为686.8227536 mW，状态仍是 BOUND_ONLY，不是完整循环确认的 EXACT。

## PowerShell

```powershell
Set-Location 'D:\Workspace\research2-v2'
$python = '.\.venv\Scripts\python.exe'
$module = 'experiments.real_heterogeneous.r22_20261231.model_suite'
$config = 'experiments\real_heterogeneous\r22_20261231\model_config.json'
$output = 'experiments\real_heterogeneous\output\r22_model_004'

# 配置及正式矩阵检查，不执行搜索
& $python -m $module --stage formal --config $config --output $output --dry-run

# 可选：先完成一个384候选搜索；仍由用户手动启动
& $python -m $module --stage search --method QHA --seed 92511 --budget 384 `
  --config $config --output $output --resume *>&1 |
  Tee-Object -FilePath "$output\single-search.log" -Append

# 正式30次：三方法 ×10个配对种子，最多11520次唯一候选评价
# 已完成的同身份搜索会SKIP；上述单次QHA若完成，不重复计算
& $python -m $module --stage formal --config $config --output $output --resume *>&1 |
  Tee-Object -FilePath "$output\formal.log" -Append

# 中断后续跑：重复上面的formal --resume命令
# 统计及绘图，不执行搜索
& $python -m $module --stage stats --config $config --output $output *>&1 |
  Tee-Object -FilePath "$output\statistics.log" -Append
```

正式规模最多60个最终映射混合窗口，完全相同输入/映射/模式/窗口的见证可明确标注复用。候选搜索恢复通过确定性回放读取已完成缓存，运行时部分窗口则从真实保存状态继续，不从时间0重复仿真。每次窗口调用有墙钟预算，PARTIAL_WINDOW 需再次 resume，不自动冒充完成；异常、短预算和不合格结果保留在统计中。

当前输出已经完成 screen，无需重跑；新配置使用新的输出目录并先手动执行 `--stage screen`。参数、协议或代码指纹冲突会拒绝恢复，不能删除检查强行复用旧缓存。已有一次门禁持久化修复记录在 `gate_metadata_fix_audit.json`，原 Trace 和候选评价未更改。
