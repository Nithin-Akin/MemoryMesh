"""Narrow database operation for closing immutable history versions."""

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.tenant_history import TenantRevisionAssignment

_VERSION_KIND = {
    "claim": "claim_versions",
    "conflict": "conflict_case_versions",
    "decision": "memory_decision_versions",
    "entity_alias": "entity_alias_versions",
}


def close_history_version(
    db: Session,
    assignment: TenantRevisionAssignment,
    version_kind: str,
    version_id: uuid.UUID,
) -> None:
    """Close one current version at this transaction's allocated tenant point.

    The database function only permits a boundary update on a fixed allowlist
    of historical version tables. Payload immutability remains enforced by the
    existing table triggers.
    """
    if version_kind not in _VERSION_KIND:
        raise ValueError("Unsupported historical version kind")
    db.execute(
        text(
            "SELECT public.memorymesh_close_history_version("
            ":version_kind, :tenant_id, :version_id, :revision, :system_timestamp)"
        ),
        {
            "version_kind": version_kind,
            "tenant_id": assignment.tenant_id,
            "version_id": version_id,
            "revision": assignment.revision,
            "system_timestamp": assignment.system_timestamp,
        },
    )
