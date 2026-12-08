from app.db.session import check_database_connection, check_schema_current
from app.main import app
from fastapi.testclient import TestClient

client = TestClient(app)


def test_root_endpoint():
    response = client.get("/")

    assert response.status_code == 200
    assert response.json()["message"] == "Welcome to MemoryMesh"


def test_health_endpoint():
    response = client.get("/health")

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "healthy"
    assert data["service"] == "MemoryMesh"
    assert data["database"] == "connected"
    assert data["schema"] == "current"


def test_database_connection():
    assert check_database_connection() is True


def test_schema_matches_current_migration_head():
    assert check_schema_current() is True


def test_liveness_does_not_depend_on_database():
    request_id = "eaf69d70-3cc7-4e8d-936c-fb2391980c2b"
    response = client.get("/live", headers={"X-Request-ID": request_id})
    assert response.status_code == 200
    assert response.json()["status"] == "alive"
    assert response.headers["X-Request-ID"] == request_id


def test_readiness_checks_database():
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["schema"] == "current"


def test_request_body_limit_rejects_oversized_payloads():
    response = client.post("/api/v1/ingestions", content=b"x" * 1_048_577)
    assert response.status_code == 413
    assert response.text == "Content Too Large"
