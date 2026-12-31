import pytest
from .model_protocol import gates,trace_qualification,normalize_rm,nominal_eligibility
from .parameters import OUT,read
from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import evaluate,reference_mapping
from experiments.real_heterogeneous.eo_priority.metrics import components


def test_deployment_denial_is_not_a_model_gate():
    result=gates(parameter_complete=True,semantics_valid=True,reproducible=True,scenario_qualified=True)
    assert result['MODEL_EXPERIMENT_READY'] and result['formal_model_batch_allowed']
    assert not result['DEPLOYMENT_APPROVED'] and not result['hardware_fallback_enabled']
    assert not gates(parameter_complete=True,semantics_valid=False,reproducible=True)['MODEL_EXPERIMENT_READY']


def test_search_preparation_preserves_completed_scene_gate(tmp_path):
    from .model_suite import prepare,load,DEFAULT
    from experiments.real_heterogeneous.period_joint_screen.core import save,read
    config=load(DEFAULT)
    prepare(config,tmp_path)
    assert not read(tmp_path/'gates.json')['formal_model_batch_allowed']
    save(tmp_path/'screen.json',dict(formal_ready=True))
    prepare(config,tmp_path)
    assert read(tmp_path/'gates.json')['formal_model_batch_allowed']
    assert not read(tmp_path/'gates.json')['DEPLOYMENT_APPROVED']


def test_bypass_initialization_and_dpr_are_not_compute_coverage():
    mixed=dict(ticks=20,hard_misses=[])
    trace=[dict(resource=10,start=0,end=10,label=['config',0,'1',1,'FFT']),
           dict(resource=11,start=10,end=20,label=['fpga',1,'1',1,'Bypass'])]
    assert not trace_qualification(mixed,trace,20)['qualified']
    assert normalize_rm('IFFT')==normalize_rm('FFT/IFFT')=='FFT'
    for i,rm in enumerate(('FFT','ImageMake','NMS')):
        trace.append(dict(resource=10+i%2,start=0,end=1,label=['fpga',0,'1',i,rm]))
    assert trace_qualification(mixed,trace,20)['qualified']
    assert not trace_qualification(dict(ticks=19,hard_misses=[]),trace,20)['qualified']


def test_cpu_only_mapping_is_experiment_ineligible_but_keeps_both_bypass_baselines():
    model=Chapter4Input(OUT.parent/'r22_preparation_003/r22_parameter_review/input_A.json')
    mapping=reference_mapping(model,'cpu_first')
    assert not nominal_eligibility(model,mapping)['qualified']
    record=evaluate(model,mapping,'BYPASS_AUDIT')
    detail=components(record)
    assert sum(r['resident_baseline_lower_mw'] for r in detail['rp'])==pytest.approx(.154+.304)
    assert sum(r['resident_baseline_upper_mw'] for r in detail['rp'])==pytest.approx(.458)
    assert all(r['reconfiguration_lp_upper_mw']==0 for r in detail['rp'])


def test_unused_rp_remains_bypass_when_other_rp_computes():
    model=Chapter4Input(OUT.parent/'r22_preparation_003/r22_parameter_review/input_A.json')
    mapping=reference_mapping(model,'cpu_first')
    target=next(k for k,n in model.definitions.items() if n['id']=='S7_0')
    mapping[target]=10;record=evaluate(model,mapping,'ONE_RP_AUDIT');assert record.bounds
    rp=next(x for x in components(record)['rp'] if x['resource']==11)
    assert rp['resident_baseline_lower_mw']==pytest.approx(.304)
    assert rp['resident_baseline_upper_mw']==pytest.approx(.304)


def test_online_idle_baseline_is_nonzero_without_fpga_work():
    from experiments.real_heterogeneous.activity_energy import ActivityEvaluator
    model=Chapter4Input(OUT.parent/'r22_preparation_003/r22_parameter_review/input_A.json')
    record=evaluate(model,reference_mapping(model,'cpu_first'),'IDLE_INTEGRATION_AUDIT')
    ev=ActivityEvaluator.create_activity(record.energy_tasks,model.platform,record.energy_power,record.activity_model)
    ev.run(8)
    assert ev.previous_time>0
    assert ev.totals.fpga_resident_baseline_uj==pytest.approx(.458*ev.previous_time)


def test_window_after_configuration_keeps_loaded_rm_not_bypass():
    from dataclasses import replace
    from tests.test_npu_extension import task,platform,power
    from src.model import NodeType
    from experiments.real_heterogeneous.activity_energy import Activity,ActivityEvaluator
    from experiments.hard_only_multi_job_trace.energy_model import InitialRPState,FPGAProfile
    t=task(0,[(NodeType.FPGA,10,2)],period=1000)
    t.nodes[0].reconfiguration_time=1;t.nodes[0].bitstream='loaded';t.build_static_analysis()
    p=power([t]);p=replace(p,fpga_profiles={**p.fpga_profiles,'b0':FPGAProfile(.154,0),'b1':FPGAProfile(.304,0)},
        initial_rp_states={10:InitialRPState('b0',.154),11:InitialRPState('b1',.304)})
    ev=ActivityEvaluator.create_activity([t],platform(),p,{'0:0':Activity(2,((0,1),),0,1,0)})
    ev.run(3);before=ev.totals.fpga_resident_baseline_uj
    ev._integrate(ev.previous_time+10)
    assert ev.totals.fpga_resident_baseline_uj-before==pytest.approx((3+.304)*10)
