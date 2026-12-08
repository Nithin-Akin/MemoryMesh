import json
import logging

from app.core.logging import JsonLogFormatter, request_id_context


def test_json_formatter_preserves_safe_operational_context():
    request_id = "5c0f8be1-1d5a-4214-9274-52d46ddaa4e9"
    token = request_id_context.set(request_id)
    try:
        record = logging.LogRecord(
            "memorymesh.worker",
            logging.ERROR,
            __file__,
            12,
            "outbox event processing failed",
            (),
            None,
        )
        record.event_id = "event-123"
        record.tenant_id = "tenant-123"
        record.error_type = "ExtractionProviderError"
        record.error_reason = "gemini_timeout"
        record.extraction_error_category = "invalid_type"
        record.extraction_field_path = "claims.0.subject_name"
        record.extraction_expected = "non-empty string, at most 255 characters"
        record.extracted_value = "private extracted value"
        record.attempt = 3
        record.delivery_status = "retry_scheduled"
        record.db_sqlstate = "42501"
        record.db_table = "episodes"
        record.db_column = None
        record.db_constraint = None
        record.db_message = "sensitive raw database message"
        rendered = JsonLogFormatter().format(record)
    finally:
        request_id_context.reset(token)

    payload = json.loads(rendered)
    assert payload["request_id"] == request_id
    assert payload["event_id"] == "event-123"
    assert payload["tenant_id"] == "tenant-123"
    assert payload["error_type"] == "ExtractionProviderError"
    assert payload["error_reason"] == "gemini_timeout"
    assert payload["extraction_error_category"] == "invalid_type"
    assert payload["extraction_field_path"] == "claims.0.subject_name"
    assert payload["extraction_expected"] == "non-empty string, at most 255 characters"
    assert payload["attempt"] == 3
    assert payload["delivery_status"] == "retry_scheduled"
    assert payload["db_sqlstate"] == "42501"
    assert payload["db_table"] == "episodes"
    assert "db_message" not in payload
    assert "sensitive raw database message" not in rendered
    assert "private extracted value" not in rendered
    assert payload["message"] == "outbox event processing failed"
