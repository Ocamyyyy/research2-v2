"""Read-only inventory of delivered DAG contracts; never converts maxima into WCET."""
import argparse
import hashlib
import json
from pathlib import Path


def inventory(root):
    result=[]
    names={'graph.json','node_capabilities.json','execution_parameters.json','planner_parameters.json',
           'node_timing_58.json'}
    for dag in ('DAG1','DAG2','DAG3'):
        files=[]
        for path in sorted((Path(root)/dag).rglob('*.json')):
            if path.name not in names and 'wcet' not in path.name.lower(): continue
            raw=path.read_bytes(); data=json.loads(raw)
            files.append({'path':str(path.resolve()),'sha256':hashlib.sha256(raw).hexdigest(),
                          'schema':data.get('schema') if isinstance(data,dict) else None,
                          'graph_id':data.get('graph_id') if isinstance(data,dict) else None,
                          'is_proven_wcet':None,
                          'note':'Raw delivery inventory only; no conservative-bound policy inferred'})
        result.append({'dag':dag,'contracts':files,
                       'status':'DELIVERY_FOUND_REQUIRES_EXPLICIT_ADAPTER_POLICY' if files else 'NO_NAMED_MEASUREMENT_CONTRACT_FOUND'})
    return {'schema':'chapter4-measurement-inventory-v1','tasks':result}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=Path('D:/Workspace/SARTest/DPR_references'))
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists(): raise FileExistsError(args.output)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    value=inventory(args.root)
    args.output.write_text(json.dumps(value,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps({row['dag']:len(row['contracts']) for row in value['tasks']}),flush=True)


if __name__=='__main__':main()
