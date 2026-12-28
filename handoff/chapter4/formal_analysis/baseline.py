"""USER-RUN only: three TIME_FIRST traces for the final selected EO scene.

Does not rerun search or extend EXACT; uses the saved initial candidate/RTA.
"""
import argparse
from pathlib import Path
from time import perf_counter

from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import read,save,write_config
from experiments.real_heterogeneous.eo_priority.cases import derive_config
from experiments.real_heterogeneous.eo_priority.runner import code_digest,trace_metrics,interface_for
from experiments.real_heterogeneous.pilot_validation import mixed_trace
from .analysis import choose,cached_record,sha,portable_interface


def run(input_dir,output,*,execute=False,resume=False):
    input_dir=Path(input_dir).resolve();output=Path(output).resolve()
    if input_dir==output or input_dir in output.parents:raise ValueError('Use an independent baseline output')
    config=read(input_dir/'config.json');selected=choose(read(input_dir/'summary.json'))
    if selected is None:raise ValueError('No EO-first winner')
    source=input_dir/selected['run'];case=input_dir/'EO_FIRST_d15000.json'
    context=dict(selected_run=selected['run'],baseline=selected['initial_baseline'],
        formal_config=config,source_cache_sha256=sha(source/'candidate_cache.pkl'),
        case_sha256=sha(case),runtime_code_sha256=read(source/'manifest.json')['code_sha256'])
    actual=code_digest();compatible=context['runtime_code_sha256']==actual
    print(f'TIME_FIRST CHECK | Selected {selected["run"]} | 3 windows | '
          f'{config["runtime_ticks"]} ticks/window | Runtime code matches formal: {compatible}',flush=True)
    if not execute:
        print('DRY RUN; no simulations or output files',flush=True)
        return context
    if not compatible:
        changes=sorted(k for k in context['runtime_code_sha256'].keys()|actual.keys()
                       if context['runtime_code_sha256'].get(k)!=actual.get(k))
        raise ValueError(f'Use the clean frozen formal worktree; runtime code differs: {changes}')
    if output.exists():
        if not resume:raise FileExistsError(output)
        if read(output/'manifest.json')!=context:raise ValueError('Baseline resume context mismatch')
    output.mkdir(parents=True,exist_ok=resume);save(output/'manifest.json',context)
    record,_=cached_record(source,selected['initial_baseline']['candidate'])
    if not record.rta_schedulable or record.bounds is None:raise ValueError('Initial baseline has no RTA/energy proof')
    results=[]
    for i,period in enumerate(config['soft_periods_ms'],1):
        folder=output/f'soft_{period}'
        if resume and (folder/'mixed_runtime.json').is_file():
            old=read(folder/'mixed_runtime.json')
            if old['ticks']>=old['requested_ticks']:
                results.append(dict(soft_period_ms=period,status='COMPLETE',ticks=old['ticks']))
                print(f'[BASELINE {i}/3] SKIP | completed window',flush=True);continue
        folder.mkdir(parents=True,exist_ok=True)
        variant_path=folder/'input.json'
        write_config(variant_path,derive_config(case,eo_first=True,eo_deadline_ms=15000,soft_period_ms=period))
        model=Chapter4Input(variant_path)
        print(f'[BASELINE {i}/3] START | Soft T={period} ms',flush=True)
        started=perf_counter()
        mixed,choice=mixed_trace(record,model,folder,config['runtime_ticks'],wall_seconds=config['runtime_wall_seconds'],
            progress_callback=lambda e:print(f'[BASELINE {i}/3] Tick {e["ticks"]}/{e["target"]} | '
                f'Hard {e["hard_completed"]} Soft {e["soft_completed"]}',flush=True))
        mixed=trace_metrics(folder,model)
        save(folder/'runtime_interface.json',portable_interface(interface_for(record,model,choice,
            {'status':'BOUND_ONLY','average_power_mw':None},
            selection={'purpose':'TIME_FIRST_PAIRED_FINITE_TRACE','source_run':selected['run'],
                       'search_performed':False,'finite_trace_is_not_long_term_exact':True})))
        result=dict(soft_period_ms=period,status='COMPLETE' if mixed['horizon_complete'] else 'INCOMPLETE_WALL_BUDGET',
                    ticks=mixed['ticks'],seconds=perf_counter()-started)
        results.append(result);save(output/'summary.json',results)
        print(f'[BASELINE {i}/3] {result["status"]} | {result["seconds"]:.3f}s',flush=True)
    save(output/'summary.json',results)
    return results


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--execute',action='store_true');p.add_argument('--resume',action='store_true')
    a=p.parse_args();run(a.input,a.output,execute=a.execute,resume=a.resume)


if __name__=='__main__':main()
