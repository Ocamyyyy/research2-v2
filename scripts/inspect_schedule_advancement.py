"""Inspect per-time hard schedule advancement from an initialized runtime state."""

from __future__ import annotations

from pathlib import Path
import sys
import time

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
from src.runtime import advance_schedule_stage, initialize_runtime  # noqa: E402
from src.runtime_state import RuntimeState  # noqa: E402
from src.workload import (  # noqa: E402
    HardTaskSetConfig,
    SoftTaskSetConfig,
    TaskSet,
    generate_random_hard_task_set,
    generate_random_mixed_task_set,
)


MAX_TASK_SET_ATTEMPTS = 30

CPU_COUNT = 2
RP_COUNT = 2

HARD_TASK_COUNT = 3
SOFT_TASK_COUNT = 0

NODE_COUNT_RANGE = (5, 8)
PERIOD_RANGE = (100, 500)

HARD_DEADLINE_RATIO_RANGE = (0.7, 0.95)
HARD_NODE_LOAD_RATIO_RANGE = (0.12, 0.25)

SOFT_NODE_LOAD_RATIO_RANGE = (0.12, 0.25)
SOFT_MAX_ACTIVE_JOBS_RANGE = (1, 3)

FPGA_NODE_RATIO = 0.4
RECONFIGURATION_RATIO_RANGE = (0.1, 0.4)
EDGE_PROBABILITY = 0.25

RANDOM_SEED = 123
PRIORITY_GENERATE = "EDF"

ILP_PROGRESS_INTERVAL_SECONDS = 2.0
RESULTS_ROOT = Path("results") / "schedule_advancement_test"


def build_task_set(seed: int, platform: Platform) -> TaskSet:
    """Generate one random task set for schedule-advancement inspection."""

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
        phase_values=[7,5,0]
    )
    if SOFT_TASK_COUNT == 0:
        return generate_random_hard_task_set(
            config=hard_config,
            platform=platform,
            priority_generate=PRIORITY_GENERATE,
        )

    soft_config = SoftTaskSetConfig(
        task_count=SOFT_TASK_COUNT,
        node_count_range=NODE_COUNT_RANGE,
        period_range=PERIOD_RANGE,
        node_load_ratio_range=SOFT_NODE_LOAD_RATIO_RANGE,
        fpga_node_ratio=FPGA_NODE_RATIO,
        reconfiguration_ratio_range=RECONFIGURATION_RATIO_RANGE,
        edge_probability=EDGE_PROBABILITY,
        max_active_jobs_range=SOFT_MAX_ACTIVE_JOBS_RANGE,
        seed=seed + 1,
    )
    return generate_random_mixed_task_set(
        hard_config=hard_config,
        soft_config=soft_config,
        platform=platform,
        hard_priority_generate=PRIORITY_GENERATE,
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
        start = time.perf_counter()
        result = analyze_hard_task_set(
            task_set.hard_tasks(),
            progress_callback=build_rta_progress_printer(task_by_id, logger),
            ilp_progress_interval_seconds=ILP_PROGRESS_INTERVAL_SECONDS,
        )
        logger.log(f"[RTA COMPLETE] schedulable={result.schedulable} elapsed={time.perf_counter() - start:.2f}s")
        return result
    finally:
        logger.close()


def collect_schedule_time_bounds(schedule: HardSchedule) -> tuple[int, int]:
    """Return the minimum hard start time and maximum hard end time."""

    minimum_start: int | None = None
    maximum_end: int | None = None

    for job_schedule in schedule.jobs.values():
        for node_entry in job_schedule.node_schedules.values():
            for interval in node_entry.cpu_intervals:
                minimum_start = interval.start if minimum_start is None else min(minimum_start, interval.start)
                maximum_end = interval.end if maximum_end is None else max(maximum_end, interval.end)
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
    """Format one compact runtime-state snapshot after schedule advancement."""

    hard_job_count = 0 if runtime_state.hard_schedule is None else len(runtime_state.hard_schedule.jobs)
    return [
        f"time={runtime_state.time}",
        f"hard_job_count={hard_job_count}",
        f"resource_executions={runtime_state.resource_executions}",
        f"rec_execution={runtime_state.rec_execution}",
        f"rp_state={runtime_state.rp_state}",
        f"submitted_soft_batch_count={len(runtime_state.soft_fpga_schedule)}",
        f"active_soft_job_count={sum(len(task_jobs) for task_jobs in runtime_state.active_soft_jobs.values())}",
    ]


def format_hard_schedule_snapshot(
    runtime_state: RuntimeState,
    *,
    task_set: TaskSet,
) -> list[str]:
    """Format the remaining hard schedule after the current advancement step."""

    if runtime_state.hard_schedule is None:
        return ["hard_schedule=None"]

    hard_task_by_id = {task.task_id: task for task in task_set.hard_tasks()}
    lines = [f"remaining_hard_job_count={len(runtime_state.hard_schedule.jobs)}"]

    if not runtime_state.hard_schedule.jobs:
        lines.append("remaining_hard_schedule_entries=[]")
        return lines

    for (task_id, job_id), job_schedule in sorted(runtime_state.hard_schedule.jobs.items()):
        lines.append(f"job=({task_id}, {job_id}) remaining_node_count={len(job_schedule.node_schedules)}")
        task = hard_task_by_id[task_id]
        for node_id, node_entry in sorted(job_schedule.node_schedules.items()):
            node = task.nodes[node_id]
            if node.node_type is NodeType.CPU:
                intervals = [(interval.start, interval.end) for interval in node_entry.cpu_intervals]
                lines.append(
                    f"  cpu_node={node_id} resource={node.mapped_resource} remaining_intervals={intervals}"
                )
                continue

            fpga_interval = node_entry.fpga_interval
            if fpga_interval is None:
                lines.append(
                    f"  fpga_node={node_id} resource={node.mapped_resource} remaining_interval=None"
                )
                continue
            lines.append(
                "  "
                f"fpga_node={node_id} resource={node.mapped_resource} "
                f"remaining_interval=({fpga_interval.config_start}, {fpga_interval.config_end}, "
                f"{fpga_interval.execution_end})"
            )
    return lines


def write_runtime_record(
    *,
    output_path: Path,
    runtime_state: RuntimeState,
    task_set: TaskSet,
    platform: Platform,
) -> None:
    """Advance the initialized runtime once per time unit and log each resulting state."""

    if runtime_state.hard_schedule is None:
        raise ValueError("Runtime initialization must produce hard_schedule.")

    minimum_time, maximum_time = collect_schedule_time_bounds(runtime_state.hard_schedule)
    logger = DualLogger(output_path)
    try:
        logger.log("[SCHEDULE ADVANCEMENT RECORD]")
        logger.log(f"start_time={minimum_time}")
        logger.log(f"end_time={maximum_time}")

        for current_time in range(minimum_time, maximum_time + 1):
            runtime_state.time = current_time
            advance_schedule_stage(
                runtime_state,
                hard_tasks=task_set.hard_tasks(),
                soft_tasks=task_set.soft_tasks(),
                platform=platform,
            )
            logger.log(f"[TIME {current_time}]")
            for line in format_runtime_snapshot(runtime_state):
                logger.log("  " + line)
            logger.log("  [HARD SCHEDULE STATE]")
            for line in format_hard_schedule_snapshot(runtime_state, task_set=task_set):
                logger.log("    " + line)
    finally:
        logger.close()


def append_summary_line(
    summary_lines: list[str],
    attempt_index: int,
    seed: int,
    hard_fully_schedulable: bool,
    *,
    runtime_initialized: bool = False,
) -> None:
    """Append one compact attempt summary line."""

    summary_lines.append(
        " ".join(
            [
                f"attempt_{attempt_index}",
                f"seed={seed}",
                f"hard_fully_schedulable={str(hard_fully_schedulable).lower()}",
                f"runtime_initialized={str(runtime_initialized).lower()}",
                f"hard_task_count={HARD_TASK_COUNT}",
                f"soft_task_count={SOFT_TASK_COUNT}",
            ]
        )
    )


def main() -> None:
    """Run the random hard-schedule advancement inspection workflow."""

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
            and all(task_result.schedulable for task_result in rta_result.task_results.values())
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

        runtime_state = initialize_runtime(
            hard_tasks=task_set.hard_tasks(),
            soft_tasks=task_set.soft_tasks(),
            platform=platform,
            hard_rta_result=rta_result,
        )
        if runtime_state.hard_schedule is None:
            raise ValueError("Runtime initialization must produce hard_schedule.")

        hard_schedule = runtime_state.hard_schedule
        hard_schedule.visualize(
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
            hard_schedule=hard_schedule,
            task_set=task_set,
        )
        write_runtime_record(
            output_path=attempt_dir / "runtime_record.txt",
            runtime_state=runtime_state,
            task_set=task_set,
            platform=platform,
        )

        append_summary_line(
            summary_lines,
            attempt_index,
            seed,
            hard_fully_schedulable,
            runtime_initialized=True,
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
                "No fully schedulable hard task set was found for schedule advancement inspection."
            )
        handle.write("success=true\n")
        handle.write(f"successful_attempt={successful_attempt}\n")
        handle.write(f"successful_seed={successful_seed}\n")
        handle.write(f"schedule_image=attempt_{successful_attempt}/initial_hard_schedule.png\n")
        handle.write(f"runtime_record=attempt_{successful_attempt}/runtime_record.txt\n")


if __name__ == "__main__":
    main()
