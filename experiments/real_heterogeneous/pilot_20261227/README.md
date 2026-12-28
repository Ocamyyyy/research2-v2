# 真实 DAG 观察性试验合同接入

入口版本：`dagtest-rt-v1-pilot-20261227-r1`。这是经验保守参数下的**条件模型**，不是理论 WCET 或板级硬实时认证。

- `contracts/`：从最新 DAG 交付中按原始 MANIFEST 校验后复制的 20 个小型合同文件；`provenance.json` 保存来源及逐文件 SHA-256。未复制模型权重、bitstream、原始测量日志。
- `power_assumptions.json`：第四章已明确的功率口径和来源文件哈希。CPU 500 mW；NPU PL 基线 554.324 mW、活动增量 195 mW，不含完整 NPU 硬核；RP—RM 参数逐资源索引。
- `scenes/`：候选应用参数。`coverage_model.json` 是同步覆盖场景；`npu_blocking_model.json` 是推荐的模型级联合验证候选。周期不是已冻结的真实系统需求。
- `results/`：本轮实际运行的小规模结果和 Trace；不含 pickle。`integrated/runtime_interface.json` 为主线②阅读入口，符合现有 RuntimeManager schema，明确 `MODEL_ONLY_NOT_DEPLOYMENT_APPROVED`。
- `results/reference_scan.csv`：24 个参考映射（包括失败样本）；`capacity/capacity.json`：两个 Hard 应用分别运行的能力探测；不同应用的探测周期不同，不能直接比较其平均功率。
- `results/coverage/activity/`：1/4、1/2、1 三档活动时长假设。同一固定映射、相同 API 占用时间；不是测量区间或置信区间。

实现入口在上一级：`pilot_delivery.py`（参数/版本/资格）、`pilot_scenarios.py`（轻量 RTA 场景筛选）、`pilot_validation.py`（冻结搜索/EXACT/在线 Trace）、`pilot_analysis.py`（导出与敏感性）、`test_pilot_delivery.py`（测试）。原有 30/7/5 TEST_ONLY 合同保留作历史回归，不作为当前正式应用合同。

## 交接前必须知道

测量使用 CPU 0、1 为工作核心，CPU 2 控制，CPU 3 housekeeping。模型逻辑 CPU 0/1 对应测量工作核心，RP0/1 为 10/11，NPU 为 20，Rec 为 99。主线②实际物理 affinity 尚需确认；不能从逻辑 ID 推断 Ubuntu 当前部署。

Hard EO 原输入域允许 Decode 输出 25200 个候选，因而 `unconstrained_model.json` **不允许** FPGA NMS。覆盖场景明确缩小输入域至候选数不超过 8192、坐标/面积/排序满足硬件资格；CPU 的原保守时间没有人为缩短。实际 Backend 必须逐 Job 检查资格，禁止静默截断。

所有场景 Hard FPGA every-job reconfiguration；只有 Soft 批次允许沿用原有驻留复用。NPU Session 不作为禁止 DPR 的条件。

共享 `DEVICE_IO_LOCK` 的当前 Backend 与模型并行 RP/NPU 资源并不等价；模型没有额外加入未测得的全局设备锁等待、DDR 干扰、控制核心开销或 NPU 模型切换时间。InputUpload→NPU 必须保持相应 Job 的输入租约，跨任务重用 SDK INPUT 必须由主线②落实。连续 NPU 排除并不允许忽略这些数据所有权条件。

SAR 任意混合链数值等价、FFT 异构 DPR 返回后的运算以及完整 RM 转换矩阵未获测量确认。四 RM 模型 Trace 不等于这些硬件能力已验收。详见随附原合同。

## 手动运行

所有命令在仓库根目录执行；输出使用**新目录**，不覆盖已保存结果。

```powershell
Set-Location 'D:\Workspace\research2-v2'
$py = '.\.venv\Scripts\python.exe'
$root = 'experiments\real_heterogeneous'
$data = "$root\pilot_20261227"

# 仅校验；不启动搜索
& $py -m experiments.real_heterogeneous.chapter4_runner `
  --config "$data\scenes\npu_blocking_model.json" --dry-run

# 小规模的、明确附加四 RM 覆盖约束的模型验证
& $py -m experiments.real_heterogeneous.pilot_validation `
  --config "$data\scenes\npu_blocking_model.json" `
  --coverage --candidates 4 --exact-boundaries 1000 `
  --runtime-ticks 120001 --runtime-wall-seconds 120 `
  --output "$root\output\pilot_manual_001" `
  *>&1 | Tee-Object "$root\output\pilot_manual_001.log"

# 相同输入资格下，无覆盖约束对照（不加 --coverage）
& $py -m experiments.real_heterogeneous.pilot_validation `
  --config "$data\scenes\npu_blocking_model.json" `
  --candidates 4 --exact-boundaries 1000 `
  --output "$root\output\pilot_unconstrained_manual_001"

# 重新生成轻量场景网格及 24 个参考映射；不是正式对照实验
& $py -m experiments.real_heterogeneous.pilot_scenarios `
  --output "$root\output\pilot_scan_manual_001"

# 用户确定正式场景后才执行的较大搜索；本轮未运行
& $py -m experiments.real_heterogeneous.pilot_validation `
  --config "$data\scenes\npu_blocking_model.json" `
  --coverage --candidates 384 --exact-boundaries 10000 `
  --runtime-ticks 360001 --runtime-wall-seconds 1800 `
  --output "$root\output\pilot_formal_manual_001" `
  *>&1 | Tee-Object "$root\output\pilot_formal_manual_001.log"
```

`pilot_validation` 是本轮有预算上限的小验证入口：目录已存在即拒绝，保存状态供检查，没有实现独立的 CLI resume，不冒充可续算批量框架。既有 `chapter4_runner --resume` 的候选缓存/EXACT/runtime 续算保持原样，可用于无覆盖约束的正式参数实验。正式多方法公平比较仍需用户先冻结应用释放参数和 Backend 干扰假设；本轮未开展 384 候选批量优化。

Linux 上用 `python` 替代 Windows 的 `$py`，配置及合同引用为相对路径，无需原 Windows 测量目录。`sources` 中的原始 Windows 路径属于证据元数据，不是运行时依赖。
