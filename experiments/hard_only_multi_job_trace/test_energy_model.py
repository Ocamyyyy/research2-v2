"""Checks for the trace-driven three-layer energy calculation."""

from pathlib import Path

import pytest

from experiments.hard_only_multi_job_trace.energy_model import (
    EnergyModelError,
    PowerConfiguration,
    calculate_energy,
    load_power_configuration,
    load_trace_csv,
)

DIRECTORY = Path(__file__).resolve().parent
TRACE_PATH = DIRECTORY / "output" / "hard_intervals.csv"
POWER_PATH = DIRECTORY / "power_config.json"


def test_full_window_energy_breakdown_uses_existing_trace() -> None:
    intervals = load_trace_csv(TRACE_PATH)
    power = load_power_configuration(POWER_PATH)
    result, ledger = calculate_energy(intervals, power, window_start=0, window_end=52)

    assert result.cpu_dynamic_uj == pytest.approx(2250.0)
    assert result.fpga_reconfiguration_uj == pytest.approx(213.75)
    assert result.fpga_idle_uj == pytest.approx(1794.5)
    assert result.fpga_dynamic_uj == pytest.approx(1000.0)
    assert result.total_uj == pytest.approx(5258.25)
    assert result.total_uj == pytest.approx(
        result.cpu_dynamic_uj
        + result.fpga_reconfiguration_uj
        + result.fpga_idle_uj
        + result.fpga_dynamic_uj
    )

    for rp_id in (10, 11):
        rp_ledger = sorted(
            (item for item in ledger if item.resource_id == rp_id), key=lambda item: item.start
        )
        assert rp_ledger[0].start == 0
        assert rp_ledger[-1].end == 52
        assert all(left.end == right.start for left, right in zip(rp_ledger, rp_ledger[1:]))


def test_manual_window_5_to_11_matches_interval_arithmetic() -> None:
    intervals = load_trace_csv(TRACE_PATH)
    power = load_power_configuration(POWER_PATH)
    result, _ = calculate_energy(intervals, power, window_start=5, window_end=11)

    # CPU: T1:J1:N0 [5,8) and T0:J1:N2 [10,11): 4 * 90.
    assert result.cpu_dynamic_uj == pytest.approx(360.0)
    # RP10: 2*(0.5+24)/2; RP11: 1*(0.5+30)/2.
    assert result.fpga_reconfiguration_uj == pytest.approx(39.75)
    # RP10 [10,11) at 24; unconfigured RP11 [5,8) at 0.5.
    assert result.fpga_idle_uj == pytest.approx(25.5)
    # RP10 [7,10): 3*60; RP11 [9,11): 2*70.
    assert result.fpga_dynamic_uj == pytest.approx(320.0)
    assert result.total_uj == pytest.approx(745.25)


def test_missing_initial_rp_power_is_rejected() -> None:
    intervals = load_trace_csv(TRACE_PATH)
    power = load_power_configuration(POWER_PATH)
    incomplete = PowerConfiguration(
        cpu_dynamic_power_mw=power.cpu_dynamic_power_mw,
        fpga_profiles=power.fpga_profiles,
        initial_rp_states={10: power.initial_rp_states[10]},
        unconfigured_static_power_mw=power.unconfigured_static_power_mw,
    )
    with pytest.raises(EnergyModelError, match="explicit initial RP state"):
        # Removing RP11 trace data would be a silent undercount, so the complete
        # evaluator is expected to reject the inconsistent resource coverage.
        calculate_energy(intervals, incomplete, window_start=0, window_end=52)
