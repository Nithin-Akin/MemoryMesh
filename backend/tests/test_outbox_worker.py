import uuid
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import ProgrammingError

from app.db.session import SessionLocal
from app.integrations.llm.extractor import ExtractionProviderError
from app.models.audit import AuditEvent
from app.models.episode import Episode
from app.models.outbox import OutboxEvent
from app.models.tenant import Tenant
from app.services import outbox_worker
from app.services.extraction_service import InvalidExtractionOutput
from app.services.outbox_worker import (
    claim_next_event,
    handle_extraction_event,
    run_once,
    run_worker,
)


def _create_event(*, status="pending", lease_owner=None, lease_expires_at=None):
    tenant_id = uuid.uuid4()
    event = OutboxEvent(
        tenant_id=tenant_id,
        event_type="test_event",
        aggregate_type="test",
        aggregate_id=uuid.uuid4(),
        payload={},
        status=status,
        lease_owner=lease_owner,
        lease_expires_at=lease_expires_at,
        available_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    with SessionLocal.begin() as db:
        db.add(
            Tenant(
                id=tenant_id,
                name=f"Outbox worker test {tenant_id}",
                slug=f"outbox-test-{tenant_id.hex}",
            )
        )
        db.flush()
        db.add(event)
        db.flush()
        event_id = event.id
    return tenant_id, event_id


def test_worker_acknowledges_only_after_handler_succeeds():
    tenant_id, event_id = _create_event()
    seen = []

    assert run_once(
        SessionLocal,
        "worker-success",
        lambda _db, event: seen.append(event.id),
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert seen == [event_id]
        assert event.status == "processed"
        assert event.processed_at is not None
        assert event.attempts == 1
        assert event.lease_owner is None


def test_event_scoped_worker_leaves_other_pending_events_untouched():
    tenant_id, selected_event_id = _create_event()
    other_event = OutboxEvent(
        tenant_id=tenant_id,
        event_type="test_event",
        aggregate_type="test",
        aggregate_id=uuid.uuid4(),
        payload={},
        status="pending",
        attempts=0,
        available_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    with SessionLocal.begin() as db:
        db.add(other_event)
        db.flush()
        other_event_id = other_event.id

    processed_ids = []
    assert run_once(
        SessionLocal,
        "worker-event-scoped",
        lambda _db, event: processed_ids.append(event.id),
        tenant_id=tenant_id,
        event_id=selected_event_id,
    )

    with SessionLocal() as db:
        selected = db.get(OutboxEvent, selected_event_id)
        untouched = db.get(OutboxEvent, other_event_id)
        assert processed_ids == [selected_event_id]
        assert selected.status == "processed"
        assert selected.attempts == 1
        assert untouched.status == "pending"
        assert untouched.attempts == 0


def test_event_scoped_worker_requires_tenant_scope():
    with SessionLocal() as db, pytest.raises(ValueError, match="tenant_id is required"):
        claim_next_event(db, "worker-no-tenant", event_id=uuid.uuid4())


def test_tenant_worker_excludes_old_pending_event_and_processes_new_event():
    tenant_id, excluded_event_id = _create_event()
    new_event = OutboxEvent(
        tenant_id=tenant_id,
        event_type="test_event",
        aggregate_type="test",
        aggregate_id=uuid.uuid4(),
        payload={},
        status="pending",
        attempts=0,
        available_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    with SessionLocal.begin() as db:
        db.add(new_event)
        db.flush()
        new_event_id = new_event.id

    processed_ids = []
    assert run_once(
        SessionLocal,
        "worker-tenant-excluded-event",
        lambda _db, event: processed_ids.append(event.id),
        tenant_id=tenant_id,
        exclude_event_ids={excluded_event_id},
    )

    with SessionLocal() as db:
        excluded = db.get(OutboxEvent, excluded_event_id)
        processed = db.get(OutboxEvent, new_event_id)
        assert processed_ids == [new_event_id]
        assert excluded.status == "pending"
        assert excluded.attempts == 0
        assert processed.status == "processed"
        assert processed.attempts == 1


def test_continuous_worker_forwards_tenant_and_exclusion_scope(monkeypatch):
    tenant_id = uuid.uuid4()
    excluded_event_id = uuid.uuid4()
    stopped = Event()
    calls = []

    def fake_run_once(session_factory, worker_id, handler, **kwargs):
        calls.append(kwargs)
        stopped.set()
        return False

    monkeypatch.setattr(outbox_worker, "run_once", fake_run_once)
    run_worker(
        SessionLocal,
        "worker-scope-forwarding",
        stop_event=stopped,
        tenant_id=tenant_id,
        exclude_event_ids={excluded_event_id},
    )
    assert calls == [
        {
            "tenant_id": tenant_id,
            "event_id": None,
            "exclude_event_ids": {excluded_event_id},
        }
    ]


def test_long_running_handler_renews_lease_before_another_worker_can_claim():
    tenant_id, event_id = _create_event()
    started = Event()
    release = Event()
    finished = Event()

    def handler(_db, _event):
        started.set()
        release.wait(timeout=5)

    def run_worker():
        try:
            run_once(
                SessionLocal,
                "long-worker",
                handler,
                lease_seconds=2,
                tenant_id=tenant_id,
            )
        finally:
            finished.set()

    worker = Thread(target=run_worker)
    worker.start()
    assert started.wait(timeout=2)
    with SessionLocal() as db:
        original_expiry = db.get(OutboxEvent, event_id).lease_expires_at

    deadline = monotonic() + 4
    renewed = False
    while monotonic() < deadline:
        with SessionLocal() as db:
            current_expiry = db.get(OutboxEvent, event_id).lease_expires_at
        if current_expiry is not None and current_expiry > original_expiry:
            renewed = True
            break
        Event().wait(0.05)
    assert renewed

    with SessionLocal.begin() as db:
        assert (
            claim_next_event(
                db, "competing-worker", lease_seconds=2, tenant_id=tenant_id
            )
            is None
        )

    release.set()
    assert finished.wait(timeout=3)
    worker.join(timeout=3)
    assert not worker.is_alive()
    with SessionLocal() as db:
        assert db.get(OutboxEvent, event_id).status == "processed"


def test_worker_failure_is_durable_and_retried_with_backoff():
    tenant_id, event_id = _create_event()

    def fail(_db, _event):
        raise RuntimeError("sensitive provider detail must not be persisted")

    assert run_once(
        SessionLocal,
        "worker-failure",
        fail,
        base_backoff_seconds=17,
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "pending"
        assert event.last_error == "RuntimeError"
        assert "sensitive" not in event.last_error
        assert event.available_at >= datetime.now(UTC) + timedelta(seconds=16)
        assert event.attempts == 1


def test_transient_provider_unavailability_uses_bounded_backoff():
    tenant_id, event_id = _create_event()

    def fail(_db, _event):
        raise ExtractionProviderError("temporary provider outage", "gemini_http_503")

    assert run_once(
        SessionLocal,
        "worker-transient-provider",
        fail,
        max_attempts=3,
        base_backoff_seconds=7,
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "pending"
        assert event.last_error == "ExtractionProviderError:gemini_http_503"
        assert event.available_at >= datetime.now(UTC) + timedelta(seconds=6)


def test_permanent_provider_error_fails_without_consuming_retries():
    tenant_id, event_id = _create_event()

    def fail(_db, _event):
        raise ExtractionProviderError("do not log the provider body", "gemini_http_401")

    assert run_once(
        SessionLocal,
        "worker-permanent-provider",
        fail,
        max_attempts=8,
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "failed"
        assert event.attempts == 1
        assert event.last_error == "ExtractionProviderError:gemini_http_401"
        assert "provider body" not in event.last_error


def test_insufficient_privilege_is_permanent_and_does_not_retry():
    tenant_id, event_id = _create_event()

    class InsufficientPrivilegeError(Exception):
        sqlstate = "42501"
        diag = SimpleNamespace(
            table_name="episodes",
            column_name=None,
            constraint_name=None,
        )

    def fail(_db, _event):
        raise ProgrammingError(
            "SELECT ... FOR UPDATE",
            None,
            InsufficientPrivilegeError("permission denied for table episodes"),
        )

    assert run_once(
        SessionLocal,
        "worker-insufficient-privilege",
        fail,
        max_attempts=8,
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "failed"
        assert event.attempts == 1
        assert event.last_error == "ProgrammingError"


def test_invalid_extraction_schema_is_terminal_and_records_safe_reason():
    tenant_id, event_id = _create_event()

    assert run_once(
        SessionLocal,
        "worker-invalid-schema",
        lambda _db, _event: (_ for _ in ()).throw(
            InvalidExtractionOutput("invalid_extraction_schema")
        ),
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "failed"
        assert event.attempts == 1
        assert event.last_error == "InvalidExtractionOutput:invalid_extraction_schema"


def test_schema_diagnostic_is_persisted_without_model_values():
    tenant_id, event_id = _create_event()

    def fail(_db, _event):
        raise InvalidExtractionOutput(
            "invalid_extraction_schema",
            (
                {
                    "path": "claims.0.subject_type",
                    "category": "invalid_enum",
                    "expected": "entity type: person, organization, place, concept, or other",
                },
            ),
        )

    assert run_once(SessionLocal, "worker-schema-diagnostic", fail, tenant_id=tenant_id)

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "failed"
        assert "category=invalid_enum" in event.last_error
        assert "path=claims.0.subject_type" in event.last_error
        assert "expected=entity type:" in event.last_error
        assert "API_KEY" not in event.last_error


def test_expired_lease_is_claimed_again_by_another_worker():
    tenant_id, event_id = _create_event(
        status="processing",
        lease_owner="dead-worker",
        lease_expires_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    with SessionLocal.begin() as db:
        event = claim_next_event(db, "recovery-worker", tenant_id=tenant_id)
        assert event is not None and event.id == event_id
        assert event.lease_owner == "recovery-worker"
        assert event.attempts == 1

    with SessionLocal() as db:
        persisted = db.get(OutboxEvent, event_id)
        assert persisted is not None
        assert persisted.status == "processing"
        assert persisted.lease_expires_at > datetime.now(UTC)


def test_expired_lease_at_attempt_limit_is_recorded_as_failed():
    tenant_id, event_id = _create_event(
        status="processing",
        lease_owner="dead-worker",
        lease_expires_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    with SessionLocal.begin() as db:
        db.execute(
            OutboxEvent.__table__.update()
            .where(OutboxEvent.id == event_id)
            .values(attempts=1)
        )
        assert (
            claim_next_event(db, "recovery-worker", max_attempts=1, tenant_id=tenant_id)
            is None
        )
    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "failed"
        assert event.lease_owner is None
        assert event.last_error == "LeaseExpired"


def test_poison_event_reaches_durable_failed_state():
    tenant_id, event_id = _create_event()

    assert run_once(
        SessionLocal,
        "worker-poison",
        lambda _db, _event: (_ for _ in ()).throw(ValueError("bad payload")),
        max_attempts=1,
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "failed"
        assert event.last_error == "ValueError"


def test_extraction_outbox_handler_persists_empty_success_idempotently():
    tenant_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(
            Tenant(
                id=tenant_id,
                name=f"Worker extraction {tenant_id}",
                slug=f"worker-extraction-{tenant_id.hex}",
            )
        )
        db.flush()
        db.add(
            Episode(
                id=episode_id,
                tenant_id=tenant_id,
                source="user_statement",
                content="No extractable facts in this note.",
                metadata_json={},
            )
        )
        db.add(
            OutboxEvent(
                tenant_id=tenant_id,
                event_type="extract_episode",
                aggregate_type="episode",
                aggregate_id=episode_id,
                payload={"episode_id": str(episode_id)},
            )
        )

    class EmptyExtractor:
        provider_name = "test-fake"
        model = "empty-fake"

        def extract(self, _source_text):
            return '{"claims": []}'

    fake = EmptyExtractor()
    assert run_once(
        SessionLocal,
        "worker-extraction",
        lambda db, event: handle_extraction_event(db, event, extractor=fake),
        tenant_id=tenant_id,
    )

    with SessionLocal() as db:
        event = db.scalar(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == tenant_id,
                OutboxEvent.aggregate_id == episode_id,
            )
        )
        completion_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.resource_id == episode_id,
                AuditEvent.action == "episode_extraction_completed",
            )
        )
        assert event is not None and event.status == "processed"
        assert completion_count == 1
