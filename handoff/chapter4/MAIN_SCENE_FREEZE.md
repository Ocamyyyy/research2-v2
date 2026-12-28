# EO 15.007 s 主场景冻结与交接审计

日期：2026-12-28。父提交 `f54a8477de18ec2bf37ab90575413cad9e590ef0`。
用户已明确授权将本分支推送到 `Ocamyyyy/research2-v2`，不修改 main、不强制推送。

## 本次范围

- 关闭自然四 RM 筛选的正式验收门槛；现有筛选数据、候选 winner、测量合同、功率和活动假设均不改。
- `natural_eo15_formal.json` 仅更改 purpose/notes，不改变任何正式数值、种子、方法或预算。
- 增加只读 Trace 事后判定，正式runner保存 `deployment_assessment`。不反馈到搜索，不删除失败场景。
- 新增输入/Trace SHA、原映射合法性和单次官方 RTA 检查入口及其结果；不重新优化候选。
- 新增 Ubuntu 在线移植说明与完整手动正式运行命令。

## 已执行

- 正式矩阵 Dry-run：12次搜索、最多4608个唯一评价、36个混合窗口。输出目录没有创建，未启动批量。
- 原候选单次 RTA 重算通过：EO12937/15000 ms、SAR112478/120000 ms；合法39个Hard节点映射。
- 已归档130.001 s Trace只读核查：CPU/RP/NPU实际计算，RP0跨RM切换8次，10 Hard/2 Soft完成，未观察到Hard miss。
- Soft复用0批次；不伪造复用，也不因为没有M2而替换winner。长期状态PARTIAL，不报告EXACT。
- 联合短回归：212 passed。原算法相关回归、真实合同、优先级、预算续算、无约束选择、交接检查以及新增5项均包含。
- 独立导出的待提交Git树再次执行同一回归：212 passed（9.60 s）；输入/RTA/Dry-run通过，
  不依赖本机未提交草稿。新增交接文件凭据特征扫描无匹配；无新增超过2MB文件。
  当前交接依赖SHA和测试入口见 `main_scene_manifest.json`，早期 `dependency_manifest.json` 保留历史原样。

## 提交边界

只选择本次协议/验收/文档/测试文件。当前未完成的 `m2_coverage_study/`、
`qha_search.py`多初始候选草稿、`pilot_validation.py`显式Soft选择草稿不进入本次交接提交。
它们不参与正式入口；本次正式代码使用父提交已验证的搜索与Soft负载均衡机制。
根 `.gitignore`、`.vscode/settings.json`、`SPEC.md` 的其他本地修改不纳入；
虚拟环境、pickle/checkpoint、缓存、大型本地实验输出、凭据及硬件权重/bitstream不纳入。
原父提交已有31/8/6合同、运行时/RTA/搜索/能耗源码、schema和小型可复现JSON/Trace，本次不重复上传新副本。

## 适用边界

主场景释放参数现已被用户正式确定；原归档input中的 PROPOSED 标记保留为历史溯源，不重写原结果。
工程时间、输入资格、活动假设和共享资源边界仍沿用原合同；没有把经验保守需求升级为理论WCET。
尚未执行正式384候选批量、Ubuntu Backend或板端实验。当前映射不是最终批量winner或全局最优。
后续只同步兼容RuntimeManager JSON及相应RTA/结果版本，在线算法核心不因离线映射更新而重写。
