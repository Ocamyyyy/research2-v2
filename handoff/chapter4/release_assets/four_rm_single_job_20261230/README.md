# 四 RM 单 Job 独立冻结附件

冻结标签：`chapter4-four-rm-single-job-calibrated-r4-20261230`。
分支：`chapter4-four-rm-single-job-20261230`。

仓库内合同目录：`handoff/chapter4/calibrated_r4_four_rm_single_job_20261230/`。

- `four_rm_single_job_functional.zip`：与本次冻结合同目录一致的正式功能包，供主线②解压接入。
- `source_four_rm_single_job_functional.zip`：此前生成的原压缩包，逐字节保留作为来源附件。它尚无本次补充的W3状态文件和冻结说明，请勿与当前冻结目录混用。
- `archives.json`：两个压缩包SHA、合同manifest SHA及候选身份。
- `SHA256SUMS`：本附件目录完整性清单。

两份压缩包的固定映射、预留时间和RTA来源相同；本次冻结只补充适用条件、文档、字节保留属性和版本身份，未重新优化或执行批量仿真。

本包有条件支持保留W3锁与在线准入的单Job功能验证输入，**未证明当前全局串行后备模式满足全部Hard截止期**。不要把并行RTA或单次设备总工作量当成串行响应界。必须由Backend实施每任务一次释放；原模型加载入口不模拟该门控。详见合同中的README.md及w3_applicability.json。

Ubuntu获取和校验：

```bash
git fetch origin tag chapter4-four-rm-single-job-calibrated-r4-20261230
git switch --detach chapter4-four-rm-single-job-calibrated-r4-20261230
cd handoff/chapter4/calibrated_r4_four_rm_single_job_20261230
sha256sum -c SHA256SUMS
python3 scripts/verify_bundle.py --package .
python3 scripts/runtime_entry.py --package . --steps 0 --check-rta
```

最后一条只校验模型与并行RTA，不启动板端Backend。主线②随后加载runtime_interface.json和single_job_release_plan.json，保留实际W3保护域、Buffer所有权、在线安全准入及完成事件记录。
