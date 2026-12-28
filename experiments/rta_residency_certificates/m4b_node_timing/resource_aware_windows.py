"""Resource-work refinements for the independent M4-B feasibility experiment."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from time import perf_counter
from typing import Mapping

from experiments.rta_residency_certificates.certificates import (
    CertificateError,
    deterministic_protection_lengths,
)
from src.hard_rta import ancestor_ids, descendant_ids
from src.model import NodeType, Task
from src.platform import Platform

from .node_timing import (
    InterfererNodeRisk,
    NodeProtectionCandidate,
    NodeResidencyCertificate,
    NodeTimingWindow,
    _circular_segments,
    _lattice_count,
    _merge_segments,
)


@dataclass(frozen=True)
class ResourceWork:
    rec: int
    rp_max: int
    rp_by_resource: tuple[tuple[int, int], ...]
    cpu_aggregate: int
    cpu_mapped_max: int
    cpu_by_resource: tuple[tuple[int, int], ...]
    cpu_bound: int


@dataclass(frozen=True)
class ResourceAwareNodeWindow:
    task_id: int
    node_id: int
    rp_id: int
    old_earliest: int
    new_earliest: int
    old_latest: int
    new_latest: int
    latest_fpga_finish: int
    reconfiguration_time: int
    execution_time: int
    ancestor_work: ResourceWork
    descendant_work: ResourceWork
    earliest_driver: str
    suffix_driver: str

    def as_base_window(self) -> NodeTimingWindow:
        return NodeTimingWindow(
            self.task_id, self.node_id, self.rp_id,
            self.new_earliest, self.new_latest, self.latest_fpga_finish,
            self.reconfiguration_time, self.execution_time,
            False, False,
        )


def _resource_work(task: Task, node_ids: set[int], platform: Platform) -> ResourceWork:
    rec = 0
    rp: dict[int, int] = {}
    cpu: dict[int, int] = {}
    for node_id in node_ids:
        node = task.nodes[node_id]
        if node.mapped_resource is None:
            raise CertificateError(f"task {task.task_id} node {node_id} is unmapped")
        resource = int(node.mapped_resource)
        if node.node_type is NodeType.FPGA:
            rec += node.reconfiguration_time
            rp[resource] = rp.get(resource, 0) + node.occupancy_time()
        else:
            cpu[resource] = cpu.get(resource, 0) + node.execution_time
    cpu_total = sum(cpu.values())
    if cpu_total and not platform.cpus:
        raise CertificateError("CPU work exists but platform has no CPU")
    cpu_aggregate = ceil(cpu_total / len(platform.cpus)) if cpu_total else 0
    cpu_mapped_max = max(cpu.values(), default=0)
    return ResourceWork(
        rec=rec,
        rp_max=max(rp.values(), default=0),
        rp_by_resource=tuple(sorted(rp.items())),
        cpu_aggregate=cpu_aggregate,
        cpu_mapped_max=cpu_mapped_max,
        cpu_by_resource=tuple(sorted(cpu.items())),
        cpu_bound=max(cpu_aggregate, cpu_mapped_max),
    )


def _driver(path: int, work: ResourceWork) -> tuple[int, str]:
    values = ((path, "dag_path"), (work.rec, "rec"),
              (work.rp_max, "rp"), (work.cpu_bound, "cpu"))
    return max(values, key=lambda x: (x[0], x[1]))


def calculate_resource_aware_windows(
    task: Task,
    response_bound: int,
    platform: Platform,
) -> dict[int, ResourceAwareNodeWindow]:
    """Reuse formal static EST/LB, then add necessary serialized work bounds."""
    if response_bound < 0:
        raise CertificateError("negative response bound")
    analysis = task.require_static_analysis()
    result: dict[int, ResourceAwareNodeWindow] = {}
    for node_id, node in task.nodes.items():
        if not node.is_fpga():
            continue
        old_e = int(analysis.est[node_id])
        old_suffix = int(analysis.lb[node_id]) - node.occupancy_time()
        old_l = response_bound - node.occupancy_time() - old_suffix
        anc = ancestor_ids(task, node_id)
        desc = descendant_ids(task, node_id)
        anc_work = _resource_work(task, anc, platform)
        desc_work = _resource_work(task, desc, platform)
        new_e, e_driver = _driver(old_e, anc_work)
        new_suffix, s_driver = _driver(old_suffix, desc_work)
        new_l = response_bound - node.occupancy_time() - new_suffix
        if new_e < old_e or new_l > old_l:
            raise CertificateError("resource refinement violated monotonicity")
        if new_e > new_l:
            raise CertificateError(
                f"task {task.task_id} node {node_id}: E_new={new_e} > L_new={new_l}; "
                f"R={response_bound}, ancestors={sorted(anc)}, descendants={sorted(desc)}, "
                f"ancestor_work={anc_work}, descendant_work={desc_work}"
            )
        result[node_id] = ResourceAwareNodeWindow(
            task.task_id, node_id, int(node.mapped_resource), old_e, new_e,
            old_l, new_l, new_l + node.occupancy_time(),
            node.reconfiguration_time, node.execution_time,
            anc_work, desc_work, e_driver, s_driver,
        )
    return result


def target_guard(
    task: Task,
    rp_id: int,
    windows: Mapping[int, NodeTimingWindow],
    *,
    resource_guard: bool,
) -> tuple[int, int, int]:
    target = [w for w in windows.values() if w.rp_id == rp_id]
    if not target:
        raise CertificateError(f"task {task.task_id} does not use RP {rp_id}")
    old = max(w.earliest_config_start + w.reconfiguration_time for w in target)
    total = sum(w.reconfiguration_time + w.execution_time for w in target)
    resource = total - max(w.execution_time for w in target)
    guard = max(old, resource) if resource_guard else old
    return guard, old, resource


def _risk_with_guard(
    *, target: Task, other: Task, rp_id: int, response_v: int, ell: int,
    guard: int, other_windows: Mapping[int, NodeTimingWindow],
) -> InterfererNodeRisk:
    other_q = [w for w in other_windows.values() if w.rp_id == rp_id]
    if not other_q:
        raise CertificateError("other task does not use target RP")
    end = response_v + ell
    segments: list[tuple[int, int]] = []
    for window in other_q:
        if window.reconfiguration_time > 0:
            segments.extend(_circular_segments(
                guard - window.reconfiguration_time + 1 - window.latest_config_start,
                end - 1 - window.earliest_config_start, other.period))
        else:
            segments.extend(_circular_segments(
                guard - window.latest_config_start,
                end - 1 - window.earliest_config_start, other.period))
        occupancy = window.reconfiguration_time + window.execution_time
        segments.extend(_circular_segments(
            response_v - occupancy + 1 - window.latest_config_start,
            end - 1 - window.earliest_config_start, other.period))
    merged = _merge_segments(segments)
    from math import gcd
    d = gcd(other.period, target.period)
    phase_count = other.period // d
    dangerous = _lattice_count(other.period, target.period,
                               other.phase - target.phase, merged)
    return InterfererNodeRisk(other.task_id, phase_count, dangerous,
                              Fraction(dangerous, phase_count), merged)


def calculate_variant_certificate(
    *, target: Task, rp_id: int, tasks: list[Task], responses: Mapping[int, int],
    windows: Mapping[int, Mapping[int, NodeTimingWindow]], resource_guard: bool,
) -> NodeResidencyCertificate:
    """M4-B certificate with an explicit old/new guard selection."""
    rv = responses[target.task_id]
    guard, _, _ = target_guard(target, rp_id, windows[target.task_id],
                               resource_guard=resource_guard)
    if guard > rv:
        raise CertificateError(
            f"task {target.task_id} RP {rp_id}: guard {guard} exceeds R {rv}")
    relevant = [task for task in tasks if task.task_id != target.task_id and
                any(w.rp_id == rp_id for w in windows[task.task_id].values())]
    candidates = []
    for ell in deterministic_protection_lengths(target.period, rv):
        risks = tuple(_risk_with_guard(target=target, other=other, rp_id=rp_id,
            response_v=rv, ell=ell, guard=guard,
            other_windows=windows[other.task_id]) for other in relevant)
        safe = max(Fraction(0), 1 - sum(
            (risk.dangerous_fraction for risk in risks), Fraction(0)))
        candidates.append(NodeProtectionCandidate(
            ell, guard, safe, Fraction(ell, target.period) * safe, risks))
    if not candidates:
        raise CertificateError(f"task {target.task_id} has no legal protection length")
    selected = max(candidates, key=lambda x: (x.guaranteed_fraction, -x.ell))
    return NodeResidencyCertificate(target.task_id, rp_id, selected, tuple(candidates))


def resource_aware_task_windows(tasks: list[Task], responses: Mapping[int, int],
                                platform: Platform):
    started = perf_counter()
    detailed = {task.task_id: calculate_resource_aware_windows(
        task, responses[task.task_id], platform) for task in tasks}
    base = {task_id: {node_id: window.as_base_window()
                      for node_id, window in windows.items()}
            for task_id, windows in detailed.items()}
    return detailed, base, perf_counter() - started
