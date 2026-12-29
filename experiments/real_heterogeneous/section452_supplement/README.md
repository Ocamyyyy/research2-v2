# 第四章 4.5.2：10 次独立搜索补充实验

本入口只扩充搜索样本，并统计、绘制四组论文图。不修改算法、正式部署映射或已经完成的结果。正式新增搜索由用户手动启动。

## 冻结条件与样本

- Hard EO：T=15001 ms，D=15000 ms，O=0，priority=0（高）。Hard SAR：T=90001 ms，D=90000 ms，O=0，priority=1（低）。
- 双 Soft EO：T=15000 ms，Offset 分别为 7300、14800 ms。保持原 31/8/6 节点合同、执行与重构时间、功率、50% 计算活动比例和时间离散化规则。
- 方法：QHA、Random、LLH-only；配对 Search Seeds 为 91831–91840。91831、91832 的六次搜索只读复用；91833–91840 每种方法新增八次，共 24 次。
- 每次 384 个唯一搜索候选；公共局部准备上限 48、每个优胜候选的原有长期评价预算 10000 事件边界均不变。QHA 保持 population=16、iterations=12、phase_iterations=1、elitism=0.125、LLH1/2/4/5 fixed uniform。
- 无 RM 覆盖约束。不运行新增混合调度窗口。不向主线②导出或替换部署映射，即使新增搜索得到更低上界。

新增工作量为 24×384=9216 次搜索唯一候选请求，**不是**跨运行去重后的 RTA 次数。公共准备、缓存命中和实际新 RTA 次数单独保留。旧六次的搜索平均耗时约为 QHA 111 秒、Random 72 秒、LLH-only 141 秒；据此估算新增搜索本体合计约 43 分钟，仅供工作量参考，不含公共准备、长期评价、绘图、磁盘与恢复开销，不承诺运行时间。

旧搜索输入中保留了一个未参与目标评价的单 Soft 模板，以保持原 Hard-only 优化输入、公共初始候选及缓存语义一致。正式双 Soft 场景以冻结交接包 `frozen_scenario.json` 为准；本轮既不重新选择 Soft 映射，也不重新评价混合窗口。因此本轮功率图统计的是 **Hard-only 长期设计级功率界**，不能解释为双 Soft 混合窗口总功率或板端实测功率。

## 文件职责

| 文件 | 职责 |
|---|---|
| `config.json` | 冻结条件、新增种子和旧结果路径 |
| `runner.py` | 输入版本核验、复用、搜索调用、异常隔离和续跑 |
| `analysis.py` | 逐样本/方法统计、能耗口径核对、中文结果报告 |
| `plotting.py` | 四组中文图、600 dpi JPG、矢量 PDF、源 CSV |
| `test_supplement.py` | 数学统计、保护、复用及模拟续跑测试 |

复用已有 `period_joint_screen.dual_soft_comparison.search_with_io_retry` 和原 `search_one`，不另写搜索、RTA、LP、调度或 EXACT 算法。输入路径、参数和评价代码 SHA-256 写入新 manifest；不符合冻结上下文时拒绝复用。

## PowerShell 命令

以下命令均在仓库根目录执行。先运行一次 Dry-run；确认输出为复用 6、新增 24、总计 30。Dry-run 不创建正式结果目录，不执行搜索。

```powershell
Set-Location 'D:\Workspace\research2-v2'
$python = '.\.venv\Scripts\python.exe'
$module = 'experiments.real_heterogeneous.section452_supplement.runner'
$config = 'experiments\real_heterogeneous\section452_supplement\config.json'
$output = 'experiments\real_heterogeneous\output\section452_supplement_001'

& $python -m $module --config $config --output $output --dry-run
```

用户手动启动新增的 24 次正式搜索；默认逐次落盘，终端沿用原搜索进度输出：

```powershell
& $python -u -m $module --mode run --config $config --output $output `
  *>&1 | Tee-Object -FilePath "$output.log"
```

中断或存在 ERROR 后续跑；已完成搜索显示 SKIP，原六次显示 REUSE：

```powershell
& $python -u -m $module --mode run --config $config --output $output --resume `
  *>&1 | Tee-Object -FilePath "$output.log" -Append
```

全部完成后自动统计绘图；也可单独重新生成报告与图，不重跑搜索：

```powershell
& $python -u -m $module --mode analyze --config $config --output $output `
  *>&1 | Tee-Object -FilePath "$output-analysis.log"
```

未补齐时查看临时统计须显式增加 `--allow-incomplete`，产物会标为不完整预览。不得将其写作每种方法 10 次的正式结论。

只读旧六次的绘图预览使用独立目录：

```powershell
& $python -m $module --mode preview --config $config `
  --output 'experiments\real_heterogeneous\output\section452_preview_2of10'
```

## 结果与恢复约定

正式新增目录：`experiments/real_heterogeneous/output/section452_supplement_001/`。

- `manifest.json`：配置、Git 版本、评价代码和旧输入哈希、部署文件保护指纹。
- `results/<METHOD>_<SEED>.json`、`summary.json`：逐运行状态；失败保留错误且允许 resume 重试。
- `search/`、`cases/`、`errors/`：新增原始搜索与缓存、输入、异常。旧结果不复制覆盖。
- `analysis/report.md`、`analysis/summary.json`：中文报告与机器可读统计。
- `analysis/statistics.csv`：均值、样本标准差（ddof=1）、中位数、极值、有效样本数。
- `analysis/runs.csv`、`convergence_*.csv`、`power_components.csv`、`component_statistics.csv`：逐样本功率界、节能区间、收敛及分项。
- `analysis/figures/`：四组 JPG/PDF/CSV 与字体、分辨率、样本数清单。

搜索控制被中断时沿用原函数的确定性控制重放与候选评价缓存；不能声称保存了任意 Python 控制栈。底层已保存的 EXACT 评价状态按原接口续算。缓存读取不重复计为新 RTA。若中断使完整冷运行耗时无法恢复，耗时字段标 N/A，并保留成功控制遍历耗时及当前调用耗时；不能将缓存重放时间当作完整公平搜索时间。原六次采用原始记录耗时。

## 四组图与统计口径

1. 平均收敛曲线及样本标准差阴影：按唯一搜索评价序号 1–384 对齐；阴影不是置信区间。
2. 最终训练上界箱线图及全部配对种子散点。
3. 各次运行长期功率 L/U 及方法均值，保留 TIME_FIRST 参考；均值区间不代表一个新映射。
4. 五项功率贡献及相对参考的分项变化：CPU、NPU 配套 PL、RM 驻留、RM 动态、FPGA 重配置。堆叠采用可加分项的**上界**，最终交集上界单独标点；不同上界不能强行缩放成相同数值。源 CSV 同时保留各项上下界。

严格区分上界下降比例、证明级节能区间、PARTIAL 和 EXACT。PARTIAL 的有限窗口均值不能填充 EXACT。NPU 项是配套 PL 和活动假设下的估算，不是完整 NPU 硬核实测功率。50% 活动时间仍是设计假设。

绘图使用 Microsoft YaHei（微软雅黑），缺失字体会明确报错，不静默替换；使用原论文象牙白/陶土橙/藏蓝/鼠尾草绿/浅金配色。仅生成规定四组图，不生成 RTA 可行率图。

## 已执行验证

见 `VALIDATION.md`。新增 24 次正式搜索未由 Codex 执行；待用户运行后，正式输出会生成每种方法 10 次的结论。已有 2/10 预览不能替代该结论。
