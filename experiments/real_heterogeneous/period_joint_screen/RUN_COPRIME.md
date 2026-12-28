# EO15001 / SAR90001 独立正式实验

仅新增配置，不改变算法或旧场景。Hard EO周期/截止期15001/15000ms，Hard SAR为90001/90000ms，EO高优先级；Soft仍为60/30/15/9s、Offset7300ms。

快速核查：TIME_FIRST及上一轮选定映射均通过重新计算的正式RTA。上一轮选定映射响应界EO11941ms、SAR86877ms，新长期功率界上界855.904473mW。旧EO15正式winner及旧M2参考在本场景未通过RTA，保留为搜索初始候选诊断，不能当作可行最终解。

新场景尚未获得EXACT，也尚未验证ImageMake实际执行。旧场景EXACT及Trace不能迁移为本场景结论。两个Hard周期互质，H=1350105001ms；使用原有限预算和真实checkpoint机制，不展开完整H。

Dry-run已通过：6次搜索，每次384搜索内唯一候选预算及相同局部准备；24个混合窗口。正式批量未执行。

```powershell
Set-Location 'D:\Workspace\research2-v2'
$py = '.\.venv\Scripts\python.exe'
$config = 'experiments\real_heterogeneous\period_joint_screen\formal_eo15001_sar90001.json'
$out = 'experiments\real_heterogeneous\output\joint_period_eo15001_sar90001_001'

& $py -u -m experiments.real_heterogeneous.period_joint_screen.formal `
  --config $config --output $out --dry-run

& $py -u -m experiments.real_heterogeneous.period_joint_screen.formal `
  --config $config --output $out `
  *>&1 | Tee-Object -FilePath "$out.log"

# 中断后只执行下面的续跑命令，保持同一配置和目录
& $py -u -m experiments.real_heterogeneous.period_joint_screen.formal `
  --config $config --output $out --resume `
  *>&1 | Tee-Object -FilePath "$out.log" -Append
```

使用独立formal工作树时，先fetch并切到包含本配置的新提交，再使用主仓库虚拟环境的绝对Python路径。不要将旧场景输出目录与新配置混用。
