import hashlib
import json
from pathlib import Path

import pytest

from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.eo_priority.cases import derive_config
from experiments.real_heterogeneous.pilot_scenarios import read, write_config
from handoff.chapter4 import repair_source_path_resume as recovery


def test_long_lexical_references_preserve_input_identity_and_source_hashes(tmp_path):
    path = tmp_path/'input.json'
    write_config(path,derive_config(eo_deadline_ms=15000,period_profile='CUSTOM_COPRIME',
                                   hard_periods_ms={'hard_eo':15007,'hard_sar':120011}))
    config = read(path)
    (tmp_path/'anchor').mkdir()
    prefix = 'anchor/../'*40
    for source in config['sources']: source['path'] = prefix+source['path']
    for task in config['tasks']: task['graph_contract']['path'] = prefix+task['graph_contract']['path']
    path.write_text(json.dumps(config),encoding='utf-8')
    model = Chapter4Input(path)
    raw = path.parent/config['sources'][0]['path']
    assert len(str(raw))>260 and raw.resolve().is_file()
    # The fix must not change old lexical provenance or cache identifiers.
    assert model.sources[0]['path'] == str(raw)
    assert model.sources[0]['sha256'] == hashlib.sha256(raw.resolve().read_bytes()).hexdigest()
    expected = hashlib.sha256(json.dumps({'config':config,'sources':model.sources},sort_keys=True).encode()).hexdigest()
    assert model.input_sha256 == expected
    assert [len(t.nodes) for t in model.tasks] == [8,31,6]
    config['sources'][0]['sha256']='0'*64
    path.write_text(json.dumps(config),encoding='utf-8')
    with pytest.raises(ValueError,match='SHA mismatch'): Chapter4Input(path)


def manifests():
    previous={'input_sha256':'same','unique_budget':384,'code_sha256':{
        recovery.KEY:sorted(recovery.OLD)[0],'src/hard_rta.py':'untouched'}}
    expected={**previous,'code_sha256':{**previous['code_sha256'],recovery.KEY:sorted(recovery.FIXED)[0]}}
    return previous,expected


def test_migration_accepts_only_audited_io_fix_and_keeps_protocol():
    old,new=manifests()
    assert recovery.checked_replacement(old,new)==new
    assert recovery.checked_replacement(new,new) is None
    for field in ('input_sha256','unique_budget'):
        with pytest.raises(ValueError,match='protocol changed'):
            recovery.checked_replacement(old,{**new,field:'changed'})
    with pytest.raises(ValueError,match='Unaudited code'):
        recovery.checked_replacement(old,{**new,'code_sha256':{**new['code_sha256'],'src/hard_rta.py':'changed'}})


@pytest.mark.parametrize('status',['ERROR','EXACT','INTERRUPTED'])
def test_repair_preserves_results_caches_and_checkpoint(tmp_path,monkeypatch,status):
    old,new=manifests(); folder=tmp_path/'run';folder.mkdir()
    path=folder/'manifest.json';path.write_text(json.dumps(old),encoding='utf-8')
    for name in ('candidate_cache.pkl','exact_checkpoint.pkl','search.json','summary.json','exception.log'):
        (folder/name).write_bytes(b'unchanged evidence')
    protected={str(p.relative_to(tmp_path)):recovery.digest(p) for p in folder.iterdir() if p!=path}
    row=dict(folder=folder,manifest=path,before_sha=recovery.digest(path),replacement=new,
             protected=protected,status=status)
    monkeypatch.setattr(recovery,'plan',lambda output:(tmp_path,[row]))
    before=path.read_bytes()
    recovery.repair(tmp_path)
    assert path.read_bytes()==before and not (folder/'path_normalization_recovery').exists()
    recovery.repair(tmp_path,apply=True)
    assert read(path)==new
    assert (folder/'path_normalization_recovery/manifest.json.before').read_bytes()==before
    assert all(recovery.digest(tmp_path/p)==h for p,h in protected.items())
