"""Tests for the timing-first paper experiment workload generator."""

from __future__ import annotations

from math import ceil

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pytest

from src.model import Job
from src.platform import Platform, Resource, ResourceType
from src.workload import (
    ExperimentWorkload,
    _compute_experiment_task_workload,
    build_default_experiment_workload_config,
    generate_experiment_mixed_task_set,
)


def _build_platform() -> Platform:
    return Platform(
        cpus={
            0: Resource(resource_id=0, resource_type=ResourceType.CPU),
            1: Resource(resource_id=1, resource_type=ResourceType.CPU),
            2: Resource(resource_id=2, resource_type=ResourceType.CPU),
            3: Resource(resource_id=3, resource_type=ResourceType.CPU),
        },
        rps={
            100: Resource(resource_id=100, resource_type=ResourceType.FPGA_RP),
            101: Resource(resource_id=101, resource_type=ResourceType.FPGA_RP),
        },
        rec=Resource(resource_id=999, resource_type=ResourceType.REC),
        initial_rp_state={100: None, 101: None},
    )


def _build_config(seed: int, soft_range: tuple[float, float] = (0.2, 0.4)):
    return build_default_experiment_workload_config(
        hard_per_task_load_range=(0.1, 0.2),
        soft_per_task_load_range=soft_range,
        seed=seed,
    )


def _serialize_workload(workload: ExperimentWorkload) -> tuple:
    return (
        tuple(
            (
                task.task_id,
                task.criticality.value,
                task.period,
                task.deadline,
                task.phase,
                task.priority,
                task.max_active_jobs,
                tuple(
                    (
                        node.node_id,
                        node.node_type.value,
                        node.execution_time,
                        node.reconfiguration_time,
                        node.bitstream,
                        node.mapped_resource,
                        tuple(sorted(node.predecessors)),
                        tuple(sorted(node.successors)),
                    )
                    for node in task.nodes.values()
                ),
            )
            for task in workload.task_set.tasks
        ),
        tuple(sorted(workload.metadata.hard_per_task_loads.items())),
        tuple(sorted(workload.metadata.soft_per_task_loads.items())),
        tuple(sorted(workload.metadata.hard_actual_task_loads.items())),
        tuple(sorted(workload.metadata.soft_actual_task_loads.items())),
        tuple(sorted(workload.metadata.hard_bottleneck_work.items())),
        tuple(sorted(workload.metadata.soft_bottleneck_work.items())),
        tuple(sorted(workload.metadata.cpu_resource_loads.items())),
        tuple(sorted(workload.metadata.rp_resource_loads.items())),
        workload.metadata.rec_resource_load,
        tuple(sorted(workload.metadata.baseline_node_times.items())),
    )


def test_experiment_workload_is_reproducible_for_same_seed() -> None:
    platform = _build_platform()
    config = _build_config(seed=123)

    assert config.node_count_range == (5, 10)
    assert config.baseline_time_mean_ms == 200.0
    assert config.baseline_time_std_ms == 100.0
    assert config.baseline_time_min_ms == 20
    assert config.baseline_time_max_ms == 400

    workload_a = generate_experiment_mixed_task_set(config=config, platform=platform)
    workload_b = generate_experiment_mixed_task_set(config=config, platform=platform)

    assert _serialize_workload(workload_a) == _serialize_workload(workload_b)


def test_experiment_workload_differs_for_different_seed() -> None:
    platform = _build_platform()

    workload_a = generate_experiment_mixed_task_set(config=_build_config(seed=123), platform=platform)
    workload_b = generate_experiment_mixed_task_set(config=_build_config(seed=124), platform=platform)

    assert _serialize_workload(workload_a) != _serialize_workload(workload_b)


def test_experiment_workload_rejects_soft_load_range_above_one() -> None:
    platform = _build_platform()
    config = _build_config(seed=123, soft_range=(1.0, 1.2))

    with pytest.raises(ValueError, match="soft_per_task_load_range upper bound must not exceed 1.0"):
        generate_experiment_mixed_task_set(config=config, platform=platform)


def test_experiment_workload_accepts_soft_load_range_up_to_one() -> None:
    platform = _build_platform()
    config = _build_config(seed=123, soft_range=(0.8, 1.0))

    workload = generate_experiment_mixed_task_set(config=config, platform=platform)

    for task in workload.task_set.soft_tasks():
        assert 0.8 <= workload.metadata.soft_per_task_loads[task.task_id] <= 1.0


def test_experiment_workload_satisfies_bottleneck_based_constraints() -> None:
    platform = _build_platform()
    config = _build_config(seed=123)
    workload = generate_experiment_mixed_task_set(config=config, platform=platform, hard_priority_generate="EDF")

    task_set = workload.task_set
    metadata = workload.metadata

    assert config.hard_task_count_range[0] <= len(task_set.hard_tasks()) <= config.hard_task_count_range[1]
    assert config.soft_task_count_range[0] <= len(task_set.soft_tasks()) <= config.soft_task_count_range[1]

    fpga_bitstreams: set[str] = set()
    recomputed_hard_actual_loads: dict[int, float] = {}
    recomputed_soft_actual_loads: dict[int, float] = {}
    recomputed_hard_aggregate_ratios: dict[int, float] = {}
    recomputed_soft_aggregate_ratios: dict[int, float] = {}
    recomputed_cpu_loads = {cpu_id: 0.0 for cpu_id in platform.cpu_ids()}
    recomputed_rp_loads = {rp_id: 0.0 for rp_id in platform.rp_ids()}
    recomputed_rec_load = 0.0
    soft_cpu_offered_load = 0.0

    for task in task_set.tasks:
        breakdown = _compute_experiment_task_workload(task, platform)
        assert config.node_count_range[0] <= len(task.nodes) <= config.node_count_range[1]
        assert task.source_node_ids() == [0]
        assert task.sink_node_ids() == [max(task.nodes)]
        assert len(task.cpu_nodes()) >= 1
        assert len(task.fpga_nodes()) >= 1

        target_loads = metadata.hard_per_task_loads if task.is_hard() else metadata.soft_per_task_loads
        actual_loads = metadata.hard_actual_task_loads if task.is_hard() else metadata.soft_actual_task_loads
        aggregate_ratios = (
            metadata.hard_aggregate_work_ratios
            if task.is_hard()
            else metadata.soft_aggregate_work_ratios
        )
        bottleneck_work = (
            metadata.hard_bottleneck_work[task.task_id]
            if task.is_hard()
            else metadata.soft_bottleneck_work[task.task_id]
        )
        total_work = (
            metadata.hard_total_work[task.task_id]
            if task.is_hard()
            else metadata.soft_total_work[task.task_id]
        )
        critical_path = (
            metadata.hard_critical_paths[task.task_id]
            if task.is_hard()
            else metadata.soft_critical_paths[task.task_id]
        )

        assert breakdown.bottleneck_work == bottleneck_work
        assert breakdown.total_work == total_work
        assert breakdown.critical_path == critical_path
        assert breakdown.cpu_work == sum(node.execution_time for node in task.cpu_nodes())
        assert breakdown.normalized_cpu_work == breakdown.cpu_work / len(platform.cpu_ids())
        assert breakdown.maximum_rp_work == max(breakdown.rp_work.values(), default=0)
        assert breakdown.rec_work == sum(node.reconfiguration_time for node in task.fpga_nodes())
        assert breakdown.bottleneck_work == max(
            float(breakdown.critical_path),
            breakdown.normalized_cpu_work,
            float(breakdown.maximum_rp_work),
            float(breakdown.rec_work),
        )

        assert task.period == ceil(breakdown.bottleneck_work / target_loads[task.task_id])
        assert actual_loads[task.task_id] == breakdown.bottleneck_work / task.period
        assert aggregate_ratios[task.task_id] == breakdown.total_work / task.period
        assert actual_loads[task.task_id] <= aggregate_ratios[task.task_id] or breakdown.bottleneck_work > breakdown.total_work
        assert 0 <= task.phase < task.period

        if task.is_hard():
            assert task.priority == task.task_id
            assert task.static_analysis is not None
            assert config.hard_per_task_load_range[0] <= target_loads[task.task_id] <= config.hard_per_task_load_range[1]
            assert task.deadline is not None
            assert critical_path <= task.deadline <= task.period
            recomputed_hard_actual_loads[task.task_id] = actual_loads[task.task_id]
            recomputed_hard_aggregate_ratios[task.task_id] = aggregate_ratios[task.task_id]
        else:
            assert task.priority is None
            assert task.deadline is None
            assert task.static_analysis is None
            assert config.soft_per_task_load_range[0] <= target_loads[task.task_id] <= config.soft_per_task_load_range[1]
            assert config.soft_max_active_jobs_range[0] <= task.max_active_jobs <= config.soft_max_active_jobs_range[1]
            recomputed_soft_actual_loads[task.task_id] = actual_loads[task.task_id]
            recomputed_soft_aggregate_ratios[task.task_id] = aggregate_ratios[task.task_id]

        for node in task.nodes.values():
            baseline_time = metadata.baseline_node_times[(task.task_id, node.node_id)]
            assert config.baseline_time_min_ms <= baseline_time <= config.baseline_time_max_ms
            if node.is_cpu():
                assert 1 <= node.execution_time <= config.baseline_time_max_ms
                assert node.reconfiguration_time == 0
                assert node.bitstream is None
                if task.is_hard():
                    assert node.mapped_resource in platform.cpu_ids()
                    recomputed_cpu_loads[node.mapped_resource] += node.execution_time / task.period
                else:
                    assert node.mapped_resource is None
                    soft_cpu_offered_load += node.execution_time / task.period
            else:
                lower_bound = max(1, ceil(config.fpga_execution_ratio_range[0] * baseline_time))
                upper_bound = max(1, baseline_time)
                assert lower_bound <= node.execution_time <= upper_bound
                assert config.reconfiguration_time_min_ms <= node.reconfiguration_time <= config.reconfiguration_time_max_ms
                assert node.bitstream not in fpga_bitstreams
                fpga_bitstreams.add(node.bitstream)
                assert node.bitstream.startswith(f"bs_t{task.task_id}_n{node.node_id}_")
                assert breakdown.rp_work[node.mapped_resource] >= node.occupancy_time()
                recomputed_rp_loads[node.mapped_resource] += node.occupancy_time() / task.period
                recomputed_rec_load += node.reconfiguration_time / task.period

    soft_fpga_task = task_set.soft_tasks()[0]
    fpga_node = soft_fpga_task.fpga_nodes()[0]
    job_a = Job.from_task(soft_fpga_task, job_id=1, release_time=soft_fpga_task.phase)
    job_b = Job.from_task(soft_fpga_task, job_id=2, release_time=soft_fpga_task.phase + soft_fpga_task.period)
    assert job_a.node_instances[fpga_node.node_id].node_type == fpga_node.node_type
    assert job_b.node_instances[fpga_node.node_id].node_type == fpga_node.node_type
    assert soft_fpga_task.nodes[fpga_node.node_id].bitstream == fpga_node.bitstream

    assert metadata.hard_actual_task_loads == recomputed_hard_actual_loads
    assert metadata.soft_actual_task_loads == recomputed_soft_actual_loads
    assert metadata.hard_aggregate_work_ratios == recomputed_hard_aggregate_ratios
    assert metadata.soft_aggregate_work_ratios == recomputed_soft_aggregate_ratios
    assert metadata.hard_actual_set_load == sum(recomputed_hard_actual_loads.values())
    assert metadata.soft_actual_set_load == sum(recomputed_soft_actual_loads.values())
    assert metadata.cpu_resource_loads == recomputed_cpu_loads
    assert metadata.rp_resource_loads == recomputed_rp_loads
    assert metadata.rec_resource_load == recomputed_rec_load
    assert metadata.soft_cpu_offered_load == soft_cpu_offered_load


def test_task_visualization_title_uses_aggregate_work_ratio_not_util() -> None:
    platform = _build_platform()
    workload = generate_experiment_mixed_task_set(config=_build_config(seed=123), platform=platform)

    figure, axis = plt.subplots()
    try:
        workload.task_set._draw_task(workload.task_set.tasks[0], axis)
        title = axis.get_title()
    finally:
        plt.close(figure)

    assert "aggregate_work_ratio=" in title
    assert "util=" not in title
