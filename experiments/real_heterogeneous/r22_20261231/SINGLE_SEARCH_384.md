# 单次384候选核验与后续命令

本轮只执行 `QHA_s92511_b384`，不启动正式30次，不修改模型、参数、场景或部署合同。当前结果应以该目录 `analysis/report.md` 和 `analysis/summary.json` 为准。搜索的唯一候选评价已经完成；运行时窗口若为 PARTIAL_WINDOW，则同命令从运行时checkpoint续算，不重新搜索。

## PowerShell初始化

```powershell
Set-Location 'D:\Workspace\research2-v2'
$python = '.\.venv\Scripts\python.exe'
$module = 'experiments.real_heterogeneous.r22_20261231.model_suite'
$config = 'experiments\real_heterogeneous\r22_20261231\model_config.json'
$output = 'experiments\real_heterogeneous\output\r22_model_004'
```

单次搜索复现/真实状态续算：

```powershell
& $python -u -m $module --stage search --method QHA --seed 92511 --budget 384 `
  --config $config --output $output --resume *>&1 |
  Tee-Object -FilePath "$output\single-search.log" -Append
```

只读进度查询（另一个PowerShell窗口）：

```powershell
Get-Content "$output\single-search.log" -Tail 15 -Wait

# 当前各搜索的保存状态；不运行任何评价
Get-ChildItem "$output\search" -Filter result.json -Recurse | ForEach-Object {
  $savedRun = Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json
  [PSCustomObject]@{
    Run = $_.Directory.Name
    Unique = $savedRun.unique
    Status = $savedRun.status
    Upper_mW = $savedRun.best_score
  }
} | Format-Table -AutoSize
```

单次结果整理及收敛图（仅重新整理；会独立重算一次原始TIME_FIRST的RTA/功率界，不执行搜索或仿真）：

```powershell
& $python -m experiments.real_heterogeneous.r22_20261231.single_search_report `
  --output $output --run QHA_s92511_b384
```

## 正式30次：本轮不自动启动

只有在单次验收结论明确建议继续时才使用下面入口。本轮不得因报告展示了命令，就把它理解为验收已经通过。模型既有任意三RM资格与本轮表列的FFT/NMS/ImageMake要求分别报告，不能悄悄更换验收标准。

```powershell
# 只检查冻结参数、输入SHA及实验矩阵
& $python -m $module --stage formal --config $config --output $output --dry-run

# 三方法×10个配对种子；已完成的92511 QHA属于其中一次，按身份跳过
& $python -u -m $module --stage formal --config $config --output $output --resume *>&1 |
  Tee-Object -FilePath "$output\formal.log" -Append

# 断点恢复：原样重复上述formal --resume命令
# 查询正式进度
Get-Content "$output\formal.log" -Tail 20 -Wait

# 统计及中文600dpi JPG、矢量PDF、源CSV；失败/短预算结果保留
& $python -m $module --stage stats --config $config --output $output *>&1 |
  Tee-Object -FilePath "$output\statistics.log" -Append
```

30次预算上限11520个唯一候选，当前单次384已计入其中。相同输入与映射的窗口见证可显式复用。没有循环确认则EXACT为N/A；有限混合窗口与Hard-only长期功率界分开。未达到完整窗口的PARTIAL状态不是完成结果。

## 文件定位

- `search/QHA_s92511_b384/`：384候选、逐代统计、收敛记录、评价缓存、原始result。
- `runtime/BUDGET/`：完整预算模式Trace、混合结果、NPU等待及runtime_checkpoint。
- `runtime/MEASURED_REFERENCE/`：参考反馈模式同类文件、阶段记账和反馈ledger。
- `analysis/`：逐节点Hard/Soft映射、RTA和逐路径余量、逐Job结果、两种TIME_FIRST比较、收敛JPG/PDF/CSV、中文结果报告与来源SHA。
- 根目录`statistics/`：正式方法比较，未完成/不合格运行不伪装成合格样本。

原始TIME_FIRST为无Hard FPGA的实现，因此不满足统一实验资格，必须单列。公共合格TIME_FIRST参考来自预先固定的参考池，不是全空间的执行时间最优解。相对两种参考的节能区间分别报告，不混用名称。
