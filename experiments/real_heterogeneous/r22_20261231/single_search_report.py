"""Postprocess one completed search; never change its winner or model."""
import argparse
import csv
import pickle
from dataclasses import asdict
from pathlib import Path

from .model_suite import clean
from .model_protocol import nominal_eligibility
from .parameters import sha
from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import read,save,evaluate,reference_mapping,describe
from experiments.real_heterogeneous.period_joint_screen.core import key
from experiments.real_heterogeneous.eo_priority.runner import csv_rows
from experiments.real_heterogeneous.eo_priority.metrics import components


def savings(reference,winner):
    if reference.bounds is None or not reference.rta_schedulable:return None
    a,b=reference.bounds.intersection,winner.bounds.intersection
    return dict(minimum_percent=100*(1-b.upper_mw/a.lower_mw),
        maximum_percent=100*(1-b.lower_mw/a.upper_mw),
        upper_objective_reduction_percent=100*(1-b.upper_mw/a.upper_mw),
        strict_interval_dominance=b.upper_mw<a.lower_mw)


def generate(root,run_name):
    folder=root/'search'/run_name;result=read(folder/'result.json')
    report=folder/'analysis';report.mkdir(exist_ok=True)
    model=Chapter4Input(root/'input.json')
    records=pickle.loads((folder/'evaluations/experiment_cache.pkl').read_bytes())['records']
    mapping={tuple(map(int,k.split(':'))):v for k,v in result['training_winner']['mapping'].items()}
    winner=records[key(mapping)]
    valid=[r for r in records.values() if r.rta_schedulable and r.bounds]
    assert winner.bounds.intersection.upper_mw==min(r.bounds.intersection.upper_mw for r in valid)
    assert len(records)==result['unique']==384
    save(report/'winner_rta_and_paths.json',clean(describe(winner,model)))
    save(report/'winner_bounds.json',asdict(winner.bounds))
    map_rows=[]
    for (tid,nid),rid in sorted(mapping.items()):
        implementation=model.definitions[(tid,nid)]['implementations'][str(rid)]
        node=next(t for t in winner.mapped_tasks if t.task_id==tid).nodes[nid]
        map_rows.append(dict(task=model.task_names[tid],node=model.external_ids[(tid,nid)],resource=rid,
            kind=implementation['kind'],rm=implementation.get('rm'),execution_ticks=node.execution_time,
            reconfiguration_ticks=node.reconfiguration_time))
    csv_rows(report/'winner_mapping.csv',map_rows)
    from experiments.real_heterogeneous.soft_mapping import choose_soft_mapping
    soft_choice,_=choose_soft_mapping(winner.mapped_tasks,model.soft_tasks,model.platform,
        {k:v for k,v in model.capabilities.items() if k[0]>=len(model.hard_tasks)})
    csv_rows(report/'soft_mapping.csv',[dict(task=model.task_names[t.task_id],node=model.external_ids[(t.task_id,n.node_id)],
        resource=n.mapped_resource,kind=n.node_type.value,rm=n.bitstream,cpu_dispatch='ONLINE' if n.is_cpu() else None)
        for t in soft_choice['tasks'] for n in t.nodes.values()])
    baseline_mapping={tuple(map(int,k.split(':'))):v for k,v in read(root/'screen.json')['time_first_feasible_baseline']['mapping'].items()}
    baseline=records[key(baseline_mapping)]
    # Raw TIME_FIRST has no FPGA in this model; evaluate unchanged for transparency,
    # but do not treat it as eligible for the constrained experiment.
    raw=evaluate(model,reference_mapping(model,'time_first'),'RAW_TIME_FIRST_POSTPROCESS_ONLY')
    references={}
    for name,r in [('COMMON_QUALIFIED_TIME_FIRST_REFERENCE',baseline),('RAW_TIME_FIRST',raw)]:
        references[name]=dict(result=describe(r,model),nominal=nominal_eligibility(model,r.mapping),
            savings=savings(r,winner),components=components(r) if r.bounds else None)
    save(report/'time_first_comparison.json',clean(references))
    rta=[];paths=[]
    for tid,tr in winner.rta_result.task_results.items():
        rta.append(dict(task=model.task_names[tid],response_ticks=tr.worst_response_time,
            deadline_ticks=tr.deadline,margin_ticks=tr.deadline-tr.worst_response_time,
            margin_percent=100*(tr.deadline-tr.worst_response_time)/tr.deadline))
        for pid,p in tr.path_results.items():
            paths.append({**asdict(p),'task':model.task_names[tid],'path_id':pid})
    csv_rows(report/'hard_rta.csv',rta);csv_rows(report/'initial_path_slack.csv',paths)
    modes={};hard_jobs=[];soft_jobs=[]
    for mode,q in result['trace_qualifications'].items():
        source=folder/'runtime'/mode
        mixed=read(source/'mixed_runtime.json') if (source/'mixed_runtime.json').exists() else {}
        modes[mode]=dict(qualification=q,ticks=mixed.get('ticks'),hard_completed=len(mixed.get('hard_completions',[])),
            hard_misses=mixed.get('hard_misses'),timing_model_violated=mixed.get('timing_model_violated',False),
            soft_reuse_batches=mixed.get('soft_reuse_batches'),feedback_replans=mixed.get('feedback_replans'))
        if (source/'soft_npu_wait.json').exists():
            waiting=read(source/'soft_npu_wait.json');reason_counts={}
            for row in waiting:
                for reason,ticks in row['reason_ticks'].items():reason_counts[reason]=reason_counts.get(reason,0)+ticks
            modes[mode]['npu_wait_reason_node_ticks']=reason_counts
            modes[mode]['pending_npu_wait_max_at_saved_tick']=max((mixed.get('ticks',0)-row['ready']
                for row in waiting if row['submit'] is None),default=0)
        for row in mixed.get('hard_completions',[]):
            hard_jobs.append(dict(mode=mode,**row,response_ticks=row['completion_time']-row['release_time']))
        for row in mixed.get('soft_completions',[]):
            soft_jobs.append(dict(mode=mode,**row,response_ticks=row['completion_time']-row['release_time']))
    csv_rows(report/'hard_jobs.csv',hard_jobs);csv_rows(report/'soft_jobs.csv',soft_jobs)
    detail=components(winner)
    power_rows=[dict(component='CPU计算',lower_mw=detail['cpu_dynamic_mw'],upper_mw=detail['cpu_dynamic_mw']),
        dict(component='NPU配套PL驻留及活动',lower_mw=detail['npu_pl_resident_and_activity_mw'],upper_mw=detail['npu_pl_resident_and_activity_mw']),
        dict(component='RM执行动态增量',lower_mw=detail['fpga_dynamic_increment_mw'],upper_mw=detail['fpga_dynamic_increment_mw']),
        dict(component='RM驻留',lower_mw=sum(r['resident_baseline_lower_mw'] for r in detail['rp']),upper_mw=sum(r['resident_baseline_upper_mw'] for r in detail['rp'])),
        dict(component='FPGA重配置',lower_mw=sum(r['reconfiguration_lp_lower_mw'] for r in detail['rp']),upper_mw=sum(r['reconfiguration_lp_upper_mw'] for r in detail['rp']))]
    csv_rows(report/'five_power_components.csv',power_rows)
    # Current request explicitly lists FFT, NMS and ImageMake. Report that stricter
    # acceptance separately from the unchanged existing any-three protocol.
    target={'FFT','NMS','ImageMake'}
    specific=all(target<=set(q.get('actual_compute_functions',[])) for q in result['trace_qualifications'].values())
    any_three=all(q.get('window_complete') and len(q.get('actual_compute_functions',[]))>=3
        for q in result['trace_qualifications'].values())
    margin_ok=all(r['margin_percent']>=5 for r in rta)
    gain=references['COMMON_QUALIFIED_TIME_FIRST_REFERENCE']['savings']
    protocol_ok=result['status']=='QUALIFIED'
    recommend=protocol_ok and specific and margin_ok and gain['minimum_percent']>=2
    summary=dict(run=run_name,unique=len(records),status=result['status'],winner_is_actual_minimum_upper=True,
        search_seconds=result['seconds'],duplicates=result['duplicates'],stop_reason=result['stop_reason'],
        qbit_updates=result['qbit_updates'],actual_rta_calls=result['actual_new_rta_evaluations'],
        feasible_candidates=len(valid),candidate_status_counts={s:sum(r.status==s for r in records.values()) for s in sorted({r.status for r in records.values()})},
        lower_mw=winner.bounds.intersection.lower_mw,upper_mw=winner.bounds.intersection.upper_mw,
        EXACT=None,rta=rta,references=references,runtime=modes,any_three_actual_coverage_passed=any_three,
        full_experiment_protocol_passed=protocol_ok,
        requested_fft_nms_imagemake_all_present=specific,margin_at_least_5_percent=margin_ok,
        recommend_start_30_runs=recommend,model_changed=False,DEPLOYMENT_APPROVED=False)
    save(report/'summary.json',clean(summary))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'font.family':['Microsoft YaHei','DejaVu Sans'],'axes.unicode_minus':False})
    with (folder/'incumbent_trajectory.csv').open(encoding='utf-8-sig') as f:
        rows=[r for r in csv.DictReader(f) if r['score_mw']]
    fig,ax=plt.subplots(figsize=(6.5,4))
    ax.step([int(r['unique_index']) for r in rows],[float(r['score_mw']) for r in rows],where='post',color='#DF7A5E')
    ax.set(xlabel='唯一候选评价次数',ylabel='长期功率安全上界 / mW');fig.tight_layout()
    fig.savefig(report/'qha_convergence.jpg',dpi=600);fig.savefig(report/'qha_convergence.pdf');plt.close(fig)
    csv_rows(report/'qha_convergence.csv',rows)
    lines=['# r22 单次384候选正式搜索结果','',
        f"唯一候选384，RTA可行且实验资格通过{len(valid)}；最终状态：{result['status']}。",
        f"搜索用时{result['seconds']:.3f}秒；重复候选{result['duplicates']}；实际RTA调用{result['actual_new_rta_evaluations']}。fixed uniform的Q-bit更新为{result['qbit_updates']}，符合冻结协议。",
        f"实际 winner 长期功率界 [{summary['lower_mw']:.6f}, {summary['upper_mw']:.6f}] mW；未作循环确认，EXACT=N/A。",
        f"相对公共合格TIME_FIRST参考的确定节能区间 [{gain['minimum_percent']:.3f}%, {gain['maximum_percent']:.3f}%]。",
        '公共参考仅为预先统一参考池中的可行参考，不是全空间执行时间最优。原始TIME_FIRST不满足Hard FPGA/三RM资格，结果单独保留，不冒称同约束正式基线。','',
        '| Hard任务 | RTA/ms | 截止期/ms | 余量/ms | 余量比例 |','|---|---:|---:|---:|---:|']
    raw_gain=references['RAW_TIME_FIRST']['savings']
    if raw_gain is not None:
        lines.insert(7,f"原始TIME_FIRST长期功率界[{raw.bounds.intersection.lower_mw:.6f},{raw.bounds.intersection.upper_mw:.6f}]mW；相对此参考节能区间[{raw_gain['minimum_percent']:.3f}%,{raw_gain['maximum_percent']:.3f}%]。负数表示当前winner功率更高，不能把相对公共合格参考的节能率移用到原始TIME_FIRST。")
    lines += [f"| {r['task']} | {r['response_ticks']} | {r['deadline_ticks']} | {r['margin_ticks']} | {r['margin_percent']:.3f}% |" for r in rta]
    lines += ['', '| 模式 | 实际RM计算次数 | 功能切换 | DPR | Soft配置复用 |','|---|---|---|---:|---:|']
    for mode,m in modes.items():
        q=m['qualification'];lines.append(f"| {mode} | {q.get('actual_compute_counts')} | {q.get('compute_function_switches')} | {q.get('actual_dpr_starts')} | {m['soft_reuse_batches']} |")
    lines += ['', 'RM次数按窗口内正时长计算区间的节点实例去重，包含窗口末仍在途的实例，不等同已完成节点数。','']
    for mode,m in modes.items():
        q=m['qualification'];lines += ['',f'**{mode}**','']
        for s in q.get('soft_streams',[]):
            lines.append(f"\n{s['task']}：完成{s['completed']}/{s['requested']}，丢弃{s['dropped']}，平均/最大响应{s['response_mean']}/{s['response_max']}ms，NPU平均/最大等待{s['npu_wait_mean']}/{s['npu_wait_max']}ms。")
        lines.append(f"\nHard完成{m['hard_completed']}，截止期违例{len(m['hard_misses'] or [])}；NPU等待原因（节点累计tick，允许不同节点重叠）：{m.get('npu_wait_reason_node_ticks')}。")
        lines.append(f"\n窗口末尚未提交的NPU节点最大已等待{m.get('pending_npu_wait_max_at_saved_tick')}ms；上面的NPU等待均值/最大值只统计已提交样本。未完成不等于丢弃。")
    lines += ['',f"两模式实际三RM覆盖：{any_three}；完整实验协议（含Soft服务/等待）通过：{protocol_ok}；本轮表列FFT/NMS/ImageMake齐备：{specific}；所有Hard余量≥5%：{margin_ok}。",
        f"是否建议启动30次：{recommend}。未改变模型、参数、winner及准入规则；未启动30次批量实验或冻结实物合同。",
        '逐路径阻塞、干扰和余量另存winner_rta_and_paths.json及initial_path_slack.csv；未将整个Job余量分配给所有路径。Soft保持正式负载均衡结果，不人工改为FPGA。',
        '未通过时停止并保留实际winner，不重新搜索或用参考/次优映射替代。有限窗口与证明级能耗界分开，未声称全局最优。']
    for tid,tr in winner.rta_result.task_results.items():
        worst=max(tr.path_results.values(),key=lambda p:p.response_time)
        lines.append(f"\n{model.task_names[tid]}最坏路径：必要长度{worst.path_length}ms，自干扰{worst.self_interference}ms，高优先级干扰{worst.hp_interference}ms，低优先级阻塞{worst.lp_blocking}ms；完整分解以逐路径JSON为准。")
    lines += ['', '| 功率分项 | 下界/mW | 上界/mW |','|---|---:|---:|']
    lines += [f"| {r['component']} | {r['lower_mw']:.6f} | {r['upper_mw']:.6f} |" for r in power_rows]
    lines.append('分项区间为可加保守贡献，和可能略宽于最终多界交集；不将驻留内的执行基线重复加一遍。未用RP仍保留Bypass驻留功耗。')
    (report/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    save(report/'source_sha256.json',{str(p.relative_to(root)):sha(p) for p in [root/'manifest.json',root/'input.json',folder/'result.json',folder/'evaluations/experiment_cache.pkl']})
    print('REPORT',report,'RECOMMEND_30',recommend,flush=True)
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,default=Path('experiments/real_heterogeneous/output/r22_model_004'))
    p.add_argument('--run',default='QHA_s92511_b384');a=p.parse_args();generate(a.output,a.run)
