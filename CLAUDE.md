# Project: simulation_experiment — Claude 协作提醒

## 实验参数变更时必须同步更新 SPEC.md

每当 **Experiment 1** 的以下任一内容发生变更，必须同步更新 `SPEC.md` 末尾的 **"Experiment 1 实验快速参考（当前实现）"** 表格：

- 评价指标（新增、删除或重命名任何指标）
- 固定参数（CPU/RP 数量、任务数范围、时间参数、样本数、种子等）
- 实验点划分（soft load 档数、tightness 档数、阈值确定方式）
- 对比算法（算法名称、准入规则、安全模式、余量更新公式）
- 输出图片（文件名、子图布局、新增/删除图片）

更新时机：**在完成代码改动并确认 pytest 通过之后，立即更新该表格**，不要推迟到下一次聊天。

## 其他固定提醒

- 每次修改工程后，都必须同步更新 `SPEC.md` 中的项目构建进度、已完成内容、待完成内容，以及与本次修改相关的设计说明。
- 新增常用测试、检查或脚本入口时，必须同步更新 `SPEC.md` 中的"常见测试与检查指令"小节。
- 所有正式 Experiment 1 workload 必须通过 `generate_experiment_mixed_task_set(...)` 生成，不得使用旧版 `generate_random_*` 辅助函数。
