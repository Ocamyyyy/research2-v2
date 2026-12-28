# 已冻结的第四章无约束主实验

2026-12-28 用户确认停止自然四 RM 场景筛选。主场景 EO FIRST：EO T/D=15007/15000 ms，
SAR T/D=120011/120000 ms；Soft T=60000、O=7300 ms，另有30000/9000负载对照。
H=1801005077 ms，GCD=1。不展开 H，不强制 EXACT；两种 Hard 优先级配对，SAR FIRST 保留失败结果。

正式入口沿用 `configs/natural_eo15_formal.json`，仅目的/说明更新，数值、算法和预算不变。
2种优先级×3方法×2 Search Seed（91501/91502）=12次搜索，每次最多384唯一候选，共4608次；
每个 winner 最多10000规范事件边界核查，3个Soft负载窗口，共36个360001 tick混合Trace。
窗口墙钟上限900 s，达到上限保留未完成窗口，不冒充完整验证。工作量估计不承诺耗时。
三种方法同一初始时间优先映射、资源资格、功率、预算、Soft到达；fixed-uniform四算子保持冻结。

```powershell
Set-Location 'D:\Workspace\research2-v2'
$py = '.\.venv\Scripts\python.exe'
$suite = 'experiments\real_heterogeneous\eo_priority'
$out = 'experiments\real_heterogeneous\output\eo15_unconstrained_formal_v1'
New-Item -ItemType Directory -Force -Path (Split-Path $out) | Out-Null

# 只检查正式矩阵与输入；不创建运行目录、不执行搜索或仿真
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
  --suite "$suite\configs\natural_eo15_formal.json" --output $out --dry-run
& $py -m handoff.chapter4.check_main_scene --check-rta

# 用户手动正式运行：首次运行目录必须不存在
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
  --suite "$suite\configs\natural_eo15_formal.json" --output $out `
  *>&1 | Tee-Object -FilePath "$out.log"

# 中断后续跑同一目录和同一代码/配置；不要删除已有成功结果
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
  --suite "$suite\configs\natural_eo15_formal.json" --output $out --resume `
  *>&1 | Tee-Object -FilePath "$out.log" -Append

# 后处理，不重新搜索
& $py -m experiments.real_heterogeneous.eo_priority.postprocess --input $out
```

进度保留实验编号、代/BUDGET_FILL、唯一评价/RTA、上界、事件预算、Soft窗口和完成数；stdout flush。
完成运行 SKIP；中断搜索按固定种子重放并读取已评价候选缓存，EXACT真正状态续算；未完成混合Trace显式重跑。
代码/配置改变会拒绝旧目录 resume，使用新目录，不能删除版本检查来混用缓存。
此前自然覆盖、M2诊断的原始目录都保留，但不作为本正式运行的初始候选或验收过滤器。

输出 `candidates.csv`、`generation_statistics.csv`、`incumbent_trajectory.csv`、`energy_components.json`、
分负载 `mixed_runtime.json/runtime_trace.json/runtime_interface.json`、汇总及checkpoint。
后处理输出方法/能耗/资源/Soft统计。Hard逐Job响应时间可直接由completion-release计算，
完成率为有限窗口完成数/释放尝试数（含窗口末尾未完成请求），不等于稳态成功率。
`deployment_assessment`是选定winner后的证据，无四RM门槛、不反馈搜索；复用0也保留。
BOUND_UPPER表示证明级评分；PARTIAL不填长期真值；仅规范状态循环及既有后续验证确认后输出EXACT。
有限混合Trace统计与Hard-only长期功率分别报告，不计算未经证实的长期真实节能率。

四RM覆盖作为独立硬件功能验证，M2核查独立进行，均不阻塞本命令。当前候选交接入口见
`handoff/chapter4/UBUNTU_REAL_PILOT.md`。Codex本轮只执行输入检查、Dry-run及短回归，正式批量由用户运行。
