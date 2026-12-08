<div align="center">

# MemoryMesh

### Conflict-aware memory with evidence attached.

**A tenant-isolated memory engine that turns notes into traceable claims, keeps their history, and shows when stored records disagree.**

[![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Next.js](https://img.shields.io/badge/UI-Next.js-black?logo=nextdotjs&logoColor=white)](https://nextjs.org/)

<br />

**Preserve the source. Track the change. Explain the answer.**

</div>

---

## The problem

Useful facts are spread across notes, documents, and conversations. Ordinary
search can find text, but it does not reliably explain which record supports an
answer, when that record applies, or what to do when two records disagree.

MemoryMesh is a memory infrastructure prototype for that gap. It stores the
original episode, extracts structured claims, attaches exact source passages,
and makes uncertainty visible during retrieval.

## At a glance

| Capability | How MemoryMesh handles it |
|---|---|
| **Provenance** | Original episode text is preserved; evidence points from claims back to source passages. |
| **Extraction** | Gemini proposes structured claims; Pydantic validates the shape and a strict verifier checks quote grounding. |
| **Conflict handling** | Deterministic reconciliation preserves incompatible records for inspection instead of silently selecting a winner. |
| **Time and history** | Valid time is distinct from version/revision history; historical coverage is reported honestly. |
| **Answers** | A deterministic policy returns an answer, qualified answer, clarification, or abstention with records and evidence. |
| **Tenant security** | The API derives tenant access from authenticated membership and scopes database operations server-side. |

## Architecture

```mermaid
flowchart LR
    Person[Person] --> UI[Next.js archive UI]
    UI --> Proxy[Same-origin API proxy]
    Proxy --> API[FastAPI application]
    API --> Auth[JWT and tenant membership]
    API --> DB[(PostgreSQL)]
    API --> Retrieval[Retrieval and answer policy]
    Retrieval --> DB
    API --> Queue[(Transactional outbox)]
    Queue --> Worker[Background worker]
    Worker --> Gemini[Gemini adapter]
    Gemini --> Worker
    Worker --> Validate[Schema and evidence checks]
    Validate --> Reconcile[Deterministic reconciliation]
    Reconcile --> DB
```

PostgreSQL is the source of truth. The outbox makes ingestion durable before
the worker calls the provider. Extraction, evidence, reconciliation, and the
completion audit are persisted transactionally; provider output is never
treated as fact merely because a model returned it.

### Ingestion and extraction

```mermaid
sequenceDiagram
    actor User
    participant UI as Next.js UI
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Worker as Outbox worker
    participant Gemini as Gemini adapter

    User->>UI: Submit a note
    UI->>API: POST /api/v1/ingestions
    API->>DB: Store episode + outbox event
    API-->>UI: 202 Accepted (queued)
    Worker->>DB: Claim eligible event
    Worker->>Gemini: Request structured extraction
    Gemini-->>Worker: Candidate claim JSON
    Worker->>Worker: Pydantic validation
    Worker->>Worker: Verify exact quote in original episode
    Worker->>DB: Persist entities, claims, evidence, reconciliation and audit
    UI->>API: GET /api/v1/ingestions/{episode_id}
    API-->>UI: Current processing status
```

If provider output is malformed or evidence cannot be grounded, extraction is
rejected and the original episode remains stored. The UI reports the actual
processing state; `queued` means accepted for processing, not successfully
extracted.

### Ask and answer flow

```mermaid
flowchart LR
    Q[Question + optional filters] --> API[Authenticated API]
    API --> Tenant[Tenant-scoped retrieval]
    Tenant --> Candidate[Claims, evidence, conflicts and history]
    Candidate --> Time[Status and valid-time policy]
    Time --> Policy[Deterministic answerability policy]
    Policy --> Result{Decision}
    Result -->|Enough supported evidence| Answer[ANSWER]
    Result -->|Uncertainty or disagreement| Qualified[QUALIFIED_ANSWER]
    Result -->|Question needs narrowing| Clarify[CLARIFY]
    Result -->|No reliable support| Abstain[ABSTAIN]
    Answer --> UI[Claims + source passages + metadata]
    Qualified --> UI
    Clarify --> UI
    Abstain --> UI
```

Answer generation does not call an LLM. Retrieval and answerability are
deterministic Python services, and responses include supporting records,
evidence, conflict context, temporal qualifications, and retrieval-completeness
metadata.

### Data model at a glance

```mermaid
erDiagram
    TENANT ||--o{ EPISODE : owns
    TENANT ||--o{ ENTITY : contains
    TENANT ||--o{ CLAIM : contains
    ENTITY ||--o{ CLAIM : subject_of
    EPISODE ||--o{ EVIDENCE : source_for
    CLAIM ||--o{ EVIDENCE : supported_by
    CLAIM }o--o{ CONFLICT_CASE : associated_with
    TENANT ||--o{ AUDIT_EVENT : records
    TENANT ||--o{ OUTBOX_EVENT : schedules
    CLAIM ||--o{ CLAIM_VERSION : snapshots
    CONFLICT_CASE ||--o{ CONFLICT_CASE_VERSION : snapshots
```

The domain separates **valid time** (when a claim applies in the modeled
world) from **system history** (the tenant revision and logical timestamp at
which a version is recorded). A logical timestamp is not a guarantee of exact
database commit visibility, and legacy history is not invented.

## Technology

| Layer | Technologies |
|---|---|
| Web application | Next.js, React, TypeScript |
| API and services | Python 3.11, FastAPI, Pydantic v2, SQLAlchemy |
| Persistence and schema | PostgreSQL, Alembic |
| Extraction provider | Configured Gemini model through a separate HTTPX adapter |
| Async processing | PostgreSQL outbox and worker; no separate broker required |
| Local environment | Docker Compose |

## Repository map

```text
backend/
  app/api/             FastAPI routes and authentication dependencies
  app/integrations/    Provider adapters (Gemini)
  app/models/          SQLAlchemy domain and history models
  app/schemas/         Pydantic request/response contracts
  app/services/        Extraction, retrieval, policy, reconciliation, audit
  alembic/             Database migrations
  evaluation/          Scenario datasets and evaluation runners
  tests/               PostgreSQL-backed backend tests
frontend/
  app/                 Archive, Ask, index, chronology and review pages
  components/          Shared interface components
  lib/                 API client, auth state and display helpers
docs/                  Design, implementation status and demo runbook
compose.yaml           Local API, worker, migration and PostgreSQL services
```

## Run locally

### Docker Compose

Requirements: Docker with the Compose plugin. For a new checkout, create `.env`
from the example and replace its placeholders with unique strong values. Do
not overwrite an existing `.env`.

```sh
cp .env.example .env   # only if .env does not already exist
docker compose up --build -d --wait
docker compose run --rm api python scripts/seed_demo_tenant.py
```

Compose starts PostgreSQL, applies the Alembic head, and starts the API,
frontend, and worker. The supplied example uses loopback ports **5433** for
PostgreSQL, **8001** for the API, and **3001** for the UI. Keep the database
isolated from host PostgreSQL on port 5432. The database persists in the
`memorymesh_postgres` named volume.

Create the first owner only on a new installation with no active owner. Enter
credentials at hidden/interactive prompts, then pass them to the one-time
bootstrap process through environment variables; never commit them or put them
in `.env.example`:

```sh
read -r -p 'Owner email: ' MEMORYMESH_OWNER_EMAIL
read -r -s -p 'Owner password: ' MEMORYMESH_OWNER_PASSWORD; printf '\n'
export MEMORYMESH_OWNER_EMAIL MEMORYMESH_OWNER_PASSWORD
docker compose run --rm \
  -e MEMORYMESH_OWNER_EMAIL \
  -e MEMORYMESH_OWNER_PASSWORD \
  api python scripts/create_initial_owner.py
unset MEMORYMESH_OWNER_EMAIL MEMORYMESH_OWNER_PASSWORD
```

Open **http://localhost:3001/login**. Sign in with the configured tenant slug,
email, and password. The API resolves tenant access from authenticated
membership; a client-supplied tenant ID is not trusted.

Check service health:

```sh
curl -fsS http://127.0.0.1:8001/health/live
curl -fsS http://127.0.0.1:8001/ready
```

For a standalone frontend dev server, see
[`frontend/README.md`](frontend/README.md). For the presentation flow, see
[`docs/FINAL_DEMO_SCRIPT.md`](docs/FINAL_DEMO_SCRIPT.md).

## API surface

All protected endpoints require a bearer token from `POST /api/v1/auth/login`.
The frontend uses a same-origin proxy at `/backend-api/*` to avoid browser
CORS configuration.

| Area | Representative endpoints |
|---|---|
| Ingestion | `POST /api/v1/ingestions`, `GET /api/v1/ingestions/{id}` |
| Structured memory | `POST /api/v1/memories/structured` |
| Memory | `GET /api/v1/memories`, `GET /api/v1/memories/{claim_id}` |
| Ask | `POST /api/v1/memories/query` |
| Entities and timeline | `GET /api/v1/entities`, `GET /api/v1/entities/{id}/timeline` |
| Conflict review | `GET /api/v1/conflicts`, `GET /api/v1/conflicts/{id}`, resolve/dismiss actions |
| Audit | `GET /api/v1/audit` |

The interactive API schema is available at `/docs` when the API is running.
See [`frontend/INTEGRATION.md`](frontend/INTEGRATION.md) for the detailed
route map and access requirements.

## Quality checks

Frontend checks:

```sh
cd frontend
npm ci
npm test
npm run lint
npm run typecheck
npm run build
```

Backend tests require PostgreSQL. Use
`backend/scripts/run_isolated_postgres_tests.py` with a disposable test
PostgreSQL server that permits creating and dropping a generated test database.
The runner migrates and tests only that generated database, then removes it.
Never point tests at a database containing valuable data or run them against
host PostgreSQL on port 5432.

## Trust boundaries and limitations

- Exact quote containment establishes **lexical grounding**, not semantic
  entailment or factual truth.
- Gemini proposes extraction candidates; deterministic services validate,
  reconcile, and decide answerability.
- Unknown scope and unknown dates remain unknown; the system does not infer
  global scope or fabricate temporal precision.
- Disputed or pending claims are not silently promoted to verified facts.
- Conflict decisions are audited reviewer actions, not independent proof.
- Historical reads are limited to recorded/versioned history. The system does
  not fabricate legacy snapshots or claim exact commit-time reconstruction.
- Gemini/provider availability can affect extraction. The original episode is
  preserved and processing status should be checked before treating it as an
  extracted memory.

## Project references

- [Build specification](docs/PROJECT_BUILD_SPEC.md)
- [Domain model design](docs/DOMAIN_MODEL_COMPLETION_DESIGN.md)
- [Implementation status](docs/IMPLEMENTATION_STATUS.md)
- [Final system status and verification notes](docs/FINAL_SYSTEM_STATUS.md)
- [Domain model completion design](docs/DOMAIN_MODEL_COMPLETION_DESIGN.md)
- [Research references](docs/RESEARCH_REFERENCES.md)
- [Presentation runbook](docs/FINAL_DEMO_SCRIPT.md)

---

<div align="center">

**MemoryMesh** · Preserve the source. Keep the history. Show the uncertainty.

</div>
