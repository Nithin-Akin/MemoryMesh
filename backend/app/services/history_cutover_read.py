from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session


def lock_tenant_history_cutover_for_read(db: Session, tenant_id: uuid.UUID) -> str | None:
    """Acquire the cutover gate's shared row lock without granting table UPDATE.

    The SECURITY DEFINER database function performs the same ``FOR SHARE``
    operation as the former ORM query. The lock remains held until the caller's
    transaction ends, so a cutover's ``FOR UPDATE`` cannot fence the tenant
    while this read snapshot is being evaluated.
    """
    return db.scalar(
        text(
            "SELECT public.memorymesh_lock_history_cutover_for_read(:tenant_id)"
        ),
        {"tenant_id": tenant_id},
    )
