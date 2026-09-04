"""CLI entrypoint for Experiment 3."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.experiments.experiment3 import run_experiment3


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Experiment 3.")
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiment3",
        help="Experiment 3 results root directory.",
    )
    parser.add_argument(
        "--test-name",
        type=str,
        default="test1",
        help="Experiment 3 test-name directory under --results-dir.",
    )
    parser.add_argument(
        "--plot-only",
        action="store_true",
        help="Rebuild Experiment 3 tables and figures from existing artifacts.",
    )
    parser.add_argument(
        "--allow-incomplete-plots",
        action="store_true",
        help="Allow plot-only/aggregation to use the currently complete subset of configured points.",
    )
    parser.add_argument(
        "--debug-use-default-thresholds",
        action="store_true",
        help="Use debug tightness thresholds if frozen Experiment 1 thresholds are missing.",
    )
    args = parser.parse_args()
    run_experiment3(
        args.results_dir,
        test_name=args.test_name,
        plot_only=args.plot_only,
        allow_incomplete_plots=args.allow_incomplete_plots,
        debug_use_default_thresholds=args.debug_use_default_thresholds,
    )


if __name__ == "__main__":
    main()
