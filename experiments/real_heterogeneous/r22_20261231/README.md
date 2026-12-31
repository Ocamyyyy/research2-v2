# r22 参数审核与场景筛选

当前论文抽象资源模型入口及运行命令见 [MODEL_EXPERIMENTS.md](MODEL_EXPERIMENTS.md)。以下 preparation 记录为历史阶段，完整保留；其部署门禁不再阻止模型实验。

当前只完成参数/证据审核和定向筛选，不是最终部署发布。生产RTA、调度器、能耗模型、QHA和主线②源码均未修改。

结果：`experiments/real_heterogeneous/output/r22_preparation_003/`。
证据：`../output/r22_preparation_001/evidence/`。001内的初版预算、002内未完成输出均保留，003为当前完整阶段结果；请勿把001初版预算作为正式输入。

入口职责：

- `parameters.py`：r22模式匹配、精确ns裕量和向上取整、历史保守集、预留/活动分离。`freeze(new_directory)`拒绝覆盖已存在的参数目录。
- `screen.py`：8场景×27映射参考和32组Soft负载均衡选择；复用正式评价器缓存，不是384候选搜索。
- `frontier.py`：7个有乐观节能潜力的FFT组数量前沿参考，仍由原RTA/目标评价；不是新增LLH或RM覆盖奖励。
- `board_trace.py`：原始A/B的Soft NPU就绪/等待/提交/开始/完成、逐流指标及缺失值处理。
- `report.py`：逐路径对照RTA、余量、来源及汇总输出。
- `check.py`：只读参数与筛选检查；条件未满足时阻止正式阶段。

原始事件中等待记录的task_id为空，通过实际Job身份连接；未明确记录的安全通过时刻保留null。原因时长为最后记录主要原因的状态延续统计，不是独立测得的因果阻塞界。

## 已运行与未运行

已运行：223个参考映射评价、32组Soft映射选择、A/B共6个Soft NPU实例的实际记录审核、单元及相关快速回归、Dry-run。没有新推荐三RM方案。

未运行：384候选搜索、30次正式对照、正式混合仿真、硬件实验或新部署冻结/推送。当前Python独立资源RTA/仿真不能直接作为C++共享域实际反馈的部署证书。当前不存在可安全交给用户启动的最终30-run配置。

## PowerShell

只读检查与Dry-run，不执行搜索：

```powershell
Set-Location 'D:\Workspace\research2-v2'
$python = '.\.venv\Scripts\python.exe'
$module = 'experiments.real_heterogeneous.r22_20261231'
& $python -m "$module.check" --stage parameters --dry-run
& $python -m "$module.check" --stage screen --dry-run --resume
& $python -m "$module.screen" --dry-run
```

重导出实际板测等待审计和阶段报告（不重跑板测/搜索）：

```powershell
& $python -m "$module.board_trace"
& $python -m "$module.report"
```

如需恢复本轮轻量参考筛选，以下命令使用已保存的、按任务/预算/功率/核心代码隔离的候选缓存，已完成映射不重复RTA/能耗评价。并非正式30次搜索；也并非EXACT调度器状态续算：

```powershell
& $python -m "$module.screen" *>&1 |
  Tee-Object -FilePath 'experiments\real_heterogeneous\output\r22_preparation_003\screen-resume.log'
& $python -m "$module.frontier"
& $python -m "$module.report"
```

快速回归：

```powershell
& $python -m pytest experiments/real_heterogeneous/r22_20261231 `
  experiments/real_heterogeneous/margin_2x3x_20261230 `
  tests/test_activity_energy.py tests/test_npu_extension.py `
  tests/test_unified_npu_runtime.py tests/test_static_mapping_adapter.py `
  tests/test_chapter4_inputs.py `
  experiments/real_heterogeneous/calibration_20261230/test_joint_followup.py `
  -q -p no:cacheprovider --basetemp .tmp/pytest_r22_USER_NEW
```

`check --stage formal`当前故意以退出码2拒绝：没有合格自然三RM场景，共享域RTA/准入与实际反馈一致性未闭合。不能拿以前的natural_eo15或双Soft配置直接跑新参数后宣称完成最终实验。

模型文件中的预留是经验假设，不是理论WCET；50%活动是给定功率模型假设，不是纯硬核活动实测；解析上下界不是EXACT；原始A/B是有限板测记录，不是本轮新映射仿真或周期Hard-Safe认证。不要将 `reference_initial_path_slack.json` 导入主线②。
