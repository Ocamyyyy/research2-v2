"""Tests for paper-level hard real-time path analysis."""

from __future__ import annotations

import pytest

from src.hard_rta import (
    HardRTAResult,
    PathAnalysisResult,
    RTAProgressKind,
    TaskRTAResult,
    analyze_hard_task,
    analyze_hard_task_set,
    compute_hp_interference,
    compute_hp_rec_blocking,
    compute_lp_blocking,
    compute_self_interference,
)
from src.model import Criticality, Node, NodeType, Task


def _make_node(
    *,
    task_id: int,
    node_id: int,
    node_type: NodeType,
    execution_time: int,
    reconfiguration_time: int = 0,
    mapped_resource: int | None = None,
    predecessors: set[int] | None = None,
    successors: set[int] | None = None,
    bitstream: str | None = None,
) -> Node:
    """Build one deterministic test node."""

    return Node(
        task_id=task_id,
        node_id=node_id,
        node_type=node_type,
        execution_time=execution_time,
        reconfiguration_time=reconfiguration_time,
        mapped_resource=mapped_resource,
        predecessors=set() if predecessors is None else set(predecessors),
        successors=set() if successors is None else set(successors),
        bitstream=bitstream,
    )


def _make_task(
    *,
    task_id: int,
    period: int,
    deadline: int,
    nodes: dict[int, Node],
) -> Task:
    """Build one hard task that satisfies task_id == priority."""

    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=period,
        deadline=deadline,
        priority=task_id,
        nodes=nodes,
    )
    task.validate_dag()
    return task


def test_task_methods_enumerate_paths_and_windows() -> None:
    """Verify RTA now consumes Task-owned path and window helpers."""

    task = _make_task(
        task_id=0,
        period=30,
        deadline=15,
        nodes={
            0: _make_node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0, successors={1, 2}),
            1: _make_node(task_id=0, node_id=1, node_type=NodeType.CPU, execution_time=3, mapped_resource=0, predecessors={0}, successors={3}),
            2: _make_node(task_id=0, node_id=2, node_type=NodeType.CPU, execution_time=4, mapped_resource=1, predecessors={0}, successors={3}),
            3: _make_node(task_id=0, node_id=3, node_type=NodeType.CPU, execution_time=5, mapped_resource=0, predecessors={1, 2}),
        },
    )

    assert task.enumerate_source_to_sink_paths() == [(0, 1, 3), (0, 2, 3)]
    assert task.compute_est() == {0: 0.0, 1: 2.0, 2: 2.0, 3: 6.0}
    assert task.compute_lb() == {0: 11.0, 1: 8.0, 2: 9.0, 3: 5.0}
    assert task.compute_lst() == {0: 4.0, 1: 7.0, 2: 6.0, 3: 10.0}


def test_task_methods_compute_path_length_and_resources() -> None:
    """Verify Task-owned path helpers keep the previous semantics unchanged."""

    task = _make_task(
        task_id=0,
        period=20,
        deadline=20,
        nodes={
            0: _make_node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0, successors={1}),
            1: _make_node(
                task_id=0,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=3,
                reconfiguration_time=4,
                mapped_resource=10,
                predecessors={0},
                bitstream="bs0",
            ),
        },
    )
    path = (0, 1)

    assert task.path_length(path) == 9.0
    assert task.path_resource_set(path) == frozenset({0, 10})
    assert task.path_fpga_resource_set(path) == frozenset({10})
    assert task.path_fpga_node_ids(path) == frozenset({1})


def test_compute_hp_interference_uses_only_path_resources() -> None:
    """Verify higher-priority interference is restricted to resources used by the path."""

    hp_task = _make_task(
        task_id=0,
        period=5,
        deadline=5,
        nodes={
            0: _make_node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0, successors={1}),
            1: _make_node(
                task_id=0,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=1,
                mapped_resource=10,
                predecessors={0},
                bitstream="hp_fpga",
                successors={2},
            ),
            2: _make_node(task_id=0, node_id=2, node_type=NodeType.CPU, execution_time=7, mapped_resource=1, predecessors={1}),
        },
    )
    analyzed_task = _make_task(
        task_id=1,
        period=20,
        deadline=10,
        nodes={
            0: _make_node(task_id=1, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=0, successors={1}),
            1: _make_node(
                task_id=1,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=1,
                mapped_resource=10,
                predecessors={0},
                bitstream="an_fpga",
            ),
        },
    )
    analyzed_task.build_static_analysis()

    interference = compute_hp_interference(
        analyzed_task=analyzed_task,
        path_analysis=analyzed_task.path_analysis(0),
        hard_tasks=[hp_task, analyzed_task],
        known_task_response_times={0: 4.0},
    )

    assert interference == 15.0


def test_compute_self_interference_counts_parallel_same_resource_nodes() -> None:
    """Verify parallel nodes on the same resource contribute self-interference."""

    task = _make_task(
        task_id=0,
        period=20,
        deadline=20,
        nodes={
            0: _make_node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=1, mapped_resource=0, successors={1, 2}),
            1: _make_node(task_id=0, node_id=1, node_type=NodeType.CPU, execution_time=3, mapped_resource=0, predecessors={0}, successors={3}),
            2: _make_node(task_id=0, node_id=2, node_type=NodeType.CPU, execution_time=2, mapped_resource=0, predecessors={0}, successors={3}),
            3: _make_node(task_id=0, node_id=3, node_type=NodeType.CPU, execution_time=1, mapped_resource=1, predecessors={1, 2}),
        },
    )
    task.build_static_analysis()

    assert compute_self_interference(task, task.path_analysis(0)) == 2.0


def test_compute_hp_rec_blocking_counts_only_off_path_rps() -> None:
    """Verify higher-priority Rec blocking excludes FPGA nodes on the path RP set."""

    hp_task = _make_task(
        task_id=0,
        period=10,
        deadline=10,
        nodes={
            0: _make_node(
                task_id=0,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=3,
                mapped_resource=11,
                bitstream="hp_a",
                successors={1},
            ),
            1: _make_node(
                task_id=0,
                node_id=1,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=4,
                mapped_resource=10,
                predecessors={0},
                bitstream="hp_b",
            ),
        },
    )
    analyzed_task = _make_task(
        task_id=1,
        period=20,
        deadline=10,
        nodes={
            0: _make_node(
                task_id=1,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=2,
                reconfiguration_time=1,
                mapped_resource=10,
                bitstream="an_fpga",
            ),
        },
    )
    analyzed_task.build_static_analysis()

    blocking = compute_hp_rec_blocking(
        analyzed_task=analyzed_task,
        path_analysis=analyzed_task.path_analysis(0),
        hard_tasks=[hp_task, analyzed_task],
        known_task_response_times={0: 5.0},
    )

    assert blocking == 6.0


def test_compute_lp_blocking_matches_simple_expected_value() -> None:
    """Verify the ILP returns the expected blocking in a simple deterministic case."""

    pytest.importorskip("scipy")

    analyzed_task = _make_task(
        task_id=0,
        period=20,
        deadline=10,
        nodes={
            0: _make_node(
                task_id=0,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=3,
                reconfiguration_time=2,
                mapped_resource=10,
                bitstream="an_fpga",
            ),
        },
    )
    low_priority_task = _make_task(
        task_id=1,
        period=100,
        deadline=10,
        nodes={
            0: _make_node(
                task_id=1,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=3,
                reconfiguration_time=2,
                mapped_resource=10,
                bitstream="lp_fpga",
            ),
        },
    )
    analyzed_task.build_static_analysis()
    low_priority_task.build_static_analysis()

    blocking = compute_lp_blocking(
        analyzed_task=analyzed_task,
        path_analysis=analyzed_task.path_analysis(0),
        hard_tasks=[analyzed_task, low_priority_task],
        known_task_response_times={},
    )

    assert blocking >= 0.0
    assert blocking == pytest.approx(5.0)


def test_analyze_hard_task_requires_static_analysis_cache() -> None:
    """Verify hard RTA fails clearly when static analysis has not been built."""

    task = _make_task(
        task_id=0,
        period=20,
        deadline=10,
        nodes={
            0: _make_node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0),
        },
    )

    with pytest.raises(ValueError, match="static analysis has not been built"):
        analyze_hard_task(task, [task], {})


def test_analyze_hard_task_set_emits_progress_events() -> None:
    """Verify optional hard RTA progress callbacks receive structured events."""

    higher_priority = _make_task(
        task_id=0,
        period=20,
        deadline=10,
        nodes={
            0: _make_node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0),
        },
    )
    analyzed_task = _make_task(
        task_id=1,
        period=30,
        deadline=12,
        nodes={
            0: _make_node(task_id=1, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0, successors={1}),
            1: _make_node(task_id=1, node_id=1, node_type=NodeType.CPU, execution_time=2, mapped_resource=1, predecessors={0}),
        },
    )
    higher_priority.build_static_analysis()
    analyzed_task.build_static_analysis()

    events = []
    result_without_callback = analyze_hard_task_set([higher_priority, analyzed_task])
    result_with_callback = analyze_hard_task_set(
        [higher_priority, analyzed_task],
        progress_callback=events.append,
        ilp_progress_interval_seconds=0.001,
    )

    assert result_without_callback.schedulable == result_with_callback.schedulable
    assert result_without_callback.task_results[1].delta_base == result_with_callback.task_results[1].delta_base

    event_kinds = [event.kind for event in events]
    assert RTAProgressKind.TASK_START in event_kinds
    assert RTAProgressKind.PATH_START in event_kinds
    assert RTAProgressKind.LP_ILP_START in event_kinds
    assert RTAProgressKind.LP_ILP_END in event_kinds
    assert RTAProgressKind.PATH_END in event_kinds
    assert RTAProgressKind.TASK_END in event_kinds

    path_end_events = [event for event in events if event.kind is RTAProgressKind.PATH_END]
    task_end_events = [event for event in events if event.kind is RTAProgressKind.TASK_END]
    lp_end_events = [event for event in events if event.kind is RTAProgressKind.LP_ILP_END]

    assert path_end_events
    assert task_end_events
    assert lp_end_events
    assert all(event.path_result is not None for event in path_end_events)
    assert all(event.task_result is not None for event in task_end_events)
    assert any(event.variable_count == 0 for event in lp_end_events)


def test_analyze_hard_task_set_returns_delta_base_by_path_id() -> None:
    """Verify integrated task-set analysis returns structured per-path slack."""

    higher_priority = _make_task(
        task_id=0,
        period=20,
        deadline=10,
        nodes={
            0: _make_node(task_id=0, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0),
        },
    )
    analyzed_task = _make_task(
        task_id=1,
        period=30,
        deadline=12,
        nodes={
            0: _make_node(task_id=1, node_id=0, node_type=NodeType.CPU, execution_time=2, mapped_resource=0, successors={1, 2}),
            1: _make_node(task_id=1, node_id=1, node_type=NodeType.CPU, execution_time=2, mapped_resource=1, predecessors={0}, successors={3}),
            2: _make_node(task_id=1, node_id=2, node_type=NodeType.CPU, execution_time=1, mapped_resource=2, predecessors={0}, successors={3}),
            3: _make_node(task_id=1, node_id=3, node_type=NodeType.CPU, execution_time=2, mapped_resource=1, predecessors={1, 2}),
        },
    )
    higher_priority.build_static_analysis()
    analyzed_task.build_static_analysis()

    result = analyze_hard_task_set([analyzed_task, higher_priority])

    assert isinstance(result, HardRTAResult)
    assert set(result.task_results) == {0, 1}

    for task_id, task_result in result.task_results.items():
        assert isinstance(task_result, TaskRTAResult)
        task = higher_priority if task_id == 0 else analyzed_task
        analysis = task.require_static_analysis()

        for path_id, path_result in task_result.path_results.items():
            assert isinstance(path_result, PathAnalysisResult)
            assert path_result.path_id == path_id
            assert path_result.path == analysis.paths[path_id].nodes
            assert task_result.delta_base[path_id] == pytest.approx(task_result.deadline - path_result.response_time)
