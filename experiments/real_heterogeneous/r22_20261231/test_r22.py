from copy import deepcopy
from fractions import Fraction as F

from .parameters import qualified_budget,ceil_fraction,OUT,read,sha
from .board_trace import wait_decomposition,events
from .screen import resource_gate


def sample(version,value,**extra):
    return dict(parameter_key='k',eligible='True',timing_simulated='False',demand_ns=str(value),
        version=version,basis='CPU_THREAD_SERVICE',source=version,archive_sha256='digest',request_id='1',**extra)


def test_modes_not_blindly_merged_and_old_tails_remain():
    source=[sample('r12',10000),sample('r22',100)];original=deepcopy(source)
    b=qualified_budget('k',source,20000,2)
    assert b['reservation_ns']==125 and b['historical_max_ns']==10000
    assert b['historical_conservative_ns']==20000
    assert b['energy_reference_ns']==100 and source==original


def test_uncovered_preserves_old_floor_not_copies_other_resource():
    b=qualified_budget('k',[sample('r4',100),sample('r12',300)],500,2)
    assert b['r22_max_ns'] is None and b['reservation_ns']==500
    assert b['historical_conservative_ns']==600


def test_timer_and_failed_qualification_do_not_update_real_budget():
    timer=sample('r22',10000);timer['timing_simulated']='True'
    failed=sample('r22',20000);failed['eligible']='False'
    b=qualified_budget('k',[sample('r22',100),timer,failed],500,3)
    assert b['r22_samples']==1 and b['reservation_ns']==125


def test_rounding_uses_ns_exact_not_float():
    assert ceil_fraction(101,F(5,4))==127
    assert ceil_fraction(2**60+1,F(5,4))==((2**60+1)*5+3)//4


def test_missing_task_on_wait_is_joined_and_timeline_conserved():
    data=[(1,dict(event='NODE_READY',task_id='soft_eo_2',job_id='j',node_id='E2_NPU',time_us=10)),
          (2,dict(event='DEVICE_ADMISSION_WAIT',task_id='',job_id='j',node_id='E2_NPU',time_us=12,detail='PATH_SLACK_EXHAUSTED')),
          (3,dict(event='SUBMIT',task_id='soft_eo_2',job_id='j',node_id='E2_NPU',time_us=20))]
    rows,intervals=wait_decomposition(data)
    assert rows[0]['ready_to_submit_us']==10
    assert rows[0]['last_reason_accounting_us']==dict(UNOBSERVED_BEFORE_FIRST_CANDIDATE=2,PATH_SLACK_EXHAUSTED=8)
    assert rows[0]['admission_passed_us'] is None
    assert sum(x['duration_us'] for x in intervals)==10


def test_real_board_wait_not_conflated_with_npu_execution():
    rows,_=wait_decomposition(events('B'))
    r=next(x for x in rows if x['job']=='soft_eo_2_job1')
    assert r['ready_to_submit_us']==58125964 and r['actual_api_us']==375455
    assert r['last_reason_accounting_us']['SOFT_ADMISSION_SUSPENDED_FOR_SAFETY']>49000000
    assert sum(r['last_reason_accounting_us'].values())==r['ready_to_submit_us']


def test_frozen_budget_and_decode_match_and_energy_is_independent():
    out=OUT.parent/'r22_preparation_003';c=read(out/'r22_parameter_review/input_A.json')
    budgets={x['parameter_key']:x for x in read(out/'r22_parameter_review/execution_budget_final.json')['parameters']}
    for t in c['tasks']:
        for n in t['nodes']:
            for i in n['implementations'].values():
                b=budgets[i['parameter_key']]
                assert i['execution_upper']==b['reservation_ticks']
                assert i['activity']['api_ticks']==(b['energy_reference_ns']+999999)//1000000
                assert i['execution_lower']==0
                if i['kind']=='fpga':
                    assert i['dpr_upper']==budgets[i['dpr_parameter_key']]['reservation_ticks']
    assert {t['name']:len(t['nodes']) for t in c['tasks']}==dict(hard_sar=31,hard_eo=8,soft_eo_1=6,soft_eo_2=6)
    manifest=read(out/'r22_parameter_review/manifest.json')
    assert sha(out/'r22_parameter_review/input_A.json')==manifest['parameter_input_sha256']


def test_independent_rta_and_finite_board_run_cannot_bypass_backend_gate():
    gate=resource_gate()
    assert not gate['independent_resource_rta_covers_global_domain']
    assert gate['block_formal_30_searches'] and gate['block_deployment_freeze']


def test_full_board_export_handles_optional_queue_fields_and_uses_api_finish(tmp_path):
    from .board_trace import analyze
    result=analyze(tmp_path)
    b=next(x for x in result if x['group']=='B')
    stream=next(x for x in b['soft_streams'] if x['task']=='soft_eo_2')
    assert b['completed']==8
    assert stream['response_max_us']==61059419
    assert stream['response_mean_us']==31259525.5
    assert stream['npu_ready_wait_max_us']==58125964


def test_formal_preflight_refuses_unqualified_scenario():
    import pytest
    from .check import check
    assert check(stage='screen')['status']=='CHECKED'
    with pytest.raises(ValueError,match='FORMAL BLOCKED'):
        check(stage='formal')
