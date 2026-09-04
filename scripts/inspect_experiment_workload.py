"""Inspect one timing-first paper experiment workload sample."""

from __future__ import annotations

from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.inspection_utils import DualLogger, build_demo_platform, build_rta_progress_printer, next_experiment_dir
from src.hard_rta import HardRTAResult, analyze_hard_task_set
from src.workload import (
    ExperimentWorkload,
    _compute_experiment_task_workload,
    build_default_experiment_workload_config,
    generate_experiment_mixed_task_set,
)


CPU_COUNT = 4
RP_COUNT = 2
HARD_LOAD_RANGE = (0.1, 0.2)
SOFT_LOAD_RANGE = (0.2, 0.4)
SEED = 123
PRIORITY_GENERATE = None
ILP_PROGRESS_INTERVAL_SECONDS = 2.0
RESULTS_ROOT = Path("results") / "experiment_workload_test"


def _task_total_work(task) -> int:
    return sum(node.occupancy_time() for node in task.nodes.values())


def _task_actual_load(task) -> float:
    return _task_total_work(task) / task.period


def _write_workload_report(output_path: Path, workload: ExperimentWorkload, platform) -> None:
    config = build_default_experiment_workload_config(
        hard_per_task_load_range=HARD_LOAD_RANGE,
        soft_per_task_load_range=SOFT_LOAD_RANGE,
        seed=SEED,
    )
    metadata = workload.metadata
    task_set = workload.task_set

    with output_path.open("w", encoding="utf-8") as handle:
        handle.write("[CONFIG]\n")
        for field_name in config.__dataclass_fields__:
            handle.write(f"{field_name}={getattr(config, field_name)}\n")

        handle.write("[TASK SET SUMMARY]\n")
        handle.write(f"task_count={len(task_set.tasks)}\n")
        handle.write(f"hard_task_count={len(task_set.hard_tasks())}\n")
        handle.write(f"soft_task_count={len(task_set.soft_tasks())}\n")

        handle.write("[TASK DETAILS]\n")
        for task in task_set.tasks:
            breakdown = _compute_experiment_task_workload(task, platform)
            target_loads = (
                metadata.hard_per_task_loads
                if task.is_hard()
                else metadata.soft_per_task_loads
            )
            actual_loads = (
                metadata.hard_actual_task_loads
                if task.is_hard()
                else metadata.soft_actual_task_loads
            )
            aggregate_work_ratios = (
                metadata.hard_aggregate_work_ratios
                if task.is_hard()
                else metadata.soft_aggregate_work_ratios
            )
            handle.write(f"task_id={task.task_id}\n")
            handle.write(f"criticality={task.criticality.name}\n")
            handle.write(f"period={task.period}\n")
            handle.write(f"deadline={task.deadline}\n")
            handle.write(f"phase={task.phase}\n")
            handle.write(f"priority={task.priority}\n")
            handle.write(f"max_active_jobs={task.max_active_jobs}\n")
            handle.write(f"total_work={breakdown.total_work}\n")
            handle.write(f"critical_path={breakdown.critical_path}\n")
            handle.write(f"cpu_work={breakdown.cpu_work}\n")
            handle.write(f"normalized_cpu_work={breakdown.normalized_cpu_work:.10f}\n")
            handle.write(f"rp_work_by_resource={breakdown.rp_work}\n")
            handle.write(f"maximum_rp_work={breakdown.maximum_rp_work}\n")
            handle.write(f"rec_work={breakdown.rec_work}\n")
            handle.write(f"bottleneck_work={breakdown.bottleneck_work:.10f}\n")
            handle.write(f"target_load={target_loads[task.task_id]:.10f}\n")
            handle.write(f"actual_bottleneck_load={actual_loads[task.task_id]:.10f}\n")
            handle.write(f"aggregate_work_ratio={aggregate_work_ratios[task.task_id]:.10f}\n")
            handle.write(
                f"period_formula=ceil({breakdown.bottleneck_work:.10f} / {target_loads[task.task_id]:.10f})\n"
            )
            handle.write(f"node_count={len(task.nodes)}\n")
            handle.write(f"cpu_node_count={len(task.cpu_nodes())}\n")
            handle.write(f"fpga_node_count={len(task.fpga_nodes())}\n")

        handle.write("[NODE DETAILS]\n")
        for task in task_set.tasks:
            for node_id in task.topological_order():
                node = task.nodes[node_id]
                handle.write(f"task_id={task.task_id}\n")
                handle.write(f"node_id={node.node_id}\n")
                handle.write(f"node_type={node.node_type.name}\n")
                handle.write(f"execution_time={node.execution_time}\n")
                handle.write(f"reconfiguration_time={node.reconfiguration_time}\n")
                handle.write(f"occupancy_time={node.occupancy_time()}\n")
                handle.write(f"mapped_resource={node.mapped_resource}\n")
                handle.write(f"bitstream={node.bitstream}\n")
                handle.write(f"predecessors={sorted(node.predecessors)}\n")
                handle.write(f"successors={sorted(node.successors)}\n")
                handle.write(
                    f"baseline_time={metadata.baseline_node_times[(task.task_id, node.node_id)]}\n"
                )

        handle.write("[TARGET AND ACTUAL LOADS]\n")
        handle.write(f"hard_per_task_loads={metadata.hard_per_task_loads}\n")
        handle.write(f"soft_per_task_loads={metadata.soft_per_task_loads}\n")
        handle.write(f"hard_bottleneck_work={metadata.hard_bottleneck_work}\n")
        handle.write(f"soft_bottleneck_work={metadata.soft_bottleneck_work}\n")
        handle.write(f"hard_total_work={metadata.hard_total_work}\n")
        handle.write(f"soft_total_work={metadata.soft_total_work}\n")
        handle.write(f"hard_critical_paths={metadata.hard_critical_paths}\n")
        handle.write(f"soft_critical_paths={metadata.soft_critical_paths}\n")
        handle.write(f"hard_actual_task_loads={metadata.hard_actual_task_loads}\n")
        handle.write(f"soft_actual_task_loads={metadata.soft_actual_task_loads}\n")
        handle.write(f"hard_aggregate_work_ratios={metadata.hard_aggregate_work_ratios}\n")
        handle.write(f"soft_aggregate_work_ratios={metadata.soft_aggregate_work_ratios}\n")
        handle.write(f"hard_actual_set_load={metadata.hard_actual_set_load:.10f}\n")
        handle.write(f"soft_actual_set_load={metadata.soft_actual_set_load:.10f}\n")

        handle.write("[RESOURCE LOADS]\n")
        handle.write(f"cpu_resource_loads={metadata.cpu_resource_loads}\n")
        handle.write(f"rp_resource_loads={metadata.rp_resource_loads}\n")
        handle.write(f"rec_resource_load={metadata.rec_resource_load:.10f}\n")
        handle.write(f"soft_cpu_offered_load={metadata.soft_cpu_offered_load:.10f}\n")


def _run_hard_rta(output_path: Path, workload: ExperimentWorkload) -> HardRTAResult:
    logger = DualLogger(output_path)
    try:
        task_by_id = {task.task_id: task for task in workload.task_set.tasks}
        logger.log("[HARD RTA]")
        total_start = time.perf_counter()
        result = analyze_hard_task_set(
            workload.task_set.hard_tasks(),
            progress_callback=build_rta_progress_printer(task_by_id, logger),
            ilp_progress_interval_seconds=ILP_PROGRESS_INTERVAL_SECONDS,
        )
        logger.log(f"fully_schedulable={str(result.schedulable).lower()}")
        logger.log(f"elapsed_seconds={time.perf_counter() - total_start:.2f}")
        return result
    finally:
        logger.close()


def _hard_timing_tightness(rta_result: HardRTAResult) -> float | None:
    ratios: list[float] = []
    for task_result in rta_result.task_results.values():
        if not task_result.schedulable:
            return None
        for slack in task_result.delta_base.values():
            ratios.append(slack / task_result.deadline)
    return None if not ratios else min(ratios)


def _write_summary(output_path: Path, workload: ExperimentWorkload, rta_result: HardRTAResult) -> None:
    with output_path.open("w", encoding="utf-8") as handle:
        handle.write("[SUMMARY]\n")
        handle.write(f"seed={workload.metadata.seed}\n")
        handle.write(f"hard_task_count={len(workload.task_set.hard_tasks())}\n")
        handle.write(f"soft_task_count={len(workload.task_set.soft_tasks())}\n")
        handle.write(f"hard_fully_schedulable={str(rta_result.schedulable).lower()}\n")
        for task_id, task_result in sorted(rta_result.task_results.items()):
            handle.write(
                f"hard_task_{task_id}_schedulable={str(task_result.schedulable).lower()}\n"
            )
            handle.write(f"hard_task_{task_id}_worst_response_time={task_result.worst_response_time}\n")
        tightness = _hard_timing_tightness(rta_result)
        if tightness is not None:
            handle.write(f"hard_timing_tightness={tightness:.10f}\n")
        handle.write(f"cpu_resource_loads={workload.metadata.cpu_resource_loads}\n")
        handle.write(f"rp_resource_loads={workload.metadata.rp_resource_loads}\n")
        handle.write(f"rec_resource_load={workload.metadata.rec_resource_load:.10f}\n")


def main() -> None:
    experiment_dir = next_experiment_dir(RESULTS_ROOT)
    platform = build_demo_platform(cpu_count=CPU_COUNT, rp_count=RP_COUNT)
    config = build_default_experiment_workload_config(
        hard_per_task_load_range=HARD_LOAD_RANGE,
        soft_per_task_load_range=SOFT_LOAD_RANGE,
        seed=SEED,
    )

    workload = generate_experiment_mixed_task_set(
        config=config,
        platform=platform,
        hard_priority_generate=PRIORITY_GENERATE,
    )
    workload.task_set.visualize(output_dir=experiment_dir, show=False)
    _write_workload_report(experiment_dir / "workload_report.txt", workload, platform)
    rta_result = _run_hard_rta(experiment_dir / "hard_rta_report.txt", workload)
    _write_summary(experiment_dir / "summary.txt", workload, rta_result)


if __name__ == "__main__":
    main()
