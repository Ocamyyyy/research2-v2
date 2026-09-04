import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import scripts.reproduce_admission_failure as reproduce_script


@dataclass
class _DiagPath:
    task_id: int
    job_id: int
    path_id: int
    release_time: int
    stored_path_slack: float
    unreleased_margin: float
    effective_path_slack: float
    affected_by_rec: bool
    affected_by_target_rp: bool
    jointly_affected: bool
    predicted_rec_delay: float
    predicted_rp_delay: float
    predicted_sum_delay: float


@dataclass
class _Diag:
    affected_paths: tuple[_DiagPath, ...]


def test_reproduction_script_smoke_writes_outputs(tmp_path: Path, monkeypatch) -> None:
    attempt_dir = tmp_path / "attempt1"
    attempt_dir.mkdir(parents=True)
    workload_json = {
        "config": {
            "time_unit_ms": 1,
            "hard_task_count_range": [1, 1],
            "soft_task_count_range": [1, 1],
            "node_count_range": [1, 1],
            "edge_probability_range": [0.2, 0.2],
            "fpga_node_ratio_range": [0.5, 0.5],
            "baseline_time_mean_ms": 200.0,
            "baseline_time_std_ms": 100.0,
            "baseline_time_min_ms": 20,
            "baseline_time_max_ms": 400,
            "fpga_execution_ratio_range": [0.25, 1.0],
            "reconfiguration_time_mean_ms": 200.0,
            "reconfiguration_time_std_ms": 50.0,
            "reconfiguration_time_min_ms": 100,
            "reconfiguration_time_max_ms": 300,
            "hard_per_task_load_range": [0.1, 0.2],
            "soft_per_task_load_range": [0.4, 0.55],
            "hard_deadline_ratio_range": [0.7, 1.0],
            "soft_max_active_jobs_range": [5, 8],
            "seed": 123,
        },
        "simulation_horizon": 100,
        "workload_hash": "hash123",
    }
    (attempt_dir / "workload.json").write_text(json.dumps(workload_json), encoding="utf-8")

    workload = SimpleNamespace(task_set=SimpleNamespace(hard_tasks=lambda: [], soft_tasks=lambda: []))
    monkeypatch.setattr(reproduce_script, "_build_platform", lambda: object())
    monkeypatch.setattr(reproduce_script, "generate_experiment_mixed_task_set", lambda **kwargs: workload)
    monkeypatch.setattr(reproduce_script, "_serialize_workload", lambda *args, **kwargs: {"ok": True})
    monkeypatch.setattr(reproduce_script, "_hash_payload", lambda payload: "hash123")
    monkeypatch.setattr(reproduce_script, "analyze_hard_task_set", lambda tasks: object())
    monkeypatch.setattr(reproduce_script, "_prepare_soft_selection_view", lambda simulator: simulator)
    monkeypatch.setattr(
        reproduce_script,
        "_build_fpga_candidate_table",
        lambda **kwargs: [
            {
                "candidate_index": 0,
                "soft_task_id": 1,
                "soft_node_id": 0,
                "batch_size": 1,
                "target_rp_id": 100,
                "requires_reconfiguration": True,
                "policy_score": 1.0,
                "selected": True,
            }
        ],
    )

    class FakeSimulator:
        def __init__(self, **kwargs):
            self.state = SimpleNamespace(
                time=0,
                hard_schedule=SimpleNamespace(jobs={}),
                latest_valid_release_times={},
                active_soft_jobs={},
                soft_fpga_ready_queues={},
            )
            self.hard_task_by_id = {}
            self.soft_task_by_id = {}
            self.policy = object()
        def initialize(self):
            return self.state
        def step(self):
            self.state.time += 1
            return None

    monkeypatch.setattr(reproduce_script, "RuntimeSimulator", FakeSimulator)
    candidate = SimpleNamespace(task_id=1, node_id=0, target_rp_id=100, requires_reconfiguration=True, batch_size=1, instances=())
    monkeypatch.setattr(reproduce_script, "generate_soft_cpu_action_candidates", lambda **kwargs: [])
    monkeypatch.setattr(reproduce_script, "get_soft_fpga_candidate_provider", lambda method: (lambda **kwargs: [candidate]))
    monkeypatch.setattr(reproduce_script, "select_soft_schedule_actions", lambda **kwargs: SimpleNamespace(fpga_batch=candidate))
    monkeypatch.setattr(
        reproduce_script,
        "run_soft_batch_counterfactual_validation",
            lambda **kwargs: SimpleNamespace(
                current_time=10,
                candidate=candidate,
                admission=_Diag(
                    affected_paths=(_DiagPath(
                        task_id=2,
                        job_id=16,
                        path_id=2,
                    release_time=12,
                    stored_path_slack=5.0,
                    unreleased_margin=2.0,
                    effective_path_slack=7.0,
                    affected_by_rec=True,
                    affected_by_target_rp=True,
                    jointly_affected=True,
                        predicted_rec_delay=3.0,
                        predicted_rp_delay=3.0,
                        predicted_sum_delay=6.0,
                    ),)
                ),
            path_comparisons=(SimpleNamespace(
                task_id=2,
                job_id=16,
                path_id=2,
                stored_slack=5.0,
                old_finish=100,
                replan_only_finish=100,
                soft_replan_finish=106,
                replan_only_delta=0,
                soft_only_delta=6,
                total_delta=6,
            ),),
            replan_is_schedule_preserving=True,
            changed_path_count=0,
            max_absolute_replan_only_delta=0,
            original_failure_reproduced=True,
            reproduced_exception="boom",
            base_hard_schedule_text="base\n",
            replan_only_hard_schedule_text="replan\n",
            soft_replan_hard_schedule_text="soft\n",
        ),
    )

    output_dir = tmp_path / "out"
    reproduce_script.run_reproduction(
        attempt_dir=attempt_dir,
        seed=None,
        soft_load_range=None,
        method="proposed",
        failure_time=10,
        hard_task_id=2,
        hard_job_id=16,
        path_id=2,
        output_dir=output_dir,
    )
    assert (output_dir / "reproduction.json").exists()
    assert (output_dir / "selected_candidate.json").exists()
    assert (output_dir / "candidate_table.csv").exists()
    assert (output_dir / "summary.txt").exists()
