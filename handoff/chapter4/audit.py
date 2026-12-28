"""Read-only local dependency/scope audit for the Chapter-4 delivery."""
import ast
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
REGRESSION=[
    'tests/test_chapter4_inputs.py','tests/test_activity_energy.py','tests/test_unified_npu_runtime.py',
    'tests/test_npu_extension.py','tests/test_hard_rta.py','tests/test_hard_schedule.py',
    'tests/test_static_mapping_adapter.py','tests/test_runtime.py','tests/test_runtime_smoke.py',
    'tests/test_hard_job_renew.py','tests/test_admission_diagnostics.py','tests/test_policy.py','tests/test_metrics.py',
    'experiments/budgeted_long_term_energy/test_budgeted_evaluator.py',
    'experiments/hard_only_multi_job_trace/test_energy_model.py',
    'experiments/hard_only_multi_job_trace/test_analytic_energy_bounds.py',
    'experiments/hard_only_multi_job_trace/test_reconfiguration_transition_bounds.py',
    'experiments/hard_only_multi_job_trace/test_periodicity_energy_2H.py',
    'experiments/joint_energy_mapping_optimization/test_qha_fixed_mapping.py',
]


def closure():
    todo=[ROOT/path for path in REGRESSION]
    todo+=list((ROOT/'experiments/real_heterogeneous').glob('*.py'))
    seen=set()
    def enqueue(module):
        parts=module.split('.')
        for candidate in (ROOT.joinpath(*parts).with_suffix('.py'),ROOT.joinpath(*parts,'__init__.py')):
            if candidate.is_file() and candidate not in seen:todo.append(candidate)
    while todo:
        path=todo.pop()
        if path in seen:continue
        seen.add(path)
        for parent in path.relative_to(ROOT).parents:
            init=ROOT/parent/'__init__.py'
            if init.is_file() and init not in seen:todo.append(init)
        tree=ast.parse(path.read_text(encoding='utf-8-sig'))
        package=list(path.relative_to(ROOT).parent.parts)
        for node in ast.walk(tree):
            if isinstance(node,ast.Import):
                for alias in node.names:enqueue(alias.name)
            elif isinstance(node,ast.ImportFrom):
                prefix=package[:len(package)-node.level+1] if node.level else []
                if node.module:prefix+=node.module.split('.')
                module='.'.join(prefix)
                if module:enqueue(module)
                for alias in node.names:
                    if alias.name!='*':enqueue('.'.join([*prefix,alias.name]))
    return sorted(path.relative_to(ROOT).as_posix() for path in seen)


if __name__=='__main__':
    print(json.dumps({'python_dependency_closure':closure(),'regression_roots':REGRESSION},indent=2))
