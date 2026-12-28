from __future__ import annotations
import pickle
from dataclasses import replace
from pathlib import Path
import pytest
from experiments.hard_only_multi_job_trace.energy_model import FPGAProfile, InitialRPState, PowerConfiguration, calculate_energy
from src.hard_schedule import generate_static_hard_schedule
from .evaluator import (BudgetedEvaluator, EvaluationStatus, compact_formal_random_sample,
                        formal_random_sample, linear_ramp_segment_energy)
from .offline import exported_intervals
from .service import EvaluationService

def _sample(seed=101,jobs=20):
    tasks,platform,rta,power=compact_formal_random_sample(seed)
    assert rta.schedulable
    return BudgetedEvaluator.create(tasks,platform,power,jobs_per_task=jobs)

def test_observer_is_non_intrusive():
    base=_sample(jobs=8); plain=pickle.loads(pickle.dumps(base)); observed=pickle.loads(pickle.dumps(base))
    generate_static_hard_schedule(plain.tasks,plain.temporary,plain.auxiliary,plain.schedule,0)
    seen=[]
    generate_static_hard_schedule(observed.tasks,observed.temporary,observed.auxiliary,observed.schedule,0,
                                  observer=lambda event:seen.append(event.current_time))
    assert seen
    assert repr(plain.schedule)==repr(observed.schedule)
    assert plain.auxiliary.current_time==observed.auxiliary.current_time
    assert plain.temporary.event_table==observed.temporary.event_table==[]

def test_online_total_matches_existing_offline_model():
    evaluator=_sample(jobs=8); evaluator.run(10000,stop_on_exact=False)
    trace=exported_intervals(evaluator)
    # energy_model's mutually-exclusive execution field is configured with
    # active total power; this is algebraically baseline + dynamic increment.
    active=PowerConfiguration(evaluator.power.cpu_dynamic_power_mw,
        {k:FPGAProfile(v.idle_power_mw,v.idle_power_mw+v.dynamic_power_mw) for k,v in evaluator.power.fpga_profiles.items()},
        evaluator.power.initial_rp_states,evaluator.power.unconfigured_static_power_mw)
    offline,ledger=calculate_energy(trace,active,window_start=0,window_end=evaluator.previous_time)
    assert evaluator.totals.total()==pytest.approx(offline.total_uj)
    assert evaluator.totals.cpu_dynamic_uj==pytest.approx(offline.cpu_dynamic_uj)
    assert evaluator.totals.fpga_reconfiguration_uj==pytest.approx(offline.fpga_reconfiguration_uj)
    execution_baseline=execution_increment=0.0
    for item in ledger:
        if item.category!='fpga_dynamic':continue
        profile=evaluator.power.fpga_profiles[f'{item.task_id}:{item.node_id}']
        execution_baseline+=(item.end-item.start)*profile.idle_power_mw
        execution_increment+=(item.end-item.start)*profile.dynamic_power_mw
    assert evaluator.totals.fpga_dynamic_increment_uj==pytest.approx(execution_increment)
    assert evaluator.totals.fpga_resident_baseline_uj==pytest.approx(offline.fpga_idle_uj+execution_baseline)

def test_partial_reconfiguration_ramp_is_conservative_across_window_boundary():
    left=linear_ramp_segment_energy(10,30,4,10,4,7)
    right=linear_ramp_segment_energy(10,30,4,10,7,10)
    middle=linear_ramp_segment_energy(10,30,4,10,6,8)
    assert left+right==pytest.approx(6*(10+30)/2)
    assert middle==pytest.approx(40.0)

def test_lazy_periodic_source_and_preloaded_tails_have_identical_exact_result():
    tasks,platform,rta,power=compact_formal_random_sample(101); assert rta.schedulable
    results=[]
    for mode,count in [('lazy',2),('lazy',200),('preloaded',20),('preloaded',80)]:
        evaluator=BudgetedEvaluator.create(tasks,platform,power,jobs_per_task=count,arrival_mode=mode)
        result=evaluator.run(2000); assert result.status is EvaluationStatus.EXACT
        assert len(evaluator.validation_cycle_ends)==2
        results.append((result.cycle_start_ms,result.cycle_length_ms,result.long_run_average_mw,result.cycle_energy_uj))
    assert all(row==results[0] for row in results[1:])

def test_incremental_state_matches_original_full_scan_boundary_by_boundary():
    tasks,platform,rta,power=compact_formal_random_sample(100); assert rta.schedulable
    original=BudgetedEvaluator.create(tasks,platform,power,jobs_per_task=128,arrival_mode='preloaded',incremental_state=False)
    optimized=BudgetedEvaluator.create(tasks,platform,power,arrival_mode='lazy',incremental_state=True)
    original.run(200,stop_on_exact=False); optimized.run(200,stop_on_exact=False)
    assert original.times==optimized.times
    assert original.event_signatures==optimized.event_signatures
    assert original.states==optimized.states
    assert original.totals==optimized.totals

def test_2h_counterexample_remains_kh_exact():
    from experiments.hard_only_multi_job_trace.periodicity_energy_2H import (
        build_counterexample_tasks,load_power_parameters)
    from src.platform import Platform,Resource,ResourceType
    source=load_power_parameters(Path('experiments/hard_only_multi_job_trace/periodicity_energy_2H_power.json'))
    power=PowerConfiguration({}, {k:FPGAProfile(v.idle_power_mw,v.dynamic_power_mw) for k,v in source.profiles.items()},
        {rp:InitialRPState(profile,source.unconfigured_idle_power_mw if profile is None else source.profiles[profile].idle_power_mw)
         for rp,profile in source.initial_rp_states.items()},source.unconfigured_idle_power_mw)
    platform=Platform({}, {rp:Resource(rp,ResourceType.FPGA_RP) for rp in (10,11)},Resource(99,ResourceType.REC),{10:None,11:None})
    result=BudgetedEvaluator.create(list(build_counterexample_tasks()),platform,power).run(1000)
    assert result.status is EvaluationStatus.EXACT
    assert result.cycle_length_ms==48 and result.cycle_k_h==2.0
    assert result.long_run_average_mw==pytest.approx(92.5)

def test_exact_cycle_on_rta_feasible_formal_random_sample():
    evaluator=_sample(seed=101,jobs=40); result=evaluator.run(1000)
    assert result.status is EvaluationStatus.EXACT
    assert result.cycle_length_ms==evaluator.hyperperiod==120
    assert result.cycle_k_h==1.0
    assert result.long_run_average_mw and result.long_run_average_mw>0
    assert len(evaluator.validation_cycle_ends)==2

def test_true_resume_equals_one_continuous_run(tmp_path:Path):
    split=_sample(seed=100,jobs=40); direct=pickle.loads(pickle.dumps(split))
    split.run(30); checkpoint=tmp_path/'state.pkl'; split.save(checkpoint)
    resumed=BudgetedEvaluator.load(checkpoint); resumed.run(40)
    direct.run(70)
    assert resumed.processed_boundaries==direct.processed_boundaries==70
    assert resumed.processed_events==direct.processed_events
    assert resumed.previous_time==direct.previous_time
    assert resumed.states[-1]==direct.states[-1]
    assert resumed.totals.total()==pytest.approx(direct.totals.total())

def test_layered_service_cache_and_l0(tmp_path:Path):
    tasks,platform,rta,power=compact_formal_random_sample(102); assert rta.schedulable
    service=EvaluationService(tmp_path); l0=service.l0(tasks,platform,power)
    assert l0['status']==EvaluationStatus.BOUND_ONLY.value and l0['lower_bound_mw']<=l0['upper_bound_mw']
    evaluator,path=service.open(tasks,platform,power,jobs_per_task=30)
    first=service.evaluate(evaluator,path,additional_event_boundaries=10)
    loaded,path2=service.open(tasks,platform,power,jobs_per_task=30)
    assert path2==path and loaded.processed_boundaries==first.processed_boundaries
    second=service.evaluate(loaded,path,additional_event_boundaries=7)
    assert second.processed_boundaries==first.processed_boundaries+7

def test_paper_experiment_generator_and_rta_drive_main_sample():
    tasks,platform,rta,metadata,power=formal_random_sample(41001)
    assert rta.schedulable and len(tasks)==metadata.sampled_hard_task_count
    assert set(power.cpu_dynamic_power_mw.values())=={500.0}
    assert all(1000<=p.idle_power_mw<=4500 and 500<=p.dynamic_power_mw<=4000 for p in power.fpga_profiles.values())
    result=BudgetedEvaluator.create(tasks,platform,power,jobs_per_task=16).run(20)
    assert result.status is EvaluationStatus.PARTIAL
    assert result.long_run_average_mw is None
