import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.models.episode import Episode
from app.models.tenant import Tenant
from app.schemas.ingestion import IngestionCreate
from app.services.ingestion_service import (
    _ensure_same_request,
    get_episode,
    ingest_episode,
)
from fastapi import HTTPException


class FakeSession:
    def __init__(self, existing=None):
        self.existing = existing
        self.added = []
        self.committed = False
        self.statement = None

    def scalar(self, statement):
        self.statement = statement
        return self.existing

    def in_transaction(self):
        return True

    def add(self, value):
        self.added.append(value)
        value.id = uuid.uuid4()
        value.created_at = datetime.now(UTC)

    def commit(self):
        self.committed = True

    def refresh(self, _value):
        pass


def _request(**overrides):
    values = {"content": "I work at Acme", "idempotency_key": "request-1"}
    values.update(overrides)
    return IngestionCreate(**values)


def test_ingestion_persists_original_content_under_resolved_tenant(monkeypatch):
    tenant = Tenant(id=uuid.uuid4(), slug="demo", name="Demo")
    session = FakeSession()
    monkeypatch.setattr(
        "app.services.ingestion_service.allocate_tenant_revision",
        lambda *_args, **_kwargs: SimpleNamespace(
            revision=1,
            system_timestamp=datetime.now(UTC),
            operation_id=uuid.uuid4(),
        ),
    )

    episode, created = ingest_episode(session, tenant, _request())

    assert created is True
    assert session.committed is True
    assert episode.tenant_id == tenant.id
    assert episode.content == "I work at Acme"
    assert episode.occurred_at is None


def test_matching_idempotency_replay_consumes_revision_and_returns_existing_episode(monkeypatch):
    existing = Episode(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        source="user_statement",
        external_id=None,
        idempotency_key="request-1",
        content="I work at Acme",
        occurred_at=None,
        metadata_json={},
    )
    session = FakeSession(existing)
    allocated = []
    monkeypatch.setattr(
        "app.services.ingestion_service.allocate_tenant_revision",
        lambda _db, tenant_id, operation_type: allocated.append(
            (tenant_id, operation_type)
        ),
    )

    episode, created = ingest_episode(
        session, Tenant(id=existing.tenant_id), _request()
    )

    assert episode is existing
    assert created is False
    assert session.committed is True
    assert allocated == [(existing.tenant_id, "episode_ingested")]


def test_reusing_idempotency_key_with_different_content_conflicts():
    existing = Episode(
        content="I work at Acme",
        source="user_statement",
        external_id=None,
        occurred_at=None,
        metadata_json={},
    )

    with pytest.raises(HTTPException) as error:
        _ensure_same_request(existing, _request(content="I work at Contoso"))

    assert error.value.status_code == 409


def test_ingestion_validation_rejects_naive_time_and_blank_content():
    with pytest.raises(ValueError):
        _request(occurred_at=datetime(2026, 12, 4, 12, 0))
    with pytest.raises(ValueError):
        _request(content="   ")


def test_episode_lookup_is_not_found_when_not_in_current_tenant():
    tenant_id = uuid.uuid4()
    session = FakeSession()
    with pytest.raises(HTTPException) as error:
        get_episode(session, Tenant(id=tenant_id), uuid.uuid4())

    assert error.value.status_code == 404
    assert "episodes.tenant_id" in str(session.statement)
    assert tenant_id in session.statement.compile().params.values()
