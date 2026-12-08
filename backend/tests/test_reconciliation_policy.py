import uuid
from datetime import UTC, datetime

import pytest
from app.services.reconciliation_policy import (
    ClaimSnapshot,
    ObjectRelation,
    ReconciliationOutcome,
    TemporalRelation,
    compare_intervals,
    normalize_string_value,
    reconcile_pair,
)


def snapshot(**overrides):
    values = {
        "id": uuid.uuid4(),
        "tenant_id": uuid.UUID(int=1),
        "subject_entity_id": uuid.UUID(int=2),
        "predicate": "favorite_color",
        "object_entity_id": None,
        "object_value": "Blue",
        "object_data": None,
        "status": "pending",
        "valid_from": datetime(2026, 1, 1, tzinfo=UTC),
        "valid_to": datetime(2026, 2, 1, tzinfo=UTC),
        "scope": {},
    }
    values.update(overrides)
    return ClaimSnapshot(**values)


@pytest.mark.parametrize(
    "left_value,right_value",
    [
        ("Blue", "Blue"),
        ("Blue", "BLUE"),
        ("Light  Blue", " light blue "),
    ],
)
def test_equivalent_normalized_strings_are_duplicates(left_value, right_value):
    decision = reconcile_pair(
        snapshot(object_value=left_value), snapshot(object_value=right_value)
    )
    assert decision.outcome is ReconciliationOutcome.DUPLICATE
    assert decision.object_relation is ObjectRelation.EQUIVALENT


def test_entity_references_compare_by_id():
    entity_id = uuid.uuid4()
    decision = reconcile_pair(
        snapshot(object_value=None, object_entity_id=entity_id),
        snapshot(object_value=None, object_entity_id=entity_id),
    )
    assert decision.outcome is ReconciliationOutcome.DUPLICATE


@pytest.mark.parametrize(
    "left_value,right_value",
    [(42, 42), (3.25, 3.25), (True, True), (False, False)],
)
def test_same_typed_scalar_values_are_duplicates(left_value, right_value):
    decision = reconcile_pair(
        snapshot(object_value=None, object_data=left_value),
        snapshot(object_value=None, object_data=right_value),
    )
    assert decision.outcome is ReconciliationOutcome.DUPLICATE


@pytest.mark.parametrize("left_value,right_value", [(True, 1), (False, 0), (1, 1.0)])
def test_different_scalar_types_are_incomparable(left_value, right_value):
    decision = reconcile_pair(
        snapshot(object_value=None, object_data=left_value),
        snapshot(object_value=None, object_data=right_value),
    )
    assert decision.outcome is ReconciliationOutcome.INCOMPARABLE


def test_fully_known_overlapping_periods_are_conflicts():
    decision = reconcile_pair(
        snapshot(object_value="Blue"),
        snapshot(
            object_value="Green",
            valid_from=datetime(2026, 1, 15, tzinfo=UTC),
            valid_to=datetime(2026, 2, 15, tzinfo=UTC),
        ),
    )
    assert decision.outcome is ReconciliationOutcome.CONFLICT
    assert decision.temporal_relation is TemporalRelation.OVERLAPPING


@pytest.mark.parametrize(
    "left_to,right_from",
    [
        (datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)),
        (datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 3, 1, tzinfo=UTC)),
    ],
)
def test_adjacent_and_separated_periods_are_sequential_changes(left_to, right_from):
    decision = reconcile_pair(
        snapshot(object_value="Blue", valid_to=left_to),
        snapshot(
            object_value="Green",
            valid_from=right_from,
            valid_to=datetime(2026, 4, 1, tzinfo=UTC),
        ),
    )
    assert decision.outcome is ReconciliationOutcome.SEQUENTIAL_CHANGE
    assert decision.temporal_relation is TemporalRelation.NON_OVERLAPPING


@pytest.mark.parametrize(
    "left_from,left_to,right_from,right_to",
    [
        (
            None,
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 2, 1, tzinfo=UTC),
        ),
        (
            datetime(2026, 1, 1, tzinfo=UTC),
            None,
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 2, 1, tzinfo=UTC),
        ),
        (None, None, None, None),
    ],
)
def test_missing_boundaries_are_unresolved(left_from, left_to, right_from, right_to):
    decision = reconcile_pair(
        snapshot(object_value="Blue", valid_from=left_from, valid_to=left_to),
        snapshot(object_value="Green", valid_from=right_from, valid_to=right_to),
    )
    assert decision.outcome is ReconciliationOutcome.UNRESOLVED
    assert decision.temporal_relation is TemporalRelation.UNKNOWN


def test_entity_reference_and_scalar_value_are_incomparable():
    decision = reconcile_pair(
        snapshot(object_value=None, object_entity_id=uuid.uuid4()),
        snapshot(object_value="Blue"),
    )
    assert decision.outcome is ReconciliationOutcome.INCOMPARABLE


@pytest.mark.parametrize(
    "overrides",
    [
        {"subject_entity_id": uuid.UUID(int=3)},
        {"predicate": "preferred_language"},
        {"tenant_id": uuid.UUID(int=9)},
    ],
)
def test_different_tenant_subject_or_predicate_are_not_compared(overrides):
    decision = reconcile_pair(snapshot(), snapshot(**overrides))
    assert decision.outcome is ReconciliationOutcome.NOT_COMPARABLE


def test_rejected_claim_is_skipped_without_reactivation():
    decision = reconcile_pair(snapshot(status="rejected"), snapshot(object_value="Red"))
    assert decision.outcome is ReconciliationOutcome.SKIPPED


def test_previously_disputed_claim_remains_conflicting_when_values_overlap():
    decision = reconcile_pair(snapshot(status="disputed"), snapshot(object_value="Red"))
    assert decision.outcome is ReconciliationOutcome.CONFLICT


@pytest.mark.parametrize(
    "left_from,left_to,right_from,right_to,expected",
    [
        (
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 3, 1, tzinfo=UTC),
            TemporalRelation.NON_OVERLAPPING,
        ),
        (
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 3, 1, tzinfo=UTC),
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 4, 1, tzinfo=UTC),
            TemporalRelation.OVERLAPPING,
        ),
    ],
)
def test_interval_boundaries_are_half_open(
    left_from, left_to, right_from, right_to, expected
):
    assert compare_intervals(left_from, left_to, right_from, right_to) is expected


def test_naive_or_reversed_intervals_are_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        reconcile_pair(
            snapshot(valid_from=datetime(2026, 1, 1)),
            snapshot(),
        )
    with pytest.raises(ValueError, match="valid_to"):
        reconcile_pair(
            snapshot(
                valid_from=datetime(2026, 2, 1, tzinfo=UTC),
                valid_to=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            snapshot(),
        )
    equal_boundary = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="valid_to must be later"):
        reconcile_pair(
            snapshot(valid_from=equal_boundary, valid_to=equal_boundary),
            snapshot(),
        )


def test_string_normalization_uses_nfkc_whitespace_and_casefold():
    assert normalize_string_value("  Ｂlue   Sky ") == "blue sky"


@pytest.mark.parametrize(
    "left_scope,right_scope,expected",
    [
        ({"environment": "Production"}, {"environment": "staging"}, ReconciliationOutcome.COEXIST),
        ({"environment": "production"}, {"environment": "production", "region": "west"}, ReconciliationOutcome.SCOPE_AMBIGUOUS),
        (None, {"environment": "production"}, ReconciliationOutcome.SCOPE_AMBIGUOUS),
        ({}, {"environment": "production"}, ReconciliationOutcome.CONFLICT),
    ],
)
def test_scope_compatibility_changes_reconciliation_outcome(
    left_scope, right_scope, expected
):
    decision = reconcile_pair(
        snapshot(scope=left_scope, object_value="3.12"),
        snapshot(scope=right_scope, object_value="3.11"),
    )
    assert decision.outcome is expected


def test_equal_values_with_compatible_but_unequal_scope_remain_separate():
    decision = reconcile_pair(
        snapshot(scope={"environment": "production"}),
        snapshot(scope={"project": "billing"}),
    )
    assert decision.outcome is ReconciliationOutcome.COEXIST
