import uuid
from datetime import UTC, datetime

from sqlalchemy import String, and_, case, cast, exists, false, func, or_, select, text
from sqlalchemy.orm import Session, aliased

from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity, EntityAliasVersion
from app.models.evidence import Evidence
from app.models.history import (
    ClaimVersion,
    ClaimVersionEvidence,
    ConflictCaseVersion,
    ConflictCaseVersionClaim,
    MemoryDecisionVersion,
    MemoryDecisionVersionEvidence,
    TenantHistoryClock,
    TenantHistoryEvent,
)
from app.models.merge import ClaimEvidenceAttribution, ClaimLineageEvent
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
from app.services.extraction_service import normalize_entity_name
from app.services.history_cutover_read import lock_tenant_history_cutover_for_read
from app.services.memory_retrieval_service import (
    MemoryRetrievalResult,
    _escape_like,
    _intent_predicates,
)
from app.services.reconciliation_policy import normalize_predicate
from app.services.retrieval_query import (
    entity_name_ngrams,
    normalize_retrieval_query,
    remove_entity_terms,
)
from app.services.versioning_service import _normalized_confidence, _snapshot_hash

_MAX_HISTORY_SCAN = 20_000
_MAX_CLAIMS = 500
_MAX_CASES = 50
_MAX_CASE_CLAIMS = 100
_MAX_OUTCOMES = 100
_MAX_DECISIONS = 100
_MAX_EVIDENCE = 5_000
_RELEVANT_OUTCOMES = {
    "unresolved",
    "incomparable",
    "conflict",
    "duplicate",
    "sequential_change",
    "scope_ambiguous",
    "coexist",
}


class HistoricalRevisionError(ValueError):
    pass


class HistoryCutoverUnavailable(HistoricalRevisionError):
    pass


def retrieve_historical_memories(
    db: Session,
    tenant_id: uuid.UUID,
    request: MemoryQueryRequest,
) -> MemoryRetrievalResult:
    """Read a tenant-wide version snapshot inside a REPEATABLE READ transaction."""
    if not db.in_transaction():
        raise RuntimeError(
            "Historical retrieval requires an active snapshot transaction"
        )
    isolation = db.scalar(text("SHOW transaction_isolation"))
    if isolation != "repeatable read":
        raise RuntimeError("Historical retrieval requires REPEATABLE READ isolation")

    # Hold a shared gate lock for this repeatable-read snapshot. Cutover cannot
    # transition to fenced until in-flight historical reads have completed.
    cutover_status = lock_tenant_history_cutover_for_read(db, tenant_id)
    if cutover_status is None:
        raise HistoryCutoverUnavailable("Tenant history gate is missing")
    if cutover_status != "active":
        raise HistoryCutoverUnavailable(
            "Historical reads are paused during tenant history baseline cutover"
        )

    revision, resolved_time = _resolve_revision(db, tenant_id, request)
    requested_valid_time = request.as_of_valid_time or datetime.now(UTC)
    completeness = MemoryRetrievalCompleteness()
    (
        versions,
        matches,
        ambiguous,
        candidate_count,
        temporal_excluded_count,
        candidate_channels,
    ) = _candidate_versions(
        db, tenant_id, request, revision, requested_valid_time, completeness
    )
    if ambiguous:
        return _result(
            tenant_id,
            requested_valid_time,
            [],
            [],
            [],
            matches,
            True,
            [],
            [],
            completeness,
            request.known_as_of,
            revision,
            resolved_time,
            candidate_count=candidate_count,
            temporal_excluded_count=temporal_excluded_count,
            candidate_channels=candidate_channels,
        )

    _detect_relevant_legacy_gaps(
        db,
        tenant_id,
        request,
        requested_valid_time,
        versions,
        completeness,
    )

    completeness.candidates_truncated |= len(versions) > request.limit
    initial_versions = versions[: request.limit]
    initial_ids = {version.claim_id for version in initial_versions}
    if not initial_ids:
        return _result(
            tenant_id,
            requested_valid_time,
            [],
            [],
            [],
            matches,
            False,
            [],
            [],
            completeness,
            request.known_as_of,
            revision,
            resolved_time,
            candidate_count=candidate_count,
            temporal_excluded_count=temporal_excluded_count,
            candidate_channels=candidate_channels,
        )

    case_versions, case_claim_ids = _visible_conflict_versions(
        db, tenant_id, initial_ids, revision, completeness
    )
    outcomes, audit_claim_ids = _visible_reconciliation_outcomes(
        db, tenant_id, initial_ids, revision, completeness
    )
    expansion_ids = sorted((case_claim_ids | audit_claim_ids) - initial_ids)
    all_claim_ids = set(initial_ids)
    all_claim_ids.update(expansion_ids[: max(0, _MAX_CLAIMS - len(initial_ids))])
    if len(all_claim_ids) < len(initial_ids) + len(expansion_ids):
        completeness.claims_truncated = True
        if (set(expansion_ids) - all_claim_ids) & audit_claim_ids:
            completeness.audit_pair_expansion_truncated = True
        if (set(expansion_ids) - all_claim_ids) & case_claim_ids:
            completeness.conflict_expansion_truncated = True

    selected_versions = _claim_versions_at(db, tenant_id, all_claim_ids, revision)
    version_by_claim = {version.claim_id: version for version in selected_versions}
    if set(all_claim_ids) - set(version_by_claim):
        completeness.historical_coverage_incomplete = True
    if len(selected_versions) > _MAX_CLAIMS:
        completeness.claims_truncated = True
        selected_versions = selected_versions[:_MAX_CLAIMS]
        version_by_claim = {version.claim_id: version for version in selected_versions}

    evidence, evidence_by_claim_version = _evidence_for_versions(
        db, tenant_id, selected_versions, revision, completeness
    )
    claims = [_claim_details(version) for version in selected_versions]
    unsupported = [
        claim.claim_id
        for claim in claims
        if not any(
            item.evidence_type == "supporting"
            for item in evidence_by_claim_version.get(claim.claim_id, [])
        )
    ]
    conflicts = _conflict_details(
        db,
        tenant_id,
        case_versions,
        revision,
        version_by_claim,
        completeness,
    )
    summaries = [
        summary
        for summary in outcomes
        if set(summary.claim_ids).issubset(version_by_claim)
    ]
    if len(summaries) != len(outcomes):
        completeness.historical_coverage_incomplete = True

    return _result(
        tenant_id,
        requested_valid_time,
        claims,
        evidence,
        conflicts,
        matches,
        False,
        unsupported,
        summaries,
        completeness,
        request.known_as_of,
        revision,
        resolved_time,
        candidate_count=candidate_count,
        temporal_excluded_count=temporal_excluded_count,
        candidate_channels=candidate_channels,
    )


def _resolve_revision(
    db: Session, tenant_id: uuid.UUID, request: MemoryQueryRequest
) -> tuple[int, datetime | None]:
    clock = db.get(TenantHistoryClock, tenant_id)
    current_revision = clock.revision if clock is not None else 0
    current_time = clock.effective_system_timestamp if clock is not None else None

    if request.known_as_of_revision is not None:
        revision = request.known_as_of_revision
        if revision > current_revision:
            raise HistoricalRevisionError(
                "known_as_of_revision is ahead of tenant history"
            )
        event = (
            db.get(TenantHistoryEvent, (tenant_id, revision)) if revision > 0 else None
        )
        if revision > 0 and event is None:
            raise HistoricalRevisionError(
                "known_as_of_revision does not exist for this tenant"
            )
        resolved_time = event.system_timestamp if event is not None else None
        if (
            request.known_as_of is not None
            and resolved_time is not None
            and resolved_time > request.known_as_of
        ):
            raise HistoricalRevisionError(
                "known_as_of_revision is later than known_as_of"
            )
        return revision, resolved_time

    if request.known_as_of is not None:
        event = db.scalar(
            select(TenantHistoryEvent)
            .where(
                TenantHistoryEvent.tenant_id == tenant_id,
                TenantHistoryEvent.system_timestamp <= request.known_as_of,
            )
            .order_by(TenantHistoryEvent.revision.desc())
            .limit(1)
        )
        return (
            (event.revision, event.system_timestamp) if event is not None else (0, None)
        )
    return current_revision, current_time


def _detect_relevant_legacy_gaps(
    db: Session,
    tenant_id: uuid.UUID,
    request: MemoryQueryRequest,
    valid_time: datetime,
    candidate_versions: list[ClaimVersion],
    completeness: MemoryRetrievalCompleteness,
) -> None:
    """Mark a snapshot incomplete only for legacy rows that can affect it.

    A tenant-wide legacy check made unrelated old records poison every query.
    This check instead looks for unversioned claims that match the same
    tenant, entity, predicate, scope, valid-time and conservative text filters,
    then checks legacy conflicts/decisions/audits linked to the resulting set.
    """
    legacy_claim_ids = _matching_unversioned_claim_ids(
        db, tenant_id, request, valid_time
    )
    if len(legacy_claim_ids) > _MAX_HISTORY_SCAN:
        completeness.candidates_truncated = True
        legacy_claim_ids = legacy_claim_ids[:_MAX_HISTORY_SCAN]
    if legacy_claim_ids:
        completeness.historical_coverage_incomplete = True

    relevant_claim_ids = {
        *(item.claim_id for item in candidate_versions),
        *legacy_claim_ids,
    }
    if not relevant_claim_ids:
        return

    missing_case_version = exists(
        select(ConflictCaseVersion.id).where(
            ConflictCaseVersion.tenant_id == ConflictCase.tenant_id,
            ConflictCaseVersion.conflict_case_id == ConflictCase.id,
        )
    )
    legacy_case_ids = set(
        db.scalars(
            select(ConflictCase.id)
            .join(
                conflict_case_claims,
                and_(
                    conflict_case_claims.c.tenant_id == ConflictCase.tenant_id,
                    conflict_case_claims.c.conflict_case_id == ConflictCase.id,
                ),
            )
            .where(
                ConflictCase.tenant_id == tenant_id,
                conflict_case_claims.c.claim_id.in_(relevant_claim_ids),
                ~missing_case_version,
            )
            .order_by(ConflictCase.id)
            .limit(_MAX_CASES + 1)
        ).all()
    )
    if legacy_case_ids:
        completeness.historical_coverage_incomplete = True
    if len(legacy_case_ids) > _MAX_CASES:
        completeness.conflicts_truncated = True

    if legacy_case_ids:
        missing_decision_version = exists(
            select(MemoryDecisionVersion.id).where(
                MemoryDecisionVersion.tenant_id == MemoryDecision.tenant_id,
                MemoryDecisionVersion.decision_id == MemoryDecision.id,
            )
        )
        has_unversioned_decision = db.scalar(
            select(MemoryDecision.id)
            .where(
                MemoryDecision.tenant_id == tenant_id,
                MemoryDecision.conflict_case_id.in_(legacy_case_ids),
                ~missing_decision_version,
            )
            .limit(1)
        )
        if has_unversioned_decision is not None:
            completeness.historical_coverage_incomplete = True

    legacy_pair_event = db.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.tenant_revision.is_(None),
            or_(
                AuditEvent.resource_id.in_(relevant_claim_ids),
                *(
                    AuditEvent.event_metadata["claim_ids"].contains([str(item)])
                    for item in relevant_claim_ids
                ),
            ),
        )
        .limit(1)
    )
    if legacy_pair_event is not None:
        completeness.historical_coverage_incomplete = True


def _matching_unversioned_claim_ids(
    db: Session,
    tenant_id: uuid.UUID,
    request: MemoryQueryRequest,
    valid_time: datetime,
) -> list[uuid.UUID]:
    has_version = exists(
        select(ClaimVersion.id).where(
            ClaimVersion.tenant_id == Claim.tenant_id,
            ClaimVersion.claim_id == Claim.id,
        )
    )
    statement = select(Claim.id).where(
        Claim.tenant_id == tenant_id,
        Claim.status.notin_(("rejected", "merged")),
        ~has_version,
    )

    if request.entity_name is not None:
        matching_entities = select(Entity.id).where(
            Entity.tenant_id == tenant_id,
            Entity.normalized_name == normalize_entity_name(request.entity_name),
            *([Entity.entity_type == request.entity_type] if request.entity_type else []),
        )
        statement = statement.where(
            or_(
                Claim.subject_entity_id.in_(matching_entities),
                Claim.object_entity_id.in_(matching_entities),
            )
        )

    if request.predicate is not None:
        statement = statement.where(
            func.lower(
                func.regexp_replace(
                    func.trim(Claim.predicate), "[[:space:]]+", "_", "g"
                )
            )
            == normalize_predicate(request.predicate)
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
                or_(Claim.scope.is_(None), Claim.scope == {}, and_(*compatible_dimensions))
            )

    if request.as_of_valid_time is not None:
        statement = statement.where(
            or_(Claim.valid_from.is_(None), Claim.valid_from <= valid_time),
            or_(Claim.valid_to.is_(None), Claim.valid_to > valid_time),
        )
        statement = statement.where(
            or_(
                Claim.status != "superseded",
                and_(Claim.valid_from.is_not(None), Claim.valid_to.is_not(None)),
            )
        )
    else:
        statement = statement.where(Claim.status != "superseded")

    if request.entity_name is None and request.predicate is None:
        query = normalize_retrieval_query(request.query)
        terms = tuple(
            term
            for term in dict.fromkeys(
                (*query.terms, *query.expanded_terms, *query.intent_terms)
            )
            if len(term) >= 3
        )[:32]
        if not terms:
            return []
        subject = aliased(Entity)
        object_entity = aliased(Entity)
        subject_entity_match = or_(
            *(
                subject.name.ilike(f"%{_escape_like(term)}%", escape="\\")
                for term in terms
            )
        )
        object_entity_match = or_(
            *(
                object_entity.name.ilike(f"%{_escape_like(term)}%", escape="\\")
                for term in terms
            )
        )
        evidence_match = exists(
            select(Evidence.id).where(
                Evidence.tenant_id == tenant_id,
                Evidence.claim_id == Claim.id,
                Evidence.quote.is_not(None),
                or_(
                    *(
                        Evidence.quote.ilike(
                            f"%{_escape_like(term)}%", escape="\\"
                        )
                        for term in terms
                    )
                ),
            )
        )
        text_match = or_(
            *(
                expression.ilike(f"%{_escape_like(term)}%", escape="\\")
                for expression in (
                    Claim.subject_text,
                    Claim.predicate,
                    Claim.object_value,
                    Claim.object_text,
                )
                for term in terms
            ),
            cast(Claim.object_data, String).ilike(
                "%" + "%".join(terms[:3]) + "%", escape="\\"
            ),
            evidence_match,
            select(subject.id)
            .where(
                subject.tenant_id == tenant_id,
                subject.id == Claim.subject_entity_id,
                subject_entity_match,
            )
            .exists(),
            select(object_entity.id)
            .where(
                object_entity.tenant_id == tenant_id,
                object_entity.id == Claim.object_entity_id,
                object_entity_match,
            )
            .exists(),
        )
        statement = statement.where(text_match)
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

    return list(
        db.scalars(statement.order_by(Claim.id).limit(_MAX_HISTORY_SCAN + 1)).all()
    )


def _candidate_versions(
    db: Session,
    tenant_id: uuid.UUID,
    request: MemoryQueryRequest,
    revision: int,
    valid_time: datetime,
    completeness: MemoryRetrievalCompleteness,
) -> tuple[
    list[ClaimVersion],
    list[RetrievedEntityMatch],
    bool,
    int,
    int,
    tuple[str, ...],
]:
    statement = select(ClaimVersion).where(
        ClaimVersion.tenant_id == tenant_id,
        ClaimVersion.system_revision_from <= revision,
        or_(
            ClaimVersion.system_revision_to.is_(None),
            ClaimVersion.system_revision_to > revision,
        ),
        ClaimVersion.status.notin_(("rejected", "merged")),
    )
    normalized_query = normalize_retrieval_query(request.query)
    if request.entity_name is not None:
        normalized_names = [normalize_entity_name(request.entity_name)]
        spans = {normalized_names[0]: [(0, len(normalized_names[0].split()))]}
    else:
        grams = entity_name_ngrams(normalized_query)
        spans: dict[str, list[tuple[int, int]]] = {}
        for phrase, start, end in grams:
            spans.setdefault(normalize_entity_name(phrase), []).append((start, end))
        normalized_names = sorted(spans)

    entity_matches, matched_entity_ids, matched_entity_names, ambiguous = (
        _resolve_historical_entities(
            db, tenant_id, revision, normalized_names, spans, request.entity_type
        )
    )
    candidate_channels: list[str] = []
    if ambiguous:
        return [], entity_matches, True, 0, 0, ("entity_resolution",)
    if request.entity_name is not None:
        candidate_channels.append("entity_filter")
        if not matched_entity_ids:
            return [], entity_matches, False, 0, 0, tuple(candidate_channels)
        statement = statement.where(
            or_(
                ClaimVersion.subject_entity_id.in_(matched_entity_ids),
                ClaimVersion.object_entity_id.in_(matched_entity_ids),
            )
        )
    elif matched_entity_ids:
        candidate_channels.append("entity")

    if request.scope is not None:
        if not request.scope:
            statement = statement.where(
                or_(ClaimVersion.scope.is_(None), ClaimVersion.scope == {})
            )
        else:
            compatible_dimensions = [
                or_(
                    ClaimVersion.scope.op("?")(dimension) == false(),
                    ClaimVersion.scope.contains({dimension: value}),
                )
                for dimension, value in request.scope.items()
            ]
            statement = statement.where(
                or_(
                    ClaimVersion.scope.is_(None),
                    ClaimVersion.scope == {},
                    and_(*compatible_dimensions),
                )
            )

    if request.predicate is not None:
        normalized_predicate = normalize_predicate(request.predicate)
        statement = statement.where(
            func.lower(
                func.regexp_replace(
                    func.trim(ClaimVersion.predicate), "[[:space:]]+", "_", "g"
                )
            )
            == normalized_predicate
        )
        candidate_channels.append("predicate_filter")

    natural_query = request.entity_name is None and request.predicate is None
    if natural_query:
        direct_terms = tuple(
            term
            for term in remove_entity_terms(normalized_query.terms, matched_entity_names)
            if len(term) >= 3
        )[:16]
        expanded_terms = tuple(
            term
            for term in remove_entity_terms(
                (*normalized_query.expanded_terms, *normalized_query.intent_terms),
                matched_entity_names,
            )
            if len(term) >= 3
        )[:24]
        phrases = tuple(
            phrase
            for phrase in normalized_query.phrases
            if phrase
            and not any(
                phrase == entity_name or phrase in entity_name
                for entity_name in matched_entity_names
            )
        )[:8]
        search_terms = tuple(dict.fromkeys((*direct_terms, *expanded_terms, *phrases)))
        if not search_terms:
            return [], entity_matches, False, 0, 0, tuple(candidate_channels)

        fields = (
            ClaimVersion.subject_entity_name,
            ClaimVersion.subject_text,
            ClaimVersion.predicate,
            ClaimVersion.object_value,
            ClaimVersion.object_text,
            ClaimVersion.object_entity_name,
            cast(ClaimVersion.object_data, String),
        )
        quote_match = or_(
            *(
                Evidence.quote.ilike(f"%{_escape_like(term)}%", escape="\\")
                for term in search_terms
            )
        )
        source_match = (
            select(ClaimVersionEvidence.id)
            .join(
                Evidence,
                and_(
                    Evidence.id == ClaimVersionEvidence.evidence_id,
                    Evidence.tenant_id == tenant_id,
                ),
            )
            .where(
                ClaimVersionEvidence.tenant_id == tenant_id,
                ClaimVersionEvidence.claim_version_id == ClaimVersion.id,
                Evidence.tenant_id == tenant_id,
                Evidence.quote.is_not(None),
                quote_match,
            )
            .exists()
        )
        field_match = or_(
            *(
                field.ilike(f"%{_escape_like(term)}%", escape="\\")
                for field in fields
                for term in search_terms
            )
        )
        statement = statement.where(or_(field_match, source_match))
        if normalized_query.intent:
            intent_predicates = _intent_predicates(normalized_query.intent)
            if normalized_query.intent in intent_predicates:
                statement = statement.where(
                    func.lower(
                        func.regexp_replace(
                            func.trim(ClaimVersion.predicate),
                            "[[:space:]]+",
                            "_",
                            "g",
                        )
                    ).in_(intent_predicates[normalized_query.intent])
                )
            candidate_channels.append("intent")
        rank = case((field_match, 2.0), else_=0.0) + case(
            (source_match, 1.0), else_=0.0
        )
        raw_versions = list(
            db.scalars(
                statement.order_by(rank.desc(), ClaimVersion.claim_id).limit(
                    _MAX_HISTORY_SCAN + 1
                )
            ).all()
        )
        candidate_channels.extend(("claim_text", "evidence_text"))
        if matched_entity_ids and normalized_query.intent:
            context_terms = tuple(term for term in direct_terms if len(term) >= 4)
            raw_versions = _retain_historical_entity_context(
                db,
                tenant_id,
                revision,
                raw_versions,
                matched_entity_ids,
                context_terms,
                completeness,
            )
            candidate_channels.append("entity_context")
    else:
        raw_versions = list(
            db.scalars(
                statement.order_by(ClaimVersion.claim_id).limit(_MAX_HISTORY_SCAN + 1)
            ).all()
        )
        if request.entity_name is not None:
            candidate_channels.append("entity")

    if len(raw_versions) > _MAX_HISTORY_SCAN:
        completeness.candidates_truncated = True
        raw_versions = raw_versions[:_MAX_HISTORY_SCAN]
    candidate_count = len(raw_versions)
    eligible_versions = [
        item for item in raw_versions if _version_is_valid_at(item, request, valid_time)
    ]
    temporal_excluded_count = candidate_count - len(eligible_versions)
    return (
        eligible_versions,
        entity_matches,
        False,
        candidate_count,
        temporal_excluded_count,
        tuple(dict.fromkeys(candidate_channels)),
    )


def _resolve_historical_entities(
    db: Session,
    tenant_id: uuid.UUID,
    revision: int,
    normalized_names: list[str],
    spans: dict[str, list[tuple[int, int]]],
    entity_type: str | None,
) -> tuple[list[RetrievedEntityMatch], list[uuid.UUID], list[str], bool]:
    if not normalized_names:
        return [], [], [], False
    exact_entities = db.scalars(
        select(Entity)
        .where(
            Entity.tenant_id == tenant_id,
            Entity.normalized_name.in_(normalized_names),
            *([Entity.entity_type == entity_type] if entity_type else []),
        )
        .order_by(Entity.normalized_name, Entity.entity_type, Entity.id)
        .limit(201)
    ).all()
    aliases = db.scalars(
        select(EntityAliasVersion)
        .where(
            EntityAliasVersion.tenant_id == tenant_id,
            EntityAliasVersion.normalized_alias.in_(normalized_names),
            EntityAliasVersion.status == "verified",
            EntityAliasVersion.system_revision_from <= revision,
            or_(
                EntityAliasVersion.system_revision_to.is_(None),
                EntityAliasVersion.system_revision_to > revision,
            ),
            *(
                [EntityAliasVersion.entity_type == entity_type]
                if entity_type
                else []
            ),
        )
        .order_by(EntityAliasVersion.normalized_alias, EntityAliasVersion.id)
        .limit(201)
    ).all()
    exact_by_name: dict[str, list[Entity]] = {}
    for entity in exact_entities:
        exact_by_name.setdefault(entity.normalized_name, []).append(entity)
    aliases_by_name: dict[str, list[EntityAliasVersion]] = {}
    for alias in aliases:
        aliases_by_name.setdefault(alias.normalized_alias, []).append(alias)

    resolved: dict[str, tuple[set[uuid.UUID], str]] = {}
    ambiguous_names: set[str] = set()
    for normalized in normalized_names:
        exact = exact_by_name.get(normalized, [])
        matching_aliases = aliases_by_name.get(normalized, [])
        exact_ids = {item.id for item in exact}
        target_ids = {item.entity_id for item in matching_aliases}
        source_ids = {
            item.source_entity_id
            for item in matching_aliases
            if item.source_entity_id is not None
        }
        explicitly_linked = source_ids & exact_ids
        choices = exact_ids | target_ids | source_ids
        if matching_aliases and explicitly_linked and len(target_ids) == 1:
            resolved[normalized] = (target_ids | explicitly_linked, "verified_alias")
        elif matching_aliases and exact and source_ids and not explicitly_linked:
            ambiguous_names.add(normalized)
        elif matching_aliases and len(target_ids) == 1 and not exact:
            resolved[normalized] = (target_ids, "verified_alias")
        elif len(choices) > 1:
            ambiguous_names.add(normalized)
        elif matching_aliases and target_ids:
            resolved[normalized] = (target_ids, "verified_alias")
        elif exact:
            resolved[normalized] = (exact_ids, "exact")

    selected_names = set(resolved) | ambiguous_names
    for shorter_name in tuple(selected_names):
        short_spans = spans.get(shorter_name, [])
        for longer_name in selected_names:
            if shorter_name == longer_name:
                continue
            if any(
                long_start <= short_start
                and short_end <= long_end
                and long_end - long_start > short_end - short_start
                for short_start, short_end in short_spans
                for long_start, long_end in spans.get(longer_name, [])
            ):
                selected_names.discard(shorter_name)
                break
    ambiguous_names &= selected_names
    selected_ids = {
        identifier
        for name in selected_names
        for identifier in resolved.get(name, (set(), ""))[0]
    }
    entities_by_id = (
        {
            item.id: item
            for item in db.scalars(
                select(Entity)
                .where(Entity.tenant_id == tenant_id, Entity.id.in_(selected_ids))
                .order_by(Entity.id)
            ).all()
        }
        if selected_ids
        else {}
    )
    resolution_by_id = {
        identifier: resolution
        for name in selected_names
        for identifier in resolved.get(name, (set(), ""))[0]
        for resolution in (resolved[name][1],)
    }
    matches = [
        RetrievedEntityMatch(
            entity_id=identifier,
            name=entities_by_id[identifier].name,
            entity_type=entities_by_id[identifier].entity_type,
            resolution=resolution_by_id[identifier],
        )
        for identifier in sorted(entities_by_id)
    ]
    return (
        matches,
        sorted(selected_ids),
        [entities_by_id[item].name for item in sorted(selected_ids)],
        bool(ambiguous_names),
    )


def _version_is_valid_at(
    version: ClaimVersion,
    request: MemoryQueryRequest,
    valid_time: datetime,
) -> bool:
    if request.as_of_valid_time is None:
        return version.status != "superseded"
    if version.status == "superseded" and (
        version.valid_from_state != "known" or version.valid_to_state != "known"
    ):
        return False
    if version.valid_from_state == "known" and version.valid_from > valid_time:
        return False
    return not (
        version.valid_to_state == "known" and version.valid_to <= valid_time
    )


def _retain_historical_entity_context(
    db: Session,
    tenant_id: uuid.UUID,
    revision: int,
    candidates: list[ClaimVersion],
    entity_ids: list[uuid.UUID],
    context_terms: tuple[str, ...],
    completeness: MemoryRetrievalCompleteness,
) -> list[ClaimVersion]:
    if not candidates:
        return []
    direct = [
        item
        for item in candidates
        if item.subject_entity_id in entity_ids or item.object_entity_id in entity_ids
    ]
    if not context_terms:
        return direct
    context_predicates = [
        expression.ilike(f"%{_escape_like(term)}%", escape="\\")
        for term in context_terms
        for expression in (ClaimVersion.object_value, ClaimVersion.object_text)
    ]
    bridge_rows = db.scalars(
        select(ClaimVersion)
        .where(
            ClaimVersion.tenant_id == tenant_id,
            ClaimVersion.system_revision_from <= revision,
            or_(
                ClaimVersion.system_revision_to.is_(None),
                ClaimVersion.system_revision_to > revision,
            ),
            ClaimVersion.subject_entity_id.in_(entity_ids),
            ClaimVersion.status.notin_(("rejected", "merged", "retracted")),
            or_(*context_predicates),
        )
        .order_by(ClaimVersion.claim_id)
        .limit(201)
    ).all()
    if len(bridge_rows) > 200:
        completeness.candidates_truncated = True
        bridge_rows = bridge_rows[:200]
    bridge_version_ids = [item.id for item in bridge_rows]
    candidate_version_ids = [item.id for item in candidates]
    bridge_episodes: set[uuid.UUID] = set()
    candidate_episodes: dict[uuid.UUID, set[uuid.UUID]] = {}
    if bridge_version_ids or candidate_version_ids:
        episode_rows = db.execute(
            select(ClaimVersionEvidence.claim_version_id, Evidence.episode_id)
            .join(
                Evidence,
                and_(
                    Evidence.tenant_id == tenant_id,
                    Evidence.id == ClaimVersionEvidence.evidence_id,
                ),
            )
            .where(
                ClaimVersionEvidence.tenant_id == tenant_id,
                ClaimVersionEvidence.claim_version_id.in_(
                    bridge_version_ids + candidate_version_ids
                ),
                Evidence.tenant_id == tenant_id,
            )
            .order_by(ClaimVersionEvidence.claim_version_id, Evidence.episode_id)
        ).all()
        bridge_id_set = set(bridge_version_ids)
        for version_id, episode_id in episode_rows:
            if version_id in bridge_id_set:
                bridge_episodes.add(episode_id)
            else:
                candidate_episodes.setdefault(version_id, set()).add(episode_id)
    return [
        item
        for item in candidates
        if item in direct
        or bool(candidate_episodes.get(item.id, set()) & bridge_episodes)
    ]
def _visible_conflict_versions(db, tenant_id, claim_ids, revision, completeness):
    if not claim_ids:
        return [], set()
    rows = db.scalars(
        select(ConflictCaseVersion)
        .join(
            ConflictCaseVersionClaim,
            and_(
                ConflictCaseVersionClaim.tenant_id == tenant_id,
                ConflictCaseVersionClaim.conflict_case_version_id
                == ConflictCaseVersion.id,
            ),
        )
        .where(
            ConflictCaseVersion.tenant_id == tenant_id,
            ConflictCaseVersion.system_revision_from <= revision,
            or_(
                ConflictCaseVersion.system_revision_to.is_(None),
                ConflictCaseVersion.system_revision_to > revision,
            ),
            ConflictCaseVersionClaim.claim_id.in_(claim_ids),
        )
        .distinct()
        .order_by(ConflictCaseVersion.conflict_case_id, ConflictCaseVersion.id)
        .limit(_MAX_CASES + 1)
    ).all()
    if len(rows) > _MAX_CASES:
        completeness.conflicts_truncated = True
        rows = rows[:_MAX_CASES]
    selected_ids = {row.id for row in rows}
    ranked_associations = (
        select(
            ConflictCaseVersionClaim.conflict_case_version_id.label("version_id"),
            ConflictCaseVersionClaim.claim_id.label("claim_id"),
            func.row_number()
            .over(
                partition_by=ConflictCaseVersionClaim.conflict_case_version_id,
                order_by=ConflictCaseVersionClaim.claim_id,
            )
            .label("association_rank"),
        )
        .where(
            ConflictCaseVersionClaim.tenant_id == tenant_id,
            ConflictCaseVersionClaim.conflict_case_version_id.in_(selected_ids),
        )
        .subquery()
    )
    association_rows = (
        db.execute(
            select(ranked_associations.c.version_id, ranked_associations.c.claim_id)
            .where(ranked_associations.c.association_rank <= _MAX_CASE_CLAIMS + 1)
            .order_by(ranked_associations.c.version_id, ranked_associations.c.claim_id)
        ).all()
        if selected_ids
        else []
    )
    per_case: dict[uuid.UUID, list[uuid.UUID]] = {}
    for version_id, claim_id in association_rows:
        per_case.setdefault(version_id, []).append(claim_id)
    for version in rows:
        linked_ids = per_case.get(version.id, [])
        try:
            [uuid.UUID(value) for value in version.associated_claim_ids]
        except (TypeError, ValueError):
            completeness.integrity_errors_detected = True
        if len(linked_ids) > _MAX_CASE_CLAIMS:
            completeness.conflict_expansion_truncated = True
    all_claim_ids = {
        claim_id
        for version_id, ids in per_case.items()
        if version_id in selected_ids
        for claim_id in ids[:_MAX_CASE_CLAIMS]
    }
    return rows, all_claim_ids


def _visible_reconciliation_outcomes(db, tenant_id, claim_ids, revision, completeness):
    if not claim_ids:
        return [], set()
    relevant = or_(
        AuditEvent.resource_id.in_(claim_ids),
        *(
            AuditEvent.event_metadata["claim_ids"].contains([str(item)])
            for item in claim_ids
        ),
    )
    events = db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.tenant_revision.is_not(None),
            AuditEvent.tenant_revision <= revision,
            AuditEvent.action == "claim_pair_reconciled",
            AuditEvent.resource_type == "claim_pair",
            relevant,
        )
        .order_by(AuditEvent.tenant_revision, AuditEvent.id)
        .limit(_MAX_OUTCOMES + 1)
    ).all()
    if len(events) > _MAX_OUTCOMES:
        completeness.reconciliation_outcomes_truncated = True
        events = events[:_MAX_OUTCOMES]
    outcomes = []
    pairs = set()
    for event in events:
        metadata = event.event_metadata
        try:
            if not isinstance(metadata, dict):
                raise TypeError("audit metadata is not an object")
            outcome = metadata["outcome"]
            pair = [uuid.UUID(value) for value in metadata["claim_ids"]]
            evidence_ids = [
                uuid.UUID(value) for value in metadata.get("evidence_ids", [])
            ]
            if (
                len(pair) != 2
                or pair[0] == pair[1]
                or outcome not in _RELEVANT_OUTCOMES
            ):
                raise ValueError
            if event.resource_id != min(pair):
                raise ValueError
            outcomes.append(
                ReconciliationOutcomeSummary(
                    audit_event_id=event.id,
                    outcome=outcome,
                    claim_ids=pair,
                    evidence_ids=evidence_ids,
                    tenant_revision=event.tenant_revision,
                    reason=metadata.get("reason") or event.description,
                    object_comparison=metadata.get("object_comparison"),
                    temporal_comparison=metadata.get("temporal_comparison"),
                    conflict_case_id=(
                        uuid.UUID(metadata["conflict_case_id"])
                        if metadata.get("conflict_case_id")
                        else None
                    ),
                    created_at=event.created_at,
                )
            )
            pairs.update(pair)
        except (KeyError, TypeError, ValueError):
            completeness.integrity_errors_detected = True
    return outcomes, pairs


def _claim_versions_at(db, tenant_id, claim_ids, revision):
    if not claim_ids:
        return []
    return db.scalars(
        select(ClaimVersion)
        .where(
            ClaimVersion.tenant_id == tenant_id,
            ClaimVersion.claim_id.in_(claim_ids),
            ClaimVersion.system_revision_from <= revision,
            or_(
                ClaimVersion.system_revision_to.is_(None),
                ClaimVersion.system_revision_to > revision,
            ),
        )
        .order_by(ClaimVersion.claim_id)
    ).all()


def _evidence_for_versions(db, tenant_id, versions, revision, completeness):
    version_ids = {item.id for item in versions}
    links = (
        db.execute(
            select(
                ClaimVersionEvidence.claim_version_id,
                ClaimVersionEvidence.claim_id,
                ClaimVersionEvidence.evidence_id,
            )
            .where(
                ClaimVersionEvidence.tenant_id == tenant_id,
                ClaimVersionEvidence.claim_version_id.in_(version_ids),
            )
            .order_by(
                ClaimVersionEvidence.claim_version_id, ClaimVersionEvidence.evidence_id
            )
        ).all()
        if version_ids
        else []
    )
    attribution_rows = (
        db.scalars(
            select(ClaimEvidenceAttribution)
            .where(
                ClaimEvidenceAttribution.tenant_id == tenant_id,
                ClaimEvidenceAttribution.canonical_claim_id.in_(
                    [item.claim_id for item in versions]
                ),
                ClaimEvidenceAttribution.system_revision_from <= revision,
                or_(
                    ClaimEvidenceAttribution.system_revision_to.is_(None),
                    ClaimEvidenceAttribution.system_revision_to > revision,
                ),
            )
            .order_by(
                ClaimEvidenceAttribution.canonical_claim_id,
                ClaimEvidenceAttribution.evidence_id,
            )
            .limit(_MAX_EVIDENCE + 1)
        ).all()
        if versions
        else []
    )
    if len(attribution_rows) > _MAX_EVIDENCE:
        completeness.evidence_truncated = True
        attribution_rows = attribution_rows[:_MAX_EVIDENCE]
    evidence_ids = {row.evidence_id for row in links} | {
        row.evidence_id for row in attribution_rows
    }
    items = (
        db.scalars(
            select(Evidence)
            .where(Evidence.tenant_id == tenant_id, Evidence.id.in_(evidence_ids))
            .order_by(Evidence.claim_id, Evidence.id)
        ).all()
        if evidence_ids
        else []
    )
    item_by_id = {item.id: item for item in items}
    if evidence_ids - set(item_by_id):
        completeness.integrity_errors_detected = True
    evidence_by_version: dict[uuid.UUID, list[EvidenceDetails]] = {}
    for link in links:
        item = item_by_id.get(link.evidence_id)
        if item is None or item.claim_id != link.claim_id:
            completeness.integrity_errors_detected = True
            continue
        evidence_by_version.setdefault(link.claim_version_id, []).append(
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
        )
    source_claim_ids = {row.source_claim_id for row in attribution_rows}
    source_versions = (
        db.scalars(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == tenant_id,
                ClaimVersion.claim_id.in_(source_claim_ids),
                ClaimVersion.system_revision_from <= revision,
                or_(
                    ClaimVersion.system_revision_to.is_(None),
                    ClaimVersion.system_revision_to > revision,
                ),
            )
        ).all()
        if source_claim_ids
        else []
    )
    source_version_by_claim = {item.claim_id: item for item in source_versions}
    source_version_ids = [item.id for item in source_versions]
    source_evidence_links = (
        db.execute(
            select(
                ClaimVersionEvidence.claim_version_id, ClaimVersionEvidence.evidence_id
            ).where(
                ClaimVersionEvidence.tenant_id == tenant_id,
                ClaimVersionEvidence.claim_version_id.in_(source_version_ids),
            )
        ).all()
        if source_version_ids
        else []
    )
    source_evidence_pairs = set(source_evidence_links)
    lineage_rows = (
        db.scalars(
            select(ClaimLineageEvent).where(
                ClaimLineageEvent.tenant_id == tenant_id,
                ClaimLineageEvent.source_claim_id.in_(source_claim_ids),
                ClaimLineageEvent.tenant_revision <= revision,
            )
        ).all()
        if source_claim_ids
        else []
    )
    merge_lineages = {
        (item.merge_operation_id, item.source_claim_id, item.canonical_claim_id)
        for item in lineage_rows
        if item.action == "merged_into"
    }
    reversed_lineages = {
        (item.merge_operation_id, item.source_claim_id, item.canonical_claim_id)
        for item in lineage_rows
        if item.action == "merge_reversed"
    }
    attributed_details: list[EvidenceDetails] = []
    for link in attribution_rows:
        source_version = source_version_by_claim.get(link.source_claim_id)
        item = item_by_id.get(link.evidence_id)
        lineage_key = (
            link.merge_operation_id,
            link.source_claim_id,
            link.canonical_claim_id,
        )
        if (
            source_version is None
            or source_version.status != "merged"
            or item is None
            or item.claim_id != link.source_claim_id
            or (source_version.id, link.evidence_id) not in source_evidence_pairs
            or lineage_key not in merge_lineages
            or lineage_key in reversed_lineages
        ):
            completeness.integrity_errors_detected = True
            continue
        attributed_details.append(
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
    evidence_ids_by_version: dict[uuid.UUID, list[uuid.UUID]] = {}
    for link in links:
        evidence_ids_by_version.setdefault(link.claim_version_id, []).append(
            link.evidence_id
        )
    for version in versions:
        snapshot_payload = {
            "claim_id": str(version.claim_id),
            "tenant_id": str(version.tenant_id),
            "version_no": version.version_no,
            "tenant_revision": version.system_revision_from,
            "system_valid_from": version.system_valid_from,
            "operation_id": str(version.change_operation_id),
            "subject_entity_id": str(version.subject_entity_id),
            "subject_entity_name": version.subject_entity_name,
            "subject_entity_type": version.subject_entity_type,
            "subject_normalized_name": version.subject_normalized_name,
            "predicate": version.predicate,
            "object_entity_id": str(version.object_entity_id)
            if version.object_entity_id
            else None,
            "object_entity_name": version.object_entity_name,
            "object_entity_type": version.object_entity_type,
            "object_normalized_name": version.object_normalized_name,
            "object_value": version.object_value,
            "object_data": version.object_data,
            "status": version.status,
            "confidence": _normalized_confidence(version.confidence),
            "valid_from_state": version.valid_from_state,
            "valid_from": version.valid_from,
            "valid_to_state": version.valid_to_state,
            "valid_to": version.valid_to,
            "scope": version.scope,
            "scope_normalization_version": version.scope_normalization_version,
            "evidence_ids": [
                str(item) for item in evidence_ids_by_version.get(version.id, [])
            ],
        }
        if version.subject_text is not None or version.object_text is not None:
            snapshot_payload["subject_text"] = version.subject_text
            snapshot_payload["object_text"] = version.object_text
        if not _snapshot_hash_matches(
            version.snapshot_hash,
            snapshot_payload,
        ):
            completeness.integrity_errors_detected = True
    merged_claim_ids = {item.claim_id for item in versions if item.status == "merged"}
    all_evidence_by_id = {
        item.evidence_id: item
        for version in versions
        if version.claim_id not in merged_claim_ids
        for item in evidence_by_version.get(version.id, [])
    }
    all_evidence_by_id.update({item.evidence_id: item for item in attributed_details})
    all_evidence = sorted(
        all_evidence_by_id.values(),
        key=lambda item: (
            item.canonical_claim_id or item.claim_id,
            item.evidence_id,
        ),
    )
    if len(all_evidence) > _MAX_EVIDENCE:
        completeness.evidence_truncated = True
        all_evidence = all_evidence[:_MAX_EVIDENCE]
    # Return evidence grouped by claim id for the answer-policy support check.
    by_claim = {}
    for version in versions:
        by_claim[version.claim_id] = evidence_by_version.get(version.id, [])
    for item in attributed_details:
        by_claim.setdefault(item.canonical_claim_id, []).append(item)
    return all_evidence, by_claim


def _conflict_details(
    db, tenant_id, case_versions, revision, claim_versions, completeness
):
    if not case_versions:
        return []
    decision_rows = db.scalars(
        select(MemoryDecisionVersion)
        .where(
            MemoryDecisionVersion.tenant_id == tenant_id,
            MemoryDecisionVersion.conflict_case_id.in_(
                [item.conflict_case_id for item in case_versions]
            ),
            MemoryDecisionVersion.system_revision_from <= revision,
            or_(
                MemoryDecisionVersion.system_revision_to.is_(None),
                MemoryDecisionVersion.system_revision_to > revision,
            ),
        )
        .order_by(
            MemoryDecisionVersion.conflict_case_id,
            MemoryDecisionVersion.system_revision_from,
        )
        .limit(_MAX_CASES * (_MAX_DECISIONS + 1))
    ).all()
    if len(decision_rows) > _MAX_CASES * _MAX_DECISIONS:
        completeness.decisions_truncated = True
        decision_rows = decision_rows[: _MAX_CASES * _MAX_DECISIONS]

    decision_version_ids = [item.id for item in decision_rows]
    decision_links = (
        db.execute(
            select(
                MemoryDecisionVersionEvidence.memory_decision_version_id,
                MemoryDecisionVersionEvidence.evidence_id,
            )
            .where(
                MemoryDecisionVersionEvidence.tenant_id == tenant_id,
                MemoryDecisionVersionEvidence.memory_decision_version_id.in_(
                    decision_version_ids
                ),
            )
            .order_by(
                MemoryDecisionVersionEvidence.memory_decision_version_id,
                MemoryDecisionVersionEvidence.evidence_id,
            )
        ).all()
        if decision_version_ids
        else []
    )
    decision_evidence: dict[uuid.UUID, list[uuid.UUID]] = {}
    for decision_version_id, evidence_id in decision_links:
        decision_evidence.setdefault(decision_version_id, []).append(evidence_id)

    referenced_audit_ids = set()
    for item in decision_rows:
        try:
            audit_id = item.decision_metadata.get("audit_event_id")
            if audit_id:
                referenced_audit_ids.add(uuid.UUID(audit_id))
        except (AttributeError, TypeError, ValueError):
            completeness.integrity_errors_detected = True
    audit_events = (
        db.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.id.in_(referenced_audit_ids),
                AuditEvent.tenant_revision <= revision,
            )
        ).all()
        if referenced_audit_ids
        else []
    )
    audit_by_id = {item.id: item for item in audit_events}
    grouped_decisions: dict[uuid.UUID, list[MemoryDecisionSummary]] = {}
    for item in decision_rows:
        evidence_ids = decision_evidence.get(item.id, [])
        metadata = item.decision_metadata or {}
        try:
            case_after = metadata["case_status_after"]
            raw_evidence = [
                uuid.UUID(str(value))
                for value in metadata.get("supporting_evidence_ids", [])
            ]
            audit_id = uuid.UUID(metadata["audit_event_id"])
            audit = audit_by_id.get(audit_id)
            event_id = (
                audit_id
                if _decision_audit_matches_version(item, audit, raw_evidence)
                else None
            )
            if event_id is None:
                completeness.integrity_errors_detected = True
            if set(raw_evidence) != set(evidence_ids):
                completeness.integrity_errors_detected = True
            decision_payload = {
                "tenant_id": str(item.tenant_id),
                "decision_id": str(item.decision_id),
                "version_no": item.version_no,
                "tenant_revision": item.system_revision_from,
                "system_valid_from": item.system_valid_from,
                "operation_id": str(item.change_operation_id),
                "conflict_case_id": str(item.conflict_case_id),
                "selected_claim_id": str(item.selected_claim_id)
                if item.selected_claim_id
                else None,
                "decision_type": item.decision_type,
                "idempotency_key": item.idempotency_key,
                "rationale": item.rationale,
                "decision_method": item.decision_method,
                "decided_by": item.decided_by,
                "confidence": _normalized_confidence(item.confidence),
                "decision_metadata": metadata,
                "decided_at": item.decided_at,
                "supporting_evidence_ids": [str(value) for value in raw_evidence],
            }
            if not _snapshot_hash_matches(item.snapshot_hash, decision_payload):
                completeness.integrity_errors_detected = True
            grouped_decisions.setdefault(item.conflict_case_id, []).append(
                MemoryDecisionSummary(
                    decision_id=item.decision_id,
                    audit_event_id=event_id,
                    decision_type=item.decision_type,
                    selected_claim_id=item.selected_claim_id,
                    rationale=item.rationale,
                    decision_method=item.decision_method,
                    decided_by=item.decided_by,
                    confidence=(
                        float(item.confidence) if item.confidence is not None else None
                    )
                    if item.confidence is not None
                    else None,
                    evidence_ids=evidence_ids[:100],
                    superseded_claim_ids=[
                        uuid.UUID(str(value))
                        for value in metadata.get("superseded_claim_ids", [])
                    ][:100],
                    case_status_after=case_after,
                    decided_at=item.decided_at,
                    created_at=item.system_valid_from,
                )
            )
            if (
                item.selected_claim_id is not None
                and item.selected_claim_id not in claim_versions
            ):
                completeness.historical_coverage_incomplete = True
        except (KeyError, TypeError, ValueError):
            completeness.integrity_errors_detected = True

    output = []
    association_rows = db.execute(
        select(
            ConflictCaseVersionClaim.conflict_case_version_id,
            ConflictCaseVersionClaim.claim_id,
        )
        .where(
            ConflictCaseVersionClaim.tenant_id == tenant_id,
            ConflictCaseVersionClaim.conflict_case_version_id.in_(
                [item.id for item in case_versions]
            ),
        )
        .order_by(
            ConflictCaseVersionClaim.conflict_case_version_id,
            ConflictCaseVersionClaim.claim_id,
        )
    ).all()
    associated_by_version: dict[uuid.UUID, list[uuid.UUID]] = {}
    for version_id, claim_id in association_rows:
        associated_by_version.setdefault(version_id, []).append(claim_id)
    for item in case_versions:
        linked_ids = associated_by_version.get(item.id, [])
        conflict_payload = {
            "tenant_id": str(item.tenant_id),
            "conflict_case_id": str(item.conflict_case_id),
            "version_no": item.version_no,
            "tenant_revision": item.system_revision_from,
            "system_valid_from": item.system_valid_from,
            "operation_id": str(item.change_operation_id),
            "conflict_type": item.conflict_type,
            "description": item.description,
            "status": item.status,
            "severity": item.severity,
            "details": item.details,
            "associated_claim_ids": [str(value) for value in linked_ids],
            "resolved_at": item.resolved_at,
        }
        if not _snapshot_hash_matches(item.snapshot_hash, conflict_payload):
            completeness.integrity_errors_detected = True
        ids = [claim_id for claim_id in linked_ids if claim_id in claim_versions]
        if len(ids) != len(linked_ids):
            completeness.historical_coverage_incomplete = True
        output.append(
            ConflictDetails(
                conflict_id=item.conflict_case_id,
                conflict_type=item.conflict_type,
                status=item.status,
                severity=item.severity,
                description=item.description,
                claim_ids=ids[:_MAX_CASE_CLAIMS],
                decisions=grouped_decisions.get(item.conflict_case_id, [])[
                    :_MAX_DECISIONS
                ],
            )
        )
    return output


def _snapshot_hash_matches(snapshot_hash: str, payload: dict) -> bool:
    try:
        return _snapshot_hash(payload) == snapshot_hash
    except (TypeError, ValueError):
        return False


def _decision_audit_matches_version(decision, event, evidence_ids):
    if event is None:
        return False
    metadata = event.event_metadata or {}
    expected_selected = (
        str(decision.selected_claim_id) if decision.selected_claim_id else None
    )
    source_metadata = decision.decision_metadata or {}
    return (
        event.action == "conflict_decision_recorded"
        and event.resource_type == "conflict_case"
        and metadata.get("decision_id") == str(decision.decision_id)
        and event.resource_id == decision.conflict_case_id
        and event.actor == decision.decided_by
        and metadata.get("decision_type") == decision.decision_type
        and metadata.get("selected_claim_id") == expected_selected
        and metadata.get("supporting_evidence_ids")
        == [str(item) for item in evidence_ids]
        and metadata.get("case_status_after")
        == source_metadata.get("case_status_after")
        and event.description == decision.rationale
    )


def _claim_details(version):
    return RetrievedClaimDetails(
        claim_id=version.claim_id,
        subject_entity_id=version.subject_entity_id,
        subject_text=version.subject_text,
        subject_entity_name=version.subject_entity_name,
        predicate=version.predicate,
        object_value=version.object_value,
        object_data=version.object_data,
        object_entity_id=version.object_entity_id,
        object_text=version.object_text,
        object_entity_name=version.object_entity_name,
        status=version.status,
        confidence=(
            float(version.confidence) if version.confidence is not None else None
        ),
        valid_from=version.valid_from,
        valid_to=version.valid_to,
        valid_from_state=version.valid_from_state,
        valid_to_state=version.valid_to_state,
        scope=version.scope,
        scope_normalization_version=version.scope_normalization_version,
        scope_state="unknown"
        if version.scope is None
        else "global"
        if not version.scope
        else "scoped",
    )


def _result(
    tenant_id,
    valid_time,
    claims,
    evidence,
    conflicts,
    entity_matches,
    ambiguous,
    unsupported,
    outcomes,
    completeness,
    requested_known_time,
    revision,
    resolved_time,
    *,
    candidate_count=0,
    temporal_excluded_count=0,
    candidate_channels=(),
):
    return MemoryRetrievalResult(
        tenant_id=tenant_id,
        effective_valid_time=valid_time,
        claims=claims,
        evidence=evidence,
        conflicts=conflicts,
        entity_matches=entity_matches,
        entity_ambiguous=ambiguous,
        unsupported_claim_ids=unsupported,
        reconciliation_outcomes=outcomes,
        completeness=completeness,
        candidate_count=candidate_count,
        temporal_excluded_count=temporal_excluded_count,
        candidate_channels=candidate_channels,
        known_as_of=requested_known_time,
        known_as_of_revision=revision,
        resolved_system_timestamp=resolved_time,
        historical_coverage_complete=not completeness.historical_coverage_incomplete,
    )
