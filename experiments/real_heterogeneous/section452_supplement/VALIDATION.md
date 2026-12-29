# 开发验证记录

日期：2026-12-29。

- 新模块独立测试：16 passed。
- 与 `test_dual_soft_comparison.py`、`test_joint_screen.py`、`test_multiple_soft.py` 联合快速回归：35 passed，0 failed（最终一次 10.24 秒）。
- 续跑测试使用临时目录和模拟搜索调用；没有执行正式新增搜索。完整 30 样本统计路径测试使用合成文件，不作为实验数据。
- 实际 Dry-run 已检查六次旧搜索的输入/代码版本、384 唯一候选完成情况、统一初始候选、冻结任务参数和部署文件保护：计划 30 次、复用 6 次、新增 24 次、新增 9216 次搜索唯一候选请求，无新增混合仿真。
- 实际只读原六次结果生成了 `output/section452_preview_2of10/`：每种方法 n=2，显著标为未补齐预览；没有将其冒充 n=10。
- 未修改正式部署接口、源算法、时间/功率参数和历史实验数据。没有启动正式 24 次搜索。

联合回归命令：

```powershell
& '.\.venv\Scripts\python.exe' -m pytest `
  experiments/real_heterogeneous/section452_supplement/test_supplement.py `
  experiments/real_heterogeneous/period_joint_screen/test_dual_soft_comparison.py `
  experiments/real_heterogeneous/period_joint_screen/test_joint_screen.py `
  experiments/real_heterogeneous/period_joint_screen/test_multiple_soft.py `
  -q --tb=short -p no:cacheprovider --basetemp .tmp/section452_joint_checks
```

正式样本补齐前，不能判断三算法 10 次搜索的最终均值、方差、优劣或显著性。所有正式命令见 README。
