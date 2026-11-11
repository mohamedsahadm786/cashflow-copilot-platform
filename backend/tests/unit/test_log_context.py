"""Bound log fields disappear when their block ends, even inside one long-running task.

A worker that handles many jobs in one asyncio task must never carry job 1's tenant_id
into job 2's log lines. (Separate requests are safe anyway: each task copies the context.)
"""

from __future__ import annotations

import pytest

from cashflow.observability import context


def test_fields_are_gone_after_the_block() -> None:
    with context.bound(tenant_id="tenant-a"):
        assert context.current()["tenant_id"] == "tenant-a"
    assert "tenant_id" not in context.current()


def test_sequential_jobs_in_one_task_never_share_fields() -> None:
    seen = []
    for tenant in ("tenant-a", "tenant-b"):
        with context.bound(workflow_id=f"job-{tenant}"):
            if tenant == "tenant-a":
                with context.bound(tenant_id=tenant):
                    pass
            seen.append(dict(context.current()))
    assert seen == [{"workflow_id": "job-tenant-a"}, {"workflow_id": "job-tenant-b"}]


def test_nested_blocks_restore_the_outer_value() -> None:
    with context.bound(trace_id="outer"):
        with context.bound(trace_id="inner", user_id="u1"):
            assert context.current() == {"trace_id": "inner", "user_id": "u1"}
        assert context.current() == {"trace_id": "outer"}


def test_fields_are_reset_even_when_the_block_fails() -> None:
    with pytest.raises(RuntimeError), context.bound(tenant_id="tenant-a"):
        raise RuntimeError("job failed")
    assert "tenant_id" not in context.current()


def test_bound_fields_cannot_be_edited_in_place() -> None:
    with context.bound(tenant_id="tenant-a"):
        fields = context.current()
        with pytest.raises(TypeError):
            fields["tenant_id"] = "tenant-b"  # type: ignore[index]
