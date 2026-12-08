import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from app.db.session import SessionLocal
from app.models.history import TenantHistoryClock, TenantHistoryEvent
from app.models.tenant import Tenant
from app.services.tenant_history import allocate_tenant_revision
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError


@pytest.fixture
def history_tenant():
    tenant_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="History Test", slug=f"history-{tenant_id.hex}"))
    yield tenant_id
    # Tenant history is immutable; the test runner drops its disposable DB.


def test_allocator_timestamps_are_monotonic(history_tenant):
    with SessionLocal.begin() as db:
        first = allocate_tenant_revision(db, history_tenant, "first")
    with SessionLocal.begin() as db:
        second = allocate_tenant_revision(db, history_tenant, "second")

    assert second.system_timestamp >= first.system_timestamp


def test_repeated_allocation_in_one_transaction_uses_one_revision(history_tenant):
    with SessionLocal.begin() as db:
        first = allocate_tenant_revision(db, history_tenant, "test_operation")
        second = allocate_tenant_revision(db, history_tenant, "another_internal_change")
        assert first == second

    with SessionLocal() as db:
        assert db.scalar(
            select(func.count())
            .select_from(TenantHistoryEvent)
            .where(TenantHistoryEvent.tenant_id == history_tenant)
        ) == 1


def test_revision_and_timestamp_roll_back_with_operation(history_tenant):
    with SessionLocal.begin() as db:
        committed = allocate_tenant_revision(db, history_tenant, "committed")

    with SessionLocal() as db:
        transaction = db.begin()
        rolled_back = allocate_tenant_revision(db, history_tenant, "rolled_back")
        transaction.rollback()

    with SessionLocal.begin() as db:
        retried = allocate_tenant_revision(db, history_tenant, "retry")

    assert committed.revision == 1
    assert rolled_back.revision == 2
    assert retried.revision == 2
    assert retried.system_timestamp >= committed.system_timestamp


def test_concurrent_transactions_receive_serialized_revisions(history_tenant):
    barrier = Barrier(2)

    def allocate():
        with SessionLocal.begin() as db:
            barrier.wait(timeout=10)
            return allocate_tenant_revision(db, history_tenant, "parallel_write").revision

    with ThreadPoolExecutor(max_workers=2) as executor:
        revisions = sorted(executor.map(lambda _: allocate(), range(2)))

    assert revisions == [1, 2]
    with SessionLocal() as db:
        clock = db.get(TenantHistoryClock, history_tenant)
        assert clock is not None
        assert clock.revision == 2
        assert clock.effective_system_timestamp is not None


def test_direct_clock_and_event_writes_are_rejected(history_tenant):
    with SessionLocal.begin() as db:
        allocated = allocate_tenant_revision(db, history_tenant, "seed")

    with pytest.raises(DBAPIError), SessionLocal.begin() as db:
        db.execute(
            update(TenantHistoryClock)
            .where(TenantHistoryClock.tenant_id == history_tenant)
            .values(revision=allocated.revision + 1)
        )

    with pytest.raises(DBAPIError), SessionLocal.begin() as db:
        db.add(
            TenantHistoryEvent(
                tenant_id=history_tenant,
                revision=allocated.revision,
                operation_id=uuid.uuid4(),
                operation_type="forged_event",
                system_timestamp=allocated.system_timestamp,
            )
        )
