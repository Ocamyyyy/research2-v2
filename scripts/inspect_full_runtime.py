"""Inspect the full mixed runtime loop until two hard-job completions are observed."""

from __future__ import annotations

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.inspect_renew_hard_jobs import format_hard_schedule_snapshot  # noqa: E402
from scripts.inspect_runtime_initial import (  # noqa: E402
    run_rta_for_attempt,
    write_runtime_initial_report,
)
from scripts.inspection_utils import (  # noqa: E402
    DualLogger,
    build_demo_platform,
    next_experiment_dir,
)
from src.hard_schedule import HardSchedule  # noqa: E402
from src.policy import SoftSchedulingPolicy  # noqa: E402
from src.runtime import RuntimeExecutionSnapshot, RuntimeSimulator, RuntimeStepResult  # noqa: E402
from src.runtime_trace import RuntimeTrace  # noqa: E402
from src.soft_schedule import SoftCPUActionCandidate, SoftFPGABatch  # noqa: E402
from src.workload import (  # noqa: E402
    HardTaskSetConfig,
    SoftTaskSetConfig,
    Task,
    TaskSet,
    generate_random_mixed_task_set,
)


MAX_TASK_SET_ATTEMPTS = 100
MAX_RUNTIME_STEPS = 5000
TARGET_COMPLETED_HARD_JOBS = 2
MAX_SOFT_STRUCTURE_RETRIES = 20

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

RESULTS_ROOT = Path("results") / "full_runtime_test"

POLICY = SoftSchedulingPolicy(
    weight_aoi=1.0,
    weight_progress=1.0,
    weight_queue=0.5,
    weight_reuse=0.5,
    weight_reconfiguration=0.25,
    weight_occupancy=0.25,
)


def _policy_lines() -> list[str]:
    return [
        "[POLICY]",
        f"weight_aoi={POLICY.weight_aoi}",
        f"weight_progress={POLICY.weight_progress}",
        f"weight_queue={POLICY.weight_queue}",
        f"weight_reuse={POLICY.weight_reuse}",
        f"weight_reconfiguration={POLICY.weight_reconfiguration}",
        f"weight_occupancy={POLICY.weight_occupancy}",
    ]


def _append_policy_block(output_path: Path) -> None:
    with output_path.open("a", encoding="utf-8") as handle:
        handle.write("\n")
        for line in _policy_lines():
            handle.write(line + "\n")


def _soft_task_has_cpu_and_fpga(task: Task) -> bool:
    return bool(task.cpu_nodes()) and bool(task.fpga_nodes())


def _soft_source_cpu_exists(soft_tasks: list[Task]) -> bool:
    return any(task.nodes[0].is_cpu() for task in soft_tasks if 0 in task.nodes)


def build_task_set(seed: int, platform) -> TaskSet:
    """Generate one mixed task set whose every soft task has CPU and FPGA nodes."""

    for retry_index in range(MAX_SOFT_STRUCTURE_RETRIES):
        local_seed = seed + retry_index * 97
        hard_config = HardTaskSetConfig(
            task_count=HARD_TASK_COUNT,
            node_count_range=NODE_COUNT_RANGE,
            period_range=PERIOD_RANGE,
            deadline_ratio_range=HARD_DEADLINE_RATIO_RANGE,
            node_load_ratio_range=HARD_NODE_LOAD_RATIO_RANGE,
            fpga_node_ratio=FPGA_NODE_RATIO,
            reconfiguration_ratio_range=RECONFIGURATION_RATIO_RANGE,
            edge_probability=EDGE_PROBABILITY,
            seed=local_seed,
            phase_values=[7, 5, 0],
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
            seed=local_seed + 1,
            phase_values=list(range(SOFT_TASK_COUNT)),
        )
        task_set = generate_random_mixed_task_set(
            hard_config=hard_config,
            soft_config=soft_config,
            platform=platform,
            hard_priority_generate=PRIORITY_GENERATE,
        )
        soft_tasks = task_set.soft_tasks()
        if (
            soft_tasks
            and all(_soft_task_has_cpu_and_fpga(task) for task in soft_tasks)
            and _soft_source_cpu_exists(soft_tasks)
        ):
            return task_set

    raise RuntimeError(
        "Failed to generate a mixed task set where every soft task contains "
        "at least one CPU node and one FPGA node."
    )


def _format_cpu_action(action: SoftCPUActionCandidate) -> str:
    return (
        f"cpu_action cpu={action.cpu_id} task={action.ready_entry.node.task_id} "
        f"job={action.ready_entry.node.job_id} node={action.ready_entry.node.node_id} "
        f"remaining_before={action.ready_entry.remaining_time}"
    )


def _format_soft_decision_lines(step_result: RuntimeStepResult) -> list[str]:
    lines = ["[SOFT DECISION]", f"cpu_action_count={len(step_result.soft_cpu_actions)}"]
    for action in step_result.soft_cpu_actions:
        lines.append(_format_cpu_action(action))

    lines.append(f"fpga_batch_selected={str(step_result.soft_fpga_batch is not None).lower()}")
    if step_result.soft_fpga_batch is not None:
        candidate = step_result.soft_fpga_batch
        lines.append(
            f"fpga_batch_candidate task={candidate.task_id} node={candidate.node_id} "
            f"rp={candidate.target_rp_id} requires_reconfiguration="
            f"{str(candidate.requires_reconfiguration).lower()} batch_size={candidate.batch_size} "
            f"job_ids={[instance.job_id for instance in candidate.instances]}"
        )
    if step_result.submitted_fpga_batch is not None:
        submitted = step_result.submitted_fpga_batch
        lines.append(
            f"submitted_fpga_batch batch_id={submitted.batch_id} task={submitted.task_id} "
            f"node={submitted.node_id} rp_id={submitted.target_rp_id} "
            f"requires_reconfiguration={str(submitted.requires_reconfiguration).lower()} "
            f"job_ids={[instance.job_id for instance in submitted.instances]} "
            f"submit_time={submitted.submit_time} config_end_time={submitted.config_end_time} "
            f"execution_end_time={submitted.execution_end_time}"
        )
    return lines


def _format_snapshot_execution_lines(
    snapshot: RuntimeExecutionSnapshot,
    simulator: RuntimeSimulator,
) -> list[str]:
    lines = [f"[RESOURCE EXECUTION FOR [{snapshot.start},{snapshot.end})]"]
    for cpu_id in sorted(simulator.platform.cpu_ids()):
        lines.append(f"CPU {cpu_id}: {snapshot.resource_executions.get(cpu_id)}")
    for rp_id in sorted(simulator.platform.rp_ids()):
        lines.append(f"RP {rp_id}: {snapshot.resource_executions.get(rp_id)}")
    lines.append(f"REC {simulator.platform.rec.resource_id}: {snapshot.rec_execution}")
    return lines


def _format_active_soft_job_lines(simulator: RuntimeSimulator) -> list[str]:
    lines = ["[ACTIVE SOFT JOBS]"]
    if simulator.state is None:
        return lines
    active_jobs = list(simulator.state.iter_active_soft_jobs())
    if not active_jobs:
        lines.append("none")
        return lines
    for active_job in active_jobs:
        lines.append(
            f"task_id={active_job.task_id} job_id={active_job.job_id} "
            f"release_time={active_job.release_time} "
            f"completed_node_ids={sorted(active_job.completed_node_ids)} "
            f"completed_node_count={active_job.completed_node_count} "
            f"remaining_pred_count={active_job.remaining_pred_count} "
            f"completed={str(active_job.completed).lower()}"
        )
    return lines


def _format_soft_cpu_ready_queue_lines(simulator: RuntimeSimulator) -> list[str]:
    lines = ["[SOFT CPU READY QUEUES]"]
    if simulator.state is None:
        return lines
    for queue_key, queue in sorted(simulator.state.soft_cpu_ready_queues.items()):
        entries = [
            (entry.node.job_id, entry.remaining_time)
            for entry in queue
        ]
        lines.append(f"queue={queue_key} entries={entries}")
    return lines


def _format_soft_fpga_ready_queue_lines(simulator: RuntimeSimulator) -> list[str]:
    lines = ["[SOFT FPGA READY QUEUES]"]
    if simulator.state is None:
        return lines
    for queue_key, queue in sorted(simulator.state.soft_fpga_ready_queues.items()):
        lines.append(f"queue={queue_key} job_ids={[entry.job_id for entry in queue]}")
    return lines


def _format_soft_fpga_schedule_lines(simulator: RuntimeSimulator) -> list[str]:
    lines = ["[SOFT FPGA SCHEDULE]"]
    if simulator.state is None or len(simulator.state.soft_fpga_schedule) == 0:
        lines.append("none")
        return lines
    for batch in simulator.state.soft_fpga_schedule:
        lines.append(
            f"batch_id={batch.batch_id} task_id={batch.task_id} node_id={batch.node_id} "
            f"rp_id={batch.target_rp_id} job_ids={[instance.job_id for instance in batch.instances]} "
            f"submit_time={batch.submit_time} config_end_time={batch.config_end_time} "
            f"execution_end_time={batch.execution_end_time} "
            f"requires_reconfiguration={str(batch.requires_reconfiguration).lower()}"
        )
    return lines


def _format_aoi_lines(simulator: RuntimeSimulator, step_time: int) -> list[str]:
    lines = ["[AOI STATE]"]
    if simulator.state is None:
        return lines
    for task_id in sorted(simulator.state.latest_valid_release_times):
        latest_release = simulator.state.latest_valid_release_times[task_id]
        current_aoi = "undefined" if latest_release is None else step_time - latest_release
        lines.append(
            f"task_id={task_id} latest_valid_release_time={latest_release} current_aoi={current_aoi}"
        )
    return lines


def _format_stage_result_lines(step_result: RuntimeStepResult) -> list[str]:
    return [
        "[STAGE RESULT]",
        f"hard_renew_fired={str(step_result.hard_renew_fired).lower()}",
        f"time_after_step={step_result.next_time}",
    ]


def _write_runtime_record_header(logger: DualLogger) -> None:
    logger.log("[FULL RUNTIME RECORD]")
    for line in _policy_lines():
        logger.log(line)


def _log_step(
    logger: DualLogger,
    simulator: RuntimeSimulator,
    task_set: TaskSet,
    step_result: RuntimeStepResult,
) -> None:
    logger.log(f"[TIME {step_result.time}]")
    for section in [
        _format_stage_result_lines(step_result),
        _format_soft_decision_lines(step_result),
        _format_snapshot_execution_lines(step_result.execution_snapshot, simulator),
        _format_active_soft_job_lines(simulator),
        _format_soft_cpu_ready_queue_lines(simulator),
        _format_soft_fpga_ready_queue_lines(simulator),
        _format_soft_fpga_schedule_lines(simulator),
        _format_aoi_lines(simulator, step_result.time),
        ["[HARD SCHEDULE STATE]", *format_hard_schedule_snapshot(simulator.state, task_set=task_set)],  # type: ignore[arg-type]
    ]:
        for line in section:
            logger.log(line)
    logger.log("")


def append_summary_line(
    summary_lines: list[str],
    attempt_index: int,
    seed: int,
    hard_fully_schedulable: bool,
    *,
    runtime_initialized: bool = False,
    completed_hard_job_count: int | None = None,
    stop_time: int | None = None,
) -> None:
    parts = [
        f"attempt_{attempt_index}",
        f"seed={seed}",
        f"hard_fully_schedulable={str(hard_fully_schedulable).lower()}",
        f"runtime_initialized={str(runtime_initialized).lower()}",
        f"hard_task_count={HARD_TASK_COUNT}",
        f"soft_task_count={SOFT_TASK_COUNT}",
    ]
    if completed_hard_job_count is not None:
        parts.append(f"completed_hard_job_count={completed_hard_job_count}")
    if stop_time is not None:
        parts.append(f"stop_time={stop_time}")
    summary_lines.append(" ".join(parts))


def _count_completed_jobs_renewed_in_step(
    before_job_keys: set[tuple[int, int]],
    after_job_keys: set[tuple[int, int]],
) -> int:
    """Count how many completed hard jobs were renewed during one simulator step."""

    return len(before_job_keys - after_job_keys)


def _run_runtime_until_two_hard_jobs_complete(
    *,
    simulator: RuntimeSimulator,
    task_set: TaskSet,
    attempt_dir: Path,
) -> tuple[int, int, bool, bool, bool]:
    trace = RuntimeTrace()
    logger = DualLogger(attempt_dir / "runtime_record.txt")
    saw_soft_job = False
    saw_soft_decision = False
    completed_hard_job_count = 0
    try:
        _write_runtime_record_header(logger)
        for _ in range(MAX_RUNTIME_STEPS):
            if simulator.state is None or simulator.state.hard_schedule is None:
                raise RuntimeError("Runtime inspection requires an initialized hard schedule.")
            before_job_keys = set(simulator.state.hard_schedule.jobs)
            step_result = simulator.step()
            if simulator.state.hard_schedule is None:
                raise RuntimeError("Hard schedule disappeared during full runtime inspection.")
            after_job_keys = set(simulator.state.hard_schedule.jobs)
            completed_hard_job_count += _count_completed_jobs_renewed_in_step(
                before_job_keys,
                after_job_keys,
            )
            trace.record_interval(
                step_result.execution_snapshot,
                hard_tasks=task_set.hard_tasks(),
                soft_tasks=task_set.soft_tasks(),
                platform=simulator.platform,
            )
            if simulator.state is not None and any(simulator.state.iter_active_soft_jobs()):
                saw_soft_job = True
            if (
                step_result.soft_cpu_actions
                or step_result.soft_fpga_batch is not None
                or step_result.submitted_fpga_batch is not None
            ):
                saw_soft_decision = True
            _log_step(logger, simulator, task_set, step_result)
            if completed_hard_job_count >= TARGET_COMPLETED_HARD_JOBS:
                trace.visualize(
                    platform=simulator.platform,
                    output_path=attempt_dir / "runtime_execution_timeline.png",
                    show=False,
                )
                saw_soft_execution = any(
                    slice_.execution_kind in {"soft_cpu_node", "soft_fpga_batch"}
                    for slice_ in trace.slices
                )
                return (
                    completed_hard_job_count,
                    step_result.next_time,
                    saw_soft_job,
                    saw_soft_decision,
                    saw_soft_execution,
                )
    finally:
        logger.close()

    raise RuntimeError(
        "The full-runtime inspection did not observe enough completed hard jobs within "
        f"MAX_RUNTIME_STEPS={MAX_RUNTIME_STEPS}: "
        f"completed_hard_job_count={completed_hard_job_count}, "
        f"target={TARGET_COMPLETED_HARD_JOBS}."
    )


def main() -> None:
    """Run the mixed end-to-end runtime inspection until two hard jobs complete."""

    experiment_dir = next_experiment_dir(RESULTS_ROOT)
    platform = build_demo_platform(cpu_count=CPU_COUNT, rp_count=RP_COUNT)
    summary_lines: list[str] = []
    successful_attempt: int | None = None
    successful_seed: int | None = None
    completed_hard_job_count: int | None = None
    stop_time: int | None = None

    for attempt_index in range(1, MAX_TASK_SET_ATTEMPTS + 1):
        seed = RANDOM_SEED + attempt_index - 1
        attempt_dir = experiment_dir / f"attempt_{attempt_index}"
        attempt_dir.mkdir(parents=True, exist_ok=False)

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
                logger.log("[FULL RUNTIME INITIALIZATION SKIPPED]")
                logger.log("reason = hard task set is not fully schedulable")
                for line in _policy_lines():
                    logger.log(line)
            finally:
                logger.close()
            continue

        simulator = RuntimeSimulator(
            hard_tasks=task_set.hard_tasks(),
            soft_tasks=task_set.soft_tasks(),
            platform=platform,
            hard_rta_result=rta_result,
            policy=POLICY,
        )
        runtime_state = simulator.initialize()
        if runtime_state.hard_schedule is None:
            raise ValueError("Runtime initialization must produce hard_schedule.")
        if not isinstance(runtime_state.hard_schedule, HardSchedule):
            raise TypeError("runtime_state.hard_schedule must be a HardSchedule.")

        runtime_state.hard_schedule.visualize(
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
            hard_schedule=runtime_state.hard_schedule,
            task_set=task_set,
        )
        _append_policy_block(attempt_dir / "runtime_initial_report.txt")

        (
            completed_hard_job_count,
            stop_time,
            saw_soft_job,
            saw_soft_decision,
            saw_soft_execution,
        ) = _run_runtime_until_two_hard_jobs_complete(
            simulator=simulator,
            task_set=task_set,
            attempt_dir=attempt_dir,
        )
        if not (saw_soft_job and saw_soft_decision and saw_soft_execution):
            append_summary_line(
                summary_lines,
                attempt_index,
                seed,
                hard_fully_schedulable,
                runtime_initialized=True,
                completed_hard_job_count=completed_hard_job_count,
                stop_time=stop_time,
            )
            continue

        renewed_schedule = simulator.state.hard_schedule
        if renewed_schedule is None:
            raise RuntimeError("Hard schedule disappeared after renew.")
        renewed_schedule.visualize(
            tasks=task_set.hard_tasks(),
            platform=platform,
            output_path=attempt_dir / "renewed_hard_schedule.png",
            show=False,
        )

        append_summary_line(
            summary_lines,
            attempt_index,
            seed,
            hard_fully_schedulable,
            runtime_initialized=True,
            completed_hard_job_count=completed_hard_job_count,
            stop_time=stop_time,
        )
        successful_attempt = attempt_index
        successful_seed = seed
        break

    summary_path = experiment_dir / "summary.txt"
    with summary_path.open("w", encoding="utf-8") as handle:
        for line in _policy_lines():
            handle.write(line + "\n")
        for line in summary_lines:
            handle.write(line + "\n")
        if successful_attempt is None or successful_seed is None:
            handle.write("success=false\n")
            handle.write(f"attempt_count={MAX_TASK_SET_ATTEMPTS}\n")
            raise RuntimeError(
                "No fully schedulable hard task set was found for full runtime inspection."
            )
        handle.write("success=true\n")
        handle.write(f"successful_attempt={successful_attempt}\n")
        handle.write(f"successful_seed={successful_seed}\n")
        handle.write(f"completed_hard_job_count={completed_hard_job_count}\n")
        handle.write(f"stop_time={stop_time}\n")
        handle.write(
            f"initial_schedule_image=attempt_{successful_attempt}/initial_hard_schedule.png\n"
        )
        handle.write(
            f"renewed_schedule_image=attempt_{successful_attempt}/renewed_hard_schedule.png\n"
        )
        handle.write(
            f"runtime_timeline=attempt_{successful_attempt}/runtime_execution_timeline.png\n"
        )
        handle.write(f"runtime_record=attempt_{successful_attempt}/runtime_record.txt\n")


if __name__ == "__main__":
    main()
