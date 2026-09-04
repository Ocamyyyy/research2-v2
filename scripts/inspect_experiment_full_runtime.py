"""Inspect one experiment workload through 30 hard-job completions."""

from __future__ import annotations

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.inspect_experiment_workload import _write_workload_report  # noqa: E402
from scripts.inspect_full_runtime import (  # noqa: E402
    POLICY,
    _append_policy_block,
    _log_step,
    _policy_lines,
    _write_runtime_record_header,
)
from scripts.inspect_runtime_initial import run_rta_for_attempt, write_runtime_initial_report  # noqa: E402
from scripts.inspection_utils import build_demo_platform, next_experiment_dir  # noqa: E402
from src.hard_schedule import HardSchedule  # noqa: E402
from src.runtime import RuntimeSimulator  # noqa: E402
from src.runtime_trace import RuntimeTrace  # noqa: E402
from src.workload import (  # noqa: E402
    ExperimentWorkload,
    build_default_experiment_workload_config,
    generate_experiment_mixed_task_set,
)


MAX_TASK_SET_ATTEMPTS = 100
MAX_RUNTIME_STEPS = 200000
TARGET_COMPLETED_HARD_JOBS = 30
LOG_INITIAL_STEPS = 20
LOG_STRIDE = 500

CPU_COUNT = 4
RP_COUNT = 2

HARD_LOAD_RANGE = (0.1, 0.2)
SOFT_LOAD_RANGE = (0.2, 0.4)

RANDOM_SEED = 123
PRIORITY_GENERATE = None

RESULTS_ROOT = Path("results") / "experiment_full_runtime_test"


def build_workload(seed: int, platform) -> ExperimentWorkload:
    """Generate one paper-oriented mixed workload sample for runtime inspection."""

    config = build_default_experiment_workload_config(
        hard_per_task_load_range=HARD_LOAD_RANGE,
        soft_per_task_load_range=SOFT_LOAD_RANGE,
        seed=seed,
    )
    return generate_experiment_mixed_task_set(
        config=config,
        platform=platform,
        hard_priority_generate=PRIORITY_GENERATE,
    )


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
    """Append one compact experiment-runtime attempt summary line."""

    parts = [
        f"attempt_{attempt_index}",
        f"seed={seed}",
        f"hard_fully_schedulable={str(hard_fully_schedulable).lower()}",
        f"runtime_initialized={str(runtime_initialized).lower()}",
        f"target_completed_hard_jobs={TARGET_COMPLETED_HARD_JOBS}",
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


def _run_runtime_until_target_hard_jobs_complete(
    *,
    simulator: RuntimeSimulator,
    workload: ExperimentWorkload,
    attempt_dir: Path,
) -> tuple[int, int]:
    trace = RuntimeTrace()
    runtime_record_path = attempt_dir / "runtime_record.txt"
    from scripts.inspection_utils import DualLogger  # local import to mirror existing inspection pattern

    logger = DualLogger(runtime_record_path)
    completed_hard_job_count = 0
    try:
        _write_runtime_record_header(logger)
        for _ in range(MAX_RUNTIME_STEPS):
            if simulator.state is None or simulator.state.hard_schedule is None:
                raise RuntimeError("Experiment full-runtime inspection requires an initialized hard schedule.")
            before_job_keys = set(simulator.state.hard_schedule.jobs)
            step_result = simulator.step()
            if simulator.state.hard_schedule is None:
                raise RuntimeError("Hard schedule disappeared during experiment full-runtime inspection.")
            after_job_keys = set(simulator.state.hard_schedule.jobs)
            completed_hard_job_count += _count_completed_jobs_renewed_in_step(
                before_job_keys,
                after_job_keys,
            )
            trace.record_interval(
                step_result.execution_snapshot,
                hard_tasks=workload.task_set.hard_tasks(),
                soft_tasks=workload.task_set.soft_tasks(),
                platform=simulator.platform,
            )
            should_log_step = (
                step_result.time < LOG_INITIAL_STEPS
                or step_result.hard_renew_fired
                or step_result.soft_cpu_actions
                or step_result.soft_fpga_batch is not None
                or step_result.submitted_fpga_batch is not None
                or step_result.time % LOG_STRIDE == 0
            )
            if should_log_step:
                _log_step(logger, simulator, workload.task_set, step_result)
            if completed_hard_job_count >= TARGET_COMPLETED_HARD_JOBS:
                trace.visualize(
                    platform=simulator.platform,
                    output_path=attempt_dir / "runtime_execution_timeline.png",
                    show=False,
                )
                return completed_hard_job_count, step_result.next_time
    finally:
        logger.close()

    raise RuntimeError(
        "The experiment full-runtime inspection did not observe enough completed hard jobs within "
        f"MAX_RUNTIME_STEPS={MAX_RUNTIME_STEPS}: "
        f"completed_hard_job_count={completed_hard_job_count}, "
        f"target={TARGET_COMPLETED_HARD_JOBS}."
    )


def main() -> None:
    """Run one experiment workload through runtime until 30 hard jobs complete."""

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

        workload = build_workload(seed, platform)
        workload.task_set.visualize(output_dir=attempt_dir, show=False)
        _write_workload_report(attempt_dir / "workload_report.txt", workload, platform)
        rta_result = run_rta_for_attempt(attempt_dir=attempt_dir, task_set=workload.task_set)
        hard_fully_schedulable = (
            rta_result.schedulable
            and all(task_result.schedulable for task_result in rta_result.task_results.values())
        )

        if not hard_fully_schedulable:
            append_summary_line(summary_lines, attempt_index, seed, hard_fully_schedulable)
            (attempt_dir / "runtime_initial_report.txt").write_text(
                "[EXPERIMENT FULL RUNTIME INITIALIZATION SKIPPED]\n"
                "reason = hard task set is not fully schedulable\n",
                encoding="utf-8",
            )
            continue

        simulator = RuntimeSimulator(
            hard_tasks=workload.task_set.hard_tasks(),
            soft_tasks=workload.task_set.soft_tasks(),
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
            tasks=workload.task_set.hard_tasks(),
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
            task_set=workload.task_set,
        )
        _append_policy_block(attempt_dir / "runtime_initial_report.txt")

        completed_hard_job_count, stop_time = _run_runtime_until_target_hard_jobs_complete(
            simulator=simulator,
            workload=workload,
            attempt_dir=attempt_dir,
        )

        renewed_schedule = simulator.state.hard_schedule
        if renewed_schedule is None:
            raise RuntimeError("Hard schedule disappeared after renew.")
        renewed_schedule.visualize(
            tasks=workload.task_set.hard_tasks(),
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
                "No fully schedulable experiment workload was found for full runtime inspection."
            )
        handle.write("success=true\n")
        handle.write(f"successful_attempt={successful_attempt}\n")
        handle.write(f"successful_seed={successful_seed}\n")
        handle.write(f"target_completed_hard_jobs={TARGET_COMPLETED_HARD_JOBS}\n")
        handle.write(f"completed_hard_job_count={completed_hard_job_count}\n")
        handle.write(f"stop_time={stop_time}\n")
        handle.write(f"runtime_until_target_hard_job_completions={stop_time}\n")
        handle.write(
            f"initial_schedule_image=attempt_{successful_attempt}/initial_hard_schedule.png\n"
        )
        handle.write(
            f"renewed_schedule_image=attempt_{successful_attempt}/renewed_hard_schedule.png\n"
        )
        handle.write(
            f"runtime_timeline=attempt_{successful_attempt}/runtime_execution_timeline.png\n"
        )
        handle.write(f"workload_report=attempt_{successful_attempt}/workload_report.txt\n")
        handle.write(f"runtime_record=attempt_{successful_attempt}/runtime_record.txt\n")


if __name__ == "__main__":
    main()
