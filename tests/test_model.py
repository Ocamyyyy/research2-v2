"""Tests for basic task, node, DAG, static-analysis, and job data structures."""

import pytest

from src.model import (
    Criticality,
    Job,
    Node,
    NodeInstance,
    NodeType,
    PathStaticAnalysis,
    Task,
    TaskStaticAnalysis,
)


def _build_branching_task() -> Task:
    """Create a deterministic branching hard task used across model tests."""

    return Task(
        task_id=10,
        criticality=Criticality.HARD,
        period=20,
        deadline=15,
        priority=10,
        nodes={
            0: Node(
                task_id=10,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=2,
                mapped_resource=0,
                successors={1, 2},
            ),
            1: Node(
                task_id=10,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=3,
                bitstream="fft",
                mapped_resource=8,
                predecessors={0},
                successors={3},
            ),
            2: Node(
                task_id=10,
                node_id=2,
                node_type=NodeType.CPU,
                execution_time=4,
                mapped_resource=1,
                predecessors={0},
                successors={3},
            ),
            3: Node(
                task_id=10,
                node_id=3,
                node_type=NodeType.CPU,
                execution_time=5,
                mapped_resource=0,
                predecessors={1, 2},
            ),
        },
    )


def test_node_occupancy_time_for_cpu_and_fpga() -> None:
    """Verify CPU and FPGA nodes report the expected occupancy time."""

    cpu_node = Node(
        task_id=1,
        node_id=0,
        node_type=NodeType.CPU,
        execution_time=5,
        mapped_resource=0,
    )
    fpga_node = Node(
        task_id=1,
        node_id=1,
        node_type=NodeType.FPGA,
        execution_time=7,
        reconfiguration_time=3,
        bitstream="fft",
        mapped_resource=10,
    )

    assert cpu_node.is_cpu()
    assert not cpu_node.is_fpga()
    assert cpu_node.occupancy_time() == 5
    assert fpga_node.is_fpga()
    assert fpga_node.occupancy_time() == 10


def test_task_helpers_for_hard_and_soft_tasks() -> None:
    """Verify task helper methods for criticality and DAG roles."""

    source = Node(
        task_id=2,
        node_id=0,
        node_type=NodeType.CPU,
        execution_time=2,
        mapped_resource=0,
        successors={1},
    )
    sink = Node(
        task_id=2,
        node_id=1,
        node_type=NodeType.FPGA,
        execution_time=4,
        reconfiguration_time=1,
        bitstream=3,
        mapped_resource=8,
        predecessors={0},
    )

    hard_task = Task(
        task_id=2,
        criticality=Criticality.HARD,
        period=20,
        deadline=20,
        priority=1,
        nodes={0: source, 1: sink},
    )
    soft_task = Task(
        task_id=3,
        criticality=Criticality.SOFT,
        period=15,
        phase=2,
        max_active_jobs=4,
        nodes={0: source},
    )

    assert hard_task.is_hard()
    assert not hard_task.is_soft()
    assert soft_task.is_soft()
    assert [node.node_id for node in hard_task.cpu_nodes()] == [0]
    assert [node.node_id for node in hard_task.fpga_nodes()] == [1]
    assert [node.node_id for node in hard_task.source_nodes()] == [0]
    assert [node.node_id for node in hard_task.sink_nodes()] == [1]


def test_job_ready_nodes_and_completion_marking() -> None:
    """Verify job ready-node queries and node completion marking."""

    node_instances = {
        0: NodeInstance(
            task_id=5,
            job_id=0,
            node_id=0,
            criticality=Criticality.SOFT,
            node_type=NodeType.CPU,
            remaining_time=3,
        ),
        1: NodeInstance(
            task_id=5,
            job_id=0,
            node_id=1,
            criticality=Criticality.SOFT,
            node_type=NodeType.FPGA,
            remaining_time=8,
        ),
    }
    job = Job(
        task_id=5,
        job_id=0,
        criticality=Criticality.SOFT,
        release_time=10,
        absolute_deadline=None,
        node_instances=node_instances,
        remaining_pred_count={0: 0, 1: 1},
    )

    assert job.ready_node_ids() == [0]
    assert not job.is_complete()

    job.mark_node_completed(0)

    assert job.completed_node_count == 1
    assert job.node_instances[0].completed is True
    assert job.node_instances[0].remaining_time == 0


def test_task_dag_helper_methods() -> None:
    """Verify structural DAG helper methods on a branching graph."""

    task = _build_branching_task()

    assert task.source_node_ids() == [0]
    assert task.sink_node_ids() == [3]
    assert task.predecessor_count(0) == 0
    assert task.predecessor_count(1) == 1
    assert task.predecessor_count(2) == 1
    assert task.predecessor_ids(1) == {0}
    assert task.successor_ids(1) == {3}
    assert task.edge_set() == {(0, 1), (0, 2), (1, 3), (2, 3)}
    assert task.topological_order() == [0, 1, 2, 3]
    task.validate_dag()


def test_task_path_helpers_and_deadline_windows() -> None:
    """Verify Task-owned path helpers and EST/LB/LST/window calculations."""

    task = _build_branching_task()
    paths = task.enumerate_source_to_sink_paths()

    assert paths == [(0, 1, 3), (0, 2, 3)]
    assert task.path_length(paths[0]) == 12.0
    assert task.path_resource_set(paths[0]) == frozenset({0, 8})
    assert task.path_fpga_resource_set(paths[0]) == frozenset({8})
    assert task.path_fpga_node_ids(paths[0]) == frozenset({1})
    assert task.compute_est() == {0: 0.0, 1: 2.0, 2: 2.0, 3: 7.0}
    assert task.compute_lb() == {0: 12.0, 1: 10.0, 2: 9.0, 3: 5.0}
    assert task.compute_lst() == {0: 3.0, 1: 5.0, 2: 6.0, 3: 10.0}

    windows = task.compute_node_windows()
    assert windows[1].est == 2.0
    assert windows[1].lst == 5.0
    assert windows[1].occupancy_start == 2.0
    assert windows[1].occupancy_end == 10.0
    assert windows[1].rec_start == 2.0
    assert windows[1].rec_end == 8.0
    assert windows[2].rec_start is None
    assert windows[2].rec_end is None


def test_build_static_analysis_builds_stable_path_cache() -> None:
    """Verify per-task static analysis caching and stable path-id assignment."""

    task = _build_branching_task()
    analysis = task.build_static_analysis()

    assert task.static_analysis is analysis
    assert isinstance(analysis, TaskStaticAnalysis)
    assert list(analysis.paths) == [0, 1]

    for path_id, path_analysis in analysis.paths.items():
        assert isinstance(path_analysis, PathStaticAnalysis)
        assert path_analysis.path_id == path_id

    assert analysis.paths[0].nodes == (0, 1, 3)
    assert analysis.paths[1].nodes == (0, 2, 3)
    assert analysis.paths[0].resources == frozenset({0, 8})
    assert analysis.paths[0].fpga_resources == frozenset({8})
    assert analysis.paths[0].fpga_nodes == frozenset({1})
    assert set(analysis.est) == set(task.nodes)
    assert set(analysis.lb) == set(task.nodes)
    assert set(analysis.lst) == set(task.nodes)
    assert set(analysis.node_windows) == set(task.nodes)

    second_analysis = task.build_static_analysis()
    assert list(second_analysis.paths) == [0, 1]
    assert second_analysis.paths[0].nodes == (0, 1, 3)
    assert second_analysis.paths[1].nodes == (0, 2, 3)


def test_require_static_analysis_raises_before_build() -> None:
    """Verify static-analysis cache access fails clearly before build."""

    task = _build_branching_task()

    with pytest.raises(ValueError, match="static analysis has not been built"):
        task.require_static_analysis()


def test_job_from_task_creates_hard_job_with_independent_path_slack() -> None:
    """Verify hard-job creation from a task template."""

    task = Task(
        task_id=11,
        criticality=Criticality.HARD,
        period=20,
        deadline=10,
        priority=2,
        nodes={
            0: Node(task_id=11, node_id=0, node_type=NodeType.CPU, execution_time=1, successors={1}),
            1: Node(
                task_id=11,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=5,
                bitstream=7,
                mapped_resource=9,
                predecessors={0},
                successors={2},
            ),
            2: Node(
                task_id=11,
                node_id=2,
                node_type=NodeType.CPU,
                execution_time=3,
                predecessors={1},
            ),
        },
    )
    path_slack_template = {0: 3.0}

    job = Job.from_task(task=task, job_id=1, release_time=5, path_slack_template=path_slack_template)

    assert job.absolute_deadline == 15
    assert job.remaining_pred_count == {0: 0, 1: 1, 2: 1}
    assert job.ready_node_ids() == [0]
    assert job.path_slack == {0: 3.0}
    assert job.node_instances[1].remaining_time == 2

    job.path_slack[0] = 1.0

    assert path_slack_template == {0: 3.0}


def test_job_from_task_creates_soft_job_without_deadline_or_slack() -> None:
    """Verify soft-job creation from a task template."""

    task = Task(
        task_id=12,
        criticality=Criticality.SOFT,
        period=15,
        phase=0,
        max_active_jobs=2,
        nodes={
            0: Node(task_id=12, node_id=0, node_type=NodeType.CPU, execution_time=4, successors={1}),
            1: Node(
                task_id=12,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=6,
                bitstream="classify",
                mapped_resource=10,
                predecessors={0},
            ),
        },
    )

    job = Job.from_task(task=task, job_id=0, release_time=7)

    assert job.absolute_deadline is None
    assert job.ready_node_ids() == [0]
    assert job.path_slack == {}


def test_validate_dag_detects_invalid_edge_reference() -> None:
    """Verify DAG validation rejects missing node references."""

    task = Task(
        task_id=13,
        criticality=Criticality.HARD,
        period=20,
        deadline=10,
        priority=1,
        nodes={
            0: Node(task_id=13, node_id=0, node_type=NodeType.CPU, execution_time=1, successors={1}),
        },
    )

    with pytest.raises(ValueError):
        task.validate_dag()


def test_validate_dag_detects_cycle() -> None:
    """Verify DAG validation rejects cyclic graphs."""

    task = Task(
        task_id=14,
        criticality=Criticality.SOFT,
        period=10,
        nodes={
            0: Node(
                task_id=14,
                node_id=0,
                node_type=NodeType.CPU,
                execution_time=1,
                predecessors={1},
                successors={1},
            ),
            1: Node(
                task_id=14,
                node_id=1,
                node_type=NodeType.CPU,
                execution_time=1,
                predecessors={0},
                successors={0},
            ),
        },
    )

    with pytest.raises(ValueError):
        task.validate_dag()
