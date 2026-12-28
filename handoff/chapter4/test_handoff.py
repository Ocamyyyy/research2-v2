"""Portable handoff checks; no search, solver batch or board access."""
import hashlib
import json
from pathlib import Path
from experiments.real_heterogeneous.inputs import Chapter4Input

ROOT=Path(__file__).resolve().parents[2]


def test_portable_input_needs_no_windows_measurement_tree():
    model=Chapter4Input(ROOT/'experiments/real_heterogeneous/configs/chapter4_portable_test.json',allow_test=True)
    assert model.config['parameter_status']=='TEST_ONLY'
    assert model.sources==[]
    assert [len(task.nodes) for task in model.tasks]==[30,7,5]


def test_machine_example_schema_identity_and_hash():
    base=ROOT/'experiments/real_heterogeneous/interfaces'
    example=json.loads((base/'runtime_manager_test_example.json').read_text(encoding='utf-8'))
    schema=json.loads((base/'runtime_manager_v1.schema.json').read_text(encoding='utf-8'))
    assert not set(schema['required'])-set(example)
    assert example['schema']==schema['properties']['schema']['const']
    assert example['parameter_status']=='TEST_ONLY' and example['example_only']
    digest=example.pop('input_sha256')
    assert hashlib.sha256(json.dumps(example,sort_keys=True).encode()).hexdigest()==digest
