from copy import deepcopy
from pathlib import Path

from .deployment_assessment import assess
from .runner import batch, matrix
from ..pilot_scenarios import read

BASE = Path(__file__).resolve().parent


def evidence():
    mixed = dict(ticks=100, requested_ticks=100, hard_completions=[{}],
                 hard_misses=[], soft_completions=[{}], soft_reuse_batches=0,
                 rm_switches_between_compute_instances={'10': 1})
    trace = [{'label': [kind], 'start': 1, 'end': 2} for kind in ('cpu','fpga','npu')]
    return mixed, trace


def test_three_rm_trace_can_pass_without_reuse_or_four_rm_filter():
    mixed, trace = evidence()
    result = assess(mixed, trace, rta_proven=True)
    assert result['finite_model_evidence_pass']
    assert not result['four_rm_coverage_required'] and not result['used_for_search_feedback']
    assert result['soft_reuse_batches_observed'] == 0


def test_initial_configuration_is_not_computation_or_dynamic_switch():
    mixed, trace = evidence()
    mixed['rm_switches_between_compute_instances'] = {}
    trace = [row for row in trace if row['label'][0] != 'fpga']
    assert not assess(mixed, trace, rta_proven=True)['finite_model_evidence_pass']


def test_failed_rta_incomplete_horizon_misses_and_no_soft_are_retained():
    original, trace = evidence()
    for field, value in [('ticks',50), ('hard_misses',[{}]), ('soft_completions',[])]:
        mixed = deepcopy(original); mixed[field] = value
        assert not assess(mixed, trace, rta_proven=True)['finite_model_evidence_pass']
    assert not assess(original, trace, rta_proven=False)['finite_model_evidence_pass']


def test_frozen_formal_matrix_dry_run_has_no_output(tmp_path):
    config = BASE/'configs/natural_eo15_formal.json'; c = read(config)
    assert c['coverage'] == [False] and c['unique_budget'] == 384
    assert c['initial_policy'] == 'TIME_FIRST'
    assert c['hard_periods_ms'] == {'hard_eo':15007,'hard_sar':120011}
    assert len(matrix(c)) == 12
    target = tmp_path/'not_created'
    batch(config, target, dry_run=True)
    assert not target.exists()


def test_existing_candidate_is_accepted_without_reselecting_winner():
    from handoff.chapter4.check_main_scene import check
    result = check()
    assert result['assessment']['finite_model_evidence_pass']
    assert result['long_term_status'] == 'PARTIAL' and result['long_term_exact_mw'] is None
    assert result['soft_jobs_completed'] == 2
