from datetime import UTC, datetime

import pytest
from app.schemas.extraction import ExtractedClaim
from pydantic import ValidationError


def claim_input(**overrides):
    values = {
        "subject_name": "Alice",
        "subject_type": "person",
        "predicate": "works at",
        "object_value": "Acme",
        "supporting_quote": "Alice works at Acme",
    }
    values.update(overrides)
    return values


@pytest.mark.parametrize(
    ("value", "expected_type"),
    [
        ("Acme", str),
        (42, int),
        (3.125, float),
        (True, bool),
        (False, bool),
    ],
)
def test_supported_scalar_object_values(value, expected_type):
    claim = ExtractedClaim.model_validate(claim_input(object_value=value))
    assert type(claim.object_value) is expected_type


@pytest.mark.parametrize("value", [{"nested": "value"}, ["list", "value"]])
def test_nested_object_values_are_rejected(value):
    with pytest.raises(ValidationError):
        ExtractedClaim.model_validate(claim_input(object_value=value))


@pytest.mark.parametrize("value", ["", "   ", "x" * 2_001])
def test_blank_or_oversized_string_object_values_are_rejected(value):
    with pytest.raises(ValidationError):
        ExtractedClaim.model_validate(claim_input(object_value=value))


def test_names_predicate_and_entity_name_are_trimmed():
    claim = ExtractedClaim.model_validate(
        claim_input(
            subject_name=" Alice ",
            predicate=" works at ",
            object_value=None,
            object_entity_name=" Acme Corp ",
            object_entity_type="organization",
            supporting_quote=" Alice works at Acme Corp ",
        )
    )
    assert claim.subject_name == "Alice"
    assert claim.predicate == "works at"
    assert claim.object_entity_name == "Acme Corp"


def test_temporal_fields_must_be_aware_and_valid_interval_ordered():
    with pytest.raises(ValidationError, match="UTC offset"):
        ExtractedClaim.model_validate(
            claim_input(valid_from=datetime(2026, 12, 4, 12, 0))
        )

    with pytest.raises(ValidationError, match="valid_to"):
        ExtractedClaim.model_validate(
            claim_input(
                valid_from=datetime(2026, 12, 5, tzinfo=UTC),
                valid_to=datetime(2026, 12, 4, tzinfo=UTC),
            )
        )

    boundary = datetime(2026, 12, 4, tzinfo=UTC)
    with pytest.raises(ValidationError, match="valid_to must be later"):
        ExtractedClaim.model_validate(
            claim_input(valid_from=boundary, valid_to=boundary)
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"object_value": None},
        {
            "object_value": "Acme",
            "object_entity_name": "Acme",
            "object_entity_type": "organization",
        },
    ],
)
def test_object_and_entity_object_must_be_exclusive(overrides):
    with pytest.raises(ValidationError, match="provide exactly one"):
        ExtractedClaim.model_validate(claim_input(**overrides))


def test_entity_object_requires_entity_type():
    with pytest.raises(ValidationError, match="object_entity_type is required"):
        ExtractedClaim.model_validate(
            claim_input(object_value=None, object_entity_name="Acme")
        )


def test_scope_is_optional_unknown_or_explicit_and_normalized():
    assert ExtractedClaim.model_validate(claim_input()).scope is None
    assert ExtractedClaim.model_validate(claim_input(scope={})).scope == {}
    claim = ExtractedClaim.model_validate(
        claim_input(scope={" Environment ": " Production "})
    )
    assert claim.scope == {"environment": "production"}
