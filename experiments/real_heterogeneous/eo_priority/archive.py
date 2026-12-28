"""Allowlisted small-result export. Checkpoints and raw caches stay local."""
import argparse
from pathlib import Path
from ..pilot_scenarios import read,save,write_config


def archive(source,target):
    if target.exists(): raise FileExistsError(target)
    target.mkdir(parents=True)
    names=('manifest.json','summary.json','search.json','candidate_status.json','energy_components.json',
           'candidates.csv','generation_statistics.csv','incumbent_trajectory.csv','error.json')
    for name in names:
        if (source/name).exists(): (target/name).write_bytes((source/name).read_bytes())
    if (source/'input.json').exists():
        c=read(source/'input.json')
        for s in c['sources']: s['path']=str((source/s['path']).resolve())
        for t in c['tasks']: t['graph_contract']['path']=str((source/t['graph_contract']['path']).resolve())
        write_config(target/'input.json',c)
    for folder in [*source.glob('soft_*'),*source.glob('*trace')]:
        if not folder.is_dir(): continue
        for name in ('runtime_interface.json','mixed_runtime.json','runtime_trace.json'):
            if (folder/name).exists():
                dest=target/folder.name/name;dest.parent.mkdir(exist_ok=True)
                dest.write_bytes((folder/name).read_bytes())
    save(target/'archive_provenance.json',{'source_run':str(source),
        'input_copy':'rebased source references for portability; original manifest retains original run identity',
        'excluded':['*.pkl','candidate cache','runtime checkpoint'],'no_search_rerun':True})


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();archive(a.source,a.output)
