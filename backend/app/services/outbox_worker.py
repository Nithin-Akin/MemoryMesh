import logging
import uuid
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.integrations.llm.extractor import ClaimExtractor, ExtractionProviderError
from app.integrations.llm.gemini import GeminiClaimExtractor
from app.models.episode import Episode
from app.models.outbox import OutboxEvent
from app.models.tenant import Tenant
from app.services.extraction_service import (
    EpisodeContentChanged,
    EpisodeNotFound,
    InvalidExtractionOutput,
    UnverifiableEvidence,
    extract_episode,
)

logger = logging.getLogger("memorymesh.worker")
EventHandler = Callable[[Session, OutboxEvent], None]


def claim_next_event(
    db: Session,
    worker_id: str,
    *,
    lease_seconds: int = 300,
    max_attempts: int = 8,
    tenant_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
    exclude_event_ids: Collection[uuid.UUID] | None = None,
) -> OutboxEvent | None:
    """Atomically lease one due event, recovering expired worker leases."""
    excluded_ids = tuple(exclude_event_ids or ())
    if (event_id is not None or excluded_ids) and tenant_id is None:
        raise ValueError("tenant_id is required when filtering outbox events")
    if event_id is not None and excluded_ids:
        raise ValueError("event_id and exclude_event_ids cannot be combined")
    now = datetime.now(UTC)
    tenant_filter = (
        OutboxEvent.tenant_id == tenant_id if tenant_id is not None else True
    )
    event_filter = OutboxEvent.id == event_id if event_id is not None else True
    exclusion_filter = OutboxEvent.id.notin_(excluded_ids) if excluded_ids else True
    scope_filter = and_(tenant_filter, event_filter, exclusion_filter)
    db.execute(
        update(OutboxEvent)
        .where(
            scope_filter,
            OutboxEvent.status == "processing",
            OutboxEvent.lease_expires_at <= now,
            OutboxEvent.attempts >= max_attempts,
        )
        .values(
            status="failed",
            lease_owner=None,
            lease_expires_at=None,
            last_error=func.coalesce(OutboxEvent.last_error, "LeaseExpired"),
        )
    )
    candidate = (
        select(OutboxEvent.id)
        .where(
            scope_filter,
            or_(
                and_(OutboxEvent.status == "pending", OutboxEvent.available_at <= now),
                and_(
                    OutboxEvent.status == "processing",
                    OutboxEvent.lease_expires_at <= now,
                    OutboxEvent.attempts < max_attempts,
                ),
            ),
        )
        .order_by(OutboxEvent.available_at, OutboxEvent.created_at, OutboxEvent.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    event = db.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == candidate.scalar_subquery())
        .values(
            status="processing",
            attempts=OutboxEvent.attempts + 1,
            lease_owner=worker_id,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
        )
        .returning(OutboxEvent)
    ).scalar_one_or_none()
    db.commit()
    return event


def run_once(
    session_factory: sessionmaker[Session],
    worker_id: str,
    handler: EventHandler,
    *,
    lease_seconds: int = 300,
    max_attempts: int = 8,
    base_backoff_seconds: int = 2,
    max_backoff_seconds: int = 300,
    tenant_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
    exclude_event_ids: Collection[uuid.UUID] | None = None,
) -> bool:
    """Process at most one event. Delivery is at-least-once; handlers must be idempotent."""
    with session_factory() as db:
        event = claim_next_event(
            db,
            worker_id,
            lease_seconds=lease_seconds,
            max_attempts=max_attempts,
            tenant_id=tenant_id,
            event_id=event_id,
            exclude_event_ids=exclude_event_ids,
        )
    if event is None:
        return False

    try:
        with session_factory() as db:
            locked_event = db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.id == event.id,
                    OutboxEvent.status == "processing",
                    OutboxEvent.lease_owner == worker_id,
                )
            )
            if locked_event is None:
                return True
            heartbeat_stop = Event()
            heartbeat_lost = Event()
            heartbeat = Thread(
                target=_renew_lease,
                args=(
                    session_factory,
                    event.id,
                    worker_id,
                    lease_seconds,
                    heartbeat_stop,
                    heartbeat_lost,
                ),
                name=f"outbox-lease-{event.id}",
                daemon=True,
            )
            heartbeat.start()
            handler(db, locked_event)
            heartbeat_stop.set()
            heartbeat.join()
            if heartbeat_lost.is_set():
                raise RuntimeError("Outbox lease was lost during event processing")
            # The domain operation commits independently (extraction is idempotent).
            # A crash before this ack causes a safe at-least-once retry.
            result = db.execute(
                update(OutboxEvent)
                .where(
                    OutboxEvent.id == event.id,
                    OutboxEvent.status == "processing",
                    OutboxEvent.lease_owner == worker_id,
                    OutboxEvent.lease_expires_at > datetime.now(UTC),
                )
                .values(
                    status="processed",
                    processed_at=datetime.now(UTC),
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error=None,
                )
            )
            if result.rowcount != 1:
                raise RuntimeError("Outbox lease expired before acknowledgement")
            db.commit()
        heartbeat_stop.set()
        heartbeat.join()
        logger.info(
            "outbox event processed",
            extra={"event_id": str(event.id), "tenant_id": str(event.tenant_id)},
        )
    except Exception as error:  # noqa: BLE001 - persist every failure for retry/review
        if "heartbeat_stop" in locals():
            heartbeat_stop.set()
            heartbeat.join()
        attempt_count = None
        delivery_status = "lease_lost"
        error_reason = getattr(error, "reason", None)
        diagnostic = _safe_extraction_diagnostic(error)
        safe_error = type(error).__name__
        safe_reasons = {
            "quote_not_found",
            "subject_not_in_quote",
            "predicate_not_in_quote",
            "object_entity_not_in_quote",
            "object_value_not_in_quote",
            "unsupported_object",
            "gemini_timeout",
            "gemini_connection_error",
            "gemini_transport_error",
            "gemini_invalid_response",
            "gemini_not_configured",
            "gemini_response_too_large",
            "gemini_prompt_blocked",
            "gemini_no_candidates",
            "gemini_incomplete_generation",
            "gemini_no_content_parts",
            "gemini_invalid_response_shape",
            "gemini_empty_content",
            "gemini_malformed_json",
            "invalid_extraction_schema",
            "invalid_extraction_json",
            "missing_entity_type",
        }
        is_http_status = (
            isinstance(error_reason, str)
            and error_reason.startswith("gemini_http_")
            and error_reason.removeprefix("gemini_http_").isdigit()
            and len(error_reason.removeprefix("gemini_http_")) == 3
        )
        if error_reason in safe_reasons or is_http_status:
            safe_error = f"{safe_error}:{error_reason}"
        if diagnostic is not None:
            safe_error = (
                f"{safe_error};category={diagnostic['category']}"
                f";path={diagnostic['path']}"
                f";expected={diagnostic['expected']}"
            )
        with session_factory() as db:
            current = db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.id == event.id,
                    OutboxEvent.status == "processing",
                    OutboxEvent.lease_owner == worker_id,
                )
            )
            if current is not None:
                attempt_count = current.attempts
                permanent = _is_permanent_failure(error)
                exhausted = current.attempts >= max_attempts
                failed = permanent or exhausted
                delivery_status = (
                    "failed_permanent"
                    if permanent
                    else "failed"
                    if exhausted
                    else "retry_scheduled"
                )
                delay = min(
                    max_backoff_seconds,
                    base_backoff_seconds * (2 ** max(current.attempts - 1, 0)),
                )
                db.execute(
                    update(OutboxEvent)
                    .where(
                        OutboxEvent.id == current.id,
                        OutboxEvent.status == "processing",
                        OutboxEvent.lease_owner == worker_id,
                    )
                    .values(
                        status="failed" if failed else "pending",
                        available_at=datetime.now(UTC) + timedelta(seconds=delay),
                        lease_owner=None,
                        lease_expires_at=None,
                        last_error=safe_error[:500],
                    )
                )
                db.commit()
        db_error = error.orig if isinstance(error, DBAPIError) else None
        db_diag = getattr(db_error, "diag", None)

        logger.error(
            "outbox event processing failed",
            extra={
                "event_id": str(event.id),
                "tenant_id": str(event.tenant_id),
                "error_type": type(error).__name__,
                "error_reason": error_reason,
                "extraction_error_category": (
                    diagnostic["category"] if diagnostic else None
                ),
                "extraction_field_path": diagnostic["path"] if diagnostic else None,
                "extraction_expected": diagnostic["expected"] if diagnostic else None,
                "attempt": attempt_count,
                "delivery_status": delivery_status,
                "db_sqlstate": (
                    getattr(db_error, "sqlstate", None)
                    or getattr(db_error, "pgcode", None)
                ),
                "db_message": getattr(db_diag, "message_primary", None),
                "db_table": getattr(db_diag, "table_name", None),
                "db_column": getattr(db_diag, "column_name", None),
                "db_constraint": getattr(db_diag, "constraint_name", None),
            },
        )
    return True


def _safe_extraction_diagnostic(error: Exception) -> dict[str, str] | None:
    """Select only bounded, schema-generated metadata; never log error text."""
    try:
        if not isinstance(error, InvalidExtractionOutput):
            return None
        diagnostics = error.diagnostics
        if not diagnostics:
            return None
        item = diagnostics[0]
        allowed_categories = {
            "missing_field",
            "invalid_enum",
            "invalid_type",
            "malformed_json",
            "unexpected_field",
            "constraint_violation",
            "schema_error",
            "diagnostics_unavailable",
        }
        category = item.get("category")
        path = item.get("path")
        expected = item.get("expected")
        if (
            category not in allowed_categories
            or not isinstance(path, str)
            or len(path) > 120
            or not isinstance(expected, str)
            or len(expected) > 120
        ):
            return None
        return {"category": category, "path": path, "expected": expected}
    except Exception:  # noqa: BLE001 - metadata must never affect delivery
        return None


def _is_permanent_failure(error: Exception) -> bool:
    """Classify failures that another identical delivery cannot safely fix."""
    if isinstance(error, DBAPIError):
        original = error.orig
        sqlstate = getattr(original, "sqlstate", None) or getattr(
            original, "pgcode", None
        )
        if sqlstate == "42501":
            return True
    if isinstance(
        error,
        (
            EpisodeContentChanged,
            EpisodeNotFound,
            InvalidExtractionOutput,
            UnverifiableEvidence,
            ValueError,
            TypeError,
        ),
    ):
        return True
    if not isinstance(error, ExtractionProviderError):
        return False
    reason = error.reason or ""
    if reason in {
        "gemini_timeout",
        "gemini_connection_error",
        "gemini_transport_error",
    }:
        return False
    prefix = "gemini_http_"
    if reason.startswith(prefix) and reason[len(prefix) :].isdigit():
        status = int(reason[len(prefix) :])
        return not (status in {408, 429} or 500 <= status <= 599)
    # Provider protocol/configuration and malformed responses are visible for
    # operator review instead of consuming retries that cannot repair them.
    return True


def _renew_lease(
    session_factory: sessionmaker[Session],
    event_id: uuid.UUID,
    worker_id: str,
    lease_seconds: int,
    stop_event: Event,
    lost_event: Event,
) -> None:
    interval = max(0.1, lease_seconds / 3)
    while not stop_event.wait(interval):
        now = datetime.now(UTC)
        try:
            with session_factory.begin() as db:
                updated = db.execute(
                    update(OutboxEvent)
                    .where(
                        OutboxEvent.id == event_id,
                        OutboxEvent.status == "processing",
                        OutboxEvent.lease_owner == worker_id,
                        OutboxEvent.lease_expires_at > now,
                    )
                    .values(lease_expires_at=now + timedelta(seconds=lease_seconds))
                )
                if updated.rowcount != 1:
                    lost_event.set()
                    return
        except Exception:
            lost_event.set()
            logger.exception(
                "outbox lease renewal failed",
                extra={"event_id": str(event_id)},
            )
            return


def handle_extraction_event(
    db: Session,
    event: OutboxEvent,
    *,
    extractor: ClaimExtractor | None = None,
) -> None:
    if event.event_type != "extract_episode" or event.aggregate_type != "episode":
        raise ValueError("Unsupported outbox event")
    try:
        episode_id = uuid.UUID(str(event.payload["episode_id"]))
    except (KeyError, ValueError, TypeError) as error:
        raise ValueError("Invalid extraction event payload") from error
    if episode_id != event.aggregate_id:
        raise ValueError("Extraction event aggregate does not match payload")
    tenant = db.scalar(select(Tenant).where(Tenant.id == event.tenant_id))
    episode = db.scalar(
        select(Episode).where(
            Episode.id == episode_id, Episode.tenant_id == event.tenant_id
        )
    )
    if tenant is None or episode is None:
        raise ValueError("Extraction event source is unavailable")
    selected_extractor = extractor or GeminiClaimExtractor()
    extract_episode(
        db,
        tenant,
        episode_id,
        selected_extractor,
        getattr(selected_extractor, "model", settings.gemini_model),
    )


def run_worker(
    session_factory: sessionmaker[Session],
    worker_id: str,
    *,
    poll_seconds: float = 1.0,
    stop_event: Any = None,
    tenant_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
    exclude_event_ids: Collection[uuid.UUID] | None = None,
) -> None:
    import time

    while stop_event is None or not stop_event.is_set():
        processed = run_once(
            session_factory,
            worker_id,
            handle_extraction_event,
            tenant_id=tenant_id,
            event_id=event_id,
            exclude_event_ids=exclude_event_ids,
        )
        if not processed:
            time.sleep(poll_seconds)
