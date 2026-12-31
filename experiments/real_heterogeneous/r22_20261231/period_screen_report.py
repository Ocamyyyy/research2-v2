"""Describe the fixed scene screen and its actual 384-candidate search result."""
import argparse
import csv
import pickle
from pathlib import Path
from .single_search_report import generate
from experiments.real_heterogeneous.pilot_scenarios import read,save
from experiments.real_heterogeneous.eo_priority.runner import csv_rows


def report(root):
    selection=read(root/'selected_scene.json');chosen=selection['selected']['case'];folder=root/chosen
    result=generate(folder,'QHA_s92511_b384')
    rows=[]
    for s in read(root/'summary.json'):
        with (root/s['case']/'screen_candidates.csv').open(encoding='utf-8-sig') as f:data=list(csv.DictReader(f))
        rows.append(dict(case=s['case'],sar_period=s['sar_period'],sar_deadline=s['sar_deadline'],
            evaluated=s['evaluated'],rta_pass=s['rta_pass'],
            m2_rta_pass=sum(r['rta_pass']=='True' and r['has_m2']=='True' for r in data),
            pool_winner_rm=s['pool_winner']['nominal']['nominal_functions'],
            pool_upper_mw=s['pool_winner']['upper_mw'],gain_lower_percent=s['gain_lower_percent'],
            minimum_margin_percent=100*s['minimum_hard_margin_ratio']))
    csv_rows(root/'scene_comparison.csv',rows)
    d=read(folder/'search/QHA_s92511_b384/result.json')
    cache=pickle.loads((folder/'search/QHA_s92511_b384/evaluations/experiment_cache.pkl').read_bytes())['records']
    m2_candidates=[r for r in cache.values() if r.experiment_qualification['qualified'] and 'M2' in r.experiment_qualification['nominal_functions']]
    no_m2=not d['training_winner']['has_m2']
    outcome=dict(selected_scene=chosen,search_status=d['status'],winner_has_no_m2=no_m2,
        m2_nominal_candidates_reaching_rta=len(m2_candidates),m2_rta_proven=sum(r.rta_schedulable for r in m2_candidates),
        desired_functions_executed=result['requested_fft_nms_imagemake_all_present'],
        hard_margin_at_least_5_percent=result['margin_at_least_5_percent'],
        full_mixed_protocol_passed=result['full_experiment_protocol_passed'],
        gain=result['references']['COMMON_QUALIFIED_TIME_FIRST_REFERENCE']['savings'],
        preferred_gain_2_percent_met=result['references']['COMMON_QUALIFIED_TIME_FIRST_REFERENCE']['savings']['minimum_percent']>=2,
        EXACT=None,formal_30_started=False,deployment_contract_frozen=False)
    save(root/'outcome.json',outcome)
    lines=['# r22 周期/截止期联合筛选与384候选结果','',
        'M2合法资源资格、执行预算、能耗参数及目标未改动。完成10个场景、每场景168个去重参考映射评价；另完成所选场景一次384唯一候选QHA搜索，不启动30次正式对照。',
        '参考池由27个公开参考与上一轮142个名义合格候选合并去重组成，保留全部未通过结果；不是完整映射空间枚举。每场景优胜映射仅按原能耗上界选取；RM组合及余量仅用于选择场景。','',
        '| SAR周期/ms | 截止期/ms | RTA通过 | 含M2且RTA通过 | 池优胜RM | 相对公共参考节能下界 | 最小Hard余量 |',
        '|---|---:|---:|---:|---|---:|---:|']
    lines += [f"| {r['sar_period']} | {r['sar_deadline']} | {r['rta_pass']} | {r['m2_rta_pass']} | {','.join(r['pool_winner_rm'])} | {r['gain_lower_percent']:.3f}% | {r['minimum_margin_percent']:.2f}% |" for r in rows]
    lines += ['',f'选择场景：**{chosen}**。Hard EO周期/截止期60001/60000ms、Offset0且高优先级；SAR周期75001ms、截止期75000ms、Offset0；Soft周期15000/60000ms、Offset7300/14800ms，窗口300001ms。',
        '参数来源仍为冻结r22 A；50.430秒是S3 M2预留预算，不是25.215秒的板测最大API时间。没有重复加裕量，也没有把预算倍率用于扩大能耗活动时长。',
        f"实际384候选状态：{d['status']}；功率界[{result['lower_mw']:.6f},{result['upper_mw']:.6f}]mW。与参考池winner不同，使用实际搜索最低上界记录，没有用参考映射替换。",
        f"M2均不在FPGA：{no_m2}；FFT/NMS/ImageMake两模式实际覆盖：{outcome['desired_functions_executed']}；完整混合协议通过：{outcome['full_mixed_protocol_passed']}。",
        f"完整搜索中有{len(m2_candidates)}个含M2且满足名义资格的候选实际进入RTA，其中{outcome['m2_rta_proven']}个获得可调度证明。M2不是被白名单或能耗目标禁用；结果只覆盖本次被评价候选，不证明所有合法M2映射均不可能。",
        f"相对同场景公共合格参考节能区间[{outcome['gain']['minimum_percent']:.3f}%,{outcome['gain']['maximum_percent']:.3f}%]；2%优先目标达到：{outcome['preferred_gain_2_percent_met']}。原始无Hard FPGA的TIME_FIRST单列，不混用基线名称。",
        '不同SAR周期的功率值对应不同计算需求频率，不能用本次功率与180秒旧场景直接比较来证明节能或算法优劣。','',
        '| 模式 | FFT/NMS/ImageMake实例 | RP0功能切换 | DPR开始 | Soft配置复用 |','|---|---|---:|---:|---:|']
    for mode,m in result['runtime'].items():
        q=m['qualification'];n=q.get('actual_compute_counts',{})
        lines.append(f"| {mode} | {n.get('FFT',0)}/{n.get('NMS',0)}/{n.get('ImageMake',0)} | {q.get('compute_function_switches',{}).get('10',0)} | {q.get('actual_dpr_starts')} | {m['soft_reuse_batches']} |")
    lines += ['', '| 模式/流 | 完成/请求 | 丢弃 | 平均/最大响应ms | NPU最大已提交等待ms |','|---|---|---:|---|---:|']
    for mode,m in result['runtime'].items():
        for s in m['qualification'].get('soft_streams',[]):
            lines.append(f"| {mode}/{s['task']} | {s['completed']}/{s['requested']} | {s['dropped']} | {s['response_mean']}/{s['response_max']} | {s['npu_wait_max']} |")
    lines += ['', 'RTA响应时间与逐路径初始余量、逐节点映射、完整Trace和NPU等待保存在所选场景的search/QHA_s92511_b384/analysis及runtime。EXACT仍为N/A，有限窗口不当作长期能耗真值或板端安全认证。',
        '本轮筛选曾出现一次Windows缓存原子替换PermissionError；保留日志并通过已有缓存续算，已完成场景SKIP，没有修改模型或删除失败证据。',
        '30次正式对照未启动，部署合同未冻结，旧场景及历史结果保留。']
    before=read(folder/'screen_baseline_components.json');after=read(folder/'search/QHA_s92511_b384/power_components.json')
    lines += ['',f"收益归因：公共初始化CPU计算项{before['cpu_dynamic_mw']:.6f}mW，搜索winner为{after['cpu_dynamic_mw']:.6f}mW；其余分项可由screen_baseline_components.json与搜索power_components.json逐项核对，不将固定映射收益直接称为M2或新增FPGA加速收益。",
        '这是一份预算内QHA结果，不据此宣称QHA优于Random或LLH-only；方法优劣需之后统一条件的对照实验。']
    (root/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    print('PERIOD REPORT',root/'report.md',flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,default=Path('experiments/real_heterogeneous/output/r22_joint_period_screen_001'))
    a=p.parse_args();report(a.output)
