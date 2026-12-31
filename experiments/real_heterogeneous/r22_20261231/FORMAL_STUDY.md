# r22正式30次实验

本轮已明确授权Codex运行完整30次，与此前仅提供长实验命令的阶段不同。场景固定，不继续调参或搜索场景；用户不需要再次确认启动。

## 冻结协议

- Hard EO T/D=60001/60000ms、高优先级、Offset0；Hard SAR T/D=75001/75000ms、低优先级、Offset0。
- Soft EO1/EO2周期15000/60000ms，Offset7300/14800ms；窗口300001ms。
- r22参数A SHA：`a470710891444d346453b48346a31f02e1a933bcc899afc55132703977b24049`，时间/功耗/活动口径和M2合法域不变。
- 配对Search Seeds：93601—93610，独立于前期92511筛选种子。QHA/Random/LLH-only各10次，每次384单次去重候选，合计预算11520。跨run的相同映射不冒称全局互异候选。
- QHA沿用四算子fixed-uniform种群框架，population16、iterations12、phase1、elitism0.125，实际Q-bit旋转0次。不宣称自适应学习。
- 三方法共享同一顺序初始化：原始TIME_FIRST、新同资格TIME_FIRST、旧公共合格初始化，去重后计入384预算。没有以旧797mW winner热启动某一种方法。
- 只以原长期安全上界选择每次winner。最终推荐在验证前按最低训练上界锁定；同分依次比较最小Hard RTA余量比例、规范mapping、方法、seed。验证失败不换seed或换次优mapping。
- 2%不作启动门槛。混合验证失败不从训练结果统计中删除，统计计划在搜索前保存为`analysis_plan.json`。

## 同资格TIME_FIRST

沿用节点完整执行+重构占用时间准则，评价映射相关参数后求Hard节点需求总和。有限候选池包含：原始TIME_FIRST、所有单/双Hard FPGA替换、单FPGA加一次CPU资源替换，以及原CPU-first参考。共1613个去重映射，M2仍在其中。

仅按总时间和规范mapping排序，依次检查名义资格、正式RTA和完整混合窗口。首个合格者为参考，不按功耗排序。当前选择总需求55096ms，长期功率界810.836399mW；与旧公共初始化功率相同是计算结果，选择来源独立。它是有限池的时间优胜者，不是全局时间最优或全局最短makespan。

原始无Hard FPGA的TIME_FIRST保留为补充对照，和同资格参考分别报告。旧公共初始化也完整保留。

## 运行与恢复

同一输出目录只运行一个组织进程；本次执行期间不要另行并行启动同目录的resume。只读日志查询可以另开PowerShell窗口。

```powershell
Set-Location 'D:\Workspace\research2-v2'
$python = '.\.venv\Scripts\python.exe'
$module = 'experiments.real_heterogeneous.r22_20261231'
$config = 'experiments\real_heterogeneous\r22_20261231\formal_config.json'
$output = 'experiments\real_heterogeneous\output\r22_formal_three_rm_001'

# 只检查协议，不计算
& $python -m "$module.formal_campaign" --config $config --output $output --dry-run

# 首次/断点恢复整个流程：已完成搜索SKIP，不重复RTA；部分窗口从真实状态续算
& $python -u -m "$module.formal_campaign" --config $config --output $output `
  --stage all --resume *>&1 | Tee-Object -FilePath "$output\campaign.log" -Append

# 也可分阶段恢复（只执行需要的阶段）
& $python -u -m "$module.formal_campaign" --config $config --output $output --stage searches --resume
& $python -u -m "$module.formal_campaign" --config $config --output $output --stage validate --resume

# 只读查询
Get-Content "$output\search_progress.json"
Get-Content "$output\validation_progress.json"
Get-Content "$output\validation.log" -Tail 15 -Wait

# 重建统计和600dpi JPG、矢量PDF、源CSV；不执行搜索
& $python -m "$module.formal_campaign" --config $config --output $output --stage analyze --resume

# 最终导出与只读观测重放：已完成、已核验的窗口自动SKIP
# 此命令可能计算推荐映射的两种完整观测窗口，不是纯绘图命令
& $python -u -m "$module.formal_finish" --output $output *>&1 |
  Tee-Object -FilePath "$output\finish.log" -Append
```

正式执行使用4个独立工作进程、每run独立候选缓存。同一窗口内所有方法相同时间/资源/策略；并行只影响墙钟成本，CPU时间单独记录。Windows短暂缓存替换冲突最多原地重试8次，不生成另一个候选、不重置随机种子。不可恢复错误完整保存，不自动挑新seed。

运行时按完整输入、映射、代码和模式分组：30个winner对应22个不同mapping。完全相同的确定性窗口可以复用，记录来源及SHA，不计成新执行的独立窗口；不同mapping全部独立验证。最多20个240秒窗口片段，未完成仍是PARTIAL_WINDOW，不能冒充完成。

## 输出

- `campaign_manifest.json`、`campaign_config.json`、`shared_initials.json`、`analysis_plan.json`：冻结协议和来源。
- `baseline/`：1613个时间排序候选、RTA尝试、合格/原始/旧初始化三参考及两个实际窗口。
- `search/`：30份原始候选、算子/代际/收敛记录、缓存及结果；每次winner不改写成替代解。
- `validation/`：22个mapping分组的完整窗口、资格与NPU等待；有来源复用时明确标记。
- `statistics/`：全部训练统计、同seed配对胜负、符号检验/Holm校正、资源利用率和运行时资格。未通过窗口不被悄悄删除。
- `figures/`：中文600dpi JPG、矢量PDF和源CSV。标准差阴影不同于能耗安全区间。
- `recommendation/`：按锁定规则的推荐结果、RTA/初始路径余量、Hard/Soft映射及接口候选。
- `recommendation/simulation_reference/`：观测重放的逐节点时间线、Hard预测表/余量快照、Soft动作预留、准入ledger、Job/资源/NPU等待及完整JSONL。
- `source_manifest.json`、`source_snapshot/`、`RESULT_SHA256.json`、`SHA256SUMS`：实际源码和结果清单。Git基础版本外的工作树改动用文件SHA和快照明确记录。

观测重放不读取未来真实需求，并逐项比较正式窗口的执行Trace及Job统计。预测表是事件边界上的Hard预算预测，不捏造Soft CPU未来调度；Soft已提交动作预留另存。原子批次内不能观测到的逐节点硬件开始时刻不编造。

当前v1接口Schema的所有断言由本地严格校验器覆盖；遇不支持的校验关键字会拒绝通过，不假装实现通用JSON Schema引擎。

## 适用范围

能耗目标及安全界为给定参数下的Hard-only设计级功率；Soft混合窗口是外部调度验证。BOUND_ONLY、有限窗口与EXACT分开，未确认规范状态循环则EXACT为N/A。NPU功耗是配套PL口径。

部署接口是候选，不是认证合同。实际共享设备域、CPU物理绑定、DMA/DDR与Buffer保护、r22软件模式及多SAR Job缓存/归档适用性仍待板端复核。300001ms仿真包含4个SAR Job，不自动认定当前板端缓存条件覆盖该释放数。不启用保底方案，不覆盖旧合同或冻结标签。
