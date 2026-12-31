"""Final human-readable evidence report and fresh candidate audit; no search."""
from dataclasses import asdict
from pathlib import Path
import csv
from collections import defaultdict
from statistics import mean
from .formal_campaign import record_for
from .formal_analysis import component_values,compute_rm_counts
from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import read,save,evaluate,describe
from experiments.real_heterogeneous.eo_priority.runner import csv_rows


def final_report(root):
    root=Path(root);summary=read(root/'statistics/summary.json')
    target=summary['recommendation'];selected=read(root/'search'/f"{target['method']}_s{target['seed']}_b384/result.json")
    model=Chapter4Input(root/'input.json');original=record_for(root,selected)
    fresh=evaluate(model,original.mapping,'FINAL_INDEPENDENT_RECOMPUTATION')
    old,new=describe(original,model),describe(fresh,model)
    for field in ('status','rta_feasible','mapping','energy','tasks'):
        if old[field]!=new[field]:raise ValueError('Fresh candidate audit disagrees: '+field)
    save(root/'recommendation/fresh_rta_energy_audit.json',dict(
        mapping_rta_paths_energy_equal=True,result=new,cache_used=False,EXACT=None))
    base=read(root/'baseline/result.json');stats=summary['methods']
    text=['# r22正式实验最终结果与使用边界','',
        '固定场景：Hard EO 60001/60000/0 ms（高优先级），Hard SAR 75001/75000/0 ms（低优先级）；Soft EO1 15000/7300 ms、Soft EO2 60000/14800 ms；窗口[0,300001) ms。参数A、50%活动假设及功率口径保持不变。',
        f"完成{summary['full_budget_searches']}/30次384唯一候选搜索，共{summary['total_unique_evaluations']}次按运行计数的唯一评价。固定配对种子93601～93610。四算子fixed-uniform的实际Q-bit旋转次数为0，不称为自适应学习算法。",
        f"实际不同最终映射{summary['runtime_unique_mappings']}个，两模式共44个原始验证窗口；相同输入和映射的完整确定性证据复用至30个搜索身份（60个身份×模式结果）。推荐映射另作两窗口只读观测重放以补齐预测表和余量记录，不计作新搜索。",
        '所有训练统计保留全部30次结果，不按运行时资格过滤；不合格winner保留并明确报告，不以次优候选替换。','',
        '## 参考基线与目标统计','',
        f"主参考是独立有限池{base['pool_size']}个候选中的同资格TIME_FIRST，以映射相关Hard执行与重构总占用时间为准、规范化映射为tie-break；RTA和两模式Trace资格均通过。未用能耗挑选基线，不宣称全局时间最优。主参考上界{base['qualified_time_first']['upper_mw']:.6f} mW。",
        f"原始TIME_FIRST上界{base['raw_time_first']['upper_mw']:.6f} mW，无Hard FPGA节点而不满足本轮资格，仅作单列补充。旧公共初始化同样保留，不能将其已有收益归因于搜索。",'',
        '| 方法 | 平均上界/mW | 样本标准差 | 中位数 | 最小值 | 最大值 | 平均相对主参考节能/% | 两模式资格通过 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|']
    for s in stats:
        text.append(f"| {s['method']} | {s['upper_mw_mean']:.6f} | {s['upper_mw_std']:.6f} | {s['upper_mw_median']:.6f} | {s['upper_mw_minimum']:.6f} | {s['upper_mw_maximum']:.6f} | {s['qualified_savings_lower_percent_mean']:.4f} | {s['runtime_qualified']}/10 |")
    text+=['','训练结果中LLH-only优于当前QHA，不能宣称QHA优于全部对照。精确配对符号检验及Holm校正在statistics/paired_comparisons.csv；10个搜索种子不等于10个独立应用任务集。',
        '功率界针对Hard固定映射和设计级活动参数；Soft混合窗口指标独立报告。有限窗口、BOUND_ONLY（即使上下界重合）均不冒充规范状态循环确认的EXACT；本轮EXACT为N/A。','',
        '## 锁定推荐映射','',
        f"推荐身份：{target['method']} / {target['seed']}，按全部正式训练结果最低上界及预注册tie规则在验证前锁定。功率界[{new['energy']['lower_mw']:.6f}, {new['energy']['upper_mw']:.6f}] mW。",
        f"相对同资格参考的节能区间为[{100*(1-new['energy']['upper_mw']/base['qualified_time_first']['lower_mw']):.4f}%, {100*(1-new['energy']['lower_mw']/base['qualified_time_first']['upper_mw']):.4f}%]；相对原始TIME_FIRST为{100*(1-new['energy']['upper_mw']/base['raw_time_first']['lower_mw']):.4f}%，两种基线不能混用。",
        'Hard SAR的S7_1、S7_3使用RP0 FFT，M2节点均为CPU；Hard EO的InputUpload/NPU为静态NPU，NMS为CPU。两个Soft流的实际映射与全部Hard节点详见recommendation/hard_mapping.csv及soft_mapping.csv，NMS由Soft流贡献。','',
        '| Hard任务 | 响应界/ms | 截止期/ms | 余量/ms | 截止期余量/% |','|---|---:|---:|---:|---:|']
    for t in new['tasks']:
        text.append(f"| {model.task_names[t['task']]} | {t['response_ticks']} | {t['deadline_ticks']} | {t['deadline_ticks']-t['response_ticks']} | {100*(1-t['response_ticks']/t['deadline_ticks']):.4f} |")
    text+=['','逐路径初始余量来自本映射RTA，已独立重算核对，不把Job截止期余量无条件分配给每条路径。','',
        '## 推荐映射完整混合仿真','',
        '| 模式 | FFT实例 | NMS实例 | ImageMake实例 | M2实例 | DPR开始 | RP0功能切换 | 配置复用 | Hard完成 | Hard违例 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    perf=[];rmrows=[];hard_observed=[];utilization=[]
    for mode in ('BUDGET','MEASURED_REFERENCE'):
        witness=root/'validation'/selected['runtime_witness_group']/mode
        q=read(witness/'qualification.json');mixed=read(witness/'mixed_runtime.json')
        trace=read(witness/'runtime_trace.json');counts,batches=compute_rm_counts(trace)
        busy=defaultdict(int)
        for interval in trace:
            if interval['label'] is not None:busy[interval['resource']]+=interval['end']-interval['start']
        for resource in [0,1,10,11,20,99]:utilization.append(dict(mode=mode,resource=resource,busy_ms=busy[resource],utilization_percent=100*busy[resource]/mixed['ticks']))
        for task in model.hard_tasks:
            responses=[j['completion_time']-j['release_time'] for j in mixed['hard_completions'] if j['task_id']==task.task_id]
            hard_observed.append(dict(mode=mode,task=model.task_names[task.task_id],completed=len(responses),response_mean=mean(responses) if responses else None,response_max=max(responses,default=None),deadline=task.deadline))
        text.append(f"| {mode} | {counts.get('FFT',0)} | {counts.get('NMS',0)} | {counts.get('ImageMake',0)} | {counts.get('M2',0)} | {q['actual_dpr_starts']} | {q['compute_function_switches'].get('10',0)} | {mixed['soft_reuse_batches']} | {len(mixed['hard_completions'])} | {len(mixed['hard_misses'])} |")
        rmrows.append(dict(mode=mode,node_instance_counts=counts,execution_group_counts=batches,dpr=q['actual_dpr_starts'],rp_switches=q['compute_function_switches'],reuse=mixed['soft_reuse_batches']))
        for s in q['soft_streams']:perf.append(dict(mode=mode,**s,completion_percent=100*s['completed']/s['requested'],incomplete=s['requested']-s['completed']-s['dropped']))
    text+=['','RM按批次成员拆分为独立节点实例计数；原始qualification的actual_compute_counts为执行组计数，不可将多Job批次算作一个计算节点。DPR开始次数与不同RM功能切换次数分别统计。','',
        '| 模式 | Soft流 | 完成/请求 | 完成率/% | 平均响应/ms | 最大响应/ms | 最大NPU就绪等待/ms | 未完成 | 丢弃 |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for s in perf:
        text.append(f"| {s['mode']} | {s['task']} | {s['completed']}/{s['requested']} | {s['completion_percent']:.1f} | {s['response_mean']:.3f} | {s['response_max']} | {s['npu_wait_max']} | {s['incomplete']} | {s['dropped']} |")
    csv_rows(root/'recommendation/soft_performance_summary.csv',perf);save(root/'recommendation/rm_dpr_reuse_summary.json',rmrows)
    csv_rows(root/'recommendation/hard_observed_responses.csv',hard_observed);csv_rows(root/'recommendation/resource_utilization.csv',utilization)
    text+=['','| 模式 | Hard任务 | 完成数 | 平均实际响应/ms | 最大实际响应/ms | 截止期/ms |','|---|---|---:|---:|---:|---:|']
    for h in hard_observed:text.append(f"| {h['mode']} | {h['task']} | {h['completed']} | {h['response_mean']} | {h['response_max']} | {h['deadline']} |")
    runtime_failures=[];config=read(root/'campaign_config.json')
    for path in sorted((root/'search').glob('*/result.json')):
        result=read(path)
        for mode,q in result.get('trace_qualifications',{}).items():
            if q['qualified']:continue
            reasons=[]
            if not q.get('window_complete'):reasons.append('WINDOW_INCOMPLETE_OR_ERROR')
            if q.get('npu_pending_wait_max',0)>config['max_soft_npu_ready_wait_ticks']:reasons.append('PENDING_NPU_READY_WAIT_EXCEEDS_FROZEN_LIMIT')
            for s in q.get('soft_streams',[]):
                if s['completed']<config['minimum_soft_completions_per_stream']:reasons.append(s['task']+':MIN_COMPLETIONS_NOT_MET')
                if (s.get('npu_wait_max') or 0)>config['max_soft_npu_ready_wait_ticks']:reasons.append(s['task']+':COMPLETED_NPU_READY_WAIT_EXCEEDS_LIMIT')
            runtime_failures.append(dict(method=result['method'],seed=result['seed'],mode=mode,status=q['status'],
                reasons=reasons,npu_pending_wait_max=q.get('npu_pending_wait_max'),failure=q.get('failure'),source=str(path)))
    csv_rows(root/'statistics/runtime_unqualified.csv',runtime_failures)
    text+=['',f"运行时资格不通过的身份×模式共{len(runtime_failures)}项，详见statistics/runtime_unqualified.csv。超预算分段续算不是最终超时，未完成窗口或ERROR与实际Soft等待超限分别记录。"]
    for f in runtime_failures:text.append(f"- {f['method']} / {f['seed']} / {f['mode']}：{', '.join(f['reasons']) or f['status']}；窗口末NPU就绪等待{f['npu_pending_wait_max']} ms。")
    text+=['','实际反馈模式Soft EO1为17/20、Soft EO2为5/5，3个Job在窗口末尾仍在途，不能改记为完成或丢弃。NPU等待较短不表示上游FPGA批处理等待较短；最大端到端响应达到42.095 s。有限窗口无法证明Soft长期稳定性，不宣称已排除长期积压。',
        '因此可将该映射作为训练目标优胜的模型级候选，但不直接认定为Soft服务质量或板端部署验收通过。若后续提出更严格服务门槛，应另行预注册，不能在本轮事后更换winner。','',
        '## 证据、图表与部署边界','',
        'figures/提供600 dpi JPG、矢量PDF及CSV：搜索收敛、相对两基线节能分布、长期节能与五分项贡献、映射资源分配、功能覆盖与配置复用、代表性联合调度。分项可加保守贡献不冒称精确循环分解。',
        '完整300001 ms仿真位于recommendation/simulation_reference/的两个模式子目录：逐Job与含未开始节点的nodes.csv、JSONL Trace、资源区间、预测表、路径余量、ledger、Soft FPGA/NPU等待、AoI和吞吐统计。代表性图展示前75.001 s，完整时间线没有截短。',
        '所有最终winner的模式资格及失败/未完成记录见statistics/runs.csv、coverage_and_reuse.csv及原始validation目录。训练阶段状态审计见candidate_status_audit.json。缓存/实际RTA调用与唯一候选分母分别统计。',
        'MODEL_EXPERIMENT_READY=true；DEPLOYMENT_APPROVED=false。当前论文抽象CPU/RP/NPU/Rec模型不复刻W3、DMA/DDR与设备全局保护。板端并发条件、物理核亲和、Buffer所有权、运行模式适用性，以及超过两次SAR释放的缓存归档条件均待独立复核。',
        '未覆盖旧部署合同，未启动板端实验，未将该模型候选发布为认证部署合同。主线②候选接口为recommendation/runtime_interface_candidate.json，Schema及来源哈希随目录提供。原旁路静态功耗已保留，不把空闲RP当作零功耗。']
    reference_components=component_values(read(root/'baseline/qualified_power_components.json'))
    candidate_components=component_values(read(root/'recommendation/power_components.json'))
    text+=['','## 分项贡献与前级等待补充','',
        '| 分项 | 同资格TIME_FIRST/mW | 推荐候选/mW | 参考减候选/mW |','|---|---:|---:|---:|']
    for name,a,b in zip(['CPU计算','NPU配套PL','RM驻留','RM执行动态增量','FPGA重配置'],reference_components,candidate_components):
        text.append(f'| {name} | {a:.6f} | {b:.6f} | {a-b:.6f} |')
    fp=root/'recommendation/simulation_reference/MEASURED_REFERENCE/soft_fpga_wait.csv'
    if fp.exists():
        with fp.open(encoding='utf-8-sig') as stream:waits=list(csv.DictReader(stream))
        maximum=max((float(r['ready_wait']) for r in waits if r['ready_wait']),default=0)
        pending=[r for r in waits if r['pending_wait_at_window_end']]
        text+=['',f'实际反馈模式已提交Soft FPGA节点最大就绪等待为{maximum:.0f} ms；窗口末仍有{len(pending)}个FPGA节点未提交。原因分类是决策后观测，反馈证书/安全暂停与RP忙分开记录，不冒称已取得板端物理锁因果证据。']
        for r in pending:text.append(f"- task={r['task_id']}、job={r['job_id']}、node={r['node_id']}：窗口末等待{r['pending_wait_at_window_end']} ms。")
    (root/'最终结果报告.md').write_text('\n'.join(text)+'\n',encoding='utf-8')
