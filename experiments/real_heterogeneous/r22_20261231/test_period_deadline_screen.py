from copy import deepcopy
from .model_suite import load,DEFAULT,prepare
from .period_deadline_screen import MATRIX
from .parameters import ROOT
from experiments.real_heterogeneous.inputs import Chapter4Input


def test_predeclared_period_matrix_is_constrained_deadline():
    assert len(MATRIX)==len(set(MATRIX))==10
    assert {t for t,d in MATRIX}=={75001,90001,105001,120001,150001}
    assert all(0<d<t for t,d in MATRIX)


def test_new_scene_does_not_change_execution_power_or_m2_eligibility(tmp_path):
    config=deepcopy(load(DEFAULT));config.update(sar_period=75001,sar_deadline=70000)
    source=Chapter4Input(ROOT/config['parameter_input'])
    changed=prepare(config,tmp_path)
    for k in source.definitions:
        assert changed.definitions[k]['implementations']==source.definitions[k]['implementations']
    assert changed.config['initial_rp']==source.config['initial_rp']
    for k,name in changed.external_ids.items():
        if name in ('S3_0','S6_0','S9_0'):
            assert 11 in changed.capabilities[k].allowed_resources
    sar=next(t for t in changed.hard_tasks if changed.task_names[t.task_id]=='hard_sar')
    eo=next(t for t in changed.hard_tasks if changed.task_names[t.task_id]=='hard_eo')
    assert (sar.period,sar.deadline)==(75001,70000)
    assert (eo.period,eo.deadline)==(60001,60000)
    assert eo.task_id<sar.task_id
