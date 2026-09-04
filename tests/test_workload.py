"""Tests for hard/soft task-set generation and visualization utilities."""

import random

import matplotlib

matplotlib.use("Agg")

import pytest

from src.hard_rta import analyze_hard_task_set
from src.model import Criticality, Task
from src.platform import Platform, Resource, ResourceType
from src.workload import (
    HardTaskSetConfig,
    SoftTaskSetConfig,
    TaskSet,
    generate_random_hard_task_set,
    generate_random_mixed_task_set,
    generate_random_soft_task_set,
    generate_single_source_sink_dag,
    map_hard_nodes_load_balanced,
    map_mixed_nodes_load_balanced,
    split_positive_integer,
)


def _build_platform() -> Platform:
    """Create a small platform for workload tests."""

    return Platform(
        cpus={
            0: Resource(resource_id=0, resource_type=ResourceType.CPU),
            1: Resource(resource_id=1, resource_type=ResourceType.CPU),
        },
        rps={
            10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP),
            11: Resource(resource_id=11, resource_type=ResourceType.FPGA_RP),
        },
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: None, 11: None},
    )


def _build_config(seed: int = 123) -> HardTaskSetConfig:
    """Create a compact deterministic hard-task-set config."""

    return HardTaskSetConfig(
        task_count=3,
        node_count_range=(4, 6),
        period_range=(20, 30),
        deadline_ratio_range=(0.6, 0.9),
        node_load_ratio_range=(0.5, 0.8),
        fpga_node_ratio=0.4,
        reconfiguration_ratio_range=(0.0, 1.0),
        edge_probability=0.35,
        seed=seed,
    )


def _build_soft_config(seed: int = 456) -> SoftTaskSetConfig:
    """Create a compact deterministic soft-task-set config."""

    return SoftTaskSetConfig(
        task_count=2,
        node_count_range=(4, 6),
        period_range=(15, 25),
        node_load_ratio_range=(0.4, 0.7),
        fpga_node_ratio=0.5,
        reconfiguration_ratio_range=(0.0, 1.0),
        edge_probability=0.3,
        max_active_jobs_range=(1, 3),
        seed=seed,
    )


def test_split_positive_integer() -> None:
    """Verify positive integer splitting behavior."""

    values = split_positive_integer(total=12, parts=4, rng=random.Random(1))

    assert len(values) == 4
    assert sum(values) == 12
    assert all(value >= 1 for value in values)

    with pytest.raises(ValueError):
        split_positive_integer(total=3, parts=4, rng=random.Random(1))


def test_generate_single_source_sink_dag() -> None:
    """Verify generated DAG structure and validity."""

    nodes = generate_single_source_sink_dag(task_id=0, node_count=6, edge_probability=0.5, rng=random.Random(7))
    task = Task(
        task_id=0,
        criticality=Criticality.HARD,
        period=10,
        deadline=10,
        priority=0,
        nodes=nodes,
    )

    assert task.source_node_ids() == [0]
    assert task.sink_node_ids() == [5]
    assert all(source_id < target_id for source_id, target_id in task.edge_set())
    task.validate_dag()

    topo_order = task.topological_order()

    assert sorted(topo_order) == list(range(6))
    assert topo_order.index(0) == 0
    assert topo_order[-1] == 5


def test_generate_random_hard_task_set() -> None:
    """Verify generated hard-task attributes and mapping results."""

    platform = _build_platform()
    config = _build_config(seed=55)

    task_set = generate_random_hard_task_set(config=config, platform=platform)

    assert isinstance(task_set, TaskSet)
    assert len(task_set) == config.task_count
    assert [task.task_id for task in task_set.tasks] == [0, 1, 2]
    assert [task.priority for task in task_set.tasks] == [0, 1, 2]
    assert all(task.is_hard() for task in task_set.tasks)

    for task in task_set.tasks:
        assert config.period_range[0] <= task.period <= config.period_range[1]
        assert task.deadline is not None
        assert round(config.deadline_ratio_range[0] * task.period) <= task.deadline or task.deadline == 1
        assert task.deadline <= round(config.deadline_ratio_range[1] * task.period) or task.deadline == 1
        assert task.priority is not None
        assert task.task_id == task.priority
        assert 0 <= task.phase <= task.deadline
        assert task.max_active_jobs is None
        assert task.source_node_ids() == [0]
        assert task.sink_node_ids() == [max(task.nodes)]
        task.validate_dag()
        analysis = task.require_static_analysis()

        assert analysis is task.static_analysis
        assert list(analysis.paths) == list(range(len(analysis.paths)))
        assert set(analysis.est) == set(task.nodes)
        assert set(analysis.lb) == set(task.nodes)
        assert set(analysis.lst) == set(task.nodes)
        assert set(analysis.node_windows) == set(task.nodes)

        for node in task.nodes.values():
            assert node.task_id == task.task_id
            assert node.execution_time >= 1
            assert node.mapped_resource is not None
            if node.is_cpu():
                assert node.reconfiguration_time == 0
            else:
                assert node.bitstream is not None
                assert f"bs_t{task.task_id}_n{node.node_id}_" in str(node.bitstream)

        for path_analysis in analysis.paths.values():
            assert path_analysis.nodes[0] in task.source_node_ids()
            assert path_analysis.nodes[-1] in task.sink_node_ids()
            for predecessor_id, successor_id in zip(path_analysis.nodes, path_analysis.nodes[1:]):
                assert successor_id in task.successor_ids(predecessor_id)
            assert None not in path_analysis.resources


def test_generate_random_hard_task_set_supports_explicit_phase_values() -> None:
    """Verify callers can provide an explicit phase list per generated task."""

    platform = _build_platform()
    config = _build_config(seed=55)
    config.phase_values = [1, 2, 3]

    task_set = generate_random_hard_task_set(config=config, platform=platform)

    assert [task.phase for task in task_set.tasks] == [1, 2, 3]


def test_generate_random_soft_task_set() -> None:
    """Verify generated soft-task attributes and unmapped CPU semantics."""

    config = _build_soft_config(seed=66)

    task_set = generate_random_soft_task_set(config=config, hard_task_count=3)

    assert isinstance(task_set, TaskSet)
    assert len(task_set.tasks) == config.task_count
    assert [task.task_id for task in task_set.tasks] == [3, 4]
    assert all(task.is_soft() for task in task_set.tasks)

    for task in task_set.tasks:
        assert task.criticality is Criticality.SOFT
        assert task.deadline is None
        assert task.priority is None
        assert task.max_active_jobs is not None
        assert config.max_active_jobs_range[0] <= task.max_active_jobs <= config.max_active_jobs_range[1]
        assert 0 <= task.phase < task.period
        assert task.static_analysis is None
        assert task.source_node_ids() == [0]
        assert task.sink_node_ids() == [max(task.nodes)]
        task.validate_dag()

        for node in task.nodes.values():
            assert node.task_id == task.task_id
            assert node.execution_time >= 1
            if node.is_cpu():
                assert node.reconfiguration_time == 0
                assert node.bitstream is None
                assert node.mapped_resource is None
            else:
                assert node.bitstream is not None
                assert node.mapped_resource is None


def test_generate_random_soft_task_set_supports_explicit_phase_values() -> None:
    """Verify callers can provide an explicit phase list per soft task."""

    config = _build_soft_config(seed=77)
    config.phase_values = [1, 2]

    task_set = generate_random_soft_task_set(config=config, hard_task_count=5)

    assert [task.phase for task in task_set.tasks] == [1, 2]


def test_generate_random_soft_task_set_rejects_invalid_phase_values() -> None:
    """Verify explicit soft phase inputs are validated before or during generation."""

    config = _build_soft_config(seed=88)
    config.phase_values = [1]
    with pytest.raises(ValueError, match="phase_values length must equal task_count"):
        generate_random_soft_task_set(config=config)

    config = _build_soft_config(seed=88)
    config.phase_values = [-1, 0]
    with pytest.raises(ValueError, match="phase_values entries must be non-negative"):
        generate_random_soft_task_set(config=config)

    config = _build_soft_config(seed=88)
    config.phase_values = [999, 0]
    with pytest.raises(ValueError, match="must satisfy 0 <= phase < period"):
        generate_random_soft_task_set(config=config)


def test_generate_random_hard_task_set_rejects_invalid_phase_values() -> None:
    """Verify explicit phase inputs are validated before or during generation."""

    platform = _build_platform()

    config = _build_config(seed=55)
    config.phase_values = [1, 2]
    with pytest.raises(ValueError, match="phase_values length must equal task_count"):
        generate_random_hard_task_set(config=config, platform=platform)

    config = _build_config(seed=55)
    config.phase_values = [-1, 0, 1]
    with pytest.raises(ValueError, match="phase_values entries must be non-negative"):
        generate_random_hard_task_set(config=config, platform=platform)

    config = _build_config(seed=55)
    config.phase_values = [1000, 0, 0]
    with pytest.raises(ValueError, match="must satisfy 0 <= phase <= deadline"):
        generate_random_hard_task_set(config=config, platform=platform)


def test_map_hard_nodes_load_balanced_returns_expected_loads() -> None:
    """Verify hard-node mapping assigns correct resources and load accumulation."""

    platform = _build_platform()
    task_set = generate_random_hard_task_set(config=_build_config(seed=11), platform=platform)

    for task in task_set.tasks:
        for node in task.nodes.values():
            node.mapped_resource = None

    loads = map_hard_nodes_load_balanced(tasks=task_set.tasks, platform=platform)

    assert isinstance(loads, dict)
    assert all(load_value >= 0.0 for load_value in loads.values())

    expected_loads = {resource_id: 0.0 for resource_id in platform.cpu_ids() + platform.rp_ids()}
    for task in sorted(task_set.tasks, key=lambda current_task: current_task.priority):
        for node_id in task.topological_order():
            node = task.nodes[node_id]
            assert node.mapped_resource is not None
            if node.is_cpu():
                assert node.mapped_resource in platform.cpu_ids()
            else:
                assert node.mapped_resource in platform.rp_ids()
            expected_loads[node.mapped_resource] += node.occupancy_time() / task.period

    assert loads == expected_loads


def test_generate_random_mixed_task_set() -> None:
    """Verify mixed generation preserves hard semantics and maps only soft FPGA nodes."""

    platform = _build_platform()
    hard_config = _build_config(seed=90)
    soft_config = _build_soft_config(seed=91)

    task_set = generate_random_mixed_task_set(
        hard_config=hard_config,
        soft_config=soft_config,
        platform=platform,
        hard_priority_generate="EDF",
    )

    hard_tasks = task_set.hard_tasks()
    soft_tasks = task_set.soft_tasks()

    assert len(hard_tasks) == hard_config.task_count
    assert len(soft_tasks) == soft_config.task_count
    assert [task.task_id for task in task_set.tasks] == list(range(len(task_set.tasks)))
    assert [task.priority for task in hard_tasks] == list(range(len(hard_tasks)))
    assert [task.task_id for task in soft_tasks] == list(range(len(hard_tasks), len(task_set.tasks)))

    for task in hard_tasks:
        assert task.task_id == task.priority
        assert task.deadline is not None
        assert task.static_analysis is not None
        for node in task.nodes.values():
            assert node.mapped_resource is not None

    for task in soft_tasks:
        assert task.deadline is None
        assert task.priority is None
        assert task.static_analysis is None
        for node in task.nodes.values():
            if node.is_cpu():
                assert node.mapped_resource is None
            else:
                assert node.mapped_resource in platform.rp_ids()


def test_mixed_task_set_is_reproducible_with_seed() -> None:
    """Verify mixed generation is deterministic under fixed hard/soft seeds."""

    platform = _build_platform()
    hard_config = _build_config(seed=120)
    soft_config = _build_soft_config(seed=121)

    task_set_a = generate_random_mixed_task_set(hard_config=hard_config, soft_config=soft_config, platform=platform)
    task_set_b = generate_random_mixed_task_set(hard_config=hard_config, soft_config=soft_config, platform=platform)

    for task_a, task_b in zip(task_set_a.tasks, task_set_b.tasks, strict=True):
        assert task_a.task_id == task_b.task_id
        assert task_a.criticality == task_b.criticality
        assert task_a.period == task_b.period
        assert task_a.deadline == task_b.deadline
        assert task_a.phase == task_b.phase
        assert task_a.priority == task_b.priority
        assert task_a.max_active_jobs == task_b.max_active_jobs
        for node_id in sorted(task_a.nodes):
            node_a = task_a.nodes[node_id]
            node_b = task_b.nodes[node_id]
            assert node_a.node_type == node_b.node_type
            assert node_a.execution_time == node_b.execution_time
            assert node_a.reconfiguration_time == node_b.reconfiguration_time
            assert node_a.bitstream == node_b.bitstream
            assert node_a.predecessors == node_b.predecessors
            assert node_a.successors == node_b.successors
            assert node_a.mapped_resource == node_b.mapped_resource


def test_mixed_task_set_keeps_hard_rta_scope_on_hard_tasks_only() -> None:
    """Verify hard RTA still runs on hard tasks only after mixed generation."""

    platform = _build_platform()
    hard_config = _build_config(seed=130)
    hard_config.task_count = 2
    hard_config.node_count_range = (2, 2)
    hard_config.period_range = (20, 20)
    hard_config.deadline_ratio_range = (1.0, 1.0)
    hard_config.node_load_ratio_range = (0.1, 0.1)
    hard_config.fpga_node_ratio = 0.0
    hard_config.edge_probability = 0.0

    soft_config = _build_soft_config(seed=131)
    soft_config.task_count = 1
    soft_config.node_count_range = (2, 2)
    soft_config.period_range = (10, 10)
    soft_config.node_load_ratio_range = (0.2, 0.2)
    soft_config.fpga_node_ratio = 1.0
    soft_config.edge_probability = 0.0
    soft_config.max_active_jobs_range = (2, 2)

    task_set = generate_random_mixed_task_set(hard_config=hard_config, soft_config=soft_config, platform=platform)
    result = analyze_hard_task_set(task_set.hard_tasks())

    assert set(result.task_results) == {0, 1}
    assert all(task.is_hard() for task in task_set.hard_tasks())
    assert all(task.is_soft() for task in task_set.soft_tasks())


def test_map_mixed_nodes_load_balanced_reuses_existing_hard_mapping() -> None:
    """Verify mixed mapping does not remap hard nodes that are already mapped."""

    platform = _build_platform()
    hard_task_set = generate_random_hard_task_set(config=_build_config(seed=140), platform=platform)
    soft_task_set = generate_random_soft_task_set(config=_build_soft_config(seed=141), hard_task_count=len(hard_task_set))

    hard_mapping_before = {
        (task.task_id, node.node_id): node.mapped_resource
        for task in hard_task_set.tasks
        for node in task.nodes.values()
    }

    map_mixed_nodes_load_balanced(
        hard_tasks=hard_task_set.hard_tasks(),
        soft_tasks=soft_task_set.soft_tasks(),
        platform=platform,
        rng=random.Random(141),
    )

    hard_mapping_after = {
        (task.task_id, node.node_id): node.mapped_resource
        for task in hard_task_set.tasks
        for node in task.nodes.values()
    }
    assert hard_mapping_after == hard_mapping_before


def test_random_hard_task_set_is_reproducible_with_seed() -> None:
    """Verify deterministic generation under a fixed seed."""

    platform = _build_platform()
    config = _build_config(seed=999)

    task_set_a = generate_random_hard_task_set(config=config, platform=platform)
    task_set_b = generate_random_hard_task_set(config=config, platform=platform)

    for task_a, task_b in zip(task_set_a.tasks, task_set_b.tasks, strict=True):
        assert task_a.task_id == task_b.task_id
        assert task_a.period == task_b.period
        assert task_a.deadline == task_b.deadline
        assert task_a.phase == task_b.phase
        assert task_a.priority == task_b.priority
        assert task_a.task_id == task_a.priority == task_b.task_id == task_b.priority

        for node_id in sorted(task_a.nodes):
            node_a = task_a.nodes[node_id]
            node_b = task_b.nodes[node_id]
            assert node_a.task_id == task_a.task_id
            assert node_b.task_id == task_b.task_id
            assert node_a.node_type == node_b.node_type
            assert node_a.execution_time == node_b.execution_time
            assert node_a.reconfiguration_time == node_b.reconfiguration_time
            assert node_a.bitstream == node_b.bitstream
            assert node_a.predecessors == node_b.predecessors
            assert node_a.successors == node_b.successors
            assert node_a.mapped_resource == node_b.mapped_resource

        analysis_a = task_a.require_static_analysis()
        analysis_b = task_b.require_static_analysis()
        assert list(analysis_a.paths) == list(analysis_b.paths)
        assert analysis_a.est == analysis_b.est
        assert analysis_a.lb == analysis_b.lb
        assert analysis_a.lst == analysis_b.lst
        assert analysis_a.node_windows == analysis_b.node_windows

        for path_id in analysis_a.paths:
            assert analysis_a.paths[path_id] == analysis_b.paths[path_id]


def test_generate_random_hard_task_set_supports_edf_priority_order() -> None:
    """Verify EDF priority generation orders tasks by nondecreasing deadline."""

    platform = _build_platform()
    task_set = generate_random_hard_task_set(
        config=_build_config(seed=321),
        platform=platform,
        priority_generate="EDF",
    )

    deadlines = [task.deadline for task in task_set.tasks]
    assert deadlines == sorted(deadlines)
    assert [task.task_id for task in task_set.tasks] == [0, 1, 2]
    assert [task.priority for task in task_set.tasks] == [0, 1, 2]
    assert all(0 <= task.phase <= task.deadline for task in task_set.tasks if task.deadline is not None)


def test_random_hard_task_set_phase_changes_with_seed() -> None:
    """Verify hard-task phases are reproducible per seed and can differ across seeds."""

    platform = _build_platform()
    task_set_a = generate_random_hard_task_set(config=_build_config(seed=100), platform=platform)
    task_set_b = generate_random_hard_task_set(config=_build_config(seed=101), platform=platform)

    phases_a = [task.phase for task in task_set_a.tasks]
    phases_b = [task.phase for task in task_set_b.tasks]

    assert len(phases_a) == len(phases_b) == 3
    assert phases_a != phases_b


def test_hard_task_phase_is_preserved_under_priority_reordering_modes() -> None:
    """Verify phase remains valid after EDF and random priority renumbering."""

    platform = _build_platform()
    random_task_set = generate_random_hard_task_set(
        config=_build_config(seed=333),
        platform=platform,
        priority_generate=None,
    )
    edf_task_set = generate_random_hard_task_set(
        config=_build_config(seed=333),
        platform=platform,
        priority_generate="EDF",
    )

    for task_set in (random_task_set, edf_task_set):
        assert [task.task_id for task in task_set.tasks] == [0, 1, 2]
        for task in task_set.tasks:
            assert task.task_id == task.priority
            assert task.deadline is not None
            assert 0 <= task.phase <= task.deadline


def test_visualize_task_set_writes_png_files(tmp_path) -> None:
    """Verify task-set visualization saves one DAG image per task."""

    platform = _build_platform()
    task_set = generate_random_hard_task_set(config=_build_config(seed=77), platform=platform)

    task_set.visualize(output_dir=tmp_path, show=False)

    png_files = sorted(tmp_path.glob("task_*_dag.png"))

    assert len(png_files) == len(task_set.tasks)
