"""Small standard-library JSON logging setup for API and worker processes."""

import contextvars
import json
import logging
from datetime import UTC, datetime

request_id_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "memorymesh_request_id", default=None
)

_STRUCTURED_FIELDS = (
    "event_id",
    "tenant_id",
    "error_type",
    "error_reason",
    "extraction_error_category",
    "extraction_field_path",
    "extraction_expected",
    "attempt",
    "delivery_status",
    "db_sqlstate",
    "db_table",
    "db_column",
    "db_constraint",
    "http_method",
    "http_path",
    "http_status",
    "duration_ms",
    "candidate_count",
    "claim_count",
    "evidence_count",
    "conflict_count",
    "candidate_channels",
    "candidate_truncated",
    "evidence_truncated",
    "stage_durations_ms",
)


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = request_id_context.get()
        if request_id is not None:
            payload["request_id"] = request_id
        for field in _STRUCTURED_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"), default=str)


def configure_logging() -> None:
    for logger_name in ("memorymesh.api", "memorymesh.worker"):
        logger = logging.getLogger(logger_name)
        if not any(
            isinstance(handler.formatter, JsonLogFormatter)
            for handler in logger.handlers
        ):
            handler = logging.StreamHandler()
            handler.setFormatter(JsonLogFormatter())
            logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
