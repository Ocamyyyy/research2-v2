from fractions import Fraction
import json
from pathlib import Path

import pytest
from .pilot_delivery import build_config, eligible, read, ticks, verify
from .pilot_scenarios import ROOT, scenario, write_config, reference_mapping
from .inputs import Chapter4Input


def config(restricted=False, fraction=Fraction(1, 2)):
    return build_config(ROOT/'contracts', scenario(2_000_000, restricted=restricted),
                        read(ROOT/'power_assumptions.json'), active_fraction=fraction)


def test_latest_graphs_and_edges():
    c = config()
    assert [(len(t['nodes']), len(t['edges'])) for t in c['tasks']] == [(31, 36), (8, 8), (6, 5)]
    assert ['InputUpload', 'NPU'] in c['tasks'][1]['edges']
    assert c['parameter_status'] == 'ENGINEERING_ASSUMPTION'
    assert c['deployment_status'] == 'MODEL_ONLY_NOT_DEPLOYMENT_APPROVED'


def test_input_qualification_is_not_guessed():
    full, limited = config(), config(True)
    nms = lambda c: next(n for n in c['tasks'][1]['nodes'] if n['id'] == 'NMS')['implementations']
    assert set(nms(full)) == {'0', '1'}
    assert set(nms(limited)) == {'0', '1', '10'}
    entry = {'status': 'OBSERVED_VALID', 'input_admission': {'max_candidates': 8192}}
    assert not eligible(entry, {}, {'max_candidates': 8192})
    assert not eligible(entry, {}, {'max_candidates': 8193, 'integer_boxes_qualified': True})


def test_exact_integer_rounding_and_reject_invalid():
    assert ticks(100001, 100000) == 2
    assert ticks(0, 100000) == 0
    with pytest.raises(ValueError): ticks(-1, 100000)
    with pytest.raises(ValueError): config(fraction=0)


def test_activity_and_dpr_phases_do_not_double_count():
    for f in (Fraction(1, 4), Fraction(1, 2), Fraction(1)):
        for task in config(True, f)['tasks']:
            for node in task['nodes']:
                for i in node['implementations'].values():
                    a = i['activity']; left, right = a['compute_intervals'][0]
                    assert 0 <= left < right <= i['execution_upper']
                    assert sum(a.get(k, 0) for k in ('prepare', 'transition', 'restore')) == i.get('dpr_upper', 0)
                    assert i['execution_upper'] == i['execution_lower']
                    assert 'mean_execution_ns' in i


def test_sharing_uses_parameter_key_not_node_number():
    nodes = config()['tasks'][0]['nodes']
    group = [n for n in nodes if n['id'].startswith('S2_')]
    assert len({n['implementations']['0']['parameter_key'] for n in group}) == 1
    assert len({n['implementations']['0']['execution_upper'] for n in group}) == 1


def test_soft_online_cpu_uses_both_worker_upper_bounds():
    for node in config()['tasks'][2]['nodes']:
        impl = node['implementations']
        if '0' in impl:
            assert impl['0']['execution_upper'] == impl['1']['execution_upper']


def test_pinned_contract_and_multisource_adapter(tmp_path):
    verify(ROOT/'contracts')
    target = tmp_path/'input.json'; write_config(target, config(True))
    model = Chapter4Input(target)
    assert len(model.hard_tasks[0].source_nodes()) == 4  # no synthetic physical node needed
    assert len(model.hard_tasks[0].nodes) == 31
    for mode in ('cpu_first', 'time_first', 'energy_proxy', 'fpga_first'):
        mapping = reference_mapping(model, mode)
        assert all(r in model.capabilities[k].allowed_resources for k, r in mapping.items())


def test_tampered_snapshot_is_rejected(tmp_path):
    (tmp_path/'graph.json').write_text('{}')
    (tmp_path/'provenance.json').write_text(json.dumps({'version': 'dagtest-rt-v1-pilot-20261227-r1',
                                                       'files': {'graph.json': '0'*64}}))
    with pytest.raises(ValueError, match='hash mismatch'):
        verify(tmp_path)


def test_saved_runtime_exercises_real_rm_functions_and_soft_reuse():
    result = read(ROOT/'results/coverage/mixed_runtime.json')
    assert result['coverage_validated']
    assert set(result['rm_compute_instances_started']) == {'FFT', 'M2', 'NMS', 'ImageMake'}
    assert not result['hard_misses']
    assert len(result['hard_completions']) == 2
    assert len(result['soft_completions']) == 2
    assert result['soft_reuse_batches'] > 0
    assert all(result['rm_switches_between_compute_instances'].get(str(r), 0) for r in (10, 11))


def test_saved_npu_blocking_charges_are_not_fpga_rec_charges():
    result = read(ROOT/'results/npu_blocking/mixed_runtime.json')
    assert result['ledger']
    assert all(row['kind'] == 'npu' and row['charge'] == 107 for row in result['ledger'])
    trace = read(ROOT/'results/npu_blocking/runtime_trace.json')
    npu = [row for row in trace if row['resource'] == 20 and row['label']]
    assert [row['label'][1] for row in npu] == [2, 1, 1]
    assert npu[0]['end'] == npu[1]['start']


def test_exported_interfaces_are_schema_complete_and_hashed():
    import hashlib
    schema = read(Path(__file__).with_name('interfaces')/'runtime_manager_v1.schema.json')
    for name in ('coverage', 'full_domain', 'restricted_unconstrained', 'npu_blocking', 'npu_wait', 'asynchronous', 'integrated'):
        value = read(ROOT/'results'/name/'runtime_interface.json')
        assert set(schema['required']) <= value.keys()
        assert value['schema'] == 'chapter4-runtime-manager-v1'
        expected = value.pop('input_sha256')
        assert hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest() == expected
        assert value['deployment_status'] == 'MODEL_ONLY_NOT_DEPLOYMENT_APPROVED'


def test_exact_activity_scenarios_stay_within_applicable_bounds():
    rows = read(ROOT/'results/coverage/activity/sensitivity.json')
    assert len(rows) == 3
    for row in rows:
        lower, upper = row['bounds_mw']
        assert row['cycle']['status'] == 'EXACT'
        assert lower <= row['cycle']['average_power_mw'] <= upper
        assert row['scope'] == 'ASSUMPTION_NOT_MEASURED_INTERVAL'
