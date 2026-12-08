import uuid

import pytest
from app.db.session import SessionLocal, engine
from app.main import app
from app.models.audit import AuditEvent
from app.models.episode import Episode
from app.models.outbox import OutboxEvent
from app.models.tenant import Tenant
from app.models.user import TenantMembership, User
from app.services.auth_service import hash_password, issue_token
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text


@pytest.fixture
def operator_context():
    tenant_id = uuid.uuid4()
    other_tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    event_id = uuid.uuid4()
    email = f"operator-{uuid.uuid4().hex}@example.test"
    tenant_slug = f"operator-{tenant_id.hex}"
    with SessionLocal.begin() as db:
        db.add_all(
            [
                Tenant(id=tenant_id, name="Operator tenant", slug=tenant_slug),
                Tenant(
                    id=other_tenant_id,
                    name="Other operator tenant",
                    slug=f"other-{other_tenant_id.hex}",
                ),
            ]
        )
        db.flush()
        db.add(
            User(
                id=user_id,
                email=email,
                normalized_email=email,
                password_hash=hash_password("operator test password"),
                is_active=True,
            )
        )
        db.flush()
        db.add_all(
            [
                TenantMembership(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    role="owner",
                    is_active=True,
                ),
                TenantMembership(
                    tenant_id=other_tenant_id,
                    user_id=user_id,
                    role="owner",
                    is_active=True,
                ),
                Episode(
                    id=episode_id,
                    tenant_id=tenant_id,
                    source="user_statement",
                    content="Private test source for operator retry.",
                    metadata_json={},
                ),
                OutboxEvent(
                    id=event_id,
                    tenant_id=tenant_id,
                    event_type="extract_episode",
                    aggregate_type="episode",
                    aggregate_id=episode_id,
                    payload={"episode_id": str(episode_id)},
                    status="failed",
                    attempts=8,
                    last_error="ProviderUnavailable: redacted detail",
                ),
            ]
        )
    yield {
        "tenant_id": tenant_id,
        "other_tenant_id": other_tenant_id,
        "user_id": user_id,
        "episode_id": episode_id,
        "event_id": event_id,
        "tenant_slug": tenant_slug,
        "email": email,
    }


def _owner_headers(context):
    token = issue_token(context["user_id"], context["tenant_id"])
    return {"Authorization": f"Bearer {token}"}


def test_failed_extraction_retry_is_tenant_scoped_idempotent_and_audited(operator_context):
    headers = {**_owner_headers(operator_context), "Idempotency-Key": "retry-1"}
    body = {"reason": "provider_recovered"}
    with TestClient(app) as client:
        first = client.post(
            f"/api/v1/outbox/events/{operator_context['event_id']}/retry",
            headers=headers,
            json=body,
        )
        replay = client.post(
            f"/api/v1/outbox/events/{operator_context['event_id']}/retry",
            headers=headers,
            json=body,
        )
        foreign = client.post(
            f"/api/v1/outbox/events/{operator_context['event_id']}/retry",
            headers={
                "Authorization": f"Bearer {issue_token(operator_context['user_id'], operator_context['other_tenant_id'])}",
                "Idempotency-Key": "foreign-retry",
            },
            json=body,
        )

    assert first.status_code == 200, first.text
    assert first.json()["status"] == "pending"
    assert first.json()["attempts"] == 8
    assert first.json()["idempotent_replay"] is False
    assert replay.status_code == 200
    assert replay.json()["audit_event_id"] == first.json()["audit_event_id"]
    assert replay.json()["idempotent_replay"] is True
    assert foreign.status_code == 404

    with SessionLocal() as db:
        event = db.get(OutboxEvent, operator_context["event_id"])
        audit = db.get(AuditEvent, uuid.UUID(first.json()["audit_event_id"]))
        audit_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == operator_context["tenant_id"],
                AuditEvent.action == "outbox_event_requeued",
                AuditEvent.resource_id == operator_context["event_id"],
            )
        )
        assert event.status == "pending"
        assert event.attempts == 8
        assert event.last_error == "ProviderUnavailable: redacted detail"
        assert audit.event_metadata["previous_error_type"] == "ProviderUnavailable"
        assert "redacted detail" not in str(audit.event_metadata)
        assert audit_count == 1


def test_operator_retry_budget_is_bounded_and_idempotent_replay_still_works(operator_context):
    url = f"/api/v1/outbox/events/{operator_context['event_id']}/retry"
    body = {"reason": "provider_recovered"}
    headers = _owner_headers(operator_context)
    with SessionLocal.begin() as db:
        db.add_all(
            [
                AuditEvent(
                    tenant_id=operator_context["tenant_id"],
                    actor=str(operator_context["user_id"]),
                    action="outbox_event_requeued",
                    resource_type="outbox_event",
                    resource_id=operator_context["event_id"],
                    event_metadata={
                        "actor_id": str(operator_context["user_id"]),
                        "idempotency_key": f"previous-{index}",
                    },
                )
                for index in range(2)
            ]
        )
    # The event is still failed; the two previous operator attempts exhaust
    # the bounded intervention budget. A duplicate prior key remains replayable.
    with TestClient(app) as client:
        replay = client.post(
            url,
            headers={**headers, "Idempotency-Key": "previous-0"},
            json=body,
        )
        exhausted = client.post(
            url,
            headers={**headers, "Idempotency-Key": "retry-after-budget"},
            json=body,
        )
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert exhausted.status_code == 409


def test_versioned_runtime_cannot_delete_or_rewrite_append_only_records():
    with engine.connect() as db:
        if not db.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_versioned_runtime')")
        ):
            pytest.skip("isolated PostgreSQL cluster has no versioned runtime role")
        privileges = db.execute(
            text(
                """
                SELECT
                    has_table_privilege('memorymesh_versioned_runtime', 'public.claims', 'DELETE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.episodes', 'DELETE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.audit_events', 'DELETE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.claim_versions', 'DELETE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.audit_events', 'UPDATE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.evidence', 'UPDATE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.claim_versions', 'UPDATE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.claims', 'UPDATE'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.audit_events', 'INSERT'),
                    has_table_privilege('memorymesh_versioned_runtime', 'public.alembic_version', 'UPDATE')
                """
            )
        ).one()
    assert privileges == (
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        True,
        True,
        False,
    )


def test_owner_can_create_isolated_tenant_idempotently(operator_context):
    headers = {**_owner_headers(operator_context), "Idempotency-Key": "tenant-create-1"}
    body = {"name": "Conflict Demonstration"}
    with TestClient(app) as client:
        created = client.post("/api/v1/tenants", headers=headers, json=body)
        replay = client.post("/api/v1/tenants", headers=headers, json=body)
        override = client.post(
            "/api/v1/tenants",
            headers={**headers, "Idempotency-Key": "tenant-create-2"},
            json={**body, "tenant_id": str(operator_context["other_tenant_id"])},
        )

    assert created.status_code == 201, created.text
    assert replay.status_code == 201
    assert created.json()["tenant_id"] == replay.json()["tenant_id"]
    assert created.json()["created"] is True
    assert replay.json()["created"] is False
    assert override.status_code == 422

    with SessionLocal() as db:
        tenant_id = uuid.UUID(created.json()["tenant_id"])
        membership = db.scalar(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == operator_context["user_id"],
            )
        )
        audit = db.scalar(
            select(AuditEvent).where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.action == "tenant_created",
            )
        )
    assert membership.role == "owner"
    assert audit is not None
