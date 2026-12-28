# 双Soft EO完整QHA实验结果

两组QHA均完成384唯一候选预算（另有相同公共局部准备），先按最终训练上界选winner，再进行Soft负载及Trace验证。没有按ImageMake覆盖回退到较差映射。

Hard EO：T/D=15001/15000ms，高优先级；Hard SAR：90001/90000ms；两个独立Soft EO均T=15000ms，Offset=7300/14800ms。

|QHA Seed|Hard能耗界/mW|状态|Hard完成/miss|Soft完成/请求|Rec|复用批次|
|---|---|---|---|---|---|---|
|91831|[854.867018,862.037888]|PARTIAL|70/0|119/120|240|119|
|91832|[849.250101,856.420971]|PARTIAL|70/0|119/120|121|118|

最终推荐Seed 91832，取最低训练安全上界；不是全局最优声明。
ImageMake/FFT/NMS次数见rm_execution.csv。M2若为0，不能称四RM覆盖；RP1仅ImageMake时不声称发生RP1跨功能切换。
Soft实现类别仍由原名义负载均衡离线选择；CPU核分配、FPGA/NPU安全接纳在线执行。
完整900001ms窗口内未完成的末尾Job与丢弃分别统计，不把完成/全部请求直接解释为稳态服务成功率。
能耗表仅为Hard-only长期模型分项，未将Soft有限Trace转换为长期能耗真值。新场景PARTIAL不得继承旧整周期场景的EXACT。
模型以两条独立Soft任务流的Buffer/输入身份为前提，实际DDR、设备互斥及板端条件仍需主线②核查。
该实验仅含两组QHA，不声称胜过Random或LLH-only；原三算法实验结果独立保留。
