"""Operator-controlled legacy history baseline workflow.

Run with a migration-owner database URL. Each mutation is committed atomically;
the ``unfreeze`` action is deliberately separate from validation.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.core.config import settings
from app.models.history_cutover import TenantHistoryBaselineManifest
from app.services.history_cutover_service import (
    backfill_tenant_history_batch,
    begin_tenant_history_cutover,
    get_tenant_history_cutover,
    prepare_tenant_history_baseline,
    unfreeze_tenant_history_writes,
    validate_tenant_history_baseline,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("status", "begin", "prepare", "backfill", "validate", "unfreeze"),
    )
    parser.add_argument("tenant_id", type=uuid.UUID)
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()

    engine = create_engine(settings.database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with Session.begin() as db:
            if args.action == "begin":
                gate = begin_tenant_history_cutover(db, args.tenant_id)
            elif args.action == "prepare":
                gate = prepare_tenant_history_baseline(db, args.tenant_id)
            elif args.action == "backfill":
                count = backfill_tenant_history_batch(
                    db, args.tenant_id, batch_size=args.batch_size
                )
                print(json.dumps({"processed": count}))
                return
            elif args.action == "validate":
                gate = validate_tenant_history_baseline(db, args.tenant_id)
            elif args.action == "unfreeze":
                gate = unfreeze_tenant_history_writes(db, args.tenant_id)
            else:
                gate = get_tenant_history_cutover(db, args.tenant_id)
                count = db.query(TenantHistoryBaselineManifest).filter_by(
                    tenant_id=args.tenant_id
                ).count()
                pending = db.query(TenantHistoryBaselineManifest).filter_by(
                    tenant_id=args.tenant_id, processed_at=None
                ).count()
                print(json.dumps({
                    "tenant_id": str(args.tenant_id),
                    "status": gate.status,
                    "baseline_revision": gate.baseline_revision,
                    "manifest_count": gate.manifest_count,
                    "manifest_rows": count,
                    "pending_rows": pending,
                    "manifest_sha256": gate.manifest_sha256,
                    "ready_at": gate.ready_at.isoformat() if gate.ready_at else None,
                }, indent=2))
                return
            print(json.dumps({
                "tenant_id": str(gate.tenant_id),
                "status": gate.status,
                "baseline_revision": gate.baseline_revision,
                "manifest_count": gate.manifest_count,
                "manifest_sha256": gate.manifest_sha256,
            }, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
