"""Benchmark one renew-triggered and one soft-batch-triggered hard replanning cost.

This script measures the current implementation's wall-clock overhead for:
1. one `renew_hard_jobs_stage()` call that actually performs hard-schedule replanning;
2. one `_select_and_commit_soft_schedule_stage(...)` call that actually submits a
   soft FPGA batch and triggers hard-schedule replanning.

The benchmark reuses the formal Experiment 1 workload generator and policy so the
measured code path matches the current experiment implementation.
"""

from __future__ import annotations

import argparse
import copy
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.baselines import SchedulingMethod  # noqa: E402
from src.experiments import experiment1  # noqa: E402
from src.hard_rta import HardRTAResult, analyze_hard_task_set  # noqa: E402
from src.runtime import (  # noqa: E402
    RuntimeSimulator,
    _has_completed_hard_job,
    _select_and_commit_soft_schedule_stage,
)
from src.workload import ExperimentWorkload, generate_experiment_mixed_task_set  # noqa: E402


DEFAULT_REPEAT_COUNT = 40
DEFAULT_SEARCH_SEED_COUNT = 20
DEFAULT_MAX_SIMULATION_STEPS = 2_000
DEFAULT_RESULTS_DIR = PROJECT_ROOT / "results" / "replanning_overhead"


@dataclass(slots=True, frozen=True)
class BenchmarkStats:
    """Store descriptive statistics for one measured operation."""

    count: int
    mean_ms: float
    median_ms: float
    min_ms: float
    max_ms: float
    stdev_ms: float


@dataclass(slots=True, frozen=True)
class ReplanningBenchmarkResult:
    """Store one complete benchmark result for both replanning paths."""

    chosen_seed: int
    requested_seed: int
    soft_load_index: int
    soft_load_range: tuple[float, float]
    repeat_count: int
    max_simulation_steps: int
    task_count: int
    hard_task_count: int
    soft_task_count: int
    renew_trigger_time: int
    soft_replan_trigger_time: int
    soft_replan_batch_size: int
    renew_replan_stats: BenchmarkStats
    soft_stage_replan_stats: BenchmarkStats


@dataclass(slots=True)
class LocatedBenchmarkStates:
    """Store pre-operation simulator states for the two benchmarked paths."""

    chosen_seed: int
    workload: ExperimentWorkload
    hard_rta_result: HardRTAResult
    renew_pre_state: RuntimeSimulator
    renew_trigger_time: int
    soft_pre_state: RuntimeSimulator
    soft_replan_trigger_time: int
    soft_replan_batch_size: int


def _compute_stats(samples_ms: list[float]) -> BenchmarkStats:
    """Return descriptive stats for one non-empty sample list."""

    if not samples_ms:
        raise ValueError("Benchmark sample list must be non-empty.")
    return BenchmarkStats(
        count=len(samples_ms),
        mean_ms=statistics.mean(samples_ms),
        median_ms=statistics.median(samples_ms),
        min_ms=min(samples_ms),
        max_ms=max(samples_ms),
        stdev_ms=statistics.stdev(samples_ms) if len(samples_ms) > 1 else 0.0,
    )


def _benchmark_operation(samples: list[RuntimeSimulator], operation) -> list[float]:
    """Measure one in-place operation over independent pre-cloned simulator states."""

    timings_ms: list[float] = []
    for simulator in samples:
        start = time.perf_counter()
        operation(simulator)
        timings_ms.append((time.perf_counter() - start) * 1000.0)
    return timings_ms


def _build_workload_for_seed(
    *,
    seed: int,
    soft_load_range: tuple[float, float],
) -> tuple[ExperimentWorkload, HardRTAResult]:
    """Generate one mixed workload and analyze its hard task set."""

    platform = experiment1._build_platform()
    config = experiment1._build_config(soft_load_range=soft_load_range, seed=seed)
    workload = generate_experiment_mixed_task_set(
        config=config,
        platform=platform,
        hard_priority_generate=None,
    )
    hard_rta_result = analyze_hard_task_set(workload.task_set.hard_tasks())
    return workload, hard_rta_result


def _create_runtime_simulator(
    *,
    workload: ExperimentWorkload,
    hard_rta_result: HardRTAResult,
) -> RuntimeSimulator:
    """Create and initialize one simulator matching the current experiment path."""

    simulator = RuntimeSimulator(
        hard_tasks=[copy.deepcopy(task) for task in workload.task_set.hard_tasks()],
        soft_tasks=[copy.deepcopy(task) for task in workload.task_set.soft_tasks()],
        platform=experiment1._build_platform(),
        hard_rta_result=hard_rta_result,
        policy=experiment1.build_default_experiment1_policy(),
        scheduling_method=SchedulingMethod.PROPOSED,
    )
    simulator.initialize()
    return simulator


def _probe_soft_stage_replan(simulator: RuntimeSimulator) -> tuple[bool, int]:
    """Return whether the current soft selection stage would submit one replan batch."""

    probe = copy.deepcopy(simulator)
    result = _select_and_commit_soft_schedule_stage(
        runtime_state=probe.state,
        hard_tasks=probe.hard_tasks,
        soft_tasks=probe.soft_tasks,
        platform=probe.platform,
        policy=probe.policy,
        scheduling_method=probe.scheduling_method,
        path_slack_update_history=probe.path_slack_update_history,
        hard_safety_validation_mode=probe.hard_safety_validation_mode,
        charge_ledger=probe.hard_job_soft_delay_charge_ledger,
    )
    if result.submitted_batch is None:
        return False, 0
    return True, result.submitted_batch.batch_size


def _locate_benchmark_states_for_seed(
    *,
    seed: int,
    soft_load_range: tuple[float, float],
    max_simulation_steps: int,
) -> LocatedBenchmarkStates | None:
    """Find one renew-trigger and one soft-stage replan-trigger in the same workload."""

    workload, hard_rta_result = _build_workload_for_seed(
        seed=seed,
        soft_load_range=soft_load_range,
    )
    if not hard_rta_result.schedulable:
        return None

    simulator = _create_runtime_simulator(
        workload=workload,
        hard_rta_result=hard_rta_result,
    )
    renew_pre_state: RuntimeSimulator | None = None
    renew_trigger_time: int | None = None
    soft_pre_state: RuntimeSimulator | None = None
    soft_replan_trigger_time: int | None = None
    soft_replan_batch_size = 0

    while simulator.state is not None and simulator.state.time < max_simulation_steps:
        simulator.advance_schedule_stage()
        if renew_pre_state is None and _has_completed_hard_job(simulator.state):
            renew_pre_state = copy.deepcopy(simulator)
            renew_trigger_time = simulator.state.time

        simulator.renew_hard_jobs_stage()
        simulator.soft_job_arrival_stage()

        if soft_pre_state is None:
            would_submit, batch_size = _probe_soft_stage_replan(simulator)
            if would_submit:
                soft_pre_state = copy.deepcopy(simulator)
                soft_replan_trigger_time = simulator.state.time
                soft_replan_batch_size = batch_size

        _select_and_commit_soft_schedule_stage(
            runtime_state=simulator.state,
            hard_tasks=simulator.hard_tasks,
            soft_tasks=simulator.soft_tasks,
            platform=simulator.platform,
            policy=simulator.policy,
            scheduling_method=simulator.scheduling_method,
            path_slack_update_history=simulator.path_slack_update_history,
            hard_safety_validation_mode=simulator.hard_safety_validation_mode,
            charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
        )
        simulator.soft_cpu_progress_stage()

        if renew_pre_state is not None and soft_pre_state is not None:
            break

    if (
        renew_pre_state is None
        or renew_trigger_time is None
        or soft_pre_state is None
        or soft_replan_trigger_time is None
    ):
        return None

    return LocatedBenchmarkStates(
        chosen_seed=seed,
        workload=workload,
        hard_rta_result=hard_rta_result,
        renew_pre_state=renew_pre_state,
        renew_trigger_time=renew_trigger_time,
        soft_pre_state=soft_pre_state,
        soft_replan_trigger_time=soft_replan_trigger_time,
        soft_replan_batch_size=soft_replan_batch_size,
    )


def _search_benchmark_states(
    *,
    requested_seed: int,
    soft_load_range: tuple[float, float],
    search_seed_count: int,
    max_simulation_steps: int,
) -> LocatedBenchmarkStates:
    """Search seeds until one workload contains both benchmark trigger points."""

    if search_seed_count <= 0:
        raise ValueError("search_seed_count must be positive.")
    for seed in range(requested_seed, requested_seed + search_seed_count):
        located = _locate_benchmark_states_for_seed(
            seed=seed,
            soft_load_range=soft_load_range,
            max_simulation_steps=max_simulation_steps,
        )
        if located is not None:
            return located
    raise RuntimeError(
        "Failed to find one schedulable workload that contains both a renew-triggered "
        "replan and a soft-stage FPGA-batch-triggered replan within the requested "
        f"seed window [{requested_seed}, {requested_seed + search_seed_count - 1}]."
    )


def run_benchmark(
    *,
    requested_seed: int,
    soft_load_index: int,
    repeat_count: int,
    search_seed_count: int,
    max_simulation_steps: int,
) -> ReplanningBenchmarkResult:
    """Run the two replanning micro-benchmarks and return one structured result."""

    if not 1 <= soft_load_index <= len(experiment1.SOFT_LOAD_RANGES):
        raise ValueError(
            f"soft_load_index must lie in [1, {len(experiment1.SOFT_LOAD_RANGES)}]."
        )
    if repeat_count <= 0:
        raise ValueError("repeat_count must be positive.")
    soft_load_range = experiment1.SOFT_LOAD_RANGES[soft_load_index - 1]
    located = _search_benchmark_states(
        requested_seed=requested_seed,
        soft_load_range=soft_load_range,
        search_seed_count=search_seed_count,
        max_simulation_steps=max_simulation_steps,
    )

    renew_clones = [copy.deepcopy(located.renew_pre_state) for _ in range(repeat_count)]
    renew_samples_ms = _benchmark_operation(
        renew_clones,
        lambda simulator: simulator.renew_hard_jobs_stage(),
    )

    soft_clones = [copy.deepcopy(located.soft_pre_state) for _ in range(repeat_count)]

    def _run_soft_stage(simulator: RuntimeSimulator) -> None:
        result = _select_and_commit_soft_schedule_stage(
            runtime_state=simulator.state,
            hard_tasks=simulator.hard_tasks,
            soft_tasks=simulator.soft_tasks,
            platform=simulator.platform,
            policy=simulator.policy,
            scheduling_method=simulator.scheduling_method,
            path_slack_update_history=simulator.path_slack_update_history,
            hard_safety_validation_mode=simulator.hard_safety_validation_mode,
            charge_ledger=simulator.hard_job_soft_delay_charge_ledger,
        )
        if result.submitted_batch is None:
            raise RuntimeError(
                "Soft-stage benchmark unexpectedly stopped submitting the previously "
                "identified FPGA batch."
            )

    soft_samples_ms = _benchmark_operation(soft_clones, _run_soft_stage)

    return ReplanningBenchmarkResult(
        chosen_seed=located.chosen_seed,
        requested_seed=requested_seed,
        soft_load_index=soft_load_index,
        soft_load_range=soft_load_range,
        repeat_count=repeat_count,
        max_simulation_steps=max_simulation_steps,
        task_count=len(located.workload.task_set.tasks),
        hard_task_count=len(located.workload.task_set.hard_tasks()),
        soft_task_count=len(located.workload.task_set.soft_tasks()),
        renew_trigger_time=located.renew_trigger_time,
        soft_replan_trigger_time=located.soft_replan_trigger_time,
        soft_replan_batch_size=located.soft_replan_batch_size,
        renew_replan_stats=_compute_stats(renew_samples_ms),
        soft_stage_replan_stats=_compute_stats(soft_samples_ms),
    )


def _result_to_text(result: ReplanningBenchmarkResult) -> str:
    """Render one benchmark result as a compact human-readable report."""

    return "\n".join(
        [
            "Replanning Overhead Benchmark",
            "",
            f"requested_seed={result.requested_seed}",
            f"chosen_seed={result.chosen_seed}",
            f"soft_load_index={result.soft_load_index}",
            f"soft_load_range={result.soft_load_range}",
            f"repeat_count={result.repeat_count}",
            f"max_simulation_steps={result.max_simulation_steps}",
            f"task_count={result.task_count}",
            f"hard_task_count={result.hard_task_count}",
            f"soft_task_count={result.soft_task_count}",
            f"renew_trigger_time={result.renew_trigger_time}",
            f"soft_replan_trigger_time={result.soft_replan_trigger_time}",
            f"soft_replan_batch_size={result.soft_replan_batch_size}",
            "",
            "renew_hard_jobs_stage_ms",
            (
                f"  mean={result.renew_replan_stats.mean_ms:.6f} "
                f"median={result.renew_replan_stats.median_ms:.6f} "
                f"min={result.renew_replan_stats.min_ms:.6f} "
                f"max={result.renew_replan_stats.max_ms:.6f} "
                f"stdev={result.renew_replan_stats.stdev_ms:.6f}"
            ),
            "",
            "soft_stage_replan_ms",
            (
                f"  mean={result.soft_stage_replan_stats.mean_ms:.6f} "
                f"median={result.soft_stage_replan_stats.median_ms:.6f} "
                f"min={result.soft_stage_replan_stats.min_ms:.6f} "
                f"max={result.soft_stage_replan_stats.max_ms:.6f} "
                f"stdev={result.soft_stage_replan_stats.stdev_ms:.6f}"
            ),
            "",
            "Notes:",
            "- renew_hard_jobs_stage_ms measures one renew-triggered hard-schedule replan call.",
            "- soft_stage_replan_ms measures one full _select_and_commit_soft_schedule_stage(...) call",
            "  that actually submits a soft FPGA batch and triggers hard-schedule replanning.",
            "- deepcopy/setup cost is excluded from the timed section.",
        ]
    ) + "\n"


def _write_outputs(
    *,
    results_dir: Path,
    result: ReplanningBenchmarkResult,
) -> None:
    """Persist one benchmark result as JSON and TXT."""

    results_dir.mkdir(parents=True, exist_ok=True)
    stem = (
        f"soft_load{result.soft_load_index}"
        f"_requested{result.requested_seed}"
        f"_chosen{result.chosen_seed}"
    )
    json_path = results_dir / f"{stem}.json"
    txt_path = results_dir / f"{stem}.txt"
    json_path.write_text(
        json.dumps(asdict(result), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    txt_path.write_text(_result_to_text(result), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark one renew-triggered and one soft-stage-triggered replanning cost."
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=123,
        help="First seed to try when searching for one benchmarkable workload.",
    )
    parser.add_argument(
        "--soft-load-index",
        type=int,
        default=4,
        help="1-based index into experiment1.SOFT_LOAD_RANGES.",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=DEFAULT_REPEAT_COUNT,
        help="Number of timing repetitions for each replanning path.",
    )
    parser.add_argument(
        "--search-seed-count",
        type=int,
        default=DEFAULT_SEARCH_SEED_COUNT,
        help="How many consecutive seeds to search starting from --seed.",
    )
    parser.add_argument(
        "--max-simulation-steps",
        type=int,
        default=DEFAULT_MAX_SIMULATION_STEPS,
        help="Maximum simulated runtime steps used to search for trigger points.",
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=DEFAULT_RESULTS_DIR,
        help="Directory used to store the benchmark json/txt report.",
    )
    args = parser.parse_args()

    result = run_benchmark(
        requested_seed=args.seed,
        soft_load_index=args.soft_load_index,
        repeat_count=args.repeat,
        search_seed_count=args.search_seed_count,
        max_simulation_steps=args.max_simulation_steps,
    )
    _write_outputs(results_dir=args.results_dir, result=result)
    print(_result_to_text(result), end="")
    print(f"saved_results_dir={args.results_dir}", flush=True)


if __name__ == "__main__":
    main()
