"""Generate and inspect random hard/soft DAG task sets from a main-style entry point.

Usage example:
    python scripts/inspect_workload.py --output-dir results/debug_dags --hard-task-count 3 --soft-task-count 2 --seed 123

This script is only for workload inspection. It prints a textual summary of the
generated workload and optionally saves one DAG figure per task.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.inspection_utils import build_demo_platform
from src.workload import (
    HardTaskSetConfig,
    SoftTaskSetConfig,
    generate_random_hard_task_set,
    generate_random_mixed_task_set,
)



def build_argument_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""

    parser = argparse.ArgumentParser(description="Inspect random hard/soft DAG workload generation.")
    parser.add_argument("--hard-task-count", type=int, default=3, help="Number of hard tasks to generate.")
    parser.add_argument("--soft-task-count", type=int, default=2, help="Number of soft tasks to generate.")
    parser.add_argument("--min-nodes", type=int, default=10, help="Minimum nodes per task.")
    parser.add_argument("--max-nodes", type=int, default=20, help="Maximum nodes per task.")
    parser.add_argument("--min-period", type=int, default=50, help="Minimum task period.")
    parser.add_argument("--max-period", type=int, default=500, help="Maximum task period.")
    parser.add_argument("--deadline-ratio-min", type=float, default=0.6, help="Minimum deadline ratio.")
    parser.add_argument("--deadline-ratio-max", type=float, default=0.9, help="Maximum deadline ratio.")
    parser.add_argument("--load-ratio-min", type=float, default=0.5, help="Minimum node-load ratio.")
    parser.add_argument("--load-ratio-max", type=float, default=0.8, help="Maximum node-load ratio.")
    parser.add_argument("--fpga-node-ratio", type=float, default=0.4, help="Probability of FPGA nodes.")
    parser.add_argument(
        "--reconfiguration-ratio-min",
        type=float,
        default=0.2,
        help="Minimum FPGA reconfiguration-to-execution ratio.",
    )
    parser.add_argument(
        "--reconfiguration-ratio-max",
        type=float,
        default=1.0,
        help="Maximum FPGA reconfiguration-to-execution ratio.",
    )
    parser.add_argument(
        "--max-active-jobs-min",
        type=int,
        default=1,
        help="Minimum max_active_jobs for generated soft tasks.",
    )
    parser.add_argument(
        "--max-active-jobs-max",
        type=int,
        default=3,
        help="Maximum max_active_jobs for generated soft tasks.",
    )
    parser.add_argument("--edge-probability", type=float, default=0.35, help="Forward-edge probability.")
    parser.add_argument("--seed", type=int, default=123, help="Random seed for reproducible generation.")
    parser.add_argument("--cpu-count", type=int, default=2, help="CPU count of the demo platform.")
    parser.add_argument("--rp-count", type=int, default=2, help="FPGA RP count of the demo platform.")
    parser.add_argument(
        "--hard-priority-generate",
        choices=["EDF", "random"],
        default="EDF",
        help="Priority ordering mode for hard tasks.",
    )
    parser.add_argument(
        "--hard-only",
        action="store_true",
        help="Generate only hard tasks and skip soft/mixed generation.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("results") / "debug_dags",
        help="Directory for saved DAG figures.",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Show matplotlib windows in addition to saving the figures.",
    )
    return parser


def print_task_set_summary(task_set) -> None:
    """Print a compact textual summary of the generated task set."""

    print(
        f"Generated {len(task_set.tasks)} tasks "
        f"(hard={len(task_set.hard_tasks())}, soft={len(task_set.soft_tasks())})."
    )
    for task in task_set.tasks:
        total_occupancy = sum(node.occupancy_time() for node in task.nodes.values())
        utilization = total_occupancy / task.period
        print(
            f"[Task {task.task_id}] criticality={task.criticality.name} period={task.period} "
            f"deadline={task.deadline} phase={task.phase} priority={task.priority} "
            f"max_active_jobs={task.max_active_jobs} nodes={len(task.nodes)} aggregate_work_ratio={utilization:.4f}"
        )
        print(
            f"  source={task.source_node_ids()} sink={task.sink_node_ids()} topo={task.topological_order()}"
        )
        for node_id in task.topological_order():
            node = task.nodes[node_id]
            print(
                "  "
                f"node={node.node_id} type={node.node_type.name} e={node.execution_time} "
                f"r={node.reconfiguration_time} c={node.occupancy_time()} "
                f"map={node.mapped_resource} bitstream={node.bitstream}"
            )


def main() -> None:
    """Run the workload inspection command."""

    parser = build_argument_parser()
    args = parser.parse_args()

    platform = build_demo_platform(cpu_count=args.cpu_count, rp_count=args.rp_count)
    hard_config = HardTaskSetConfig(
        task_count=args.hard_task_count,
        node_count_range=(args.min_nodes, args.max_nodes),
        period_range=(args.min_period, args.max_period),
        deadline_ratio_range=(args.deadline_ratio_min, args.deadline_ratio_max),
        node_load_ratio_range=(args.load_ratio_min, args.load_ratio_max),
        fpga_node_ratio=args.fpga_node_ratio,
        reconfiguration_ratio_range=(args.reconfiguration_ratio_min, args.reconfiguration_ratio_max),
        edge_probability=args.edge_probability,
        seed=args.seed,
    )
    soft_config = SoftTaskSetConfig(
        task_count=args.soft_task_count,
        node_count_range=(args.min_nodes, args.max_nodes),
        period_range=(args.min_period, args.max_period),
        node_load_ratio_range=(args.load_ratio_min, args.load_ratio_max),
        fpga_node_ratio=args.fpga_node_ratio,
        reconfiguration_ratio_range=(args.reconfiguration_ratio_min, args.reconfiguration_ratio_max),
        edge_probability=args.edge_probability,
        max_active_jobs_range=(args.max_active_jobs_min, args.max_active_jobs_max),
        seed=args.seed + 1,
    )

    if args.hard_only:
        priority_generate = None if args.hard_priority_generate == "random" else args.hard_priority_generate
        task_set = generate_random_hard_task_set(
            config=hard_config,
            platform=platform,
            priority_generate=priority_generate,
        )
    else:
        priority_generate = None if args.hard_priority_generate == "random" else args.hard_priority_generate
        task_set = generate_random_mixed_task_set(
            hard_config=hard_config,
            soft_config=soft_config,
            platform=platform,
            hard_priority_generate=priority_generate,
        )
    print_task_set_summary(task_set)

    output_dir = args.output_dir
    task_set.visualize(output_dir=output_dir, show=args.show)
    print(f"Saved DAG figures to: {output_dir.resolve()}")


if __name__ == "__main__":
    main()
