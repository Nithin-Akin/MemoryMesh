import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter

from sqlalchemy import String, and_, case, cast, false, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.core.config import settings
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity, EntityAlias
from app.models.evidence import Evidence
from app.models.merge import ClaimEvidenceAttribution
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
from app.services.entity_resolution_service import (
    EntityResolution,
    resolve_entity_reference,
)
from app.services.extraction_service import normalize_entity_name
from app.services.reconciliation_policy import normalize_predicate
from app.services.retrieval_query import (
    entity_name_ngrams,
    extract_query_phrases,
    normalize_retrieval_query,
    remove_entity_terms,
)

logger = logging.getLogger("memorymesh.api")

_MAX_RETRIEVED_CLAIMS = 500
_MAX_RETRIEVED_CONFLICTS = 50
_MAX_ASSOCIATED_CLAIMS_PER_CONFLICT = 100
_MAX_RECONCILIATION_OUTCOMES = 100
_MAX_DECISIONS_PER_CONFLICT = 100
_MAX_RETRIEVED_EVIDENCE = 5_000
_RELEVANT_RECONCILIATION_OUTCOMES = (
    "unresolved",
    "incomparable",
    "conflict",
    "duplicate",
    "sequential_change",
    "scope_ambiguous",
    "coexist",
)


@dataclass(frozen=True)
class MemoryRetrievalResult:
    tenant_id: uuid.UUID
    effective_valid_time: datetime
    claims: list[RetrievedClaimDetails]
    evidence: list[EvidenceDetails]
    conflicts: list[ConflictDetails]
    entity_matches: list[RetrievedEntityMatch]
    entity_ambiguous: bool
    unsupported_claim_ids: list[uuid.UUID]
    reconciliation_outcomes: list[ReconciliationOutcomeSummary]
    completeness: MemoryRetrievalCompleteness
    candidate_channels: tuple[str, ...] = ()
    candidate_count: int = 0
    temporal_excluded_count: int = 0
    stage_durations_ms: tuple[tuple[str, float], ...] = ()
    known_as_of: datetime | None = None
    known_as_of_revision: int | None = None
    resolved_system_timestamp: datetime | None = None
    historical_coverage_complete: bool = True

    @property
    def expansion_truncated(self) -> bool:
        return (
            self.completeness.conflict_expansion_truncated
            or self.completeness.audit_pair_expansion_truncated
            or self.completeness.claims_truncated
        )


def retrieve_memories(
    db: Session,
    tenant_id: uuid.UUID,
    request: MemoryQueryRequest,
) -> MemoryRetrievalResult:
    """Return tenant-scoped memory records without changing session state."""
    started = perf_counter()
    result = _retrieve_memories(db, tenant_id, request)
    logger.info(
        "memory_retrieval_completed",
        extra={
            "tenant_id": str(tenant_id),
            "duration_ms": round((perf_counter() - started) * 1000, 3),
            "candidate_count": result.candidate_count,
            "claim_count": len(result.claims),
            "evidence_count": len(result.evidence),
            "conflict_count": len(result.conflicts),
            "candidate_channels": list(result.candidate_channels),
            "candidate_truncated": result.completeness.candidates_truncated,
            "evidence_truncated": result.completeness.evidence_truncated,
            "stage_durations_ms": dict(result.stage_durations_ms),
        },
    )
    return result


def _retrieve_memories(
    db: Session,
    tenant_id: uuid.UUID,
    request: MemoryQueryRequest,
) -> MemoryRetrievalResult:
    effective_valid_time = request.as_of_valid_time or datetime.now(UTC)
    completeness = MemoryRetrievalCompleteness()
    stage_durations: dict[str, float] = {}
    normalized_query = None
    if request.entity_name is None:
        stage_started = perf_counter()
        normalized_query = normalize_retrieval_query(request.query)
        stage_durations["query_normalization"] = round(
            (perf_counter() - stage_started) * 1000, 3
        )
    subject_entity = aliased(Entity)
    object_entity = aliased(Entity)

    statement = select(Claim).where(
        Claim.tenant_id == tenant_id,
        Claim.status.notin_(("rejected", "merged")),
    )

    candidate_channels: list[str] = []
    entity_matches: list[RetrievedEntityMatch] = []
    matched_entity_ids: list[uuid.UUID] = []
    matched_entity_names: list[str] = []
    if request.entity_name is not None:
        candidate_channels.append("entity_filter")
        entity_started = perf_counter()
        resolution = resolve_entity_reference(
            db, tenant_id, request.entity_name, request.entity_type
        )
        matching_entities = [*resolution.entities, *resolution.linked_entities]
        stage_durations["entity_resolution"] = round(
            (perf_counter() - entity_started) * 1000, 3
        )
        entity_matches = [
            RetrievedEntityMatch(
                entity_id=entity.id,
                name=entity.name,
                entity_type=entity.entity_type,
                resolution=("verified_alias" if resolution.kind == "verified_alias" else "exact"),
            )
            for entity in matching_entities
        ]
        if resolution.kind == "ambiguous" or len(matching_entities) > 1:
            return _empty_result(
                tenant_id,
                effective_valid_time,
                entity_matches,
                ambiguous=True,
                candidate_channels=tuple(candidate_channels),
                stage_durations_ms=tuple(stage_durations.items()),
            )
        if not matching_entities:
            return _empty_result(
                tenant_id,
                effective_valid_time,
                entity_matches,
                candidate_channels=tuple(candidate_channels),
                stage_durations_ms=tuple(stage_durations.items()),
            )
        matched_entity_ids = [entity.id for entity in matching_entities]
        matched_entity_names = [entity.name for entity in matching_entities]
        statement = statement.where(
            or_(
                Claim.subject_entity_id.in_(matched_entity_ids),
                Claim.object_entity_id.in_(matched_entity_ids),
            )
        )
    else:
        entity_started = perf_counter()
        entity_matches, matched_entity_ids, matched_entity_names, ambiguous = (
            _resolve_query_entities(db, tenant_id, normalized_query)
        )
        stage_durations["entity_resolution"] = round(
            (perf_counter() - entity_started) * 1000, 3
        )
        if ambiguous:
            return _empty_result(
                tenant_id,
                effective_valid_time,
                entity_matches,
                ambiguous=True,
                candidate_channels=tuple(candidate_channels),
                stage_durations_ms=tuple(stage_durations.items()),
            )
        # Natural-language entity mentions guide ranking and context resolution;
        # they are not a hard claim-FK filter because structured memories often
        # use evidenced references such as "the project" or "the team".

    normalized_predicate = (
        normalize_predicate(request.predicate)
        if request.predicate is not None
        else None
    )
    if normalized_predicate is not None:
        candidate_channels.append("predicate_filter")
        statement = statement.where(
            func.lower(
                func.regexp_replace(
                    func.trim(Claim.predicate), "[[:space:]]+", "_", "g"
                )
            )
            == normalized_predicate
        )

    if request.scope is not None:
        if not request.scope:
            statement = statement.where(or_(Claim.scope.is_(None), Claim.scope == {}))
        else:
            compatible_dimensions = [
                or_(
                    Claim.scope.op("?")(dimension) == false(),
                    Claim.scope.contains({dimension: value}),
                )
                for dimension, value in request.scope.items()
            ]
            statement = statement.where(
                or_(
                    Claim.scope.is_(None),
                    Claim.scope == {},
                    and_(*compatible_dimensions),
                )
            )

    candidate_started = perf_counter()
    rank_expression = None
    text_candidate_sources = None
    if request.entity_name is None and request.predicate is None:
        query = normalized_query
        terms = remove_entity_terms(query.terms, matched_entity_names)[:24]
        expanded_terms = remove_entity_terms(query.expanded_terms, matched_entity_names)
        intent_terms = remove_entity_terms(query.intent_terms, matched_entity_names)
        phrases = extract_query_phrases(terms)
        expanded_terms = tuple(
            term
            for term in dict.fromkeys((*terms, *expanded_terms, *intent_terms))
            if len(term) >= 3
        )[:32]
        if matched_entity_ids:
            candidate_channels.append("entity")
        if query.intent:
            intent_predicates = _intent_predicates(query.intent)
            if query.intent in intent_predicates:
                statement = statement.where(
                    func.lower(
                        func.regexp_replace(
                            func.trim(Claim.predicate), "[[:space:]]+", "_", "g"
                        )
                    ).in_(intent_predicates[query.intent])
                )
        if expanded_terms:
            field_expressions = [Claim.predicate, Claim.object_value, cast(Claim.object_data, String)]
            search_terms = tuple(dict.fromkeys((*expanded_terms, *phrases)))
            field_matches = tuple(
                and_(Claim.object_data.is_not(None), match)
                if index == 2
                else match
                for index, match in enumerate(
                    or_(*(_term_match(expression, term) for term in search_terms))
                    for expression in field_expressions
                )
            )
            source_terms = tuple(dict.fromkeys((*expanded_terms, *phrases)))
            source_match = _evidence_text_match(db, tenant_id, source_terms)
            text_candidate_sources = (statement, field_matches, source_match)
            candidate_channels.extend(("claim_text", "evidence_text"))
        elif not matched_entity_ids:
            return _empty_result(
                tenant_id,
                effective_valid_time,
                entity_matches,
                candidate_channels=tuple(candidate_channels),
                stage_durations_ms=tuple(stage_durations.items()),
            )

    if text_candidate_sources is not None:
        source_statement, field_matches, evidence_match = text_candidate_sources
        bound = settings.retrieval_candidate_limit + 1
        field_rows = [
            db.scalars(
                source_statement.where(match)
                .order_by(Claim.id)
                .limit(bound)
            ).all()
            for match in field_matches
        ]
        evidence_rows = db.scalars(
            source_statement.where(evidence_match)
            .order_by(Claim.id)
            .limit(bound)
        ).all()
        candidate_pool_truncated = (
            any(len(rows) > settings.retrieval_candidate_limit for rows in field_rows)
            or len(evidence_rows) > settings.retrieval_candidate_limit
        )
        candidate_by_id = {
            row.id: (row, None, None, -(bound + index))
            for index, row in enumerate(evidence_rows[:bound])
        }
        for field_index, rows in enumerate(field_rows):
            for row_index, row in enumerate(rows[:bound]):
                candidate_by_id[row.id] = (
                    row, None, None, -(field_index * bound + row_index)
                )
        candidate_rows = sorted(
            candidate_by_id.values(), key=lambda row: (-row[3], row[0].id)
        )[:bound]
    elif rank_expression is None:
        raw_rows = db.scalars(
            statement.order_by(Claim.id).limit(settings.retrieval_candidate_limit + 1)
        ).all()
        candidate_rows = [(row, None, None, 0.0) for row in raw_rows]
        candidate_pool_truncated = len(candidate_rows) > settings.retrieval_candidate_limit
    else:
        raw_rows = db.scalars(
            statement.order_by(rank_expression.desc(), Claim.id).limit(
                settings.retrieval_candidate_limit + 1
            )
        ).all()
        candidate_rows = [(row, None, None, 0.0) for row in raw_rows]
        candidate_pool_truncated = len(candidate_rows) > settings.retrieval_candidate_limit
    candidate_pool_truncated = candidate_pool_truncated or len(candidate_rows) > settings.retrieval_candidate_limit
    if request.entity_name is None and request.predicate is None:
        query = normalized_query
        if query.intent:
            intent_rows = [
                row
                for row in candidate_rows
                if _claim_matches_intent(row[0], row[2], query.intent)
            ]
            candidate_rows = intent_rows
        if matched_entity_ids and query.intent:
            candidate_rows = _retain_entity_or_episode_context(
                db, tenant_id, candidate_rows, matched_entity_ids, terms
            )
    stage_durations["candidate_search_and_ranking"] = round(
        (perf_counter() - candidate_started) * 1000, 3
    )
    if normalized_predicate is not None:
        candidate_rows = [
            row
            for row in candidate_rows
            if normalize_predicate(row[0].predicate) == normalized_predicate
        ]
    candidate_count = len(candidate_rows)
    temporal_started = perf_counter()
    temporal_rows, temporal_excluded_count = _apply_valid_time(
        [row[:3] for row in candidate_rows], request, effective_valid_time
    )
    stage_durations["temporal_evaluation"] = round(
        (perf_counter() - temporal_started) * 1000, 3
    )
    completeness.candidates_truncated = (
        len(temporal_rows) > request.limit or candidate_pool_truncated
    )
    initial_rows = temporal_rows[: request.limit]
    initial_claim_ids = [
        claim.id for claim, _subject_name, _object_name in initial_rows
    ]
    if not initial_claim_ids:
        return _empty_result(
            tenant_id,
            effective_valid_time,
            entity_matches,
            completeness=completeness,
            candidate_channels=tuple(candidate_channels),
            candidate_count=candidate_count,
            temporal_excluded_count=temporal_excluded_count,
            stage_durations_ms=tuple(stage_durations.items()),
        )

    conflict_started = perf_counter()
    conflict_cases = db.scalars(
        select(ConflictCase)
        .join(
            conflict_case_claims,
            and_(
                conflict_case_claims.c.conflict_case_id == ConflictCase.id,
                conflict_case_claims.c.tenant_id == tenant_id,
            ),
        )
        .where(
            ConflictCase.tenant_id == tenant_id,
            conflict_case_claims.c.claim_id.in_(initial_claim_ids),
        )
        .distinct()
        .order_by(ConflictCase.id)
        .limit(_MAX_RETRIEVED_CONFLICTS + 1)
    ).all()
    completeness.conflicts_truncated = len(conflict_cases) > _MAX_RETRIEVED_CONFLICTS
    conflict_cases = conflict_cases[:_MAX_RETRIEVED_CONFLICTS]
    conflict_ids = [case.id for case in conflict_cases]
    all_associations: dict[uuid.UUID, list[uuid.UUID]] = {
        conflict_id: [] for conflict_id in conflict_ids
    }
    if conflict_ids:
        ranked_associations = (
            select(
                conflict_case_claims.c.conflict_case_id.label("conflict_case_id"),
                conflict_case_claims.c.claim_id.label("claim_id"),
                func.row_number()
                .over(
                    partition_by=conflict_case_claims.c.conflict_case_id,
                    order_by=conflict_case_claims.c.claim_id,
                )
                .label("association_rank"),
            )
            .join(
                ConflictCase,
                and_(
                    ConflictCase.id == conflict_case_claims.c.conflict_case_id,
                    ConflictCase.tenant_id == tenant_id,
                ),
            )
            .where(
                conflict_case_claims.c.tenant_id == tenant_id,
                conflict_case_claims.c.conflict_case_id.in_(conflict_ids),
            )
            .subquery()
        )
        association_rows = db.execute(
            select(
                ranked_associations.c.conflict_case_id,
                ranked_associations.c.claim_id,
                ranked_associations.c.association_rank,
            )
            .where(
                ranked_associations.c.association_rank
                <= _MAX_ASSOCIATED_CLAIMS_PER_CONFLICT + 1,
            )
            .order_by(
                ranked_associations.c.conflict_case_id,
                ranked_associations.c.association_rank,
            )
        ).all()
        for conflict_id, associated_claim_id, association_rank in association_rows:
            if association_rank > _MAX_ASSOCIATED_CLAIMS_PER_CONFLICT:
                completeness.conflict_expansion_truncated = True
            else:
                all_associations[conflict_id].append(associated_claim_id)

    reconciliation_outcomes, audit_pair_claim_ids, audit_truncated, integrity_errors = (
        _load_reconciliation_outcomes(db, tenant_id, initial_claim_ids)
    )
    completeness.audit_pair_expansion_truncated = audit_truncated
    completeness.reconciliation_outcomes_truncated = audit_truncated
    completeness.integrity_errors_detected = integrity_errors
    stage_durations["conflict_and_audit_expansion"] = round(
        (perf_counter() - conflict_started) * 1000, 3
    )

    initial_claim_id_set = set(initial_claim_ids)
    associated_claim_ids = sorted(
        (
            {
                associated_claim_id
                for associated_ids in all_associations.values()
                for associated_claim_id in associated_ids
            }
            | set(audit_pair_claim_ids)
        )
        - initial_claim_id_set
    )
    available_expansion = max(0, _MAX_RETRIEVED_CLAIMS - len(initial_claim_ids))
    retained_expansion_ids = associated_claim_ids[:available_expansion]
    if len(retained_expansion_ids) < len(associated_claim_ids):
        completeness.claims_truncated = True
        if (
            set(audit_pair_claim_ids)
            - initial_claim_id_set
            - set(retained_expansion_ids)
        ):
            completeness.audit_pair_expansion_truncated = True
        if (
            set(associated_claim_ids)
            - set(audit_pair_claim_ids)
            - set(retained_expansion_ids)
        ):
            completeness.conflict_expansion_truncated = True
    retained_claim_ids = sorted(set(initial_claim_ids) | set(retained_expansion_ids))
    selected_rows = db.execute(
        select(Claim, subject_entity.name, object_entity.name)
        .join(
            subject_entity,
            and_(subject_entity.id == Claim.subject_entity_id, subject_entity.tenant_id == tenant_id),
        )
        .outerjoin(
            object_entity,
            and_(object_entity.id == Claim.object_entity_id, object_entity.tenant_id == tenant_id),
        )
        .where(Claim.tenant_id == tenant_id, Claim.id.in_(retained_claim_ids))
        .order_by(Claim.id)
    ).all() if retained_claim_ids else []
    fetched_expansion_ids = {
        claim.id for claim, _subject_name, _object_name in selected_rows
    }
    missing_expansion_ids = set(retained_expansion_ids) - fetched_expansion_ids
    if missing_expansion_ids:
        completeness.claims_truncated = True
        if missing_expansion_ids & set(audit_pair_claim_ids):
            completeness.audit_pair_expansion_truncated = True
        else:
            completeness.conflict_expansion_truncated = True
    claims = [
        RetrievedClaimDetails(
            claim_id=claim.id,
            subject_entity_id=claim.subject_entity_id,
            subject_text=claim.subject_text,
            subject_entity_name=subject_name,
            predicate=claim.predicate,
            object_value=claim.object_value,
            object_data=claim.object_data,
            object_entity_id=claim.object_entity_id,
            object_text=claim.object_text,
            object_entity_name=object_name,
            status=claim.status,
            confidence=(
                float(claim.confidence) if claim.confidence is not None else None
            ),
            valid_from=claim.valid_from,
            valid_to=claim.valid_to,
            scope=claim.scope,
            scope_normalization_version=claim.scope_normalization_version,
            scope_state=(
                "unknown"
                if claim.scope is None
                else "global"
                if not claim.scope
                else "scoped"
            ),
        )
        for claim, subject_name, object_name in selected_rows
    ]
    claim_ids = [claim.claim_id for claim in claims]
    evidence_started = perf_counter()
    evidence_rows = db.scalars(
        select(Evidence)
        .where(
            Evidence.tenant_id == tenant_id,
            Evidence.quote.is_not(None),
            Evidence.claim_id.in_(claim_ids),
        )
        .order_by(Evidence.claim_id, Evidence.id)
        .limit(_MAX_RETRIEVED_EVIDENCE + 1)
    ).all()
    if len(evidence_rows) > _MAX_RETRIEVED_EVIDENCE:
        completeness.evidence_truncated = True
        evidence_rows = evidence_rows[:_MAX_RETRIEVED_EVIDENCE]
    evidence = [
        EvidenceDetails(
            evidence_id=item.id,
            claim_id=item.claim_id,
            episode_id=item.episode_id,
            evidence_type=item.evidence_type,
            quote=item.quote,
            confidence=(
                float(item.confidence) if item.confidence is not None else None
            ),
        )
        for item in evidence_rows
    ]
    attribution_rows = db.scalars(
        select(ClaimEvidenceAttribution)
        .where(
            ClaimEvidenceAttribution.tenant_id == tenant_id,
            ClaimEvidenceAttribution.canonical_claim_id.in_(claim_ids),
            ClaimEvidenceAttribution.system_revision_to.is_(None),
        )
        .order_by(
            ClaimEvidenceAttribution.canonical_claim_id,
            ClaimEvidenceAttribution.evidence_id,
        )
        .limit(_MAX_RETRIEVED_EVIDENCE + 1)
    ).all()
    if len(attribution_rows) > _MAX_RETRIEVED_EVIDENCE:
        completeness.evidence_truncated = True
        attribution_rows = attribution_rows[:_MAX_RETRIEVED_EVIDENCE]
    attributed_evidence_ids = {item.evidence_id for item in attribution_rows}
    attributed_evidence = (
        db.scalars(
            select(Evidence)
            .where(
                Evidence.tenant_id == tenant_id,
                Evidence.id.in_(attributed_evidence_ids),
            )
            .order_by(Evidence.id)
        ).all()
        if attributed_evidence_ids
        else []
    )
    attributed_by_id = {item.id: item for item in attributed_evidence}
    attribution_details = []
    for link in attribution_rows:
        item = attributed_by_id.get(link.evidence_id)
        if item is None or item.claim_id != link.source_claim_id:
            completeness.integrity_errors_detected = True
            continue
        attribution_details.append(
            EvidenceDetails(
                evidence_id=item.id,
                claim_id=item.claim_id,
                canonical_claim_id=link.canonical_claim_id,
                episode_id=item.episode_id,
                evidence_type=item.evidence_type,
                quote=item.quote,
                confidence=(
                    float(item.confidence) if item.confidence is not None else None
                ),
            )
        )
    evidence_by_id = {item.evidence_id: item for item in evidence}
    for item in attribution_details:
        evidence_by_id[item.evidence_id] = item
    evidence = sorted(
        evidence_by_id.values(),
        key=lambda item: (item.canonical_claim_id or item.claim_id, item.evidence_id),
    )
    if len(evidence) > _MAX_RETRIEVED_EVIDENCE:
        completeness.evidence_truncated = True
        evidence = evidence[:_MAX_RETRIEVED_EVIDENCE]
    supported_claim_ids = {
        item.canonical_claim_id or item.claim_id
        for item in evidence
        if item.evidence_type == "supporting"
    }
    unsupported_claim_ids = [
        claim_id for claim_id in claim_ids if claim_id not in supported_claim_ids
    ]
    stage_durations["evidence_loading"] = round(
        (perf_counter() - evidence_started) * 1000, 3
    )

    decisions_by_conflict = _load_conflict_decisions(
        db, tenant_id, conflict_ids, completeness
    )
    conflicts = [
        ConflictDetails(
            conflict_id=case.id,
            conflict_type=case.conflict_type,
            status=case.status,
            severity=case.severity,
            description=case.description,
            claim_ids=all_associations[case.id][:100],
            decisions=decisions_by_conflict.get(case.id, []),
        )
        for case in conflict_cases
    ]

    return MemoryRetrievalResult(
        tenant_id=tenant_id,
        effective_valid_time=effective_valid_time,
        claims=claims,
        evidence=evidence,
        conflicts=conflicts,
        entity_matches=entity_matches,
        entity_ambiguous=False,
        unsupported_claim_ids=unsupported_claim_ids,
        reconciliation_outcomes=reconciliation_outcomes,
        completeness=completeness,
        candidate_channels=tuple(candidate_channels),
        candidate_count=candidate_count,
        temporal_excluded_count=temporal_excluded_count,
        stage_durations_ms=tuple(stage_durations.items()),
    )


def _apply_valid_time(
    rows, request: MemoryQueryRequest, effective_valid_time: datetime
):
    if request.as_of_valid_time is None:
        retained = [row for row in rows if row[0].status != "superseded"]
        return retained, len(rows) - len(retained)

    requested_time = request.as_of_valid_time
    retained = []
    excluded = 0
    for row in rows:
        claim = row[0]
        if claim.status == "superseded" and (
            claim.valid_from is None or claim.valid_to is None
        ):
            excluded += 1
            continue
        if claim.valid_from is not None and requested_time < claim.valid_from:
            excluded += 1
            continue
        if claim.valid_to is not None and requested_time >= claim.valid_to:
            excluded += 1
            continue
        retained.append(row)
    return retained, excluded


def _load_conflict_decisions(
    db: Session,
    tenant_id: uuid.UUID,
    conflict_ids: list[uuid.UUID],
    completeness: MemoryRetrievalCompleteness,
) -> dict[uuid.UUID, list[MemoryDecisionSummary]]:
    if not conflict_ids:
        return {}

    ranked = (
        select(
            MemoryDecision.id.label("decision_id"),
            MemoryDecision.conflict_case_id.label("conflict_id"),
            func.row_number()
            .over(
                partition_by=MemoryDecision.conflict_case_id,
                order_by=(MemoryDecision.created_at, MemoryDecision.id),
            )
            .label("decision_rank"),
        )
        .where(
            MemoryDecision.tenant_id == tenant_id,
            MemoryDecision.conflict_case_id.in_(conflict_ids),
        )
        .subquery()
    )
    rows = db.execute(
        select(MemoryDecision, ranked.c.conflict_id, ranked.c.decision_rank)
        .join(
            ranked,
            and_(
                ranked.c.decision_id == MemoryDecision.id,
                ranked.c.conflict_id == MemoryDecision.conflict_case_id,
            ),
        )
        .where(
            MemoryDecision.tenant_id == tenant_id,
            ranked.c.decision_rank <= _MAX_DECISIONS_PER_CONFLICT + 1,
        )
        .order_by(ranked.c.conflict_id, ranked.c.decision_rank)
    ).all()
    retained_rows = [
        (decision, conflict_id, rank)
        for decision, conflict_id, rank in rows
        if rank <= _MAX_DECISIONS_PER_CONFLICT
    ]
    decision_ids = [decision.id for decision, _conflict_id, _rank in retained_rows]
    decision_audit_events: dict[tuple[uuid.UUID, uuid.UUID], list[AuditEvent]] = {}
    if decision_ids:
        events = db.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.action == "conflict_decision_recorded",
                AuditEvent.resource_type == "conflict_case",
                AuditEvent.resource_id.in_(conflict_ids),
                AuditEvent.event_metadata["decision_id"].astext.in_(
                    [str(value) for value in decision_ids]
                ),
            )
            .order_by(AuditEvent.created_at, AuditEvent.id)
        ).all()
        for event in events:
            try:
                decision_id = uuid.UUID(str(event.event_metadata["decision_id"]))
                if event.resource_id is not None:
                    decision_audit_events.setdefault(
                        (decision_id, event.resource_id), []
                    ).append(event)
            except (KeyError, TypeError, ValueError):
                completeness.decisions_truncated = True
    grouped: dict[uuid.UUID, list[MemoryDecisionSummary]] = {
        conflict_id: [] for conflict_id in conflict_ids
    }
    for decision, conflict_id, rank in rows:
        if rank > _MAX_DECISIONS_PER_CONFLICT:
            completeness.decisions_truncated = True
            continue
        metadata = decision.decision_metadata or {}
        try:
            raw_evidence_ids = metadata.get("supporting_evidence_ids", [])
            raw_superseded_ids = metadata.get("superseded_claim_ids", [])
            evidence_ids = [uuid.UUID(str(value)) for value in raw_evidence_ids]
            superseded_ids = [uuid.UUID(str(value)) for value in raw_superseded_ids]
            status_after = metadata.get("case_status_after", "open")
            audit_events = decision_audit_events.get((decision.id, conflict_id), [])
            audit_event_id = (
                audit_events[0].id
                if len(audit_events) == 1
                and _decision_audit_matches(decision, audit_events[0])
                else None
            )
            grouped[conflict_id].append(
                MemoryDecisionSummary(
                    decision_id=decision.id,
                    audit_event_id=audit_event_id,
                    decision_type=decision.decision_type,
                    selected_claim_id=decision.selected_claim_id,
                    rationale=decision.rationale,
                    decision_method=decision.decision_method,
                    decided_by=decision.decided_by,
                    confidence=(
                        float(decision.confidence)
                        if decision.confidence is not None
                        else None
                    ),
                    evidence_ids=evidence_ids[:100],
                    superseded_claim_ids=superseded_ids[:100],
                    case_status_after=status_after,
                    decided_at=decision.decided_at,
                    created_at=decision.created_at,
                )
            )
            if (
                len(evidence_ids) > 100
                or len(superseded_ids) > 100
                or status_after not in {"open", "under_review", "resolved", "dismissed"}
            ):
                completeness.decisions_truncated = True
        except (TypeError, ValueError):
            completeness.decisions_truncated = True

    return grouped


def _decision_audit_matches(decision: MemoryDecision, event: AuditEvent) -> bool:
    metadata = decision.decision_metadata or {}
    event_metadata = event.event_metadata or {}
    expected_selected = (
        str(decision.selected_claim_id)
        if decision.selected_claim_id is not None
        else None
    )
    expected_evidence = metadata.get("supporting_evidence_ids", [])
    expected_superseded = metadata.get("superseded_claim_ids", [])
    return (
        event_metadata.get("decision_id") == str(decision.id)
        and event.actor == decision.decided_by
        and event_metadata.get("decision_type") == decision.decision_type
        and event_metadata.get("selected_claim_id") == expected_selected
        and event_metadata.get("supporting_evidence_ids") == expected_evidence
        and event_metadata.get("superseded_claim_ids") == expected_superseded
        and event_metadata.get("case_status_after") == metadata.get("case_status_after")
        and metadata.get("audit_event_id") == str(event.id)
        and event.actor == decision.decided_by
        and event.description == decision.rationale
    )


def _load_reconciliation_outcomes(
    db: Session, tenant_id: uuid.UUID, claim_ids: list[uuid.UUID]
) -> tuple[list[ReconciliationOutcomeSummary], list[uuid.UUID], bool, bool]:
    if not claim_ids:
        return [], [], False, False

    relevant_claim = or_(
        AuditEvent.resource_id.in_(claim_ids),
        *(
            AuditEvent.event_metadata["claim_ids"].contains([str(claim_id)])
            for claim_id in claim_ids
        ),
    )
    rows = db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == "claim_pair_reconciled",
            AuditEvent.resource_type == "claim_pair",
            AuditEvent.event_metadata["outcome"].astext.in_(
                _RELEVANT_RECONCILIATION_OUTCOMES
            ),
            relevant_claim,
        )
        .order_by(AuditEvent.created_at, AuditEvent.id)
        .limit(_MAX_RECONCILIATION_OUTCOMES + 1)
    ).all()
    truncated = len(rows) > _MAX_RECONCILIATION_OUTCOMES
    rows = rows[:_MAX_RECONCILIATION_OUTCOMES]

    summaries: list[ReconciliationOutcomeSummary] = []
    expansion_claim_ids: set[uuid.UUID] = set()
    integrity_errors = False
    parsed_events: list[
        tuple[AuditEvent, str, list[uuid.UUID], list[uuid.UUID], uuid.UUID | None]
    ] = []
    for event in rows:
        metadata = event.event_metadata
        try:
            if not isinstance(metadata, dict):
                raise TypeError("audit metadata must be an object")
            outcome = metadata["outcome"]
            raw_claim_ids = metadata.get("claim_ids")
            if not isinstance(raw_claim_ids, list) or len(raw_claim_ids) != 2:
                raise ValueError("reconciliation event must contain exactly two claims")
            event_claim_ids = [uuid.UUID(str(value)) for value in raw_claim_ids]
            if len(set(event_claim_ids)) != 2:
                raise ValueError("reconciliation pair must contain distinct claims")
            event_evidence_ids = [
                uuid.UUID(str(value)) for value in metadata.get("evidence_ids", [])
            ]
            raw_conflict_id = metadata.get("conflict_case_id")
            conflict_case_id = uuid.UUID(raw_conflict_id) if raw_conflict_id else None
            if event.resource_id != min(event_claim_ids):
                raise ValueError("reconciliation resource_id is not canonical")
            parsed_events.append(
                (event, outcome, event_claim_ids, event_evidence_ids, conflict_case_id)
            )
        except (KeyError, TypeError, ValueError):
            integrity_errors = True
            continue

    referenced_ids = sorted(
        {claim_id for _, _, ids, _, _ in parsed_events for claim_id in ids}
    )
    referenced_claims = (
        {
            claim.id: claim
            for claim in db.scalars(
                select(Claim).where(
                    Claim.tenant_id == tenant_id,
                    Claim.id.in_(referenced_ids),
                )
            ).all()
        }
        if referenced_ids
        else {}
    )
    for (
        event,
        outcome,
        event_claim_ids,
        event_evidence_ids,
        conflict_case_id,
    ) in parsed_events:
        pair = [referenced_claims.get(claim_id) for claim_id in event_claim_ids]
        if (
            any(claim is None for claim in pair)
            or pair[0].subject_entity_id != pair[1].subject_entity_id
            or normalize_predicate(pair[0].predicate)
            != normalize_predicate(pair[1].predicate)
        ):
            integrity_errors = True
            continue
        try:
            summaries.append(
                ReconciliationOutcomeSummary(
                    audit_event_id=event.id,
                    outcome=outcome,
                    claim_ids=event_claim_ids,
                    evidence_ids=event_evidence_ids,
                    reason=event.event_metadata.get("reason") or event.description,
                    object_comparison=event.event_metadata.get("object_comparison"),
                    temporal_comparison=event.event_metadata.get("temporal_comparison"),
                    conflict_case_id=conflict_case_id,
                    created_at=event.created_at,
                )
            )
        except (TypeError, ValueError):
            integrity_errors = True
            continue

        if outcome in {"unresolved", "incomparable", "conflict"}:
            expansion_claim_ids.update(event_claim_ids)

    return summaries, sorted(expansion_claim_ids), truncated, integrity_errors


def _resolve_query_entities(
    db: Session, tenant_id: uuid.UUID, query
) -> tuple[list[RetrievedEntityMatch], list[uuid.UUID], list[str], bool]:
    grams = entity_name_ngrams(query)
    normalized_to_spans: dict[str, list[tuple[int, int]]] = {}
    for phrase, start, end in grams:
        normalized_to_spans.setdefault(normalize_entity_name(phrase), []).append(
            (start, end)
        )
    normalized_names = sorted(normalized_to_spans)
    if not normalized_names:
        return [], [], [], False
    exact_entities = db.scalars(
        select(Entity).where(
            Entity.tenant_id == tenant_id,
            Entity.normalized_name.in_(normalized_names),
        ).order_by(Entity.normalized_name, Entity.entity_type, Entity.id)
    ).all()
    aliases = db.scalars(
        select(EntityAlias).where(
            EntityAlias.tenant_id == tenant_id,
            EntityAlias.normalized_alias.in_(normalized_names),
            EntityAlias.status == "verified",
        ).order_by(EntityAlias.normalized_alias, EntityAlias.id)
    ).all()
    exact_by_name: dict[str, list[Entity]] = {}
    for entity in exact_entities:
        exact_by_name.setdefault(entity.normalized_name, []).append(entity)
    aliases_by_name: dict[str, list[EntityAlias]] = {}
    for alias in aliases:
        aliases_by_name.setdefault(alias.normalized_alias, []).append(alias)
    alias_target_ids = {item.entity_id for item in aliases}
    alias_targets = db.scalars(
        select(Entity).where(
            Entity.tenant_id == tenant_id, Entity.id.in_(alias_target_ids)
        ).order_by(Entity.id)
    ).all() if alias_target_ids else []
    target_by_id = {item.id: item for item in alias_targets}
    resolved_by_name = {}
    for name in normalized_names:
        exact = exact_by_name.get(name, [])
        matching_aliases = aliases_by_name.get(name, [])
        choices = {item.id: item for item in exact}
        explicitly_linked = {}
        ambiguous_alias = False
        for alias in matching_aliases:
            target = target_by_id.get(alias.entity_id)
            if target is None:
                continue
            if exact and alias.source_entity_id not in {item.id for item in exact}:
                ambiguous_alias = True
                choices[target.id] = target
            else:
                choices[target.id] = target
                if alias.source_entity_id in {item.id for item in exact}:
                    explicitly_linked[alias.source_entity_id] = next(
                        item for item in exact if item.id == alias.source_entity_id
                    )
        if explicitly_linked and len(choices) == 1:
            resolved_by_name[name] = EntityResolution(
                "verified_alias", (next(iter(choices.values())),),
                tuple(item.id for item in matching_aliases),
                tuple(explicitly_linked.values()),
            )
        elif len(choices) > 1 or ambiguous_alias:
            resolved_by_name[name] = EntityResolution(
                "ambiguous", tuple(choices[key] for key in sorted(choices)),
                tuple(item.id for item in matching_aliases),
            )
        elif matching_aliases and choices:
            resolved_by_name[name] = EntityResolution(
                "verified_alias", tuple(choices.values()),
                tuple(item.id for item in matching_aliases),
            )
        elif exact:
            resolved_by_name[name] = EntityResolution("exact", tuple(exact))
        else:
            resolved_by_name[name] = EntityResolution("unresolved", ())
    entities = [
        entity
        for result in resolved_by_name.values()
        for entity in (*result.entities, *result.linked_entities)
    ]
    if not entities:
        return [], [], [], False

    found_names = {
        name for name, result in resolved_by_name.items()
        if result.entities or result.linked_entities
    }
    selected_names = set(found_names)
    # Prefer the longest exact entity phrase at each location, while retaining
    # independent mentions such as a person and their employer.
    for shorter_name in found_names:
        for short_start, short_end in normalized_to_spans[shorter_name]:
            for longer_name in found_names:
                if longer_name == shorter_name:
                    continue
                if any(
                    long_start <= short_start
                    and short_end <= long_end
                    and (long_end - long_start) > (short_end - short_start)
                    for long_start, long_end in normalized_to_spans[longer_name]
                ):
                    selected_names.discard(shorter_name)
                    break

    selected = [
        (name, item)
        for name in sorted(selected_names)
        for item in (*resolved_by_name[name].entities, *resolved_by_name[name].linked_entities)
    ]
    ambiguous = any(
        resolved_by_name[name].kind == "ambiguous"
        for name in selected_names
    )
    matches = [RetrievedEntityMatch(
        entity_id=item.id, name=item.name, entity_type=item.entity_type,
        resolution=("verified_alias" if resolved_by_name[name].kind == "verified_alias" else "exact"),
    ) for name, item in selected]
    return (
        matches,
        list(dict.fromkeys(item.id for _name, item in selected)),
        list(dict.fromkeys(item.name for _name, item in selected)),
        ambiguous,
    )


def _term_match(expression, term: str):
    pattern = f"%{_escape_like(term)}%"
    return expression.ilike(pattern, escape="\\")


def _evidence_text_match(db: Session, tenant_id: uuid.UUID, terms: tuple[str, ...]):
    return (
        Claim.id.in_(
            select(Evidence.claim_id)
        .where(
            Evidence.tenant_id == tenant_id,
            or_(
                *(
                    Evidence.quote.ilike(f"%{_escape_like(term)}%", escape="\\")
                    for term in terms
                )
            ),
        )
        )
    )


def _rank_candidates(
    db: Session,
    tenant_id: uuid.UUID,
    entity_ids: list[uuid.UUID],
    direct_terms: tuple[str, ...],
    expanded_terms: tuple[str, ...],
    field_expressions: list,
    intent_terms: tuple[str, ...],
    phrases: tuple[str, ...],
):
    score = case(
        (
            or_(
                Claim.subject_entity_id.in_(entity_ids),
                Claim.object_entity_id.in_(entity_ids),
            )
            if entity_ids
            else false(),
            5.0,
        ),
        else_=0.0,
    )
    for term in direct_terms:
        pattern = f"%{_escape_like(term)}%"
        field_match = or_(
            *(field.ilike(pattern, escape="\\") for field in field_expressions)
        )
        source_match = (
            select(Evidence.id)
            .where(
                Evidence.tenant_id == tenant_id,
                Evidence.claim_id == Claim.id,
                Evidence.quote.ilike(pattern, escape="\\"),
            )
            .exists()
        )
        score += case((field_match, 2.0), else_=0.0)
        score += case((source_match, 1.0), else_=0.0)
    for term in expanded_terms:
        if term in direct_terms:
            continue
        pattern = f"%{_escape_like(term)}%"
        field_match = or_(
            *(field.ilike(pattern, escape="\\") for field in field_expressions)
        )
        score += case((field_match, 0.35), else_=0.0)
    if intent_terms:
        intent_match = or_(
            *(
                field.ilike(f"%{_escape_like(term)}%", escape="\\")
                for field in field_expressions
                for term in intent_terms
            )
        )
        score += case((intent_match, 3.0), else_=0.0)
    for phrase in phrases:
        phrase_match = or_(
            *(
                field.ilike(f"%{_escape_like(phrase)}%", escape="\\")
                for field in field_expressions
            )
        )
        score += case((phrase_match, 2.5), else_=0.0)
    return score


def _claim_matches_intent(
    claim: Claim, object_name: str | None, intent: str
) -> bool:
    return _predicate_matches_intent(claim.predicate, intent)


def _predicate_matches_intent(predicate_value: str, intent: str) -> bool:
    predicate = normalize_predicate(predicate_value)
    families = _intent_predicates(intent)
    if intent in families:
        return predicate in families[intent]
    return True


def _intent_predicates(intent: str) -> dict[str, set[str]]:
    return {
        "technology": {"uses", "use", "uses_technology", "uses_tool", "uses_software", "uses_programming_language", "uses_framework", "uses_database", "uses_service", "uses_library", "depends_on"},
        "start_date": {"started_working_on_the_project_in", "project_started_in", "project_start_date", "started_on", "start_date", "began_on"},
        "team_size": {"collaborates_with", "works_with", "team_size", "has_team_size", "team_members", "has_member", "number_of_engineers"},
        "employment": {
            "works_at",
            "worked_at",
            "works_for",
            "worked_for",
            "employed_by",
            "employment",
        },
        "location": {"lives_in", "resides_in", "located_in"},
        "preference": {"prefers", "likes", "favorite", "favourite"},
    }


def _retain_entity_or_episode_context(
    db: Session,
    tenant_id: uuid.UUID,
    rows,
    entity_ids: list[uuid.UUID],
    query_terms: tuple[str, ...],
):
    """Keep direct entity facts or facts context-linked in a shared source episode."""
    direct = [
        row for row in rows
        if row[0].subject_entity_id in entity_ids or row[0].object_entity_id in entity_ids
    ]
    candidate_ids = {row[0].id for row in rows}
    if not candidate_ids:
        return direct
    candidate_evidence = db.execute(
        select(Evidence.claim_id, Evidence.episode_id).where(
            Evidence.tenant_id == tenant_id,
            Evidence.claim_id.in_(candidate_ids),
        )
    ).all()
    episodes_by_candidate: dict[uuid.UUID, set[uuid.UUID]] = {}
    for claim_id, episode_id in candidate_evidence:
        episodes_by_candidate.setdefault(claim_id, set()).add(episode_id)
    relevant_context = [term for term in query_terms if len(term) >= 4]
    bridge_claims = db.scalars(
        select(Claim).where(
            Claim.tenant_id == tenant_id,
            Claim.subject_entity_id.in_(entity_ids),
            Claim.status.notin_(("rejected", "merged", "retracted")),
        ).limit(200)
    ).all()
    bridge_ids = [
        claim.id for claim in bridge_claims
        if relevant_context and any(
            term in (claim.object_value or "").casefold()
            or term in (claim.object_text or "").casefold()
            for term in relevant_context
        )
    ]
    bridge_episodes = set(
        db.scalars(
            select(Evidence.episode_id).where(
                Evidence.tenant_id == tenant_id,
                Evidence.claim_id.in_(bridge_ids),
            )
        ).all()
    ) if bridge_ids else set()
    return [
        row for row in rows
        if row in direct
        or bool(episodes_by_candidate.get(row[0].id, set()) & bridge_episodes)
    ]


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _query_terms(query: str) -> list[str]:
    """Compatibility helper for historical retrieval's shared token channel."""
    return list(normalize_retrieval_query(query).expanded_terms)


def _empty_result(
    tenant_id: uuid.UUID,
    effective_valid_time: datetime,
    entity_matches: list[RetrievedEntityMatch],
    ambiguous: bool = False,
    completeness: MemoryRetrievalCompleteness | None = None,
    candidate_channels: tuple[str, ...] = (),
    candidate_count: int = 0,
    temporal_excluded_count: int = 0,
    stage_durations_ms: tuple[tuple[str, float], ...] = (),
) -> MemoryRetrievalResult:
    return MemoryRetrievalResult(
        tenant_id=tenant_id,
        effective_valid_time=effective_valid_time,
        claims=[],
        evidence=[],
        conflicts=[],
        entity_matches=entity_matches,
        entity_ambiguous=ambiguous,
        unsupported_claim_ids=[],
        reconciliation_outcomes=[],
        completeness=completeness or MemoryRetrievalCompleteness(),
        candidate_channels=candidate_channels,
        candidate_count=candidate_count,
        temporal_excluded_count=temporal_excluded_count,
        stage_durations_ms=stage_durations_ms,
    )
