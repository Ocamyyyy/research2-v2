from types import SimpleNamespace
import pytest
from .single_search_report import savings
from experiments.joint_energy_mapping_optimization.optimizer import SafeInterval


def record(lower,upper):
    return SimpleNamespace(rta_schedulable=True,bounds=SimpleNamespace(intersection=SafeInterval(lower,upper)))


def test_savings_are_interval_safe_not_only_upper_ranking():
    result=savings(record(100,120),record(90,110))
    assert result['minimum_percent']==pytest.approx(-10)
    assert result['maximum_percent']==pytest.approx(25)
    assert not result['strict_interval_dominance']
    assert result['upper_objective_reduction_percent']>0


def test_strict_savings_and_missing_reference():
    result=savings(record(100,100),record(80,90))
    assert result['minimum_percent']==pytest.approx(10)
    assert result['maximum_percent']==pytest.approx(20)
    assert result['strict_interval_dominance']
    assert savings(SimpleNamespace(bounds=None,rta_schedulable=False),record(80,90)) is None
