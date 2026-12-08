import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_tenant
from app.api.routes.extractions import get_claim_extractor
from app.db.session import SessionLocal, engine
from app.integrations.llm.extractor import ExtractionProviderError
from app.integrations.llm.gemini import PROMPT_VERSION, SYSTEM_INSTRUCTIONS
from app.main import app
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.tenant import Tenant
from app.schemas.extraction import ExtractedClaim, ExtractionResult
from app.services.extraction_service import (
    InvalidExtractionOutput,
    UnverifiableEvidence,
    _verify_evidence,
    extract_episode,
    normalize_duplicate_object_representations,
    normalize_entity_name,
)


class FakeExtractor:
    model = "fake-model"
    provider_name = "fake"

    def __init__(self, result=None, error=None, before_return=None):
        self.result = result
        self.error = error
        self.before_return = before_return
        self.calls = 0

    def extract(self, source_text: str) -> str:
        self.calls += 1
        if self.error:
            raise self.error
        if self.before_return:
            self.before_return()
        return self.result


@pytest.fixture
def episodes():
    created = []

    def create(content="Alice works at Acme and lives in Paris."):
        tenant_id = uuid.uuid4()
        episode_id = uuid.uuid4()
        slug = f"extract-test-{tenant_id.hex}"
        with SessionLocal.begin() as db:
            db.add(Tenant(id=tenant_id, name="Extraction Test", slug=slug))
            db.flush()
            db.add(
                Episode(
                    id=episode_id,
                    tenant_id=tenant_id,
                    source="test",
                    content=content,
                    occurred_at=None,
                    metadata_json={},
                )
            )
        created.append((tenant_id, episode_id))
        return Tenant(id=tenant_id, name="Extraction Test", slug=slug), episode_id

    yield create
    # Immutable rows are removed only by dropping the disposable test DB.


@contextmanager
def api_client(tenant, extractor):
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    app.dependency_overrides[get_claim_extractor] = lambda: extractor
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@contextmanager
def versioned_runtime_session():
    """Run one service session with the deployed role's table privileges."""
    with engine.connect() as connection:
        connection.exec_driver_sql("SET ROLE memorymesh_versioned_runtime")
        connection.commit()
        try:
            with Session(bind=connection, expire_on_commit=False) as db:
                yield db
        finally:
            connection.rollback()
            connection.exec_driver_sql("RESET ROLE")
            connection.commit()


def claims_payload():
    return {
        "claims": [
            {
                "subject_name": "Alice",
                "subject_type": "person",
                "predicate": "works at",
                "object_value": "Acme",
                "supporting_quote": "Alice works at Acme",
            },
            {
                "subject_name": "Alice",
                "subject_type": "person",
                "predicate": "lives in",
                "object_entity_name": "Paris",
                "object_entity_type": "place",
                "supporting_quote": "Alice works at Acme and lives in Paris.",
            },
        ]
    }


def test_entity_normalization_collapses_case_whitespace_and_compatibility_forms():
    assert normalize_entity_name("  Ａlice   Smith ") == "alice smith"


def test_extracts_multiple_claims_with_evidence_and_preserves_episode(episodes):
    tenant, episode_id = episodes()
    extractor = FakeExtractor(json.dumps(claims_payload()))

    with api_client(tenant, extractor) as client:
        response = client.post(f"/api/v1/ingestions/{episode_id}/extract")

    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "completed"
    assert result["claim_count"] == 2
    assert len(result["claim_ids"]) == 2
    assert extractor.calls == 1

    with SessionLocal() as db:
        episode = db.get(Episode, episode_id)
        claims = db.scalars(select(Claim).where(Claim.tenant_id == tenant.id)).all()
        evidence = db.scalars(
            select(Evidence).where(Evidence.tenant_id == tenant.id)
        ).all()
        entities = db.scalars(select(Entity).where(Entity.tenant_id == tenant.id)).all()
        marker = db.scalar(
            select(AuditEvent).where(
                AuditEvent.tenant_id == tenant.id,
                AuditEvent.resource_id == episode_id,
                AuditEvent.action == "episode_extraction_completed",
            )
        )

    assert episode.content == "Alice works at Acme and lives in Paris."
    assert len(claims) == 2
    assert len(evidence) == 2
    assert {item.quote for item in evidence} == {
        "Alice works at Acme",
        "Alice works at Acme and lives in Paris.",
    }
    assert {item.extraction_metadata["provider"] for item in evidence} == {"fake"}
    assert len(entities) == 2
    assert marker.event_metadata["claim_count"] == 2
    assert marker.event_metadata["provider"] == "fake"


@pytest.mark.parametrize("result", ['{"claims": []}', '{"claims":[]}'])
def test_successful_empty_extraction_is_durably_idempotent(episodes, result):
    tenant, episode_id = episodes()
    extractor = FakeExtractor(result)

    with api_client(tenant, extractor) as client:
        first = client.post(f"/api/v1/ingestions/{episode_id}/extract")
        second = client.post(f"/api/v1/ingestions/{episode_id}/extract")

    assert first.status_code == 200
    assert first.json()["claim_count"] == 0
    assert second.json()["status"] == "already_completed"
    assert second.json()["claim_ids"] == []
    assert extractor.calls == 1
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.resource_id == episode_id,
                    AuditEvent.action == "episode_extraction_completed",
                )
            )
            == 1
        )


def test_repeated_extraction_does_not_duplicate_claims_or_evidence(episodes):
    tenant, episode_id = episodes()
    extractor = FakeExtractor(json.dumps(claims_payload()))

    with api_client(tenant, extractor) as client:
        first = client.post(f"/api/v1/ingestions/{episode_id}/extract")
        second = client.post(f"/api/v1/ingestions/{episode_id}/extract")

    assert first.json()["claim_count"] == 2
    assert second.json()["status"] == "already_completed"
    assert second.json()["claim_ids"] == first.json()["claim_ids"]
    assert extractor.calls == 1
    with SessionLocal() as db:
        assert (
            db.scalar(select(func.count(Claim.id)).where(Claim.tenant_id == tenant.id))
            == 2
        )
        assert (
            db.scalar(
                select(func.count(Evidence.id)).where(Evidence.tenant_id == tenant.id)
            )
            == 2
        )


def test_provider_failure_is_retryable(episodes):
    tenant, episode_id = episodes()
    failed = FakeExtractor(error=ExtractionProviderError("provider unavailable"))
    with api_client(tenant, failed) as client:
        response = client.post(f"/api/v1/ingestions/{episode_id}/extract")
    assert response.status_code == 502

    recovered = FakeExtractor(json.dumps({"claims": []}))
    with api_client(tenant, recovered) as client:
        retry = client.post(f"/api/v1/ingestions/{episode_id}/extract")
    assert retry.status_code == 200
    assert retry.json()["status"] == "completed"
    assert recovered.calls == 1


@pytest.mark.parametrize(
    "raw_result,expected_status",
    [
        ('{"claims":[{"subject_name":"Alice"}]}', 502),
        (
            (
                '{"claims":[{"subject_name":"Alice","subject_type":"person",'
                '"predicate":"works at","object_value":"Acme",'
                '"supporting_quote":"Alice said she works for Acme"}]}'
            ),
            422,
        ),
        (
            (
                '{"claims":[{"subject_name":"Alice","subject_type":"person",'
                '"predicate":"works at","object_value":"Contoso",'
                '"supporting_quote":"Alice works at Acme"}]}'
            ),
            422,
        ),
        (
            (
                '{"claims":[{"subject_name":"Alice","subject_type":"person",'
                '"predicate":"is married to","object_value":"Acme",'
                '"supporting_quote":"Alice works at Acme"}]}'
            ),
            422,
        ),
    ],
)
def test_invalid_or_unsupported_extraction_is_not_persisted(
    episodes, raw_result, expected_status
):
    tenant, episode_id = episodes()
    extractor = FakeExtractor(raw_result)
    with api_client(tenant, extractor) as client:
        response = client.post(f"/api/v1/ingestions/{episode_id}/extract")

    assert response.status_code == expected_status
    with SessionLocal() as db:
        assert (
            db.scalar(select(func.count(Claim.id)).where(Claim.tenant_id == tenant.id))
            == 0
        )
        assert (
            db.scalar(
                select(func.count(Evidence.id)).where(Evidence.tenant_id == tenant.id)
            )
            == 0
        )
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.action == "episode_extraction_completed",
                )
            )
            == 0
        )


def test_other_tenant_episode_is_not_extractable(episodes):
    tenant_a, _episode_a = episodes()
    _tenant_b, episode_b = episodes()
    extractor = FakeExtractor(json.dumps({"claims": []}))

    with api_client(tenant_a, extractor) as client:
        response = client.post(f"/api/v1/ingestions/{episode_b}/extract")

    assert response.status_code == 404
    assert extractor.calls == 0


def test_episode_content_change_returns_conflict_and_rolls_back(episodes):
    tenant, episode_id = episodes()

    def mutate_episode():
        with SessionLocal.begin() as db:
            db.execute(
                update(Episode)
                .where(Episode.id == episode_id, Episode.tenant_id == tenant.id)
                .values(content="Modified while extraction was in progress")
            )

    extractor = FakeExtractor(
        json.dumps(claims_payload()), before_return=mutate_episode
    )
    with api_client(tenant, extractor) as client:
        response = client.post(f"/api/v1/ingestions/{episode_id}/extract")

    assert response.status_code == 409
    assert response.json()["detail"] == "Episode content changed during extraction"
    with SessionLocal() as db:
        assert (
            db.scalar(select(func.count(Claim.id)).where(Claim.tenant_id == tenant.id))
            == 0
        )
        assert (
            db.scalar(
                select(func.count(Evidence.id)).where(Evidence.tenant_id == tenant.id)
            )
            == 0
        )
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.action == "episode_extraction_completed",
                )
            )
            == 0
        )


def test_concurrent_extraction_persists_only_one_result(episodes):
    tenant, episode_id = episodes()
    barrier = Barrier(2)

    class BarrierExtractor(FakeExtractor):
        def extract(self, source_text: str) -> str:
            self.calls += 1
            barrier.wait(timeout=10)
            return self.result

    extractor = BarrierExtractor(json.dumps(claims_payload()))

    def run_extraction():
        with versioned_runtime_session() as db:
            assert db.scalar(text("SELECT current_user")) == (
                "memorymesh_versioned_runtime"
            )
            assert (
                db.scalar(
                    text(
                        "SELECT has_table_privilege(current_user, "
                        "'public.episodes', 'UPDATE')"
                    )
                )
                is False
            )
            return extract_episode(db, tenant, episode_id, extractor, extractor.model)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: run_extraction(), range(2)))

    assert {outcome.already_completed for outcome in outcomes} == {False, True}
    with SessionLocal() as db:
        assert (
            db.scalar(select(func.count(Claim.id)).where(Claim.tenant_id == tenant.id))
            == 2
        )
        assert (
            db.scalar(
                select(func.count(Evidence.id)).where(Evidence.tenant_id == tenant.id)
            )
            == 2
        )
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.resource_id == episode_id,
                    AuditEvent.action == "episode_extraction_completed",
                )
            )
            == 1
        )


def test_extraction_works_with_versioned_role_without_episode_update(episodes):
    tenant, episode_id = episodes()
    extractor = FakeExtractor(json.dumps(claims_payload()))

    with versioned_runtime_session() as db:
        assert db.scalar(text("SELECT current_user")) == (
            "memorymesh_versioned_runtime"
        )
        assert (
            db.scalar(
                text(
                    "SELECT has_table_privilege(current_user, "
                    "'public.episodes', 'UPDATE')"
                )
            )
            is False
        )
        outcome = extract_episode(db, tenant, episode_id, extractor, extractor.model)

    assert outcome.already_completed is False
    with SessionLocal() as db:
        assert (
            db.scalar(select(func.count(Claim.id)).where(Claim.tenant_id == tenant.id))
            == 2
        )
        assert (
            db.scalar(
                select(func.count(Evidence.id)).where(Evidence.tenant_id == tenant.id)
            )
            == 2
        )
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.resource_id == episode_id,
                    AuditEvent.action == "episode_extraction_completed",
                )
            )
            == 1
        )


def test_extraction_reconciles_multiple_claims_in_one_batch(episodes):
    source = (
        "Across all environments, Alice lives in Paris until 2020. "
        "Across all environments, Alice lives in Rome since 2021."
    )
    tenant, episode_id = episodes(content=source)
    claims = {
        "claims": [
            {
                "subject_name": "Alice",
                "subject_type": "person",
                "predicate": "lives in",
                "object_entity_name": "Paris",
                "object_entity_type": "place",
                "valid_from": "2019-01-01T00:00:00Z",
                "valid_to": "2020-12-31T00:00:00Z",
                "scope": {},
                "supporting_quote": "Across all environments, Alice lives in Paris until 2020.",
            },
            {
                "subject_name": "Alice",
                "subject_type": "person",
                "predicate": "lives in",
                "object_entity_name": "Rome",
                "object_entity_type": "place",
                "valid_from": "2021-01-01T00:00:00Z",
                "valid_to": "2023-01-01T00:00:00Z",
                "scope": {},
                "supporting_quote": "Across all environments, Alice lives in Rome since 2021.",
            },
        ]
    }
    extractor = FakeExtractor(json.dumps(claims))

    with api_client(tenant, extractor) as client:
        response = client.post(f"/api/v1/ingestions/{episode_id}/extract")

    assert response.status_code == 200
    with SessionLocal() as db:
        statuses = set(
            db.scalars(select(Claim.status).where(Claim.tenant_id == tenant.id)).all()
        )
        event = db.scalar(
            select(AuditEvent).where(
                AuditEvent.tenant_id == tenant.id,
                AuditEvent.action == "claim_pair_reconciled",
            )
        )
        case_count = db.scalar(
            select(func.count(ConflictCase.id)).where(
                ConflictCase.tenant_id == tenant.id
            )
        )
    assert response.json()["claim_count"] == 2
    assert statuses == {"pending"}
    assert event.event_metadata["outcome"] == "sequential_change"
    assert event.event_metadata["temporal_comparison"] == "non_overlapping"
    assert case_count == 0


def test_duplicate_object_representation_normalizes_to_entity():
    quote = "Alex lives in Bengaluru."
    payload = {
        "claims": [
            {
                "subject_name": "Alex",
                "subject_type": "person",
                "predicate": "lives in",
                "object_value": "Bengaluru",
                "object_entity_name": "Bengaluru",
                "object_entity_type": "place",
                "supporting_quote": quote,
            }
        ]
    }

    normalized = normalize_duplicate_object_representations(json.dumps(payload))
    result = ExtractionResult.model_validate_json(normalized)

    claim = result.claims[0]
    assert claim.object_value is None
    assert claim.object_entity_name == "Bengaluru"
    assert claim.object_entity_type == "place"
    _verify_evidence(claim, quote)


def test_predicate_grounding_accepts_normalized_spacing_but_not_reordering():
    quote = "Alex Morgan worked at Northstar Labs."
    claim = ExtractedClaim(
        subject_name="Alex Morgan",
        subject_type="person",
        predicate="worked_at",
        object_entity_name="Northstar Labs",
        object_entity_type="organization",
        supporting_quote=quote,
    )
    _verify_evidence(claim, quote)

    invalid = claim.model_copy(update={"predicate": "worked Northstar at"})
    with pytest.raises(UnverifiableEvidence, match="predicate_not_in_quote"):
        _verify_evidence(invalid, quote)


def test_invalid_provider_schema_has_a_safe_failure_reason(episodes):
    tenant, episode_id = episodes()
    with SessionLocal() as db, pytest.raises(InvalidExtractionOutput) as error:
        extract_episode(
            db,
            tenant,
            episode_id,
            FakeExtractor(result='{"claims":[{}]}'),
            "fake-model",
        )
    assert error.value.reason == "invalid_extraction_schema"


@pytest.mark.parametrize(
    ("raw_result", "expected_reason", "expected_path", "expected_category"),
    [
        (
            '{"claims":[{}]}',
            "invalid_extraction_schema",
            "claims.0.subject_name",
            "missing_field",
        ),
        (
            '{"claims":[{"subject_name":123,"subject_type":"person","predicate":"works at","object_value":"secret-value","supporting_quote":"sensitive submitted value works at secret-value"}]}',
            "invalid_extraction_schema",
            "claims.0.subject_name",
            "invalid_type",
        ),
        (
            '{"claims":[{"subject_name":"Alex","subject_type":"not-a-real-type","predicate":"uses","object_value":"Python","supporting_quote":"Alex uses Python"}]}',
            "invalid_extraction_schema",
            "claims.0.subject_type",
            "invalid_enum",
        ),
        ("not valid json", "invalid_extraction_json", "$", "malformed_json"),
    ],
)
def test_schema_diagnostics_are_safe_and_classified(
    episodes, raw_result, expected_reason, expected_path, expected_category
):
    tenant, episode_id = episodes(content="private source text and API_KEY=never-log")
    with SessionLocal() as db, pytest.raises(InvalidExtractionOutput) as error:
        extract_episode(db, tenant, episode_id, FakeExtractor(raw_result), "fake-model")

    diagnostic = error.value.diagnostics[0]
    assert error.value.reason == expected_reason
    assert diagnostic["path"] == expected_path
    assert diagnostic["category"] == expected_category
    serialized = repr(error.value.diagnostics)
    assert "sensitive submitted value" not in serialized
    assert "secret-value" not in serialized
    assert "private source text" not in serialized
    assert "never-log" not in serialized
    with SessionLocal() as db:
        assert (
            db.scalar(select(func.count(Claim.id)).where(Claim.tenant_id == tenant.id))
            == 0
        )
        assert (
            db.scalar(
                select(func.count(Evidence.id)).where(Evidence.tenant_id == tenant.id)
            )
            == 0
        )
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.resource_id == episode_id,
                    AuditEvent.action == "episode_extraction_completed",
                )
            )
            == 0
        )


def test_pronoun_grounding_instructions_require_explicit_contiguous_context():
    assert PROMPT_VERSION == "claim-extraction-v6"
    assert "explicit, unambiguous antecedent" in SYSTEM_INSTRUCTIONS
    assert "exact contiguous quote spanning the antecedent" in SYSTEM_INSTRUCTIONS
    assert "omit the claim instead of guessing" in SYSTEM_INSTRUCTIONS


def test_explicit_subject_and_pronoun_with_contiguous_antecedent_are_grounded():
    direct_quote = "Daniel Foster uses Python."
    direct_claim = ExtractedClaim(
        subject_name="Daniel Foster",
        subject_type="person",
        predicate="uses",
        object_value="Python",
        supporting_quote=direct_quote,
    )
    _verify_evidence(direct_claim, direct_quote)

    source = "Daniel Foster moved to Bengaluru. He works remotely."
    quote = source
    pronoun_claim = ExtractedClaim(
        subject_name="Daniel Foster",
        subject_type="person",
        predicate="works",
        object_value="remotely",
        supporting_quote=quote,
    )
    _verify_evidence(pronoun_claim, source)


def test_subject_absent_from_pronoun_evidence_is_still_rejected():
    claim = ExtractedClaim(
        subject_name="Daniel Foster",
        subject_type="person",
        predicate="works",
        object_value="remotely",
        supporting_quote="He works remotely.",
    )
    with pytest.raises(UnverifiableEvidence, match="subject_not_in_quote"):
        _verify_evidence(claim, "Daniel Foster is an engineer. He works remotely.")


def test_ambiguous_pronoun_can_be_omitted_as_empty_extraction(episodes):
    tenant, episode_id = episodes(
        content="Daniel and Sam discussed the project. He works remotely."
    )
    with SessionLocal() as db:
        outcome = extract_episode(
            db, tenant, episode_id, FakeExtractor('{"claims":[]}'), "fake-model"
        )
    assert outcome.claim_ids == []


def test_conflicting_object_representations_are_not_normalized():
    payload = {
        "claims": [
            {
                "subject_name": "Alex",
                "subject_type": "person",
                "predicate": "lives in",
                "object_value": "Pune",
                "object_entity_name": "Bengaluru",
                "object_entity_type": "place",
                "supporting_quote": "Alex lives in Bengaluru.",
            }
        ]
    }

    normalized = normalize_duplicate_object_representations(json.dumps(payload))
    with pytest.raises(ValidationError):
        ExtractionResult.model_validate_json(normalized)


def test_missing_object_representations_remain_invalid():
    payload = {
        "claims": [
            {
                "subject_name": "Alex",
                "subject_type": "person",
                "predicate": "lives in",
                "object_value": None,
                "object_entity_name": None,
                "object_entity_type": None,
                "supporting_quote": "Alex lives in Bengaluru.",
            }
        ]
    }

    normalized = normalize_duplicate_object_representations(json.dumps(payload))
    with pytest.raises(ValidationError):
        ExtractionResult.model_validate_json(normalized)
