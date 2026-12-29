"""Read-only statistics for the 30-run supplement; no RTA/search/simulation."""
import csv
from math import isfinite
from pathlib import Path
from statistics import mean,median,stdev

from experiments.real_heterogeneous.period_joint_screen.core import read,save
from experiments.real_heterogeneous.eo_priority.runner import csv_rows
from experiments.real_heterogeneous.period_joint_screen.dual_soft_comparison_analysis import saving_interval

COMPONENTS=['CPU','NPU_PL','RM_RESIDENT','RM_DYNAMIC','FPGA_REC']


def summary_stats(values):
    if not values:return dict(n=0,mean=None,std=None,median=None,min=None,max=None)
    return dict(n=len(values),mean=mean(values),std=stdev(values) if len(values)>1 else None,
                median=median(values),min=min(values),max=max(values))


def component_intervals(details):
    return dict(CPU=(details['cpu_dynamic_mw'],)*2,
        NPU_PL=(details['npu_pl_resident_and_activity_mw'],)*2,
        RM_DYNAMIC=(details['fpga_dynamic_increment_mw'],)*2,
        RM_RESIDENT=(sum(r['resident_baseline_lower_mw'] for r in details['rp']),
                     sum(r['resident_baseline_upper_mw'] for r in details['rp'])),
        FPGA_REC=(sum(r['reconfiguration_lp_lower_mw'] for r in details['rp']),
                  sum(r['reconfiguration_lp_upper_mw'] for r in details['rp'])))


def read_curve(path,budget=384):
    rows=list(csv.DictReader(Path(path).open(encoding='utf-8-sig')))
    if [int(r['unique_index']) for r in rows]!=list(range(1,budget+1)):
        raise ValueError('Completed search curve must contain each unique count 1..384 exactly once')
    values=[float(r['score_mw']) for r in rows]
    if not all(isfinite(x) for x in values):raise ValueError('Nonfinite incumbent curve')
    if any(b>a+1e-8 for a,b in zip(values,values[1:])):raise ValueError('Best-score curve increased')
    return values


def convergence_stats(curves):
    if not curves:return []
    if len({len(c) for c in curves})!=1:raise ValueError('Cannot align different candidate budgets')
    return [dict(unique_index=i+1,**summary_stats([c[i] for c in curves])) for i in range(len(curves[0]))]


def analyze(records,baseline,c,output,*,allow_incomplete=False,plots=True):
    output=Path(output).resolve()
    from .runner import resolve
    for target in (resolve(c['previous_output']),resolve(c['deployment_package'])):
        if output==target or target in output.parents:raise ValueError('Cannot write analysis into frozen or historical results')
    expected={(m,s) for m in c['methods'] for s in c['search_seeds']}
    keys=[(r['method'],r['seed']) for r in records]
    if len(keys)!=len(set(keys)) or not set(keys)<=expected:raise ValueError('Duplicate/unexpected search samples')
    complete=[r for r in records if r['run_status']=='COMPLETE']
    actual={(r['method'],r['seed']) for r in complete}
    if actual!=expected and not allow_incomplete:
        raise ValueError(f'Only {len(actual)}/30 completed; use --allow-incomplete for explicitly labelled interim statistics')
    output.mkdir(parents=True,exist_ok=True)
    status='COMPLETE_30_OF_30' if actual==expected else 'PREVIEW_INCOMPLETE_SAMPLE_SET'
    base=baseline['search']['winner'];blo,bhi=base['lower_mw'],base['upper_mw']
    bdetails=read(Path(baseline['mixed_folder'])/'hard_energy_components.json')
    bcomp=component_intervals(bdetails)
    runs=[];convergence=[];energy=[];curve_groups={m:[] for m in c['methods']}
    for r in complete:
        s=r['search'];folder=Path(s['folder']);w=s['winner']
        if s['search_unique']!=384 or not w['rta_pass']:raise ValueError('Budget/RTA contract violated')
        lo,hi=w['lower_mw'],w['upper_mw']
        if not all(isfinite(v) for v in (lo,hi)) or not 0<lo<=hi+1e-8:raise ValueError('Invalid power interval')
        curve=read_curve(folder/'incumbent.csv')
        if abs(curve[-1]-hi)>1e-8:raise ValueError('Final training incumbent differs from reported winner')
        exact=s.get('cycle',{}).get('average_power_mw') if s['status']=='EXACT' else None
        if exact is not None and not lo-1e-6<=exact<=hi+1e-6:raise ValueError('EXACT escaped safety interval')
        comp=component_intervals(read(folder/'energy_components.json'))
        total_lo=sum(x[0] for x in comp.values());total_hi=sum(x[1] for x in comp.values())
        if total_hi<lo-1e-6 or total_lo>hi+1e-6:
            raise ValueError('Component power ranges inconsistent with final total interval; no rescaling permitted')
        sl,su=saving_interval(lo,hi,blo,bhi)
        row=dict(method=r['method'],seed=r['seed'],reused=r['reused'],unique_search=s['search_unique'],
            lower_mw=lo,upper_mw=hi,relative_bound_width_percent=100*(hi-lo)/hi,
            training_upper_reduction_percent=100*(1-hi/bhi),
            proven_hard_savings_lower_percent=sl,proven_hard_savings_upper_percent=su,
            energy_status=s['status'],exact_mw=exact,
            search_seconds_original=s['seconds'] if r.get('search_cost_status') in (None,'COMPLETE_UNINTERRUPTED_PASS') else None,
            successful_control_pass_seconds=s['seconds'],
            search_cost_status=r.get('search_cost_status','PRIOR_ORIGINAL_SEARCH_TIME'),
            current_invocation_seconds=r.get('current_invocation_seconds'),
            processed_boundaries=s.get('processed_boundaries'),new_rta_calls=s.get('new_rta_calls'),
            cache_hits=s.get('cache_hits'),component_sum_lower_mw=total_lo,component_sum_upper_mw=total_hi,
            component_sum_upper_minus_objective_mw=total_hi-hi,source_folder=str(folder))
        runs.append(row);curve_groups[r['method']].append(curve)
        for i,v in enumerate(curve,1):convergence.append(dict(method=r['method'],seed=r['seed'],unique_index=i,score_mw=v))
        for component in COMPONENTS:
            l,u=comp[component];bl,bu=bcomp[component]
            energy.append(dict(method=r['method'],seed=r['seed'],component=component,lower_mw=l,upper_mw=u,
                delta_lower_mw=l-bu,delta_upper_mw=u-bl,upper_delta_vs_baseline_mw=u-bu))
    baseline_rows=[dict(method='TIME_FIRST',seed=0,component=k,lower_mw=bcomp[k][0],upper_mw=bcomp[k][1],
        delta_lower_mw=0,delta_upper_mw=0,upper_delta_vs_baseline_mw=0) for k in COMPONENTS]
    stats=[];curve_stats=[];component_stats=[]
    for method in c['methods']:
        group=[r for r in runs if r['method']==method]
        fields=['upper_mw','lower_mw','relative_bound_width_percent','training_upper_reduction_percent',
            'proven_hard_savings_lower_percent','proven_hard_savings_upper_percent','search_seconds_original']
        row=dict(method=method,n=len(group),expected_n=10)
        for field in fields:
            row.update({f'{field}_{k}':v for k,v in summary_stats([r[field] for r in group if r[field] is not None]).items()})
        stats.append(row)
        curve_stats.extend(dict(method=method,**v) for v in convergence_stats(curve_groups[method]))
        for component in COMPONENTS:
            g=[r for r in energy if r['method']==method and r['component']==component]
            row=dict(method=method,component=component,n=len(g))
            for field in ('lower_mw','upper_mw','delta_lower_mw','delta_upper_mw','upper_delta_vs_baseline_mw'):
                row.update({f'{field}_{k}':v for k,v in summary_stats([r[field] for r in g]).items() if k!='n'})
            component_stats.append(row)
    csv_rows(output/'runs.csv',runs);csv_rows(output/'statistics.csv',stats)
    csv_rows(output/'convergence_samples.csv',convergence);csv_rows(output/'convergence_statistics.csv',curve_stats)
    csv_rows(output/'power_components.csv',[*energy,*baseline_rows]);csv_rows(output/'component_statistics.csv',component_stats)
    csv_rows(output/'baseline.csv',[dict(method='TIME_FIRST',lower_mw=blo,upper_mw=bhi,status=baseline['search']['status'])])
    failed=[r for r in records if r['run_status']!='COMPLETE'];missing=sorted(expected-actual)
    summary=dict(status=status,completed=len(runs),expected=30,statistics=stats,
        missing_or_failed_samples=[dict(method=m,seed=s) for m,s in missing],failures=failed,
        baseline=dict(lower_mw=blo,upper_mw=bhi,status=baseline['search']['status']),
        best_observed=min(runs,key=lambda r:r['upper_mw']) if runs else None,
        scope='Hard-only long-term design-level power intervals; no added mixed-window evaluation',
        deployment_update_allowed=False,new_mixed_windows=0,activity_fraction_assumption=.5,
        standard_deviation='sample SD, ddof=1; N/A for n<2; not a confidence interval',
        stack_semantics='sum of five additive component upper bounds; final intersected objective separately marked; never midpoint/EXACT')
    save(output/'summary.json',summary)
    lines=['# 第四章4.5.2补充搜索统计','',f'状态：**{status}**；完整样本{len(runs)}/30。',
        '保持Hard EO15001/15000ms高优先级、SAR90001/90000ms低优先级；固定双Soft EO 15s、Offset7300/14800ms。',
        '三算法配对种子91831–91840，每次384唯一候选；另有原协议相同的最多48公共局部准备。已完成的每方法两次复用，新增每方法8次。',
        '保持原执行/重构/功率及50%计算活动假设、原离散化规则；无RM覆盖约束。Hard-only搜索沿用原评估输入，Soft不进入优化目标，本轮不重跑混合窗口。',
        '', '|方法|n/10|训练上界均值±样本SD/mW|中位数|最小值|最大值|原始搜索均耗时/s|',
        '|---|---:|---|---:|---:|---:|---:|']
    for s in stats:
        if not s['n']:lines.append(f'|{s["method"]}|0/10|N/A|N/A|N/A|N/A|N/A|');continue
        sd='N/A' if s['upper_mw_std'] is None else f'{s["upper_mw_std"]:.6f}'
        seconds='N/A' if s['search_seconds_original_mean'] is None else f'{s["search_seconds_original_mean"]:.3f}（n={s["search_seconds_original_n"]}）'
        lines.append(f'|{s["method"]}|{s["n"]}/10|{s["upper_mw_mean"]:.6f} ± {sd}|{s["upper_mw_median"]:.6f}|'
            f'{s["upper_mw_min"]:.6f}|{s["upper_mw_max"]:.6f}|{seconds}|')
    lines+=['', '|方法|平均长期下界/mW|平均长期上界/mW|相对TIME_FIRST的平均证明级节能区间/%|平均训练上界下降/%|EXACT / PARTIAL / 其他|',
        '|---|---:|---:|---|---:|---|']
    for s in stats:
        if not s['n']:
            lines.append(f'|{s["method"]}|N/A|N/A|N/A|N/A|0 / 0 / 0|');continue
        g=[r for r in runs if r['method']==s['method']]
        exact_n=sum(r['energy_status']=='EXACT' for r in g)
        partial_n=sum(r['energy_status']=='PARTIAL' for r in g)
        lines.append(f'|{s["method"]}|{s["lower_mw_mean"]:.6f}|{s["upper_mw_mean"]:.6f}|'
            f'[{s["proven_hard_savings_lower_percent_mean"]:.4f}, {s["proven_hard_savings_upper_percent_mean"]:.4f}]|'
            f'{s["training_upper_reduction_percent_mean"]:.4f}|{exact_n} / {partial_n} / {len(g)-exact_n-partial_n}|')
    labels=dict(CPU='CPU计算',NPU_PL='NPU配套PL及活动',RM_RESIDENT='RM驻留',RM_DYNAMIC='RM执行动态增量',FPGA_REC='FPGA重配置')
    lines+=['', '五项功率贡献的逐方法平均区间（设计级估算，单位mW）：',
        '', '|方法|分项|平均下界|平均上界|分项上界相对TIME_FIRST变化|', '|---|---|---:|---:|---:|']
    for s in component_stats:
        if s['n']:
            lines.append(f'|{s["method"]}|{labels[s["component"]]}|{s["lower_mw_mean"]:.6f}|'
                f'{s["upper_mw_mean"]:.6f}|{s["upper_delta_vs_baseline_mw_mean"]:+.6f}|')
    lines+=['', '统计口径：',
        '- 优化目标为长期Hard功率安全上界；较低上界不自动等同较低真实功率。EXACT仅引用既有规范循环验证结果；PARTIAL不能填充为EXACT。',
        '- 功率区间、相对TIME_FIRST的证明级节能区间和单纯上界下降比例分别输出。未进行新Soft能耗或板端测量。',
        '- 收敛按唯一候选1..384对齐，阴影为独立搜索样本标准差(ddof=1)，不是置信区间。种子配对不等于不同任务集泛化试验。',
        '- 堆叠图使用五项可加分量上界，黑点为最终交集上界；原分项上下界均保留，若二者不相等不做截断或凑数。分项变化是上界变化，不能称真实能耗变化。',
        '- NPU项仅为配套PL及活动估算，不是NPU硬核实测功耗；50%活动比例仍是已冻结的设计假设。',
        '- 复用样本保留原搜索耗时，不把缓存读取耗时记成零后参与比较。共同局部准备、新RTA调用、cache hits单独保留。',
        '- 如果新增样本发生中断/IO重放，最终目标统计仍保留，成功控制遍历耗时另列；无法恢复的完整冷运行总耗时标N/A，并报告时间统计的有效n，不能拿缓存重放耗时参与公平比较。',
        '- 本轮不生成RTA可行率图，不修改主线②部署映射。新更优样本仅用于本轮论文统计。']
    if actual!=expected:lines+=['', '**样本尚未补齐；以上仅为已完成样本预览，不能作为每方法10次的正式结论。**']
    else:
        best=min((s for s in stats if s['n']),key=lambda s:s['upper_mw_mean'])
        lines+=['',f'本场景最低平均训练上界的方法为{best["method"]}，{best["upper_mw_mean"]:.6f}mW；'
            '该排序属于本任务集10个配对搜索种子的描述统计，不是全局最优或真实功率严格排序的证明。']
    (output/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    if plots:
        from .plotting import plot
        plot(output,c)
    print(f'ANALYSIS | {status} | {len(runs)}/30 | {output}',flush=True)
    return summary
