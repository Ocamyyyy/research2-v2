from copy import deepcopy
from dataclasses import asdict
from src.model import NodeType
from tests.test_npu_extension import task
from .test_feedback import simulator
from .formal_observer import CampaignObserver
from .formal_observer import observed_aoi
import pytest


def test_prediction_observer_does_not_change_execution_or_completion():
    hard=task(0,[(NodeType.CPU,0,10),(NodeType.FPGA,10,8),(NodeType.NPU,20,4)],[(0,1),(1,2)],period=70)
    hard.nodes[1].reconfiguration_time=6;hard.nodes[1].bitstream='H'
    left=simulator([deepcopy(hard)]);right=simulator([deepcopy(hard)])
    observer=CampaignObserver();a=[];b=[]
    for _ in range(160):
        x=left.step();y=right.step();observer.step(y,right)
        assert asdict(x.execution_snapshot)==asdict(y.execution_snapshot)
        a.extend(x.hard_job_completion_events);b.extend(y.hard_job_completion_events)
    assert a==b and observer.predictions and observer.slack
    assert left.state.unified_admission_ledger==right.state.unified_admission_ledger
    assert len(observer.predictions)<160*len(hard.nodes)


def test_aoi_has_no_invented_initial_state_and_retains_freshest_update():
    rows=[dict(release_time=0,completion_time=5),dict(release_time=10,completion_time=15)]
    assert observed_aoi(rows,20)['mean_ms']==pytest.approx(137.5/15)
    assert observed_aoi([],20)['mean_ms'] is None
    assert observed_aoi([rows[1],dict(release_time=0,completion_time=16)],20)['mean_ms']==pytest.approx(7.5)
