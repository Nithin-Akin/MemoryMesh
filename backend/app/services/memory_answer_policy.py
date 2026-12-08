import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app.schemas.memory import (
    ConflictDetails,
    MemoryDecisionSummary,
    MemoryQueryRequest,
    MemoryQueryResponse,
    RetrievedClaimDetails,
)
from app.services.memory_answerability import is_answerable_candidate
from app.services.memory_retrieval_service import MemoryRetrievalResult
from app.services.reconciliation_policy import (
    ClaimSnapshot,
    ReconciliationOutcome,
    SupportingEvidenceRef,
    normalize_predicate,
    normalize_string_value,
    reconcile_pair,
    supports_evidence_backed_multi_value,
)
from app.services.retrieval_query import normalize_retrieval_query


@dataclass(frozen=True)
class _EligibleClaim:
    claim: RetrievedClaimDetails
    temporally_uncertain: bool
    historical: bool


_MULTI_VALUED_PREDICATES = {
    "uses_technology",
    "uses_tool",
    "uses_software",
    "uses_programming_language",
    "uses_framework",
    "uses_database",
    "member_of",
    "has_member",
    "uses_service",
    "uses_library",
}


def decide_memory_answer(
    request: MemoryQueryRequest,
    retrieval: MemoryRetrievalResult,
    effective_valid_time: datetime,
) -> MemoryQueryResponse:
    """Apply deterministic read-time answer rules to already retrieved records."""
    if effective_valid_time.tzinfo is None or effective_valid_time.utcoffset() is None:
        raise ValueError("effective_valid_time must be timezone-aware")
    if retrieval.effective_valid_time != effective_valid_time:
        raise ValueError("effective_valid_time must match the retrieval snapshot")
    if (
        request.as_of_valid_time is not None
        and request.as_of_valid_time != effective_valid_time
    ):
        raise ValueError("effective_valid_time must match as_of_valid_time")

    response_fields = {
        "claims": retrieval.claims,
        "evidence": retrieval.evidence,
        "conflicts": retrieval.conflicts,
        "entity_matches": retrieval.entity_matches,
        "reconciliation_outcomes": retrieval.reconciliation_outcomes,
        "retrieval_completeness": retrieval.completeness,
        "known_as_of": retrieval.known_as_of,
        "known_as_of_revision": retrieval.known_as_of_revision,
        "resolved_system_timestamp": retrieval.resolved_system_timestamp,
        "historical_coverage_complete": retrieval.historical_coverage_complete,
        "candidate_count": retrieval.candidate_count,
        "returned_claim_count": len(retrieval.claims),
        "temporal_excluded_count": retrieval.temporal_excluded_count,
        "candidate_channels": list(retrieval.candidate_channels),
    }
    if retrieval.entity_ambiguous:
        choices = "; ".join(
            f"{match.name} ({match.entity_type}, {match.entity_id})"
            for match in retrieval.entity_matches
        )
        return MemoryQueryResponse(
            status="CLARIFY",
            answer=None,
            reason=f"entity_ambiguous: specify which matching entity you mean. {choices}",
            **response_fields,
        )

    if not retrieval.completeness.is_complete:
        reasons = _truncation_reasons(retrieval)
        return MemoryQueryResponse(
            status="ABSTAIN",
            answer=None,
            reason="retrieval_incomplete: results may omit relevant records ("
            + ", ".join(reasons)
            + ").",
            **response_fields,
        )

    eligible = [
        item
        for claim in retrieval.claims
        if (item := _eligible_claim(claim, request, effective_valid_time)) is not None
    ]
    if not eligible:
        if not retrieval.claims and retrieval.temporal_excluded_count:
            reason = "no_temporally_eligible_memory: matching records exist but none is valid for the requested time."
        elif not retrieval.claims:
            reason = (
                "no_relevant_candidates: the archive has no matching memory records."
            )
        elif any(
            _claim_excluded_by_valid_time(claim, request, effective_valid_time)
            for claim in retrieval.claims
        ):
            reason = "no_temporally_eligible_memory: matching records exist but none is valid for the requested time."
        else:
            reason = "no_eligible_memory: matching records are retracted or historical records without an applicable time query."
        return MemoryQueryResponse(
            status="ABSTAIN",
            answer=None,
            reason=reason,
            **response_fields,
        )

    # Retrieval intentionally favors recall. Before claims participate in
    # conflict resolution or answer construction, require their predicate and
    # value shape to match the requested answer slot. The original retrieval
    # object remains the source of response metadata and candidate counts.
    supporting_quotes_by_claim: dict[uuid.UUID, list[str]] = {}
    for item in retrieval.evidence:
        if item.evidence_type == "supporting" and item.quote:
            supporting_quotes_by_claim.setdefault(item.claim_id, []).append(item.quote)
    answerable_ids = {
        item.claim.claim_id
        for item in eligible
        if is_answerable_candidate(
            request,
            item.claim,
            supporting_quotes_by_claim.get(item.claim.claim_id, ()),
        )
    }
    if not answerable_ids:
        return MemoryQueryResponse(
            status="ABSTAIN",
            answer=None,
            reason=(
                "no_answerable_candidates: retrieved memories do not establish the "
                "requested relationship or answer type."
            ),
            **response_fields,
        )
    nonanswerable_ids = {
        item.claim.claim_id for item in eligible
    } - answerable_ids
    if nonanswerable_ids:
        conflict_pairs = [
            set(conflict.claim_ids)
            for conflict in retrieval.conflicts
            if set(conflict.claim_ids) & answerable_ids
            and set(conflict.claim_ids) & nonanswerable_ids
        ]
        unresolved_outcome_pairs = [
            set(outcome.claim_ids)
            for outcome in retrieval.reconciliation_outcomes
            if outcome.outcome in {"unresolved", "incomparable", "conflict", "scope_ambiguous"}
            and set(outcome.claim_ids) & answerable_ids
            and set(outcome.claim_ids) & nonanswerable_ids
        ]
        mixed_pair_ids = set().union(*conflict_pairs, *unresolved_outcome_pairs)
        if mixed_pair_ids:
            involved = [item for item in eligible if item.claim.claim_id in mixed_pair_ids]
            return MemoryQueryResponse(
                status="QUALIFIED_ANSWER",
                answer=_describe_unresolved_records(
                    involved, _evidence_by_claim(retrieval), effective_valid_time
                ),
                reason=(
                    "answerability_conflict_context: a retrieved conflict or unresolved "
                    "audit pair contains records that do not all match the requested "
                    "answer slot; all eligible sides remain visible and no value is selected."
                ),
                **response_fields,
            )
    if answerable_ids != {item.claim.claim_id for item in eligible}:
        eligible = [item for item in eligible if item.claim.claim_id in answerable_ids]
        # Keep only complete conflict/audit groups in the decision view. The
        # full groups remain visible in response_fields for review and audit.
        decision_conflicts = [
            conflict
            for conflict in retrieval.conflicts
            if set(conflict.claim_ids).issubset(answerable_ids)
        ]
        decision_outcomes = [
            outcome
            for outcome in retrieval.reconciliation_outcomes
            if set(outcome.claim_ids).issubset(answerable_ids)
        ]
        retrieval = replace(
            retrieval,
            claims=[claim for claim in retrieval.claims if claim.claim_id in answerable_ids],
            evidence=[item for item in retrieval.evidence if item.claim_id in answerable_ids],
            conflicts=decision_conflicts,
            reconciliation_outcomes=decision_outcomes,
            unsupported_claim_ids=[
                claim_id
                for claim_id in retrieval.unsupported_claim_ids
                if claim_id in answerable_ids
            ],
        )

    valid_resolutions, invalid_resolutions = _validated_resolutions(retrieval)
    invalid_case_claims = {
        claim_id
        for conflict in retrieval.conflicts
        if conflict.conflict_id in invalid_resolutions
        for claim_id in conflict.claim_ids
    }
    if any(item.claim.claim_id in invalid_case_claims for item in eligible):
        involved = [
            item for item in eligible if item.claim.claim_id in invalid_case_claims
        ]
        evidence_by_claim = _evidence_by_claim(retrieval)
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_unresolved_records(
                involved, evidence_by_claim, effective_valid_time
            ),
            reason="invalid_resolution_record: conflict state and decision history are inconsistent; no selection is applied.",
            **response_fields,
        )

    eligible_ids = {item.claim.claim_id for item in eligible}
    evidence_by_claim = _evidence_by_claim(retrieval)
    coexistent_pairs = _supported_multivalue_pairs(
        retrieval, eligible, evidence_by_claim, _query_intent(request)
    )
    unresolved_cases = []
    unresolved_case_claim_ids: set[uuid.UUID] = set()
    retrieved_ids = {claim.claim_id for claim in retrieval.claims}
    for conflict in retrieval.conflicts:
        if conflict.status not in {"open", "under_review", "dismissed"}:
            continue
        involved = set(conflict.claim_ids) & retrieved_ids
        unresolved_pairs = set(_all_pairs(sorted(involved))) - coexistent_pairs
        unresolved_ids = {
            claim_id for pair in unresolved_pairs for claim_id in pair
        }
        if unresolved_ids & eligible_ids:
            unresolved_cases.append(conflict)
            unresolved_case_claim_ids.update(unresolved_ids)
    if unresolved_cases:
        records = [
            _EligibleClaim(
                claim=claim,
                temporally_uncertain=(
                    claim.valid_from_state == "unknown"
                    or claim.valid_to_state == "unknown"
                ),
                historical=claim.status == "superseded",
            )
            for claim in retrieval.claims
            if claim.claim_id in unresolved_case_claim_ids
        ]
        scope_only_review = all(
            conflict.conflict_type == "scope_ambiguity" for conflict in unresolved_cases
        )
        reason = (
            "scope_ambiguity: stored values have unknown or compatible-but-unequal scopes; "
            "the records are reviewable, but no factual contradiction is established."
            if scope_only_review
            else "unresolved_conflict_case: open, under-review, or dismissed cases do not establish a winner."
        )
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_unresolved_records(
                records, _evidence_by_claim(retrieval), effective_valid_time
            ),
            reason=reason,
            **response_fields,
        )

    resolved_case_pairs = {
        pair
        for conflict in retrieval.conflicts
        if conflict.conflict_id in valid_resolutions
        for pair in _all_pairs(conflict.claim_ids)
    }
    for summary in retrieval.reconciliation_outcomes:
        if summary.outcome not in {
            "unresolved",
            "incomparable",
            "conflict",
            "scope_ambiguous",
        }:
            continue
        audit_pairs = set(_all_pairs(summary.claim_ids)) - coexistent_pairs
        audit_pairs -= resolved_case_pairs
        if not audit_pairs or all(pair in resolved_case_pairs for pair in audit_pairs):
            continue
        audit_claim_ids = {claim_id for pair in audit_pairs for claim_id in pair}
        if not (audit_claim_ids & eligible_ids):
            continue
        records = [
            _EligibleClaim(
                claim=claim,
                temporally_uncertain=(
                    claim.valid_from_state == "unknown"
                    or claim.valid_to_state == "unknown"
                ),
                historical=claim.status == "superseded",
            )
            for claim in retrieval.claims
            if claim.claim_id in audit_claim_ids
        ]
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_unresolved_records(
                records, _evidence_by_claim(retrieval), effective_valid_time
            ),
            reason="audit_only_unresolved_pair: no review case or valid resolution establishes a winner.",
            **response_fields,
        )

    decision_by_claim: dict[uuid.UUID, MemoryDecisionSummary] = {}
    suppressed_claim_ids: set[uuid.UUID] = set()
    for conflict in retrieval.conflicts:
        decision = valid_resolutions.get(conflict.conflict_id)
        if decision is None or decision.selected_claim_id not in eligible_ids:
            continue
        selected_id = decision.selected_claim_id
        assert selected_id is not None
        decision_by_claim[selected_id] = decision
        suppressed_claim_ids.update(
            claim_id
            for claim_id in conflict.claim_ids
            if claim_id != selected_id and claim_id in eligible_ids
        )
    eligible = [
        item for item in eligible if item.claim.claim_id not in suppressed_claim_ids
    ]

    supported_ids = {
        claim_id
        for claim_id, evidence_items in evidence_by_claim.items()
        if any(item.evidence_type == "supporting" for item in evidence_items)
    }
    unsupported_ids = {
        claim.claim_id
        for claim in retrieval.claims
        if claim.claim_id in retrieval.unsupported_claim_ids
    }
    conflict_pairs = _unresolved_pairs(retrieval, eligible, _query_intent(request))

    if conflict_pairs:
        involved_ids = {claim_id for pair in conflict_pairs for claim_id in pair}
        involved = [item for item in eligible if item.claim.claim_id in involved_ids]
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_unresolved_records(
                involved, evidence_by_claim, effective_valid_time
            ),
            reason="unresolved_records: incompatible or disputed stored claims are shown without selecting a value.",
            **response_fields,
        )

    selected_decisions = {
        item.claim.claim_id: decision_by_claim[item.claim.claim_id]
        for item in eligible
        if item.claim.claim_id in decision_by_claim
    }
    if selected_decisions:
        if len(selected_decisions) != 1:
            return MemoryQueryResponse(
                status="CLARIFY",
                answer=None,
                reason="multiple_reviewer_selections: retrieved cases contain distinct resolved selections.",
                **response_fields,
            )
        selected_id, decision = next(iter(selected_decisions.items()))
        selected_item = next(
            item for item in eligible if item.claim.claim_id == selected_id
        )
        if selected_id not in supported_ids:
            return MemoryQueryResponse(
                status="ABSTAIN",
                answer=None,
                reason="reviewed_claim_without_support: the selected claim has no supporting evidence.",
                **response_fields,
            )
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_reviewer_selection(
                selected_item,
                decision,
                evidence_by_claim,
                request,
                effective_valid_time,
            ),
            reason="reviewer_selection: a recorded demo reviewer decision selected this claim; it is not independent factual verification.",
            **response_fields,
        )

    disputed_without_pair = [
        item for item in eligible if item.claim.status == "disputed"
    ]
    if disputed_without_pair:
        return MemoryQueryResponse(
            status="ABSTAIN",
            answer=None,
            reason="disputed_pair_unavailable: a disputed claim has no complete conflicting record set.",
            **response_fields,
        )

    if not any(item.claim.claim_id in supported_ids for item in eligible):
        return MemoryQueryResponse(
            status="ABSTAIN",
            answer=None,
            reason="supporting_evidence_missing: no factual answer is based on claims without supporting evidence.",
            **response_fields,
        )

    contradicting_ids = {
        item.claim_id
        for evidence_items in evidence_by_claim.values()
        for item in evidence_items
        if item.evidence_type == "contradicting"
    }
    if any(item.claim.claim_id in contradicting_ids for item in eligible):
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_evidence_disagreement(eligible, evidence_by_claim),
            reason="contradicting_evidence: supporting and contradicting evidence are both present.",
            **response_fields,
        )

    subject_predicate_groups = {
        (item.claim.subject_entity_id, normalize_predicate(item.claim.predicate))
        for item in eligible
    }
    if len(subject_predicate_groups) > 1:
        return MemoryQueryResponse(
            status="CLARIFY",
            answer=None,
            reason="multiple_memory_topics: specify the entity and predicate you want answered.",
            **response_fields,
        )

    answer_groups: dict[tuple[str, Any], list[_EligibleClaim]] = {}
    for item in eligible:
        key = _object_key(item.claim)
        answer_groups.setdefault(key, []).append(item)
    if len(answer_groups) > 1:
        if _is_multi_valued_claim(eligible[0].claim, _query_intent(request)):
            unsupported = any(
                item.claim.claim_id in unsupported_ids for item in eligible
            )
            uncertainty_reasons = []
            if any(item.claim.status == "pending" for item in eligible):
                uncertainty_reasons.append("the claims are pending review")
            if any(item.temporally_uncertain for item in eligible):
                uncertainty_reasons.append("validity boundaries are unknown")
            if any(item.claim.scope_state != "global" for item in eligible):
                uncertainty_reasons.append("scope is not established as global")
            if unsupported:
                uncertainty_reasons.append("some claims lack supporting evidence")
            return MemoryQueryResponse(
                status="QUALIFIED_ANSWER" if uncertainty_reasons else "ANSWER",
                answer=_describe_multi_valued_records(
                    eligible, evidence_by_claim, uncertainty_reasons
                ),
                reason=(
                    "multi_valued_records: distinct stored values are compatible for this relationship"
                    + (
                        "; " + ", ".join(uncertainty_reasons)
                        if uncertainty_reasons
                        else "."
                    )
                ),
                **response_fields,
            )
        # Defensive fallback for malformed values the pairwise reconciliation
        # check cannot compare safely.
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_unresolved_records(
                eligible, evidence_by_claim, effective_valid_time
            ),
            reason="multiple_scoped_values: multiple stored values remain scoped or unresolved; none is universal.",
            **response_fields,
        )

    only_group = next(iter(answer_groups.values()))
    if any(item.temporally_uncertain for item in only_group):
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_temporally_uncertain(only_group, effective_valid_time),
            reason="valid_time_uncertain: at least one boundary is unknown.",
            **response_fields,
        )

    if any(item.claim.status == "pending" for item in only_group):
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_pending(only_group, evidence_by_claim),
            reason="pending_claim: pending claims are stored assertions, not verified facts.",
            **response_fields,
        )

    if any(item.claim.claim_id in unsupported_ids for item in only_group):
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_unsupported_duplicate(only_group, evidence_by_claim),
            reason="some_matching_claims_lack_support: the supported stored value is not treated as complete corroboration.",
            **response_fields,
        )

    if any(item.claim.scope_state != "global" for item in only_group):
        return MemoryQueryResponse(
            status="QUALIFIED_ANSWER",
            answer=_describe_supported_answer(
                only_group, evidence_by_claim, request, effective_valid_time
            ),
            reason="scope_not_global: stored memory is scoped or has unknown scope and is not presented as universal.",
            **response_fields,
        )

    return MemoryQueryResponse(
        status="ANSWER",
        answer=_describe_supported_answer(
            only_group, evidence_by_claim, request, effective_valid_time
        ),
        reason="single_supported_value: eligible accepted or historical claims agree and have supporting evidence.",
        **response_fields,
    )


def _eligible_claim(
    claim: RetrievedClaimDetails,
    request: MemoryQueryRequest,
    effective_valid_time: datetime,
) -> _EligibleClaim | None:
    if claim.status in {"rejected", "retracted", "merged"}:
        return None

    requested_time = request.as_of_valid_time or effective_valid_time
    historical = claim.status == "superseded"
    if historical:
        if request.as_of_valid_time is None:
            return None
        if claim.valid_from_state != "known" or claim.valid_to_state != "known":
            return None
        if not (claim.valid_from <= requested_time < claim.valid_to):
            return None
        return _EligibleClaim(claim, temporally_uncertain=False, historical=True)

    if claim.valid_from is not None and requested_time < claim.valid_from:
        return None
    if claim.valid_to is not None and requested_time >= claim.valid_to:
        return None
    return _EligibleClaim(
        claim,
        temporally_uncertain=(
            claim.valid_from_state == "unknown" or claim.valid_to_state == "unknown"
        ),
        historical=False,
    )


def _claim_excluded_by_valid_time(
    claim: RetrievedClaimDetails,
    request: MemoryQueryRequest,
    effective_valid_time: datetime,
) -> bool:
    if claim.status in {"rejected", "retracted", "merged"}:
        return False
    requested_time = request.as_of_valid_time or effective_valid_time
    if claim.status == "superseded":
        return request.as_of_valid_time is not None and (
            claim.valid_from_state != "known"
            or claim.valid_to_state != "known"
            or not (claim.valid_from <= requested_time < claim.valid_to)
        )
    return (claim.valid_from is not None and requested_time < claim.valid_from) or (
        claim.valid_to is not None and requested_time >= claim.valid_to
    )


def _unresolved_pairs(
    retrieval: MemoryRetrievalResult,
    eligible: list[_EligibleClaim],
    query_intent: str | None = None,
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    by_id = {item.claim.claim_id: item.claim for item in eligible}
    unresolved: set[tuple[uuid.UUID, uuid.UUID]] = set()
    resolutions, _invalid = _validated_resolutions(retrieval)
    resolved_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    coexistent_pairs = _supported_multivalue_pairs(
        retrieval, eligible, _evidence_by_claim(retrieval), query_intent
    )

    for conflict in retrieval.conflicts:
        involved = sorted(set(conflict.claim_ids) & set(by_id))
        resolution = resolutions.get(conflict.conflict_id)
        if resolution is not None:
            resolved_pairs.update(_all_pairs(conflict.claim_ids))
        elif len(involved) > 1:
            unresolved.update(set(_all_pairs(involved)) - coexistent_pairs)

    for summary in retrieval.reconciliation_outcomes:
        if summary.outcome not in {
            "unresolved",
            "incomparable",
            "conflict",
            "scope_ambiguous",
        }:
            continue
        involved = sorted(set(summary.claim_ids) & set(by_id))
        if len(involved) > 1:
            unresolved.update(
                pair
                for pair in _all_pairs(involved)
                if pair not in resolved_pairs and pair not in coexistent_pairs
            )

    claims = list(by_id.values())
    for index, left in enumerate(claims):
        for right in claims[index + 1 :]:
            pair = tuple(sorted((left.claim_id, right.claim_id)))
            if pair in resolved_pairs:
                continue
            if left.subject_entity_id != right.subject_entity_id or normalize_predicate(
                left.predicate
            ) != normalize_predicate(right.predicate):
                continue
            if pair in coexistent_pairs:
                continue
            decision = reconcile_pair(
                _snapshot(retrieval.tenant_id, left),
                _snapshot(retrieval.tenant_id, right),
            )
            if decision.outcome in {
                ReconciliationOutcome.CONFLICT,
                ReconciliationOutcome.UNRESOLVED,
                ReconciliationOutcome.INCOMPARABLE,
                ReconciliationOutcome.SCOPE_AMBIGUOUS,
            }:
                unresolved.add(pair)

    return unresolved


def _supported_multivalue_pairs(
    retrieval: MemoryRetrievalResult,
    eligible: list[_EligibleClaim],
    evidence_by_claim: dict[uuid.UUID, list],
    query_intent: str | None,
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    claims = [item.claim for item in eligible]
    pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for index, left in enumerate(claims):
        if not _is_multi_valued_claim(left, query_intent):
            continue
        for right in claims[index + 1 :]:
            if (
                left.subject_entity_id != right.subject_entity_id
                or normalize_predicate(left.predicate)
                != normalize_predicate(right.predicate)
            ):
                continue
            left_evidence = tuple(
                SupportingEvidenceRef(item.episode_id, item.quote)
                for item in evidence_by_claim.get(left.claim_id, [])
                if item.evidence_type == "supporting" and item.quote
            )
            right_evidence = tuple(
                SupportingEvidenceRef(item.episode_id, item.quote)
                for item in evidence_by_claim.get(right.claim_id, [])
                if item.evidence_type == "supporting" and item.quote
            )
            if supports_evidence_backed_multi_value(
                _snapshot(retrieval.tenant_id, left),
                _snapshot(retrieval.tenant_id, right),
                left_evidence,
                right_evidence,
            ):
                pairs.add(tuple(sorted((left.claim_id, right.claim_id))))
    return pairs


def _is_multi_valued_claim(
    claim: RetrievedClaimDetails, query_intent: str | None
) -> bool:
    predicate = normalize_predicate(claim.predicate)
    if predicate == "uses":
        return query_intent == "technology"
    if predicate in {"collaborates_with", "works_with"}:
        return claim.object_entity_id is not None
    return predicate in _MULTI_VALUED_PREDICATES


def _query_intent(request: MemoryQueryRequest) -> str | None:
    intent = normalize_retrieval_query(request.query).intent
    if request.predicate is not None and normalize_predicate(request.predicate) in {
        "uses",
        "uses_technology",
        "uses_tool",
        "uses_software",
    }:
        return "technology"
    return intent


def _describe_multi_valued_records(
    records: list[_EligibleClaim],
    evidence_by_claim: dict[uuid.UUID, list],
    uncertainty_reasons: list[str],
) -> str:
    descriptions = []
    for item in sorted(
        records,
        key=lambda row: (_object_label(row.claim).casefold(), row.claim.claim_id),
    ):
        sources = sorted(
            str(value.evidence_id)
            for value in evidence_by_claim.get(item.claim.claim_id, [])
            if value.evidence_type == "supporting"
        )
        descriptions.append(
            f"{_object_label(item.claim)} (claim {item.claim.claim_id}; "
            f"supporting evidence IDs {', '.join(sources) if sources else 'none'})"
        )
    label = "The stored records list these compatible values: "
    qualification = (
        " They are not presented as verified current facts because "
        + ", ".join(uncertainty_reasons)
        + "."
        if uncertainty_reasons
        else ""
    )
    return label + "; ".join(descriptions) + "." + qualification


def _validated_resolutions(
    retrieval: MemoryRetrievalResult,
) -> tuple[dict[uuid.UUID, MemoryDecisionSummary], set[uuid.UUID]]:
    claims = {claim.claim_id: claim for claim in retrieval.claims}
    evidence = {item.evidence_id: item for item in retrieval.evidence}
    valid: dict[uuid.UUID, MemoryDecisionSummary] = {}
    invalid: set[uuid.UUID] = set()
    for conflict in retrieval.conflicts:
        if conflict.status != "resolved":
            continue
        terminal = [
            decision
            for decision in conflict.decisions
            if decision.case_status_after in {"resolved", "dismissed"}
            and decision.decision_type in {"accept", "supersede", "dismiss"}
        ]
        if (
            len(terminal) != 1
            or terminal[0].case_status_after != "resolved"
            or terminal[0].decision_type not in {"accept", "supersede"}
        ):
            invalid.add(conflict.conflict_id)
            continue
        decision = terminal[0]
        selected_id = decision.selected_claim_id
        selected = claims.get(selected_id) if selected_id is not None else None
        if (
            selected is None
            or selected_id not in conflict.claim_ids
            or selected.status != "accepted"
            or decision.audit_event_id is None
            or decision.decision_method not in {"manual_demo_review", "manual_review"}
            or not decision.decided_by.strip()
            or any(
                (source := evidence.get(evidence_id)) is None
                or source.claim_id not in conflict.claim_ids
                or source.evidence_type != "supporting"
                for evidence_id in decision.evidence_ids
            )
        ):
            invalid.add(conflict.conflict_id)
            continue
        if decision.decision_type == "accept":
            if decision.superseded_claim_ids:
                invalid.add(conflict.conflict_id)
                continue
        elif not _valid_supersession(conflict, decision, selected, claims):
            invalid.add(conflict.conflict_id)
            continue
        valid[conflict.conflict_id] = decision
    return valid, invalid


def _valid_supersession(
    conflict: ConflictDetails,
    decision: MemoryDecisionSummary,
    selected: RetrievedClaimDetails,
    claims: dict[uuid.UUID, RetrievedClaimDetails],
) -> bool:
    superseded_ids = set(decision.superseded_claim_ids)
    if not superseded_ids or not superseded_ids.issubset(conflict.claim_ids):
        return False
    for claim_id in superseded_ids:
        old = claims.get(claim_id)
        if (
            old is None
            or old.status != "superseded"
            or old.subject_entity_id != selected.subject_entity_id
            or normalize_predicate(old.predicate)
            != normalize_predicate(selected.predicate)
            or old.valid_from is None
            or old.valid_to is None
            or selected.valid_from is None
            or selected.valid_to is None
            or old.valid_from >= selected.valid_from
            or old.valid_to > selected.valid_from
            or old.valid_to >= selected.valid_to
        ):
            return False
    for claim_id in conflict.claim_ids:
        candidate = claims.get(claim_id)
        if candidate is None or claim_id == selected.claim_id:
            continue
        if candidate.status in {"rejected", "superseded"}:
            continue
        if (
            _object_key(candidate) != _object_key(selected)
            and claim_id not in superseded_ids
        ):
            return False
    return True


def _evidence_by_claim(retrieval: MemoryRetrievalResult) -> dict[uuid.UUID, list]:
    grouped: dict[uuid.UUID, list] = {}
    for evidence in retrieval.evidence:
        grouped.setdefault(evidence.canonical_claim_id or evidence.claim_id, []).append(
            evidence
        )
    return grouped


def _all_pairs(ids: list[uuid.UUID]) -> set[tuple[uuid.UUID, uuid.UUID]]:
    return {
        tuple(sorted((left, right)))
        for index, left in enumerate(ids)
        for right in ids[index + 1 :]
    }


def _snapshot(tenant_id: uuid.UUID, claim: RetrievedClaimDetails) -> ClaimSnapshot:
    return ClaimSnapshot(
        id=claim.claim_id,
        tenant_id=tenant_id,
        subject_entity_id=claim.subject_entity_id,
        predicate=claim.predicate,
        object_entity_id=claim.object_entity_id,
        object_value=claim.object_value,
        object_data=claim.object_data,
        status=claim.status,
        valid_from=claim.valid_from,
        valid_to=claim.valid_to,
        scope=claim.scope,
    )


def _object_key(claim: RetrievedClaimDetails) -> tuple[str, Any]:
    if claim.object_entity_id is not None:
        return "entity", claim.object_entity_id
    if claim.object_value is not None:
        return "string", normalize_string_value(claim.object_value)
    value = claim.object_data
    if isinstance(value, bool):
        return "boolean", value
    if isinstance(value, int):
        return "integer", value
    if isinstance(value, float):
        return "float", value
    if value is None:
        return "missing", None
    return "unsupported", json.dumps(value, sort_keys=True, default=str)


def _describe_unresolved_records(
    records: list[_EligibleClaim],
    evidence_by_claim: dict[uuid.UUID, list],
    effective_valid_time: datetime,
) -> str:
    descriptions = []
    for item in sorted(records, key=lambda row: row.claim.claim_id):
        claim = item.claim
        value = _object_label(claim)
        evidence_ids = [
            str(evidence.evidence_id)
            for evidence in evidence_by_claim.get(claim.claim_id, [])
        ]
        evidence_text = (
            f"; evidence IDs {', '.join(evidence_ids)}"
            if evidence_ids
            else "; no evidence records"
        )
        interval = (
            f"valid [{_valid_endpoint_label(claim.valid_from, claim.valid_from_state)}, "
            f"{_valid_endpoint_label(claim.valid_to, claim.valid_to_state)})"
        )
        if claim.valid_from is not None and effective_valid_time < claim.valid_from:
            temporal_status = "not yet valid at requested time"
        elif claim.valid_to is not None and effective_valid_time >= claim.valid_to:
            temporal_status = "expired by requested time"
        elif claim.valid_from_state == "unknown" or claim.valid_to_state == "unknown":
            temporal_status = "temporal applicability uncertain at requested time"
        else:
            temporal_status = "interval includes requested time"
        descriptions.append(
            f"claim {claim.claim_id} records {value} (scope {claim.scope_state}: "
            f"{json.dumps(claim.scope, sort_keys=True) if claim.scope is not None else 'unknown'}; "
            f"{interval}; {temporal_status}; "
            f"status {claim.status}{evidence_text})"
        )
    return (
        f"Stored records disagree or remain unresolved at valid time {effective_valid_time.isoformat()}: "
        + "; ".join(descriptions)
        + ". Neither value is presented as established fact."
    )


def _describe_evidence_disagreement(
    records: list[_EligibleClaim], evidence_by_claim: dict[uuid.UUID, list]
) -> str:
    descriptions = []
    for item in sorted(records, key=lambda row: row.claim.claim_id):
        claim_id = item.claim.claim_id
        evidence_items = evidence_by_claim.get(claim_id, [])
        supporting = [
            str(value.evidence_id)
            for value in evidence_items
            if value.evidence_type == "supporting"
        ]
        contradicting = [
            str(value.evidence_id)
            for value in evidence_items
            if value.evidence_type == "contradicting"
        ]
        descriptions.append(
            f"claim {claim_id}: supporting evidence {supporting}; contradicting evidence {contradicting}"
        )
    return "Stored evidence disagrees: " + "; ".join(descriptions) + "."


def _describe_temporally_uncertain(
    records: list[_EligibleClaim], effective_valid_time: datetime
) -> str:
    claim = records[0].claim
    return (
        f"A stored claim ({claim.claim_id}) records {_object_label(claim)}, but its validity "
        f"at {effective_valid_time.isoformat()} cannot be established because a boundary is unknown."
    )


def _valid_endpoint_label(value: datetime | None, state: str | None) -> str:
    if state == "unbounded":
        return "unbounded"
    if state == "unknown" or value is None:
        return "unknown"
    return value.isoformat()


def _describe_pending(
    records: list[_EligibleClaim], evidence_by_claim: dict[uuid.UUID, list]
) -> str:
    claim = records[0].claim
    evidence_ids = [
        str(item.evidence_id)
        for record in records
        for item in evidence_by_claim.get(record.claim.claim_id, [])
        if item.evidence_type == "supporting"
    ]
    return (
        f"A pending stored claim records {_object_label(claim)}; it is not verified "
        f"(claim {claim.claim_id}, supporting evidence IDs {', '.join(evidence_ids)})."
    )


def _describe_unsupported_duplicate(
    records: list[_EligibleClaim], evidence_by_claim: dict[uuid.UUID, list]
) -> str:
    claim = records[0].claim
    unsupported = [
        str(item.claim.claim_id)
        for item in records
        if not any(
            evidence.evidence_type == "supporting"
            for evidence in evidence_by_claim.get(item.claim.claim_id, [])
        )
    ]
    return (
        f"A supported stored claim records {_object_label(claim)}, but matching claims "
        f"without supporting evidence remain: {', '.join(unsupported)}."
    )


def _describe_supported_answer(
    records: list[_EligibleClaim],
    evidence_by_claim: dict[uuid.UUID, list],
    request: MemoryQueryRequest,
    effective_valid_time: datetime,
) -> str:
    first = records[0].claim
    claim_ids = [str(item.claim.claim_id) for item in records]
    evidence_ids = sorted(
        {
            str(evidence.evidence_id)
            for item in records
            for evidence in evidence_by_claim.get(item.claim.claim_id, [])
            if evidence.evidence_type == "supporting"
        }
    )
    time_label = (
        f" at valid time {request.as_of_valid_time.isoformat()}"
        if request.as_of_valid_time is not None
        else f" at valid time {effective_valid_time.isoformat()}"
    )
    history_label = (
        "historical stored memory" if records[0].historical else "stored memory"
    )
    scope_label = _scope_label(first)
    return (
        f"{history_label}{time_label} records {first.subject_entity_name} "
        f"{first.predicate.replace('_', ' ')} {_object_label(first)} "
        f"({scope_label}; claim IDs {', '.join(claim_ids)}; "
        f"supporting evidence IDs {', '.join(evidence_ids)})."
    )


def _scope_label(claim: RetrievedClaimDetails) -> str:
    if claim.scope_state == "unknown":
        return "scope unknown"
    if claim.scope_state == "global":
        return "explicitly global scope"
    return f"scope {json.dumps(claim.scope, sort_keys=True)}"


def _describe_reviewer_selection(
    item: _EligibleClaim,
    decision: MemoryDecisionSummary,
    evidence_by_claim: dict[uuid.UUID, list],
    request: MemoryQueryRequest,
    effective_valid_time: datetime,
) -> str:
    claim = item.claim
    evidence_ids = sorted(
        {
            str(value.evidence_id)
            for value in evidence_by_claim.get(claim.claim_id, [])
            if value.evidence_type == "supporting"
        }
        | {str(value) for value in decision.evidence_ids}
    )
    contradicting_ids = sorted(
        str(value.evidence_id)
        for value in evidence_by_claim.get(claim.claim_id, [])
        if value.evidence_type == "contradicting"
    )
    valid_time = request.as_of_valid_time or effective_valid_time
    history = "historical " if item.historical else ""
    rationale = decision.rationale.strip()
    validity_note = (
        " The claim has an unknown validity boundary, so its temporal applicability is uncertain."
        if item.temporally_uncertain
        else ""
    )
    contradiction_note = (
        f" Contradicting evidence IDs: {', '.join(contradicting_ids)}."
        if contradicting_ids
        else ""
    )
    return (
        f"A recorded {history}reviewer decision by {decision.decided_by} selected claim "
        f"{claim.claim_id}, which records {claim.subject_entity_name} "
        f"{claim.predicate.replace('_', ' ')} {_object_label(claim)} at valid time "
        f"{valid_time.isoformat()}. Rationale: {rationale}. Supporting evidence IDs: "
        f"{', '.join(evidence_ids) if evidence_ids else 'none recorded'}. "
        f"Decision ID: {decision.decision_id}; audit event ID: {decision.audit_event_id}."
        f"{contradiction_note}{validity_note} "
        "This reports the reviewer’s selection; it is not independent factual verification."
    )


def _object_label(claim: RetrievedClaimDetails) -> str:
    if claim.object_entity_name is not None:
        return claim.object_entity_name
    if claim.object_value is not None:
        return repr(claim.object_value)
    return json.dumps(claim.object_data, sort_keys=True, default=str)


def _truncation_reasons(retrieval: MemoryRetrievalResult) -> list[str]:
    completeness = retrieval.completeness
    return [
        label
        for field, label in (
            (completeness.candidates_truncated, "candidate_results"),
            (completeness.integrity_errors_detected, "record_integrity"),
            (completeness.conflict_expansion_truncated, "conflict_expansion"),
            (completeness.audit_pair_expansion_truncated, "audit_pair_expansion"),
            (completeness.claims_truncated, "claims"),
            (completeness.evidence_truncated, "evidence"),
            (completeness.conflicts_truncated, "conflicts"),
            (
                completeness.reconciliation_outcomes_truncated,
                "reconciliation_outcomes",
            ),
            (completeness.decisions_truncated, "decision_history"),
        )
        if field
    ]
