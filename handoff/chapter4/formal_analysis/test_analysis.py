from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from .analysis import choose,relation,savings,portable_interface,read,OLD_INTERFACE,check_trace
from . import baseline


def row(name,priority,upper,*,proven=True,validation=0):
    return dict(run=name,priority=priority,winner=dict(rta_feasible=proven,
        energy=dict(lower_mw=upper-1,upper_mw=upper)),validation_power=validation)


def test_selection_reads_training_bound_only_and_preserves_failed_cases():
    rows=[row('A','EO_FIRST',10,validation=100),row('B','EO_FIRST',11,validation=1),
          row('C','SAR_FIRST',1),row('D','EO_FIRST',2,proven=False)]
    assert choose(rows)['run']=='A'
    assert len(rows)==4


def test_strict_interval_order_and_savings_are_not_point_estimates():
    a=dict(lower_mw=8,upper_mw=9);b=dict(lower_mw=10,upper_mw=12)
    assert relation(a,b)=='A_STRICTLY_BETTER'
    assert relation(a,dict(lower_mw=9,upper_mw=10))=='LONG_TERM_ORDER_UNDETERMINED'
    s=savings(a,b)
    assert s['certified_power_reduction_lower_percent']==pytest.approx(10)
    assert s['certified_power_reduction_upper_percent']==pytest.approx(100*(1-8/12))


def test_portable_export_keeps_mapping_schema_and_rehashes_sources():
    original=read(OLD_INTERFACE);result=portable_interface(original)
    assert result['hard_tasks']==original['hard_tasks'] and result['soft_tasks']==original['soft_tasks']
    assert result['hard_rta']==original['hard_rta'] and result['schema']==original['schema']
    assert all(s['path_base']=='REPOSITORY_ROOT' and not Path(s['path']).is_absolute() for s in result['sources'])
    digest=result.pop('input_sha256')
    assert hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()==digest
    assert 'input_sha256' in original


def test_source_sha_mismatch_refuses_portable_export():
    original=read(OLD_INTERFACE);original['sources'][0]['sha256']='0'*64
    with pytest.raises(ValueError,match='evidence mismatch'):portable_interface(original)


def test_trace_resource_conservation_and_no_missing_intervals():
    trace=[dict(resource=10,start=0,end=3,label=['config']),dict(resource=10,start=3,end=10,label=None)]
    m=dict(ticks=10,resource_utilization={'10':.3})
    check_trace(m,trace)
    bad=deepcopy(trace);bad[1]['start']=4
    with pytest.raises(ValueError,match='missing/overlapping'):check_trace(m,bad)
    with pytest.raises(ValueError,match='utilization'):check_trace({**m,'resource_utilization':{'10':.9}},trace)


def test_manual_baseline_default_does_not_run_or_unpickle(tmp_path,monkeypatch):
    root=tmp_path/'input';root.mkdir();folder=root/'winner';folder.mkdir()
    (root/'config.json').write_text(json.dumps({'runtime_ticks':360001}),encoding='utf-8')
    (root/'summary.json').write_text('[]',encoding='utf-8')
    (root/'EO_FIRST_d15000.json').write_text('{}',encoding='utf-8')
    (folder/'candidate_cache.pkl').write_bytes(b'not a pickle; dry-run must not read as pickle')
    (folder/'manifest.json').write_text(json.dumps({'code_sha256':{'a':'b'}}),encoding='utf-8')
    monkeypatch.setattr(baseline,'choose',lambda rows:{'run':'winner','initial_baseline':{}})
    monkeypatch.setattr(baseline,'code_digest',lambda:{'a':'b'})
    monkeypatch.setattr(baseline,'mixed_trace',lambda *a,**k:pytest.fail('Must not simulate'))
    target=tmp_path/'not_created'
    result=baseline.run(root,target)
    assert result['selected_run']=='winner' and not target.exists()


def test_user_five_color_palette_matches_reference_rgb():
    from .figures import PALETTE,COLORS
    expected=[(244,241,222),(223,122,94),(60,64,91),(130,178,154),(242,204,142)]
    values=[tuple(int(code[i:i+2],16) for i in (1,3,5)) for code in PALETTE.values()]
    assert values==expected
    assert set(COLORS.values())<=set(PALETTE.values())


def test_four_rm_reference_does_not_replace_training_winner(tmp_path,monkeypatch):
    from . import archive
    raw=tmp_path/'raw';raw.mkdir();target=tmp_path/'delivery';target.mkdir()
    runs=[row('QHA','EO_FIRST',10),row('RANDOM','EO_FIRST',20)]
    (raw/'summary.json').write_text(json.dumps(runs),encoding='utf-8')
    (raw/'config.json').write_text(json.dumps({'soft_periods_ms':[30000]}),encoding='utf-8')
    for r in runs:
        folder=raw/r['run']/'soft_30000';folder.mkdir(parents=True)
        mixed=dict(ticks=10,requested_ticks=10,hard_misses=[],soft_completions=[{}],soft_release_attempts=[{}],
            rm_compute_instances_started={x:1 for x in (('FFT','NMS') if r['run']=='QHA' else ('FFT','NMS','M2','ImageMake'))},
            rm_switches_between_compute_instances={'10':1,'11':1},soft_reuse_batches=1)
        (folder/'mixed_runtime.json').write_text(json.dumps(mixed),encoding='utf-8')
        (folder/'runtime_trace.json').write_text('[]',encoding='utf-8')
        (folder/'runtime_interface.json').write_text('{}',encoding='utf-8')
    monkeypatch.setattr(archive,'portable_interface',lambda i:i)
    context=archive.functional_reference(raw,target)
    assert context['source_run']=='RANDOM' and not context['changed_main_winner']
    assert choose(read(raw/'summary.json'))['run']=='QHA'
