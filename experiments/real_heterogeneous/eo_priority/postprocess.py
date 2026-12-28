"""Separate proof bounds, model EXACT and finite mixed-window statistics."""
import argparse
from itertools import combinations
from pathlib import Path
from statistics import mean, pstdev

from ..pilot_scenarios import read, save
from .runner import csv_rows


def summarize(root):
    config = read(root/'config.json'); runs = read(root/'summary.json')
    groups = {}; energy = []; runtime = []; dominance = []
    for run in runs:
        key = (run['priority'],run['eo_deadline_ms'],run['coverage'],run['method'])
        groups.setdefault(key,[]).append(run)
        if 'winner' in run:
            interval = run['winner']['energy']
            baseline = run.get('initial_baseline', {}).get('energy')
            energy.append({'run':run['run'],'method':run['method'],'priority':run['priority'],
                'period_profile':config.get('period_profile','ALIGNED'),
                'status':run['status'],'lower_mw':interval['lower_mw'],'upper_mw':interval['upper_mw'],
                'bound_upper_reduction_vs_initial_percent': None if not baseline else
                    100*(baseline['upper_mw']-interval['upper_mw'])/baseline['upper_mw'],
                'exact_mw':run['cycle']['average_power_mw'] if run['status']=='EXACT' else None,
                'hyperperiod_ticks':run.get('hyperperiod_ticks'), 'search_seconds':run['search_seconds']})
        for mixed in run.get('mixed',[]):
            completed = mixed['soft_completions']; ticks = mixed['ticks']
            scale = run.get('tick_ns',1000000)/1000000
            releases = mixed.get('soft_release_attempts')
            response = [c['completion_time']-c['release_time'] for c in completed]
            waits = mixed.get('observed_npu_ready_to_start',[])
            runtime.append({'run':run['run'],'soft_period_ms':mixed.get('soft_period_ms'),
                'observed_ms':ticks*scale,'horizon_complete':mixed['horizon_complete'],
                'hard_completed':len(mixed['hard_completions']),'hard_misses':len(mixed['hard_misses']),
                'soft_completed':len(completed),'soft_releases':None if releases is None else len(releases),
                'soft_dropped':mixed.get('soft_dropped_jobs'),
                'finite_window_completion_ratio':None if not releases else len(completed)/len(releases),
                'soft_mean_response_ms':None if not response else mean(response)*scale,
                'soft_throughput_per_second':None if ticks==0 else len(completed)/(ticks*scale/1000),
                'npu_positive_wait_count':sum(w['wait']>0 for w in waits),
                'npu_max_wait_ms':max((w['wait'] for w in waits),default=0)*scale,
                'rm_computations':mixed['rm_compute_instances_started'],
                'rm_switches':mixed['rm_switches_between_compute_instances'],
                'rec_operations':mixed['rec_operations_started'],'soft_reuse_batches':mixed['soft_reuse_batches'],
                'resource_utilization':mixed['resource_utilization']})
    comparisons = []
    for (priority,deadline,coverage,method),rows in groups.items():
        values = [r['winner']['energy']['upper_mw'] for r in rows if 'winner' in r]
        exact = [r['cycle']['average_power_mw'] for r in rows if r['status']=='EXACT']
        comparisons.append({'priority':priority,'eo_deadline_ms':deadline,'coverage':coverage,'method':method,
            'runs':len(rows),'bound_results':len(values),'exact_results':len(exact),
            'partial_results':sum(r['status']=='PARTIAL' for r in rows),
            'errors':sum(r['status']=='ERROR' for r in rows),
            'mean_upper_mw':None if not values else mean(values),'std_upper_mw':None if not values else pstdev(values),
            'mean_exact_mw':None if not exact else mean(exact)})
    for a,b in combinations((r for r in runs if 'winner' in r),2):
        if (a['priority'],a['eo_deadline_ms'],a['coverage']) != (b['priority'],b['eo_deadline_ms'],b['coverage']): continue
        av,bv = a['winner']['energy'],b['winner']['energy']
        if av['upper_mw']+1e-7 < bv['lower_mw']: dominance.append({'better':a['run'],'worse':b['run'],'criterion':'U_a < L_b'})
        elif bv['upper_mw']+1e-7 < av['lower_mw']: dominance.append({'better':b['run'],'worse':a['run'],'criterion':'U_b < L_a'})
    csv_rows(root/'method_comparison.csv',comparisons); csv_rows(root/'energy_results.csv',energy)
    csv_rows(root/'runtime_results.csv',runtime); csv_rows(root/'strict_interval_dominance.csv',dominance)
    save(root/'analysis.json',{'methods':comparisons,'strict_dominance':dominance,'runtime':runtime})
    text = ['# 第四章优先级联合实验结果','',
        f'周期组：{config.get("period_profile","ALIGNED")}；运行记录 {len(runs)}。',
        '', 'BOUND_UPPER 是搜索目标；EXACT 是规范状态循环下的模型长期值；混合窗口指标只描述有限 Trace。',
        '', '| 优先级 | EO D/ms | 覆盖 | 方法 | 上界均值/mW | EXACT数 | PARTIAL数 | ERROR数 |',
        '|---|---:|---|---|---:|---:|---:|---:|']
    for r in comparisons:
        text.append(f'|{r["priority"]}|{r["eo_deadline_ms"]}|{r["coverage"]}|{r["method"]}|'
                    f'{r["mean_upper_mw"]}|{r["exact_results"]}|{r["partial_results"]}|{r["errors"]}|')
    text += ['', '不能把较低上界直接描述为真实节能；只有上述严格区间关系能证明支配。',
             'EXACT 均值仅针对该方法已确认的子集；未取得配对真值时不得直接比较子集均值。',
             'N/A 不使用 PARTIAL 或有限均值填补。完整数据见本目录 CSV/JSON。']
    (root/'report.md').write_text('\n'.join(text)+'\n',encoding='utf-8')
    return comparisons


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--input',type=Path,required=True)
    summarize(p.parse_args().input)
