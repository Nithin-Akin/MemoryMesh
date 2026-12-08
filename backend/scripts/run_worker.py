import signal
import uuid
from os import environ
from threading import Event

from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.services.outbox_worker import run_worker


def main() -> None:
    configure_logging()
    tenant_value = environ.get("MEMORYMESH_WORKER_TENANT_ID", "").strip()
    event_value = environ.get("MEMORYMESH_WORKER_EVENT_ID", "").strip()
    excluded_value = environ.get("MEMORYMESH_WORKER_EXCLUDE_EVENT_IDS", "").strip()
    try:
        tenant_id = uuid.UUID(tenant_value) if tenant_value else None
        event_id = uuid.UUID(event_value) if event_value else None
        excluded_event_ids = {
            uuid.UUID(value.strip())
            for value in excluded_value.split(",")
            if value.strip()
        }
    except ValueError:
        raise SystemExit("Worker scope identifiers must be valid UUIDs.") from None
    if (event_id is not None or excluded_event_ids) and tenant_id is None:
        raise SystemExit(
            "Tenant-scoped event filters require MEMORYMESH_WORKER_TENANT_ID."
        )
    if event_id is not None and excluded_event_ids:
        raise SystemExit(
            "Set MEMORYMESH_WORKER_EVENT_ID or "
            "MEMORYMESH_WORKER_EXCLUDE_EVENT_IDS, not both."
        )
    stop_event = Event()
    signal.signal(signal.SIGTERM, lambda *_args: stop_event.set())
    signal.signal(signal.SIGINT, lambda *_args: stop_event.set())
    run_worker(
        SessionLocal,
        f"worker-{uuid.uuid4()}",
        stop_event=stop_event,
        tenant_id=tenant_id,
        event_id=event_id,
        exclude_event_ids=excluded_event_ids,
    )


if __name__ == "__main__":
    main()
