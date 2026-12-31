"""Cheap input/checkpoint preflight; never starts a search or simulator."""
import argparse
from pathlib import Path
from .parameters import sha,read,audit_sources
from experiments.real_heterogeneous.inputs import Chapter4Input
from .screen import OUT,resource_gate


def check(out=OUT,stage='parameters'):
    out=Path(out);manifest=read(out/'r22_parameter_review/manifest.json')
    if sha(out/'r22_parameter_review/input_A.json')!=manifest['parameter_input_sha256']:
        raise ValueError('Frozen model parameter input SHA mismatch')
    audit_sources()
    Chapter4Input(out/'r22_parameter_review/input_A.json')
    if stage in ('screen','formal'):
        cases=read(out/'scene_screen.json')['cases']
        if len(cases)!=8:raise ValueError('Incomplete reference screen')
        if not (out/'board_trace_review/soft_npu_wait_statistics.json').is_file():
            raise ValueError('Missing mandatory Soft NPU wait review')
    if stage=='formal':
        raise ValueError('FORMAL BLOCKED: no qualified natural-three-RM scenario; Backend shared-domain RTA/admission and actual-feedback parity remain unresolved')
    return dict(stage=stage,input_sha256=manifest['parameter_input_sha256'],status='CHECKED',
        execution='READ_ONLY_PREFLIGHT_NO_SEARCH',formal_gate=resource_gate())


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,default=OUT)
    p.add_argument('--stage',choices=('parameters','screen','formal'),default='parameters')
    p.add_argument('--dry-run',action='store_true');p.add_argument('--resume',action='store_true')
    args=p.parse_args()
    try:print(check(args.output,args.stage),flush=True)
    except ValueError as exc:print(str(exc),flush=True);raise SystemExit(2)
