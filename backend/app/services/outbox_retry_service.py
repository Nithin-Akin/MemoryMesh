import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.outbox import OutboxEvent
from app.schemas.outbox import OutboxRetryRequest, OutboxRetryResponse

MAX_OPERATOR_REQUEUES = 2


class OutboxEventNotFound(Exception):
    pass


class OutboxRetryConflict(Exception):
    pass


def requeue_failed_extraction(
    db: Session,
    tenant_id: uuid.UUID,
    event_id: uuid.UUID,
    payload: OutboxRetryRequest,
    *,
    idempotency_key: str,
    actor_id: uuid.UUID,
) -> OutboxRetryResponse:
    """Requeue one exhausted extraction atomically and record operator intent.

    Attempts and the current failure label are preserved. Extraction itself is
    idempotent; the worker will acknowledge the existing completion event if
    one appears before it claims this event.
    """
    normalized_key = idempotency_key.strip()
    if not normalized_key:
        raise ValueError("Idempotency-Key must not be blank")

    event = db.scalar(
        select(OutboxEvent)
        .where(OutboxEvent.id == event_id, OutboxEvent.tenant_id == tenant_id)
        .with_for_update()
    )
    if event is None:
        raise OutboxEventNotFound

    episode_id = _event_episode_id(event)
    prior_action = db.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == "outbox_event_requeued",
            AuditEvent.resource_type == "outbox_event",
            AuditEvent.resource_id == event.id,
            AuditEvent.event_metadata["actor_id"].as_string() == str(actor_id),
            AuditEvent.event_metadata["idempotency_key"].as_string()
            == normalized_key,
        )
        .order_by(AuditEvent.created_at, AuditEvent.id)
        .limit(1)
    )
    if prior_action is not None:
        return OutboxRetryResponse(
            event_id=event.id,
            episode_id=episode_id,
            status=event.status,
            attempts=event.attempts,
            audit_event_id=prior_action.id,
            idempotent_replay=True,
        )

    if event.status != "failed":
        raise OutboxRetryConflict("Only failed outbox events can be requeued")

    prior_requeues = db.scalar(
        select(func.count(AuditEvent.id)).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == "outbox_event_requeued",
            AuditEvent.resource_type == "outbox_event",
            AuditEvent.resource_id == event.id,
        )
    )
    if prior_requeues >= MAX_OPERATOR_REQUEUES:
        raise OutboxRetryConflict(
            "The operator retry limit was reached; investigate before recovery"
        )

    if db.scalar(
        select(Episode.id).where(
            Episode.id == episode_id,
            Episode.tenant_id == tenant_id,
        )
    ) is None:
        raise OutboxRetryConflict("The source episode is unavailable")

    completed = db.scalar(
        select(AuditEvent.id).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == "episode_extraction_completed",
            AuditEvent.resource_type == "episode",
            AuditEvent.resource_id == episode_id,
        ).limit(1)
    )
    if completed is not None:
        raise OutboxRetryConflict("The episode already has a completed extraction")

    evidence_count = db.scalar(
        select(func.count(Evidence.id)).where(
            Evidence.tenant_id == tenant_id,
            Evidence.episode_id == episode_id,
        )
    )
    if evidence_count:
        raise OutboxRetryConflict(
            "The episode has evidence without a completion audit; manual review is required"
        )

    previous_error_type = _safe_error_type(event.last_error)
    previous_attempts = event.attempts
    event.status = "pending"
    event.available_at = datetime.now(UTC)
    event.processed_at = None
    event.lease_owner = None
    event.lease_expires_at = None
    audit = AuditEvent(
        tenant_id=tenant_id,
        tenant_revision=None,
        actor=str(actor_id),
        action="outbox_event_requeued",
        resource_type="outbox_event",
        resource_id=event.id,
        description="A tenant operator requeued a failed extraction after review.",
        event_metadata={
            "actor_id": str(actor_id),
            "idempotency_key": normalized_key,
            "episode_id": str(episode_id),
            "operator_reason": payload.reason,
            "previous_attempts": previous_attempts,
            "previous_error_type": previous_error_type,
        },
    )
    db.add(audit)
    db.flush()
    return OutboxRetryResponse(
        event_id=event.id,
        episode_id=episode_id,
        status=event.status,
        attempts=event.attempts,
        audit_event_id=audit.id,
        idempotent_replay=False,
    )


def _event_episode_id(event: OutboxEvent) -> uuid.UUID:
    if event.event_type != "extract_episode" or event.aggregate_type != "episode":
        raise OutboxRetryConflict("Only extraction events can be requeued")
    try:
        episode_id = uuid.UUID(str(event.payload["episode_id"]))
    except (KeyError, TypeError, ValueError) as error:
        raise OutboxRetryConflict("The extraction event payload is invalid") from error
    if episode_id != event.aggregate_id:
        raise OutboxRetryConflict("The extraction event payload does not match its aggregate")
    return episode_id


def _safe_error_type(last_error: str | None) -> str | None:
    if not last_error:
        return None
    error_type = last_error.split(":", 1)[0]
    if not error_type.replace("_", "").isalnum() or len(error_type) > 100:
        return "unknown"
    return error_type
