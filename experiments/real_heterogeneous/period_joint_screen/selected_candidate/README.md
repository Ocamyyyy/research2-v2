# 联合周期筛选通过的自然ImageMake候选

结论：FOUND_IMAGE_FALLBACK；不是四RM场景，不宣称证明不存在M2自然启用的解。
主候选Hard EO：T/D=15000/15000ms，高优先级；
Hard SAR：T/D=180000/90000ms，低优先级；
Soft EO：T=60000ms、Offset=7300ms。

Hard映射仍按原BOUND_UPPER目标从全部自由候选中选取；M2合法映射只是共同初始候选。
128候选小规模搜索+共同局部准备，不是全局最优或最终384候选正式对照结果。
Hard能耗EXACT只针对Hard-only周期，不把Soft有限Trace均值加入或冒充该EXACT。

实际RM启动：{'NMS': 9, 'ImageMake': 3, 'FFT': 6}；功能切换：{'10': 6}。
RP0运行FFT/NMS，RP1自然运行Soft ImageMake并驻留复用；M2未启用。未强制任何RM覆盖。
完整130.001s Trace已通过THEORY_FAIL_FAST，Hard两任务有完成，Soft有实际完成。
初次两份180s墙钟耗尽记录仍保留于原研究输出，未改写成成功窗口。

RuntimeManager入口：runtime_interface.json；保持原schema、资源/队列/预算/重规划语义。
真实Backend的Buffer、锁、DDR和DPR数值等价条件仍按冻结合同独立验证，不是板端认证。
输入input.json保留31/8/6合同和冻结参数，仅释放/截止期改变。

正式比较用formal_config.json，经Dry-run后由用户手动执行。384搜索预算下若winner不再启用ImageMake，应如实保留，不能回退选有功能的旧解。
