"""Strict node timing windows and conservative RP residency opportunities."""
from __future__ import annotations
from dataclasses import dataclass
from fractions import Fraction
from math import gcd
from time import perf_counter
from typing import Mapping
from src.model import Task
from experiments.rta_residency_certificates.certificates import CertificateError,deterministic_protection_lengths

@dataclass(frozen=True)
class NodeTimingWindow:
    task_id:int;node_id:int;rp_id:int
    earliest_config_start:int;latest_config_start:int;latest_fpga_finish:int
    reconfiguration_time:int;execution_time:int
    predecessor_has_cpu:bool;predecessor_has_fpga:bool

@dataclass(frozen=True)
class InterfererNodeRisk:
    task_id:int;phase_period:int;dangerous_count:int;dangerous_fraction:Fraction
    residue_segments:tuple[tuple[int,int],...]

@dataclass(frozen=True)
class NodeProtectionCandidate:
    ell:int;guard_start:int;safe_fraction:Fraction;guaranteed_fraction:Fraction
    interferers:tuple[InterfererNodeRisk,...]

@dataclass(frozen=True)
class NodeResidencyCertificate:
    task_id:int;rp_id:int;selected:NodeProtectionCandidate
    candidates:tuple[NodeProtectionCandidate,...]

def calculate_node_windows(task:Task,response_bound:int)->dict[int,NodeTimingWindow]:
    """Integer E/L windows derived only from DAG work and task RTA response."""
    if response_bound<0:raise CertificateError('negative response bound')
    task.validate_dag();order=task.topological_order();earliest={}
    for nid in order:
        preds=task.predecessor_ids(nid)
        earliest[nid]=0 if not preds else max(earliest[p]+task.nodes[p].occupancy_time() for p in preds)
    suffix_after={}
    for nid in reversed(order):
        succ=task.successor_ids(nid)
        suffix_after[nid]=0 if not succ else max(task.nodes[s].occupancy_time()+suffix_after[s] for s in succ)
    result={}
    for nid,node in task.nodes.items():
        if not node.is_fpga():continue
        latest=response_bound-node.occupancy_time()-suffix_after[nid]
        if earliest[nid]>latest:
            raise CertificateError(f'task {task.task_id} node {nid}: earliest {earliest[nid]} > latest {latest}')
        ancestors=_ancestors(task,nid)
        result[nid]=NodeTimingWindow(task.task_id,nid,int(node.mapped_resource),earliest[nid],latest,
            latest+node.occupancy_time(),node.reconfiguration_time,node.execution_time,
            any(task.nodes[x].is_cpu() for x in ancestors),any(task.nodes[x].is_fpga() for x in ancestors))
    return result

def _ancestors(task:Task,node_id:int)->set[int]:
    seen=set();stack=list(task.predecessor_ids(node_id))
    while stack:
        x=stack.pop()
        if x in seen:continue
        seen.add(x);stack.extend(task.predecessor_ids(x)-seen)
    return seen

def _circular_segments(lo:int,hi:int,period:int)->tuple[tuple[int,int],...]:
    if hi<lo:return ()
    length=hi-lo+1
    if length>=period:return ((0,period-1),)
    start=lo%period;end=(start+length-1)%period
    return ((start,end),) if start<=end else ((0,end),(start,period-1))

def _merge_segments(segments:list[tuple[int,int]])->tuple[tuple[int,int],...]:
    if not segments:return ()
    merged=[]
    for lo,hi in sorted(segments):
        if merged and lo<=merged[-1][1]+1:merged[-1]=(merged[-1][0],max(merged[-1][1],hi))
        else:merged.append((lo,hi))
    return tuple(merged)

def _lattice_count(period:int,step:int,constant:int,segments:tuple[tuple[int,int],...])->int:
    d=gcd(period,step);n=period//d;c=constant%d;total=0
    for lo,hi in segments:
        j0=max(0,-((-(lo-c))//d));j1=min(n-1,(hi-c)//d)
        total+=max(0,j1-j0+1)
    return total

def task_danger_fraction(*,target:Task,other:Task,rp_id:int,response_v:int,ell:int,
                         target_windows:Mapping[int,NodeTimingWindow],other_windows:Mapping[int,NodeTimingWindow])->InterfererNodeRisk:
    """Exact fraction of target Job residues possibly touched by other's RP nodes."""
    target_q=[w for w in target_windows.values() if w.rp_id==rp_id]
    other_q=[w for w in other_windows.values() if w.rp_id==rp_id]
    if not target_q or not other_q:raise CertificateError('target and other must both use RP')
    # Any target schedule has a last target configuration completion no earlier
    # than max(E_j+r_j).  Excluding foreign configs from this guard onward
    # preserves target resident identity at R_v.
    guard=max(w.earliest_config_start+w.reconfiguration_time for w in target_q)
    end=response_v+ell;segments=[]
    for w in other_q:
        # Foreign configuration overlapping [guard,end).
        if w.reconfiguration_time>0:
            segments.extend(_circular_segments(guard-w.reconfiguration_time+1-w.latest_config_start,
                                               end-1-w.earliest_config_start,other.period))
        else: # zero-time config is still a resident-state update at its start
            segments.extend(_circular_segments(guard-w.latest_config_start,end-1-w.earliest_config_start,other.period))
        # Foreign RP occupancy overlapping the certified idle interval [Rv,end).
        occupancy=w.reconfiguration_time+w.execution_time
        segments.extend(_circular_segments(response_v-occupancy+1-w.latest_config_start,
                                           end-1-w.earliest_config_start,other.period))
    merged=_merge_segments(segments);d=gcd(other.period,target.period);n=other.period//d
    # x=(O_u-(O_v+hT_v)) mod T_u lies on this gcd lattice.
    dangerous=_lattice_count(other.period,target.period,other.phase-target.phase,merged)
    return InterfererNodeRisk(other.task_id,n,dangerous,Fraction(dangerous,n),merged)

def node_residency_certificate(*,target:Task,rp_id:int,tasks:list[Task],responses:Mapping[int,int],
                               windows:Mapping[int,Mapping[int,NodeTimingWindow]])->NodeResidencyCertificate:
    candidates=[];rv=responses[target.task_id];target_windows=windows[target.task_id]
    relevant=[u for u in tasks if u.task_id!=target.task_id and any(w.rp_id==rp_id for w in windows[u.task_id].values())]
    guard=max(w.earliest_config_start+w.reconfiguration_time for w in target_windows.values() if w.rp_id==rp_id)
    for ell in deterministic_protection_lengths(target.period,rv):
        risks=tuple(task_danger_fraction(target=target,other=u,rp_id=rp_id,response_v=rv,ell=ell,
            target_windows=target_windows,other_windows=windows[u.task_id]) for u in relevant)
        safe=max(Fraction(0),1-sum((x.dangerous_fraction for x in risks),Fraction(0)))
        candidates.append(NodeProtectionCandidate(ell,guard,safe,Fraction(ell,target.period)*safe,risks))
    if not candidates:raise CertificateError(f'task {target.task_id} has no legal protection length')
    selected=max(candidates,key=lambda x:(x.guaranteed_fraction,-x.ell))
    return NodeResidencyCertificate(target.task_id,rp_id,selected,tuple(candidates))

def calculate_all_node_certificates(tasks:list[Task],responses:Mapping[int,int]):
    started=perf_counter();windows={t.task_id:calculate_node_windows(t,responses[t.task_id]) for t in tasks};certs=[]
    for target in tasks:
        for rp in sorted({w.rp_id for w in windows[target.task_id].values()}):
            certs.append(node_residency_certificate(target=target,rp_id=rp,tasks=tasks,responses=responses,windows=windows))
    return windows,tuple(certs),perf_counter()-started

def release_is_dangerous(*,target_release:int,target:Task,other:Task,risk:InterfererNodeRisk)->bool:
    residue=(other.phase-target_release)%other.period
    return any(lo<=residue<=hi for lo,hi in risk.residue_segments)
