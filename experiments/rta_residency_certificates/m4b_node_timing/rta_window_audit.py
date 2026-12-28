"""Read-only adapters exposing the exact formal RTA window semantics."""
from __future__ import annotations

from dataclasses import asdict

from src.hard_rta import _instance_window
from src.model import Task


def audit_task_windows(task: Task, response_bound: int) -> list[dict]:
    analysis = task.require_static_analysis()
    rows = []
    for node_id, node in sorted(task.nodes.items()):
        static = analysis.node_windows[node_id]
        response_latest = response_bound - int(analysis.lb[node_id])
        carry = _instance_window(static, task.period, 1, float(task.deadline))
        rows.append({
            "task_id": task.task_id, "node_id": node_id,
            "formal_static": asdict(static),
            "m4b_response_est": int(analysis.est[node_id]),
            "m4b_response_lst": response_latest,
            "lp_instance_1": asdict(carry),
            "deadline_minus_response_shift": int(task.deadline) - response_bound,
            "endpoint_semantics": "RTA closed-float; M4B integer half-open",
        })
    return rows
