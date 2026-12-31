"""Audit real A/B records; missing admission decisions stay null, never inferred."""
from collections import Counter, defaultdict
from pathlib import Path

from .parameters import OUT as EVIDENCE_ROOT, sha
from experiments.real_heterogeneous.period_joint_screen.core import read,save
from experiments.real_heterogeneous.eo_priority.runner import csv_rows


def artifact(label,suffix):
    root=EVIDENCE_ROOT/'evidence'/label;inventory=read(root/'inventory.json')
    row=next(x for x in inventory['members'] if x['member'].endswith(suffix))
    path=root/row['local_path']
    if sha(path)!=row['sha256']:raise ValueError('Raw evidence SHA mismatch')
    return path


def events(label):
    import json
    path=artifact(label,'/events.jsonl')
    with path.open(encoding='utf-8') as s:
        return [(i,json.loads(x)) for i,x in enumerate(s,1) if x.strip()]


def wait_decomposition(records):
    grouped=defaultdict(list)
    task_by_job={x['job_id']:x['task_id'] for _,x in records if x.get('job_id') and x.get('task_id')}
    for line,x in records:
        task=task_by_job.get(x.get('job_id'))
        # Runtime formal_wait records omit task_id: join with the explicit
        # JOB_RELEASE/NODE_READY identity, never discard those wait events.
        if x.get('node_id')=='E2_NPU' and str(task).startswith('soft_eo'):
            grouped[(task,x['job_id'],x['node_id'])].append((line,x))
    rows=[];intervals=[]
    for (task,job,node),xs in sorted(grouped.items()):
        by=defaultdict(list)
        for line,x in xs:by[x['event']].append((line,x))
        ready=next((x['time_us'] for _,x in by['NODE_READY']),None)
        submitted=next((x['time_us'] for _,x in by['SUBMIT']),None)
        start=next((x['time_us'] for _,x in by['DEVICE_API_START']),None)
        finish=next((x['end_us'] for _,x in by['NODE_COMPLETE']),None)
        waits=sorted(by['DEVICE_ADMISSION_WAIT'],key=lambda z:z[1]['time_us'])
        if ready is None or submitted is None:continue
        changes=[(ready,'UNOBSERVED_BEFORE_FIRST_CANDIDATE',None)]
        changes.extend((x['time_us'],x.get('tags',{}).get('reason') or x.get('detail'),line)
            for line,x in waits if ready<=x['time_us']<=submitted)
        durations=Counter()
        for index,(left,reason,line) in enumerate(changes):
            right=changes[index+1][0] if index+1<len(changes) else submitted
            durations[reason]+=right-left
            intervals.append(dict(task=task,job=job,node=node,start_us=left,end_us=right,
                duration_us=right-left,observed_primary_reason=reason,source_line=line,
                scope='last logged primary reason, not an independently measured exclusive causal duration'))
        if sum(durations.values())!=submitted-ready:raise ValueError('Wait timeline not conserved')
        complete=next((x for _,x in by['NODE_COMPLETE']),{})
        api=int(complete.get('tags',{}).get('device_api_us',-1))
        rows.append(dict(task=task,job=job,node=node,ready_us=ready,
            first_observed_candidate_us=waits[0][1]['time_us'] if waits else None,
            admission_passed_us=None,admission_timestamp_status='NOT_EXPLICITLY_LOGGED; submit is an upper observation bound',
            submit_us=submitted,start_us=start,finish_us=finish,ready_to_submit_us=submitted-ready,
            submit_to_api_start_us=None if start is None else start-submitted,actual_api_us=api,
            last_reason_accounting_us=dict(durations),safety_gate_disabled=False))
    return rows,intervals


def analyze(out):
    import csv
    folder=Path(out)/'board_trace_review';folder.mkdir(parents=True,exist_ok=True)
    allrows=[];allintervals=[];summary=[]
    for label in ('A','B'):
        records=events(label);waits,intervals=wait_decomposition(records)
        allrows.extend(dict(group=label,**x) for x in waits)
        allintervals.extend(dict(group=label,**x) for x in intervals)
        releases={x['job_id']:x for _,x in records if x.get('event')=='JOB_RELEASE'}
        completions={x['job_id']:x for _,x in records if x.get('event')=='JOB_COMPLETE'}
        with artifact(label,'/export/jobs.csv').open(encoding='utf-8-sig') as stream:
            canonical=list(csv.DictReader(stream))
        streams=[]
        for task in ('soft_eo_1','soft_eo_2'):
            rel=[x for x in releases.values() if x.get('task_id')==task]
            done=[x for x in completions.values() if x.get('task_id')==task]
            job_rows=[x for x in canonical if x['task_id']==task]
            response=[int(x['response_us']) for x in job_rows]
            event_response=[x['time_us']-releases[x['job_id']]['time_us'] for x in done]
            nw=[x['ready_to_submit_us'] for x in waits if x['task']==task]
            end=max(int(x['finish_us']) for x in canonical)
            # Finite-window AoI integral, initial information age starts at 0.
            last=0;last_release=0;integral=0
            for x in sorted(job_rows,key=lambda x:int(x['finish_us'])):
                now=int(x['finish_us']);integral+=((last-last_release)+(now-last_release))*(now-last)/2
                last=now;last_release=int(x['release_us'])
            integral+=((last-last_release)+(end-last_release))*(end-last)/2
            streams.append(dict(task=task,released=len(rel),completed=len(done),completion_rate=len(done)/len(rel) if rel else None,
                response_mean_us=sum(response)/len(response) if response else None,response_max_us=max(response,default=None),
                response_scope='scheduled release to ACTUAL_API_COMPLETION from canonical jobs.csv',
                event_handling_response_mean_us=sum(event_response)/len(event_response) if event_response else None,
                npu_ready_wait_mean_us=sum(nw)/len(nw) if nw else None,npu_ready_wait_max_us=max(nw,default=None),
                throughput_per_second=len(done)/(end/1e6),finite_epoch_average_aoi_us=integral/end,
                aoi_initial_condition='age zero at epoch; no pre-epoch update history supplied',
                dropped=sum(x.get('event')=='JOB_DROPPED' and x.get('task_id')==task for _,x in records),
                queue_peak=max((int(x['tags']['active']) for _,x in records if x.get('event')=='SOFT_QUEUE' and x.get('task_id')==task and 'active' in x.get('tags',{})),default=None),
                rejected_full=max((int(x['tags']['rejected_full']) for _,x in records if x.get('event')=='SOFT_QUEUE' and x.get('task_id')==task and 'rejected_full' in x.get('tags',{})),default=None),
                inflight_at_end=len(rel)-len(done)))
        summary.append(dict(group=label,released=len(releases),completed=len(completions),soft_streams=streams,
            events=Counter(x.get('event') for _,x in records),raw_events_sha256=sha(artifact(label,'/events.jsonl')),
            evidence_scope='finite physical board record, not a periodic Hard-Safe certificate'))
    csv_rows(folder/'soft_npu_wait_statistics.csv',allrows);csv_rows(folder/'wait_reason_timeline.csv',allintervals)
    save(folder/'soft_npu_wait_statistics.json',allrows);save(folder/'summary.json',summary)
    csv_rows(folder/'soft_stream_statistics.csv',[dict(group=s['group'],**r) for s in summary for r in s['soft_streams']])
    print('R22 WAIT AUDIT',len(allrows),'Soft NPU instances; max ready-submit us',max(x['ready_to_submit_us'] for x in allrows),flush=True)
    return summary


if __name__=='__main__':
    analyze(EVIDENCE_ROOT.parent/'r22_preparation_003')
