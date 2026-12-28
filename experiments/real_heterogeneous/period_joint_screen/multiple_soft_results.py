"""Complete paired QHA finite traces and reproduce multi-Soft study tables."""
import argparse
from collections import Counter
from copy import deepcopy
import csv
import hashlib
import json
from pathlib import Path
from statistics import mean

from .core import read, save, write_config, Chapter4Input, evaluate, scene
from .multiple_soft_eo import workload
from experiments.real_heterogeneous.pilot_validation import mixed_trace
from experiments.real_heterogeneous.eo_priority.runner import csv_rows, trace_metrics, interface_for
from experiments.real_heterogeneous.eo_priority.metrics import components
from experiments.real_heterogeneous.soft_mapping import choose_soft_mapping
from handoff.chapter4.formal_analysis.analysis import portable_interface, check_trace


def paired_traces(root):
    summary = read(root/'summary.json')
    if summary['status'] != 'FOUND':
        raise ValueError('The final-winner scene has not passed its full trace')
    selected = summary['selected_case']
    row = next(r for r in summary['rows'] if r['case'] == selected)
    c = read(root/'manifest.json')['config']; p = c['scene']
    chosen_seed = read(root/'qha_source.json')['seed']
    results = []
    for index, search in enumerate(read(root/'qha_runs.json'), 1):
        folder = root/selected if search['seed'] == chosen_seed else root/'comparison'/f'QHA_s{search["seed"]}'
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder/'input.json').exists():
            write_config(folder/'input.json', workload(scene(p['eo_period_ms'], p['sar_period_ms'],
                eo_deadline=p['eo_deadline_ms'], sar_deadline=p['sar_deadline_ms']),
                row['soft_count'], row['period_ms'], c['base_offset_ms']))
        model = Chapter4Input(folder/'input.json')
        mapping = {tuple(map(int,k.split(':'))):v for k,v in search['winner']['mapping'].items()}
        record = evaluate(model, mapping, 'FINAL_QHA')
        if not record.rta_schedulable:
            raise ValueError('A final QHA winner lost its RTA proof')
        choice, _ = choose_soft_mapping(record.mapped_tasks, model.soft_tasks, model.platform,
                                       {k:v for k,v in model.capabilities.items() if k[0] >= 2})
        target = read(root/'manifest.json')['ticks']
        if not (folder/'mixed_runtime.json').exists() or read(folder/'mixed_runtime.json')['ticks'] < target:
            print(f'[PAIRED {index}/2] START | QHA {search["seed"]} | {target} ticks', flush=True)
            mixed_trace(record, model, folder, target, wall_seconds=c['runtime_wall_seconds'],
                progress_callback=lambda e: print(f'[PAIRED {index}/2] Tick {e["ticks"]}/{target} | '
                    f'Hard {e["hard_completed"]} Soft {e["soft_completed"]}', flush=True))
        else:
            print(f'[PAIRED {index}/2] SKIP | saved complete trace', flush=True)
        mixed = trace_metrics(folder, model)
        check_trace(mixed, read(folder/'runtime_trace.json'))
        details = components(record); save(folder/'hard_energy_components.json', details)
        interface = interface_for(record, model, choice, search['cycle'], selection=dict(
            objective='BOUND_UPPER', method='QHA', search_seed=search['seed'],
            unique_budget=384, coverage_constraint=False, winner_selected_before_soft_trace=True,
            global_optimum_proven=False, independent_soft_streams=True))
        # Duplicate application instances share the pinned Soft graph, not a
        # fabricated soft_eo_1/graph.json. Preserve unique application names.
        names = [t['name'] for t in interface['task_contracts']]
        for task in interface['task_contracts']:
            if task['criticality'] == 'soft': task['name'] = 'soft_eo'
        interface = portable_interface(interface)
        for task, task_name in zip(interface['task_contracts'], names): task['name'] = task_name
        interface.pop('input_sha256', None)
        # Canonicalize JSON key types/tuples before hashing the on-disk form.
        interface = json.loads(json.dumps(interface, default=str))
        interface['input_sha256'] = hashlib.sha256(json.dumps(interface,sort_keys=True).encode()).hexdigest()
        save(folder/'runtime_interface.json', interface)
        results.append((search, model, mixed, folder))
    return results


def analyze(root, plots=True):
    results = paired_traces(root)
    output = root/'analysis'; output.mkdir(exist_ok=True)
    search_rows=[]; jobs=[]; util=[]; convergence=[]; rm=[]; mapping=[]; energy=[]
    for search, model, mixed, folder in results:
        seed = search['seed']; candidates = read(Path(search['folder'])/'candidates.json')
        search_rows.append(dict(seed=seed, unique_search=search['search_unique'],
            evaluated_with_local=search['total_distinct_evaluated'],
            rta_feasible_with_local=sum(r['rta_pass'] is True for r in candidates),
            rta_feasible_percent_with_local=100*sum(r['rta_pass'] is True for r in candidates)/len(candidates),
            lower_mw=search['winner']['lower_mw'], upper_mw=search['winner']['upper_mw'],
            energy_status=search['status'], search_seconds=search['seconds'],
            ticks=mixed['ticks'], horizon_complete=mixed['horizon_complete'],
            hard_misses=len(mixed['hard_misses']), hard_completed=len(mixed['hard_completions']),
            soft_completed=len(mixed['soft_completions']), soft_requests=len(mixed['soft_release_attempts']),
            soft_dropped=mixed['soft_dropped_jobs'], rec_count=mixed['rec_operations_started'],
            reuse=mixed['soft_reuse_batches'], runtime_seconds=mixed['seconds']))
        for kind in ('hard','soft'):
            for tid in sorted({t.task_id for t in (model.hard_tasks if kind=='hard' else model.soft_tasks)}):
                events=[e for e in mixed[f'{kind}_completions'] if e['task_id']==tid]
                response=[e['completion_time']-e['release_time'] for e in events]
                requests = sum(e['task_id']==tid for e in mixed['soft_release_attempts']) if kind=='soft' else None
                jobs.append(dict(seed=seed,task_id=tid,name=model.task_names[tid],criticality=kind,
                    completed=len(events),requests=requests,response_mean_ms=mean(response) if response else None,
                    response_max_ms=max(response) if response else None,
                    observed_min_deadline_margin_ms=min((e['absolute_deadline']-e['completion_time'] for e in events),default=None)
                        if kind=='hard' else None))
        for rid, value in mixed['resource_utilization'].items(): util.append(dict(seed=seed,resource=int(rid),utilization=value))
        for bitstream in ('FFT','M2','ImageMake','NMS'):
            rm.append(dict(seed=seed,rm=bitstream,compute_starts=mixed['rm_compute_instances_started'].get(bitstream,0)))
        with (Path(search['folder'])/'incumbent.csv').open(encoding='utf-8-sig') as f:
            for r in csv.DictReader(f): convergence.append(dict(seed=seed,**r))
        iface = read(folder/'runtime_interface.json')
        for task in iface['soft_tasks']:
            for node in task['nodes']:mapping.append(dict(seed=seed,criticality='soft',task_id=task['task_id'],**node))
        for key, rid in search['winner']['mapping'].items():
            tid,nid=map(int,key.split(':'));mapping.append(dict(seed=seed,criticality='hard',task_id=tid,
                node_id=nid,name=model.external_ids[(tid,nid)],resource=rid))
        detail = read(folder/'hard_energy_components.json')
        for k in ('cpu_dynamic_mw','npu_pl_resident_and_activity_mw','fpga_dynamic_increment_mw'):
            energy.append(dict(seed=seed,component=k,lower_mw=detail[k],upper_mw=detail[k]))
        for k in ('resident_baseline','reconfiguration_lp'):
            energy.append(dict(seed=seed,component=k,
                lower_mw=sum(r[k+'_lower_mw'] for r in detail['rp']),
                upper_mw=sum(r[k+'_upper_mw'] for r in detail['rp'])))
    for filename,rows in [('search_results',search_rows),('jobs',jobs),('resource_utilization',util),
        ('rm_execution',rm),('convergence',convergence),('final_mapping',mapping),('hard_energy_components',energy)]:
        csv_rows(output/f'{filename}.csv',rows)
    final = read(root/'qha_source.json')
    summary = dict(selected_search_seed=final['seed'], selection='Minimum final training BOUND_UPPER after both complete QHA searches',
        runs=search_rows, tasks=jobs, rm_execution=rm, scope='Hard-only proven power ranges; mixed finite model trace; no mixed long-term EXACT',
        algorithms_compared=['QHA'], global_optimum_proven=False)
    save(output/'summary.json', summary)
    lines=['# 双Soft EO完整QHA实验结果','',
        '两组QHA均完成384唯一候选预算（另有相同公共局部准备），先按最终训练上界选winner，再进行Soft负载及Trace验证。没有按ImageMake覆盖回退到较差映射。',
        '', 'Hard EO：T/D=15001/15000ms，高优先级；Hard SAR：90001/90000ms；两个独立Soft EO均T=15000ms，Offset=7300/14800ms。',
        '', '|QHA Seed|Hard能耗界/mW|状态|Hard完成/miss|Soft完成/请求|Rec|复用批次|',
        '|---|---|---|---|---|---|---|']
    for r in search_rows:lines.append(f'|{r["seed"]}|[{r["lower_mw"]:.6f},{r["upper_mw"]:.6f}]|{r["energy_status"]}|'
        f'{r["hard_completed"]}/{r["hard_misses"]}|{r["soft_completed"]}/{r["soft_requests"]}|{r["rec_count"]}|{r["reuse"]}|')
    lines += ['', f'最终推荐Seed {final["seed"]}，取最低训练安全上界；不是全局最优声明。',
        'ImageMake/FFT/NMS次数见rm_execution.csv。M2若为0，不能称四RM覆盖；RP1仅ImageMake时不声称发生RP1跨功能切换。',
        'Soft实现类别仍由原名义负载均衡离线选择；CPU核分配、FPGA/NPU安全接纳在线执行。',
        '完整900001ms窗口内未完成的末尾Job与丢弃分别统计，不把完成/全部请求直接解释为稳态服务成功率。',
        '能耗表仅为Hard-only长期模型分项，未将Soft有限Trace转换为长期能耗真值。新场景PARTIAL不得继承旧整周期场景的EXACT。',
        '模型以两条独立Soft任务流的Buffer/输入身份为前提，实际DDR、设备互斥及板端条件仍需主线②核查。',
        '该实验仅含两组QHA，不声称胜过Random或LLH-only；原三算法实验结果独立保留。']
    (output/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    if plots: figures(output, results)
    print(f'COMPLETE | {output}',flush=True)
    return summary


def figures(output, results):
    from handoff.chapter4.formal_analysis.figures import configure,store,PALETTE
    import matplotlib.pyplot as plt
    import pandas as pd
    configure(); folder=output/'figures';folder.mkdir(exist_ok=True)
    c=pd.read_csv(output/'convergence.csv');print('CONVERGENCE COLUMNS',list(c.columns),flush=True)
    x=next(k for k in ('unique_index','unique_candidates','unique_evaluations') if k in c.columns)
    y=next(k for k in ('score_mw','best_score','score') if k in c.columns)
    fig,ax=plt.subplots(figsize=(7,3.5))
    for (seed,g),color in zip(c.groupby('seed'),(PALETTE['navy'],PALETTE['terracotta'])):
        ax.step(g[x],g[y],where='post',label=f'QHA {seed}',color=color)
    ax.set(xlabel='已评价唯一候选数',ylabel='Hard长期功率安全上界 / mW');ax.legend(frameon=False);ax.grid(alpha=.2)
    store(fig,folder,'图01_QHA完整预算收敛','两组均完整执行384唯一候选；训练上界，不是EXACT功率。',c)
    u=pd.read_csv(output/'resource_utilization.csv')
    p=u.pivot(index='resource',columns='seed',values='utilization').reindex([0,1,10,11,20,99])*100
    ax=p.plot.bar(color=[PALETTE['navy'],PALETTE['sage']],figsize=(7,3.5),rot=0)
    ax.set_xticklabels(['CPU0','CPU1','RP0','RP1','NPU','Rec']);ax.set(xlabel='计算与配置资源',ylabel='窗口利用率 / %')
    ax.grid(axis='y',alpha=.2)
    store(ax.figure,folder,'图02_双Soft资源利用率','相同900.001s连续模型窗口；包括Hard与Soft。',u)
    r=pd.read_csv(output/'rm_execution.csv');p=r.pivot(index='rm',columns='seed',values='compute_starts')
    ax=p.plot.bar(color=[PALETTE['navy'],PALETTE['gold']],figsize=(7,3.5),rot=0)
    ax.set(xlabel='RM功能',ylabel='实际计算启动次数');ax.grid(axis='y',alpha=.2)
    store(ax.figure,folder,'图03_RM实际执行','不以初始化配置或名义映射代替实际计算；M2为0时保留零柱。',r)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--study-root',type=Path,required=True)
    p.add_argument('--no-plots',action='store_true');a=p.parse_args()
    analyze(a.study_root.resolve(),not a.no_plots)


if __name__=='__main__':main()
