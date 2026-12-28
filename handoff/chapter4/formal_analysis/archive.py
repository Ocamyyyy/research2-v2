"""Copy only compact formal evidence into the runtime handoff, excluding caches."""
import argparse
from pathlib import Path
import shutil

from .analysis import read,save,sha,portable_interface


def functional_reference(raw,output):
    """Existing full-RM trace only; never replace the training-objective winner."""
    raw=Path(raw);output=Path(output);available=[]
    for run in read(raw/'summary.json'):
        if run['priority']!='EO_FIRST' or not run.get('winner',{}).get('rta_feasible'):continue
        for period in read(raw/'config.json')['soft_periods_ms']:
            folder=raw/run['run']/f'soft_{period}'
            if not (folder/'mixed_runtime.json').is_file():continue
            m=read(folder/'mixed_runtime.json')
            valid=(m['ticks']>=m['requested_ticks'] and not m['hard_misses'] and bool(m['soft_completions'])
                   and all(m['rm_compute_instances_started'].get(r,0)>0 for r in ('FFT','NMS','M2','ImageMake'))
                   and all(m['rm_switches_between_compute_instances'].get(str(r),0)>0 for r in (10,11)))
            if valid:available.append((period,run,folder,m))
    if not available:return None
    # Prefer the least offered Soft load among observed complete functional cases.
    period,run,folder,m=min(available,key=lambda x:(-x[0],x[1]['run']))
    target=output/'function_validation';target.mkdir()
    save(target/'runtime_interface.json',portable_interface(read(folder/'runtime_interface.json')))
    for name in ('runtime_trace.json','mixed_runtime.json'):shutil.copy2(folder/name,target/name)
    context=dict(purpose='INDEPENDENT_HARDWARE_FUNCTION_VALIDATION_NOT_ENERGY_WINNER',
        source_run=run['run'],soft_period_ms=period,hard_energy_bounds=run['winner']['energy'],
        actual_rm_compute_starts=m['rm_compute_instances_started'],actual_rp_switches=m['rm_switches_between_compute_instances'],
        soft_completed=len(m['soft_completions']),soft_release_attempts=len(m['soft_release_attempts']),
        hard_misses=len(m['hard_misses']),soft_reuse_batches=m['soft_reuse_batches'],
        changed_main_winner=False,coverage_constrained_optimum_claim=False,board_deployment_approved=False)
    save(target/'context.json',context)
    (target/'README.md').write_text(f'''# 独立四RM功能验证候选

来自已完成正式对照的 `{run['run']}`，Soft周期{period}ms、Offset7300ms；Hard参数不变。
该方案不是主能耗winner，也不是覆盖约束最优解。按已有实际完整Trace的功能证据选作硬件验证，不修改优化排名。

实际RM启动：{m['rm_compute_instances_started']}；RP跨功能切换：{m['rm_switches_between_compute_instances']}。
Soft完成{len(m['soft_completions'])}/{len(m['soft_release_attempts'])}，Hard miss={len(m['hard_misses'])}，
Soft复用批次{m['soft_reuse_batches']}。四RM均有计算，不依靠初始加载名义覆盖。

使用本目录runtime_interface.json部署功能验证；不要与上级能耗主方案的映射、RTA、路径余量或Soft实现混用。
两套接口均保持统一调度核心/schema；模型功能Trace不替代DPR转换/Buffer/DDR等板端正确性验证。
''',encoding='utf-8')
    return context


def archive(analysis,raw,output):
    analysis=Path(analysis).resolve();raw=Path(raw).resolve();output=Path(output).resolve()
    if output.exists():raise FileExistsError(output)
    if output==raw or raw in output.parents:raise ValueError('Do not write into raw results')
    summary=read(analysis/'summary.json');run=summary['selected_run'];output.mkdir(parents=True)
    (output/'.gitattributes').write_bytes(b'* -text whitespace=blank-at-eol,blank-at-eof,space-before-tab,cr-at-eol\n')
    for name in ('runtime_interface.json','final_mapping.csv','mapping_changes.csv','handoff_changes.json'):
        shutil.copy2(analysis/'delivery'/name,output/name)
    for name in ('summary.json','manifest.json','report.md'):
        shutil.copy2(analysis/name,output/name)
    data=output/'tables';data.mkdir()
    for source in analysis.glob('*.csv'):
        if source.name!='candidate_records.csv':shutil.copy2(source,data/source.name)
    shutil.copytree(analysis/'figures',output/'figures')
    for period in (60000,30000,9000):
        target=output/'traces'/run/f'soft_{period}';target.mkdir(parents=True)
        for name in ('runtime_trace.json','mixed_runtime.json'):
            shutil.copy2(raw/run/f'soft_{period}'/name,target/name)
    functional=functional_reference(raw,output)
    # Shape expected by figures.generate, without duplicating the interface.
    (output/'delivery').mkdir()
    shutil.copy2(analysis/'delivery/final_mapping.csv',output/'delivery/final_mapping.csv')
    shutil.copy2(raw/'config.json',output/'formal_config.json')
    (output/'README.md').write_text(f'''# 正式EO15模型结果交接

推荐：`{run}`，只按训练安全上界选择，不因验证能耗或四RM覆盖更换候选。
主入口：`runtime_interface.json`；源数据：`tables/`；中文论文图：`figures/`（600dpi JPG、矢量PDF、CSV）。
`traces/` 是推荐映射已有的3个实际360.001s模型窗口，不是超周期稳态轨迹。

12/12搜索、4608个逐搜索唯一候选评价。18个EO优先窗口完成；另18个SAR优先窗口因为未找到RTA证明映射而未运行。
6个长期评价PARTIAL，0 EXACT；没有将有限窗口均值填为长期真值。完整原始候选/缓存仍留在本机，不进入此精简交接。

Hard EO：T/D=15007/15000ms，高优先级；Hard SAR：120011/120000ms；Soft：60000ms、Offset7300ms。
响应界EO14148、SAR114353ms；初始路径余量见JSON，两个计算CPU、RP10/11、NPU20、Rec99语义不变。
长期功率界[819.906151,826.168726]mW；相对TIME_FIRST的上界评分下降4.3548%，不是板级实测节能率。

**主线②更新**：加载此新接口，更新Hard节点映射/参数、RTA/路径初始余量、Soft实现和接口哈希。
与旧候选变化6个节点，详见mapping_changes.csv；不修改统一在线准入/重规划核心。
Soft CPU仍在线分配；NPU非抢占无Rec；Hard FPGA每Job必重构、Soft才允许复用。
新方案不使用M2/ImageMake FPGA，Soft无FPGA批次，不能宣称展示其批处理/复用收益。
独立的四RM功能验证方案位于 `function_validation/`，与主winner严格分开，不改变优化排名。
DEVICE_IO_LOCK/Buffer/DDR/数值与模型切换条件仍按合同核对，不是整机硬实时认证。

TIME_FIRST混合Trace对照：{summary['baseline_trace_status']}。只剩推荐场景3个窗口由用户手动补充，无需重搜。
命令见 `handoff/chapter4/formal_analysis/README.md`，未完成事项不能描述为已验证。

可从已导出CSV/Trace重画，无需原始pickle或重新仿真：

```bash
python -m handoff.chapter4.formal_analysis.figures \\
  --archive handoff/chapter4/final_eo15 \\
  --output experiments/real_heterogeneous/output/eo15_redraw
```

正式数据与当前接口的源SHA见manifest/archive_manifest。原接口和历史实验未覆盖。
''',encoding='utf-8')
    save(output/'archive_manifest.json',{
        'schema':'chapter4-final-eo15-evidence-v1','selected_run':run,
        'files_sha256':{p.relative_to(output).as_posix():sha(p) for p in output.rglob('*') if p.is_file()},
        'raw_results_unchanged':True,'cache_and_pickle_excluded':True,
        'all_raw_results_location':'experiments/real_heterogeneous/output/eo15_unconstrained_formal_v1',
        'baseline_trace_status':summary['baseline_trace_status'],'EXACT_available':False,
        'independent_function_validation':functional})
    print(f'Archived compact evidence to {output}',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--analysis',type=Path,required=True);p.add_argument('--raw',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args();archive(a.analysis,a.raw,a.output)


if __name__=='__main__':main()
