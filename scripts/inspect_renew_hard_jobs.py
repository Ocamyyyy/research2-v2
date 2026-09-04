"""Inspect hard-job renew: step through time for a configurable number of renewals.

Inherits workload-generation and reporting from inspect_schedule_advancement.py.
At every time step both advance_schedule_stage and renew_hard_jobs_stage are called.
After each renew fires the script writes a per-renew schedule visualisation and report.
The simulation continues until RENEW_COUNT renewals have been observed.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import sys
import time as time_mod

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.inspect_runtime_initial import write_runtime_initial_report  # noqa: E402
from scripts.inspection_utils import (  # noqa: E402
    DualLogger,
    build_demo_platform,
    build_rta_progress_printer,
    next_experiment_dir,
    print_workload_summary,
)
from src.hard_rta import HardRTAResult, analyze_hard_task_set  # noqa: E402
from src.hard_schedule import HardSchedule  # noqa: E402
from src.model import NodeType  # noqa: E402
from src.platform import Platform  # noqa: E402
from src.runtime import (  # noqa: E402
    advance_schedule_stage,
    initialize_runtime,
    renew_hard_jobs_stage,
)
from src.runtime_state import RuntimeState  # noqa: E402
from src.workload import (  # noqa: E402
    HardTaskSetConfig,
    TaskSet,
    generate_random_hard_task_set,
)


# ── Top-level parameters ──────────────────────────────────────────────────────

RENEW_COUNT = 10          # number of hard-job renewals to observe before stopping

MAX_TASK_SET_ATTEMPTS = 30

CPU_COUNT = 2
RP_COUNT = 2

HARD_TASK_COUNT = 3

NODE_COUNT_RANGE = (5, 8)
PERIOD_RANGE = (100, 500)

HARD_DEADLINE_RATIO_RANGE = (0.7, 0.95)
HARD_NODE_LOAD_RATIO_RANGE = (0.12, 0.25)

FPGA_NODE_RATIO = 0.4
RECONFIGURATION_RATIO_RANGE = (0.1, 0.4)
EDGE_PROBABILITY = 0.25

RANDOM_SEED = 123
PRIORITY_GENERATE = "EDF"

ILP_PROGRESS_INTERVAL_SECONDS = 2.0
RESULTS_ROOT = Path("results") / "renew_hard_jobs_test"


# ── Workload helpers ──────────────────────────────────────────────────────────

def build_task_set(seed: int, platform: Platform) -> TaskSet:
    """Generate one random hard-only task set for renew inspection."""

    hard_config = HardTaskSetConfig(
        task_count=HARD_TASK_COUNT,
        node_count_range=NODE_COUNT_RANGE,
        period_range=PERIOD_RANGE,
        deadline_ratio_range=HARD_DEADLINE_RATIO_RANGE,
        node_load_ratio_range=HARD_NODE_LOAD_RATIO_RANGE,
        fpga_node_ratio=FPGA_NODE_RATIO,
        reconfiguration_ratio_range=RECONFIGURATION_RATIO_RANGE,
        edge_probability=EDGE_PROBABILITY,
        seed=seed,
        phase_values=[7, 5, 0],
    )
    return generate_random_hard_task_set(
        config=hard_config,
        platform=platform,
        priority_generate=PRIORITY_GENERATE,
    )


def run_rta_for_attempt(
    *,
    task_set: TaskSet,
    attempt_dir: Path,
) -> HardRTAResult:
    """Run hard RTA and persist the detailed report."""

    logger = DualLogger(attempt_dir / "hard_rta_report.txt")
    try:
        task_by_id = {task.task_id: task for task in task_set.tasks}
        logger.log(f"[ATTEMPT] {attempt_dir.name}")
        print_workload_summary(task_set, logger)
        start = time_mod.perf_counter()
        result = analyze_hard_task_set(
            task_set.hard_tasks(),
            progress_callback=build_rta_progress_printer(task_by_id, logger),
            ilp_progress_interval_seconds=ILP_PROGRESS_INTERVAL_SECONDS,
        )
        logger.log(
            f"[RTA COMPLETE] schedulable={result.schedulable} "
            f"elapsed={time_mod.perf_counter() - start:.2f}s"
        )
        return result
    finally:
        logger.close()


# ── Schedule snapshot helpers ─────────────────────────────────────────────────

def collect_schedule_time_bounds(schedule: HardSchedule) -> tuple[int, int]:
    """Return the minimum hard start time and maximum hard end time."""

    minimum_start: int | None = None
    maximum_end: int | None = None

    for job_schedule in schedule.jobs.values():
        for node_entry in job_schedule.node_schedules.values():
            for interval in node_entry.cpu_intervals:
                minimum_start = (
                    interval.start if minimum_start is None else min(minimum_start, interval.start)
                )
                maximum_end = (
                    interval.end if maximum_end is None else max(maximum_end, interval.end)
                )
            if node_entry.fpga_interval is not None:
                fpga_interval = node_entry.fpga_interval
                minimum_start = (
                    fpga_interval.config_start
                    if minimum_start is None
                    else min(minimum_start, fpga_interval.config_start)
                )
                maximum_end = (
                    fpga_interval.execution_end
                    if maximum_end is None
                    else max(maximum_end, fpga_interval.execution_end)
                )

    if minimum_start is None or maximum_end is None:
        raise ValueError("Hard schedule does not contain any remaining intervals.")
    return minimum_start, maximum_end


def format_runtime_snapshot(runtime_state: RuntimeState) -> list[str]:
    """Format one compact runtime-state snapshot after each advancement step."""

    hard_job_count = (
        0 if runtime_state.hard_schedule is None else len(runtime_state.hard_schedule.jobs)
    )
    return [
        f"time={runtime_state.time}",
        f"hard_job_count={hard_job_count}",
        f"resource_executions={runtime_state.resource_executions}",
        f"rec_execution={runtime_state.rec_execution}",
        f"rp_state={runtime_state.rp_state}",
        f"submitted_soft_batch_count={len(runtime_state.soft_fpga_schedule)}",
        f"active_soft_job_count={sum(len(j) for j in runtime_state.active_soft_jobs.values())}",
    ]


def format_hard_schedule_snapshot(
    runtime_state: RuntimeState,
    *,
    task_set: TaskSet,
) -> list[str]:
    """Format the remaining hard schedule after the current step (post-renew)."""

    if runtime_state.hard_schedule is None:
        return ["hard_schedule=None"]

    hard_task_by_id = {task.task_id: task for task in task_set.hard_tasks()}
    lines = [f"remaining_hard_job_count={len(runtime_state.hard_schedule.jobs)}"]

    if not runtime_state.hard_schedule.jobs:
        lines.append("remaining_hard_schedule_entries=[]")
        return lines

    for (task_id, job_id), job_schedule in sorted(runtime_state.hard_schedule.jobs.items()):
        lines.append(
            f"job=({task_id}, {job_id}) remaining_node_count={len(job_schedule.node_schedules)}"
        )
        task = hard_task_by_id[task_id]
        for node_id, node_entry in sorted(job_schedule.node_schedules.items()):
            node = task.nodes[node_id]
            if node.node_type is NodeType.CPU:
                intervals = [
                    (interval.start, interval.end) for interval in node_entry.cpu_intervals
                ]
                lines.append(
                    f"  cpu_node={node_id} resource={node.mapped_resource} "
                    f"remaining_intervals={intervals}"
                )
                continue

            fpga_interval = node_entry.fpga_interval
            if fpga_interval is None:
                lines.append(
                    f"  fpga_node={node_id} resource={node.mapped_resource} "
                    "remaining_interval=None"
                )
                continue
            lines.append(
                "  "
                f"fpga_node={node_id} resource={node.mapped_resource} "
                f"remaining_interval=({fpga_interval.config_start}, {fpga_interval.config_end}, "
                f"{fpga_interval.execution_end})"
            )
    return lines


def has_completed_hard_job(hard_schedule: HardSchedule) -> bool:
    """Return True when at least one hard job has an empty node_schedules dict."""

    return any(
        not job_schedule.node_schedules for job_schedule in hard_schedule.jobs.values()
    )


# ── Core simulation loop ──────────────────────────────────────────────────────

def write_runtime_record_with_renew(
    *,
    output_path: Path,
    runtime_state: RuntimeState,
    task_set: TaskSet,
    platform: Platform,
    hard_rta_result: HardRTAResult,
    renew_count: int,
    on_renew: Callable[[int, int], None],
) -> list[int]:
    """Step through time calling advance + renew at every tick for ``renew_count`` renewals.

    Logs every step to ``output_path`` in the same format as
    inspect_schedule_advancement.py, with two extra per-step fields:
    ``advance_called`` and ``renew_fired``.

    After each renew fires ``on_renew(renew_index, renew_time)`` is called so
    the caller can write per-renew artefacts before the simulation continues.

    Returns the list of times at which each renew fired.
    Raises RuntimeError if a renew does not fire before the safe schedule end.
    """

    if runtime_state.hard_schedule is None:
        raise ValueError("Runtime initialization must produce hard_schedule.")

    minimum_time, _ = collect_schedule_time_bounds(runtime_state.hard_schedule)
    logger = DualLogger(output_path)
    renews_completed = 0
    renew_times: list[int] = []

    try:
        logger.log("[SCHEDULE ADVANCEMENT WITH RENEW RECORD]")
        logger.log(f"start_time={minimum_time}")
        logger.log(f"renew_count={renew_count}")

        current_time = minimum_time
        while renews_completed < renew_count:
            # Recompute the safe upper bound from the current live schedule.
            hard_schedule = runtime_state.hard_schedule
            if hard_schedule is None:
                raise RuntimeError("Hard schedule disappeared during simulation.")
            _, safe_end = collect_schedule_time_bounds(hard_schedule)

            if current_time > safe_end:
                raise RuntimeError(
                    f"Reached time={current_time} beyond safe_end={safe_end} without renew "
                    f"{renews_completed + 1} firing.  "
                    "Adjust PERIOD_RANGE or NODE_COUNT_RANGE."
                )

            runtime_state.time = current_time

            advance_schedule_stage(
                runtime_state,
                hard_tasks=task_set.hard_tasks(),
                soft_tasks=task_set.soft_tasks(),
                platform=platform,
            )

            # Predict before calling renew whether it will actually modify runtime_state.
            hs = runtime_state.hard_schedule
            renew_fires = hs is not None and has_completed_hard_job(hs)

            renew_hard_jobs_stage(
                runtime_state,
                hard_tasks=task_set.hard_tasks(),
                platform=platform,
                hard_rta_result=hard_rta_result,
            )

            logger.log(f"[TIME {current_time}]")
            logger.log("  advance_called=true")
            logger.log(f"  renew_called=true renew_fired={str(renew_fires).lower()}")
            for line in format_runtime_snapshot(runtime_state):
                logger.log("  " + line)
            logger.log("  [HARD SCHEDULE STATE]")
            for line in format_hard_schedule_snapshot(runtime_state, task_set=task_set):
                logger.log("    " + line)

            if renew_fires:
                renews_completed += 1
                renew_times.append(current_time)
                logger.log(
                    f"  [RENEW COMPLETE] renew_index={renews_completed} "
                    f"time={current_time} total_renews_so_far={renews_completed}"
                )
                # Notify the caller so it can write per-renew artefacts.
                on_renew(renews_completed, current_time)

            current_time += 1

    finally:
        logger.close()

    return renew_times


# ── Summary helpers ───────────────────────────────────────────────────────────

def append_summary_line(
    summary_lines: list[str],
    attempt_index: int,
    seed: int,
    hard_fully_schedulable: bool,
    *,
    runtime_initialized: bool = False,
    renew_times: list[int] | None = None,
) -> None:
    """Append one compact attempt summary line."""

    parts = [
        f"attempt_{attempt_index}",
        f"seed={seed}",
        f"hard_fully_schedulable={str(hard_fully_schedulable).lower()}",
        f"runtime_initialized={str(runtime_initialized).lower()}",
        f"hard_task_count={HARD_TASK_COUNT}",
        "soft_task_count=0",
    ]
    if renew_times is not None:
        parts.append(f"renew_times={renew_times}")
    summary_lines.append(" ".join(parts))


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    """Run the hard-job renew inspection on the first fully schedulable task set found."""

    experiment_dir = next_experiment_dir(RESULTS_ROOT)
    platform = build_demo_platform(cpu_count=CPU_COUNT, rp_count=RP_COUNT)
    summary_lines: list[str] = []
    successful_attempt: int | None = None
    successful_seed: int | None = None

    for attempt_index in range(1, MAX_TASK_SET_ATTEMPTS + 1):
        seed = RANDOM_SEED + attempt_index - 1
        attempt_dir = experiment_dir / f"attempt_{attempt_index}"
        attempt_dir.mkdir(parents=True, exist_ok=False)

        task_set = build_task_set(seed, platform)
        task_set.visualize(output_dir=attempt_dir, show=False)
        rta_result = run_rta_for_attempt(task_set=task_set, attempt_dir=attempt_dir)
        hard_fully_schedulable = (
            rta_result.schedulable
            and all(r.schedulable for r in rta_result.task_results.values())
        )

        if not hard_fully_schedulable:
            append_summary_line(summary_lines, attempt_index, seed, hard_fully_schedulable)
            logger = DualLogger(attempt_dir / "runtime_initial_report.txt")
            try:
                logger.log("[RUNTIME INITIALIZATION SKIPPED]")
                logger.log("reason = hard task set is not fully schedulable")
            finally:
                logger.close()
            continue

        # Initialize runtime and write initial artefacts
        runtime_state = initialize_runtime(
            hard_tasks=task_set.hard_tasks(),
            soft_tasks=task_set.soft_tasks(),
            platform=platform,
            hard_rta_result=rta_result,
        )
        if runtime_state.hard_schedule is None:
            raise ValueError("Runtime initialization must produce hard_schedule.")

        initial_schedule = runtime_state.hard_schedule
        initial_schedule.visualize(
            tasks=task_set.hard_tasks(),
            platform=platform,
            output_path=attempt_dir / "initial_hard_schedule.png",
            show=False,
        )
        write_runtime_initial_report(
            output_path=attempt_dir / "runtime_initial_report.txt",
            attempt_index=attempt_index,
            seed=seed,
            runtime_state=runtime_state,
            hard_schedule=initial_schedule,
            task_set=task_set,
        )

        # Callback: write per-renew artefacts immediately after each renew fires.
        def on_renew(renew_index: int, renew_time: int) -> None:
            renewed = runtime_state.hard_schedule
            assert renewed is not None
            image_name = f"renewed_hard_schedule_{renew_index}.png"
            report_name = f"renewed_runtime_report_{renew_index}.txt"
            renewed.visualize(
                tasks=task_set.hard_tasks(),
                platform=platform,
                output_path=attempt_dir / image_name,
                show=False,
            )
            write_runtime_initial_report(
                output_path=attempt_dir / report_name,
                attempt_index=attempt_index,
                seed=seed,
                runtime_state=runtime_state,
                hard_schedule=renewed,
                task_set=task_set,
                schedule_image_name=image_name,
            )
            print(
                f"  [RENEW ARTEFACTS] renew_{renew_index} at time={renew_time} "
                f"-> {image_name}, {report_name}",
                flush=True,
            )

        renew_times = write_runtime_record_with_renew(
            output_path=attempt_dir / "runtime_record.txt",
            runtime_state=runtime_state,
            task_set=task_set,
            platform=platform,
            hard_rta_result=rta_result,
            renew_count=RENEW_COUNT,
            on_renew=on_renew,
        )

        append_summary_line(
            summary_lines,
            attempt_index,
            seed,
            hard_fully_schedulable,
            runtime_initialized=True,
            renew_times=renew_times,
        )
        successful_attempt = attempt_index
        successful_seed = seed
        break

    summary_path = experiment_dir / "summary.txt"
    with summary_path.open("w", encoding="utf-8") as handle:
        for line in summary_lines:
            handle.write(line + "\n")
        if successful_attempt is None or successful_seed is None:
            handle.write("success=false\n")
            handle.write(f"attempt_count={MAX_TASK_SET_ATTEMPTS}\n")
            raise RuntimeError(
                "No fully schedulable hard task set was found for renew inspection."
            )
        handle.write("success=true\n")
        handle.write(f"successful_attempt={successful_attempt}\n")
        handle.write(f"successful_seed={successful_seed}\n")
        handle.write(
            f"schedule_image=attempt_{successful_attempt}/initial_hard_schedule.png\n"
        )
        for i in range(1, RENEW_COUNT + 1):
            handle.write(
                f"renewed_schedule_image_{i}="
                f"attempt_{successful_attempt}/renewed_hard_schedule_{i}.png\n"
            )
        handle.write(f"runtime_record=attempt_{successful_attempt}/runtime_record.txt\n")


if __name__ == "__main__":
    main()
