from copy import deepcopy
import pytest
from .core import scene, write_config, Chapter4Input, read
from .multiple_soft_eo import workload, offered_scenarios, accepted, final_search_winner


def test_multiple_streams_preserve_contracts_and_hard_parameters(tmp_path):
    base = scene(15001, 90001, eo_deadline=15000, sar_deadline=90000)
    c = workload(base, 2, 15000)
    assert c['tasks'][:2] == base['tasks'][:2]
    template = next(t for t in base['tasks'] if t['criticality'] == 'soft')
    for t in c['tasks'][2:]:
        assert t['nodes'] == template['nodes'] and t['edges'] == template['edges']
        assert t['graph_contract'] == template['graph_contract']
    assert [t['offset_ticks'] for t in c['tasks'][2:]] == [7300, 14800]
    write_config(tmp_path/'input.json', c)
    m = Chapter4Input(tmp_path/'input.json')
    assert [t.task_id for t in m.soft_tasks] == [2, 3]
    assert all(len(t.nodes) == 6 for t in m.soft_tasks)
    assert all((t.task_id, n) in m.capabilities for t in m.soft_tasks for n in t.nodes)


def test_release_phases_and_bounded_plan():
    c = workload(scene(15001, 90001), 3, 9000)
    assert len({t['offset_ticks'] for t in c['tasks'][2:]}) == 3
    assert all(0 <= t['offset_ticks'] < 9000 for t in c['tasks'][2:])
    assert len(offered_scenarios(dict(soft_counts=[2, 3], soft_periods_ms=[60000, 30000, 15000, 9000]))) == 8
    with pytest.raises(ValueError):
        workload(scene(15001, 90001), 5, 9000)


def test_actual_acceptance_requires_each_stream_and_full_trace():
    from types import SimpleNamespace
    result = dict(ticks=100, hard_misses=[], hard_completions=[dict(task_id=0),dict(task_id=1)],
        soft_completions=[dict(task_id=2),dict(task_id=3)],
        rm_compute_instances_started={'ImageMake': 2}, rm_switches_between_compute_instances={'10': 1})
    choice = dict(tasks=[SimpleNamespace(task_id=2), SimpleNamespace(task_id=3)])
    assert accepted(result, choice, 100)
    assert not accepted(result, choice, 101)
    for field, value in [('soft_completions',[dict(task_id=2)]),
        ('rm_compute_instances_started',{}), ('hard_misses',[{}])]:
        bad = deepcopy(result); bad[field] = value
        assert not accepted(bad, choice, 100)


def test_final_winner_requires_all_search_budgets_and_ignores_rm_coverage():
    rows = [dict(seed=1, search_unique=384, winner=dict(rta_pass=True, upper_mw=100, has_image=True)),
            dict(seed=2, search_unique=384, winner=dict(rta_pass=True, upper_mw=90, has_image=False))]
    assert final_search_winner(rows, 384)['seed'] == 2
    rows[1]['search_unique'] = 383
    with pytest.raises(ValueError, match='not completed'):
        final_search_winner(rows, 384)
