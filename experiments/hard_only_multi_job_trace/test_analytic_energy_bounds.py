"""Minimal feasibility tests for long-run analytic Hard energy bounds."""

from pathlib import Path
from time import perf_counter

import pytest

from experiments.hard_only_multi_job_trace.analytic_energy_bounds import (
    calculate_analytic_power_bounds,
    compare_bound_dominance,
)
from experiments.hard_only_multi_job_trace.periodicity_energy_2H import (
    PowerParameters,
    PowerProfile,
    build_counterexample_tasks,
    load_power_parameters,
)
from src.model import Criticality, Node, NodeType, Task


DIRECTORY = Path(__file__).resolve().parent
COUNTEREXAMPLE_POWER = DIRECTORY / "periodicity_energy_2H_power.json"


def _single_node_task(
    task_id: int,
    *,
    period: int,
    node_type: NodeType,
    execution: int,
    resource: int,
    reconfiguration: int = 0,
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
                node_type=node_type,
                execution_time=execution,
                reconfiguration_time=reconfiguration,
                mapped_resource=resource,
                bitstream=None if node_type is NodeType.CPU else f"profile-{task_id}",
            )
        },
    )
    task.validate_dag()
    return task


def test_t1_equal_possible_idle_powers_collapse_to_manual_truth() -> None:
    tasks = (
        _single_node_task(0, period=10, node_type=NodeType.FPGA, execution=3, reconfiguration=2, resource=10),
        _single_node_task(1, period=20, node_type=NodeType.FPGA, execution=2, reconfiguration=1, resource=10),
        _single_node_task(2, period=20, node_type=NodeType.CPU, execution=4, resource=0),
    )
    power = PowerParameters(
        profiles={
            "0:0": PowerProfile(idle_power_mw=20.0, dynamic_power_mw=5.0),
            "1:0": PowerProfile(idle_power_mw=20.0, dynamic_power_mw=7.0),
        },
        initial_rp_states={10: None},
        unconfigured_idle_power_mw=0.5,
    )
    result = calculate_analytic_power_bounds(tasks, power, cpu_dynamic_power_mw={"2:0": 10.0})
    rp = result.rp_bounds[0]

    assert result.cpu_dynamic_mw == pytest.approx(2.0)
    assert result.fpga_dynamic_mw == pytest.approx(2.2)
    assert rp.configuration_utilization == pytest.approx(0.25)
    assert rp.execution_utilization == pytest.approx(0.40)
    assert rp.other_utilization == pytest.approx(0.35)
    assert rp.resident_baseline_lower_mw == pytest.approx(15.0)
    assert rp.resident_baseline_upper_mw == pytest.approx(15.0)
    assert rp.reconfiguration_lower_mw == pytest.approx(5.0)
    assert rp.reconfiguration_upper_mw == pytest.approx(5.0)
    assert result.total_lower_mw == pytest.approx(24.2)
    assert result.total_upper_mw == pytest.approx(24.2)
    assert result.width_mw == pytest.approx(0.0)


def test_t2_verified_2h_average_is_covered_without_trace_generation() -> None:
    tasks = build_counterexample_tasks()
    power = load_power_parameters(COUNTEREXAMPLE_POWER)
    result = calculate_analytic_power_bounds(tasks, power)

    assert result.expanded_job_count == 0
    assert result.total_lower_mw == pytest.approx(92.08333333333333)
    assert result.total_upper_mw == pytest.approx(93.91666666666666)
    assert result.total_lower_mw <= 92.5 <= result.total_upper_mw
    assert result.width_mw == pytest.approx(1.83333333333333)


def test_t3_disjoint_mapping_bounds_prove_order_and_overlap_would_not() -> None:
    power = PowerParameters(
        profiles={
            "0:0": PowerProfile(idle_power_mw=10.0, dynamic_power_mw=5.0),
            "1:0": PowerProfile(idle_power_mw=12.0, dynamic_power_mw=5.0),
        },
        initial_rp_states={10: None, 11: None},
        unconfigured_idle_power_mw=0.5,
    )
    packed = (
        _single_node_task(0, period=10, node_type=NodeType.FPGA, execution=1, reconfiguration=1, resource=10),
        _single_node_task(1, period=10, node_type=NodeType.FPGA, execution=1, reconfiguration=1, resource=10),
    )
    split = (
        _single_node_task(0, period=10, node_type=NodeType.FPGA, execution=1, reconfiguration=1, resource=10),
        _single_node_task(1, period=10, node_type=NodeType.FPGA, execution=1, reconfiguration=1, resource=11),
    )
    packed_bound = calculate_analytic_power_bounds(packed, power)
    split_bound = calculate_analytic_power_bounds(split, power)

    assert (packed_bound.total_lower_mw, packed_bound.total_upper_mw) == pytest.approx((11.8, 13.2))
    assert (split_bound.total_lower_mw, split_bound.total_upper_mw) == pytest.approx((23.0, 23.0))
    assert packed_bound.relative_width == pytest.approx(1.4 / 11.8)
    assert split_bound.relative_width == pytest.approx(0.0)
    assert compare_bound_dominance(packed_bound, split_bound) == "left_strictly_better"
    assert compare_bound_dominance(packed_bound, packed_bound) == "indeterminate_overlap"


def test_t4_large_hyperperiod_cost_is_independent_of_job_count() -> None:
    tasks = (
        _single_node_task(0, period=10007, node_type=NodeType.FPGA, execution=2, reconfiguration=1, resource=10),
        _single_node_task(1, period=10009, node_type=NodeType.FPGA, execution=3, reconfiguration=1, resource=10),
    )
    power = PowerParameters(
        profiles={
            "0:0": PowerProfile(idle_power_mw=20.0, dynamic_power_mw=5.0),
            "1:0": PowerProfile(idle_power_mw=20.0, dynamic_power_mw=7.0),
        },
        initial_rp_states={10: None},
        unconfigured_idle_power_mw=0.5,
    )

    started = perf_counter()
    result = calculate_analytic_power_bounds(tasks, power)
    elapsed = perf_counter() - started

    assert 10007 * 10009 == 100160063
    assert result.task_template_count == 2
    assert result.expanded_job_count == 0
    assert elapsed < 1.0
