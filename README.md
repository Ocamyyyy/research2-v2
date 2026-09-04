# satellite-runtime-sim

本项目用于 2026 中国自动化大会英文会议论文的仿真实验，研究主题为面向星载可重构异构计算平台的硬实时/软实时混合 DAG 任务运行时调度。当前阶段仅搭建项目骨架、模块边界与文档说明，不实现具体算法逻辑。

## 安装方式

建议使用 Python 3.10 及以上版本。

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## 运行 pytest

```bash
pytest
```

## 文档入口

详细设计说明、研究摘要、实现约定与实验计划见 [SPEC.md](SPEC.md)。
