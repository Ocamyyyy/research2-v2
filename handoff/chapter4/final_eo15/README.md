# 正式EO15模型结果交接

推荐：`EO_FIRST_d15000_free_QHA_s91502`，只按训练安全上界选择，不因验证能耗或四RM覆盖更换候选。
主入口：`runtime_interface.json`；源数据：`tables/`；中文论文图：`figures/`（600dpi JPG、矢量PDF、CSV）。
`traces/` 是推荐映射已有的3个实际360.001s模型窗口，不是超周期稳态轨迹。

12/12搜索、4608个逐搜索唯一候选评价。18个EO优先窗口完成；另18个SAR优先窗口因为未找到RTA证明映射而未运行。
6个长期评价PARTIAL，0 EXACT；没有将有限窗口均值填为长期真值。完整原始候选/缓存仍留在本机，不进入此精简交接。

Hard EO：T/D=15007/15000ms，高优先级；Hard SAR：120011/120000ms；Soft：60000ms、Offset7300ms。
响应界EO14148、SAR114353ms；初始路径余量见JSON，两个计算CPU、RP10/11、NPU20、Rec99语义不变。
长期功率界[819.906151,826.168726]mW；相对TIME_FIRST的上界评分下降4.3548%，不是板级实测节能率。

**主线②更新**：加载此新接口，更新Hard节点映射/参数、RTA/路径初始余量、Soft实现和接口哈希。
与旧候选变化6个节点，详见mapping_changes.csv；不修改统一在线准入/重规划核心。
Soft CPU仍在线分配；NPU非抢占无Rec；Hard FPGA每Job必重构、Soft才允许复用。
新方案不使用M2/ImageMake FPGA，Soft无FPGA批次，不能宣称展示其批处理/复用收益。
把Soft Job一起计入Trace仍只有FFT/NMS两个RM；四RM实际执行的独立接口在function_validation/。
能耗排序目标是Hard-only长期安全上界，不是Hard+Soft总能耗全局最优。
DEVICE_IO_LOCK/Buffer/DDR/数值与模型切换条件仍按合同核对，不是整机硬实时认证。

TIME_FIRST混合Trace对照：PENDING_MANUAL_TARGETED_CHECK。只剩推荐场景3个窗口由用户手动补充，无需重搜。
命令见 `handoff/chapter4/formal_analysis/README.md`，未完成事项不能描述为已验证。

可从已导出CSV/Trace重画，无需原始pickle或重新仿真：

```bash
python -m handoff.chapter4.formal_analysis.figures \
  --archive handoff/chapter4/final_eo15 \
  --output experiments/real_heterogeneous/output/eo15_redraw
```

正式数据与当前接口的源SHA见manifest/archive_manifest。原接口和历史实验未覆盖。
