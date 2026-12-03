
# MemoryMesh — Project Documentation

MemoryMesh is a conflict-aware, long-term AI memory system designed to preserve facts over time, identify contradictions, track changes, and retrieve reliable information with evidence.

## Project structure

```text
MemoryMesh/
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── db/
│   │   └── models/
│   ├── alembic/
│   ├── tests/
│   ├── requirements.txt
│   └── alembic.ini
├── docs/
│   ├── PROJECT_BUILD_SPEC.md
│   ├── RESEARCH_REFERENCES.md
│   └── README.md
└── .gitignore
```

## Documentation

- `PROJECT_BUILD_SPEC.md` — Product requirements, architecture, implementation plan, acceptance criteria, and coding-agent instructions.
- `RESEARCH_REFERENCES.md` — Relevant research papers, repositories, benchmarks, and architecture lessons.
- `README.md` — Project structure, current implementation status, and development guidance.

## Current implementation status

### Backend foundation

- FastAPI application and health endpoint.
- PostgreSQL 17 database.
- SQLAlchemy models and Alembic migrations.
- Environment-based configuration.
- Database connection verification.
- Pytest-based health checks.

### Database schema

The initial migration creates ten application tables:

| Table | Purpose |
|---|---|
| tenants | Tenant records |
| episodes | Original memory/source records |
| entities | Normalized entities |
| claims | Structured facts and temporal validity |
| evidence | Claim-to-source provenance |
| conflict_cases | Detected memory conflicts |
| conflict_case_claims | Claims associated with conflicts |
| memory_decisions | Conflict-resolution decisions |
| audit_events | Auditable system actions |
| outbox_events | Transactional event records |

The schema includes tenant-scoped composite foreign keys, validation constraints, and targeted indexes.

### Verified foundation

- Initial Alembic migration applied successfully.
- Database integrity and cross-tenant relationship tests passed.
- Health endpoint tests passed.
- Index and query-plan review completed.
- Synthetic performance checks completed using 30,000 records per tested dataset.

Performance measurements are local development results, not production guarantees.

## Architecture principles

1. PostgreSQL is the source of truth.
2. Preserve original episodes and evidence.
3. Keep conflict decisions explicit and auditable.
4. Track when facts are valid.
5. Enforce tenant boundaries in application queries.
6. Prefer deterministic policies for conflict resolution.
7. Use LLMs for extraction and reasoning where justified, not as the sole authority for memory decisions.
8. Add infrastructure only when measurable requirements justify it.

## Deliberately deferred

Do not introduce these components without a demonstrated need:

- Redis and distributed workers.
- Neo4j.
- pgvector or external vector databases.
- Kubernetes and microservices.
- Elaborate authentication and role-management systems.
- Unnecessary abstraction layers.

Prioritize correctness, evidence provenance, temporal reasoning, conflict handling, and measurable retrieval quality.

## Development guidance

This is an existing Git repository with an established backend and database foundation.

Any coding agent working on this project must:

1. Inspect the existing repository before making changes.
2. Read `PROJECT_BUILD_SPEC.md` and `RESEARCH_REFERENCES.md`.
3. Preserve working code, database models, and migrations.
4. Avoid recreating or redesigning completed infrastructure without justification.
5. Implement features incrementally.
6. Add tests for every important behavior.
7. Run the relevant tests after implementation.
8. Report changed files, commands executed, test results, and known limitations.

The objective is a reliable, demonstrable memory engine—not an unnecessarily complicated technology showcase.
