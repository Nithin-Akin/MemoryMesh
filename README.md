# MemoryMesh

MemoryMesh is a tenant-isolated memory service that stores original episodes,
extracts structured claims with source evidence, reconciles updates, and returns
answers with their claims, evidence, temporal qualifications, and unresolved
conflicts. Claim extraction uses the configured Gemini adapter. Retrieval,
conflict handling, and answerability policy are deterministic Python services.

## Architecture

- **API:** FastAPI, SQLAlchemy, Pydantic v2, and authenticated tenant membership.
- **Storage:** PostgreSQL is the source of truth for episodes, entities, claims,
  evidence, conflicts, decisions, audit records, history versions, and outbox
  events.
- **Extraction:** `POST /api/v1/ingestions` stores an original episode and an
  outbox event. The worker calls the configured extractor; verified evidence,
  claims, reconciliation state, and a completion audit are committed together.
- **Retrieval:** `POST /api/v1/memories/query` returns supported records and
  uncertainty metadata. Historical requests can use a tenant revision cursor;
  they do not reconstruct transaction history that was never versioned.
- **Review:** conflict inspection and reviewer decisions are tenant-scoped and
  audited. A reviewer decision records a human action; it does not prove truth.
- **UI:** `frontend/` is a Next.js archive UI for overview, ingestion, Ask,
  entities, timeline, and conflict review. It reads the backend API through a
  same-origin server proxy.

The system does not use vector databases, claim semantic entailment from lexical
evidence checks, or infer missing scope or validity dates. See
[`docs/FINAL_SYSTEM_STATUS.md`](docs/FINAL_SYSTEM_STATUS.md) for the verified
capabilities and limitations, and [`docs/PROJECT_BUILD_SPEC.md`](docs/PROJECT_BUILD_SPEC.md)
for product requirements.

## Local setup

Use a current Docker Compose plugin, Python 3.11, and Node.js 20.9 or later. Do
not overwrite an existing `.env`; for a new local installation, copy
`.env.example` once and replace every placeholder with unique strong secrets.
The example binds the Compose PostgreSQL service to loopback port **5433** and
the API to loopback port **8001**. Keep those isolated ports; do not point this
project at host PostgreSQL on port 5432.

```sh
cp .env.example .env   # only when .env does not already exist
docker compose up --build -d --wait
docker compose run --rm api python scripts/seed_demo_tenant.py
```

Bootstrap an initial owner only for a new installation with no active owner.
Set `MEMORYMESH_OWNER_EMAIL` and `MEMORYMESH_OWNER_PASSWORD` through a secure
operator environment, then run `docker compose run --rm api python scripts/create_initial_owner.py`.
The script refuses to replace an existing
owner. Never put credentials in source control or paste them into a report.

Check the local API:

```sh
curl -fsS http://127.0.0.1:8001/health/live
curl -fsS http://127.0.0.1:8001/ready
```

The worker is a separate Compose service. PostgreSQL persists in the named
`memorymesh_postgres` volume. Routine stops use `docker compose stop`; never use
`docker compose down -v` on a database that contains data. Compose applies the
Alembic head during startup. Inspect the migration plan and take a verified
backup before any production migration.

## Frontend

```sh
cd frontend
cp .env.example .env.local   # only if .env.local does not already exist
npm ci
npm run dev -- -p 3001
```

Open `http://localhost:3001`. The frontend server proxies API requests to
`http://localhost:8001` by default. To select another API origin, set the
server-only `MEMORYMESH_API_BASE_URL`; do not use a `NEXT_PUBLIC_*` variable for
secrets. Sign in through the UI. The short-lived access token stays in the
current tab's `sessionStorage`; logout or a 401 clears it.

## API examples

Protected examples below use `$TOKEN` as a placeholder for a short-lived token
obtained through the login flow. Do not put a real token in shell history.

Create an episode (replay the same key only for the same logical request):

```sh
curl -X POST http://127.0.0.1:8001/api/v1/ingestions -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"content":"Alex Rivera works at Cedar Systems.","source_type":"user_statement","idempotency_key":"example-entry-001"}'
```

Ask a question and request evidence-backed records:

```sh
curl -X POST http://127.0.0.1:8001/api/v1/memories/query -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"query":"Where does Alex Rivera work?","limit":10}'
```

For a historical system snapshot, include `known_as_of_revision` from a tenant
history event. Valid time is separate and can be requested with
`as_of_valid_time`:

```json
{
  "query": "Where did Alex Rivera work?",
  "entity_name": "Alex Rivera",
  "predicate": "worked at",
  "as_of_valid_time": "2025-06-01T00:00:00Z",
  "known_as_of_revision": 42
}
```

List open conflict cases and inspect one case with its competing claims and
source evidence:

```sh
curl -H "Authorization: Bearer $TOKEN" \
  'http://127.0.0.1:8001/api/v1/conflicts?status=open&limit=20&offset=0'
curl -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8001/api/v1/conflicts/$CONFLICT_ID"
```

Reviewer actions use the conflict-resolution endpoints and require an
authorized role. A request body cannot select a tenant; the API derives tenant
access from authenticated membership.

## Verification

Backend tests require disposable PostgreSQL. Use the repository's isolated test
runner from `backend/` and explicitly set its `DATABASE_URL` to the Compose
database on port 5433; the runner creates and destroys only its generated test
database. Do not run the test runner against production data. The current
verified suite and live deployment state are recorded in
[`docs/FINAL_SYSTEM_STATUS.md`](docs/FINAL_SYSTEM_STATUS.md).

Frontend checks:

```sh
cd frontend
npm run lint
npm run typecheck
npm test
npm run build
```

For the repeatable presentation flow, see
[`docs/FINAL_DEMO_SCRIPT.md`](docs/FINAL_DEMO_SCRIPT.md).
