import uuid
from datetime import UTC, datetime

import pytest
from app.core.config import Settings, settings
from app.db.session import SessionLocal
from app.main import app
from app.models.conflict import ConflictCase
from app.models.tenant import Tenant
from app.models.user import TenantMembership, User
from app.services.auth_service import (
    AuthenticationError,
    hash_password,
    issue_token,
    login,
    verify_password,
    verify_token,
)
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select


@pytest.fixture
def auth_data(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret_key", "s" * 48)
    monkeypatch.setattr(settings, "app_env", "production")
    tenant_id = uuid.uuid4()
    other_tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    conflict_id = uuid.uuid4()
    email = f"auth-{uuid.uuid4().hex}@example.test"
    with SessionLocal.begin() as db:
        db.add_all(
            [
                Tenant(id=tenant_id, name="Auth tenant", slug=f"auth-{tenant_id.hex}"),
                Tenant(id=other_tenant_id, name="Other tenant", slug=f"other-{other_tenant_id.hex}"),
            ]
        )
        db.flush()
        user = User(
            id=user_id,
            email=email,
            normalized_email=email.casefold(),
            password_hash=hash_password("correct horse battery staple"),
            is_active=True,
        )
        db.add(user)
        db.flush()
        db.add(
            TenantMembership(
                tenant_id=tenant_id,
                user_id=user_id,
                role="reviewer",
                is_active=True,
            )
        )
        db.add(
            ConflictCase(
                id=conflict_id,
                tenant_id=other_tenant_id,
                conflict_type="value_mismatch",
                description="private case",
                status="open",
                severity="medium",
                details={},
            )
        )
    yield {
        "tenant_id": tenant_id,
        "tenant_slug": f"auth-{tenant_id.hex}",
        "other_tenant_id": other_tenant_id,
        "user_id": user_id,
        "email": email,
        "conflict_id": conflict_id,
    }


def test_scrypt_password_hash_and_constant_verification():
    encoded = hash_password("a sufficiently long password")
    assert encoded.startswith("scrypt$")
    assert verify_password("a sufficiently long password", encoded)
    assert not verify_password("wrong password", encoded)


def test_login_issues_a_signed_tenant_bound_token(auth_data):
    with SessionLocal() as db:
        user, tenant, membership, token = login(
            db,
            auth_data["email"],
            "correct horse battery staple",
            auth_data["tenant_slug"],
        )
    identity = verify_token(token)
    assert identity.user_id == auth_data["user_id"]
    assert identity.tenant_id == auth_data["tenant_id"]
    assert membership.role == "reviewer"
    assert tenant.id == auth_data["tenant_id"]
    assert user.id == auth_data["user_id"]


def test_login_fails_uniformly_for_bad_password_or_membership(auth_data):
    with SessionLocal() as db, pytest.raises(AuthenticationError):
        login(db, auth_data["email"], "wrong password", auth_data["tenant_slug"])
    with SessionLocal() as db, pytest.raises(AuthenticationError):
        login(db, auth_data["email"], "correct horse battery staple", "unknown-tenant")


def test_token_signature_and_expiry_are_checked(auth_data, monkeypatch):
    token = issue_token(auth_data["user_id"], auth_data["tenant_id"])
    header, payload, signature = token.split(".")
    with pytest.raises(AuthenticationError):
        verify_token(f"{header}.{payload}.{signature[:-1]}x")
    monkeypatch.setattr("app.services.auth_service.time.time", lambda: datetime.now(UTC).timestamp() + 10_000)
    with pytest.raises(AuthenticationError):
        verify_token(token)


def test_protected_openapi_operations_use_bearer_authentication(auth_data):
    with TestClient(app) as client:
        schema = client.get("/openapi.json").json()

    assert schema["components"]["securitySchemes"]["HTTPBearer"] == {
        "type": "http",
        "scheme": "bearer",
    }
    assert schema["paths"]["/api/v1/memories"]["get"]["security"] == [
        {"HTTPBearer": []}
    ]


def test_production_settings_reject_missing_or_placeholder_jwt_secrets():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://localhost/memorymesh",
            app_env="production",
        )
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://localhost/memorymesh",
            app_env="production",
            jwt_secret_key="replace_with_a_random_secret_of_at_least_32_bytes",
        )
    settings_with_secret = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://localhost/memorymesh",
        app_env="production",
        jwt_secret_key="x" * 48,
    )
    assert settings_with_secret.app_env == "production"


def test_http_auth_tenant_isolation_and_reviewer_role(auth_data):
    token = issue_token(auth_data["user_id"], auth_data["tenant_id"])
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        me = client.get("/api/v1/auth/me", headers=headers)
        foreign_case = client.get(
            f"/api/v1/conflicts/{auth_data['conflict_id']}", headers=headers
        )
        unauthed = client.post(
            "/api/v1/ingestions",
            json={"content": "hello", "source_type": "user_statement"},
        )

    assert me.status_code == 200
    assert me.json()["tenant_id"] == str(auth_data["tenant_id"])
    assert foreign_case.status_code == 404
    assert unauthed.status_code == 401


def test_memory_query_requires_auth_and_rejects_client_tenant_override(auth_data):
    token = issue_token(auth_data["user_id"], auth_data["tenant_id"])
    headers = {"Authorization": f"Bearer {token}"}
    query = {"query": "What does this tenant remember?"}
    with TestClient(app) as client:
        unauthed = client.post("/api/v1/memory/query", json=query)
        authenticated = client.post("/api/v1/memory/query", json=query, headers=headers)
        override = client.post(
            "/api/v1/memory/query",
            json={**query, "tenant_id": str(auth_data["other_tenant_id"])},
            headers=headers,
        )

    assert unauthed.status_code == 401
    assert authenticated.status_code == 200
    assert authenticated.json()["claims"] == []
    assert authenticated.json()["returned_claim_count"] == 0
    assert override.status_code == 422


def test_development_auth_bypass_is_unavailable_in_production(auth_data, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/memory/query", json={"query": "What is stored?"}
        )
    assert response.status_code == 401


def test_member_cannot_resolve_conflicts_or_escalate_roles(auth_data):
    member_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(
            User(
                id=member_id,
                email=f"member-{member_id.hex}@example.test",
                normalized_email=f"member-{member_id.hex}@example.test",
                password_hash=hash_password("a different long password"),
                is_active=True,
            )
        )
        db.flush()
        db.add(
            TenantMembership(
                tenant_id=auth_data["tenant_id"],
                user_id=member_id,
                role="member",
                is_active=True,
            )
        )
    token = issue_token(member_id, auth_data["tenant_id"])
    with TestClient(app) as client:
        decision = client.post(
            f"/api/v1/conflicts/{auth_data['conflict_id']}/resolve",
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "member-key"},
            json={"decision_type": "accept", "selected_claim_id": str(uuid.uuid4()), "rationale": "No permission"},
        )
        membership = client.post(
            "/api/v1/tenants/members",
            headers={"Authorization": f"Bearer {token}"},
            json={"email": "attacker@example.test", "password": "a long password for attacker", "role": "owner"},
        )
        member_list = client.get(
            "/api/v1/tenants/members",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert decision.status_code == 403
    assert membership.status_code == 403
    assert member_list.status_code == 403


def test_owner_can_list_members_with_tenant_scoped_pagination(auth_data):
    with SessionLocal.begin() as db:
        owner = db.scalar(
            select(TenantMembership).where(
                TenantMembership.tenant_id == auth_data["tenant_id"],
                TenantMembership.user_id == auth_data["user_id"],
            )
        )
        owner.role = "owner"
        for index in range(2):
            user_id = uuid.uuid4()
            email = f"listed-{index}-{user_id.hex}@example.test"
            db.add(
                User(
                    id=user_id,
                    email=email,
                    normalized_email=email,
                    password_hash=hash_password("another secure password"),
                    is_active=True,
                )
            )
            db.flush()
            db.add(
                TenantMembership(
                    tenant_id=auth_data["tenant_id"],
                    user_id=user_id,
                    role="member",
                    is_active=True,
                )
            )
    token = issue_token(auth_data["user_id"], auth_data["tenant_id"])
    with TestClient(app) as client:
        first = client.get(
            "/api/v1/tenants/members?limit=1&offset=0",
            headers={"Authorization": f"Bearer {token}"},
        )
        second = client.get(
            "/api/v1/tenants/members?limit=1&offset=1",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert first.status_code == second.status_code == 200
    assert first.json()["total"] == 3
    assert first.json()["limit"] == second.json()["limit"] == 1
    assert first.json()["items"][0]["user_id"] != second.json()["items"][0]["user_id"]
    assert all(
        item["tenant_id"] == str(auth_data["tenant_id"])
        for response in (first, second)
        for item in response.json()["items"]
    )


def test_user_without_active_membership_is_forbidden(auth_data):
    token = issue_token(auth_data["user_id"], auth_data["other_tenant_id"])
    with TestClient(app) as client:
        response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_last_active_owner_cannot_be_demoted(auth_data):
    token = issue_token(auth_data["user_id"], auth_data["tenant_id"])
    with SessionLocal.begin() as db:
        membership = db.scalar(
            select(TenantMembership).where(
                TenantMembership.tenant_id == auth_data["tenant_id"],
                TenantMembership.user_id == auth_data["user_id"],
            )
        )
        membership.role = "owner"
    with TestClient(app) as client:
        response = client.patch(
            f"/api/v1/tenants/members/{auth_data['user_id']}",
            headers={"Authorization": f"Bearer {token}"},
            json={"role": "reviewer", "is_active": True},
        )
    assert response.status_code == 409
    assert response.json()["detail"] == "The last active owner cannot be removed"
