# CPU/RP/NPU 固定时长算法开发入口

本页保留旧固定时长开发入口说明。第四章 API/活动分离、统一在线准入与真实任务配置接口的当前文档见 [CHAPTER4_README.md](CHAPTER4_README.md)。

此目录只做抽象参数模型的算法验证，不依赖真实 DAG 合同或板端运行。
`run_synthetic.py` 复用正式 `generate_random_hard_task_set` 生成 DAG，保留图结构，
将 sink 固定到 NPU，其余节点使用显式测试 capability。测试功率是用于数值检查的
合成 fixture，不代表论文参数或硬件实测值，不能直接用于真实任务节能结论。

## 接口

- `evaluate_mapping`：部署检查 → 映射相关参数回调 → 正式映射适配与 RTA → 有效界栈。
- `exact_check`：复用 BudgetedEvaluator；规范状态含 NPU 占用和剩余执行量，循环后继续验证两个周期。界不覆盖循环值时抛异常。
- `runtime_handoff`：导出任务、固定映射、资源、初始配置、功率、capability、响应界、路径余量和适用条件。该文件不是在线 Soft NPU 准入授权。
- `conservative_ticks`：对 ns 输入做 Decimal 精确向上取整，默认 1 us tick。
- `physical_cycle_result`：将通用整数 tick 内核的时间/能量转换到 ms/µJ；平均 mW 不变。使用非 1 ms tick 时不得直接把旧内核的 `*_ms`/`*_uj` 数值当作物理单位。
- `TimingContract`：分别保存 RTA 执行、完整 API、计算活动、DPR API、配置活动。

部署回调与参数回调由应用提供，Session 驻留本身不是禁止 DPR 的条件。共享 DMA/CDMA/DDR 等条件应由明确的占用包络或部署证明处理。回调返回的新任务和 capability 每次重新进入正式 RTA；不复用旧响应界。

当前能耗界与在线积分仅接受固定时长且计算活动等于执行占用、配置活动等于重构占用的模型。
显式 TimingContract 缺活动数据或不满足该等价关系时返回 ENERGY_PENDING；不进入正式上界评分。
尚未实现 API 包络内任意活动子区间的通用积分与相应收紧界。
NPU 持续配套 PL 基线可通过 `npu_resident_power_mw` 明确计入 NPU 分项；
历史字段名 `npu_dynamic_uj` 在该情况下包含该 NPU 基线，不产生第六个辅助项。

真实 RP×RM 功率可通过 `power_builder(mapped_tasks, platform, power)` 在解码后解析。
调用 EXACT 时必须使用同一映射解析后的功率，不能传回未解析的模板功率。
固定时长三资源 kernel 不扩展主线② Soft NPU 准入；RuntimeSimulator 对 NPU mixed 输入显式拒绝，防止误入旧 FPGA 分支。

## PowerShell

```powershell
Set-Location 'D:\Workspace\research2-v2'
# 只生成/检查输入，不搜索
& '.\.venv\Scripts\python.exe' -m experiments.real_heterogeneous.run_synthetic `
  --seed 70001 --dry-run --output experiments\real_heterogeneous\output\seed70001

# 极小开发检查
& '.\.venv\Scripts\python.exe' -m experiments.real_heterogeneous.run_synthetic `
  --seed 70001 --candidates 6 --exact-boundaries 300 `
  --output experiments\real_heterogeneous\output\seed70001_smoke

# 用户手动执行的 384 候选单 Seed 实验；每次使用新的输出目录
& '.\.venv\Scripts\python.exe' -m experiments.real_heterogeneous.run_synthetic `
  --seed 70003 --candidates 384 --exact-boundaries 2000 `
  --output experiments\real_heterogeneous\output\seed70003_384 `
  *>&1 | Tee-Object -FilePath experiments\real_heterogeneous\seed70003_384.log
```

种群16、迭代12、phase=1、精英0.125、四算子 fixed uniform；唯一预算和总请求上限独立控制。
CLI 拒绝覆盖已有结果。内核 checkpoint 支持真实周期评价续算；本独立 CLI 暂不提供搜索中途 RNG/种群恢复，不能声称是完整可续跑正式批量框架。
