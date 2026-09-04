"""Experiment entry points for paper-oriented evaluation."""

from src.experiments.experiment1 import plot_experiment1_results, run_experiment1
from src.experiments.experiment2 import plot_experiment2_results, run_experiment2
from src.experiments.tightness import (
    HardTightnessLevel,
    HardTightnessMetrics,
    HardTightnessThresholds,
    compute_hard_tightness_metrics,
)

__all__ = [
    "HardTightnessLevel",
    "HardTightnessMetrics",
    "HardTightnessThresholds",
    "compute_hard_tightness_metrics",
    "plot_experiment1_results",
    "plot_experiment2_results",
    "run_experiment1",
    "run_experiment2",
]
