"""Controlled, resumable baseline creation for tenants with legacy rows.

All mutating functions require a database-owner/migration connection. Runtime
database credentials can inspect cutover state but cannot edit its tables.
"""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, select, text
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import (
    ClaimVersion,
    ConflictCaseVersion,
    MemoryDecisionVersion,
    TenantHistoryEvent,
)
from app.models.history_cutover import (
    TenantHistoryBaselineManifest,
    TenantHistoryCutover,
)
from app.services.tenant_history import (
    TenantRevisionAssignment,
    allocate_tenant_revision,
)
from app.services.versioning_service import (
    _write_claim_versions,
    _write_conflict_versions,
    _write_decision_versions,
)


class HistoryCutoverError(RuntimeError):
    pass


class HistoryCutoverInProgress(HistoryCutoverError):
    pass


def begin_tenant_history_cutover(db: Session, tenant_id: uuid.UUID) -> TenantHistoryCutover:
    """Allocate the baseline cursor, then atomically close the tenant write gate.

    Lock order is tenant history clock first, then cutover row, matching all
    versioned application writers and avoiding a clock/gate deadlock.
    """
    # The allocator creates the revision-zero row on first use and retains its
    # row lock through commit. Do not lock the cutover gate before this call.
    assignment = allocate_tenant_revision(db, tenant_id, "legacy_history_baseline")
    gate = db.scalar(
        select(TenantHistoryCutover)
        .where(TenantHistoryCutover.tenant_id == tenant_id)
        .with_for_update()
    )
    if gate is None:
        raise HistoryCutoverError("Tenant history gate is missing; fail closed")
    if gate.status != "active":
        raise HistoryCutoverError("Another history cutover already owns this tenant")

    gate.status = "fenced"
    gate.baseline_revision = assignment.revision
    gate.baseline_operation_id = assignment.operation_id
    gate.baseline_system_timestamp = assignment.system_timestamp
    db.execute(text("SELECT set_config('memorymesh.history_backfill', 'on', true)"))
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor="migration_operator",
            action="legacy_history_baseline_started",
            resource_type="tenant",
            resource_id=tenant_id,
            description="Legacy history baseline started under database write fence",
            event_metadata={
                "baseline_revision": assignment.revision,
                "operation_id": str(assignment.operation_id),
            },
        )
    )
    db.flush()
    return gate


def prepare_tenant_history_baseline(db: Session, tenant_id: uuid.UUID) -> TenantHistoryCutover:
    """Capture an immutable inventory after the database fence has drained writers."""
    gate = _locked_gate(db, tenant_id)
    if gate.status == "backfilling":
        return gate
    if gate.status != "fenced":
        raise HistoryCutoverError("Tenant must be fenced before baseline inventory")

    manifest: list[TenantHistoryBaselineManifest] = []
    claim_has_version = exists(
        select(ClaimVersion.id).where(
            ClaimVersion.tenant_id == Claim.tenant_id,
            ClaimVersion.claim_id == Claim.id,
        )
    )
    for claim in db.scalars(
        select(Claim).where(Claim.tenant_id == tenant_id, ~claim_has_version)
        .order_by(Claim.id)
    ):
            manifest.append(_manifest_row(tenant_id, "claim", claim.id, _claim_source_hash(db, claim)))

    case_has_version = exists(
        select(ConflictCaseVersion.id).where(
            ConflictCaseVersion.tenant_id == ConflictCase.tenant_id,
            ConflictCaseVersion.conflict_case_id == ConflictCase.id,
        )
    )
    for case in db.scalars(
        select(ConflictCase).where(ConflictCase.tenant_id == tenant_id, ~case_has_version)
        .order_by(ConflictCase.id)
    ):
        manifest.append(_manifest_row(tenant_id, "conflict", case.id, _conflict_source_hash(db, case)))

    decision_has_version = exists(
        select(MemoryDecisionVersion.id).where(
            MemoryDecisionVersion.tenant_id == MemoryDecision.tenant_id,
            MemoryDecisionVersion.decision_id == MemoryDecision.id,
        )
    )
    for decision in db.scalars(
        select(MemoryDecision).where(
            MemoryDecision.tenant_id == tenant_id, ~decision_has_version
        ).order_by(MemoryDecision.id)
    ):
        manifest.append(
            _manifest_row(tenant_id, "decision", decision.id, _decision_source_hash(db, decision))
        )

    db.add_all(manifest)
    manifest_items = [
        (row.aggregate_type, str(row.aggregate_id), row.source_sha256)
        for row in sorted(manifest, key=lambda item: (item.aggregate_type, str(item.aggregate_id)))
    ]
    gate.manifest_count = len(manifest)
    gate.manifest_sha256 = _digest(manifest_items)
    gate.status = "backfilling"
    db.flush()
    return gate


def backfill_tenant_history_batch(
    db: Session, tenant_id: uuid.UUID, *, batch_size: int = 100
) -> int:
    """Backfill one atomic, deterministic batch; safe to retry after any failure."""
    if not 1 <= batch_size <= 2_000:
        raise ValueError("batch_size must be between 1 and 2000")
    gate = _locked_gate(db, tenant_id)
    if gate.status != "backfilling":
        raise HistoryCutoverError("Tenant baseline is not in backfilling state")
    assignment = _baseline_assignment(db, gate)
    db.execute(text("SELECT set_config('memorymesh.history_backfill', 'on', true)"))
    rows = db.scalars(
        select(TenantHistoryBaselineManifest)
        .where(
            TenantHistoryBaselineManifest.tenant_id == tenant_id,
            TenantHistoryBaselineManifest.processed_at.is_(None),
        )
        .order_by(
            TenantHistoryBaselineManifest.aggregate_type,
            TenantHistoryBaselineManifest.aggregate_id,
        )
        .limit(batch_size)
        .with_for_update()
    ).all()
    if not rows:
        return 0

    claims: list[Claim] = []
    cases: list[ConflictCase] = []
    decisions: list[MemoryDecision] = []
    for row in rows:
        aggregate = _load_aggregate(db, tenant_id, row.aggregate_type, row.aggregate_id)
        if aggregate is None:
            raise HistoryCutoverError(
                f"Manifest aggregate disappeared: {row.aggregate_type}/{row.aggregate_id}"
            )
        current_hash = _source_hash(db, row.aggregate_type, aggregate)
        if current_hash != row.source_sha256:
            raise HistoryCutoverError(
                f"Projection changed after fencing: {row.aggregate_type}/{row.aggregate_id}"
            )
        {"claim": claims, "conflict": cases, "decision": decisions}[row.aggregate_type].append(
            aggregate
        )

    _write_claim_versions(db, assignment, claims)
    _write_conflict_versions(db, assignment, cases)
    _write_decision_versions(db, assignment, decisions)
    db.flush()

    snapshot_hashes: dict[tuple[str, uuid.UUID], list[str]] = {}
    for version in db.scalars(
        select(ClaimVersion).where(
            ClaimVersion.tenant_id == tenant_id,
            ClaimVersion.system_revision_from == assignment.revision,
            ClaimVersion.claim_id.in_([item.id for item in claims] or [uuid.UUID(int=0)]),
        )
    ):
        snapshot_hashes.setdefault(("claim", version.claim_id), []).append(version.snapshot_hash)
    for version in db.scalars(
        select(ConflictCaseVersion).where(
            ConflictCaseVersion.tenant_id == tenant_id,
            ConflictCaseVersion.system_revision_from == assignment.revision,
            ConflictCaseVersion.conflict_case_id.in_([item.id for item in cases] or [uuid.UUID(int=0)]),
        )
    ):
        snapshot_hashes.setdefault(("conflict", version.conflict_case_id), []).append(version.snapshot_hash)
    for version in db.scalars(
        select(MemoryDecisionVersion).where(
            MemoryDecisionVersion.tenant_id == tenant_id,
            MemoryDecisionVersion.system_revision_from == assignment.revision,
            MemoryDecisionVersion.decision_id.in_([item.id for item in decisions] or [uuid.UUID(int=0)]),
        )
    ):
        snapshot_hashes.setdefault(("decision", version.decision_id), []).append(version.snapshot_hash)

    now = datetime.now(UTC)
    for row in rows:
        hashes = sorted(snapshot_hashes.get((row.aggregate_type, row.aggregate_id), []))
        if len(hashes) != 1:
            raise HistoryCutoverError("Baseline version was not created exactly once")
        row.snapshot_sha256 = hashes[0]
        row.processed_at = now
    db.flush()
    return len(rows)


def validate_tenant_history_baseline(
    db: Session, tenant_id: uuid.UUID
) -> TenantHistoryCutover:
    """Verify complete coverage and stable source hashes before marking ready."""
    gate = db.get(TenantHistoryCutover, tenant_id)
    if gate is None:
        raise HistoryCutoverError("Tenant history gate is missing; fail closed")
    if gate.status == "ready":
        return gate
    if gate.status != "backfilling":
        raise HistoryCutoverError("Tenant baseline must be backfilling before validation")
    # Maintain the global tenant-clock-before-gate lock order used by writers.
    assignment = allocate_tenant_revision(db, tenant_id, "legacy_history_baseline_validated")
    gate = _locked_gate(db, tenant_id)
    if gate.status != "backfilling":
        raise HistoryCutoverError("Tenant baseline state changed during validation")
    if gate.baseline_revision is None:
        raise HistoryCutoverError("Baseline revision is missing")
    pending = db.scalar(
        select(TenantHistoryBaselineManifest.aggregate_id)
        .where(
            TenantHistoryBaselineManifest.tenant_id == tenant_id,
            TenantHistoryBaselineManifest.processed_at.is_(None),
        )
        .limit(1)
    )
    if pending is not None:
        raise HistoryCutoverError("Baseline manifest still has unprocessed aggregates")

    entries = db.scalars(
        select(TenantHistoryBaselineManifest)
        .where(TenantHistoryBaselineManifest.tenant_id == tenant_id)
        .order_by(
            TenantHistoryBaselineManifest.aggregate_type,
            TenantHistoryBaselineManifest.aggregate_id,
        )
    ).all()
    if len(entries) != gate.manifest_count:
        raise HistoryCutoverError("Baseline manifest count does not match its inventory")
    manifest_digest = _digest(
        [(entry.aggregate_type, str(entry.aggregate_id), entry.source_sha256) for entry in entries]
    )
    if manifest_digest != gate.manifest_sha256:
        raise HistoryCutoverError("Baseline manifest checksum changed")

    for entry in entries:
        aggregate = _load_aggregate(db, tenant_id, entry.aggregate_type, entry.aggregate_id)
        if aggregate is None or _source_hash(db, entry.aggregate_type, aggregate) != entry.source_sha256:
            raise HistoryCutoverError("A source projection differs from the fenced inventory")
        if entry.snapshot_sha256 is None:
            raise HistoryCutoverError("Manifest entry lacks its baseline version checksum")
        if not _has_version_at_baseline(db, tenant_id, entry.aggregate_type, entry.aggregate_id, gate.baseline_revision):
            raise HistoryCutoverError("Manifest aggregate lacks its baseline version")

    missing = _find_missing_coverage(db, tenant_id, gate.baseline_revision)
    if missing:
        raise HistoryCutoverError(
            "One or more current aggregates lack a version at the baseline revision"
        )
    db.execute(text("SELECT set_config('memorymesh.history_backfill', 'on', true)"))
    gate.status = "ready"
    gate.ready_at = assignment.system_timestamp
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor="migration_operator",
            action="legacy_history_baseline_validated",
            resource_type="tenant",
            resource_id=tenant_id,
            description="Legacy history baseline inventory and version coverage validated",
            event_metadata={
                "baseline_revision": gate.baseline_revision,
                "manifest_count": gate.manifest_count,
                "manifest_sha256": gate.manifest_sha256,
            },
        )
    )
    db.flush()
    return gate


def unfreeze_tenant_history_writes(db: Session, tenant_id: uuid.UUID) -> TenantHistoryCutover:
    """Reopen writes only after the complete manifest has passed validation."""
    gate = db.get(TenantHistoryCutover, tenant_id)
    if gate is None:
        raise HistoryCutoverError("Tenant history gate is missing; fail closed")
    if gate.status != "ready":
        raise HistoryCutoverError("Only a validated baseline can be unfrozen")
    if gate.ready_at is None or gate.baseline_revision is None:
        raise HistoryCutoverError("Validated cutover metadata is incomplete")
    assignment = allocate_tenant_revision(db, tenant_id, "legacy_history_writes_unfrozen")
    gate = _locked_gate(db, tenant_id)
    if gate.status != "ready":
        raise HistoryCutoverError("Tenant baseline state changed before unfreeze")
    db.execute(text("SELECT set_config('memorymesh.history_backfill', 'on', true)"))
    gate.status = "active"
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor="migration_operator",
            action="legacy_history_writes_unfrozen",
            resource_type="tenant",
            resource_id=tenant_id,
            description="Versioned runtime writes reopened after history baseline validation",
            event_metadata={
                "baseline_revision": gate.baseline_revision,
                "manifest_sha256": gate.manifest_sha256,
            },
        )
    )
    db.flush()
    return gate


def get_tenant_history_cutover(db: Session, tenant_id: uuid.UUID) -> TenantHistoryCutover:
    gate = db.get(TenantHistoryCutover, tenant_id)
    if gate is None:
        raise HistoryCutoverError("Tenant history gate is missing; fail closed")
    return gate


def _locked_gate(db: Session, tenant_id: uuid.UUID) -> TenantHistoryCutover:
    gate = db.scalar(
        select(TenantHistoryCutover)
        .where(TenantHistoryCutover.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if gate is None:
        raise HistoryCutoverError("Tenant history gate is missing; fail closed")
    return gate


def _baseline_assignment(db: Session, gate: TenantHistoryCutover) -> TenantRevisionAssignment:
    if (
        gate.baseline_revision is None
        or gate.baseline_operation_id is None
        or gate.baseline_system_timestamp is None
    ):
        raise HistoryCutoverError("Tenant baseline assignment is incomplete")
    event = db.get(TenantHistoryEvent, (gate.tenant_id, gate.baseline_revision))
    if (
        event is None
        or event.operation_id != gate.baseline_operation_id
        or event.system_timestamp != gate.baseline_system_timestamp
    ):
        raise HistoryCutoverError("Baseline does not match its immutable tenant history event")
    return TenantRevisionAssignment(
        tenant_id=gate.tenant_id,
        revision=gate.baseline_revision,
        system_timestamp=gate.baseline_system_timestamp,
        operation_id=gate.baseline_operation_id,
        operation_type=event.operation_type,
    )


def _manifest_row(tenant_id, aggregate_type, aggregate_id, source_sha256):
    return TenantHistoryBaselineManifest(
        tenant_id=tenant_id,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        source_sha256=source_sha256,
    )


def _load_aggregate(db: Session, tenant_id, aggregate_type, aggregate_id):
    model = {"claim": Claim, "conflict": ConflictCase, "decision": MemoryDecision}[aggregate_type]
    return db.scalar(
        select(model).where(model.tenant_id == tenant_id, model.id == aggregate_id)
    )


def _source_hash(db: Session, aggregate_type: str, aggregate: Any) -> str:
    if aggregate_type == "claim":
        return _claim_source_hash(db, aggregate)
    if aggregate_type == "conflict":
        return _conflict_source_hash(db, aggregate)
    return _decision_source_hash(db, aggregate)


def _claim_source_hash(db: Session, claim: Claim) -> str:
    subject = db.scalar(select(Entity).where(Entity.tenant_id == claim.tenant_id, Entity.id == claim.subject_entity_id))
    object_entity = (
        db.scalar(select(Entity).where(Entity.tenant_id == claim.tenant_id, Entity.id == claim.object_entity_id))
        if claim.object_entity_id is not None else None
    )
    evidence_rows = db.scalars(
        select(Evidence).where(Evidence.tenant_id == claim.tenant_id, Evidence.claim_id == claim.id)
        .order_by(Evidence.id)
    ).all()
    evidence = []
    for item in evidence_rows:
        episode = db.scalar(select(Episode).where(Episode.tenant_id == claim.tenant_id, Episode.id == item.episode_id))
        evidence.append({"row": _row_payload(item), "episode": _row_payload(episode) if episode else None})
    return _digest({
        "claim": _row_payload(claim),
        "subject": _row_payload(subject) if subject else None,
        "object_entity": _row_payload(object_entity) if object_entity else None,
        "evidence": evidence,
    })


def _conflict_source_hash(db: Session, case: ConflictCase) -> str:
    links = db.execute(
        select(conflict_case_claims.c.claim_id)
        .where(
            conflict_case_claims.c.tenant_id == case.tenant_id,
            conflict_case_claims.c.conflict_case_id == case.id,
        ).order_by(conflict_case_claims.c.claim_id)
    ).scalars().all()
    return _digest({"conflict": _row_payload(case), "claim_ids": [str(value) for value in links]})


def _decision_source_hash(db: Session, decision: MemoryDecision) -> str:
    metadata = decision.decision_metadata or {}
    raw_ids = metadata.get("supporting_evidence_ids", [])
    ids = sorted({uuid.UUID(str(value)) for value in raw_ids})
    evidence = db.scalars(
        select(Evidence).where(Evidence.tenant_id == decision.tenant_id, Evidence.id.in_(ids)).order_by(Evidence.id)
    ).all() if ids else []
    return _digest({"decision": _row_payload(decision), "evidence": [_row_payload(item) for item in evidence]})


def _row_payload(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        attribute.key: getattr(row, attribute.key)
        for attribute in row.__mapper__.column_attrs
    }


def _digest(value: Any) -> str:
    def default(item: Any) -> str:
        if isinstance(item, datetime):
            if item.tzinfo is None or item.utcoffset() is None:
                raise ValueError("Cutover manifest timestamps must be timezone-aware")
            return item.astimezone(UTC).isoformat()
        if isinstance(item, (uuid.UUID, Decimal)):
            return str(item)
        raise TypeError(f"Unsupported manifest value {type(item).__name__}")

    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=default)
    return hashlib.sha256(payload.encode()).hexdigest()


def _has_version_at_baseline(db, tenant_id, aggregate_type, aggregate_id, revision):
    model, aggregate_column = {
        "claim": (ClaimVersion, ClaimVersion.claim_id),
        "conflict": (ConflictCaseVersion, ConflictCaseVersion.conflict_case_id),
        "decision": (MemoryDecisionVersion, MemoryDecisionVersion.decision_id),
    }[aggregate_type]
    return db.scalar(
        select(model.id).where(
            model.tenant_id == tenant_id,
            aggregate_column == aggregate_id,
            model.system_revision_from == revision,
            model.system_revision_to.is_(None),
        ).limit(1)
    ) is not None


def _find_missing_coverage(db: Session, tenant_id: uuid.UUID, revision: int) -> bool:
    pairs = (
        (Claim, ClaimVersion, Claim.id, ClaimVersion.claim_id),
        (ConflictCase, ConflictCaseVersion, ConflictCase.id, ConflictCaseVersion.conflict_case_id),
        (MemoryDecision, MemoryDecisionVersion, MemoryDecision.id, MemoryDecisionVersion.decision_id),
    )
    for projection, version, projection_id, version_id in pairs:
        has_visible_version = exists(
            select(version.id).where(
                version.tenant_id == projection.tenant_id,
                version_id == projection_id,
                version.system_revision_from <= revision,
                (version.system_revision_to.is_(None) | (version.system_revision_to > revision)),
            )
        )
        if db.scalar(
            select(projection.id).where(projection.tenant_id == tenant_id, ~has_visible_version).limit(1)
        ) is not None:
            return True
    return False
