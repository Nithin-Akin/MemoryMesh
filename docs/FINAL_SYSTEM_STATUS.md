# MemoryMesh final system status

**Status as of December 8, 2026: LIVE API ACCEPTANCE VERIFIED; browser-console
inspection remains unverified.**

The December 7 details below remain historical evidence. The December 8
revalidation and closure results below supersede their test count, migration
head, provider status, and outbox/worker state. The factual-conflict examples
were created through structured ingestion, not worker extraction.

## December 8 revalidation

- Full backend suite: **374 passed** on a newly created disposable PostgreSQL
  database, migrated from empty through `91b5c7e2a640`; the test runner removed
  that database afterward. No persistent application database migration ran.
- Frontend: **10 tests passed**, ESLint passed, TypeScript passed, and the
  production build passed.
- Backend application/scripts compile check passed. Ruff passed for
  application and scripts except for one pre-existing import-order issue in
  `scripts/local_owner_auth.py`; Ruff across tests reports import-order-only
  findings. No auto-formatting was applied to unrelated test files.
- Existing development Compose PostgreSQL, API, and frontend are healthy. API
  readiness returned HTTP 200 with `schema: current`; frontend login and its
  same-origin API proxy returned HTTP 200. The API-required head is
  `91b5c7e2a640`.
- At this initial checkpoint, the continuous worker was stopped, with 12
  processed and 3 failed outbox events and no pending or processing events.
- A metadata-only Gemini model lookup returned HTTP 200 for the configured
  model. This checks model metadata access only; it does not verify generation
  or extraction.
- Authenticated read-only demo-tenant API checks returned qualified results
  for technologies, project start, and team size; the unsupported favorite
  color query abstained. Tenant override validation returned 422, and a
  cross-tenant entity lookup returned 404. The frontend proxy returned 200.
- The authenticated owner API created the separate `MemoryMesh Submission`
  tenant, slug `memorymesh-submission-c7688ea6f7cf`. Its owner membership and
  active history cutover gate were verified.

## December 8 submission closure

- Full backend suite after the answerability regression fix: **374 passed in
  23.11 seconds** on a fresh disposable PostgreSQL database, migrated from
  empty through `91b5c7e2a640` and removed afterward. Focused answer-policy
  tests: **62 passed**. The running API image was rebuilt without starting
  dependencies or running migrations; readiness remained HTTP 200.
- The frontend returned HTTP 200 and its earlier frontend checks passed (10
  tests, ESLint, TypeScript, production build). A browser-console inspection
  was not available in this execution, so no claim of browser-console
  verification is made.
- Metadata-only Gemini probe for `gemini-3.5-flash-lite`: HTTP 200. One new
  natural-language episode was submitted to the authenticated submission
  tenant through `POST /api/v1/ingestions`; a one-shot invocation of the normal
  worker handler, filtered to that tenant, processed exactly one event at
  attempt 1. It persisted one claim, one evidence row, and exactly one
  `episode_extraction_completed` audit event. A follow-up live memory query
  returned `QUALIFIED_ANSWER` with the original quote. No episode content was
  sent in the metadata-only probe.
- Structured API scenarios persisted two overlapping employer claims for
  Avery Quinn, two adjacent sequential employer claims for Morgan Vale, and
  two compatible technology claims for Orion Analytics. The query API
  returned: Avery conflict `QUALIFIED_ANSWER` with both disputed values, both
  exact quotes, and no selected winner; Morgan's valid-time queries returned
  Redgate Studio and Slate Harbor respectively without a conflict; Orion's
  query returned Python and PostgreSQL as compatible but pending values; and
  an unsupported favorite-color query returned `ABSTAIN`.
- Historical queries at tenant revisions 3 and 4 returned the corresponding
  Morgan records and supporting evidence. The revision-3 response contains
  only the claim known then. The revision-4 answer selects Slate Harbor for
  the July 2023 valid date, although the retrieved claim list also includes the
  earlier Redgate record; see the historical retrieval limitation below.
- A live query exposed an answerability mismatch for predicate `worked_for`.
  The deterministic policy now recognizes that persisted predicate as an
  employment relation. A focused regression was added and the API was rebuilt.
- The one-shot worker container exited. The continuous worker remains stopped.
  Global outbox counts after processing are **13 processed, 3 failed, 0
  pending, 0 processing**. The three exhausted events were not touched.
- The submission tenant has 6 source episodes and 7 claims/evidence rows; one
  open conflict case links the two Avery claims. The API and database remained
  on the existing development Compose PostgreSQL volume; no migration was
  applied to that persistent database.
- Refreshed owner authentication verified the demo tenant. Natural-language
  queries without an exact entity filter returned favorite-color
  `ABSTAIN`, general preference `QUALIFIED_ANSWER`, technologies
  `QUALIFIED_ANSWER`, project start `QUALIFIED_ANSWER`, team size
  `QUALIFIED_ANSWER`, and employment `QUALIFIED_ANSWER`, each with the expected
  stored evidence. At historical revision 13, the technology claim and
  evidence IDs matched current retrieval; revision 12 returned no later
  technology claims. A demo-token request for a submission-tenant claim
  returned 404, and a client-supplied tenant override returned 422.
- Demo-tenant entity fragmentation is present: some project/team claims belong
  to entities named `Alex` or `The project`, while others use `Alex Morgan`.
  Normal natural-language Ask requests resolve enough context to retrieve the
  requested memories. The optional exact entity filter `Alex Morgan` narrows
  retrieval and can omit claims attached to those related entities. No entity
  rows were merged or modified.

The December 7 entries below are retained as historical snapshots. Their
provider and worker claims are superseded by the December 8 checks above; the
older exhausted events remain failed and were not retried.

## Verified architecture and capabilities

- FastAPI provides authenticated, tenant-scoped ingestion, extraction,
  structured ingestion, memory listing/detail/query, historical query, entity
  detail/timeline, conflict inspection/resolution, audit, claim merge/reversal,
  claim retraction, and outbox operator retry endpoints.
- PostgreSQL stores original episodes, entities, claims, evidence, conflicts,
  decisions, outbox events, audit records, tenant revision clocks, and
  immutable history snapshots. Tenant context comes from authenticated
  membership.
- The worker uses the configured Gemini adapter and PostgreSQL outbox leases.
  Extraction is idempotent, exact source quote containment is required, and
  persisted claims, evidence, reconciliation, and completion audit are
  transactional.
- Retrieval and answer policy are deterministic. Responses include stored
  claims, source passages, conflict records, temporal qualifications, revision
  information, and explicit completeness/truncation flags.
- Current and historical retrieval preserve the difference between valid time
  and tenant revision history. Historical retrieval does not reconstruct
  unversioned pre-baseline transaction history.
- The Next.js frontend uses live API responses through a same-origin backend
  proxy. It provides Archive, New entry, Ask, Index, Chronology, and Review
  cases views.

## Fixes completed in the closure pass

1. Historical completeness no longer scans unrelated unversioned tenant rows
   and marks every historical query incomplete. It checks query-relevant
   unversioned claims and associated cases, decisions, and audit pairs. Matching
   legacy state, true truncation, and integrity gaps still make coverage
   incomplete.
2. The answerability gate recognizes `works_at`, `worked_at`, `works_for`,
   and `worked_for` for employment questions.
3. The Gemini prompt asks for the shortest complete relationship phrase that
   appears contiguously in the source quote, with values, dates, and scope
   extracted into their own fields. Evidence checks retain the exact original
   quote and normalize predicate whitespace consistently.
4. Worker errors now distinguish transient transport/timeouts and HTTP 408,
   429, and 5xx responses from permanent schema, evidence, and other
   non-retryable failures. Retries use bounded exponential backoff. Operator
   retries are tenant-scoped, audited, idempotent, and capped at two attempts
   per event. Invalid schema and evidence failures are recorded with safe
   reason codes.
5. Migration `f7a92c4d1e60` removes runtime `DELETE` across application tables,
   runtime `UPDATE` on append-only records, runtime DML on `alembic_version`,
   and unused sequence privileges. It changes ACLs only and does not rewrite
   application rows.
6. The production Next.js image and Compose frontend service are available on
   loopback port 3001 by default.

## Automated verification

- December 7 full backend suite against a newly created disposable PostgreSQL
  database: **361 passed, 1 warning**. The December 8 rerun is recorded above.
- Focused extraction and worker tests: **29 passed, 1 warning**.
- Ruff on closure-touched Python files with `B008` ignored: **passed**.
- Python compilation for backend application and scripts: **passed**.
- Frontend ESLint: **passed**.
- Frontend TypeScript check: **passed**.
- Frontend tests: **10 passed**.
- Frontend production build: **passed**.

## Authenticated live acceptance

All API requests below used the configured demo tenant, except where marked as
the isolated acceptance tenant. They were sent to the running API, not through
TestClient.

| Scenario | HTTP / answer | Verified stored result |
|---|---|---|
| Favorite color | 200 / `ABSTAIN` | Only the remote-work preference matched; the answer did not invent a favorite color. |
| General preference | 200 / `QUALIFIED_ANSWER` | Claim `3ffc37c8-f094-4448-ab01-a813c52fbbda`; evidence `26e22839-5ac3-4785-a42a-2a1a6e03764d`; exact quote: “Alex Morgan prefers remote work”. |
| Project technologies | 200 / `QUALIFIED_ANSWER` | Claims `03f3823a-67b9-4138-a8de-3c528428820f`, `2281c4b5-1775-40ad-81d9-bf6ee71d976f`, `76408c98-917f-4110-9a79-de07298e7114`; Python, PostgreSQL, and Apache Airflow, each with source evidence. |
| Project start | 200 / `QUALIFIED_ANSWER` | Claim `c488e020-e4a2-446e-b48b-01f88f3c5d60`; quote: “The team started working on the project in September 2025.” |
| Team size | 200 / `QUALIFIED_ANSWER` | Claim `6a6995f5-62de-4b8c-b6c1-84e6222f95c3`; quote: “Alex collaborates with a team of four engineers.” |
| Employment | 200 / `QUALIFIED_ANSWER` | Claim `44752033-f05c-4ed3-bc28-48f98ffd5a6e`; evidence `4cd2a578-9c61-4002-b87f-8eabb979c2f5`; quote: “Alex Morgan works at Northstar Labs as a senior data analyst.” |

The returned claims are pending review and have unknown validity boundaries;
the qualified responses say so. All six responses had complete retrieval
metadata. The technology question returned three compatible stored values and
did not infer that their scope was global.

Historical API checks for the technology data matched the current claim and
evidence IDs at tenant revision **13**, with complete coverage. At revision
**12**, before that episode's extraction completion revision, the query returned
no later-extracted claims and complete coverage. This verifies no later-claim
leakage for that scenario. An earlier-revision snapshot does not claim to
reconstruct transaction history that predates versioning.

Authentication/security checks:

- Protected memory access without authentication: **401**.
- `tenant_id` supplied in a query body: **422**.
- Owner and acceptance-tenant authentication: **200**.
- A demo-tenant token accessing an acceptance-tenant entity: **404**.
- Production authentication remained enabled; the deployment uses
  `APP_ENV=production`.

The December 8 live demo checks used the normal Ask request shape without an
exact entity or predicate filter. Exact filters do not merge or alias
`Alex Morgan`, `Alex`, and `The project`.

## Live conflict, sequential, and compatible scenarios

The isolated acceptance tenant contains conflicts submitted through the
structured-memory API. These are real persisted records and evidence, but they
are **not worker-extracted**. The Arun Vale overlapping employment case is:

- Conflict `e531c9fe-d8e9-4d59-a363-99c081c9e868`, type `value_mismatch`,
  open.
- Disputed claim `9c1a3139-1801-474b-b2c5-2605721415d3`: Lumen Ridge
  Analytics; evidence `4c21ffd7-5459-4dbf-9b2d-8315927c9d6b`, episode
  `755b6159-e866-412a-8578-efb2e6da3850`.
- Disputed claim `b9218885-e7a1-43c8-8854-b7612283a6fe`: Harborstone
  Systems; evidence `54871de6-ba35-486f-9381-78d11276eb3e`, episode
  `e5cf16d4-ed1e-4b13-8f68-4587735fa281`.
- An overlapping July 2025 query returned HTTP 200,
  `QUALIFIED_ANSWER`, both disputed values and both quotes, with complete
  retrieval metadata and no selected winner.

The acceptance tenant also has a sequential Mira Shah employment pair. A
July 2024 valid-time query returns Lumen Ridge Analytics (claim
`6c60d2f4-725f-4270-9244-60dfe5eccdc7`); a July 2025 query returns Harborstone
Systems (claim `3c2b6939-4d17-403d-ba4d-87c5d3fd9a82`). Neither query returns a
conflict case. The compatible Atlas Project query returns Python (claim
`274079ea-62e6-4011-9257-a64a0103f893`) and PostgreSQL (claim
`c5a334ee-af9d-4168-a6c2-07be45635089`) together. Both results are qualified
because the claims are pending and their validity boundaries are unknown.

A one-result limit on the three-technology Alex query set
`candidates_truncated=true` and returned `ABSTAIN` with reason
`retrieval_incomplete`. An unmatched query returned HTTP 200 / `ABSTAIN` with
no claims or evidence.

## Deployment verification

- Existing Compose PostgreSQL host port: **5433**. Host port 5432 was not
  contacted.
- Database migration head and API-required head at the December 7 snapshot:
  **`f7a92c4d1e60`**. On December 8, API readiness verified the current
  deployment at **`91b5c7e2a640`**.
- Backup created before the ACL migration:
  `/private/tmp/MemoryMesh-backups/memorymesh-20261207T171421Z-dba06422.dump`,
  custom archive, 238,907 bytes; 391 archive entries were listed by
  `pg_restore -l`.
- The PostgreSQL container and named volume
  `memorymesh_memorymesh_postgres` were preserved when API and worker images
  were rebuilt.
- December 7 snapshot: API `/ready` and frontend `/login` returned HTTP 200.
  The worker state at that snapshot has since changed; see the December 8
  revalidation above.
- Runtime database role `memorymesh_versioned_runtime` is not superuser and
  cannot create databases or roles. Runtime `DELETE` privileges are absent;
  append-only audit, evidence, and version rows cannot be updated or deleted.

## Earlier exhausted events

The December 7 low-content provider health request returned
**`gemini_http_503`**. A December 8 metadata-only model lookup then returned
HTTP 200. A separate new submission episode was later processed successfully
by the one-shot worker run described above. The historical events below remain
exhausted and were not modified or replayed.

| Episode | Outbox event | Attempts | Last safe failure | Persisted claims/evidence/completion audit |
|---|---|---:|---|---|
| `ff056424-819b-4d1b-8bfc-81cd61543644` | `479dc116-6a90-4140-9cce-b30d181c20dd` | 10 | `UnverifiableEvidence:predicate_not_in_quote` | 0 / 0 / 0 |
| `ab3360e7-924f-48ab-b2e5-2e15cb3e067b` | `40df9046-883e-4318-8d6d-6b11ccf22bf1` | 10 | `InvalidExtractionOutput` | 0 / 0 / 0 |

Each event has used the configured maximum of two operator requeues. The retry
endpoint rejects another retry at that limit. No retry cap, attempt count, or
failure state was reset. The second event's existing failure predates the
safer diagnostic change. A worker-extracted factual conflict has not been
demonstrated: the validated conflict pair used structured ingestion.

## Limitations and closure decision

- The core presentation scenarios and one real worker extraction are verified.
  Demo-tenant query checks still need a refreshed owner login because the
  previous local token expired. Browser-console behavior was not inspected.
- The existing failed events require reviewed operator remediation because
  their audited retry limit has been reached; do not bypass it or replay them.
- Lexical quote containment does not prove semantic entailment or factual
  truth. Pending claims are not verified facts.
- Scope and validity boundaries are never inferred. Historical reconstruction
  is limited to revisions represented by stored versions; legacy unversioned
  transaction history cannot be recovered.
- No vector database, LLM answer generation, production TLS ingress, login
  throttling, or tested off-host backup/restore process is included. These are
  not claimed as completed.

## Remaining validation

1. Inspect a browser session's console while signing into the submission tenant
   and running the documented Ask queries.
2. Keep the continuous worker stopped. Do not requeue the three exhausted
   events without a separately approved, audited remediation decision.
