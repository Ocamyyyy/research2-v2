# 联合Hard周期与自然ImageMake场景筛选

本目录是新的独立研究，旧15.007s正式实验、论文图及四RM功能参考保持原样。
目标先找自然M2/四RM；按用户后续放宽，找不到时接受自然启用ImageMake的自由映射场景。
没有改测量时间、活动比例、功率、资源资格、初始Bypass或任何正式RTA/调度/能耗公式。

## 已实际完成

- EO周期6/8/10/12/15/20/30/40/60s × SAR周期60/90/120/150/180/240s：54组，216次参考评价，113次RTA通过、0计算错误。
- 追加4组截止期，16次参考评价；只改变Deadline，所有D≤T。
- 6次有针对性搜索：4×64和2×128搜索内唯一候选；每场景另有相同的≤48局部准备。
- 跨缓存副本去重后971个不同输入—映射对。保留RTA未证明候选和早期两份墙钟耗尽的180s窗口。
- 6个winner及6个可行M2对照均通过正式规范周期检测，取得Hard-only EXACT；没有有限窗口代替真值。
- 两个新预声明130.001s窗口完整通过，Soft周期60s和15s；均自然启用Soft ImageMake。

原始输出（未默认提交Git）：`experiments/real_heterogeneous/output/joint_period_pilot_001/`。
精简可交接证据：`selected_candidate/`，输入、RuntimeManager、实际Trace、RTA/能耗、筛选CSV和报告齐备，无pickle。

## 当前推荐进入正式对照的场景

|任务|周期/ms|截止期/ms|Offset/ms|优先级|
|---|---:|---:|---:|---|
|Hard EO|15000|15000|0|高|
|Hard SAR|180000|90000|0|低|
|Soft EO|60000|沿用原模型|7300|软实时|

Hard RTA：EO11941ms、SAR86877ms，截止期余量3059/3123ms。
Hard能耗界[810.581212,819.094959]mW；EXACT818.948937mW，真实规范循环180000ms，暂态循环起点5461ms。
这是给定固定活动假设下的Hard-only模型值，不含Soft新增功耗，不是板级实测或全局最优。

Soft60s实际窗口：Hard完成10个（EO9/SAR1），Soft完成2/3请求，末尾1个在途未丢弃；
FFT6、NMS9、ImageMake3个计算启动，RP0跨功能切换6次、Soft配置复用2批，Hard miss0。
Soft15s对照：Soft9个完成，ImageMake9、NMS18、FFT6，复用16批。
RP1只驻留ImageMake，没有M2↔ImageMake切换；不能称作四RM覆盖。
更长窗口与不同Soft负载仍由正式手动实验验证；有限Trace不等于混合系统长期收敛证明。

## 为什么仍不选M2

M2不是全部因RTA排除。推荐场景内，上界最好的M2候选也通过RTA（EO14149/SAR80460ms），
但上界827.545056mW高于winner819.094959mW；独立模型EXACT827.350923mW也高于818.948937mW。
部分其他M2替换则RTA未能证明。见m2_comparison.csv、各case候选与错误记录；没有证明所有M2方案都更差或不存在目标场景。
代表Hard ImageMake CPU10–12ms、FPGA API含DPR约321–322ms；Soft ImageMake CPU为57ms，前置ImageRead才是1198ms。
不能混用两种工作负载参数，也没有为启用RM而修改参数。活动比例仍是冻结假设，M2实际活动标定应独立开展。
Soft60s四种实现的名义负载见soft_mapping_loads.csv：全部CPU时最大负载0.232028，
选择ImageMake到RP1后为0.231553，所以原min-max规则自然选择它；这不是人为降低执行参数。

## 算法与预算口径

`core.py`仅适配周期/截止期、恢复合法种子并调用正式静态适配器/RTA/能耗界。
`runner.py`提供分阶段小规模筛选、确定性局部邻域、原四算子fixed-uniform和事后Trace。
`qha_search.run_mapping_search(additional_initial_mappings=...)`是向后兼容的多种子入口；默认调用序列不变。
所有新正式方法共用TIME_FIRST、旧能耗winner、实际M2参考和合法四Hard RM种子，以及同一局部准备的最好可行种子。
没有固定Batch基因或覆盖约束。每方法384个搜索内唯一候选请求，可能命中共同局部缓存；
局部准备、实际新RTA次数、缓存命中和总不同映射另报，不能把384请求当成384次新RTA。
四LLH概率仍各1/4；不改Q-bit数学、精英及原父代顺序补充后代规则。
合法M2和无M2初始条件对QHA/Random/LLH-only完全相同，不额外照顾某方法。

## 用户手动正式实验

配置 `selected_candidate/formal_config.json`：固定EO高优先级，3方法×Search Seed91811/91812，共6次搜索、24个Soft窗口。
与小规模Seed91801独立；Soft60/30/15/9s、Offset7300ms，窗口360001 ticks，墙钟上限900s。
大预算若改变winner并失去ImageMake，必须原样报告，不能用旧winner或验证结果替代。

```powershell
Set-Location 'D:\Workspace\research2-v2-formal-eo15'
# 先获取本轮交接提交并切换到交付消息中的新SHA；此处复用已存在的Python环境
$py = 'D:\Workspace\research2-v2\.venv\Scripts\python.exe'
$config = 'experiments\real_heterogeneous\period_joint_screen\selected_candidate\formal_config.json'
$out = 'D:\Workspace\research2-v2\experiments\real_heterogeneous\output\joint_period_formal_001'

# 必跑：只验证合同与矩阵，不启动搜索
& $py -u -m experiments.real_heterogeneous.period_joint_screen.formal `
  --config $config --output $out --dry-run

# 用户首次正式运行
& $py -u -m experiments.real_heterogeneous.period_joint_screen.formal `
  --config $config --output $out `
  *>&1 | Tee-Object -FilePath "$out.log"

# 中断续跑；保留全部缓存和结果
& $py -u -m experiments.real_heterogeneous.period_joint_screen.formal `
  --config $config --output $out --resume `
  *>&1 | Tee-Object -FilePath "$out.log" -Append
```

搜索重放控制流程并读取已评估缓存，EXACT从保存状态续算；完整窗口SKIP，未完成窗口明确重跑。
每次有RUN编号、代/唯一预算、RTA通过数、当前上界和逐窗口进度；异常独立保存在errors，不静默删样本。
不要对本新数据结构调用旧eo_priority.postprocess；完成后交回本目录summary.json/runs.csv和原始子目录分析。
本轮未执行上述正式6次搜索或24窗口。旧15.007s正式结果与新场景周期不同，不直接比较功率推导算法节能收益。

## 小规模筛选复现（不是正式批量）

```powershell
$p = 'experiments\real_heterogeneous\period_joint_screen'
$s = 'experiments\real_heterogeneous\output\joint_period_reproduce_001'
& $py -m experiments.real_heterogeneous.period_joint_screen.runner --output $s --stage screen --dry-run
# 用户确需重现时按screen → search → refine/指定search → soft → report顺序；已有原始结果无需重复计算。
```

当前candidate是模型验证后备场景，Backend的共享锁/Buffer/DDR/输入资格等条件仍需独立检查；NPU Session不禁止DPR。
