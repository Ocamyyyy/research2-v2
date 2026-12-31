import pytest
from .formal_analysis import interval_savings,sign_comparison,distribution,validate_current_schema
from .formal_analysis import compute_rm_counts


def test_interval_and_paired_ties_are_not_missing():
    assert interval_savings(100,120,90,110)==pytest.approx((-10,25))
    r=sign_comparison([0]*10)
    assert r['ties']==10 and r['p_two_sided_sign']==1 and r['mean_difference']==0
    assert distribution([0,0])['mean']==0 and distribution([])['mean'] is None


def test_exact_sign_test():
    r=sign_comparison([-1]*10)
    assert r['wins']==10 and r['losses']==0
    assert r['p_two_sided_sign']==pytest.approx(2/1024)


def test_schema_assertions_and_fail_closed():
    schema={'type':'object','required':['x'],'properties':{'x':{'type':'integer','minimum':1}}}
    validate_current_schema({'x':1},schema)
    for value in ({},{'x':0},{'x':True}):
        with pytest.raises(ValueError):validate_current_schema(value,schema)
    with pytest.raises(ValueError):validate_current_schema({},dict(schema,additionalProperties=False))
    with pytest.raises(ValueError):validate_current_schema('bad',{'type':'string','pattern':'^[a-f0-9]{64}$'})


def test_batch_members_are_individual_compute_instances_not_extra_configurations():
    trace=[dict(resource=11,start=1,end=5,label=['fpga',2,'(1, 2)',1,'ImageMake']),
        dict(resource=11,start=5,end=7,label=['fpga',2,'(1, 2)',1,'ImageMake']),
        dict(resource=10,start=1,end=2,label=['config',1,'1',1,'FFT'])]
    nodes,batches=compute_rm_counts(trace)
    assert nodes=={'ImageMake':2} and batches=={'ImageMake':1}
