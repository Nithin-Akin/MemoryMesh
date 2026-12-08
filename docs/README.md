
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
├── frontend/          # Next.js archive interface
├── docs/
│   ├── PROJECT_BUILD_SPEC.md
│   ├── RESEARCH_REFERENCES.md
│   └── README.md
└── .gitignore
```

## Documentation

- `PROJECT_BUILD_SPEC.md` — Product requirements, architecture, implementation plan, acceptance criteria, and coding-agent instructions.
- `RESEARCH_REFERENCES.md` — Relevant research papers, repositories, benchmarks, and architecture lessons.
- Root `README.md` — Current setup, architecture, API examples, and demo entry point.
- `FINAL_SYSTEM_STATUS.md` — Evidence-based release status and known limitations.
- `FINAL_DEMO_SCRIPT.md` — Repeatable live demonstration flow.

## Current implementation status

### Backend foundation

- FastAPI application with liveness, readiness and health endpoints.
- PostgreSQL 17 database.
- SQLAlchemy models and Alembic migrations.
- Environment-based configuration.
- Database connection verification.
- JWT authentication and tenant membership authorization.
- A PostgreSQL-backed outbox worker with leases, retry/backoff and durable failure state.
- Read-only retrieval, deterministic answerability policy, conflict review, audit, and historical revision APIs.
- Next.js archive interface connected to the tenant-scoped API.
- Pytest-based PostgreSQL integration checks.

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

## Deterministic policy evaluation

Run the current synthetic policy evaluation from the backend directory:

```sh
python scripts/evaluate_scenarios.py --output evaluation/reports/run.json
```

The policy runner validates 72 labelled deterministic scenarios and compares
MemoryMesh policy behavior with append-only and latest-write-wins baselines. To
include PostgreSQL-backed cases for tenant isolation, exact-revision historical
replay, duplicate merge and retraction, run:

```sh
python scripts/evaluate_full.py --output evaluation/reports/full-run.json
```

This creates and removes a fresh disposable PostgreSQL database, applies the
migrations there, and writes a combined 96-scenario report. The database role
used by the configured `DATABASE_URL` must be able to create and drop databases.
These synthetic evaluations are not an external or production benchmark.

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

## Local and production-like backend deployment

The repository includes Dockerfiles for the API, worker, and frontend and a Compose stack for
PostgreSQL, migrations, the API, worker, and frontend. Fresh Compose initialization
creates separate legacy and versioned runtime roles; migrations use the bootstrap
database account, while the API and worker use only the versioned runtime role. From the
repository root:

```sh
cp .env.example .env # only if .env does not already exist
# Replace the database password with at least 32 random alphanumeric characters
# and set separate legacy and versioned runtime database passwords.
# Replace the JWT secret with at least 32 random bytes.
docker compose up --build -d
docker compose run --rm api python scripts/seed_demo_tenant.py
docker compose run --rm api python scripts/create_initial_owner.py
```

Set the owner email and password through a secure operator environment, not as
literal command-line arguments. The local authentication helper prompts without
echoing the password and stores short-lived tokens in a private mode-0600 file.

The Compose API and PostgreSQL ports bind to loopback only. For a production
deployment, place them behind a TLS-terminating ingress/firewall and expose only
the API through that ingress; do not publish the database port externally. The
container image installs pinned runtime requirements only. Developer tools and
tests remain in `requirements.txt`.

The seed and owner commands are explicit operator actions; startup does not create
accounts or print credentials. Set `GOOGLE_API_KEY` to enable worker-based Gemini
extraction. Transient provider failures use bounded exponential retries; permanent
provider, schema, or evidence failures are recorded for operator review. Check
`http://localhost:8001/ready` before using the API. Readiness requires a database
connection and Alembic head `91b5c7e2a640`, including the runtime write-privilege
hardening. The frontend is served on
`http://localhost:3001` by default, and PostgreSQL binds to loopback port 5433.
`APP_ENV` defaults to production; set `APP_ENV=development` only for an isolated
local environment. Development mode enables the demo-tenant authentication
bypass. Production startup rejects a missing, short, or example JWT secret. The
API does not implement login throttling: a production ingress must rate-limit
`POST /api/v1/auth/login` and enforce TLS, request and connection limits. Add
monitoring and tested backup/restore procedures before serving production data.

For an isolated development stack, prepare `.env` as above and start Compose in
development mode. The backend and worker still run in containers, and the
development-only tenant bypass is enabled:

```sh
APP_ENV=development docker compose up --build -d --wait
docker compose run --rm api python scripts/seed_demo_tenant.py
```

For a production-like Compose stack, keep `APP_ENV=production` in `.env` and use
the production startup commands above. Put an externally managed TLS ingress and
firewall in front of the API; the Compose ports bind to loopback and are not an
internet-facing production ingress. After explicit seed and owner setup, check
`http://localhost:8001/ready`. The API and worker use the versioned restricted
database role. Stop the stack with `docker compose stop`; do not remove the
persistent database volume as part of routine shutdown.

Compose runs `alembic upgrade head` against the named persistent volume. For a
volume created before the versioned runtime role existed, stop the API and worker,
set both runtime passwords in `.env`, start the database, run the role provisioning
script, then run the migration service before starting the new API and worker:

```sh
docker compose stop api worker
docker compose up -d db
docker compose exec db /docker-entrypoint-initdb.d/01-create-runtime-role.sh
docker compose run --rm migrate
docker compose up -d api worker
```

The role script does not recreate the volume. It creates or updates both runtime
role passwords, grants the versioned role the application permissions and removes
DML/default-sequence privileges from the old
`memorymesh_runtime` role. The API and worker use `memorymesh_versioned_runtime`;
old binaries using the legacy role cannot resume memory writes. Never run a
downgrade to recover a deployment.

## Controlled legacy history baseline

Migration `c2d8e4a71f90` installs a database write fence and deferred version-write
checks. It does **not** start a baseline automatically and has not been run against
the user's pre-existing local database. Historical reads report legacy gaps until
an operator chooses to run a tenant baseline. The operation requires a database
role that owns the application tables; it closes writes per tenant, captures a
stable manifest, checkpoints claim/conflict/decision batches, verifies hashes and
version coverage, and leaves the gate in `ready`. Historical reads and writes stay
paused until a separate `unfreeze` action. Failure leaves the tenant fenced and
the batch checkpoint can be retried. Old audit rows with no tenant revision remain
unversioned; a baseline does not invent their past ordering or make that audit
history complete.

From `backend/`, with `DATABASE_URL` set to the table-owning migration/operator
connection for the intended database, use these commands only during an approved
maintenance window. Review `status` between steps and do not point them at a
database that is not the intended tenant store:

```sh
python scripts/history_cutover.py status TENANT_UUID
python scripts/history_cutover.py begin TENANT_UUID
python scripts/history_cutover.py prepare TENANT_UUID
python scripts/history_cutover.py backfill TENANT_UUID --batch-size 100
# Repeat backfill until it reports {"processed": 0}.
python scripts/history_cutover.py validate TENANT_UUID
# Review status/manifest results before explicitly reopening writes.
python scripts/history_cutover.py unfreeze TENANT_UUID
```

These actions are deliberately separate and are not part of application startup.
An incomplete legacy audit log remains a limitation even after a baseline.
Seed and owner bootstrap remain explicit operator actions; the deployment must
not be described as production-ready.

## Deliberately deferred

Do not introduce these components without a demonstrated need:

- Redis and distributed queues (the current worker coordinates through PostgreSQL).
- Neo4j.
- pgvector or external vector databases.
- Kubernetes and microservices.
- Background scheduling beyond the current PostgreSQL outbox worker and its retry lifecycle.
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
