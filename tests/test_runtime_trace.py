"""Tests for runtime execution trace recording and visualization."""

from pathlib import Path

from src.platform import Platform, Resource, ResourceType
from src.runtime import RuntimeExecutionSnapshot
from src.runtime_state import ExecutionRef
from src.runtime_trace import RuntimeExecutionSlice, RuntimeTrace, _label_for_width
from src.soft_schedule import SoftCPUReadyEntry, SoftFPGABatch, SoftNodeInstanceRef


def _build_platform() -> Platform:
    return Platform(
        cpus={
            0: Resource(resource_id=0, resource_type=ResourceType.CPU),
            1: Resource(resource_id=1, resource_type=ResourceType.CPU),
        },
        rps={10: Resource(resource_id=10, resource_type=ResourceType.FPGA_RP)},
        rec=Resource(resource_id=99, resource_type=ResourceType.REC),
        initial_rp_state={10: None},
    )


def test_runtime_trace_records_and_merges_same_soft_cpu_interval() -> None:
    platform = _build_platform()
    trace = RuntimeTrace()
    entry = SoftCPUReadyEntry(
        node=SoftNodeInstanceRef(task_id=3, job_id=2, node_id=1),
        remaining_time=4,
    )

    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=0,
            end=1,
            resource_executions={0: entry, 1: None, 10: None},
            rec_execution=None,
            active_batches={},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )
    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=1,
            end=2,
            resource_executions={
                0: SoftCPUReadyEntry(
                    node=SoftNodeInstanceRef(task_id=3, job_id=2, node_id=1),
                    remaining_time=3,
                ),
                1: None,
                10: None,
            },
            rec_execution=None,
            active_batches={},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )

    assert len(trace.slices) == 1
    assert trace.slices[0].start == 0
    assert trace.slices[0].end == 2
    assert trace.slices[0].execution_kind == "soft_cpu_node"


def test_runtime_trace_records_soft_batch_with_all_job_ids_and_rec_configuration() -> None:
    platform = _build_platform()
    trace = RuntimeTrace()
    batch = SoftFPGABatch(
        batch_id=7,
        task_id=5,
        node_id=2,
        target_rp_id=10,
        requires_reconfiguration=True,
        instances=(
            SoftNodeInstanceRef(task_id=5, job_id=4, node_id=2),
            SoftNodeInstanceRef(task_id=5, job_id=5, node_id=2),
        ),
        submit_time=3,
        config_end_time=4,
        execution_end_time=6,
    )

    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=3,
            end=4,
            resource_executions={0: None, 1: None, 10: ExecutionRef.soft_batch(7)},
            rec_execution=ExecutionRef.soft_batch(7),
            active_batches={7: batch},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )

    assert len(trace.slices) == 2
    rp_slice = next(slice_ for slice_ in trace.slices if slice_.resource_kind == "rp")
    rec_slice = next(slice_ for slice_ in trace.slices if slice_.resource_kind == "rec")
    assert rp_slice.batch_job_ids == (4, 5)
    assert rec_slice.batch_job_ids == (4, 5)
    assert rp_slice.phase == "configuration"
    assert rec_slice.phase == "configuration"


def test_runtime_trace_keeps_preempted_hard_node_intervals_separate() -> None:
    platform = _build_platform()
    trace = RuntimeTrace()

    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=0,
            end=1,
            resource_executions={0: ExecutionRef.hard_node(0, 1, 0), 1: None, 10: None},
            rec_execution=None,
            active_batches={},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )
    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=1,
            end=2,
            resource_executions={0: None, 1: None, 10: None},
            rec_execution=None,
            active_batches={},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )
    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=2,
            end=3,
            resource_executions={0: ExecutionRef.hard_node(0, 1, 0), 1: None, 10: None},
            rec_execution=None,
            active_batches={},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )

    hard_slices = [slice_ for slice_ in trace.slices if slice_.execution_kind == "hard_node"]
    assert len(hard_slices) == 2
    assert hard_slices[0].start == 0 and hard_slices[0].end == 1
    assert hard_slices[1].start == 2 and hard_slices[1].end == 3


def test_runtime_trace_visualize_writes_png(tmp_path: Path) -> None:
    platform = _build_platform()
    trace = RuntimeTrace()
    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=0,
            end=1,
            resource_executions={0: ExecutionRef.hard_node(0, 1, 0), 1: None, 10: None},
            rec_execution=None,
            active_batches={},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )

    output_path = tmp_path / "runtime_execution_timeline.png"
    trace.visualize(platform=platform, output_path=output_path, show=False)

    assert output_path.exists()
    assert output_path.stat().st_size > 0


def test_runtime_trace_merges_same_resource_even_when_other_resources_are_interleaved() -> None:
    trace = RuntimeTrace()

    trace.append_slice(
        RuntimeExecutionSlice(
            start=0,
            end=1,
            resource_id=0,
            resource_kind="cpu",
            execution_kind="hard_node",
            task_id=1,
            job_id=1,
            node_id=0,
            phase="execution",
        )
    )
    trace.append_slice(
        RuntimeExecutionSlice(
            start=0,
            end=1,
            resource_id=1,
            resource_kind="cpu",
            execution_kind="hard_node",
            task_id=2,
            job_id=1,
            node_id=0,
            phase="execution",
        )
    )
    trace.append_slice(
        RuntimeExecutionSlice(
            start=0,
            end=1,
            resource_id=10,
            resource_kind="rp",
            execution_kind="hard_node",
            task_id=3,
            job_id=1,
            node_id=2,
            phase="execution",
        )
    )
    trace.append_slice(
        RuntimeExecutionSlice(
            start=0,
            end=1,
            resource_id=99,
            resource_kind="rec",
            execution_kind="hard_node",
            task_id=3,
            job_id=1,
            node_id=2,
            phase="configuration",
        )
    )
    trace.append_slice(
        RuntimeExecutionSlice(
            start=1,
            end=2,
            resource_id=0,
            resource_kind="cpu",
            execution_kind="hard_node",
            task_id=1,
            job_id=1,
            node_id=0,
            phase="execution",
        )
    )

    cpu0_slices = [
        slice_
        for slice_ in trace.slices
        if (slice_.resource_id, slice_.resource_kind) == (0, "cpu")
    ]
    assert len(cpu0_slices) == 1
    assert cpu0_slices[0].start == 0
    assert cpu0_slices[0].end == 2


def test_runtime_trace_does_not_merge_different_job_ids_on_same_resource() -> None:
    trace = RuntimeTrace()

    trace.append_slice(
        RuntimeExecutionSlice(
            start=0,
            end=1,
            resource_id=0,
            resource_kind="cpu",
            execution_kind="hard_node",
            task_id=1,
            job_id=1,
            node_id=0,
            phase="execution",
        )
    )
    trace.append_slice(
        RuntimeExecutionSlice(
            start=1,
            end=2,
            resource_id=0,
            resource_kind="cpu",
            execution_kind="hard_node",
            task_id=1,
            job_id=2,
            node_id=0,
            phase="execution",
        )
    )

    assert len(trace.slices) == 2


def test_runtime_trace_does_not_merge_soft_batch_configuration_with_execution() -> None:
    trace = RuntimeTrace()

    trace.append_slice(
        RuntimeExecutionSlice(
            start=0,
            end=1,
            resource_id=10,
            resource_kind="rp",
            execution_kind="soft_fpga_batch",
            task_id=5,
            node_id=2,
            batch_id=7,
            batch_job_ids=(4, 5),
            phase="configuration",
        )
    )
    trace.append_slice(
        RuntimeExecutionSlice(
            start=1,
            end=2,
            resource_id=10,
            resource_kind="rp",
            execution_kind="soft_fpga_batch",
            task_id=5,
            node_id=2,
            batch_id=7,
            batch_job_ids=(4, 5),
            phase="execution",
        )
    )

    assert len(trace.slices) == 2


def test_runtime_trace_label_policy_uses_width_thresholds() -> None:
    long_slice = RuntimeExecutionSlice(
        start=0,
        end=3,
        resource_id=0,
        resource_kind="cpu",
        execution_kind="hard_node",
        task_id=1,
        job_id=1,
        node_id=0,
        phase="execution",
    )
    medium_slice = RuntimeExecutionSlice(
        start=0,
        end=2,
        resource_id=10,
        resource_kind="rp",
        execution_kind="soft_fpga_batch",
        task_id=5,
        node_id=2,
        batch_id=7,
        batch_job_ids=(4, 5),
        phase="execution",
    )
    short_slice = RuntimeExecutionSlice(
        start=0,
        end=1,
        resource_id=99,
        resource_kind="rec",
        execution_kind="soft_fpga_batch",
        task_id=5,
        node_id=2,
        batch_id=7,
        batch_job_ids=(4, 5),
        phase="configuration",
    )

    assert _label_for_width(long_slice) == ("H T1:J1:N0", 8)
    assert _label_for_width(medium_slice) == ("S-B7 T5:N2", 6)
    assert _label_for_width(short_slice) == (None, 0)


def test_runtime_trace_records_soft_batch_without_active_batch_metadata() -> None:
    platform = _build_platform()
    trace = RuntimeTrace()

    trace.record_interval(
        RuntimeExecutionSnapshot(
            start=4,
            end=5,
            resource_executions={0: None, 1: None, 10: ExecutionRef.soft_batch(9)},
            rec_execution=ExecutionRef.soft_batch(9),
            active_batches={},
        ),
        hard_tasks={},
        soft_tasks={},
        platform=platform,
    )

    assert len(trace.slices) == 2
    rp_slice = next(slice_ for slice_ in trace.slices if slice_.resource_kind == "rp")
    rec_slice = next(slice_ for slice_ in trace.slices if slice_.resource_kind == "rec")
    assert rp_slice.batch_id == 9
    assert rec_slice.batch_id == 9
    assert rp_slice.task_id is None
    assert rec_slice.task_id is None
