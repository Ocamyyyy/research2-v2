"""Conservation and boundary tests for the 2H counterexample energy study."""

from pathlib import Path

import pytest

from experiments.hard_only_multi_job_trace.periodicity_energy_2H import (
    H,
    WINDOWS,
    _linear_partial_energy,
    analyze,
    generate_counterexample_trace,
    load_power_parameters,
)


DIRECTORY = Path(__file__).resolve().parent
POWER_PATH = DIRECTORY / "periodicity_energy_2H_power.json"


def test_generated_trace_and_boundary_resident_states_are_not_hand_written() -> None:
    trace = generate_counterexample_trace()
    starts_a = tuple(
        item.start - 24
        for item in trace
        if item.resource_kind == "rec" and 24 <= item.start < 48
    )
    starts_b = tuple(
        item.start - 48
        for item in trace
        if item.resource_kind == "rec" and 48 <= item.start < 72
    )
    assert starts_a == (2, 4, 7, 9, 13, 15, 17, 20, 22)
    assert starts_b == (1, 3, 6, 8, 13, 15, 19, 21, 22)

    result = analyze(load_power_parameters(POWER_PATH))
    assert result["resident_states"] == {
        "24": {10: "1:0", 11: "3:0"},
        "48": {10: "1:0", 11: "3:0"},
        "72": {10: "1:0", 11: "3:0"},
    }


def test_partial_linear_ramp_split_is_exactly_conservative() -> None:
    # Actual task2 transition on RP0 can be 24 -> 26 mW over [51,53).
    first = _linear_partial_energy(
        full_start=51,
        full_end=53,
        clipped_start=51,
        clipped_end=52,
        old_power_mw=24.0,
        new_power_mw=26.0,
    )
    second = _linear_partial_energy(
        full_start=51,
        full_end=53,
        clipped_start=52,
        clipped_end=53,
        old_power_mw=24.0,
        new_power_mw=26.0,
    )
    assert first == pytest.approx(24.5)
    assert second == pytest.approx(25.5)
    assert first + second == pytest.approx(2.0 * (24.0 + 26.0) / 2.0)


def test_window_energy_conservation_periodicity_and_direct_2h_integral() -> None:
    result = analyze(load_power_parameters(POWER_PATH))
    energies = result["energies"]
    ledgers = result["ledgers"]
    a, b, c, d = (energies[name] for name in "ABCD")

    assert a.total_uj == pytest.approx(2284.0)
    assert b.total_uj == pytest.approx(2156.0)
    for component in (
        "cpu_dynamic_uj",
        "rp_baseline_uj",
        "rp_reconfiguration_uj",
        "fpga_dynamic_uj",
        "rec_controller_uj",
        "total_uj",
    ):
        assert getattr(a, component) == pytest.approx(getattr(c, component))
        assert getattr(b, component) == pytest.approx(getattr(d, component))
    assert result["direct_2h"].total_uj == pytest.approx(a.total_uj + b.total_uj)

    for name, energy in energies.items():
        component_sum = (
            energy.cpu_dynamic_uj
            + energy.rp_baseline_uj
            + energy.rp_reconfiguration_uj
            + energy.fpga_dynamic_uj
            + energy.rec_controller_uj
        )
        assert energy.total_uj == pytest.approx(component_sum)
        assert energy.total_uj == pytest.approx(sum(item.energy_uj for item in ledgers[name]))
        for rp_id in (10, 11):
            baseline_and_ramp = [
                item
                for item in ledgers[name]
                if item.resource_id == rp_id
                and item.category in {"rp_resident_baseline", "rp_reconfiguration"}
            ]
            covered = sum(item.end_ms - item.start_ms for item in baseline_and_ramp)
            assert covered == H


def test_equal_idle_isolates_boundary_execution_work_and_symbolic_sensitivity() -> None:
    result = analyze(load_power_parameters(POWER_PATH))
    equal = result["equal_idle_energies"]
    assert equal["A"].rp_baseline_uj == pytest.approx(equal["B"].rp_baseline_uj)
    assert equal["A"].rp_reconfiguration_uj == pytest.approx(equal["B"].rp_reconfiguration_uj)
    assert equal["B"].total_uj - equal["A"].total_uj == pytest.approx(-120.0)

    symbolic = result["symbolic"]
    delta_idle = {
        key: symbolic["B"]["baseline"][key]
        + symbolic["B"]["reconfiguration"][key]
        - symbolic["A"]["baseline"][key]
        - symbolic["A"]["reconfiguration"][key]
        for key in symbolic["A"]["baseline"]
    }
    assert delta_idle == {
        "P_idle[0:0]": 3.0,
        "P_idle[1:0]": 1.0,
        "P_idle[2:0]": -1.0,
        "P_idle[3:0]": -3.0,
    }


def test_existing_model_conversion_omits_execution_baseline_only() -> None:
    result = analyze(load_power_parameters(POWER_PATH))
    legacy = result["legacy_mutually_exclusive"]
    energies = result["energies"]
    assert legacy["A"]["total_uj"] == pytest.approx(1828.0)
    assert legacy["B"]["total_uj"] == pytest.approx(1748.0)
    for name in WINDOWS:
        assert energies[name].total_uj - legacy[name]["total_uj"] == pytest.approx(
            legacy[name]["execution_baseline_omitted_uj"]
        )
