"""CLI entrypoint for Experiment 2."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.experiments.experiment2 import (
    Experiment2TightnessMode,
    run_experiment2,
)
from src.experiments.tightness import HardTightnessLevel


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Experiment 2.")
    parser.add_argument(
        "--test-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiment2" / "test3",
        help="Experiment 2 output directory.",
    )
    parser.add_argument(
        "--plot-only",
        action="store_true",
        help="Rebuild plots and summaries from existing Experiment 2 results.",
    )
    parser.add_argument(
        "--sensitivity",
        action="store_true",
        help="Also run the optional sensitivity points on soft_load4 tight/loose.",
    )
    parser.add_argument(
        "--debug-use-default-thresholds",
        action="store_true",
        help="Use debug tightness thresholds if frozen Experiment 1 thresholds are missing.",
    )
    parser.add_argument(
        "--tightness-mode",
        type=str,
        choices=[mode.value for mode in Experiment2TightnessMode],
        default=Experiment2TightnessMode.SEPARATED.value,
        help="Choose whether Experiment 2 accepts a specific hard tightness level or all valid levels.",
    )
    parser.add_argument(
        "--main-tightness-level",
        type=str,
        nargs="+",
        choices=[level.value for level in HardTightnessLevel],
        default=[HardTightnessLevel.MEDIUM.value],
        help="One or more target hard tightness levels when --tightness-mode=separated.",
    )
    args = parser.parse_args()
    run_experiment2(
        args.test_dir,
        plot_only=args.plot_only,
        sensitivity=args.sensitivity,
        debug_use_default_thresholds=args.debug_use_default_thresholds,
        tightness_mode=Experiment2TightnessMode(args.tightness_mode),
        main_tightness_level=HardTightnessLevel(args.main_tightness_level[0]),
        main_tightness_levels=tuple(HardTightnessLevel(value) for value in args.main_tightness_level),
    )


if __name__ == "__main__":
    main()
