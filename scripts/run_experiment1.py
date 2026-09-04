"""Run or redraw Experiment 1 / RQ2 results."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.experiments.experiment1 import run_experiment1


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plot-only", action="store_true")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--debug-use-default-thresholds", action="store_true")
    parser.add_argument(
        "--test-dir",
        default=str(Path("results") / "experiment1" / "test3"),
        help="Formal experiment output directory.",
    )
    args = parser.parse_args()
    run_experiment1(
        Path(args.test_dir),
        plot_only=args.plot_only,
        pilot=args.pilot,
        debug_use_default_thresholds=args.debug_use_default_thresholds,
    )


if __name__ == "__main__":
    main()
