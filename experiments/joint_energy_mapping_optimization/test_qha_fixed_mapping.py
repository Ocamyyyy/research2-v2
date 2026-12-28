from __future__ import annotations

import pytest

from experiments.budgeted_long_term_energy.evaluator import (
    EvaluationStatus,
    compact_formal_random_sample,
    formal_random_sample,
)
from experiments.joint_energy_mapping_optimization.run_validation import (
    _balanced_mapping,
    _homogeneous_capabilities,
)
from src.model import NodeType
from src.static_mapping_adapter import ExecutionParameters, NodeExecutionCapabilities

from .qha_fixed_mapping import (
    FixedMappingEncoding,
    llh1_legal_swap,
    llh2_legal_mutation,
    llh4_faster_resource,
    llh5_lower_local_energy,
    qbit_positive_reward,
    search_fixed_mapping,
)


@pytest.mark.parametrize(
    "parent_feasible,child_feasible,parent_score,child_score,legacy_improved,expected",
    [
        (True, True, 20.0, 10.0, True, True),   # strict formal-energy decrease
        (True, True, 20.0, 20.0, True, False),  # equal score, legacy tie-break
        (True, True, 20.0, 30.0, False, False), # worse formal energy
        (False, True, None, 10.0, True, False), # feasibility recovery
        (False, False, None, None, True, False),# infeasible tie-break
        (True, False, 20.0, None, False, False),# feasibility loss
    ],
)
def test_feasible_energy_only_reward_cases(parent_feasible, child_feasible,
                                           parent_score, child_score,
                                           legacy_improved, expected):
    assert qbit_positive_reward(
        "feasible_energy_only", legacy_improved=legacy_improved,
        parent_rta_schedulable=parent_feasible,
        child_rta_schedulable=child_feasible,
        parent_score=parent_score, child_score=child_score) is expected
    assert qbit_positive_reward(
        "legacy", legacy_improved=legacy_improved,
        parent_rta_schedulable=parent_feasible,
        child_rta_schedulable=child_feasible,
        parent_score=parent_score, child_score=child_score) is legacy_improved


def _dual_type_capabilities(tasks):
    result = _homogeneous_capabilities(tasks)
    key = sorted(result)[0]
    node = next(task.nodes[key[1]] for task in tasks if task.task_id == key[0])
    if node.node_type is NodeType.CPU:
        cpu = ExecutionParameters(node.execution_time, 0, None)
        fpga = ExecutionParameters(max(1, node.execution_time - 1), 1, f"dual-{key[0]}-{key[1]}")
    else:
        cpu = ExecutionParameters(max(1, node.execution_time + 1), 0, None)
        fpga = ExecutionParameters(node.execution_time, node.reconfiguration_time,
                                   node.bitstream)
    result[key] = NodeExecutionCapabilities(
        frozenset({NodeType.CPU, NodeType.FPGA}),
        {NodeType.CPU: cpu, NodeType.FPGA: fpga})
    return result, key


def test_node_encoding_roundtrip_and_operators_preserve_capabilities():
    tasks, platform, rta, _ = compact_formal_random_sample(101)
    assert rta.schedulable
    capabilities, dual_key = _dual_type_capabilities(tasks)
    encoding = FixedMappingEncoding(tasks, platform, capabilities)
    mapping = {(task.task_id, node_id): int(node.mapped_resource)
               for task in tasks for node_id, node in task.nodes.items()}
    chromosome = encoding.encode(mapping)
    assert encoding.decode(chromosome) == mapping
    assert set(platform.cpu_ids()) | set(platform.rp_ids()) == set(encoding.domains[dual_key])

    import random
    rng = random.Random(41)
    for _ in range(100):
        chromosome = llh2_legal_mutation(chromosome, encoding, rng)
        encoding.validate(chromosome)
        chromosome = llh1_legal_swap(chromosome, encoding, rng)
        encoding.validate(chromosome)


def test_llh4_moves_only_to_legal_minimum_execution_time_resources():
    import random

    tasks, platform, rta, _ = compact_formal_random_sample(101)
    assert rta.schedulable
    capabilities, dual_key = _dual_type_capabilities(tasks)
    capabilities[dual_key] = NodeExecutionCapabilities(
        frozenset({NodeType.CPU, NodeType.FPGA}),
        {NodeType.CPU: ExecutionParameters(9, 0, None),
         NodeType.FPGA: ExecutionParameters(2, 1, "llh4-fast")})
    encoding = FixedMappingEncoding(tasks, platform, capabilities)
    slow = tuple(max(encoding.domains[key],
                     key=lambda resource: encoding.execution_times[key][resource])
                 for key in encoding.node_keys)
    assert any(encoding.execution_times[key][resource]
               > min(encoding.execution_times[key].values())
               for key, resource in zip(encoding.node_keys, slow))
    faster = llh4_faster_resource(slow, encoding, random.Random(17))
    encoding.validate(faster)
    assert faster != slow
    for key, before, after in zip(encoding.node_keys, slow, faster):
        assert encoding.execution_times[key][after] <= encoding.execution_times[key][before]
        if after != before:
            assert encoding.execution_times[key][after] == min(
                encoding.execution_times[key].values())

    fastest = tuple(min(encoding.domains[key],
                        key=lambda resource: encoding.execution_times[key][resource])
                    for key in encoding.node_keys)
    assert llh4_faster_resource(fastest, encoding, random.Random(18)) == fastest


def test_llh5_uses_formal_local_energy_components_and_only_improves_proxy():
    import random

    tasks, platform, rta, power = compact_formal_random_sample(101)
    assert rta.schedulable
    capabilities, dual_key = _dual_type_capabilities(tasks)
    capabilities[dual_key] = NodeExecutionCapabilities(
        frozenset({NodeType.CPU, NodeType.FPGA}),
        {NodeType.CPU: ExecutionParameters(20, 0, None),
         NodeType.FPGA: ExecutionParameters(2, 3, "llh5-local")})
    profile_key = f"{dual_key[0]}:{dual_key[1]}"
    power.cpu_dynamic_power_mw.setdefault(profile_key, 500.0)
    power.fpga_profiles.setdefault(profile_key, next(iter(power.fpga_profiles.values())))
    encoding = FixedMappingEncoding(tasks, platform, capabilities, power)
    cpu_resource = next(resource for resource in encoding.domains[dual_key]
                        if resource in set(platform.cpu_ids()))
    fpga_resource = next(resource for resource in encoding.domains[dual_key]
                         if resource in set(platform.rp_ids()))
    profile = power.fpga_profiles[profile_key]
    assert encoding.local_energy_proxy_uj[dual_key][cpu_resource] == pytest.approx(
        power.cpu_dynamic_power_mw[profile_key] * 20)
    assert encoding.local_energy_proxy_uj[dual_key][fpga_resource] == pytest.approx(
        (profile.idle_power_mw + profile.dynamic_power_mw) * 2
        + profile.idle_power_mw * 3)

    expensive = tuple(max(encoding.domains[key],
                          key=lambda resource: encoding.local_energy_proxy_uj[key][resource])
                      for key in encoding.node_keys)
    assert any(encoding.local_energy_proxy_uj[key][resource]
               > min(encoding.local_energy_proxy_uj[key].values())
               for key, resource in zip(encoding.node_keys, expensive))
    lower = llh5_lower_local_energy(expensive, encoding, random.Random(19))
    encoding.validate(lower)
    assert lower != expensive
    for key, before, after in zip(encoding.node_keys, expensive, lower):
        assert (encoding.local_energy_proxy_uj[key][after]
                <= encoding.local_energy_proxy_uj[key][before])


def test_formal_rta_infeasible_candidates_cannot_become_final_result():
    tasks, platform, baseline_rta, _, power = formal_random_sample(41003)
    assert not baseline_rta.schedulable
    capabilities = _homogeneous_capabilities(tasks)
    baseline = {(task.task_id, node_id): int(node.mapped_resource)
                for task in tasks for node_id, node in task.nodes.items()}
    result = search_fixed_mapping(tasks, platform, capabilities, power,
        initial_mappings=(baseline,), seed=7, population_size=3, iterations=1)
    assert result.rta_feasible_count == 0
    assert result.best_provisional_mapping is None
    assert result.exact_incumbent_candidate is None
    assert not result.has_exact_incumbent
    assert result.status_counts.get(EvaluationStatus.INFEASIBLE.value, 0) > 0


def test_real_evaluation_budget_and_exact_only_incumbent(tmp_path):
    tasks, platform, rta, power = compact_formal_random_sample(101)
    assert rta.schedulable
    capabilities = _homogeneous_capabilities(tasks)
    baseline = {(task.task_id, node_id): int(node.mapped_resource)
                for task in tasks for node_id, node in task.nodes.items()}
    balanced = _balanced_mapping(tasks, platform)
    result = search_fixed_mapping(tasks, platform, capabilities, power,
        initial_mappings=(baseline, balanced), seed=101, population_size=4,
        iterations=2, phase_iterations=1, elitism_ratio=0.25,
        cache_dir=tmp_path, event_stages=(1,))
    assert result.evaluated_candidate_count <= 12
    assert result.cache_hit_count > 0
    assert result.rta_feasible_count > 0
    assert result.status_counts.get(EvaluationStatus.PARTIAL.value, 0) > 0
    assert result.exact_incumbent_candidate is None
    assert result.exact_incumbent_mapping is None
    assert result.exact_incumbent_mw is None

