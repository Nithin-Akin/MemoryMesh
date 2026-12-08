import uuid
from datetime import UTC, datetime

import pytest
from app.schemas.memory import MemoryQueryRequest, MemoryQueryResponse
from pydantic import ValidationError


def test_valid_memory_query_request_applies_defaults_and_normalizes_text():
    request = MemoryQueryRequest.model_validate(
        {
            "query": "  Where does Alice work?  ",
            "entity_name": "  Alice  ",
            "entity_type": "person",
            "predicate": "  works at  ",
            "as_of_valid_time": "2025-01-01T00:00:00Z",
        }
    )

    assert request.query == "Where does Alice work?"
    assert request.entity_name == "Alice"
    assert request.entity_type == "person"
    assert request.predicate == "works at"
    assert request.as_of_valid_time == datetime(2025, 1, 1, tzinfo=UTC)
    assert request.limit == 10


@pytest.mark.parametrize(
    "field,value",
    [("query", "   "), ("entity_name", "  "), ("predicate", "\t")],
)
def test_memory_query_rejects_blank_text(field, value):
    with pytest.raises(ValidationError):
        MemoryQueryRequest.model_validate({"query": "A valid query", field: value})


def test_memory_query_rejects_naive_valid_time():
    with pytest.raises(ValidationError, match="UTC offset"):
        MemoryQueryRequest.model_validate(
            {"query": "Where did Alice work?", "as_of_valid_time": "2025-01-01T00:00:00"}
        )


@pytest.mark.parametrize("limit", [0, 51, True])
def test_memory_query_rejects_invalid_limit(limit):
    with pytest.raises(ValidationError):
        MemoryQueryRequest.model_validate({"query": "Find memories", "limit": limit})


def test_memory_query_rejects_unknown_fields():
    with pytest.raises(ValidationError, match="extra_forbidden"):
        MemoryQueryRequest.model_validate(
            {"query": "Find memories", "tenant_id": str(uuid.uuid4())}
        )


def _response_with_claim(claim_fields):
    return MemoryQueryResponse.model_validate(
        {
            "status": "ANSWER",
            "answer": None,
            "reason": "Retrieved memory details.",
            "claims": [
                {
                    "claim_id": uuid.uuid4(),
                    "subject_entity_id": uuid.uuid4(),
                    "subject_entity_name": "Alice",
                    "predicate": "works_at",
                    "status": "pending",
                    "confidence": 0.8,
                    **claim_fields,
                }
            ],
            "evidence": [],
            "conflicts": [],
        }
    )


@pytest.mark.parametrize(
    "valid_from,valid_to",
    [
        (datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)),
        (datetime(2024, 2, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)),
    ],
)
def test_memory_response_rejects_empty_or_reversed_claim_interval(
    valid_from, valid_to
):
    with pytest.raises(ValidationError, match="valid_to must be later"):
        _response_with_claim({"valid_from": valid_from, "valid_to": valid_to})


@pytest.mark.parametrize("field", ["valid_from", "valid_to"])
def test_memory_response_rejects_naive_claim_timestamps(field):
    claim_fields = {
        "valid_from": datetime(2024, 1, 1, tzinfo=UTC),
        "valid_to": datetime(2025, 1, 1, tzinfo=UTC),
    }
    claim_fields[field] = datetime(2024, 6, 1)

    with pytest.raises(ValidationError, match="UTC offset"):
        _response_with_claim(claim_fields)


def test_memory_query_response_serializes_claim_evidence_and_conflict_details():
    claim_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    evidence_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    conflict_id = uuid.uuid4()
    valid_from = datetime(2024, 1, 1, tzinfo=UTC)
    valid_to = datetime(2025, 1, 1, tzinfo=UTC)

    response = MemoryQueryResponse.model_validate(
        {
            "status": "QUALIFIED_ANSWER",
            "answer": "Alice worked at Acme during 2024.",
            "reason": "A conflicting claim overlaps this interval.",
            "claims": [
                {
                    "claim_id": claim_id,
                    "subject_entity_id": subject_id,
                    "subject_entity_name": "Alice",
                    "predicate": "works_at",
                    "object_value": None,
                    "object_data": {"employer": "Acme", "verified": True},
                    "status": "disputed",
                    "confidence": 0.9,
                    "valid_from": valid_from,
                    "valid_to": valid_to,
                }
            ],
            "evidence": [
                {
                    "evidence_id": evidence_id,
                    "claim_id": claim_id,
                    "episode_id": episode_id,
                    "evidence_type": "supporting",
                    "quote": "Alice works at Acme.",
                    "confidence": 0.9,
                }
            ],
            "conflicts": [
                {
                    "conflict_id": conflict_id,
                    "conflict_type": "value_mismatch",
                    "status": "open",
                    "severity": "medium",
                    "description": "Two employers overlap in time.",
                    "claim_ids": [claim_id],
                }
            ],
            "retrieval_completeness": {"integrity_errors_detected": True},
        }
    )

    serialized = response.model_dump(mode="json")
    assert serialized["status"] == "QUALIFIED_ANSWER"
    assert serialized["claims"][0]["claim_id"] == str(claim_id)
    assert serialized["claims"][0]["subject_entity_name"] == "Alice"
    assert serialized["claims"][0]["object_value"] is None
    assert serialized["claims"][0]["object_data"] == {
        "employer": "Acme",
        "verified": True,
    }
    assert serialized["claims"][0]["valid_from"] == "2024-01-01T00:00:00Z"
    assert serialized["evidence"][0]["episode_id"] == str(episode_id)
    assert serialized["conflicts"][0]["claim_ids"] == [str(claim_id)]
    assert serialized["retrieval_completeness"]["integrity_errors_detected"] is True
