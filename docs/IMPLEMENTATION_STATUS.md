
# MemoryMesh — Implementation Status

Last updated: December 2026

This document records the actual implementation state of MemoryMesh. It distinguishes completed infrastructure from functionality that still needs to be developed.

## 1. Completed infrastructure

### Backend

- FastAPI application initialized.
- Root endpoint implemented.
- Database health endpoint implemented.
- Environment-based configuration using Pydantic Settings.
- SQLAlchemy database engine configured.
- PostgreSQL connection verified.

### Database

- PostgreSQL 17 configured.
- SQLAlchemy models implemented.
- Initial Alembic migration created and successfully applied.
- Ten application tables created.
- UUID primary keys and timestamp mixins implemented.
- JSONB fields used for flexible metadata.

### Database tables

| Table | Implemented purpose |
|---|---|
| tenants | Tenant records |
| episodes | Original memory/source records |
| entities | Normalized entities |
| claims | Structured claims and validity periods |
| evidence | Claim-to-source provenance |
| conflict_cases | Conflict records |
| conflict_case_claims | Conflict-to-claim associations |
| memory_decisions | Recorded resolution decisions |
| audit_events | Auditable system actions |
| outbox_events | Transactional event records |

## 2. Integrity and reliability

The following database behaviors have been verified:

- Cross-tenant claim/entity relationships are rejected.
- Cross-tenant evidence relationships are rejected.
- Cross-tenant conflict and decision relationships are rejected.
- Claim confidence and validity-period constraints work.
- Conflict status and severity constraints work.
- Decision type and confidence constraints work.
- Invalid outbox statuses and negative attempt counts are rejected.
- Outbox lifecycle transitions were manually verified.
- Database transactions correctly roll back test data.

Composite tenant-scoped foreign keys enforce relationship integrity. They do not automatically enforce tenant isolation on SELECT queries. Application-level tenant filtering is still required.

## 3. Temporal data foundation

Claims currently support:

- `valid_from`
- `valid_to`
- `recorded_at`

This provides a foundation for tracking when claims are considered valid and when they were recorded.

However, a complete bitemporal query and historical retrieval system has not been implemented.

Do not assume that temporal retrieval is already available.

## 4. Performance review

A controlled local benchmark was conducted using synthetic datasets containing:

- 30,000 entities
- 30,000 claims
- 30,000 outbox events
- Three tenants

Query plans and indexes were inspected.

Selected local measurements:

| Query | Observed execution time |
|---|---:|
| Entity lookup | 0.022 ms |
| Direct-ID current claim lookup | 0.015 ms |
| Claims by predicate/status | 0.984 ms |
| Pending outbox retrieval | 0.024 ms |

These are local synthetic benchmark results, not production performance guarantees.

Existing indexes should not be redesigned without measured evidence.

## 5. Automated testing

The existing automated pytest suite contains three health/database tests:

- Root endpoint test.
- Health endpoint test.
- Database connection test.

All three passed.

Additional database integrity and cross-tenant checks were manually executed against PostgreSQL and passed. They are not necessarily represented as automated regression tests yet.

## 6. Not implemented yet

The following are core development tasks, not completed features.

### Memory ingestion

- Natural-language episode ingestion API is implemented at `POST /api/v1/ingestions`.
- Original content is persisted in `episodes`; `GET /api/v1/ingestions/{id}` returns it within the configured tenant.
- Tenant context is currently resolved from the server-side `DEMO_TENANT_SLUG` setting. Clients cannot choose a tenant in the request body.
- `backend/scripts/seed_demo_tenant.py` creates that configured tenant idempotently; it refuses to silently reactivate a suspended tenant.
- Optional idempotency keys are unique per tenant. Repeating a key with identical input returns the existing episode; reusing it for different input returns `409`.
- Episode occurrence time is optional and timezone-aware when supplied.
- The follow-up migration `8c12a4d9e6f1` adds this support without changing the applied initial migration.
- Structured-claim ingestion remains unimplemented.
- Structured claim extraction.
- Pydantic validation of extracted claims.
- Entity normalization and deduplication.

### Conflict detection and resolution

- Detection of contradictory claims.
- Deterministic ADD, MERGE, COEXIST, SUPERSEDE, REJECT, and NEEDS_REVIEW policies.
- Conflict case creation workflow.
- Explicit decision-making service.
- Decision audit trail integration.

### Retrieval

- Tenant-scoped memory retrieval API.
- Temporal filtering.
- Evidence-backed retrieval.
- Conflict-aware answer generation.
- Historical memory queries.
- Abstention when evidence is insufficient or contradictory.

### Background processing

- Actual outbox consumer/worker.
- Retry and failure-handling workflow.
- Reliable asynchronous extraction pipeline.

The outbox database table exists, but a complete background processing system does not.

### User interface

- Memory explorer.
- Claim history view.
- Conflict review interface.
- Evidence inspection.
- Decision visualization.

## 7. Architecture decisions

The following decisions are intentional:

1. PostgreSQL remains the source of truth.
2. Preserve original episodes and evidence.
3. Keep conflict decisions explicit and auditable.
4. Use deterministic policies for critical conflict operations.
5. Use LLMs for structured extraction and assistance, not as the sole authority for conflict decisions.
6. Enforce tenant isolation in application-level queries.
7. Keep the initial system as a modular monolith.
8. Add infrastructure only when a demonstrated requirement justifies it.

### Deferred technologies

Do not introduce these without a measurable reason:

- Redis
- Neo4j
- pgvector or external vector databases
- Kubernetes
- Microservices
- Elaborate authentication infrastructure

## 8. Instructions for the next implementation phase

The next coding phase should build on the existing database foundation.

Before implementation:

1. Inspect the complete repository.
2. Read `PROJECT_BUILD_SPEC.md`.
3. Read `RESEARCH_REFERENCES.md`.
4. Read this implementation status document.
5. Inspect the existing models, migrations, and tests.

Do not recreate the database schema or replace existing infrastructure without a clear technical reason.

Prioritize a working vertical slice:

**Ingestion → Evidence → Claim extraction → Conflict detection → Deterministic decision → Retrieval**

Every important operation should have tests, tenant-isolation checks, and auditable outcomes.

The objective is correctness and demonstrable functionality, not unnecessary infrastructure.

## 9. Current implementation slice and validation

The first ingestion slice adds server-resolved demo-tenant context, tenant-scoped episode persistence and lookup, request validation, and idempotency. Unit tests cover persistence, idempotency, invalid timestamps/content, and not-found lookup behavior.

The new unit tests pass. The full test run reports **6 passed, 2 failed**: both failures are the pre-existing health/database checks because PostgreSQL is unreachable in the current environment. Ruff passes for the new/modified application and migration files when FastAPI's standard dependency-injection `B008` rule is ignored. The Alembic graph reports `8c12a4d9e6f1` as the sole head; applying the migration could not be verified without a running database.

Known limitations: run `PYTHONPATH=. .venv/bin/python scripts/seed_demo_tenant.py` from `backend` after the database is available. This is a controlled demo context, not user authentication. The API does not yet extract claims or enqueue background processing, so `received` only means the source episode was stored.
