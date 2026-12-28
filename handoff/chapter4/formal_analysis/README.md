# 正式EO15结果分析、论文图与最终接口

入口 `python -m handoff.chapter4.formal_analysis.analysis`。只读原始正式结果及可信本地pickle候选缓存，
不推进调度器、不重复搜索、不追加EXACT预算；输出在独立目录，允许重新生成派生文件。
`figures.py`采用用户参考图的五色 `#F4F1DE/#DF7A5E/#3C405B/#82B29A/#F2CC8E`，
方法颜色与第二/三章一致；中文宋体，600dpi JPG和矢量PDF，
每图带对应CSV；不是通用M4/M5或新优化算法。

## 已有正式数据的结论

- 12次搜索均384唯一评价，共4608（逐运行计数相加，不代表全局无重复映射）。
- EO优先6次搜索找到可证明映射，18个360001 tick窗口全部完成；Hard miss=0。
- SAR优先6次搜索未找到RTA可证明映射，另18窗口记录为未运行，不冒充成功、不证明真实不可调度。
- EXACT=0；6个长期评价为PARTIAL。有限Trace不能填长期真值。
- 训练上界选出 `EO_FIRST_d15000_free_QHA_s91502`，不读取验证值/四RM覆盖重新选优。
- 最终候选不含M2/ImageMake FPGA；Soft为CPU/NPU，因此无Soft FPGA批处理/复用收益。
  Random 91502可观察到M2及四RM/复用行为，单独保留作功能对照，不能替代能耗winner。
- 只有2个Search Seed，统计为描述性对照。恢复后的运行时间不包含所有旧失败重试时间，不能作为完整冷启动成本。

## 结果入口

本机默认输入：`experiments/real_heterogeneous/output/eo15_unconstrained_formal_v1/`。
派生输出：`experiments/real_heterogeneous/output/eo15_paper_v1/`。
完整原始输入和checkpoint留在本机，不默认入Git；小型最终交接位于 `handoff/chapter4/final_eo15/`。
该目录的 `runtime_interface.json` 保持原schema/活动/调度语义，将来源路径按SHA核对后改成仓库根相对路径，
不携带Windows绝对工作树路径。状态仍是模型候选/PARTIAL，不是板端硬实时认证。

## 手动补充唯一必要的TIME_FIRST对照

当前正式搜索未保存初始TIME_FIRST的同窗口混合Trace。只补最终选定任务场景的3种Soft负载，不重新搜索。
工具默认Dry-run；只有 `--execute` 才仿真。必须使用与正式结果一致的干净冻结工作目录，
工具严格核对运行时代码指纹、参数、缓存和初始候选，拒绝含额外搜索/M2草稿的工作目录。

先从交接分支取得本分析模块的新提交，切换独立工作树到该提交（实际SHA见交付消息）。

```powershell
Set-Location 'D:\Workspace\research2-v2-formal-eo15'
$py = 'D:\Workspace\research2-v2\.venv\Scripts\python.exe'
$resultsDir = 'D:\Workspace\research2-v2\experiments\real_heterogeneous\output\eo15_unconstrained_formal_v1'
$baseline = 'D:\Workspace\research2-v2\experiments\real_heterogeneous\output\eo15_timefirst_trace_v1'
$paper = 'D:\Workspace\research2-v2\experiments\real_heterogeneous\output\eo15_paper_v1'

# 只检查：无搜索、无仿真、无输出目录创建
& $py -m handoff.chapter4.formal_analysis.baseline --input $resultsDir --output $baseline

# 用户手动运行：仅3个窗口，每窗口360001 ticks，沿用900s墙钟上限，终端实时进度
& $py -u -m handoff.chapter4.formal_analysis.baseline `
  --input $resultsDir --output $baseline --execute `
  *>&1 | Tee-Object -FilePath "$baseline.log"

# 中断续跑：已完成窗口SKIP；未完成窗口显式重跑，不伪装运行时续算
& $py -u -m handoff.chapter4.formal_analysis.baseline `
  --input $resultsDir --output $baseline --execute --resume `
  *>&1 | Tee-Object -FilePath "$baseline.log" -Append

# 初次分析/重画：不需要baseline参数，不执行仿真
& $py -m handoff.chapter4.formal_analysis.analysis --input $resultsDir --output $paper

# 补充窗口完成后导入对照、更新CSV/报告/原有8组图，不重新搜索
& $py -m handoff.chapter4.formal_analysis.analysis `
  --input $resultsDir --output $paper --baseline $baseline
```

墙钟上限不保证固定完成时间。若某窗口未完成，原样保留并标注，不报告成功。
baseline_comparison.csv中的Soft响应只针对已完成Job，窗口结束在途请求按右删失处理，不当作丢弃。
优化前后功率图展示解析固定项及保守范围；不是有限窗口均值，更不是未经确认的EXACT。
