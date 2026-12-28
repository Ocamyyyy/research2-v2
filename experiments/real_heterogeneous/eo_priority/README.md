# EO 高优先级、短周期与巨大 H 联合实验

**2026-12-28 正式协议更新：已取消自然四 RM 的强制验收，停止此前筛选。**
采用EO T/D=15007/15000 ms、SAR T/D=120011/120000 ms；Soft 60 s/O=7.3 s，
并保留30/9 s负载和两种Hard优先级对照。以下旧筛选结论仅作历史研究记录。
正式运行请以 [RUN_MAIN_SCENE.md](RUN_MAIN_SCENE.md) 为准；仍使用 `natural_eo15_formal.json`，
无任何覆盖约束，不替换已选winner。当前候选已满足新的有限Trace条件，尚未取得长期EXACT。
Ubuntu交接入口为 `handoff/chapter4/UBUNTU_REAL_PILOT.md`。

**当前结论：尚未找到“无覆盖约束的能耗优化 winner 自然执行四 RM”的已验收主场景。** 不能用覆盖型参考映射替代优化结果，也不能因为期望使用 FPGA 就修改冻结参数。

本目录复用原 RTA、四算子 fixed-uniform 搜索、活动能耗界、规范周期检测和统一在线准入。不修改 src 或既有算法数学语义。旧 SAR 高优先级输入/结果保持原样。

## 三条口径

1. **优化主结果**：`coverage=false`、`initial_policy=TIME_FIRST`；所有 capability 合法资源均可变异；以有效长期功率上界选 winner。Soft 随后按原负载均衡选择，Trace 只作事后验证。不会用四 RM 或验证功率重新选择 winner。
2. **覆盖型参考**：`--coverage` 只用于功能/可行性对照，不称为无约束最优。本轮证明 EO 高优先级可以使合法覆盖映射满足 30 s 截止期，但这不代表该映射能耗最优。
3. **评价精度**：EXACT 仅来自完整规范状态循环及既有后续验证；大 H 预算耗尽返回 PARTIAL。有限均值不填充 EXACT，也不收紧证明级界。

“最优”目前只指已评价候选中最低 BOUND_UPPER，不是全局最优，也不一定是真实长期功率最低。合法映射约 `39531097362172608` 种，当前实现没有全局最优性证明。

## 周期不再全部取 120 s

- 原 120 s/120 s：只保留为优先级及功能对照，便于取得 EXACT。
- 大 H 对照：EO 120007 ms、SAR 120011 ms，GCD=1，H=14402160077 ms，约 166.69 天。
- 短 EO 候选：EO 10007/12007/15007/20007/30007/40007 ms，D 分别为 10000/12000/15000/20000/30000/40000 ms；SAR T=120011 ms、D=120000 ms。
- Soft 基准 T=60000 ms、Offset=7300 ms；负载对照 T=30000/9000 ms。均保持 Offset 不变，不做取模改变首次释放。

例如 EO 15007 ms、SAR 120011 ms 的 H=1801005077 ms，约 20.84 天。Hard-only 优化不需要展开这个 H。Soft 的不同到达负载也不反馈 Hard 搜索。

## 模块和数据

- `cases.py`：不可变参数签名、按应用/外部节点 ID 恢复映射、优先级及周期配置。
- `short_periods.py`：参考映射的短 EO RTA 筛选。
- `natural_screen.py`：预先列出六组周期，无覆盖约束搜索；先冻结 winner，再做自然覆盖验收。
- `runner.py`：统一 QHA/Random/LLH-only、相同初始基线与唯一候选预算、RTA、能耗、EXACT、混合 Trace、运行级 resume。
- `large_h.py`：累计边界预算、正式状态 checkpoint 续算及连续运行交叉验证。
- `metrics.py` / `postprocess.py`：能耗分项、严格区间支配及有限窗口统计，不将缺失 EXACT 填成估计。
- `archive.py`：只导出小型 JSON/CSV/Trace，排除 pickle 和缓存。
- `results/`：全部参考失败结果、自然筛选结果以及选定的小规模运行；具体索引见中文报告。

旧映射不能直接复用旧内部 task_id。`Chapter4Input` 按优先级重排 Hard 任务；小编号优先，RTA 要求 `task_id==priority`。本目录始终按应用名和外部节点名重建映射。

`RuntimeManager` 接口保留 `MODEL_ONLY_NOT_DEPLOYMENT_APPROVED`：测量不是理论 WCET，活动时长仍为明确假设，DEVICE_IO_LOCK、Buffer/SDK INPUT 租约、DDR 和模型切换等板端条件没有被本轮证明消除。

## 用户手动命令

以下不由 Codex 自动执行。先扩大无约束搜索验证自然覆盖，**不要把当前候选称为已通过四 RM 主场景验收**。

```powershell
Set-Location 'D:\Workspace\research2-v2'
$py = '.\.venv\Scripts\python.exe'
$study = 'experiments\real_heterogeneous\eo_priority'
$out = 'experiments\real_heterogeneous\output'
New-Item -ItemType Directory -Force -Path $out | Out-Null

# 短 EO、大 H、无覆盖约束：12次搜索，最多4608个唯一候选、36个混合窗口
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
  --suite "$study\configs\natural_eo15_formal.json" `
  --output "$out\eo15_natural_formal" --dry-run

# 手动运行；每次384候选，三种方法、配对Search Seed 91501/91502
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
  --suite "$study\configs\natural_eo15_formal.json" `
  --output "$out\eo15_natural_formal" `
  *>&1 | Tee-Object -FilePath "$out\eo15_natural_formal.log"

# 续跑同一配置，不覆盖已完成结果
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
  --suite "$study\configs\natural_eo15_formal.json" `
  --output "$out\eo15_natural_formal" --resume `
  *>&1 | Tee-Object -FilePath "$out\eo15_natural_formal.log" -Append

# 汇总：安全界、EXACT、有限运行时统计分开
& $py -m experiments.real_heterogeneous.eo_priority.postprocess `
  --input "$out\eo15_natural_formal"

# EO 30.007 s 的独立对照，使用独立输出目录
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
  --suite "$study\configs\natural_eo30_formal.json" `
  --output "$out\eo30_natural_formal" --dry-run

# 大 H 的真实状态续算，使用实际无约束 winner 的映射
& $py -m experiments.real_heterogeneous.eo_priority.large_h `
  --config "$study\configs\short_eo15_unconstrained.json" `
  --mapping-interface "$study\results\studies\natural_eo15_search64\soft_60000\runtime_interface.json" `
  --budgets 128 512 2048 --output "$out\eo15_large_h_manual"

& $py -m experiments.real_heterogeneous.eo_priority.large_h `
  --config "$study\configs\short_eo15_unconstrained.json" `
  --mapping-interface "$study\results\studies\natural_eo15_search64\soft_60000\runtime_interface.json" `
  --budgets 4096 --output "$out\eo15_large_h_manual" --resume
```

也可使用 `scripts/run_priority_study.ps1` 的 DryRun/Run/Resume/Report 模式。`formal.json` / `formal_coprime.json` 的长 EO 网格是历史对照，当前不推荐把它们直接作为时效性主场景。

预计工作量按预算计，不承诺固定运行时间：每组12次搜索、每次最多384个唯一评价，winner 最多10000个事件边界；随后同一 Hard 映射执行3个 Soft 负载窗口，每个请求360001 ticks，墙钟上限900 s。短周期会增加事件数；checkpoint/状态内存随事件预算增长，不会预生成整个 H。

## Resume 边界

已完成运行打印 `[SKIP]`；中断搜索从相同种子重放控制逻辑并读取候选缓存，不重复 RTA/能耗评价；EXACT 从正式序列化状态继续。尚未完成的混合 Trace 会明确重跑，不冒充真实运行时续算。不同代码、输入或预算协议拒绝混用同一运行目录；追加 EXACT 预算可使用 `large_h --resume`。

所有进度均 flush 到 stdout，兼容 Tee-Object。QHA 按代输出、超出名义代数标注 BUDGET_FILL，Random/LLH-only 按唯一候选输出；记录实际停止原因。失败场景及异常日志保留，不删除不符合四 RM 目标的 winner。
