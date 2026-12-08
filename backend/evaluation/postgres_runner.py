"""Database-backed checks used by the full deterministic evaluation command."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal, engine
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import ClaimVersion
from app.models.merge import (
    ClaimEvidenceAttribution,
    ClaimLineageEvent,
    ClaimMergeOperation,
)
from app.models.retraction import ClaimRetraction
from app.models.tenant import Tenant
from app.schemas.memory import MemoryQueryRequest
from app.schemas.merge import ClaimMergeRequest
from app.schemas.retraction import ClaimRetractionRequest
from app.services.claim_merge_service import merge_claims
from app.services.extraction_service import normalize_entity_name
from app.services.memory_historical_service import retrieve_historical_memories
from app.services.memory_retrieval_service import retrieve_memories
from app.services.retraction_service import retract_claim
from app.services.versioning_service import (
    stage_claim_version,
    stage_conflict_case_version,
)
from evaluation.database_scenarios import build_database_scenarios

_FROM = datetime(2024, 1, 1, tzinfo=UTC)
_TO = datetime(2025, 1, 1, tzinfo=UTC)
_AT = datetime(2024, 6, 1, tzinfo=UTC)


def evaluate_postgres_scenarios() -> dict:
    labels = build_database_scenarios()
    results: list[dict] = []
    isolation_labels = [item for item in labels if item.category == "tenant_isolation"]
    for label in isolation_labels:
        results.append(_evaluate_tenant_isolation(label.scenario_id))

    replay_labels = [item for item in labels if item.category == "historical_transaction_time"]
    for label in replay_labels:
        results.append(_evaluate_transaction_replay(label.scenario_id))

    merge_labels = [item for item in labels if item.category == "duplicate_merge"]
    for label in merge_labels:
        results.append(_evaluate_duplicate_merge(label.scenario_id))

    retraction_labels = [item for item in labels if item.category == "retraction"]
    for label in retraction_labels:
        results.append(_evaluate_retraction(label.scenario_id))

    total = len(results)
    passed = sum(item["passed"] for item in results)
    category_metrics = {}
    for category in {item.category for item in labels}:
        subset = [row for row in results if row["category"] == category]
        category_metrics[category] = {
            "scenario_count": len(subset),
            "passed": sum(row["passed"] for row in subset),
            "accuracy": _rate(sum(row["passed"] for row in subset), len(subset)),
        }
    return {
        "scenario_count": total,
        "scenario_sha256": _hash_labels(labels),
        "metrics": {
            "tenant_isolation_failures": sum(
                not item["passed"] for item in results if item["category"] == "tenant_isolation"
            ),
            "historical_transaction_time_replay_correctness": category_metrics[
                "historical_transaction_time"
            ]["accuracy"],
            "duplicate_merge_accuracy": category_metrics["duplicate_merge"]["accuracy"],
            "retraction_accuracy": category_metrics["retraction"]["accuracy"],
            "database_scenario_accuracy": _rate(passed, total),
        },
        "category_metrics": category_metrics,
        "scenarios": results,
    }


def _evaluate_tenant_isolation(scenario_id: str) -> dict:
    suffix = scenario_id.rsplit("-", 1)[1]
    left_tenant = uuid.uuid4()
    right_tenant = uuid.uuid4()
    with SessionLocal() as left_db:
        left = _seed_claim(
            left_db,
            left_tenant,
            f"Isolation Subject {suffix}",
            f"Company Alpha {suffix}",
            scenario_id + ":a",
        )
        with left_db.begin():
            left_case_id = _seed_single_claim_conflict(
                left_db, left_tenant, left[0], scenario_id + ":case-a"
            )
    with SessionLocal() as right_db:
        right = _seed_claim(
            right_db,
            right_tenant,
            f"Isolation Subject {suffix}",
            f"Company Beta {suffix}",
            scenario_id + ":b",
        )
        with right_db.begin():
            _seed_single_claim_conflict(right_db, right_tenant, right[0], scenario_id + ":case-b")

    with SessionLocal() as read_db:
        result = retrieve_memories(
            read_db,
            left_tenant,
            MemoryQueryRequest(
                query=f"Where does Isolation Subject {suffix} work?",
                entity_name=f"Isolation Subject {suffix}",
                predicate="works_at",
                limit=1,
            ),
        )
    passed = (
        {item.claim_id for item in result.claims} == {left[0]}
        and all(item.claim_id == left[0] and item.episode_id == left[1] for item in result.evidence)
        and {item.conflict_id for item in result.conflicts} == {left_case_id}
        and all(set(item.claim_ids) == {left[0]} for item in result.conflicts)
    )
    return {
        "scenario_id": scenario_id,
        "category": "tenant_isolation",
        "passed": passed,
        "left_tenant_claims": [str(item.claim_id) for item in result.claims],
        "left_tenant_evidence": [str(item.evidence_id) for item in result.evidence],
        "left_tenant_conflicts": [str(item.conflict_id) for item in result.conflicts],
        "conflict_claim_ids": [
            [str(claim_id) for claim_id in item.claim_ids] for item in result.conflicts
        ],
        "expected_claim_id": str(left[0]),
        "expected_episode_id": str(left[1]),
        "expected_conflict_id": str(left_case_id),
    }


def _evaluate_transaction_replay(scenario_id: str) -> dict:
    suffix = scenario_id.rsplit("-", 1)[1]
    tenant_id = uuid.uuid4()
    with SessionLocal() as seed_db:
        claim_id, _episode_id, _conflict_id = _seed_claim(
            seed_db,
            tenant_id,
            f"Replay Subject {suffix}",
            f"Old Company {suffix}",
            scenario_id,
        )
    with SessionLocal() as db:
        initial = db.scalar(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == tenant_id,
                ClaimVersion.claim_id == claim_id,
                ClaimVersion.system_revision_to.is_(None),
            )
        )
        if initial is None:
            raise AssertionError("Initial labelled claim version is missing")
        initial_revision = initial.system_revision_from
        claim = db.scalar(select(Claim).where(Claim.tenant_id == tenant_id, Claim.id == claim_id))
        assert claim is not None
        claim.object_value = f"New Company {suffix}"
        claim.status = "accepted"
        stage_claim_version(db, claim)
        db.commit()
        current = db.scalar(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == tenant_id,
                ClaimVersion.claim_id == claim_id,
                ClaimVersion.system_revision_to.is_(None),
            )
        )
        assert current is not None
        current_revision = current.system_revision_from

    old_result = _historical_query(tenant_id, suffix, initial_revision)
    current_result = _historical_query(tenant_id, suffix, current_revision)
    old_claims = old_result.claims
    current_claims = current_result.claims
    passed = (
        len(old_claims) == 1
        and old_claims[0].object_value == f"Old Company {suffix}"
        and old_claims[0].status == "pending"
        and len(current_claims) == 1
        and current_claims[0].object_value == f"New Company {suffix}"
        and current_claims[0].status == "accepted"
        and initial_revision < current_revision
    )
    return {
        "scenario_id": scenario_id,
        "category": "historical_transaction_time",
        "passed": passed,
        "initial_revision": initial_revision,
        "current_revision": current_revision,
        "initial_value": old_claims[0].object_value if old_claims else None,
        "current_value": current_claims[0].object_value if current_claims else None,
    }


def _historical_query(tenant_id, suffix, revision):
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection,
        Session(bind=connection) as db,
        db.begin(),
    ):
        return retrieve_historical_memories(
            db,
            tenant_id,
            MemoryQueryRequest(
                query=f"Where does Replay Subject {suffix} work?",
                entity_name=f"Replay Subject {suffix}",
                predicate="works_at",
                known_as_of_revision=revision,
                as_of_valid_time=_AT,
            ),
        )


def _evaluate_duplicate_merge(scenario_id: str) -> dict:
    suffix = scenario_id.rsplit("-", 1)[1]
    tenant_id = uuid.uuid4()
    with SessionLocal() as seed_db:
        first = _seed_claim(
            seed_db,
            tenant_id,
            f"Merge Subject {suffix}",
            f"Same Company {suffix}",
            scenario_id + ":one",
            explicit_scope=True,
            known_interval=True,
        )
    with SessionLocal.begin() as db:
        second = _insert_claim_in_session(
            db, tenant_id, f"Merge Subject {suffix}", f"Same Company {suffix}", scenario_id + ":two",
            explicit_scope=True, known_interval=True,
        )
        # The separate first claim transaction ensures both current versions
        # exist before the merge operation executes.
    request = ClaimMergeRequest(claim_ids=[first[0], second[0]], reason="labelled exact duplicate")
    with SessionLocal.begin() as db:
        outcome = merge_claims(db, tenant_id, request, scenario_id, "evaluation-operator")
        operation_id = outcome.operation.id
        canonical_id = outcome.operation.canonical_claim_id
        status = outcome.operation.status
    with SessionLocal.begin() as db:
        replay = merge_claims(db, tenant_id, request, scenario_id, "evaluation-operator")
        replayed = replay.replayed
    with SessionLocal() as db:
        source = db.scalar(select(Claim).where(Claim.tenant_id == tenant_id, Claim.id != canonical_id))
        operation = db.get(ClaimMergeOperation, operation_id)
        lineage = db.scalar(
            select(ClaimLineageEvent.id).where(
                ClaimLineageEvent.tenant_id == tenant_id,
                ClaimLineageEvent.merge_operation_id == operation_id,
                ClaimLineageEvent.action == "merged_into",
            )
        )
        attribution = db.scalar(
            select(ClaimEvidenceAttribution.id).where(
                ClaimEvidenceAttribution.tenant_id == tenant_id,
                ClaimEvidenceAttribution.merge_operation_id == operation_id,
            )
        )
    passed = (
        status == "completed"
        and operation is not None
        and source is not None
        and source.status == "merged"
        and lineage is not None
        and attribution is not None
        and replayed
    )
    return {
        "scenario_id": scenario_id,
        "category": "duplicate_merge",
        "passed": passed,
        "canonical_claim_id": str(canonical_id),
        "merge_operation_id": str(operation_id),
        "idempotent_replay": replayed,
    }


def _evaluate_retraction(scenario_id: str) -> dict:
    suffix = scenario_id.rsplit("-", 1)[1]
    tenant_id = uuid.uuid4()
    with SessionLocal() as seed_db:
        claim_id, _episode_id, _case_id = _seed_claim(
            seed_db,
            tenant_id,
            f"Retraction Subject {suffix}",
            f"Erroneous Company {suffix}",
            scenario_id,
        )
    payload = ClaimRetractionRequest(
        expected_version_no=1,
        reason_code="source_correction",
        rationale="The labelled source statement was corrected.",
    )
    with SessionLocal.begin() as db:
        result = retract_claim(db, tenant_id, claim_id, payload, scenario_id, "evaluation-reviewer")
        retraction_id = result.retraction.id
        revision = result.retraction.tenant_revision
    with SessionLocal.begin() as db:
        replay = retract_claim(db, tenant_id, claim_id, payload, scenario_id, "evaluation-reviewer")
        replayed = replay.replayed
    with SessionLocal() as db:
        claim = db.scalar(select(Claim).where(Claim.tenant_id == tenant_id, Claim.id == claim_id))
        retraction = db.scalar(
            select(ClaimRetraction).where(
                ClaimRetraction.tenant_id == tenant_id,
                ClaimRetraction.id == retraction_id,
            )
        )
        versions = db.scalars(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == tenant_id,
                ClaimVersion.claim_id == claim_id,
            ).order_by(ClaimVersion.version_no)
        ).all()
        audit = db.scalar(
            select(AuditEvent.id).where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.action == "claim_retracted",
                AuditEvent.resource_id == claim_id,
                AuditEvent.tenant_revision == revision,
            )
        )
    passed = (
        claim is not None
        and claim.status == "retracted"
        and retraction is not None
        and len(versions) == 2
        and versions[-1].status == "retracted"
        and audit is not None
        and replayed
    )
    return {
        "scenario_id": scenario_id,
        "category": "retraction",
        "passed": passed,
        "claim_status": claim.status if claim else None,
        "tenant_revision": revision,
        "idempotent_replay": replayed,
    }


def _seed_claim(
    db: Session,
    tenant_id: uuid.UUID,
    subject_name: str,
    value: str,
    seed: str,
    *,
    explicit_scope: bool = False,
    known_interval: bool = False,
):
    """Create and commit a single legacy-style current assertion and version."""
    with db.begin():
        data = _insert_claim_in_session(
            db, tenant_id, subject_name, value, seed,
            explicit_scope=explicit_scope, known_interval=known_interval,
        )
    return data


def _insert_claim_in_session(
    db: Session,
    tenant_id: uuid.UUID,
    subject_name: str,
    value: str,
    seed: str,
    *,
    explicit_scope: bool = False,
    known_interval: bool = False,
):
    if db.get(Tenant, tenant_id) is None:
        db.add(Tenant(id=tenant_id, name=seed, slug=f"eval-{uuid.uuid4().hex}"))
        db.flush()
    normalized_name = normalize_entity_name(subject_name)
    entity = db.scalar(
        select(Entity).where(
            Entity.tenant_id == tenant_id,
            Entity.normalized_name == normalized_name,
            Entity.entity_type == "person",
        )
    )
    if entity is None:
        entity = Entity(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=subject_name,
            normalized_name=normalized_name,
            entity_type="person",
            metadata_json={},
        )
        db.add(entity)
        db.flush()
    entity_id = entity.id
    episode_id, claim_id, evidence_id = (uuid.uuid4() for _ in range(3))
    episode = Episode(
        id=episode_id,
        tenant_id=tenant_id,
        source="evaluation",
        content=f"{subject_name} works at {value}.",
        metadata_json={},
    )
    db.add(episode)
    db.flush()
    claim = Claim(
        id=claim_id,
        tenant_id=tenant_id,
        subject_entity_id=entity_id,
        predicate="works_at",
        object_value=value,
        status="pending",
        confidence=0.9,
        valid_from=_FROM if known_interval else None,
        valid_to=_TO if known_interval else None,
        scope={} if explicit_scope else None,
        scope_normalization_version="scope-v1" if explicit_scope else None,
    )
    db.add(claim)
    db.flush()
    evidence = Evidence(
        id=evidence_id,
        tenant_id=tenant_id,
        claim_id=claim_id,
        episode_id=episode_id,
        evidence_type="supporting",
        quote=f"{subject_name} works at {value}.",
        confidence=0.9,
        extraction_metadata={"evaluation_seed": seed},
    )
    db.add(evidence)
    stage_claim_version(db, claim)
    return claim_id, episode_id, uuid.uuid4()


def _seed_single_claim_conflict(db, tenant_id, claim_id, seed):
    case_id = uuid.uuid4()
    case = ConflictCase(
        id=case_id,
        tenant_id=tenant_id,
        conflict_type="scope_ambiguity",
        description="Evaluation-only tenant-scoped review case",
        status="open",
        severity="medium",
        details={"evaluation_seed": seed},
    )
    db.add(case)
    db.flush()
    db.execute(
        conflict_case_claims.insert().values(
            tenant_id=tenant_id, conflict_case_id=case_id, claim_id=claim_id
        )
    )
    stage_conflict_case_version(db, case)
    return case_id


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _hash_labels(labels) -> str:
    import hashlib
    import json

    payload = json.dumps(
        [item.model_dump(mode="json") for item in labels],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()
