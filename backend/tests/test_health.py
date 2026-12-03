from fastapi.testclient import TestClient

from app.main import app
from app.db.session import check_database_connection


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


def test_database_connection():
    assert check_database_connection() is True