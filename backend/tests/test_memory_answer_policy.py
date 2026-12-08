import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.schemas.memory import (
    ConflictDetails,
    EvidenceDetails,
    MemoryDecisionSummary,
    MemoryQueryRequest,
    MemoryRetrievalCompleteness,
    ReconciliationOutcomeSummary,
    RetrievedClaimDetails,
    RetrievedEntityMatch,
)
from app.services.memory_answer_policy import decide_memory_answer
from app.services.memory_retrieval_service import MemoryRetrievalResult

NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


def claim(
    value,
    *,
    status="accepted",
    valid_from=datetime(2020, 1, 1, tzinfo=UTC),
    valid_to=datetime(2030, 1, 1, tzinfo=UTC),
    claim_id=None,
):
    return RetrievedClaimDetails(
        claim_id=claim_id or uuid.uuid4(),
        subject_entity_id=SUBJECT_ID,
        subject_entity_name="Riley",
        predicate="works_at",
        object_value=value,
        object_data=None,
        object_entity_id=None,
        object_entity_name=None,
        status=status,
        confidence=0.9,
        valid_from=valid_from,
        valid_to=valid_to,
        scope={},
        scope_normalization_version="scope-v1",
        scope_state="global",
    )


SUBJECT_ID = uuid.uuid4()


def evidence(claim_item, kind="supporting"):
    return EvidenceDetails(
        evidence_id=uuid.uuid4(),
        claim_id=claim_item.claim_id,
        episode_id=uuid.uuid4(),
        evidence_type=kind,
        quote="Riley works at Acme.",
        confidence=0.9,
    )


def retrieval(
    claims,
    evidence_items=(),
    *,
    conflicts=(),
    outcomes=(),
    completeness=None,
    unsupported=(),
    as_of=NOW,
):
    return MemoryRetrievalResult(
        tenant_id=uuid.uuid4(),
        effective_valid_time=as_of,
        claims=list(claims),
        evidence=list(evidence_items),
        conflicts=list(conflicts),
        entity_matches=[],
        entity_ambiguous=False,
        unsupported_claim_ids=list(unsupported),
        reconciliation_outcomes=list(outcomes),
        completeness=completeness or MemoryRetrievalCompleteness(),
    )


def decide(result, *, as_of=None):
    request = MemoryQueryRequest(query="Where does Riley work?", as_of_valid_time=as_of)
    return decide_memory_answer(request, result, result.effective_valid_time)


def test_supported_accepted_claim_returns_auditable_answer():
    item = claim("Acme")
    source = evidence(item)
    response = decide(retrieval([item], [source]))

    assert response.status == "ANSWER"
    assert str(item.claim_id) in response.answer
    assert str(source.evidence_id) in response.answer
    assert response.claims == [item]


@pytest.mark.parametrize(
    ("query_text", "predicate", "value", "quote"),
    [
        (
            "What is Alex Morgan's favorite colour?",
            "favorite_color",
            "blue",
            "Alex Morgan's favorite colour is blue.",
        ),
        (
            "What does Alex Morgan prefer?",
            "prefers_remote_work",
            "remote work",
            "Alex Morgan prefers remote work.",
        ),
        (
            "Which technologies does the project use?",
            "uses",
            "Python",
            "The project uses Python.",
        ),
        (
            "When did the project start?",
            "project_started_in",
            "September 2025",
            "The project started in September 2025.",
        ),
        (
            "How many engineers are on the team?",
            "collaborates_with",
            "a team of four engineers",
            "Alex collaborates with a team of four engineers.",
        ),
        (
            "Which company does Alex Morgan work at?",
            "works_at_northstar_labs_as_a",
            "Northstar Labs",
            "Alex Morgan works at Northstar Labs.",
        ),
        (
            "Which company did Alex Morgan work at?",
            "worked_at",
            "Northstar Labs",
            "Alex Morgan worked at Northstar Labs.",
        ),
        (
            "Where did Alex Morgan work?",
            "worked_for",
            "Northstar Labs",
            "Alex Morgan worked for Northstar Labs.",
        ),
        (
            "What is Alex Morgan's favorite colour?",
            "prefers_remote_work",
            "periwinkle",
            "Alex Morgan prefers periwinkle as her favorite colour.",
        ),
        (
            "What is Alex Morgan's favorite food?",
            "prefers",
            "bibimbap",
            "Alex Morgan prefers bibimbap as her favorite food.",
        ),
        (
            "Which technologies does the project use?",
            "uses",
            "Zephyr",
            "The project uses Zephyr as its orchestration platform.",
        ),
    ],
)
def test_answerability_gate_preserves_supported_answer_slots(
    query_text, predicate, value, quote
):
    item = claim(value, status="accepted").model_copy(update={"predicate": predicate})
    source = evidence(item).model_copy(update={"quote": quote})
    result = retrieval([item], [source])
    request = MemoryQueryRequest(query=query_text)

    response = decide_memory_answer(request, result, result.effective_valid_time)

    assert response.status == "ANSWER"
    assert value in response.answer
    assert str(source.evidence_id) in response.answer
    assert response.claims == [item]


@pytest.mark.parametrize(
    ("query_text", "predicate", "value", "quote"),
    [
        (
            "What is Alex Morgan's favorite color?",
            "prefers",
            "remote work",
            "Alex Morgan prefers remote work.",
        ),
        (
            "What is Alex Morgan's favorite food?",
            "lives_in",
            "Paris",
            "Alex Morgan lives in Paris.",
        ),
        (
            "How old is Alex Morgan?",
            "works_at",
            "Northstar Labs",
            "Alex Morgan works at Northstar Labs.",
        ),
        (
            "What is Alex Morgan's salary?",
            "uses",
            "Python",
            "The project uses Python.",
        ),
        (
            "Does Alex Morgan work remotely?",
            "prefers",
            "remote work",
            "Alex Morgan prefers remote work.",
        ),
        (
            "What does Alex Morgan prefer?",
            "works_remotely",
            "remote work",
            "Alex Morgan works remotely.",
        ),
        (
            "Which company does Alex Morgan work at?",
            "works_on",
            "Customer Analytics",
            "Alex Morgan works on the customer analytics project.",
        ),
        (
            "Where does Alex Morgan live?",
            "travels_to",
            "Paris",
            "Alex Morgan travels to Paris.",
        ),
        (
            "Which technologies does Alex Morgan use?",
            "knows_technology",
            "Python",
            "Alex Morgan knows Python.",
        ),
        (
            "Which technologies does Alex Morgan use?",
            "uses",
            "remote work",
            "The project uses remote work.",
        ),
    ],
)
def test_unrelated_or_semantically_different_claims_cannot_answer(
    query_text, predicate, value, quote
):
    item = claim(value, status="accepted").model_copy(update={"predicate": predicate})
    source = evidence(item).model_copy(update={"quote": quote})
    result = retrieval([item], [source])
    request = MemoryQueryRequest(query=query_text)

    response = decide_memory_answer(request, result, result.effective_valid_time)

    assert response.status == "ABSTAIN"
    assert response.answer is None
    assert response.reason.startswith("no_answerable_candidates:")
    assert response.claims == [item]
    assert response.evidence == [source]


def test_answerability_filter_keeps_mixed_conflict_sides_visible():
    color_claim = claim("blue", status="disputed").model_copy(
        update={"predicate": "favorite_color"}
    )
    preference_claim = claim("remote work", status="disputed").model_copy(
        update={"predicate": "prefers"}
    )
    color_source = evidence(color_claim).model_copy(
        update={"quote": "Riley's favorite color is blue."}
    )
    preference_source = evidence(preference_claim).model_copy(
        update={"quote": "Riley prefers remote work."}
    )
    conflict = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="factual_conflict",
        status="open",
        severity="high",
        description="Retrieved records require review.",
        claim_ids=[color_claim.claim_id, preference_claim.claim_id],
    )
    result = retrieval(
        [color_claim, preference_claim],
        [color_source, preference_source],
        conflicts=[conflict],
    )
    request = MemoryQueryRequest(query="What is Riley's favorite color?")

    response = decide_memory_answer(request, result, result.effective_valid_time)

    assert response.status == "QUALIFIED_ANSWER"
    assert "blue" in response.answer
    assert "remote work" in response.answer
    assert response.reason.startswith("answerability_conflict_context:")
    assert {item.claim_id for item in response.claims} == {
        color_claim.claim_id,
        preference_claim.claim_id,
    }
    assert {item.claim_id for item in response.evidence} == {
        color_claim.claim_id,
        preference_claim.claim_id,
    }
    assert response.conflicts == [conflict]


def test_multiple_matching_supported_claims_are_reported_together():
    first = claim("Acme")
    second = claim("ACME")
    sources = [evidence(first), evidence(second)]

    response = decide(retrieval([first, second], sources))

    assert response.status == "ANSWER"
    assert str(first.claim_id) in response.answer
    assert str(second.claim_id) in response.answer
    assert all(str(item.evidence_id) in response.answer for item in sources)


def test_evidence_backed_multivalue_records_are_not_described_as_disagreement():
    quote = "The project uses Python, PostgreSQL and Apache Airflow."
    episode_id = uuid.uuid4()
    claims = [
        claim(value, status="pending", valid_from=None, valid_to=None).model_copy(
            update={
                "predicate": "uses",
                "scope": None,
                "scope_state": "unknown",
                "scope_normalization_version": None,
            }
        )
        for value in ("Python", "PostgreSQL", "Apache Airflow")
    ]
    evidence_items = [
        EvidenceDetails(
            evidence_id=uuid.uuid4(),
            claim_id=item.claim_id,
            episode_id=episode_id,
            evidence_type="supporting",
            quote=quote,
            confidence=0.9,
        )
        for item in claims
    ]
    conflicts = []
    outcomes = []
    for left, right in ((claims[0], claims[1]), (claims[0], claims[2]), (claims[1], claims[2])):
        conflict_id = uuid.uuid4()
        conflict_claim_ids = [left.claim_id, right.claim_id]
        conflicts.append(
            ConflictDetails(
                conflict_id=conflict_id,
                conflict_type="scope_ambiguity",
                status="open",
                severity="medium",
                description="Legacy review record; scope is unknown.",
                claim_ids=conflict_claim_ids,
            )
        )
        outcomes.append(
            ReconciliationOutcomeSummary(
                audit_event_id=uuid.uuid4(),
                outcome="scope_ambiguous",
                claim_ids=conflict_claim_ids,
                evidence_ids=[
                    next(item.evidence_id for item in evidence_items if item.claim_id == claim_id)
                    for claim_id in conflict_claim_ids
                ],
                created_at=NOW,
            )
        )
    result = retrieval(claims, evidence_items, conflicts=conflicts, outcomes=outcomes)
    request = MemoryQueryRequest(
        query="Which technologies does Alex Morgan's project use?"
    )

    response = decide_memory_answer(request, result, result.effective_valid_time)

    assert response.status == "QUALIFIED_ANSWER"
    assert "compatible values" in response.answer
    assert "disagree" not in response.answer
    assert all(value in response.answer for value in ("Python", "PostgreSQL", "Apache Airflow"))
    assert len(response.conflicts) == 3
    assert len(response.reconciliation_outcomes) == 3
    assert response.reason.startswith("multi_valued_records:")
    assert response.returned_claim_count == 3


def test_multivalue_predicate_without_shared_support_remains_unresolved():
    first = claim("Python", status="accepted").model_copy(
        update={"predicate": "uses"}
    )
    second = claim("PostgreSQL", status="accepted").model_copy(
        update={"predicate": "uses"}
    )
    first_evidence = EvidenceDetails(
        evidence_id=uuid.uuid4(),
        claim_id=first.claim_id,
        episode_id=uuid.uuid4(),
        evidence_type="supporting",
        quote="The project uses Python.",
        confidence=0.9,
    )
    second_evidence = EvidenceDetails(
        evidence_id=uuid.uuid4(),
        claim_id=second.claim_id,
        episode_id=uuid.uuid4(),
        evidence_type="supporting",
        quote="The project uses PostgreSQL.",
        confidence=0.9,
    )
    case = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="scope_ambiguity",
        status="open",
        severity="medium",
        description="The records have unknown scope.",
        claim_ids=[first.claim_id, second.claim_id],
    )
    result = retrieval(
        [first, second], [first_evidence, second_evidence], conflicts=[case]
    )
    request = MemoryQueryRequest(query="Which technologies does Riley use?")

    response = decide_memory_answer(request, result, result.effective_valid_time)

    assert response.status == "QUALIFIED_ANSWER"
    assert "Stored records disagree" in response.answer
    assert response.reason.startswith("scope_ambiguity:")


def test_pending_claim_is_qualified_not_verified():
    item = claim("Acme", status="pending")
    response = decide(retrieval([item], [evidence(item)]))

    assert response.status == "QUALIFIED_ANSWER"
    assert "not verified" in response.answer


def test_unknown_scope_is_not_presented_as_universal():
    item = claim("Acme", status="accepted")
    item = item.model_copy(update={"scope": None, "scope_state": "unknown"})
    response = decide(retrieval([item], [evidence(item)]))

    assert response.status == "QUALIFIED_ANSWER"
    assert "scope unknown" in response.answer


@pytest.mark.parametrize("audit_only", [False, True])
def test_conflicting_records_are_both_described_without_selecting_value(audit_only):
    first = claim("Acme", status="disputed")
    second = claim("Globex", status="disputed")
    sources = [evidence(first), evidence(second)]
    conflicts = []
    outcomes = []
    if audit_only:
        outcomes = [
            ReconciliationOutcomeSummary(
                audit_event_id=uuid.uuid4(),
                outcome="unresolved",
                claim_ids=[first.claim_id, second.claim_id],
                evidence_ids=[item.evidence_id for item in sources],
                created_at=NOW,
            )
        ]
    else:
        conflicts = [
            ConflictDetails(
                conflict_id=uuid.uuid4(),
                conflict_type="overlapping_values",
                status="open",
                severity="high",
                description="Values overlap",
                claim_ids=[first.claim_id, second.claim_id],
            )
        ]

    response = decide(
        retrieval([first, second], sources, conflicts=conflicts, outcomes=outcomes)
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "Acme" in response.answer and "Globex" in response.answer
    assert "Neither value is presented as established fact" in response.answer


def test_valid_accept_decision_returns_reviewer_attributed_qualified_answer():
    selected = claim("Acme", status="accepted")
    alternative = claim("Globex", status="disputed")
    source = evidence(selected)
    decision = MemoryDecisionSummary(
        decision_id=uuid.uuid4(),
        audit_event_id=uuid.uuid4(),
        decision_type="accept",
        selected_claim_id=selected.claim_id,
        rationale="The signed contract was reviewed.",
        decision_method="manual_demo_review",
        decided_by="demo-reviewer (unauthenticated)",
        evidence_ids=[source.evidence_id],
        case_status_after="resolved",
        decided_at=NOW,
        created_at=NOW,
    )
    conflict = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="value_mismatch",
        status="resolved",
        severity="high",
        description="Overlapping stored values",
        claim_ids=[selected.claim_id, alternative.claim_id],
        decisions=[decision],
    )
    old_audit = ReconciliationOutcomeSummary(
        audit_event_id=uuid.uuid4(),
        outcome="conflict",
        claim_ids=[selected.claim_id, alternative.claim_id],
        evidence_ids=[source.evidence_id],
        created_at=NOW,
    )

    response = decide(
        retrieval(
            [selected, alternative],
            [source],
            conflicts=[conflict],
            outcomes=[old_audit],
        )
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "recorded reviewer decision" in response.answer
    assert str(selected.claim_id) in response.answer
    assert "Acme" in response.answer
    assert "Globex" not in response.answer
    assert "not independent factual verification" in response.answer


def test_resolved_case_without_one_valid_terminal_decision_stays_conservative():
    selected = claim("Acme", status="accepted")
    alternative = claim("Globex", status="disputed")
    conflict = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="value_mismatch",
        status="resolved",
        severity="high",
        description=None,
        claim_ids=[selected.claim_id, alternative.claim_id],
    )

    response = decide(
        retrieval([selected, alternative], [evidence(selected)], conflicts=[conflict])
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "invalid_resolution_record" in response.reason
    assert "Globex" in response.answer


@pytest.mark.parametrize("corruption", ["missing_audit", "duplicate_terminal"])
def test_inconsistent_terminal_decision_history_is_not_applied(corruption):
    selected = claim("Acme", status="accepted")
    alternative = claim("Globex", status="disputed")
    decision = MemoryDecisionSummary(
        decision_id=uuid.uuid4(),
        audit_event_id=uuid.uuid4(),
        decision_type="accept",
        selected_claim_id=selected.claim_id,
        rationale="Reviewed source.",
        decision_method="manual_demo_review",
        decided_by="demo-reviewer (unauthenticated)",
        case_status_after="resolved",
        decided_at=NOW,
        created_at=NOW,
    )
    decisions = [decision]
    if corruption == "missing_audit":
        decisions[0] = decision.model_copy(update={"audit_event_id": None})
    else:
        decisions.append(
            decision.model_copy(
                update={"decision_id": uuid.uuid4(), "audit_event_id": uuid.uuid4()}
            )
        )
    conflict = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="value_mismatch",
        status="resolved",
        severity="high",
        description=None,
        claim_ids=[selected.claim_id, alternative.claim_id],
        decisions=decisions,
    )

    response = decide(
        retrieval(
            [selected, alternative],
            [evidence(selected)],
            conflicts=[conflict],
        )
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "invalid_resolution_record" in response.reason


def test_dismissal_is_administrative_and_keeps_values_unresolved():
    first = claim("Acme", status="disputed")
    second = claim("Globex", status="disputed")
    dismissal = MemoryDecisionSummary(
        decision_id=uuid.uuid4(),
        decision_type="dismiss",
        selected_claim_id=None,
        rationale="Review case closed administratively.",
        decision_method="manual_demo_review",
        decided_by="demo-reviewer (unauthenticated)",
        case_status_after="dismissed",
        decided_at=NOW,
        created_at=NOW,
    )
    conflict = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="value_mismatch",
        status="dismissed",
        severity="medium",
        description=None,
        claim_ids=[first.claim_id, second.claim_id],
        decisions=[dismissal],
    )

    response = decide(
        retrieval(
            [first, second],
            [evidence(first), evidence(second)],
            conflicts=[conflict],
        )
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "Neither value is presented as established fact" in response.answer


def test_rejecting_one_claim_does_not_make_the_remaining_claim_a_winner():
    remaining = claim("Acme", status="accepted")
    rejected = claim("Globex", status="rejected")
    conflict = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="value_mismatch",
        status="open",
        severity="high",
        description=None,
        claim_ids=[remaining.claim_id, rejected.claim_id],
    )

    response = decide(
        retrieval(
            [remaining, rejected],
            [evidence(remaining)],
            conflicts=[conflict],
        )
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "unresolved_conflict_case" in response.reason
    assert "Acme" in response.answer and "Globex" in response.answer


def test_audit_only_pair_remains_unresolved_when_one_claim_is_rejected():
    remaining = claim("Acme", status="accepted")
    rejected = claim("Globex", status="rejected")
    audit = ReconciliationOutcomeSummary(
        audit_event_id=uuid.uuid4(),
        outcome="unresolved",
        claim_ids=[remaining.claim_id, rejected.claim_id],
        evidence_ids=[],
        created_at=NOW,
    )

    response = decide(
        retrieval(
            [remaining, rejected],
            [evidence(remaining)],
            outcomes=[audit],
        )
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "audit_only_unresolved_pair" in response.reason
    assert "Acme" in response.answer and "Globex" in response.answer


@pytest.mark.parametrize(
    "field",
    [
        "candidates_truncated",
        "integrity_errors_detected",
        "conflict_expansion_truncated",
        "audit_pair_expansion_truncated",
        "claims_truncated",
        "evidence_truncated",
        "conflicts_truncated",
        "reconciliation_outcomes_truncated",
        "decisions_truncated",
    ],
)
def test_any_retrieval_truncation_prevents_ordinary_answer(field):
    item = claim("Acme")
    flags = {field: True}
    response = decide(
        retrieval(
            [item], [evidence(item)], completeness=MemoryRetrievalCompleteness(**flags)
        )
    )

    assert response.status == "ABSTAIN"
    assert "retrieval_incomplete" in response.reason


def test_disputed_claim_without_complete_pair_abstains():
    item = claim("Acme", status="disputed")
    response = decide(retrieval([item], [evidence(item)]))

    assert response.status == "ABSTAIN"


@pytest.mark.parametrize(
    ("as_of", "left_start", "left_end", "right_start", "right_end"),
    [
        (
            datetime(2025, 6, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2025, 3, 1, tzinfo=UTC),
            datetime(2025, 12, 1, tzinfo=UTC),
        ),
        (
            datetime(2025, 10, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
            datetime(2025, 9, 1, tzinfo=UTC),
            datetime(2025, 9, 1, tzinfo=UTC),
            datetime(2025, 12, 1, tzinfo=UTC),
        ),
        (
            datetime(2025, 2, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2025, 3, 1, tzinfo=UTC),
            datetime(2025, 12, 1, tzinfo=UTC),
        ),
        (
            datetime(2025, 6, 1, tzinfo=UTC),
            None,
            datetime(2025, 9, 1, tzinfo=UTC),
            datetime(2025, 3, 1, tzinfo=UTC),
            datetime(2025, 12, 1, tzinfo=UTC),
        ),
        (
            datetime(2025, 6, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
            None,
            datetime(2025, 3, 1, tzinfo=UTC),
            datetime(2025, 12, 1, tzinfo=UTC),
        ),
        (
            datetime(2025, 10, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
            datetime(2025, 9, 1, tzinfo=UTC),
            datetime(2025, 3, 1, tzinfo=UTC),
            datetime(2025, 12, 1, tzinfo=UTC),
        ),
    ],
)
def test_unresolved_conflict_describes_both_claims_and_validity_intervals(
    as_of, left_start, left_end, right_start, right_end
):
    left = claim(
        "Company A", status="disputed", valid_from=left_start, valid_to=left_end
    )
    right = claim(
        "Company B", status="disputed", valid_from=right_start, valid_to=right_end
    )
    case = ConflictDetails(
        conflict_id=uuid.uuid4(),
        conflict_type="value_mismatch",
        status="open",
        severity="high",
        description=None,
        claim_ids=[left.claim_id, right.claim_id],
    )
    response = decide(
        retrieval(
            [left, right],
            [evidence(left), evidence(right)],
            conflicts=[case],
            as_of=as_of,
        ),
        as_of=as_of,
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert str(left.claim_id) in response.answer
    assert str(right.claim_id) in response.answer
    assert "valid [" in response.answer
    assert "Neither value is presented as established fact" in response.answer
    if left_end is not None and as_of >= left_end:
        assert "expired by requested time" in response.answer
    if right_start is not None and as_of < right_start:
        assert "not yet valid at requested time" in response.answer
    if left_start is None or left_end is None:
        assert "temporal applicability uncertain at requested time" in response.answer


def test_contextual_or_missing_support_does_not_answer():
    item = claim("Acme")
    response = decide(retrieval([item], [evidence(item, "contextual")]))

    assert response.status == "ABSTAIN"


def test_contradicting_evidence_qualifies_result():
    item = claim("Acme")
    response = decide(
        retrieval([item], [evidence(item), evidence(item, "contradicting")])
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert "Stored evidence disagrees" in response.answer


def test_unknown_validity_boundary_is_qualified():
    item = claim(
        "Acme", valid_from=datetime(2025, 1, 1, tzinfo=UTC), valid_to=None
    )
    response = decide(retrieval([item], [evidence(item)]))

    assert response.status == "QUALIFIED_ANSWER"
    assert "cannot be established" in response.answer


def test_explicit_valid_time_uses_half_open_interval():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    end = datetime(2025, 2, 1, tzinfo=UTC)
    item = claim("Acme", valid_from=start, valid_to=end)
    result = retrieval([item], [evidence(item)], as_of=end)

    response = decide(result, as_of=end)

    assert response.status == "ABSTAIN"


def test_superseded_claim_requires_explicit_time_and_known_interval():
    complete = claim(
        "Acme",
        status="superseded",
        valid_from=datetime(2025, 1, 1, tzinfo=UTC),
        valid_to=datetime(2027, 1, 1, tzinfo=UTC),
    )
    unknown_end = claim(
        "Globex",
        status="superseded",
        valid_from=datetime(2025, 1, 1, tzinfo=UTC),
        valid_to=None,
    )
    when = datetime(2026, 1, 1, tzinfo=UTC)
    response = decide(
        retrieval(
            [complete, unknown_end],
            [evidence(complete), evidence(unknown_end)],
            as_of=when,
        ),
        as_of=when,
    )

    assert response.status == "ANSWER"
    assert str(complete.claim_id) in response.answer
    assert str(unknown_end.claim_id) not in response.answer


def test_superseded_claim_is_not_current_without_explicit_historical_time():
    item = claim(
        "Acme",
        status="superseded",
        valid_from=datetime(2025, 1, 1, tzinfo=UTC),
        valid_to=datetime(2027, 1, 1, tzinfo=UTC),
    )

    assert decide(retrieval([item], [evidence(item)])).status == "ABSTAIN"


def test_same_object_unsupported_claim_makes_answer_qualified():
    supported = claim("Acme")
    unsupported = claim("ACME")
    response = decide(
        retrieval(
            [supported, unsupported],
            [evidence(supported)],
            unsupported=[unsupported.claim_id],
        )
    )

    assert response.status == "QUALIFIED_ANSWER"
    assert str(unsupported.claim_id) in response.answer


def test_ambiguous_entities_clarify():
    result = retrieval([], [])
    result = replace(
        result,
        entity_ambiguous=True,
        entity_matches=[
            RetrievedEntityMatch(
                entity_id=uuid.uuid4(), name="Riley", entity_type="person"
            )
        ],
    )
    response = decide(result)

    assert response.status == "CLARIFY"


def test_timestamp_snapshot_mismatch_is_rejected():
    result = retrieval([], [])
    with pytest.raises(ValueError, match="match the retrieval snapshot"):
        decide_memory_answer(
            MemoryQueryRequest(query="where?"),
            result,
            datetime(2026, 12, 6, tzinfo=UTC),
        )
