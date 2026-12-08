import uuid

from app.db.session import SessionLocal
from app.main import app
from app.models.audit import AuditEvent
from fastapi.testclient import TestClient
from sqlalchemy import func, select


def test_ingestion_api_persists_and_returns_idempotent_episode():
    idempotency_key = f"api-test-{uuid.uuid4()}"
    client = TestClient(app)
    episode_id = None
    payload = {
        "content": "Production Server A uses Python 3.12.",
        "source_type": "user_statement",
        "idempotency_key": idempotency_key,
    }

    try:
        first = client.post("/api/v1/ingestions", json=payload)
        assert first.status_code == 202
        assert first.json()["created"] is True
        assert first.json()["status"] == "queued"
        episode_id = first.json()["episode_id"]

        repeated = client.post("/api/v1/ingestions", json=payload)
        assert repeated.status_code == 202
        assert repeated.json()["created"] is False
        assert repeated.json()["episode_id"] == episode_id

        with SessionLocal() as db:
            ingestion_audits = db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.action == "episode_ingested",
                    AuditEvent.resource_id == uuid.UUID(episode_id),
                )
            )
            assert ingestion_audits == 1

        audit_page = client.get(
            "/api/v1/audit",
            params={"action": "episode_ingested", "resource_id": episode_id},
        )
        assert audit_page.status_code == 200, audit_page.text
        assert audit_page.json()["total"] == 1
        assert audit_page.json()["items"][0]["resource_id"] == episode_id

        detail = client.get(f"/api/v1/ingestions/{episode_id}")
        assert detail.status_code == 200
        assert detail.json()["content"] == payload["content"]
        assert detail.json()["status"] == "queued"

        mismatched = {**payload, "content": "A different memory."}
        assert client.post("/api/v1/ingestions", json=mismatched).status_code == 409

        cross_tenant_selector = {**payload, "tenant_id": str(uuid.uuid4())}
        assert client.post("/api/v1/ingestions", json=cross_tenant_selector).status_code == 422
    finally:
        # Ingestion/audit rows are retained until the disposable DB is dropped.
        pass
