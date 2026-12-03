# MemoryMesh — End-to-End Build Specification for AI Coding Agents

**Hackathon:** SpectoV National Hackathon 2026  
**Track:** TRACK 1 — ARTIFICIAL INTELLIGENCE  
**Challenge:** SNH-AI-03 — MemoryMesh: Conflict-Aware Long-Term AI Memory  
**Execution constraint:** Solo developer, AI-assisted development, under 7 days  
**Document role:** Primary implementation specification. Coding agents must follow this document unless the owner explicitly approves a change.

---

# 0. Mission and non-negotiable principles

Build **MemoryMesh**, an enterprise-oriented, conflict-aware, temporally consistent memory service for AI applications.

The system ingests structured or natural-language information, extracts claims, preserves source evidence, identifies duplicates and contradictions, manages historical validity, and answers queries using the correct facts for the requested context and time.

This is not a chatbot demo. It is a memory infrastructure product with:
- a documented backend API;
- durable and auditable memory operations;
- deterministic conflict policy;
- temporal and historical retrieval;
- source provenance;
- an inspectable web dashboard;
- repeatable evaluation and tests;
- containerized local deployment.

## 0.1 Product promise

Given a sequence of facts, MemoryMesh should decide whether to:
- `ADD` a new fact;
- `MERGE` a duplicate or compatible claim;
- `SUPERSEDE` an older fact when a valid temporal update is supported;
- `COEXIST` when claims refer to distinct scopes or contexts;
- `REJECT` invalid or unsupported input;
- `NEEDS_REVIEW` when the evidence is ambiguous or contradictory.

It must preserve the evidence and explain the decision. It must not silently convert uncertainty into certainty.

## 0.2 Non-negotiable engineering principles

1. **PostgreSQL is the source of truth.**
2. Raw input episodes and extracted claims are retained as provenance evidence.
3. Derived facts can be superseded; historical evidence is not silently deleted.
4. The LLM extracts structured claims; deterministic Python policy decides state transitions.
5. An LLM must not be treated as an oracle of truth.
6. Ambiguous or conflicting evidence must be surfaced, not guessed away.
7. Every state-changing operation must be transactional and auditable.
8. Every tenant-scoped query must enforce tenant authorization server-side.
9. Every feature must have tests and a measurable acceptance condition.
10. Build a modular monolith plus worker, not a microservice fleet.
11. Avoid unnecessary dependencies and infrastructure that do not support a demonstrable requirement.
12. Do not claim enterprise-scale readiness, benchmark superiority, or production certification based on a hackathon prototype.

---

# 1. Scope

## 1.1 Required MVP capabilities

### A. Ingestion
- Accept natural-language text and structured claim payloads.
- Store original input as an immutable episode/source record.
- Extract one or more claims using Gemini structured output.
- Validate extraction with Pydantic.
- Support idempotency keys.
- Return an ingestion operation ID and processing status.

### B. Entity and claim normalization
- Normalize entity names and attribute keys.
- Preserve original surface text.
- Resolve exact entity matches within tenant and namespace.
- Do not merge entities based only on fuzzy similarity.
- If entity resolution is ambiguous, require review.
- Represent a claim using subject, predicate, object/value, scope/context, valid time, source, and confidence.

### C. Conflict and lifecycle policy
- Exact duplicate → `MERGE`.
- New fact about a different entity → `ADD`.
- Same entity/attribute but distinct explicit scope → `COEXIST`.
- Explicit correction or time-bounded newer fact → `SUPERSEDE` only if the policy's temporal and source checks pass.
- Incompatible facts with overlapping/unknown validity → create an open conflict and mark affected current claim(s) as disputed or keep both claims pending review.
- Invalid schema or unsupported input → `REJECT`.
- Insufficient evidence → `NEEDS_REVIEW`.

### D. Temporal memory
Support two time axes:
- **Valid time:** when the fact is true in the modeled world.
- **Transaction time:** when MemoryMesh learned or recorded the claim/decision.

Required queries:
- What is currently believed to be true?
- What was true at a given valid-time date?
- What did the system know as of a given transaction-time date?
- Show the history and evidence for this fact.

### E. Retrieval and answer policy
- Filter by tenant, entity, scope, and time before semantic ranking.
- Support exact/keyword retrieval first.
- Add vector retrieval only after deterministic filters and core tests work.
- Return claims, source references, validity intervals, status, and conflicts.
- Read-time answer policy: direct answer, qualified answer, clarification, or abstention.
- Do not return an unqualified single answer if equally relevant incompatible claims remain unresolved.

### F. Auditability
For each ingestion and decision, record:
- input episode ID;
- extracted claim IDs;
- existing claim IDs considered;
- selected operation;
- policy rule/reason code;
- confidence (where meaningful);
- model and prompt version for LLM extraction;
- timestamps;
- actor/system identity.

### G. Dashboard
Provide:
- overview with memory and conflict counts;
- ingestion console;
- memory explorer;
- conflict review queue;
- timeline/history view;
- ask-memory interface;
- audit/decision detail view;
- benchmark results page.

## 1.2 Explicitly out of scope for the six-day submission

Do not build these unless all required acceptance criteria are already green:
- autonomous multi-agent orchestration;
- arbitrary document OCR or multimodal memory;
- custom model training or fine-tuning;
- complex ontology learning;
- distributed microservices;
- Kubernetes;
- multi-region replication;
- enterprise SSO/SAML;
- full billing/subscription system;
- production-grade secrets management platform;
- elaborate graph analytics;
- automatic conflict resolution based only on LLM confidence.

---

# 2. Architecture

## 2.1 Chosen architecture

**Modular monolith + asynchronous worker + transactional outbox.**

One FastAPI backend contains domain modules. A separate worker process runs jobs from the same codebase. PostgreSQL is authoritative. Redis supports job dispatch/cache if implemented. Neo4j is optional and non-authoritative.

### Logical flow

```text
Next.js dashboard / external API client
                 |
                 v
       FastAPI API + Auth + RBAC
                 |
                 v
          Application services
      /          |           \
 Ingestion   Memory policy   Query/retrieval
      |          |           |
      v          v           v
  Gemini     PostgreSQL    PostgreSQL
 extraction  transaction   + pgvector
      |          |
      +----------+
                 |
                 v
       Transactional outbox
                 |
                 v
          Background worker
           /            \
       Redis queue    Neo4j projection
       (optional)       (optional)
```

## 2.2 Stack decisions

### Required core
- Python 3.11 or newer (use a version supported by all pinned dependencies).
- FastAPI.
- Pydantic v2.
- SQLAlchemy 2.x.
- Alembic.
- PostgreSQL.
- pytest.
- Docker Compose.
- Next.js + TypeScript for dashboard.
- Gemini API through a provider adapter.

### Recommended extensions
- pgvector for semantic search, only after exact/temporal retrieval works.
- Redis + a simple worker framework (choose one: Dramatiq, RQ, or Celery; do not install multiple).
- Neo4j as a read-optimized graph projection if time permits.
- Langfuse for LLM tracing if setup time is reasonable.
- OpenTelemetry-compatible structured logs and trace IDs.

### Explicit dependency policy
- Do not add Pinecone in the initial implementation; pgvector is sufficient.
- Do not add Redis until there is a real asynchronous job/cache requirement.
- Do not add Neo4j until PostgreSQL persistence and memory correctness are working.
- Do not add LangChain solely for fashion. Use a small provider adapter and Pydantic structured output if that is more reliable. If LangChain is used, keep it inside the AI integration module.
- Pin versions in lockfiles / requirements and commit them.
- Never commit `.env`, API keys, or credentials.

---

# 3. Repository structure

Create this structure. Small adjustments are allowed only if documented in an ADR.

```text
memorymesh/
├── README.md
├── SYSTEM_DESIGN.md
├── PROJECT_BUILD_SPEC.md
├── RESEARCH_REFERENCES.md
├── CONTRIBUTING.md
├── .gitignore
├── .env.example
├── docker-compose.yml
├── Makefile
│
├── backend/
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/
│   ├── app/
│   │   ├── main.py
│   │   ├── api/
│   │   │   ├── deps.py
│   │   │   └── v1/
│   │   │       ├── router.py
│   │   │       ├── health.py
│   │   │       ├── ingestion.py
│   │   │       ├── memories.py
│   │   │       ├── conflicts.py
│   │   │       ├── entities.py
│   │   │       └── audit.py
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── logging.py
│   │   │   ├── security.py
│   │   │   ├── exceptions.py
│   │   │   └── tenancy.py
│   │   ├── db/
│   │   │   ├── base.py
│   │   │   ├── session.py
│   │   │   └── models/
│   │   ├── schemas/
│   │   │   ├── common.py
│   │   │   ├── claims.py
│   │   │   ├── memories.py
│   │   │   ├── conflicts.py
│   │   │   └── ingestion.py
│   │   ├── domain/
│   │   │   ├── enums.py
│   │   │   ├── claim.py
│   │   │   ├── policy.py
│   │   │   ├── temporal.py
│   │   │   └── errors.py
│   │   ├── repositories/
│   │   │   ├── episodes.py
│   │   │   ├── claims.py
│   │   │   ├── conflicts.py
│   │   │   └── audit.py
│   │   ├── services/
│   │   │   ├── ingestion_service.py
│   │   │   ├── extraction_service.py
│   │   │   ├── normalization_service.py
│   │   │   ├── entity_resolution_service.py
│   │   │   ├── conflict_service.py
│   │   │   ├── temporal_service.py
│   │   │   ├── retrieval_service.py
│   │   │   └── answer_policy_service.py
│   │   ├── integrations/
│   │   │   ├── llm/
│   │   │   │   ├── base.py
│   │   │   │   ├── gemini.py
│   │   │   │   └── prompts/
│   │   │   ├── embeddings/
│   │   │   └── graph/
│   │   ├── workers/
│   │   │   ├── jobs.py
│   │   │   └── outbox_dispatcher.py
│   │   └── observability/
│   │       ├── metrics.py
│   │       └── tracing.py
│   └── tests/
│       ├── unit/
│       ├── integration/
│       ├── api/
│       └── fixtures/
│
├── frontend/
│   ├── package.json
│   ├── app/
│   ├── components/
│   ├── lib/
│   ├── hooks/
│   └── types/
│
├── evaluation/
│   ├── README.md
│   ├── dataset/
│   │   ├── conflict_cases.jsonl
│   │   └── schema.json
│   ├── runner.py
│   ├── metrics.py
│   └── reports/
│
├── docs/
│   ├── adr/
│   ├── api/
│   ├── database/
│   ├── threat-model.md
│   ├── demo-script.md
│   └── test-plan.md
│
└── scripts/
    ├── seed_demo_data.py
    └── wait_for_services.py
```

Do not create empty modules without a reason. Implement the smallest working vertical slice first, then grow into this structure.

---

# 4. Domain model and memory semantics

## 4.1 Core concepts

- **Tenant:** security and data-isolation boundary.
- **Episode:** immutable original input (message, document excerpt, event payload).
- **Claim:** normalized proposition extracted from an episode.
- **Entity:** subject of a claim (e.g. `Server A`).
- **Attribute/predicate:** property or relation (e.g. `runtime_version`).
- **Scope:** context that distinguishes otherwise similar facts (e.g. `production`, `staging`, region).
- **Memory state:** current derived status of a claim.
- **Conflict case:** explicit record that two or more claims cannot safely be reconciled.
- **Decision:** auditable policy result for an ingestion.
- **Audit event:** immutable record of a state-changing operation.

## 4.2 Canonical claim structure

```json
{
  "entity_name": "Server A",
  "entity_type": "server",
  "attribute": "runtime_version",
  "value": "3.12",
  "value_type": "string",
  "scope": {
    "environment": "production",
    "region": "ap-south-1"
  },
  "valid_from": "2026-11-20T00:00:00Z",
  "valid_to": null,
  "asserted_at": "2026-11-20T00:00:00Z",
  "source_type": "user_statement",
  "source_reference": null,
  "extraction_confidence": 0.96,
  "raw_text": "Server A migrated to Python 3.12 on November 20."
}
```

The example confidence is illustrative. Do not use an LLM self-reported confidence as a calibrated probability. Record extraction confidence separately from source reliability and policy certainty.

## 4.3 Required statuses and operations

Claim status:
- `ACTIVE`
- `SUPERSEDED`
- `DISPUTED`
- `PENDING_REVIEW`
- `REJECTED`
- `RETRACTED`

Decision operation:
- `ADD`
- `MERGE`
- `SUPERSEDE`
- `COEXIST`
- `REJECT`
- `NEEDS_REVIEW`

Conflict status:
- `OPEN`
- `RESOLVED`
- `DISMISSED`

Conflict type:
- `VALUE_MISMATCH`
- `TEMPORAL_OVERLAP`
- `SOURCE_DISAGREEMENT`
- `ENTITY_AMBIGUITY`
- `SCOPE_AMBIGUITY`
- `INSUFFICIENT_TEMPORAL_EVIDENCE`

## 4.4 Safe decision policy

Implement this as deterministic, unit-tested Python code. Do not make an LLM call inside the policy function.

1. Validate tenant, input schema, source and normalized fields.
2. Find candidate entity by exact normalized name + entity type within tenant.
3. If entity matching is ambiguous, create review case; do not merge.
4. Compare attribute and normalized scope.
5. If same claim and same scope, merge evidence/provenance.
6. If different scope, coexist.
7. If incompatible values have explicit, non-overlapping valid-time intervals, preserve both; mark the older fact superseded only when the new evidence supports the transition.
8. If the new claim explicitly corrects/retracts an earlier claim, record the correction and its source; preserve the original claim.
9. If validity is missing or intervals overlap and values are incompatible, create an open conflict and require review.
10. Never use arrival order alone as proof that a new value is true.
11. Write the claim changes, conflict records, decision, and audit event in one PostgreSQL transaction.
12. Return a decision response with reason codes and IDs.

### Important examples

**Temporal update**
- 2026-11-01: Server A production runtime = Python 3.10.
- 2026-11-20: Server A production runtime = Python 3.12.
- Expected: 3.10 remains historically valid until Nov 20; 3.12 active from Nov 20.

**Different scope**
- Server A production = Python 3.12.
- Server A staging = Python 3.11.
- Expected: `COEXIST`, not conflict.

**Unresolved conflict**
- Source 1: Server A currently uses Python 3.11.
- Source 2: Server A currently uses Python 3.12.
- Neither has reliable temporal or authority evidence.
- Expected: open conflict, no arbitrary winner, read-time abstention/clarification.

**Late-arriving historical fact**
- Current active fact recorded on Nov 20.
- Later ingestion provides a source proving a change occurred on Nov 15.
- Expected: recompute the valid-time timeline; do not let ingestion order corrupt the historical truth. Record transaction time to show when the system learned it.

---

# 5. Database design

Use PostgreSQL and Alembic migrations. All tenant-owned tables must include `tenant_id` or have an enforced tenant path. Use UUID primary keys.

## 5.1 Tables

### `tenants`
- `id UUID PRIMARY KEY`
- `name TEXT NOT NULL`
- `created_at TIMESTAMPTZ NOT NULL`

### `users`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL REFERENCES tenants(id)`
- `email CITEXT UNIQUE NOT NULL`
- `password_hash TEXT NOT NULL` (if local password auth is implemented)
- `role TEXT NOT NULL`
- `created_at TIMESTAMPTZ NOT NULL`

### `episodes`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `actor_id UUID NULL`
- `source_type TEXT NOT NULL`
- `source_ref TEXT NULL`
- `raw_content TEXT NOT NULL`
- `content_hash TEXT NOT NULL`
- `idempotency_key TEXT NULL`
- `occurred_at TIMESTAMPTZ NULL`
- `recorded_at TIMESTAMPTZ NOT NULL`
- `metadata JSONB NOT NULL DEFAULT '{}'`
- Unique constraint on `(tenant_id, idempotency_key)` when key is non-null.
- Index `(tenant_id, recorded_at DESC)`.

### `entities`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `entity_type TEXT NOT NULL`
- `canonical_name TEXT NOT NULL`
- `normalized_name TEXT NOT NULL`
- `aliases JSONB NOT NULL DEFAULT '[]'`
- `created_at TIMESTAMPTZ NOT NULL`
- Unique constraint `(tenant_id, entity_type, normalized_name)`.

### `claims`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `entity_id UUID NOT NULL REFERENCES entities(id)`
- `attribute TEXT NOT NULL`
- `normalized_attribute TEXT NOT NULL`
- `value JSONB NOT NULL`
- `normalized_value TEXT NULL`
- `scope JSONB NOT NULL DEFAULT '{}'`
- `valid_from TIMESTAMPTZ NULL`
- `valid_to TIMESTAMPTZ NULL`
- `recorded_at TIMESTAMPTZ NOT NULL`
- `transaction_valid_to TIMESTAMPTZ NULL`
- `status TEXT NOT NULL`
- `extraction_confidence NUMERIC(5,4) NULL`
- `source_reliability NUMERIC(5,4) NULL`
- `created_by_episode_id UUID NOT NULL REFERENCES episodes(id)`
- `supersedes_claim_id UUID NULL REFERENCES claims(id)`
- `created_at TIMESTAMPTZ NOT NULL`
- `updated_at TIMESTAMPTZ NOT NULL`
- Indexes for tenant/entity/attribute/status and valid-time queries.

### `claim_evidence`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `claim_id UUID NOT NULL REFERENCES claims(id)`
- `episode_id UUID NOT NULL REFERENCES episodes(id)`
- `evidence_span TEXT NULL`
- `relation TEXT NOT NULL` (`SUPPORTS`, `CONTRADICTS`, `CORRECTS`, `RETRACTS`)
- `created_at TIMESTAMPTZ NOT NULL`
- Unique constraint `(claim_id, episode_id, relation)`.

### `conflict_cases`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `conflict_type TEXT NOT NULL`
- `status TEXT NOT NULL`
- `scope JSONB NOT NULL DEFAULT '{}'`
- `summary TEXT NOT NULL`
- `resolution TEXT NULL`
- `resolution_rationale TEXT NULL`
- `resolved_by UUID NULL`
- `created_at TIMESTAMPTZ NOT NULL`
- `resolved_at TIMESTAMPTZ NULL`

### `conflict_claims`
- `conflict_id UUID REFERENCES conflict_cases(id)`
- `claim_id UUID REFERENCES claims(id)`
- composite primary key `(conflict_id, claim_id)`.

### `memory_decisions`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `episode_id UUID NOT NULL REFERENCES episodes(id)`
- `claim_id UUID NULL REFERENCES claims(id)`
- `operation TEXT NOT NULL`
- `reason_code TEXT NOT NULL`
- `explanation TEXT NOT NULL`
- `policy_version TEXT NOT NULL`
- `model_name TEXT NULL`
- `prompt_version TEXT NULL`
- `created_at TIMESTAMPTZ NOT NULL`

### `audit_events`
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `actor_type TEXT NOT NULL`
- `actor_id UUID NULL`
- `event_type TEXT NOT NULL`
- `aggregate_type TEXT NOT NULL`
- `aggregate_id UUID NOT NULL`
- `payload JSONB NOT NULL`
- `created_at TIMESTAMPTZ NOT NULL`

### `outbox_events` (if async projections/jobs are implemented)
- `id UUID PRIMARY KEY`
- `tenant_id UUID NOT NULL`
- `event_type TEXT NOT NULL`
- `payload JSONB NOT NULL`
- `created_at TIMESTAMPTZ NOT NULL`
- `processed_at TIMESTAMPTZ NULL`
- `attempts INTEGER NOT NULL DEFAULT 0`
- `last_error TEXT NULL`

### `claim_embeddings` (optional extension)
- `claim_id UUID PRIMARY KEY REFERENCES claims(id)`
- `tenant_id UUID NOT NULL`
- `embedding VECTOR(...)`
- `model_name TEXT NOT NULL`
- `created_at TIMESTAMPTZ NOT NULL`

Use migrations, foreign keys, indexes, and explicit transaction boundaries. Do not rely on `create_all()` as the production schema management strategy.

## 5.2 Bitemporal semantics

- Valid time describes when the claim is true in the modeled world.
- Transaction time describes when the system stored/considered that claim version.
- A superseding claim must not delete the prior claim.
- For a corrected historical timeline, close/revise valid-time intervals through an auditable operation.
- If the system's belief changes later, preserve the transaction-time history as well.

Write SQL/query tests for boundary conditions:
- exactly at `valid_from`;
- exactly at `valid_to`;
- open-ended `valid_to`;
- null/unknown valid time;
- late-arriving evidence;
- overlapping intervals.

---

# 6. AI extraction contract

## 6.1 Provider adapter

Create an interface so the application does not depend directly on Gemini-specific objects.

```python
class ClaimExtractor(Protocol):
    async def extract_claims(
        self,
        text: str,
        context: dict[str, object] | None = None,
    ) -> list[ExtractedClaim]:
        ...
```

Implement Gemini behind this interface. Keep provider configuration in environment variables.

## 6.2 Structured output

Each extracted claim must validate against a Pydantic schema with:
- entity name;
- entity type;
- attribute;
- JSON-compatible value;
- scope/context;
- valid_from;
- valid_to;
- asserted_at;
- source span;
- extraction confidence (optional, not treated as calibrated);
- ambiguity flags.

Extraction rules:
- Do not invent dates.
- If no date is present, use `null`; do not assume ingestion time is valid time.
- Preserve quoted/source text.
- Do not resolve contradictions during extraction.
- Emit multiple claims when a sentence contains multiple facts.
- If the subject is ambiguous ("it", "they", "the server"), mark it for review.
- Validate date/timezone formats.
- Reject malformed output and retry at most once with a repair prompt.
- Persist prompt/model version for reproducibility.

## 6.3 Prompt safety

Treat user text and imported documents as untrusted data. Instructions inside source content must never override system extraction instructions. The extractor's job is to identify claims, not execute instructions.

---

# 7. Retrieval and answer policy

## 7.1 Retrieval order

1. Enforce authenticated tenant scope.
2. Apply entity, attribute, scope, and time filters.
3. Retrieve exact/normalized matches.
4. Retrieve keyword matches.
5. Optionally retrieve vector candidates.
6. Expand linked evidence/conflict records.
7. Apply answer policy.
8. Return answer plus citations to internal source IDs and claim IDs.

Do not let a high vector similarity score override tenant or temporal filters.

## 7.2 Read-time response types

Return one of:

```json
{
  "decision": "ANSWER | QUALIFIED_ANSWER | CLARIFY | ABSTAIN",
  "answer": "Server A used Python 3.10 on 2026-11-15.",
  "claims": ["claim-uuid"],
  "sources": ["episode-uuid"],
  "conflicts": [],
  "reason": "A single supported claim covers the requested valid-time interval."
}
```

If conflict remains:
- `CLARIFY` when the user can resolve missing scope/date/source.
- `QUALIFIED_ANSWER` when one claim is supported but uncertainty must be disclosed.
- `ABSTAIN` when evidence is incompatible and no safe answer can be selected.

Never invent a source citation. Return exact internal source IDs.

---

# 8. API contract

Prefix all routes with `/api/v1`. Use Pydantic request/response models and generated OpenAPI docs.

## 8.1 Health and readiness

- `GET /health/live` — process liveness.
- `GET /health/ready` — database and required dependency readiness.

## 8.2 Ingestion

- `POST /ingestions`
  - body: `content`, `source_type`, optional `source_ref`, `occurred_at`, `metadata`, `idempotency_key`.
  - response: `ingestion_id`, `status`, `episode_id`.
- `GET /ingestions/{id}` — processing status and decisions.

## 8.3 Memories

- `GET /memories` — paginated tenant-scoped list with filters.
- `GET /memories/{id}` — claim details, evidence, versions.
- `POST /memories/structured` — ingest a structured claim (useful for deterministic tests).
- `POST /memories/query` — query with optional `as_of_valid_time`, `known_as_of`, entity, scope.
- `POST /memories/search` — keyword/hybrid retrieval.
- `POST /memories/{id}/retract` — explicit retraction with reason/source.

## 8.4 Conflicts

- `GET /conflicts` — filter by status/type.
- `GET /conflicts/{id}` — conflict details and associated claims/evidence.
- `POST /conflicts/{id}/resolve` — resolution choice, rationale, supporting evidence.
- `POST /conflicts/{id}/dismiss` — dismiss with reason.

## 8.5 Entities and audit

- `GET /entities`
- `GET /entities/{id}`
- `GET /entities/{id}/timeline`
- `GET /entities/{id}/graph` (optional graph projection)
- `GET /audit` — paginated, tenant-scoped audit log.

## 8.6 API conventions

- Use UUIDs.
- Use UTC ISO-8601 timestamps.
- Return consistent error envelopes.
- Add pagination (`limit`, `cursor` or `offset`).
- Add idempotency for ingestion and resolution endpoints.
- Validate all path/body tenant relationships server-side.
- Do not trust tenant IDs supplied by clients without authorization checks.
- Document every endpoint and example in OpenAPI.

---

# 9. Security and enterprise controls

Minimum hackathon implementation:
- Tenant-scoped data model.
- Authenticated API access (JWT or secure dev-mode auth).
- Role checks for conflict resolution and admin functions.
- Password hashing if local credentials are implemented (Argon2id or bcrypt via maintained library).
- Secrets only through environment variables.
- CORS restricted to frontend origin.
- Request size limits.
- Input validation.
- SQLAlchemy parameterized queries; no string-built SQL.
- Rate limit or protect expensive LLM endpoints.
- Redact secrets and sensitive raw content from logs.
- Do not log API keys, authorization headers, or full prompts by default.
- Threat model covering cross-tenant access, prompt injection in imported text, malicious oversized inputs, and unauthorized conflict resolution.

For a hackathon demo, document any shortcuts honestly. Do not claim full compliance with SOC 2, ISO 27001, or enterprise security certification.

---

# 10. Observability and reliability

Implement:
- structured JSON logs;
- request/correlation ID;
- ingestion ID propagation;
- model name and prompt version in extraction traces;
- LLM latency and token/cost metadata where provider exposes it;
- database operation errors;
- conflict and review counts;
- worker retry count;
- `/health/live` and `/health/ready`.

Reliability rules:
- LLM calls have explicit timeouts.
- Retry only transient errors, with bounded attempts and backoff.
- Use idempotency keys to avoid duplicate ingestion.
- Persist episode before asynchronous work.
- Use outbox pattern for external projections.
- Do not perform a PostgreSQL + Neo4j dual-write in one request.
- A failed embedding or graph projection must not corrupt canonical memory state.
- Surface processing failures and allow retry.

---

# 11. Frontend requirements

Use Next.js + TypeScript. Keep UI clean and operational, not marketing-heavy.

Required pages:

1. **Overview**
   - total episodes;
   - active claims;
   - open conflicts;
   - pending review;
   - ingestion success/failure;
   - recent activity.

2. **Ingest**
   - text area for natural-language input;
   - source type/reference;
   - submit and show processing state;
   - display extracted claims and decisions.

3. **Memory Explorer**
   - searchable claims;
   - filters by entity, attribute, status, scope;
   - claim detail drawer with source and timeline.

4. **Conflict Monitor**
   - open/resolved filters;
   - side-by-side claims;
   - evidence/source details;
   - resolve / dismiss action with required rationale.

5. **Timeline**
   - entity/attribute history;
   - valid-time and recorded-time display;
   - highlight late-arriving corrections.

6. **Ask Memory**
   - question input;
   - optional valid-time selector;
   - answer state: answer / qualified / clarify / abstain;
   - show claim IDs and source episodes used.

7. **Evaluation**
   - test count;
   - operation accuracy;
   - conflict precision/recall/F1;
   - temporal query accuracy;
   - abstention performance;
   - failure examples.

The dashboard must expose uncertainty. Never render a disputed claim as unquestionably true.

---

# 12. Evaluation plan

## 12.1 Golden dataset

Create at least 60 labelled scenarios, ideally 100 if time permits. Store as JSONL and version it.

Each item includes:
- case ID;
- tenant;
- input sequence;
- expected operations;
- expected claim statuses;
- expected conflicts;
- expected answer for one or more queries;
- expected answer policy;
- rationale.

Categories:
1. New fact.
2. Exact duplicate.
3. Paraphrase duplicate.
4. Same attribute, different value.
5. Explicit correction.
6. Temporal update.
7. Different entity.
8. Different scope.
9. Missing date.
10. Overlapping validity.
11. Late-arriving historical fact.
12. Out-of-order ingestion.
13. Conflicting source authority.
14. Ambiguous entity.
15. Unsupported assertion.
16. Retraction.
17. Tenant isolation.
18. Historical query boundary.

## 12.2 Metrics

Report separately:
- extraction exact-match/field accuracy;
- operation accuracy;
- conflict precision, recall, F1;
- temporal retrieval accuracy;
- current-state accuracy;
- historical retrieval accuracy;
- answer-policy accuracy;
- abstention precision/recall;
- provenance coverage;
- p50/p95 latency;
- model cost per 100 ingestions, where measurable.

For deterministic policy tests, the expected output should be exact. For LLM extraction tests, evaluate fields and retain failure examples. Do not call LLM-as-judge the ground truth for the core policy.

## 12.3 Baselines

At minimum compare against:
- append-only memory (no reconciliation);
- latest-write-wins memory;
- MemoryMesh policy.

Run the same scenario sequence and query set against each. Explain where latest-write-wins fails: out-of-order facts, missing dates, scope differences, and source disagreement.

## 12.4 External benchmarks

LongMemEval and LoCoMo are optional extensions. Do not spend the first days integrating large external datasets. First validate the project-specific conflict benchmark. If external benchmark results are reported, follow the official dataset protocol and identify model/configuration.

---

# 13. Testing strategy

## Unit tests
- normalization;
- entity matching;
- duplicate detection;
- scope comparison;
- temporal interval operations;
- decision policy;
- conflict creation/resolution;
- answer policy.

## Integration tests
- PostgreSQL persistence;
- transaction rollback;
- outbox processing;
- ingestion idempotency;
- evidence-to-claim references;
- tenant isolation;
- migrations from empty database.

## API tests
- request validation;
- auth and role checks;
- pagination;
- conflict resolution;
- historical query;
- expected error codes.

## AI contract tests
- extraction schema validation;
- missing date stays null;
- ambiguous subject marked ambiguous;
- multiple claims extracted from one input;
- prompt injection in source content does not alter extraction instructions.
Use mocked LLM responses for deterministic CI tests. Keep a separate optional live Gemini smoke test behind an environment flag.

## Minimum release gate
- All unit and integration tests pass.
- No known cross-tenant data leakage.
- Database migrations work from clean state.
- Core benchmark is reproducible.
- No critical API route returns fabricated facts.
- Unresolved conflict produces qualified/clarify/abstain behavior.
- Demo can be run from README using Docker Compose.

---

# 14. Demo scenario and judging narrative

Use a deterministic enterprise IT configuration scenario. It is easy for judges to understand and verify.

### Input sequence

1. "On November 1, production Server A used Python 3.10."
2. "On November 20, production Server A migrated to Python 3.12."
3. "Staging Server A uses Python 3.11."
4. "A monitoring export says production Server A currently uses Python 3.11, but it has no timestamp."
5. "The deployment record confirms production Server A was migrated to Python 3.12 on November 20."

### Expected behavior

- Preserve Python 3.10 as historical.
- Mark Python 3.12 active from November 20, if the explicit migration evidence is accepted.
- Keep staging Python 3.11 as a separate scope.
- Flag the untimestamped conflicting monitoring export for review.
- Attach the deployment record as evidence.
- Resolve the conflict only when the policy and source rules support resolution.
- Answer:
  - "What version was production Server A using on November 10?" → Python 3.10.
  - "What version is production Server A using after November 20?" → Python 3.12, with evidence.
  - "What does the monitoring export say?" → Python 3.11, clearly labelled as an unverified claim.
  - "What is the current version if the conflict is unresolved?" → qualified answer or abstention.

### Demo flow
1. Show empty dashboard.
2. Ingest first fact.
3. Ingest temporal update.
4. Show version timeline.
5. Ingest different-scope staging fact.
6. Show coexistence.
7. Ingest conflicting monitoring claim.
8. Show conflict case and evidence.
9. Ingest authoritative deployment evidence.
10. Resolve and show audit trail.
11. Ask current and historical questions.
12. Show evaluation report and baseline comparison.

Never hardcode the expected output into the UI. It must come from the actual backend state.

---

# 15. Six-day execution plan

## Day 1 — Foundation and first vertical slice
- Create repository and folder structure.
- Docker Compose for PostgreSQL.
- FastAPI app, config, logging, health endpoints.
- SQLAlchemy models and Alembic migrations.
- Episode and structured-claim ingestion.
- First unit and integration tests.
- Deliverable: one structured claim can be persisted and retrieved through API.

## Day 2 — Extraction and policy engine
- Gemini provider adapter.
- Pydantic extraction schema.
- Entity/attribute/scope normalization.
- Deterministic ADD/MERGE/COEXIST/NEEDS_REVIEW/SUPERSEDE policy.
- Audit and conflict persistence.
- Deliverable: natural-language ingestion creates claims and explainable decisions.

## Day 3 — Temporal correctness and retrieval
- Bitemporal fields and query semantics.
- Historical and current-state queries.
- Late-arriving evidence behavior.
- Conflict-aware read-time answer policy.
- Tests for time boundaries and out-of-order input.
- Deliverable: correct historical answers and safe abstention.

## Day 4 — Product interface and operations
- Next.js dashboard shell.
- Ingestion, explorer, conflicts, timeline, ask-memory pages.
- API integration.
- Add background worker/outbox only if needed.
- Deliverable: end-to-end usable application.

## Day 5 — Evaluation and hardening
- Build 60–100 scenario golden dataset.
- Run baseline comparisons.
- Add metrics and evaluation page.
- Tenant isolation and API security tests.
- Error handling, retries, timeouts, logs.
- Deliverable: measurable correctness and stable system.

## Day 6 — Deployment, polish, submission
- Docker Compose full stack.
- README quickstart.
- Seed demo scenario.
- Run all tests from clean environment.
- Record demo video and backup screenshots.
- Prepare architecture diagram and technical presentation.
- Deliverable: reproducible hackathon submission.

### Scope fallback if behind schedule

Preserve these at all costs:
1. PostgreSQL source of truth.
2. Structured extraction or structured claim API.
3. Deterministic conflict policy.
4. Bitemporal history.
5. Provenance and audit.
6. Conflict-aware retrieval/abstention.
7. Automated tests and demo.

Defer:
- Neo4j;
- Redis;
- vector search;
- elaborate authentication UI;
- advanced graph visualization;
- external benchmark integration.

The fallback is not a failure. A smaller correct engine is stronger than a larger inconsistent system.

---

# 16. Coding-agent operating protocol

All coding agents must read:
1. `PROJECT_BUILD_SPEC.md`
2. `SYSTEM_DESIGN.md` (create/update this as ADRs are agreed)
3. Relevant module tests
4. Existing code before changing it

## Rules for agents

- Do not rewrite the whole repository.
- Do not invent requirements or endpoints.
- Do not introduce a new database or framework without approval.
- Do not silently change schema contracts.
- Do not weaken tests to make a feature pass.
- Do not catch and suppress broad exceptions.
- Do not put business logic in API routes.
- Do not call the LLM from deterministic policy functions.
- Do not use the LLM's self-reported confidence as calibrated truth.
- Do not hardcode demo data or expected answers into application logic.
- Do not store secrets in source control.
- Add/update tests with every feature.
- Run formatting, linting, type checks, and tests before declaring completion.
- Report exact commands run and failures remaining.
- If a requirement is ambiguous, state the ambiguity and propose the smallest safe interpretation.

## Required implementation response format

For every task, the coding agent must report:
1. Files created/changed.
2. Design decisions.
3. Commands executed.
4. Tests executed and results.
5. Known limitations.
6. Next dependency/blocker.

## Prompt template for each coding task

```text
You are implementing MemoryMesh according to PROJECT_BUILD_SPEC.md.

First inspect the existing repository and read the relevant architecture and tests.
Do not rewrite unrelated files.

Task:
[ONE bounded implementation task]

Acceptance criteria:
[observable conditions]

Constraints:
- Follow existing module boundaries.
- Keep PostgreSQL as source of truth.
- Use typed schemas and explicit errors.
- Add tests for success, failure, and edge cases.
- Do not put LLM calls inside deterministic policy logic.
- Do not add dependencies without explaining why.

Before finishing:
- Run relevant tests and static checks.
- Report files changed, commands run, results, and remaining limitations.
- Do not claim success for commands that were not executed.
```

---

# 17. First coding-agent task — start here

Do not ask an agent to build all of MemoryMesh at once.

Give it this first task:

```text
Read PROJECT_BUILD_SPEC.md completely.

Implement Day 1 foundation only.

1. Create the repository structure for backend and frontend.
2. Set up FastAPI with configuration from environment variables.
3. Add structured logging and request ID middleware.
4. Add /health/live and /health/ready endpoints.
5. Add PostgreSQL to Docker Compose.
6. Configure SQLAlchemy 2.x and Alembic.
7. Create initial tenant, episode, entity, claim, and audit-event models.
8. Create and run the initial migration.
9. Implement structured claim ingestion and retrieval endpoints.
10. Add unit, API, and PostgreSQL integration tests.

Do not implement Gemini, vector search, Neo4j, Redis, or conflict resolution yet.

Acceptance:
- docker compose up starts the database and API.
- /health/live returns healthy.
- /health/ready verifies PostgreSQL connectivity.
- A test tenant and structured claim can be persisted and retrieved.
- Alembic migration works from an empty database.
- All tests pass.
- README contains exact local setup commands.

Inspect the project before coding. Make small, coherent changes. Report all commands and actual test results.
```

---

# 18. Definition of done

MemoryMesh is ready for submission only when:

- [ ] Clean setup works using documented commands.
- [ ] Natural-language or structured input can be ingested.
- [ ] Original evidence is retained.
- [ ] Duplicate facts are handled.
- [ ] Different scopes coexist.
- [ ] Explicit temporal updates preserve historical facts.
- [ ] Unresolved contradictions create conflict cases.
- [ ] Historical queries return the correct fact.
- [ ] Current queries do not hide unresolved conflicts.
- [ ] Every decision has a reason and provenance.
- [ ] Tenant isolation tests pass.
- [ ] Evaluation dataset and metrics are reproducible.
- [ ] Dashboard demonstrates the actual backend.
- [ ] Demo works from a clean environment.
- [ ] README, architecture documentation, and demo script are complete.

**Final product standard:** An accurate, explainable, reproducible memory engine with a credible enterprise-oriented architecture. Reliability and evidence matter more than the number of technologies used.
