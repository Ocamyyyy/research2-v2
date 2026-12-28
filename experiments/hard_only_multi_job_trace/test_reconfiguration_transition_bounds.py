"""Independent validation of transition-conservation reconfiguration bounds."""

from __future__ import annotations

from pathlib import Path
from time import perf_counter

import pytest

from experiments.hard_only_multi_job_trace.periodicity_energy_2H import (
    PowerParameters,
    PowerProfile,
    build_counterexample_tasks,
    load_power_parameters,
)
from experiments.hard_only_multi_job_trace.reconfiguration_transition_bounds import (
    ReconfigurationEventType,
    _is_nested_interval,
    build_event_types_by_rp,
    calculate_transition_refined_bounds,
    solve_rp_transition_bound,
)
from src.hard_rta import analyze_hard_task_set
from src.model import Criticality, Node, NodeType, Task


DIRECTORY = Path(__file__).resolve().parent
COUNTEREXAMPLE_POWER = DIRECTORY / "periodicity_energy_2H_power.json"


def test_interval_nesting_tolerates_roundoff_but_rejects_real_escape():
    old = 18.21978653161349
    rounded_lp = 18.219786531613494
    assert _is_nested_interval(old, old, rounded_lp, rounded_lp, 1e-8)
    assert not _is_nested_interval(old, old, old, old + 1e-4, 1e-8)
    assert not _is_nested_interval(old, old, old - 1e-4, old, 1e-8)


def _task(
    task_id: int,
    *,
    period: int,
    reconfiguration: int,
    execution: int = 1,
    resource: int = 10,
    bitstream: str | None = None,
) -> Task:
    task = Task(
        task_id=task_id,
        criticality=Criticality.HARD,
        period=period,
        deadline=period,
        phase=0,
        priority=task_id,
        nodes={
            0: Node(
                task_id=task_id,
                node_id=0,
                node_type=NodeType.FPGA,
                execution_time=execution,
                reconfiguration_time=reconfiguration,
                mapped_resource=resource,
                bitstream=bitstream or f"profile-{task_id}",
            )
        },
    )
    task.validate_dag()
    return task


def _power(
    idle_by_task: dict[int, float],
    *,
    rp_ids: tuple[int, ...] = (10,),
    dynamic_by_task: dict[int, float] | None = None,
) -> PowerParameters:
    dynamic_by_task = dynamic_by_task or {}
    return PowerParameters(
        profiles={
            f"{task_id}:0": PowerProfile(
                idle_power_mw=idle,
                dynamic_power_mw=dynamic_by_task.get(task_id, 0.0),
            )
            for task_id, idle in idle_by_task.items()
        },
        initial_rp_states={rp_id: None for rp_id in rp_ids},
        unconfigured_idle_power_mw=0.5,
    )


def _marginals(matrix: tuple[tuple[float, ...], ...]) -> tuple[list[float], list[float]]:
    rows = [sum(row) for row in matrix]
    columns = [sum(matrix[row][column] for row in range(len(matrix))) for column in range(len(matrix))]
    return rows, columns


def _transition_power(
    events: tuple[ReconfigurationEventType, ...],
    matrix: tuple[tuple[float, ...], ...],
) -> float:
    return sum(
        matrix[u][v]
        * 0.5
        * events[v].reconfiguration_time_ms
        * (events[u].idle_power_mw + events[v].idle_power_mw)
        for u in range(len(events))
        for v in range(len(events))
    )


def test_t1_two_node_manual_bounds_and_flow_conservation() -> None:
    tasks = (
        _task(0, period=10, reconfiguration=1),
        _task(1, period=10, reconfiguration=3),
    )
    result = calculate_transition_refined_bounds(tasks, _power({0: 10.0, 1: 30.0}))
    rp = result.rp_transition_bounds[0]

    assert (result.rec_old_lower_mw, result.rec_old_upper_mw) == pytest.approx((7.0, 11.0))
    assert (rp.lower_mw, rp.upper_mw) == pytest.approx((8.0, 10.0))
    assert (rp.variable_count, rp.equality_constraint_count, rp.independent_constraint_rank) == (4, 4, 3)
    for matrix in (rp.min_transition_frequencies, rp.max_transition_frequencies):
        rows, columns = _marginals(matrix)
        assert rows == pytest.approx([0.1, 0.1])
        assert columns == pytest.approx([0.1, 0.1])
    assert _transition_power(rp.events, rp.min_transition_frequencies) == pytest.approx(8.0)
    assert _transition_power(rp.events, rp.max_transition_frequencies) == pytest.approx(10.0)


def test_t2_heterogeneous_durations_identity_self_empty_and_multiple_rps() -> None:
    tasks = (
        _task(0, period=10, reconfiguration=1, resource=10, bitstream="shared"),
        _task(1, period=20, reconfiguration=4, resource=10, bitstream="shared"),
        _task(2, period=40, reconfiguration=2, resource=10, bitstream="other"),
        _task(3, period=25, reconfiguration=3, resource=11, bitstream="solo"),
    )
    power = _power({0: 10.0, 1: 20.0, 2: 40.0, 3: 15.0}, rp_ids=(10, 11, 12))
    events = build_event_types_by_rp(tasks, power)
    assert [event.identity for event in events[10]] == ["0:0", "1:0", "2:0"]
    assert events[10][0].target_profile == events[10][1].target_profile == "shared"
    assert [event.reconfiguration_time_ms for event in events[10]] == [1.0, 4.0, 2.0]

    result = calculate_transition_refined_bounds(tasks, power)
    by_rp = {item.resource_id: item for item in result.rp_transition_bounds}
    assert by_rp[10].variable_count == 9
    assert by_rp[11].lower_mw == pytest.approx(by_rp[11].upper_mw)
    assert by_rp[11].min_transition_frequencies[0][0] == pytest.approx(0.04)
    assert by_rp[12].lower_mw == by_rp[12].upper_mw == 0.0
    assert by_rp[12].min_status == "empty_rp_exact_zero"

    # A concrete feasible long-run flow, including A->A and C->C, must be covered.
    flow = (
        (0.05, 0.05, 0.0),
        (0.05, 0.0, 0.0),
        (0.0, 0.0, 0.025),
    )
    actual = _transition_power(by_rp[10].events, flow)
    assert by_rp[10].lower_mw <= actual <= by_rp[10].upper_mw


def test_t2_equal_reconfiguration_duration_has_exact_closed_form() -> None:
    tasks = tuple(
        _task(task_id, period=period, reconfiguration=2)
        for task_id, period in enumerate((10, 20, 40))
    )
    power = _power({0: 10.0, 1: 20.0, 2: 40.0})
    rp = calculate_transition_refined_bounds(tasks, power).rp_transition_bounds[0]
    truth = 2.0 * (10.0 / 10.0 + 20.0 / 20.0 + 40.0 / 40.0)
    assert rp.lower_mw == pytest.approx(truth)
    assert rp.upper_mw == pytest.approx(truth)


def test_t3_verified_2h_reconfiguration_and_total_are_covered() -> None:
    result = calculate_transition_refined_bounds(
        build_counterexample_tasks(), load_power_parameters(COUNTEREXAMPLE_POWER)
    )
    assert (result.rec_old_lower_mw, result.rec_old_upper_mw) == pytest.approx(
        (15.75, 16.416666666666668)
    )
    assert (result.rec_lp_lower_mw, result.rec_lp_upper_mw) == pytest.approx(
        (16.0, 16.083333333333332)
    )
    assert result.rec_lp_lower_mw <= 16.083333333333332 <= result.rec_lp_upper_mw + 1e-9
    assert result.rec_lp_width_mw <= result.rec_old_width_mw
    assert (result.total_refined_lower_mw, result.total_refined_upper_mw) == pytest.approx(
        (92.33333333333333, 93.58333333333333)
    )
    assert result.total_refined_lower_mw <= 92.5 <= result.total_refined_upper_mw
    assert result.rec_width_reduction_ratio == pytest.approx(0.875)
    assert result.total_width_reduction_ratio == pytest.approx(7.0 / 22.0)


def test_t4_large_hyperperiod_uses_only_four_lp_variables() -> None:
    tasks = (
        _task(0, period=10007, reconfiguration=1),
        _task(1, period=10009, reconfiguration=5),
    )
    power = _power({0: 10.0, 1: 50.0})
    started = perf_counter()
    result = calculate_transition_refined_bounds(tasks, power)
    elapsed = perf_counter() - started
    rp = result.rp_transition_bounds[0]

    assert 10007 * 10009 == 100160063
    assert result.old_bounds.expanded_job_count == 0
    assert (rp.variable_count, rp.equality_constraint_count, rp.independent_constraint_rank) == (4, 4, 3)
    assert elapsed < 5.0


def _mapped_candidate(mapping: tuple[int, ...]) -> tuple[Task, ...]:
    specs = (
        (10, 1, 1),
        (15, 2, 1),
        (20, 3, 1),
    )
    tasks = tuple(
        _task(
            task_id,
            period=period,
            reconfiguration=reconfiguration,
            execution=execution,
            resource=mapping[task_id],
        )
        for task_id, (period, reconfiguration, execution) in enumerate(specs)
    )
    for task in tasks:
        task.build_static_analysis()
    return tasks


def test_t5_small_mapping_batch_uses_only_formal_rta_feasible_candidates() -> None:
    mappings = (
        (10, 10, 10),
        (10, 10, 11),
        (10, 11, 10),
        (10, 11, 11),
        (11, 10, 11),
    )
    power = _power(
        {0: 8.0, 1: 28.0, 2: 55.0},
        rp_ids=(10, 11),
        dynamic_by_task={0: 3.0, 1: 3.0, 2: 3.0},
    )
    feasible = []
    for mapping in mappings:
        tasks = _mapped_candidate(mapping)
        rta = analyze_hard_task_set(list(tasks))
        if rta.schedulable:
            feasible.append((mapping, calculate_transition_refined_bounds(tasks, power)))

    assert len(feasible) == len(mappings)
    old_min_upper = min(item.old_bounds.total_upper_mw for _, item in feasible)
    new_min_upper = min(item.total_refined_upper_mw for _, item in feasible)
    old_eliminated = sum(item.old_bounds.total_lower_mw > old_min_upper for _, item in feasible)
    new_eliminated = sum(item.total_refined_lower_mw > new_min_upper for _, item in feasible)
    assert all(
        item.total_refined_width_mw <= item.old_bounds.width_mw + 1e-9
        for _, item in feasible
    )
    assert old_eliminated == 1
    assert new_eliminated == 4

