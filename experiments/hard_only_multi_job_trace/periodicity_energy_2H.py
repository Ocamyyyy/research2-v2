"""Trace-driven research-1 energy evaluation of the verified 2H counterexample.

The production static scheduler generates every interval.  This module only
integrates power and never changes scheduling, RTA, or soft-task behavior.
Time is in ms, power in mW, and mW*ms is reported as uJ.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from src.hard_schedule import (
    HardJobSchedule,
    HardNodeScheduleEntry,
    HardSchedule,
    HardScheduleEvent,
    HardScheduleEventKind,
    StaticHardScheduleAuxiliaryState,
    StaticHardScheduleTemporaryState,
    generate_static_hard_schedule,
)
from src.model import Criticality, Job, Node, NodeType, Task


RP_IDS = (10, 11)
REC_ID = 99
H = 24
TRACE_RELEASE_END = 144
WINDOWS = {"A": (24, 48), "B": (48, 72), "C": (72, 96), "D": (96, 120)}


class PeriodicityEnergyError(ValueError):
    """Reject incomplete parameters or inconsistent generated traces."""


@dataclass(frozen=True, slots=True)
class PowerProfile:
    idle_power_mw: float
    dynamic_power_mw: float


@dataclass(frozen=True, slots=True)
class PowerParameters:
    profiles: dict[str, PowerProfile]
    initial_rp_states: dict[int, str | None]
    unconfigured_idle_power_mw: float


@dataclass(frozen=True, slots=True)
class TraceInterval:
    resource_id: int
    resource_kind: str
    event_type: str
    task_id: int
    job_id: int
    node_id: int
    start: int
    end: int

    @property
    def profile(self) -> str:
        return f"{self.task_id}:{self.node_id}"


@dataclass(frozen=True, slots=True)
class EnergyLedgerEntry:
    window: str
    resource_id: int
    category: str
    profile: str | None
    task_id: int | None
    job_id: int | None
    start_ms: int
    end_ms: int
    power_start_mw: float
    power_end_mw: float
    energy_uj: float


@dataclass(frozen=True, slots=True)
class WindowEnergy:
    name: str
    start_ms: int
    end_ms: int
    cpu_dynamic_uj: float
    rp_baseline_uj: float
    rp_reconfiguration_uj: float
    fpga_dynamic_uj: float
    rec_controller_uj: float
    total_uj: float


def _finite_nonnegative(value: object, label: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise PeriodicityEnergyError(f"{label} must be a finite non-negative number") from exc
    if not math.isfinite(result) or result < 0:
        raise PeriodicityEnergyError(f"{label} must be a finite non-negative number")
    return result


def load_power_parameters(path: Path) -> PowerParameters:
    with path.open(encoding="utf-8") as stream:
        raw = json.load(stream)
    if (raw.get("time_unit"), raw.get("power_unit"), raw.get("energy_unit")) != ("ms", "mW", "uJ"):
        raise PeriodicityEnergyError("Expected units ms, mW, and uJ")
    profiles = {
        key: PowerProfile(
            idle_power_mw=_finite_nonnegative(value.get("idle_power_mw"), f"{key}.idle"),
            dynamic_power_mw=_finite_nonnegative(value.get("dynamic_power_mw"), f"{key}.dynamic"),
        )
        for key, value in raw.get("fpga_profiles", {}).items()
    }
    required = {"0:0", "1:0", "2:0", "3:0"}
    if set(profiles) != required:
        raise PeriodicityEnergyError(f"Expected exactly the counterexample profiles {sorted(required)}")
    states = {int(key): value for key, value in raw.get("initial_rp_states", {}).items()}
    if set(states) != set(RP_IDS):
        raise PeriodicityEnergyError("RP10 and RP11 require explicit initial resident states")
    for rp_id, profile in states.items():
        if profile is not None and profile not in profiles:
            raise PeriodicityEnergyError(f"RP{rp_id} has unknown initial profile {profile}")
    return PowerParameters(
        profiles=profiles,
        initial_rp_states=states,
        unconfigured_idle_power_mw=_finite_nonnegative(
            raw.get("unconfigured_idle_power_mw"), "unconfigured_idle_power_mw"
        ),
    )


def build_counterexample_tasks() -> tuple[Task, ...]:
    specs = (
        (0, 12, 11, 11, 2, 1, 11),
        (1, 8, 6, 8, 2, 2, 10),
        (2, 12, 1, 11, 2, 1, 10),
        (3, 12, 8, 12, 1, 4, 11),
    )
    tasks = []
    for task_id, period, phase, deadline, rec_time, execution_time, rp_id in specs:
        tasks.append(
            Task(
                task_id=task_id,
                criticality=Criticality.HARD,
                period=period,
                deadline=deadline,
                phase=phase,
                priority=task_id,
                nodes={
                    0: Node(
                        task_id=task_id,
                        node_id=0,
                        node_type=NodeType.FPGA,
                        execution_time=execution_time,
                        reconfiguration_time=rec_time,
                        bitstream=f"task-{task_id}",
                        mapped_resource=rp_id,
                    )
                },
            )
        )
    for task in tasks:
        task.validate_dag()
    return tuple(tasks)


def generate_counterexample_trace() -> tuple[TraceInterval, ...]:
    """Generate, rather than hand-code, the counterexample RP and Rec trace."""

    tasks = build_counterexample_tasks()
    task_by_id = {task.task_id: task for task in tasks}
    schedule = HardSchedule()
    temporary = StaticHardScheduleTemporaryState(
        event_table=[],
        ready_queues={rp_id: [] for rp_id in RP_IDS},
        resource_execution={rp_id: None for rp_id in RP_IDS},
        rec_execution=None,
    )
    auxiliary = StaticHardScheduleAuxiliaryState(current_time=0, remaining_pred_count={})
    sequence = 0
    for task in tasks:
        release_no = 0
        while (release := task.phase + release_no * task.period) < TRACE_RELEASE_END:
            job_id = release_no + 1
            job = Job.from_task(task, job_id=job_id, release_time=release, path_slack_template={})
            schedule.add_job(HardJobSchedule(job=job, node_schedules={0: HardNodeScheduleEntry(node_id=0)}))
            auxiliary.remaining_pred_count[(task.task_id, job_id)] = dict(job.remaining_pred_count)
            temporary.event_table.append(
                HardScheduleEvent(
                    time=release,
                    sequence=sequence,
                    kind=HardScheduleEventKind.JOB_ARRIVAL,
                    task_id=task.task_id,
                    job_id=job_id,
                )
            )
            sequence += 1
            release_no += 1
    auxiliary.next_event_sequence = sequence
    generate_static_hard_schedule(task_by_id, temporary, auxiliary, schedule, start_time=0)

    intervals = []
    for (task_id, job_id), job_schedule in sorted(schedule.jobs.items()):
        interval = job_schedule.node_schedules[0].fpga_interval
        if interval is None:
            raise PeriodicityEnergyError(f"Missing generated FPGA interval for {task_id}:{job_id}:0")
        rp_id = task_by_id[task_id].nodes[0].mapped_resource
        if rp_id not in RP_IDS:
            raise PeriodicityEnergyError(f"Unexpected RP mapping {rp_id}")
        common = dict(task_id=task_id, job_id=job_id, node_id=0)
        intervals.extend(
            (
                TraceInterval(rp_id, "rp", "fpga_configuration", start=interval.config_start, end=interval.config_end, **common),
                TraceInterval(rp_id, "rp", "fpga_execution", start=interval.config_end, end=interval.execution_end, **common),
                TraceInterval(REC_ID, "rec", "fpga_configuration", start=interval.config_start, end=interval.config_end, **common),
            )
        )
    return tuple(sorted(intervals, key=lambda item: (item.start, item.resource_id, item.event_type)))


def _clip(start: int, end: int, window_start: int, window_end: int) -> tuple[int, int] | None:
    left, right = max(start, window_start), min(end, window_end)
    return None if left >= right else (left, right)


def _linear_partial_energy(
    *,
    full_start: int,
    full_end: int,
    clipped_start: int,
    clipped_end: int,
    old_power_mw: float,
    new_power_mw: float,
) -> float:
    duration = full_end - full_start
    if duration <= 0 or not full_start <= clipped_start < clipped_end <= full_end:
        raise PeriodicityEnergyError("Invalid reconfiguration ramp bounds")
    x0, x1 = clipped_start - full_start, clipped_end - full_start
    return old_power_mw * (x1 - x0) + (new_power_mw - old_power_mw) * (
        x1 * x1 - x0 * x0
    ) / (2.0 * duration)


def _resident_power(parameters: PowerParameters, profile: str | None) -> float:
    return (
        parameters.unconfigured_idle_power_mw
        if profile is None
        else parameters.profiles[profile].idle_power_mw
    )


def integrate_window(
    trace: tuple[TraceInterval, ...],
    parameters: PowerParameters,
    *,
    name: str,
    start: int,
    end: int,
) -> tuple[WindowEnergy, tuple[EnergyLedgerEntry, ...]]:
    if start < 0 or end <= start:
        raise PeriodicityEnergyError("Window must satisfy 0 <= start < end")
    rp_configs = {
        (item.task_id, item.job_id, item.node_id, item.start, item.end)
        for item in trace
        if item.resource_kind == "rp" and item.event_type == "fpga_configuration"
    }
    rec_configs = {
        (item.task_id, item.job_id, item.node_id, item.start, item.end)
        for item in trace
        if item.resource_kind == "rec"
    }
    if rp_configs != rec_configs:
        raise PeriodicityEnergyError("Shared Rec trace must mirror all RP configurations")

    ledger: list[EnergyLedgerEntry] = []

    def add_constant(
        rp_id: int,
        category: str,
        profile: str | None,
        interval_start: int,
        interval_end: int,
        power_mw: float,
        source: TraceInterval | None = None,
    ) -> None:
        clipped = _clip(interval_start, interval_end, start, end)
        if clipped is None:
            return
        left, right = clipped
        ledger.append(
            EnergyLedgerEntry(
                window=name,
                resource_id=rp_id,
                category=category,
                profile=profile,
                task_id=None if source is None else source.task_id,
                job_id=None if source is None else source.job_id,
                start_ms=left,
                end_ms=right,
                power_start_mw=power_mw,
                power_end_mw=power_mw,
                energy_uj=(right - left) * power_mw,
            )
        )

    for rp_id in RP_IDS:
        resident = parameters.initial_rp_states[rp_id]
        cursor = 0
        configurations = sorted(
            (
                item
                for item in trace
                if item.resource_kind == "rp"
                and item.resource_id == rp_id
                and item.event_type == "fpga_configuration"
                and item.start < end
            ),
            key=lambda item: item.start,
        )
        for config in configurations:
            if config.start < cursor:
                raise PeriodicityEnergyError(f"Overlapping configurations on RP{rp_id}")
            add_constant(
                rp_id,
                "rp_resident_baseline",
                resident,
                cursor,
                config.start,
                _resident_power(parameters, resident),
            )
            clipped = _clip(config.start, config.end, start, end)
            new_profile = config.profile
            old_power = _resident_power(parameters, resident)
            new_power = _resident_power(parameters, new_profile)
            if clipped is not None:
                left, right = clipped
                duration = config.end - config.start
                start_power = old_power + (new_power - old_power) * (left - config.start) / duration
                end_power = old_power + (new_power - old_power) * (right - config.start) / duration
                ledger.append(
                    EnergyLedgerEntry(
                        window=name,
                        resource_id=rp_id,
                        category="rp_reconfiguration",
                        profile=new_profile,
                        task_id=config.task_id,
                        job_id=config.job_id,
                        start_ms=left,
                        end_ms=right,
                        power_start_mw=start_power,
                        power_end_mw=end_power,
                        energy_uj=_linear_partial_energy(
                            full_start=config.start,
                            full_end=config.end,
                            clipped_start=left,
                            clipped_end=right,
                            old_power_mw=old_power,
                            new_power_mw=new_power,
                        ),
                    )
                )
            resident = new_profile
            cursor = config.end
        add_constant(
            rp_id,
            "rp_resident_baseline",
            resident,
            cursor,
            end,
            _resident_power(parameters, resident),
        )

        for execution in (
            item
            for item in trace
            if item.resource_kind == "rp"
            and item.resource_id == rp_id
            and item.event_type == "fpga_execution"
        ):
            add_constant(
                rp_id,
                "fpga_dynamic_increment",
                execution.profile,
                execution.start,
                execution.end,
                parameters.profiles[execution.profile].dynamic_power_mw,
                execution,
            )

    categories = {
        category: sum(item.energy_uj for item in ledger if item.category == category)
        for category in (
            "rp_resident_baseline",
            "rp_reconfiguration",
            "fpga_dynamic_increment",
        )
    }
    total = sum(categories.values())
    result = WindowEnergy(
        name=name,
        start_ms=start,
        end_ms=end,
        cpu_dynamic_uj=0.0,
        rp_baseline_uj=categories["rp_resident_baseline"],
        rp_reconfiguration_uj=categories["rp_reconfiguration"],
        fpga_dynamic_uj=categories["fpga_dynamic_increment"],
        rec_controller_uj=0.0,
        total_uj=total,
    )
    return result, tuple(sorted(ledger, key=lambda item: (item.start_ms, item.resource_id, item.category)))


def resident_profiles_at(trace: tuple[TraceInterval, ...], parameters: PowerParameters, time: int) -> dict[int, str | None]:
    states = dict(parameters.initial_rp_states)
    for item in sorted(trace, key=lambda interval: (interval.end, interval.resource_id)):
        if item.resource_kind == "rp" and item.event_type == "fpga_configuration" and item.end <= time:
            states[item.resource_id] = item.profile
    return states


def _with_equal_idle(parameters: PowerParameters, idle_power_mw: float) -> PowerParameters:
    return PowerParameters(
        profiles={
            key: PowerProfile(idle_power_mw, value.dynamic_power_mw)
            for key, value in parameters.profiles.items()
        },
        initial_rp_states=dict(parameters.initial_rp_states),
        unconfigured_idle_power_mw=parameters.unconfigured_idle_power_mw,
    )


def symbolic_coefficients(
    trace: tuple[TraceInterval, ...], *, name: str, start: int, end: int
) -> dict[str, dict[str, float]]:
    """Return linear coefficients for idle/baseline, ramps, and dynamics."""

    keys = ("0:0", "1:0", "2:0", "3:0")
    zero_states = {rp_id: None for rp_id in RP_IDS}
    result = {category: {} for category in ("baseline", "reconfiguration", "dynamic")}
    for selected in keys:
        idle_basis = PowerParameters(
            profiles={key: PowerProfile(float(key == selected), 0.0) for key in keys},
            initial_rp_states=zero_states,
            unconfigured_idle_power_mw=0.0,
        )
        energy, _ = integrate_window(trace, idle_basis, name=name, start=start, end=end)
        result["baseline"][f"P_idle[{selected}]"] = energy.rp_baseline_uj
        result["reconfiguration"][f"P_idle[{selected}]"] = energy.rp_reconfiguration_uj

        dynamic_basis = PowerParameters(
            profiles={key: PowerProfile(0.0, float(key == selected)) for key in keys},
            initial_rp_states=zero_states,
            unconfigured_idle_power_mw=0.0,
        )
        energy, _ = integrate_window(trace, dynamic_basis, name=name, start=start, end=end)
        result["dynamic"][f"P_dyn[{selected}]"] = energy.fpga_dynamic_uj
    return result


def legacy_mutually_exclusive_breakdown(
    trace: tuple[TraceInterval, ...],
    parameters: PowerParameters,
    energy: WindowEnergy,
) -> dict[str, float]:
    """Convert to the existing energy_model.py mutually-exclusive convention.

    That implementation does not charge resident idle power during execution.
    Its ``fpga_dynamic`` value is therefore a complete mutually-exclusive
    execution layer, whereas this experiment treats the same configured value
    as an increment above the continuously charged resident baseline.
    """

    execution_baseline = 0.0
    for item in trace:
        if item.resource_kind != "rp" or item.event_type != "fpga_execution":
            continue
        clipped = _clip(item.start, item.end, energy.start_ms, energy.end_ms)
        if clipped is not None:
            execution_baseline += (clipped[1] - clipped[0]) * parameters.profiles[item.profile].idle_power_mw
    idle = energy.rp_baseline_uj - execution_baseline
    total = idle + energy.rp_reconfiguration_uj + energy.fpga_dynamic_uj
    return {
        "fpga_idle_uj": idle,
        "fpga_reconfiguration_uj": energy.rp_reconfiguration_uj,
        "fpga_dynamic_uj": energy.fpga_dynamic_uj,
        "execution_baseline_omitted_uj": execution_baseline,
        "total_uj": total,
    }


def analyze(parameters: PowerParameters) -> dict[str, object]:
    trace = generate_counterexample_trace()
    energies = {}
    ledgers = {}
    for name, (start, end) in WINDOWS.items():
        energies[name], ledgers[name] = integrate_window(trace, parameters, name=name, start=start, end=end)
    direct_2h, _ = integrate_window(trace, parameters, name="AB", start=24, end=72)
    equal_parameters = _with_equal_idle(parameters, 24.0)
    equal_energies = {
        name: integrate_window(trace, equal_parameters, name=name, start=start, end=end)[0]
        for name, (start, end) in WINDOWS.items()
    }
    return {
        "trace": trace,
        "energies": energies,
        "ledgers": ledgers,
        "direct_2h": direct_2h,
        "resident_states": {str(time): resident_profiles_at(trace, parameters, time) for time in (24, 48, 72)},
        "symbolic": {
            name: symbolic_coefficients(trace, name=name, start=start, end=end)
            for name, (start, end) in WINDOWS.items()
        },
        "equal_idle_energies": equal_energies,
        "legacy_mutually_exclusive": {
            name: legacy_mutually_exclusive_breakdown(trace, parameters, energy)
            for name, energy in energies.items()
        },
    }


def write_artifacts(analysis: dict[str, object], *, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    energies: dict[str, WindowEnergy] = analysis["energies"]  # type: ignore[assignment]
    ledgers: dict[str, tuple[EnergyLedgerEntry, ...]] = analysis["ledgers"]  # type: ignore[assignment]

    with (output_dir / "periodicity_energy_2H_by_rp.csv").open("w", newline="", encoding="utf-8") as stream:
        fields = [
            "window", "start_ms", "end_ms", "resource_id", "cpu_dynamic_uj",
            "rp_baseline_uj", "rp_reconfiguration_uj", "fpga_dynamic_uj",
            "rec_controller_uj", "total_uj",
        ]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for name in WINDOWS:
            energy = energies[name]
            for rp_id in RP_IDS:
                entries = [item for item in ledgers[name] if item.resource_id == rp_id]
                values = {
                    category: sum(item.energy_uj for item in entries if item.category == category)
                    for category in ("rp_resident_baseline", "rp_reconfiguration", "fpga_dynamic_increment")
                }
                writer.writerow(
                    {
                        "window": name,
                        "start_ms": energy.start_ms,
                        "end_ms": energy.end_ms,
                        "resource_id": rp_id,
                        "cpu_dynamic_uj": 0.0,
                        "rp_baseline_uj": values["rp_resident_baseline"],
                        "rp_reconfiguration_uj": values["rp_reconfiguration"],
                        "fpga_dynamic_uj": values["fpga_dynamic_increment"],
                        "rec_controller_uj": 0.0,
                        "total_uj": sum(values.values()),
                    }
                )

    with (output_dir / "periodicity_energy_2H_ledger.csv").open("w", newline="", encoding="utf-8") as stream:
        fields = list(asdict(next(iter(ledgers["A"]))).keys())
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for name in WINDOWS:
            for entry in ledgers[name]:
                writer.writerow(asdict(entry))

    a, b = energies["A"], energies["B"]
    equal: dict[str, WindowEnergy] = analysis["equal_idle_energies"]  # type: ignore[assignment]
    direct: WindowEnergy = analysis["direct_2h"]  # type: ignore[assignment]
    summary = {
        "units": {"time": "ms", "power": "mW", "energy": "uJ", "identity": "mW*ms=uJ"},
        "windows": {name: asdict(energy) for name, energy in energies.items()},
        "metrics": {
            "E_A_uj": a.total_uj,
            "E_B_uj": b.total_uj,
            "E_B_minus_E_A_uj": b.total_uj - a.total_uj,
            "relative_difference": (b.total_uj - a.total_uj) / a.total_uj,
            "P_2H_mw": (a.total_uj + b.total_uj) / 48.0,
            "direct_24_72_uj": direct.total_uj,
        },
        "resident_states": analysis["resident_states"],
        "symbolic_coefficients": analysis["symbolic"],
        "equal_idle_24mw": {name: asdict(energy) for name, energy in equal.items()},
        "existing_energy_model_convention": analysis["legacy_mutually_exclusive"],
        "rec_controller_note": "0 uJ: shared Rec mirrors RP ramps; no independent measured controller power",
    }
    with (output_dir / "periodicity_energy_2H_summary.json").open("w", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def _parse_args() -> argparse.Namespace:
    directory = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--power-config", type=Path, default=directory / "periodicity_energy_2H_power.json")
    parser.add_argument("--output-dir", type=Path, default=directory)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    parameters = load_power_parameters(args.power_config)
    result = analyze(parameters)
    write_artifacts(result, output_dir=args.output_dir)
    energies: dict[str, WindowEnergy] = result["energies"]  # type: ignore[assignment]
    a, b = energies["A"], energies["B"]
    print(f"E_A={a.total_uj:.6f} uJ")
    print(f"E_B={b.total_uj:.6f} uJ")
    print(f"E_B-E_A={b.total_uj-a.total_uj:.6f} uJ")
    print(f"(E_B-E_A)/E_A={(b.total_uj-a.total_uj)/a.total_uj:.9f}")
    print(f"P_2H={(a.total_uj+b.total_uj)/48.0:.6f} mW")


if __name__ == "__main__":
    main()
