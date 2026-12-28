# 独立四RM功能验证候选

来自已完成正式对照的 `EO_FIRST_d15000_free_RANDOM_s91502`，Soft周期30000ms、Offset7300ms；Hard参数不变。
该方案不是主能耗winner，也不是覆盖约束最优解。按已有实际完整Trace的功能证据选作硬件验证，不修改优化排名。

实际RM启动：{'NMS': 36, 'FFT': 12, 'ImageMake': 12, 'M2': 3}；RP跨功能切换：{'10': 18, '11': 6}。
Soft完成12/12，Hard miss=0，
Soft复用批次17。四RM均有计算，不依靠初始加载名义覆盖。

使用本目录runtime_interface.json部署功能验证；不要与上级能耗主方案的映射、RTA、路径余量或Soft实现混用。
两套接口均保持统一调度核心/schema；模型功能Trace不替代DPR转换/Buffer/DDR等板端正确性验证。
