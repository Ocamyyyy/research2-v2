"""Freeze the first accepted bounded-screen scene; do not replace its winner."""
import argparse
from pathlib import Path
import shutil

from handoff.chapter4.formal_analysis.analysis import portable_interface
from .core import REPO,SOURCE,scene,read,save,write_config,parameter_signature


def export(study,output):
    study=Path(study);output=Path(output)
    if output.exists():raise FileExistsError(output)
    decision=read(study/'recommendation.json');selected=decision['selected']
    if selected is None:raise ValueError('No actual accepted scenario')
    sid=selected['scene'];base=read(study/'cases'/sid/'input.json')['joint_period_study']
    trace=study/'soft'/sid/f'{selected["soft_period_ms"]}_{selected["soft_offset_ms"]}'
    interface=portable_interface(read(trace/'runtime_interface.json'))
    if interface['selection_provenance']['coverage_constraint'] is not False:raise ValueError('A constrained winner cannot be exported')
    output.mkdir(parents=True)
    config=scene(base['eo_period_ms'],base['sar_period_ms'],eo_deadline=base['eo_deadline_ms'],
        sar_deadline=base['sar_deadline_ms'],soft=selected['soft_period_ms'],offset=selected['soft_offset_ms'])
    config['scenario']['status']='SCREENED_MODEL_SCENE_FOR_FORMAL_VALIDATION_NOT_BOARD_CERTIFICATION'
    assert parameter_signature(config)==parameter_signature(read(SOURCE))
    write_config(output/'input.json',config)
    save(output/'runtime_interface.json',interface)
    for filename in ('mixed_runtime.json','runtime_trace.json','trace_plan.json'):
        shutil.copy2(trace/filename,output/filename)
    for filename in ('screen.csv','screen_summary.json','deadline_screen.csv','targeted_searches.csv',
                     'all_soft_checks.csv','m2_comparison.csv','recommendation.json','report.md'):
        if (study/filename).exists():shutil.copy2(study/filename,output/filename)
    search_folder=Path(selected['search_folder'])
    for filename in ('summary.json','energy_components.json','incumbent.csv','generations.csv'):
        shutil.copy2(search_folder/filename,output/('search_'+filename))
    # All three algorithms get this SAME deterministic local preparation and
    # the SAME M2/non-M2 initial seeds, independently of the validation trace.
    formal=dict(schema='chapter4-joint-period-formal-v1',scene={
        **{k:base[k] for k in ('eo_period_ms','sar_period_ms','eo_deadline_ms','sar_deadline_ms')},
        'soft_offset_ms':selected['soft_offset_ms']},methods=['QHA','RANDOM','LLH_ONLY'],search_seeds=[91811,91812],
        search_unique_budget=384,local_candidate_cap=48,exact_boundaries=10000,
        soft_periods_ms=[60000,30000,15000,9000],runtime_ticks=360001,runtime_wall_seconds=900,
        coverage_constraint=False,operator_selection='fixed_uniform',
        frozen_search=dict(population=16,iterations=12,phase_iterations=1,elitism_ratio=.125,operators=['LLH1','LLH2','LLH4','LLH5']),
        budget_scope='384 search-unique requests per method plus identical common local preparation; report union/new RTA separately',
        caveat='Larger-budget winner may lose RM coverage; never replace it based on trace or finite energy')
    save(output/'formal_config.json',formal)
    (output/'README.md').write_text(f'''# 联合周期筛选通过的自然ImageMake候选

结论：{decision['status']}；不是四RM场景，不宣称证明不存在M2自然启用的解。
主候选Hard EO：T/D={base['eo_period_ms']}/{base['eo_deadline_ms']}ms，高优先级；
Hard SAR：T/D={base['sar_period_ms']}/{base['sar_deadline_ms']}ms，低优先级；
Soft EO：T={selected['soft_period_ms']}ms、Offset={selected['soft_offset_ms']}ms。

Hard映射仍按原BOUND_UPPER目标从全部自由候选中选取；M2合法映射只是共同初始候选。
128候选小规模搜索+共同局部准备，不是全局最优或最终384候选正式对照结果。
Hard能耗EXACT只针对Hard-only周期，不把Soft有限Trace均值加入或冒充该EXACT。

实际RM启动：{selected['actual_rm']}；功能切换：{selected['switches']}。
RP0运行FFT/NMS，RP1自然运行Soft ImageMake并驻留复用；M2未启用。未强制任何RM覆盖。
完整130.001s Trace已通过THEORY_FAIL_FAST，Hard两任务有完成，Soft有实际完成。
初次两份180s墙钟耗尽记录仍保留于原研究输出，未改写成成功窗口。

RuntimeManager入口：runtime_interface.json；保持原schema、资源/队列/预算/重规划语义。
真实Backend的Buffer、锁、DDR和DPR数值等价条件仍按冻结合同独立验证，不是板端认证。
输入input.json保留31/8/6合同和冻结参数，仅释放/截止期改变。

正式比较用formal_config.json，经Dry-run后由用户手动执行。384搜索预算下若winner不再启用ImageMake，应如实保留，不能回退选有功能的旧解。
''',encoding='utf-8')
    print(f'Screened scene exported: {output}',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--study',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();export(a.study,a.output)


if __name__=='__main__':main()
