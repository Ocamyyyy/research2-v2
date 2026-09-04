"""Tests for soft FPGA batch domain objects and schedule containers."""

import pytest

from src.model import Criticality, Node, NodeInstance, NodeType
from src.soft_schedule import (
    SoftCPUReadyEntry,
    SoftFPGABatch,
    SoftFPGABatchCandidate,
    SoftFPGASchedule,
    SoftNodeInstanceRef,
    submit_batch_candidate,
)


def _soft_fpga_instance(*, job_id: int) -> NodeInstance:
    """Create one soft FPGA node instance."""

    return NodeInstance(
        task_id=2,
        job_id=job_id,
        node_id=5,
        criticality=Criticality.SOFT,
        node_type=NodeType.FPGA,
        remaining_time=7,
    )


def test_soft_fpga_batch_candidate_validates_instances_and_batch_size() -> None:
    """Verify candidate batch size derives from instances and validates consistency."""

    instances = tuple(SoftNodeInstanceRef.from_instance(_soft_fpga_instance(job_id=job_id)) for job_id in (1, 2))
    candidate = SoftFPGABatchCandidate(
        task_id=2,
        node_id=5,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=instances,
    )

    assert candidate.batch_size == 2

    with pytest.raises(ValueError, match="non-empty"):
        SoftFPGABatchCandidate(
            task_id=2,
            node_id=5,
            target_rp_id=10,
            requires_reconfiguration=True,
            instances=(),
        )

    with pytest.raises(ValueError, match="task_id must match"):
        SoftFPGABatchCandidate(
            task_id=3,
            node_id=5,
            target_rp_id=10,
            requires_reconfiguration=True,
            instances=instances,
        )

    with pytest.raises(ValueError, match="must not contain duplicates"):
        SoftFPGABatchCandidate(
            task_id=2,
            node_id=5,
            target_rp_id=10,
            requires_reconfiguration=True,
            instances=(instances[0], instances[0]),
        )


def test_soft_cpu_ready_entry_validates_and_consumes_remaining_time() -> None:
    """Verify lightweight soft CPU ready entries track remaining execution time."""

    entry = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=4, job_id=2, node_id=1),
        remaining_time=2,
    )
    assert entry.consume_one_unit() is False
    assert entry.remaining_time == 1
    assert entry.consume_one_unit() is True
    assert entry.remaining_time == 0

    with pytest.raises(ValueError, match="must be positive"):
        SoftCPUReadyEntry(
            node=SoftNodeInstanceRef(task_id=4, job_id=2, node_id=1),
            remaining_time=0,
        )
    with pytest.raises(ValueError, match="non-positive remaining_time"):
        entry.consume_one_unit()


def test_soft_fpga_batch_properties_and_validation() -> None:
    """Verify submitted batch interval helpers and validation rules."""

    instances = tuple(SoftNodeInstanceRef.from_instance(_soft_fpga_instance(job_id=job_id)) for job_id in (1, 2))
    batch = SoftFPGABatch(
        batch_id=1,
        task_id=2,
        node_id=5,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=instances,
        submit_time=10,
        config_end_time=10,
        execution_end_time=20,
    )

    assert batch.batch_size == 2
    assert batch.configuration_interval == (10, 10)
    assert batch.execution_interval == (10, 20)
    assert batch.rp_occupancy_interval == (10, 20)
    assert batch.configuration_time == 0
    assert batch.execution_time == 10
    assert batch.occupancy_time == 10

    with pytest.raises(ValueError, match="submit_time <= config_end_time <= execution_end_time"):
        SoftFPGABatch(
            batch_id=1,
            task_id=2,
            node_id=5,
            target_rp_id=10,
            requires_reconfiguration=True,
            instances=instances,
            submit_time=10,
            config_end_time=9,
            execution_end_time=20,
        )

    with pytest.raises(ValueError, match="without reconfiguration"):
        SoftFPGABatch(
            batch_id=1,
            task_id=2,
            node_id=5,
            target_rp_id=10,
            requires_reconfiguration=False,
            instances=instances,
            submit_time=10,
            config_end_time=11,
            execution_end_time=20,
        )


def test_submit_batch_candidate_uses_node_template_times() -> None:
    """Verify batch submission helper computes configuration and execution bounds."""

    candidate = SoftFPGABatchCandidate(
        task_id=2,
        node_id=5,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=tuple(SoftNodeInstanceRef.from_instance(_soft_fpga_instance(job_id=job_id)) for job_id in range(1, 5)),
    )
    node = Node(
        task_id=2,
        node_id=5,
        node_type=NodeType.FPGA,
        execution_time=5,
        reconfiguration_time=3,
        mapped_resource=10,
    )

    batch = submit_batch_candidate(candidate, batch_id=1, submit_time=10, node=node)
    assert batch.config_end_time == 13
    assert batch.execution_end_time == 33

    reuse_candidate = SoftFPGABatchCandidate(
        task_id=2,
        node_id=5,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=candidate.instances,
    )
    reuse_batch = submit_batch_candidate(reuse_candidate, batch_id=2, submit_time=10, node=node)
    assert reuse_batch.config_end_time == 10
    assert reuse_batch.execution_end_time == 30


def test_soft_fpga_schedule_supports_ordered_queries() -> None:
    """Verify submitted batch container APIs and half-open active-time semantics."""

    schedule = SoftFPGASchedule()
    batch_2 = SoftFPGABatch(
        batch_id=2,
        task_id=2,
        node_id=5,
        target_rp_id=10,
        requires_reconfiguration=False,
        instances=(SoftNodeInstanceRef(task_id=2, job_id=2, node_id=5),),
        submit_time=5,
        config_end_time=5,
        execution_end_time=9,
    )
    batch_1 = SoftFPGABatch(
        batch_id=1,
        task_id=2,
        node_id=5,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(SoftNodeInstanceRef(task_id=2, job_id=1, node_id=5),),
        submit_time=3,
        config_end_time=4,
        execution_end_time=8,
    )

    schedule.add_batch(batch_2)
    schedule.add_batch(batch_1)

    assert len(schedule) == 2
    assert [batch.batch_id for batch in schedule] == [1, 2]
    assert schedule.get_batch(1) is batch_1
    assert [batch.batch_id for batch in schedule.batches_starting_at(3)] == [1]
    assert [batch.batch_id for batch in schedule.configurations_ending_at(4)] == [1]
    assert [batch.batch_id for batch in schedule.batches_finishing_at(8)] == [1]
    assert [batch.batch_id for batch in schedule.active_batches_at(4)] == [1]
    assert [batch.batch_id for batch in schedule.active_batches_at(5)] == [1, 2]
    assert [batch.batch_id for batch in schedule.active_batches_at(9)] == []
    assert schedule.remove_batch(1) is batch_1

    with pytest.raises(ValueError, match="already contains batch_id"):
        schedule.add_batch(batch_2)
    with pytest.raises(KeyError):
        schedule.remove_batch(999)
