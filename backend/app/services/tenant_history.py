import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

_SESSION_ASSIGNMENT_KEY = "memorymesh_tenant_history_assignment"


@dataclass(frozen=True)
class TenantRevisionAssignment:
    tenant_id: uuid.UUID
    revision: int
    system_timestamp: datetime
    operation_id: uuid.UUID
    operation_type: str


def allocate_tenant_revision(
    db: Session,
    tenant_id: uuid.UUID,
    operation_type: str,
    *,
    operation_id: uuid.UUID | None = None,
) -> TenantRevisionAssignment:
    """Allocate one revision for this tenant and root transaction.

    The tenant clock row remains locked until commit, which serializes committed
    revisions. Repeated callers in the same transaction share the assignment.
    Successful no-op/idempotent write replays consume a revision too; an
    operation that never reaches this allocator does not.
    """
    if not db.in_transaction():
        raise RuntimeError("Tenant revisions must be allocated inside a transaction")
    if db.get_nested_transaction() is not None:
        raise RuntimeError("Tenant revision allocation does not support nested transactions")
    if not operation_type.strip() or len(operation_type) > 100:
        raise ValueError("operation_type must contain 1 to 100 characters")

    transaction = db.get_transaction()
    cached = db.info.get(_SESSION_ASSIGNMENT_KEY)
    if cached is not None and cached[0] is transaction:
        assignment = cached[1]
        if assignment.tenant_id != tenant_id:
            raise ValueError("A transaction cannot mutate multiple tenants")
        if operation_id is not None and assignment.operation_id != operation_id:
            raise ValueError("A transaction cannot use multiple operation IDs")
        return assignment

    operation_id = operation_id or uuid.uuid4()
    allocated = db.execute(
        text(
            "SELECT revision, system_timestamp "
            "FROM memorymesh_allocate_tenant_revision(:tenant_id, :operation_id, :operation_type)"
        ),
        {
            "tenant_id": tenant_id,
            "operation_id": operation_id,
            "operation_type": operation_type,
        },
    ).one_or_none()
    if allocated is None:
        raise ValueError("Tenant does not exist or its history clock could not be advanced")

    assignment = TenantRevisionAssignment(
        tenant_id=tenant_id,
        revision=allocated.revision,
        system_timestamp=allocated.system_timestamp,
        operation_id=operation_id,
        operation_type=operation_type,
    )
    db.info[_SESSION_ASSIGNMENT_KEY] = (transaction, assignment)
    return assignment
