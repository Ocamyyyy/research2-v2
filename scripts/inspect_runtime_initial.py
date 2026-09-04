"""Inspect mixed runtime initialization and the initial static hard schedule."""

from __future__ import annotations

from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.inspection_utils import (
    DualLogger,
    build_demo_platform,
    build_rta_progress_printer,
    next_experiment_dir,
    print_workload_summary,
)
from src.hard_rta import HardRTAResult, analyze_hard_task_set
from src.hard_schedule import HardSchedule
from src.runtime import initialize_runtime
from src.soft_schedule import SoftFPGASchedule
from src.workload import (
    HardTaskSetConfig,
    SoftTaskSetConfig,
    TaskSet,
    generate_random_mixed_task_set,
)


MAX_TASK_SET_ATTEMPTS = 100

CPU_COUNT = 2
RP_COUNT = 2

HARD_TASK_COUNT = 3
SOFT_TASK_COUNT = 2

NODE_COUNT_RANGE = (10, 20)
PERIOD_RANGE = (100, 1000)

HARD_DEADLINE_RATIO_RANGE = (0.7, 0.95)
HARD_NODE_LOAD_RATIO_RANGE = (0.15, 0.35)

SOFT_NODE_LOAD_RATIO_RANGE = (0.15, 0.35)
SOFT_MAX_ACTIVE_JOBS_RANGE = (1, 3)

FPGA_NODE_RATIO = 0.4
RECONFIGURATION_RATIO_RANGE = (0.1, 0.5)
EDGE_PROBABILITY = 0.25

RANDOM_SEED = 123
PRIORITY_GENERATE = "EDF"

ILP_PROGRESS_INTERVAL_SECONDS = 2.0
RESULTS_ROOT = Path("results") / "runtime_initial_test"


def build_task_set(seed: int, platform) -> TaskSet:
    """Generate one mixed hard/soft task set for manual initialization inspection."""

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
    attempt_dir: Path,
    task_set: TaskSet,
) -> HardRTAResult:
    """Run one full hard RTA attempt and persist the text report."""

    logger = DualLogger(attempt_dir / "hard_rta_report.txt")
    try:
        task_by_id = {task.task_id: task for task in task_set.tasks}
        logger.log("")
        logger.log(f"########## ATTEMPT {attempt_dir.name} ##########")
        logger.log(f"priority_generate = {PRIORITY_GENERATE}")
        print_workload_summary(task_set, logger)

        total_start = time.perf_counter()
        result = analyze_hard_task_set(
            task_set.hard_tasks(),
            progress_callback=build_rta_progress_printer(task_by_id, logger),
            ilp_progress_interval_seconds=ILP_PROGRESS_INTERVAL_SECONDS,
        )
        total_elapsed = time.perf_counter() - total_start

        logger.log("=" * 80)
        logger.log("[HARD RTA COMPLETE]")
        logger.log(f"  task_count             = {len(result.task_results)}")
        logger.log(f"  task_set_schedulable   = {'YES' if result.schedulable else 'NO'}")
        logger.log(f"  total_elapsed          = {total_elapsed:.2f}s")
        logger.log("=" * 80)
        return result
    finally:
        logger.close()


def write_runtime_initial_report(
    *,
    output_path: Path,
    attempt_index: int,
    seed: int,
    runtime_state,
    hard_schedule: HardSchedule,
    task_set: TaskSet,
    schedule_image_name: str = "initial_hard_schedule.png",
) -> None:
    """Write one detailed mixed runtime-initialization inspection report."""

    hard_tasks = task_set.hard_tasks()
    soft_tasks = task_set.soft_tasks()
    task_by_id = {task.task_id: task for task in hard_tasks}

    cpu_interval_count = 0
    fpga_node_count = 0
    minimum_schedule_start: int | None = None
    maximum_schedule_end: int | None = None

    with output_path.open("w", encoding="utf-8") as handle:
        handle.write("[MIXED RUNTIME INITIALIZATION COMPLETE]\n")
        handle.write(f"attempt_index={attempt_index}\n")
        handle.write(f"seed={seed}\n")
        handle.write(f"hard_task_count={len(hard_tasks)}\n")
        handle.write(f"soft_task_count={len(soft_tasks)}\n")
        handle.write(f"hard_job_count={len(hard_schedule.jobs)}\n")
        handle.write(f"soft_fpga_schedule_batch_count={len(runtime_state.soft_fpga_schedule)}\n")
        handle.write(
            f"active_soft_job_count={sum(len(task_jobs) for task_jobs in runtime_state.active_soft_jobs.values())}\n"
        )
        handle.write(
            f"soft_cpu_ready_entry_count={sum(len(queue) for queue in runtime_state.soft_cpu_ready_queues.values())}\n"
        )
        handle.write(
            f"soft_fpga_ready_ref_count={sum(len(queue) for queue in runtime_state.soft_fpga_ready_queues.values())}\n"
        )
        handle.write(f"next_batch_id={runtime_state.next_batch_id}\n")

        for (_, _), job_schedule in sorted(hard_schedule.jobs.items()):
            task = task_by_id[job_schedule.job.task_id]
            handle.write("[HARD JOB]\n")
            handle.write(f"task_id={job_schedule.job.task_id}\n")
            handle.write(f"job_id={job_schedule.job.job_id}\n")
            handle.write(f"release_time={job_schedule.job.release_time}\n")
            handle.write(f"absolute_deadline={job_schedule.job.absolute_deadline}\n")
            handle.write(f"path_slack={job_schedule.job.path_slack}\n")

            for node_id, node_entry in sorted(job_schedule.node_schedules.items()):
                node = task.nodes[node_id]
                if node.is_cpu():
                    intervals = [(item.start, item.end) for item in node_entry.cpu_intervals]
                    cpu_interval_count += len(intervals)
                    for start, end in intervals:
                        minimum_schedule_start = start if minimum_schedule_start is None else min(minimum_schedule_start, start)
                        maximum_schedule_end = end if maximum_schedule_end is None else max(maximum_schedule_end, end)
                    handle.write("[NODE]\n")
                    handle.write(f"task_id={job_schedule.job.task_id}\n")
                    handle.write(f"job_id={job_schedule.job.job_id}\n")
                    handle.write(f"node_id={node_id}\n")
                    handle.write("type=CPU\n")
                    handle.write(f"resource={node.mapped_resource}\n")
                    handle.write(f"intervals={intervals}\n")
                    continue

                fpga_node_count += 1
                if node_entry.fpga_interval is None:
                    raise ValueError("Runtime initialization report requires fpga_interval.")
                fpga_interval = node_entry.fpga_interval
                minimum_schedule_start = (
                    fpga_interval.config_start
                    if minimum_schedule_start is None
                    else min(minimum_schedule_start, fpga_interval.config_start)
                )
                maximum_schedule_end = (
                    fpga_interval.execution_end
                    if maximum_schedule_end is None
                    else max(maximum_schedule_end, fpga_interval.execution_end)
                )
                handle.write("[NODE]\n")
                handle.write(f"task_id={job_schedule.job.task_id}\n")
                handle.write(f"job_id={job_schedule.job.job_id}\n")
                handle.write(f"node_id={node_id}\n")
                handle.write("type=FPGA\n")
                handle.write(f"resource={node.mapped_resource}\n")
                handle.write(f"config_interval=({fpga_interval.config_start}, {fpga_interval.config_end})\n")
                handle.write(f"execution_interval=({fpga_interval.config_end}, {fpga_interval.execution_end})\n")
                handle.write(f"rp_occupancy=({fpga_interval.config_start}, {fpga_interval.execution_end})\n")

        handle.write(f"scheduled_cpu_interval_count={cpu_interval_count}\n")
        handle.write(f"scheduled_fpga_node_count={fpga_node_count}\n")
        handle.write(f"minimum_schedule_start={minimum_schedule_start}\n")
        handle.write(f"maximum_schedule_end={maximum_schedule_end}\n")

        for task in soft_tasks:
            handle.write("[SOFT TASK TEMPLATE]\n")
            handle.write(f"task_id={task.task_id}\n")
            handle.write(f"period={task.period}\n")
            handle.write(f"phase={task.phase}\n")
            handle.write(f"max_active_jobs={task.max_active_jobs}\n")
            handle.write(f"cpu_node_ids={sorted(node.node_id for node in task.cpu_nodes())}\n")
            handle.write(f"fpga_node_ids={sorted(node.node_id for node in task.fpga_nodes())}\n")
            handle.write(f"next_soft_job_id={runtime_state.next_soft_job_ids[task.task_id]}\n")

        for (task_id, node_id), queue in sorted(runtime_state.soft_cpu_ready_queues.items()):
            handle.write("[SOFT CPU READY QUEUE]\n")
            handle.write(f"task_id={task_id}\n")
            handle.write(f"node_id={node_id}\n")
            handle.write("entry_type=SoftCPUReadyEntry\n")
            handle.write(f"length={len(queue)}\n")

        for (task_id, node_id), queue in sorted(runtime_state.soft_fpga_ready_queues.items()):
            mapped_rp = next(task.nodes[node_id].mapped_resource for task in soft_tasks if task.task_id == task_id)
            handle.write("[SOFT FPGA READY QUEUE]\n")
            handle.write(f"task_id={task_id}\n")
            handle.write(f"node_id={node_id}\n")
            handle.write("entry_type=SoftNodeInstanceRef\n")
            handle.write(f"mapped_rp={mapped_rp}\n")
            handle.write(f"length={len(queue)}\n")

        handle.write(f"runtime_time={runtime_state.time}\n")
        handle.write(
            "runtime_resource_executions_all_idle="
            f"{all(execution is None for execution in runtime_state.resource_executions.values())}\n"
        )
        handle.write(f"runtime_rec_idle={runtime_state.rec_execution is None}\n")
        handle.write(f"rp_initial_state={runtime_state.rp_state}\n")
        handle.write(f"schedule_image_path={schedule_image_name}\n")


def append_summary_line(
    summary_lines: list[str],
    attempt_index: int,
    seed: int,
    hard_fully_schedulable: bool,
    *,
    runtime_initialized: bool = False,
) -> None:
    """Append one compact mixed-attempt summary line."""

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
    """Run the manual mixed runtime-initialization inspection workflow."""

    experiment_dir = next_experiment_dir(RESULTS_ROOT)
    platform = build_demo_platform(cpu_count=CPU_COUNT, rp_count=RP_COUNT)
    summary_lines: list[str] = []
    successful_attempt: int | None = None
    successful_seed: int | None = None

    print("=" * 80, flush=True)
    print(f"[EXPERIMENT START] output_dir={experiment_dir.resolve()}", flush=True)
    print(f"  max_task_set_attempts = {MAX_TASK_SET_ATTEMPTS}", flush=True)
    print(f"  priority_generate     = {PRIORITY_GENERATE}", flush=True)
    print("=" * 80, flush=True)

    for attempt_index in range(1, MAX_TASK_SET_ATTEMPTS + 1):
        seed = RANDOM_SEED + attempt_index - 1
        attempt_dir = experiment_dir / f"attempt_{attempt_index}"
        attempt_dir.mkdir(parents=True, exist_ok=False)
        print(f"[ATTEMPT] index={attempt_index} seed={seed}", flush=True)

        task_set = build_task_set(seed, platform)
        task_set.visualize(output_dir=attempt_dir, show=False)
        rta_result = run_rta_for_attempt(attempt_dir=attempt_dir, task_set=task_set)
        hard_fully_schedulable = (
            rta_result.schedulable
            and all(task_result.schedulable for task_result in rta_result.task_results.values())
        )

        if not hard_fully_schedulable:
            append_summary_line(summary_lines, attempt_index, seed, hard_fully_schedulable)
            logger = DualLogger(attempt_dir / "runtime_initial_report.txt")
            try:
                logger.log("[MIXED RUNTIME INITIALIZATION SKIPPED]")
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
        if not isinstance(runtime_state.hard_schedule, HardSchedule):
            raise TypeError("runtime_state.hard_schedule must be a HardSchedule.")
        if not isinstance(runtime_state.soft_fpga_schedule, SoftFPGASchedule):
            raise TypeError("runtime_state.soft_fpga_schedule must be a SoftFPGASchedule.")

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

        append_summary_line(
            summary_lines,
            attempt_index,
            seed,
            hard_fully_schedulable,
            runtime_initialized=True,
        )
        successful_attempt = attempt_index
        successful_seed = seed
        print(
            f"[EXPERIMENT COMPLETE] successful_attempt={attempt_index} successful_seed={seed} "
            f"output_dir={experiment_dir.resolve()}",
            flush=True,
        )
        break

    summary_path = experiment_dir / "summary.txt"
    with summary_path.open("w", encoding="utf-8") as handle:
        for line in summary_lines:
            handle.write(line + "\n")
        if successful_attempt is not None and successful_seed is not None:
            handle.write("success=true\n")
            handle.write(f"successful_attempt={successful_attempt}\n")
            handle.write(f"successful_seed={successful_seed}\n")
            handle.write(f"schedule_image=attempt_{successful_attempt}/initial_hard_schedule.png\n")
        else:
            handle.write("success=false\n")
            handle.write(f"attempt_count={MAX_TASK_SET_ATTEMPTS}\n")
            raise RuntimeError(
                "No fully schedulable hard task set was found within the configured attempt limit."
            )


if __name__ == "__main__":
    main()
