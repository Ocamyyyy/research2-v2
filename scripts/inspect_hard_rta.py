"""Inspect full hard RTA execution across many generated hard task sets.

This script is for manual inspection only. It generates a batch of hard task
sets, saves one DAG visualization set and one text report per task set, and
then runs the existing paper-level hard RTA implementation while printing task-,
path-, and ILP-level progress.
"""

from __future__ import annotations

from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.hard_rta import analyze_hard_task_set
from src.platform import Platform
from src.workload import HardTaskSetConfig, generate_random_hard_task_set
from scripts.inspection_utils import (
    DualLogger,
    build_demo_platform,
    build_rta_progress_printer,
    next_experiment_dir,
    print_workload_summary,
)


TASK_SET_RUN_COUNT = 100

CPU_COUNT = 2
RP_COUNT = 2

TASK_COUNT = 3
NODE_COUNT_RANGE = (10, 20)
PERIOD_RANGE = (100, 1000)
DEADLINE_RATIO_RANGE = (0.7, 0.95)
NODE_LOAD_RATIO_RANGE = (0.15, 0.35)
FPGA_NODE_RATIO = 0.4
RECONFIGURATION_RATIO_RANGE = (0.1, 0.5)
EDGE_PROBABILITY = 0.25
RANDOM_SEED = 123
PRIORITY_GENERATE = "EDF"

ILP_PROGRESS_INTERVAL_SECONDS = 2.0

RESULTS_ROOT = Path("results") / "hard_rta_test"



def run_one_task_set(
    task_set_index: int,
    experiment_dir: Path,
    platform: Platform,
) -> float:
    """Generate one task set, save its artifacts, run hard RTA, and return success rate."""

    task_set_dir = experiment_dir / f"task_set_{task_set_index}"
    task_set_dir.mkdir(parents=True, exist_ok=False)
    logger = DualLogger(task_set_dir / "hard_rta_report.txt")

    try:
        config = HardTaskSetConfig(
            task_count=TASK_COUNT,
            node_count_range=NODE_COUNT_RANGE,
            period_range=PERIOD_RANGE,
            deadline_ratio_range=DEADLINE_RATIO_RANGE,
            node_load_ratio_range=NODE_LOAD_RATIO_RANGE,
            fpga_node_ratio=FPGA_NODE_RATIO,
            reconfiguration_ratio_range=RECONFIGURATION_RATIO_RANGE,
            edge_probability=EDGE_PROBABILITY,
            seed=RANDOM_SEED + task_set_index - 1,
        )
        task_set = generate_random_hard_task_set(
            config=config,
            platform=platform,
            priority_generate=PRIORITY_GENERATE,
        )
        task_set.visualize(output_dir=task_set_dir, show=False)
        task_by_id = {task.task_id: task for task in task_set.tasks}

        logger.log("")
        logger.log(f"########## TASK SET {task_set_index} ##########")
        logger.log(f"priority_generate = {PRIORITY_GENERATE}")
        print_workload_summary(task_set, logger)

        total_start = time.perf_counter()
        result = analyze_hard_task_set(
            task_set.hard_tasks(),
            progress_callback=build_rta_progress_printer(task_by_id, logger),
            ilp_progress_interval_seconds=ILP_PROGRESS_INTERVAL_SECONDS,
        )
        total_elapsed = time.perf_counter() - total_start

        schedulable_tasks = [
            task_id for task_id, task_result in result.task_results.items() if task_result.schedulable
        ]
        unschedulable_tasks = [
            task_id for task_id, task_result in result.task_results.items() if not task_result.schedulable
        ]
        success_rate = len(schedulable_tasks) / max(1, len(result.task_results))

        logger.log("=" * 80)
        logger.log("[HARD RTA COMPLETE]")
        logger.log(f"  task_count             = {len(result.task_results)}")
        logger.log(f"  schedulable_tasks      = {len(schedulable_tasks)}")
        logger.log(f"  unschedulable_tasks    = {unschedulable_tasks}")
        logger.log(
            f"  task_set_schedulable   = {'YES' if result.schedulable else 'NO'}"
        )
        logger.log(f"  success_rate           = {success_rate:.6f}")
        logger.log(f"  total_elapsed          = {total_elapsed:.2f}s")
        logger.log("=" * 80)

        return success_rate
    finally:
        logger.close()


def write_experiment_summary(experiment_dir: Path, success_rates: list[float]) -> None:
    """Write one summary file for the whole experiment batch."""

    summary_path = experiment_dir / "summary.txt"
    average_success_rate = sum(success_rates) / max(1, len(success_rates))
    with summary_path.open("w", encoding="utf-8") as handle:
        for index, success_rate in enumerate(success_rates, start=1):
            handle.write(f"task_set_{index} success_rate={success_rate:.6f}\n")
        handle.write(f"average_success_rate={average_success_rate:.6f}\n")


def main() -> None:
    """Run the manual hard RTA inspection workflow."""

    experiment_dir = next_experiment_dir(RESULTS_ROOT)
    platform = build_demo_platform(cpu_count=CPU_COUNT, rp_count=RP_COUNT)
    success_rates: list[float] = []

    print("=" * 80, flush=True)
    print(f"[EXPERIMENT START] output_dir={experiment_dir.resolve()}", flush=True)
    print(f"  task_set_run_count = {TASK_SET_RUN_COUNT}", flush=True)
    print(f"  priority_generate  = {PRIORITY_GENERATE}", flush=True)
    print("=" * 80, flush=True)

    for task_set_index in range(1, TASK_SET_RUN_COUNT + 1):
        print(f"[BATCH] running task_set_{task_set_index}/{TASK_SET_RUN_COUNT}", flush=True)
        success_rate = run_one_task_set(task_set_index, experiment_dir, platform)
        success_rates.append(success_rate)
        print(
            f"[BATCH] finished task_set_{task_set_index}/{TASK_SET_RUN_COUNT} success_rate={success_rate:.6f}",
            flush=True,
        )

    write_experiment_summary(experiment_dir, success_rates)
    average_success_rate = sum(success_rates) / max(1, len(success_rates))
    print("=" * 80, flush=True)
    print(f"[EXPERIMENT COMPLETE] output_dir={experiment_dir.resolve()}", flush=True)
    print(f"  average_success_rate = {average_success_rate:.6f}", flush=True)
    print("=" * 80, flush=True)


if __name__ == "__main__":
    main()
