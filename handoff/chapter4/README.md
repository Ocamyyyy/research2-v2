# ?????????????2026-12-29?

**???????????????? [formal_dual_soft_20261229/README.md](formal_dual_soft_20261229/README.md)?**

- ??QHA???Seed91832?Hard EO???Hard??15001/90001ms??Soft??15000ms?Offset7300/14800ms?
- ???????????runtime_interface?Schema?31/8/6?????????????????????RTA/???900.001s?????
- Git?????`chapter4-formal-dual-soft-20261229`???Commit? `git rev-parse chapter4-formal-dual-soft-20261229^{commit}` ???
- Soft???????????????????Hard?DPR???/???????????????????????
- ??????????935d289f6??????????????????????????

???????????TEST_ONLY?15.007s????Soft????????????

# 第四章运行时交接入口（2026-12-28）

**后续联合周期小规模筛选已找到自然ImageMake后备场景**：
`experiments/real_heterogeneous/period_joint_screen/selected_candidate/README.md`，
接口在同目录 `runtime_interface.json`。EO15/15s、SAR180/90s、Soft60s/O7.3s，
实际FFT/NMS/ImageMake三RM、非四RM；Hard-only EXACT818.948937mW。新384候选正式方法对照尚未运行。
下文15.007s的12次正式结果保持历史原样，不能跨不同任务周期直接宣称算法节能收益。

**正式384候选搜索结果已返回：最新推荐映射请读 [final_eo15/README.md](final_eo15/README.md)，
接口为 [final_eo15/runtime_interface.json](final_eo15/runtime_interface.json)。**
按训练BOUND_UPPER选择QHA/91502；12次搜索完成，18个EO优先窗口完成，18个SAR优先窗口因无RTA证明映射未运行。
不是EXACT或板端认证；TIME_FIRST同窗口调度对照仍待手动补充。论文图采用用户提供的五色，附JPG/PDF/CSV及复现脚本。

**最新真实任务交接请先读 [UBUNTU_REAL_PILOT.md](UBUNTU_REAL_PILOT.md)。**
当前分支为 `chapter4-real-pilot-handoff-20261228`；包含31/8/6节点真实合同、
EO 15.007 s高优先级无覆盖约束候选映射与实际Trace。自然四RM筛选已结束。
本次用户已明确授权推送此交接分支，下文早期TEST_ONLY交接与“用户自行push”记录仅属历史说明。

本分支冻结 CPU/RP/NPU 模型级算法及其离线工具。历史 Git 基线保留在父提交
`84d3eb2`，本地 Q3/E1/H1 及其他实验输出不纳入本次新增提交，不重跑正式批量实验。
本交接包含 TEST_ONLY 合同和接口示例；真实图合同、WCET/活动时长、任务释放参数后续单独更新。

## 主线②先读什么

1. 本文的模块边界与事件/预算契约。
2. `src/unified_runtime.py` 与 `src/unified_admission.py`。
3. `src/runtime_state.py`、`src/runtime.py`、`src/hard_schedule.py`、`src/model.py`、`src/platform.py`。
4. `experiments/real_heterogeneous/interfaces/runtime_manager_v1.schema.json`。
5. 同目录 `runtime_manager_test_example.json`：纯测试参数机器可读示例，不是板端部署参数。
6. `analysis/chapter4_full_algorithm_integration.md`：公式—代码对应与适用条件。

## 在线移植与离线交付边界

| 模块 | 主线②用途 |
|---|---|
| model / platform / runtime_state | 复用任务、资源、Job、队列、驻留、预算等模型；Backend 完成通知应更新同一语义 |
| unified_admission | 必须保留：等待窗、并集收费、FPGA→NPU 逐项准入、当前扣减与未来预留 |
| runtime / unified_runtime | 作为状态转移参考或复用模型；真实 Backend 替代时间步推进，不能把模拟时间当实测完成 |
| hard_schedule | 若采用当前协议，需要在线硬实时预测重规划；不是只在离线生成一次执行表 |
| admission / policy / soft_schedule / baselines | runtime 的依赖，含 CPU 动作、批次与效用/平局规则；不能仅复制 NPU 函数而遗漏它们 |
| hard_rta / static_mapping_adapter | 通常主线①离线执行并交付响应界/初始余量；现有 Python runtime 有结构/工具依赖，直接运行源码时仍需随包安装 |
| real_heterogeneous/soft_mapping | 主线①在 Hard 映射后选择 Soft 实现；主线②只需消费类别/固定 RP，CPU 实例继续在线分配 |
| qha_fixed_mapping / optimizer | 主线①离线搜索，无需移植到板端调度热路径 |
| activity_energy / budgeted_long_term_energy | 主线①离线能耗/循环核查，无需板端循环检测 |
| analytic_energy_bounds / transition LP / M3/M4-A | 主线①离线安全界，无需在线执行 SciPy LP |

在线预测调度器本身没有 LP 求解；不要把离线 RTA/能耗界对 SciPy 的需求误认为每个在线动作必须求 LP。
`inspection_utils`、研究一适配和少量 M4-B 源文件仅是现有回归测试的传递导入依赖，不是新的在线算法或正式实验入口。
完整依赖闭包见 `dependency_manifest.json`。

## 必须保留的在线契约

- 同刻完成/释放/依赖更新和 Hard 分派先于 Soft；CPU 可抢占，RP/NPU 不可抢占。
- Hard FPGA 每次执行都完整重配置；Soft FPGA 保留原批处理/配置复用机制。
- FPGA Soft 动作先准入、扣减和重规划，NPU 再使用更新后的余量重新检查。
- NPU 不请求 Rec，不产生 RP 释放附加 Rec 阻塞；Hard NPU 就绪时优先提交。
- 未来预算键为 `(task_id, release_time, path_id)`，Job 入表时继承；重规划不能恢复已消耗预算。
- 保留 CPU 已获得处理量、在途 FPGA/Rec/NPU 以及已提交 Soft 占用。
- 对外可读取 `RuntimeStepResult.soft_npu_action`、`npu_action_history` 和 `unified_admission_ledger`。
- 数据/模型就绪、Buffer 所有权、DMA/CDMA/DDR 等条件由 Backend 验证或纳入执行上界；模型队列就绪不是硬件租约证明。
- NPU Session 驻留不构成禁止 DPR 的条件。

同一任务集的 `task_id == priority` 是当前 RTA 适配约定；真实输入的外部优先级由适配器按顺序重编号。
接口中同时保留外部节点名/任务合同，主线②不能把它们与内核整数节点 ID 混淆。

## Ubuntu 获取与快速检查

由用户在 Windows 推送分支后，Ubuntu 执行：

```bash
git clone --branch chapter4-runtime-handoff-20261228 --single-branch \
  https://github.com/Ocamyyyy/research2-v2.git research2-v2-chapter4
cd research2-v2-chapter4
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export MPLBACKEND=Agg

python -m pytest handoff/chapter4/test_handoff.py -q
python -m experiments.real_heterogeneous.chapter4_runner \
  --config experiments/real_heterogeneous/configs/chapter4_portable_test.json \
  --allow-test-parameters --dry-run
```

已有本地仓库时使用 `git fetch origin`，再 `git switch --track origin/chapter4-runtime-handoff-20261228`；
如本地已存在该分支，切换后用 `git pull --ff-only`，不要强制覆盖已有工作。

上述便携配置 `sources=[]`，其明确含义是 TEST_ONLY，不需要 Windows 论文/板测目录；
原 Windows 调查入口和配置原样保留，可选调查脚本不是 Ubuntu 必跑步骤。
接口示例的能耗状态明确标记未在交接时重新评价，不能当作正式 EXACT 结果。

完整交接回归（原179项加2项交接检查）：

```bash
python - <<'PY'
import json, subprocess, sys
with open('handoff/chapter4/dependency_manifest.json', encoding='utf-8') as f:
    manifest = json.load(f)
raise SystemExit(subprocess.call([
    sys.executable, '-m', 'pytest', *manifest['regression_roots'],
    'handoff/chapter4/test_handoff.py', '-q'
]))
PY
```

若要由用户手动执行极小闭环：

```bash
python -m experiments.real_heterogeneous.chapter4_runner \
  --config experiments/real_heterogeneous/configs/chapter4_portable_test.json \
  --allow-test-parameters --candidates 2 --exact-boundaries 500 --runtime-ticks 600 \
  --output experiments/real_heterogeneous/output/ubuntu_smoke_001
```

批量优化由主线①在参数确认后独立运行；Ubuntu Backend 不需要执行此搜索来决定每个在线动作。
运行日志/缓存/虚拟环境均不属于源码交付。未提供/未验证的硬件等待不能默认置零。
模型级测试通过不等于开发板完整硬实时认证。

## 版本与审计

当前环境记录见 `validation_environment.json`。Python依赖按现有requirements安装；不同平台求解器/浮点环境
需要以测试与容差重新核对，环境记录不是跨平台bit-exact承诺。
本次 Git 提交由用户自行 push；Codex 不推送、不创建远端 PR、不改写 main。
提交范围与独立暂存树验证记录见 `FREEZE_AUDIT.md`。
# 双Soft EO三算法对照补充

本轮独立结果见 `experiments/real_heterogeneous/period_joint_screen/dual_soft_evidence/README.md`。
6次搜索结果及1个TIME_FIRST基线的7个900.001s窗口均已完成；QHA部署候选保留Seed91832，另存全方法最低训练上界的LLH-only候选，不静默替换映射。
Hard EO/SAR周期为15001/90001ms；两Soft EO周期均15000ms，Offset7300/14800ms、task_id分别2/3。
在线算法没有新增语义，仅增加第二个Soft任务配置；主线②需要为两个task_id绑定独立输入及Buffer所有权。
新接口辅助元数据与实际任务表一致，能耗仍是Hard-only安全界/PARTIAL，混合调度结果是有限模型窗口，不是板端认证。
