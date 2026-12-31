from itertools import count
import pytest
from .parameters import OUT
from .model_protocol import ReferenceDemand
from .feedback import FeedbackRuntime
from experiments.real_heterogeneous import pilot_validation as pv
from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.pilot_scenarios import evaluate,reference_mapping,read


@pytest.mark.parametrize('feedback',[False,True])
def test_segmented_runtime_equals_one_shot_and_keeps_rp_state(tmp_path,monkeypatch,feedback):
    m=Chapter4Input(OUT.parent/'r22_preparation_003/r22_parameter_review/input_A.json')
    mapping=reference_mapping(m,'cpu_first')
    target=next(k for k,n in m.definitions.items() if n['id']=='NMS' and k[0]==0)
    mapping[target]=10;r=evaluate(m,mapping,'RESUME_CHECK');assert r.rta_schedulable
    options=dict(simulator_class=FeedbackRuntime,simulator_options=dict(duration_provider=ReferenceDemand(m))) if feedback else {}
    once=tmp_path/'once';split=tmp_path/'split';once.mkdir();split.mkdir()
    pv.mixed_trace(r,m,once,2000,wall_seconds=30,**options)
    clock=count();monkeypatch.setattr(pv,'perf_counter',lambda:next(clock))
    part,_=pv.mixed_trace(r,m,split,2000,wall_seconds=701,**options)
    assert 0<part['ticks']<2000
    complete,_=pv.mixed_trace(r,m,split,2000,wall_seconds=100000,resume_runtime=True,**options)
    assert complete['ticks']==2000
    assert read(once/'runtime_trace.json')==read(split/'runtime_trace.json')
    for field in ('hard_completions','soft_completions','rm_compute_instances_started','rec_operations_started'):
        assert read(once/'mixed_runtime.json')[field]==complete[field]
