"""Finalize actual campaign evidence without changing any selected mapping."""
import argparse
from pathlib import Path
import json
import os
import platform
import shutil
import subprocess
import sys

from .formal_analysis import analyze
from .formal_observer import replay
from .parameters import ROOT,sha
from experiments.real_heterogeneous.pilot_scenarios import read,save


def finish(root):
    root=Path(root).resolve();results=[read(p) for p in (root/'search').glob('*/result.json')]
    if len(results)!=30:raise ValueError('Do not finalize an incomplete search matrix')
    if any(not r.get('trace_qualifications') for r in results if r.get('training_winner')):raise ValueError('Runtime qualification still pending')
    if any(q['status']=='PARTIAL_WINDOW' for r in results for q in r.get('trace_qualifications',{}).values()):raise ValueError('Partial windows retained; resume before finalization')
    summary=analyze(root)
    if summary['recommendation'] and summary['recommendation']['accepted_model_candidate']:replay(root)
    from .formal_report import final_report
    final_report(root)
    source_files=set(read(root/'campaign_manifest.json')['official_code_sha256'])
    source_files.update(str(p.relative_to(ROOT)) for p in Path(__file__).parent.glob('*.py'))
    source_files.update(str(p.relative_to(ROOT)) for p in Path(__file__).parent.glob('formal*.json'))
    source_files.update(str(p.relative_to(ROOT)) for p in Path(__file__).parent.glob('*.md'))
    parameter_input=ROOT/read(root/'campaign_config.json')['parameter_input']
    parameter_folder=root/'parameter_snapshot';parameter_folder.mkdir(exist_ok=True)
    shutil.copy2(parameter_input,parameter_folder/'input_A.original.json')
    (parameter_folder/'README.md').write_text('此处保留参数A原始字节用于SHA核验。其相对来源路径以原文件位置解释；当前实验请加载上级input.json，不把本快照当作重新定位后的独立入口。\n',encoding='utf-8')
    snapshot=root/'source_snapshot'
    for relative in sorted(source_files):
        src=ROOT/relative;dst=snapshot/relative;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dst)
    def git(*args):
        return subprocess.check_output(['git',*args],cwd=ROOT,text=True).strip()
    import numpy,scipy,matplotlib
    source=dict(git_base_commit=git('rev-parse','HEAD'),branch=git('branch','--show-current'),
        working_tree_dirty=bool(git('status','--porcelain','--untracked-files=no')),
        source_sha256={relative:sha(ROOT/relative) for relative in sorted(source_files)},
        python=sys.version,platform=platform.platform(),logical_cpus=os.cpu_count(),
        numpy=numpy.__version__,scipy=scipy.__version__,matplotlib=matplotlib.__version__,
        interpretation='Base Git revision plus exact file hashes/snapshot; not claiming a clean committed release')
    save(root/'source_manifest.json',source)
    save(root/'recommendation/deployment_conditions.json',dict(MODEL_EXPERIMENT_READY=True,DEPLOYMENT_APPROVED=False,
        physical_shared_device_domain='PENDING actual W3 and RP/NPU concurrency review',
        cpu_physical_affinity='Logical CPU0/CPU1 only; deployment must match measurement conditions',
        dma_ddr_buffer_ownership='Engineering concurrency/wait bounds not certified by the paper model',
        r22_software_mode='Empirical budget applicability requires matching runtime mode and workload',
        sar_cache_archive='Model window releases four SAR jobs; board hybrid-bounded caching/archiving beyond two SAR jobs requires separate confirmation',
        no_session_based_dpr_prohibition=True,no_hardware_fallback_enabled=True,
        no_existing_contract_replacement=True))
    files={str(p.relative_to(root)):sha(p) for p in root.rglob('*') if p.is_file() and p.name not in ('RESULT_SHA256.json','SHA256SUMS')}
    save(root/'RESULT_SHA256.json',files)
    (root/'SHA256SUMS').write_text('\n'.join(f'{value}  {name}' for name,value in sorted(files.items()))+'\n',encoding='utf-8')
    print('FINALIZED ACTUAL RESULTS',root,'files',len(files),'EXACT N/A; deployment not approved',flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();finish(a.output)
