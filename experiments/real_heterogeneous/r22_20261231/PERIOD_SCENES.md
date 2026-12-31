# SAR周期和截止期联合筛选

保持参数A、EO高优先级、M2完整合法域、50%活动假设及原BOUND_UPPER目标。所有新文件位于独立 `output/r22_joint_period_screen_001/`，不修改 `r22_model_004` 或其winner。

先完成10个场景的固定参考池筛选；每场景由上一轮142个名义合格映射与27个公开参考合并，去重后168个。每个场景先按原目标选择池优胜者，再按期望RM组合、合理余量和节能情况选择场景；不会在单个场景中按RM组合替换能耗次优映射。

本轮选择 `s75001_d75000` 做参考窗口验证及一次384候选QHA搜索。Hard EO T/D=60001/60000ms，SAR T/D=75001/75000ms，二者Offset0；Soft T=15000/60000ms、Offset7300/14800ms；固定窗口300001ms。

**384候选搜索只用原始TIME_FIRST请求及公共合格参考初始化，没有把参考池最低能耗映射直接注入为最终解。** 完整搜索后仍按原目标取最低上界，并重新检查实际Trace。M2没有被禁用；若新搜索选择M2或Trace不合格，记录真实结果，不更换winner。

## PowerShell

```powershell
Set-Location 'D:\Workspace\research2-v2'
$python = '.\.venv\Scripts\python.exe'
$module = 'experiments.real_heterogeneous.r22_20261231'
$root = 'experiments\real_heterogeneous\output\r22_joint_period_screen_001'
$scene = "$root\s75001_d75000"

# 固定参考池筛选；已有10个场景将SKIP，不重新搜索
& $python -u -m "$module.period_deadline_screen" --resume *>&1 |
  Tee-Object -FilePath "$root.log" -Append

# 参考窗口的验证/真实状态续算；仅为入围验证，不是正式搜索结果
& $python -u -m "$module.validate_screen_reference" --scene $scene *>&1 |
  Tee-Object -FilePath "$scene\reference-validation.log" -Append

# 实际384候选搜索/窗口续算；若已完成则SKIP，不重复评价
& $python -u -m "$module.model_suite" --stage search --method QHA --seed 92511 --budget 384 `
  --config "$scene\config.json" --output $scene --resume *>&1 |
  Tee-Object -FilePath "$scene\single-search.log" -Append

# 独立窗口查看进度（Ctrl+C只退出日志查看）
Get-Content "$scene\single-search.log" -Tail 15 -Wait

# 结果整理、源CSV及中文600dpi收敛JPG/矢量PDF，不执行新搜索
& $python -m "$module.period_screen_report" --output $root

# 只检查新场景下的三算法30次矩阵，不运行
& $python -m "$module.model_suite" --stage formal `
  --config "$scene\config.json" --output $scene --dry-run
```

正式30次未启动。若之后确认采用新场景，仍应使用统一预算、公共初始化、任务/Offset及参数；当前脚本中 `--stage formal --resume` 是既有用户手动入口，本轮没有执行。源代码、输入SHA变化将拒绝混用缓存。

## 结果

- `scene_comparison.csv`、`summary.json`：十个场景，全部保留，不只列成功结果。
- 各场景 `screen_candidates.csv`：包括M2映射、RTA未证明及名义不合格记录。
- `selected_scene.json`：明确选择的是场景，不是预定正式winner。
- 所选场景 `search/QHA_s92511_b384/`：实际384候选、逐代统计、checkpoint及完整窗口。
- 该搜索 `analysis/`：映射、RTA和路径余量、功率界、两类参考、收敛图和源CSV。
- `outcome.json`、`report.md`：实际完整搜索及混合验证结论。

节能基准明确区分公共合格参考与无Hard FPGA的原始TIME_FIRST；不同周期的绝对功率不直接作为算法优劣比较。BOUND_ONLY即使区间退化，也不是经过循环确认的EXACT；混合窗口是模型仿真，不是板端认证。参数预算与实际测量时间不可混称。
