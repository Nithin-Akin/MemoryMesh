# MemoryMesh — Domain Model Completion Design

**Status:** Design only; no implementation or migration has been applied.

**Basis:** `docs/PROJECT_BUILD_SPEC.md` (especially §§0, 1, 4–8, 13, 18), the current repository, and `docs/IMPLEMENTATION_STATUS.md`.

**Scope:** Scope-aware memory, canonical duplicate lifecycle, explicit retraction, and bitemporal claim history.

### Status of statements in this document

- **Existing implementation:** Described in §1 and the “Current gap” column of §14. The current SQLAlchemy `Claim` has nullable `valid_from`/`valid_to`, `recorded_at`, and statuses limited to pending/accepted/rejected/superseded/disputed. It has no scope or version table. `Evidence` belongs to one claim and episode. `ConflictCase.status` is mutable; `MemoryDecision` rows are appended but are not a full snapshot of all conflict state. Current reconciliation locks existing subject entities and claim rows, but has no canonical-merge key or retraction operation. Current retrieval filters valid time and expands current conflicts/decisions; there is no `known_as_of` support.
- **Proposed design:** All new tables, endpoint-state fields, tenant revisions, APIs, locks, and lifecycle behavior in this document are recommendations, not implemented functionality.
- **Approval still needed:** Explicit choices in §15 must be accepted before implementation. The document resolves the requested base semantics—global scope, scope-comparison algorithm, endpoint states, timestamp ties, merge lock strategy, and historical consistency—instead of leaving those rules undefined.

## 1. Summary and current-state boundary

MemoryMesh already has tenant-scoped episodes, entities, claims, evidence, conflict cases, conflict decisions, and audit events. Extraction persists exact source quotes and claims; deterministic reconciliation compares typed objects and valid-time intervals; conflict decisions are transactional and auditable; retrieval and the answer policy are service-level components. The current claim model has `valid_from`, `valid_to`, `recorded_at`, and one mutable `status` column. It does not persist claim scope, immutable claim versions, system-time interval boundaries, a merge/canonical-claim relationship, or a retraction record. `recorded_at` and row timestamps are not a bitemporal history.

This design introduces additive tables and nullable/additive columns. It does not treat legacy claims as global, infer past scopes or status transitions, infer historical transaction-time states, or merge existing claims automatically. Existing episodes and evidence remain immutable source records. All new tenant-owned rows and relationships carry and enforce `tenant_id`.

Recommended high-level model:

1. A `Claim` remains a stable assertion identity for compatibility and provenance.
2. Immutable `ClaimVersion` rows record the complete state of that assertion during a system-time interval.
3. A stable evidence artifact remains attached to its original episode and source assertion; a tenant-scoped association can additionally attach it to a canonical assertion/version after a reviewed merge.
4. Explicit lineage, merge, retraction, and decision records describe why state changed. They never erase the prior state.
5. Queries distinguish valid time (world time) from system time (what committed logical tenant revision represented); timestamp cutoffs are convenient and do not promise exact wall-clock commit visibility.

## 2. Domain terminology and invariants

| Term | Meaning |
|---|---|
| Episode | Immutable original source content. |
| Claim identity | Stable identifier for one extracted or structured assertion, including its original provenance. |
| Claim version | Immutable snapshot of claim value, scope, valid interval, status, and lineage as represented by the system over a system-time interval. |
| Valid time | Half-open interval `[valid_from, valid_to)` during which the proposition is asserted to hold in the modeled world. Each endpoint independently records known, unknown, or explicitly unbounded state. |
| System time | Half-open interval over lexicographically ordered `(system_timestamp, tenant_revision)` boundaries during which a particular claim version was the system's current representation; per-claim version sequence identifies its local ordering. |
| Scope | Explicit context dimensions that delimit a proposition, such as environment, project, organization, or system. Unknown scope means the context was not established. |
| Canonical claim | The chosen stable identity representing a proven duplicate group for current navigation and aggregation. Canonical selection does not prove the claim true. |
| Duplicate source claim | A preserved claim identity whose information has been linked to the canonical identity; it is not deleted. |
| Retraction | An explicit later statement that a claim should no longer be relied on, without asserting that a conflicting claim is true. |
| Correction | A later operation that revises the system's representation of an assertion; old versions remain queryable at prior system times. |
| Audit event | Append-only explanation of an operation, actor/source, reason, and affected identifiers. It complements, but does not substitute for, queryable version rows. |

Non-negotiable invariants:

- A tenant boundary applies to every lookup, lock, insert, update, history query, and join. Composite tenant foreign keys remain the database backstop; application queries still explicitly filter by authenticated tenant.
- Original episode text and source evidence are retained. A merge changes claim relationships and evidence attribution, never source content.
- Unknown scope is not the empty/global scope and is not a wildcard match.
- Similar wording alone is never sufficient for an entity or claim merge.
- A reviewer decision records what MemoryMesh decided, not objective truth.
- Valid-time updates do not rewrite system-time history; a current correction creates a new system-time version.
- A retraction is not a valid-time end date and does not select an alternative claim.
- Every tenant state-changing transaction locks/allocates the tenant history revision before locking any claim, conflict, merge-key, or decision row; all writers follow this lock order.
- Each aggregate has at most one externally visible version per tenant revision. Multiple internal edits to the same claim, conflict case, or decision within one transaction are coalesced to the final state; internal operation events may preserve ordered intent but are not exposed as historical snapshots.
- Every state-changing operation writes state/version rows and audit provenance in one database transaction.

## 3. Scope-aware memory

### 3.1 Representation and normalization

Represent scope as a canonical JSON object of explicitly known dimensions, for example:

```json
{"environment":"production","project":"billing"}
```

Use `scope JSONB NULL` in the versioned claim state, where SQL `NULL` means **scope unknown/not supplied**. An explicitly known scope with no qualifiers is `{}` and, by recommendation in this design, means **global**: the assertion is intended to apply across all scope dimensions. `{}` must be accepted only through an explicit structured/API declaration; extraction must not infer it from omitted scope. Do not use a database default of `{}` for new extracted claims, and do not backfill legacy rows to `{}`. This is the proposed product semantic, not a capability of the current database.

Normalization must be versioned and deterministic:

- Keys: Unicode NFKC, trim/collapse whitespace, casefold, then validate against a controlled key grammar. Reject duplicate keys after normalization.
- String values: Unicode NFKC, trim/collapse whitespace, casefold for comparison; preserve a display/original value separately if user-visible casing matters.
- Non-string values: preserve their type and canonical JSON representation; do not equate `true`, `1`, and `"1"`.
- Arrays: only permit if a defined dimension explicitly declares set semantics; otherwise reject. Never silently sort arbitrary arrays.
- Store `scope_normalization_version` (or the normalization version in each immutable claim version) so future rule changes do not silently change old comparisons.
- Enforce size, depth, key-count, and allowed-dimension limits at request validation.

The first release should define a small supported vocabulary (`environment`, `project`, `organization`, `system`, `region`, and an explicitly extensible `custom` dimension). Unknown keys can be accepted only through a documented custom namespace; arbitrary provider-generated dimensions should not proliferate silently.

### 3.2 Unknown scope, global scope, and inheritance

Scope states are:

- **Known scoped:** one or more explicit dimensions are recorded.
- **Known global:** an explicit `{}` supplied through a contract that means global.
- **Unknown:** `NULL`; context is unavailable or not reliably inferred.

There is no implicit inheritance. An entity's organization or a request's environment must not fill in a claim's missing scope unless a separately approved, auditable source rule explicitly supplies it. This avoids making inferred context appear as asserted context.

### 3.3 Comparability and coexistence

Compare claims only when tenant, subject identity, normalized predicate, typed object domain, and applicable scope are comparable. Apply this deterministic scope relation before value or valid-time reconciliation:

1. If both scopes are known and normalized dimension/value maps are equal, they are same-scope and can be compared for duplicate, conflict, or temporal change.
2. For two nonempty known scopes, if any shared dimension has different normalized values, they are explicitly contradictory on that dimension and are disjoint for that dimension: they may coexist and do not conflict. This applies even if other dimensions match.
3. If all shared dimensions agree but there are additional dimensions on either side, the scopes are compatible but their intersection/containment semantics are not established. A strict subset/superset and disjoint dimension sets are therefore **potentially overlapping**, not automatically different-scope. If values differ, treat the pair as unresolved scope ambiguity; do not merge, confirm conflict, or select one until an ontology defines whether those dimensions partition or refine context. If values agree, preserve both as compatible assertions without creating a conflict case.
4. If either scope is unknown (`NULL`), it may overlap any known scope; it is never global. Differing values remain unresolved/ambiguous. Equal-valued claims stay separate as compatible assertions without a scope-ambiguity case.
5. Explicit global `{}` is defined here as applying to all scope values. Global vs known nonempty scope therefore overlaps. Same-valued claims may coexist as differently scoped assertions but are not duplicate-merge candidates under the exact-scope rule. Different-valued claims require review: known overlapping validity is a confirmed value conflict; unknown validity is temporal uncertainty. Do not automatically supersede the global claim or treat the scoped claim as false.
6. Equal normalized maps are same-scope. Apply typed value and valid-time rules: equivalent values may be duplicate candidates only if all duplicate identity requirements match; incompatible overlapping claims conflict; fully known adjacent/non-overlapping claims may be sequential; unknown validity remains unresolved.

Until a formal scope ontology exists, only equal maps and an explicit contradictory shared dimension produce deterministic same/disjoint relations. Every compatible-but-not-equal pair is potentially overlapping and remains unresolved when values differ. This rule covers both strict subset/superset scopes and disjoint dimension sets.

Examples:

| Claim A | Claim B | Expected behavior |
|---|---|---|
| Service version = 3.12, `{environment: production}` | Service version = 3.11, `{environment: production}` | Same scope; apply valid-time comparison and open conflict/review when intervals overlap incompatibly. |
| Service version = 3.12, `{environment: production}` | Service version = 3.11, `{environment: staging}` | Different explicit scopes; coexist, no value conflict. |
| Service version = 3.12, `NULL` scope | Service version = 3.11, `{environment: production}` | Scope unknown; unresolved/clarify. Do not call the first claim global or overwrite it. |
| Service version = 3.12, `{environment: production}` | Service version = 3.11, `{environment: production, region: west}` | Partial scope overlap without defined hierarchy; unresolved until a scope policy is defined. |
| Service version = 3.12, `{environment: production}` | Service version = 3.11, `{project: billing}` | No contradictory shared dimension; potentially overlapping and unresolved, not automatically different. |
| Explicit global version = 3.12, `{}` | Service version = 3.11, `{environment: production}` | Global applies to all scopes. Known overlapping validity creates confirmed conflict; unknown validity creates temporal review. Neither is automatically selected. |
| Explicit global version = 3.12, `{}` | Service version = 3.12, `{environment: production}` | Different scope breadth; preserve both assertions; not a duplicate merge under exact-scope identity. |

### 3.4 Retrieval and conflict effects

Retrieval applies exact scope filters first, but must also surface explicit global records because they apply to all scopes. A query without scope may show known scoped records as scoped records, but must not present any one value as universal when multiple environments/projects may apply. Unknown or potentially overlapping scopes and conflicting explicit global/scoped values must be disclosed as ambiguity. Include normalized scope, scope state (`unknown`, `global`, `scoped`), and display form when available.

Use distinct outcomes and case types:

- **Confirmed factual conflict:** scope overlap is established (equal scopes or explicit global-vs-scoped), typed values are incompatible, and valid-time overlap is established from known/unbounded endpoint states. Emit reconciliation outcome `conflict`; create `ConflictCase.conflict_type='value_mismatch'` or `'temporal_overlap'`; mark eligible claims disputed. This is the only outcome called a confirmed factual conflict.
- **Scope ambiguity:** scope could overlap but is not established (`NULL`, strict subset/superset, or compatible maps with disjoint dimension keys) and values differ. Emit `scope_ambiguous`; create a reviewable `ConflictCase.conflict_type='scope_ambiguity'`; keep claims in their prior statuses. This case is a review container and does not assert that the facts contradict. If values agree, keep both records without calling them a conflict or scope review.
- **Temporal uncertainty:** scope overlap is established but unknown valid-time endpoints prevent proving concurrent validity. Emit reconciliation outcome `unresolved` (reason `insufficient_temporal_evidence`) and create a reviewable `ConflictCase` of that type where warranted; do not mark claims disputed.
- **Proven disjoint scope:** at least one shared dimension is explicitly contradictory (for two nonempty maps). Emit the distinct reconciliation outcome `coexist` and do not create a conflict case.

An explicit global assertion overlaps all scoped assertions, so incompatible values with known overlapping validity can be a confirmed factual conflict. If its validity is unknown, use temporal uncertainty, not scope ambiguity. The answer policy must describe case type accurately and never label an ambiguity as a confirmed contradiction.

## 4. Duplicate merge and canonical claim lifecycle

### 4.1 Duplicate eligibility and selection

Duplicate matching must be based on structured identity, not textual similarity. A candidate must agree on tenant, resolved subject identity, normalized predicate, typed object value/entity reference, explicit comparable scope, and a specifically declared valid-time identity rule. Evidence, source episode, dates, and source claims must be inspected before merge.

For the initial implementation, automatic merging should be limited to exact, deterministic duplicates with the same typed value, same normalized known scope, and identical endpoint states and values, where each endpoint is either known or explicitly unbounded. If either endpoint is unknown, intervals differ, scope is unknown/partially comparable, entity identity is ambiguous, or evidence materially disagrees, do not merge. Keep separate claims and record an ambiguity/review outcome. This intentionally conservative rule does not need an additional validity-equivalence heuristic.

Canonical selection is stable and reproducible:

1. If the candidate group already has a canonical identity, retain it unless an explicit correction/administrative operation changes the canonical link.
2. Otherwise select the earliest persisted eligible claim by `(created_at, id)` within the tenant. This is a stable identity choice only, not a truth ranking.
3. Acquire a dedicated merge-key row for the normalized full duplicate identity (strategy in §4.4), then validate candidates and canonical roots while holding that row lock. A unique constraint on the merge key and operation idempotency prevent concurrent duplicate canonical groups.
4. If candidates point to different canonical groups, do not chain or collapse them automatically. Record a merge-conflict review outcome.

### 4.2 Evidence and source provenance

Keep existing `Evidence` rows and their original episode linkage intact. Add a claim-evidence association (or extend evidence associations in an additive way) that can distinguish:

- original source assertion/claim;
- canonical claim/version to which the evidence is attached;
- evidence relation (`supports`, `contradicts`, `contextual`, and when justified `corrects`/`retracts`);
- merge operation that established the canonical attachment;
- system-time interval in which that attribution was considered active.

On merge, attach evidence provenance to the canonical assertion without moving or rewriting the episode, quote, or original claim record. If the existing evidence row is keyed directly to one claim, preserve that relation as source provenance and add a canonical-link association; do not update the historical source claim ID in place.

### 4.3 Duplicate lifecycle and reversible correction

Add a lifecycle state for a merged source claim (or represent it in a versioned claim status) and a directed `claim_lineage`/`claim_merge` record from duplicate source identity to canonical identity. Enforce same-tenant relationships, no self-links, and acyclic canonical resolution. Do not delete the duplicate claim.

Each merge records an immutable operation ID/idempotency key, tenant, source claim IDs, canonical claim ID, actor/source, reason, policy version, evidence links, and timestamp. Retrying the same operation key and payload returns the original result; same key with a different payload is a conflict. Replaying extraction for the same source episode must not create duplicate claim versions, evidence links, merge events, or completion events.

Undo/correction is another append-only operation: close the current canonical-link attribution in system time and create a reversal/split lineage event. Restore a separate active claim projection when appropriate, but preserve all merge versions and evidence links so `known_as_of` before and after the reversal returns the correct relationship. A reversal must not withdraw or mutate the source evidence.

### 4.4 PostgreSQL locking, ordering, and recovery

Use a dedicated `claim_merge_keys` row, not a row lock on a potentially absent claim and not an advisory-lock hash as the sole correctness mechanism. Unlike advisory locks, the dedicated row has a database-enforced unique key, a persisted full-identity payload that can be compared for hash collisions, and inspectable operational state. Its unique identity is `(tenant_id, identity_hash)` where `identity_hash` is SHA-256 over a canonical serialization of the complete duplicate identity: subject ID, normalized predicate, typed object kind/value or object entity ID, normalized scope including scope state, and both valid-time endpoint states/values. Store the canonical identity payload beside the hash. On hash conflict, lock the existing row and compare the full payload; if it differs, fail closed and record a hash-collision integrity error rather than merge.

The row is materialized safely with `INSERT ... ON CONFLICT DO NOTHING`, followed by a tenant-filtered `SELECT ... FOR UPDATE`. This creates a lockable row if absent and relies on the unique constraint to serialize concurrent creators. The merge key is an index/coordination record only; it does not itself assert that a merge is appropriate.

Lock acquisition order (the tenant revision lock is always first for any state-changing transaction):

1. Resolve candidate IDs and authenticate the tenant without taking domain-row locks; validate request shape and source references.
2. Lock the tenant history-clock row and allocate the transaction's revision/timestamp before any merge or claim row locks.
3. Compute all merge-key hashes; sort them lexicographically and upsert/lock in that order to avoid deadlocks when one request handles multiple identities.
4. Lock candidate claim rows by `(tenant_id, claim_id)` ascending, then every lineage-path and canonical-root row by ID ascending.
5. Validate the full identity payload, candidate eligibility, current versions, and all canonical roots while locks are held.
6. Insert merge operation, temporal lineage/evidence links, versions, and audit rows atomically; commit releases locks.

For two concurrent overlapping merge attempts with the same identity, the first lock holder validates and commits the canonical link. The second then re-reads current lineage and idempotency state after acquiring the lock; it returns the first result for the same operation key or joins the existing canonical root only if all candidates are still eligible and the request is semantically equivalent. If candidates resolve to different canonical roots, fail to review rather than auto-chain roots.

Canonical-root validation follows lineage to its terminal root and records every claim ID on both paths. Lock the union of those path claims plus candidate/root claims in sorted ID order, then re-read lineage and recompute paths while locked; if a path changed, retry the transaction. Reject self-links and a proposed edge if the target root reaches the source claim; this prevents cycles. The per-identity key serializes equivalent claims, while locking all affected path/root IDs in sorted order serializes cross-key root changes. A database recursive integrity query should periodically detect legacy/corrupt cycles; normal merge correctness must not depend on that background check.

The unique `(tenant_id, idempotency_key)` constraint on the merge operation makes retries durable. Matching payload returns the original operation; a different payload with the same key is a conflict. A transaction failure rolls back merge rows, claim versions, evidence links, and audit together; the key row may remain as a harmless identity lock record if it was committed separately, but the operation transaction should normally create it within the same transaction, so failure rolls it back too. Retrying safely upserts/reacquires it and re-evaluates current state.

## 5. Explicit retraction

### 5.1 Operation contract

Retraction should be an explicit tenant-scoped operation with:

- claim identity and optional expected version for optimistic concurrency;
- non-empty reason code and human-readable rationale;
- actor type/id or authenticated service identity;
- source evidence/episode IDs when the retraction is itself evidence-backed;
- idempotency key;
- operation time assigned by the server/database, never trusted from the client.

The retraction record stores `tenant_id`, `claim_id`, `claim_version_id`, reason, actor/source attribution, retraction system timestamp, supporting evidence references, operation ID, and supersession/reversal reference where applicable. Validate all referenced evidence belongs to the same tenant and is relevant to the claim. The application must not accept a client-supplied tenant ID as authority.

### 5.2 Semantics

Retraction closes the current system-time claim version and appends a new version with status `retracted`. It does **not** set `valid_to` to the retraction timestamp: valid time is world time, while retraction time is when MemoryMesh learned/decided to withdraw the assertion. It does not delete episodes, evidence, conflict membership, or prior versions, and does not imply that an alternative conflicting claim is correct.

The reason should distinguish at least: source correction, source withdrawal, extraction error, duplicate/identity error, and reviewer withdrawal. Legal deletion, privacy erasure, retention expiry, and tenant offboarding are **not retraction reasons**. They are separate controlled workflows with separate authorization, legal basis/retention policy, impact analysis across episodes/evidence/versions/exports/backups, and audit requirements. Their audit record must not preserve legally erased content; it should retain only the minimum legally permitted deletion receipt. Those policies require privacy/legal approval before design or implementation. Ordinary retraction preserves the source episode and evidence and is not secure erasure.

### 5.3 Retrieval and conflict effects

- Current retrieval excludes retracted claims from ordinary affirmative answers, but may return them in history/decision context with explicit retracted status and evidence citations.
- A `known_as_of` query resolves by logical timestamp within the read snapshot; exact before/after retraction history uses the returned `known_as_of_revision` cursor.
- A retracted claim remains visible in relevant conflict history. Retraction alone does not resolve or dismiss an open case and does not select a surviving side. A reviewer must separately resolve/dismiss the case with rationale.
- If a retraction removes one side from current answer eligibility, the answer policy may state that one record was retracted, but must not say the other side is verified solely for that reason.
- Retraction should be auditable and idempotent; repeated matching requests return the existing operation, not another version transition.

## 6. Bitemporal history

### 6.1 Time semantics and valid-time endpoint states

Valid time is half-open `[start, end)`. Each endpoint has an explicit state:

| Endpoint state | Meaning | Storage | API representation |
|---|---|---|---|
| `known` | A specific instant is known. | `*_state='known'`, timestamp non-NULL. | `{"state":"known","at":"2026-01-01T00:00:00Z"}` |
| `unknown` | The source/system cannot establish the boundary. | `*_state='unknown'`, timestamp NULL. | `{"state":"unknown","at":null}` |
| `unbounded` | The interval intentionally has no bound in that direction. | `*_state='unbounded'`, timestamp NULL. | `{"state":"unbounded","at":null}` |

The proposed version schema therefore uses `valid_from_state`, `valid_from`, `valid_to_state`, and `valid_to`. Checks require timestamps exactly for `known`, and NULL timestamps for the other states. The start may be explicitly unbounded toward the past; the end may be explicitly unbounded toward the future. Reject nonsensical direction/state combinations. If both endpoints are known, require `valid_to > valid_from`. For valid-time containment, known start is inclusive and known end exclusive; an unbounded endpoint imposes no bound; an unknown endpoint means applicability cannot be established and must not be treated as unbounded.

API input/output uses the structured endpoint object above. Do not overload JSON `null` to mean both unknown and unbounded. Existing API fields `valid_from` and `valid_to` are scalar nullable datetimes; during compatibility, legacy input with a timestamp maps to `known`, while omitted/null maps to `unknown` unless a separate explicit state says otherwise. Existing database NULLs cannot establish whether the original author meant unknown or unbounded, so every legacy NULL endpoint is backfilled as `unknown`. This preserves uncertainty rather than changing historical behavior silently.

`system_valid_from` and `system_valid_to` are database-assigned logical transaction timestamps, not commit timestamps. A current version has an open end. `recorded_at` remains source/row creation time and is not substituted for version boundaries.

System ordering uses two coordinates:

- `system_valid_from`/`system_valid_to`: database-generated UTC `timestamptz` logical timestamps. Under the tenant clock lock, assign `effective_system_timestamp = greatest(clock_timestamp(), prior_effective_system_timestamp)`; store the nondecreasing value and database precision. Do not call it the transaction's commit time.
- `version_no`: monotonically increasing integer per claim, allocated while holding that claim's row lock. It defines the order of versions for that claim.
- `tenant_revision`: monotonically increasing revision allocated by locking one tenant history-clock row for every state-changing transaction. A single tenant revision covers all affected claim, conflict, decision, retraction, and merge records in that transaction. This serialization point is necessary for consistent cross-claim snapshots and must be evaluated for tenant write throughput.

System boundaries are ordered lexicographically by `(effective_system_timestamp, tenant_revision)`. Store `system_revision_from` and `system_revision_to` alongside timestamps; a version is current when its end pair is open. A transition closes the old pair at the new operation pair and opens the new pair there. The system interval is `[start_pair, end_pair)`. A single transaction is atomic and receives one revision; each claim, conflict case, and decision has at most one version row for that revision. Repeated edits inside the transaction update the pending in-memory/projection state and append internal events, then persist only the final snapshot; no zero-length or externally unaddressable intermediate version is inserted.

`known_as_of=<timestamp>` means: in the retrieval transaction's consistent database snapshot, select the greatest committed tenant revision whose **effective logical system timestamp** is `<=` the requested UTC timestamp. At an exact timestamp boundary, include the highest visible revision assigned that timestamp. This answers “what version does the database currently expose for logical transaction time T?” It does **not** prove which data was externally visible to clients at wall-clock instant T, because the timestamp is assigned before the writer commits. A write in progress remains invisible until commit; a delayed commit may become visible to a later query even though its assigned timestamp is earlier than that commit. Therefore timestamp-only history is not an exact commit-visibility history.

The tenant clock stores the greatest effective timestamp already assigned. If the database wall clock moves backwards, clamp later assigned timestamps to that prior maximum; timestamps remain UTC-formatted logical labels but can temporarily be later than physical wall time until the clock catches up. During that period, a physical-time cutoff earlier than the clamped logical timestamp does not include those later revisions even though they may already be committed. Revisions continue increasing and preserve exact order. If timestamps tie because of clamping or database precision, timestamp lookup resolves to the highest visible revision with that timestamp and cannot address intermediate revisions. The authoritative exact-ordering mechanism is `known_as_of_revision` (a tenant-bound revision cursor), returned with every response. Use that cursor to replay the exact committed snapshot. A timestamp query can resolve to a different latest-visible revision as delayed commits become visible; once resolved, the returned revision cursor is stable. Do not claim timestamp-only queries reconstruct exact commit-time knowledge.

Therefore timestamp-based queries **cannot distinguish every operation** when timestamps tie or a commit is delayed. The API must expose `known_as_of_revision` (or a history cursor carrying tenant revision) for exact replay/audit navigation. If both timestamp and revision are supplied, require that the revision was assigned at or before the requested timestamp and is visible in the database snapshot; reject inconsistent pairs. `known_as_of` remains a convenient logical-time filter; the revision cursor is the exact ordering token. No API or documentation may imply that timestamps alone totally order all writes or identify exact client-visible commit time.

The two axes answer different questions:

- **What does the currently visible database snapshot report for logical transaction cutoff T about world date V?** Resolve T to a tenant revision in one repeatable-read snapshot, then select that revision's claim versions and test valid time. This is not guaranteed to be the exact data externally visible at wall-clock instant T.
- **What does the system currently believe about world date V?** Select open system versions, then test valid time V.
- **What was true at a world date according to the system's current knowledge?** This is the prior query phrased with current system time; it does not claim objective truth, only the current stored account.
- **What changed when late evidence arrived?** Compare versions at the tenant revisions immediately before and after the late operation. Earlier revision snapshots remain unchanged.

If `known_as_of` is omitted, capture the greatest effective logical timestamp and visible tenant revision at the start of the retrieval transaction. If supplied, validate timezone awareness and resolve its revision once within the same repeatable-read snapshot. Pass that revision to every claim, evidence attribution, conflict, decision, and audit-history query; do not query current mutable projections in a later snapshot. Store both the requested timestamp and resolved revision in response metadata. A caller needing a repeatable point-in-history must send the returned revision cursor on subsequent requests.

### 6.2 Claim versioning and transitions

`ClaimVersion` is an immutable full snapshot of the answer-relevant business state: normalized predicate, typed object representation, scope and normalization version, valid-time endpoint states/values, lifecycle status, canonical/lineage reference, optional `supersedes_claim_id`, per-claim `version_no`, and `system_revision_from/to`. Its business payload is immutable; the prior version's system-end timestamp/revision may be set exactly once when the next version is inserted in the same transaction. It also carries its system timestamp interval, change operation/event ID, and snapshot hash. Keep the existing `claims` table as a compatibility/current projection during migration; all mutations must update that projection and insert/close versions in the same transaction. After all read paths use the version table, consider making the projection explicitly rebuildable.

For each mutation, under the tenant revision lock and the aggregate row locks:

1. Resolve tenant from trusted server context and read the expected version without a domain-row lock; reject a client tenant ID.
2. Before taking any claim or other domain-row lock, lock the tenant history-clock row, allocate the next tenant revision, and obtain the database-generated UTC operation timestamp. Then lock the claim row, revalidate tenant/current version against the expected version, and allocate `version_no = prior_version_no + 1`.
3. Apply all internal operations to transaction-local final state. Record internal actions in append-only state/decision events with an ordinal if needed for audit, but do not insert intermediate versions for the same aggregate/revision.
4. Close at most one old current version and insert exactly one final snapshot for each changed claim at this revision, with `version_no = prior_version_no + 1`. Enforce `UNIQUE (tenant_id, claim_id, tenant_revision)`. If the business state returns to its starting value within the transaction, retain the operation events but emit no new state version unless externally meaningful metadata changes; never create a zero-length or externally unaddressable version.
5. Apply the same coalescing rule to each conflict case and decision: at most one `ConflictCaseVersion` and one `MemoryDecisionVersion` per aggregate per tenant revision. Keep ordered operation events when multiple internal transitions matter for audit, but historical reads at that revision expose only the transaction's final committed state.
6. Update the compatibility projection and append audit/decision/retraction/merge records and outbox events in the same transaction. All records affected by the operation carry the same tenant revision.
7. Commit atomically; on failure, the history-clock increment and all version changes roll back together, and retry is possible.

All lifecycle transitions are versioned: pending/accepted/disputed/rejected/superseded/retracted/merged; scope/value/valid-time corrections; duplicate canonical changes; reviewer accept/reject/defer/dismiss/supersede decisions; and conflict status transitions. Transient states within one transaction are audit events, not bitemporal versions. Conflict case and decision history must also be append-only or versioned so that historical claim state is not paired with today's conflict resolution.

Do not store only a current status on a mutable row and expect audit JSON to reconstruct all prior state. Audit events explain transitions; version rows and tenant revisions support indexed, deterministic as-of queries. In a transaction that changes several claims or a conflict and its claims, all associated state is visible at the same tenant revision or not visible at all.

### 6.3 Historical conflict and decision consistency

**Invariant:** A historical memory response must never combine claim versions from one system-time snapshot with conflict-case or reviewer-decision state from another.

Version/snapshot the conflict case's status, type, description/summary, associated claim IDs, resolution state, and operation revision. Version each reviewer decision's decision type, selected claim, reviewer identity, rationale, supporting evidence IDs, and system-time/revision boundaries. `MemoryDecision` currently records a decision row, but the associated `ConflictCase.status` and claim statuses are mutable; that is not sufficient for historical reconstruction.

At retrieval start, resolve one effective pair `(known_as_of_timestamp, tenant_revision)` and hold one PostgreSQL repeatable-read snapshot. Apply that same tenant revision to:

- claim versions and claim lifecycle state;
- conflict-case versions and case-to-claim associations;
- decision versions, including selected claim, reviewer identity, rationale and supporting evidence references;
- evidence-to-claim/canonical attribution links;
- retraction and merge lineage;
- relevant audit/history records.

Where an immutable source row such as the original episode or evidence itself has not changed, retrieve it by tenant-scoped ID, but only expose it through the versioned association that is active at the selected revision. If any affected subsystem lacks a version/snapshot at that revision, mark historical retrieval incomplete and do not produce an ordinary answer. For every returned conflict, assert that all included claim, decision, selected-claim, and evidence-attribution records are visible at exactly the same tenant revision. A mismatch is an integrity error, never something to repair by taking the latest row.

### 6.4 Historical limits of current rows

Existing rows cannot reconstruct:

- the previous values of a claim after its current fields/status were changed;
- when each status transition became known or its prior status;
- whether a claim was previously accepted, disputed, superseded, rejected, or retracted;
- a prior scope, because scope was not stored;
- whether a missing scope means global or unknown;
- the system's belief at an arbitrary past time from `recorded_at` or `created_at`;
- the exact pre/post merge canonical relationship or evidence attribution;
- whether a retraction/correction was applied, and its exact prior state, absent a dedicated event;
- prior conflict case/decision states where only the current mutable row remains;
- prior valid-time boundaries if they were edited in place.

At migration cutover, the system can create one baseline version per existing claim that states only: “this is the state visible at cutover.” It cannot truthfully claim that this state was the system belief at the older `recorded_at` timestamp. Use cutover time as `system_valid_from`; preserve original `recorded_at` separately as metadata. Legacy scope is `NULL/unknown`. Do not synthesize historical transitions.

## 7. Entity relationship model

Proposed logical structure (existing entities shown; `*` marks new tables or relationships):

```mermaid
erDiagram
    TENANT ||--o{ EPISODE : owns
    TENANT ||--o{ ENTITY : owns
    TENANT ||--o{ CLAIM : owns
    TENANT ||--|| TENANT_HISTORY_CLOCK : serializes_changes*
    TENANT ||--o{ TENANT_HISTORY_EVENT : orders_changes*
    ENTITY ||--o{ CLAIM : subject_or_object
    CLAIM ||--o{ CLAIM_VERSION : has_immutable_state*
    EPISODE ||--o{ EVIDENCE : supplies
    CLAIM ||--o{ EVIDENCE : original_source_claim
    CLAIM_VERSION ||--o{ CLAIM_EVIDENCE_LINK : receives_evidence*
    EVIDENCE ||--o{ CLAIM_EVIDENCE_LINK : attributed_by*
    CLAIM ||--o{ CLAIM_LINEAGE : source_or_canonical*
    CLAIM ||--o{ CLAIM_RETRACTION : retracted_by*
    CLAIM ||--o{ CLAIM_STATE_EVENT : changes_by*
    CLAIM ||--o{ CLAIM_MERGE_KEY : coordinates_merge*
    CONFLICT_CASE ||--o{ CONFLICT_CLAIM : associates
    CLAIM ||--o{ CONFLICT_CLAIM : participates
    CONFLICT_CASE ||--o{ CONFLICT_CASE_VERSION : snapshots*
    CONFLICT_CASE ||--o{ MEMORY_DECISION : reviewed_by
    MEMORY_DECISION ||--o{ MEMORY_DECISION_VERSION : snapshots*
    AUDIT_EVENT ||--o{ CLAIM_STATE_EVENT : explains*
    AUDIT_EVENT ||--o{ CLAIM_LINEAGE : explains*
    AUDIT_EVENT ||--o{ CLAIM_RETRACTION : explains*
    TENANT_HISTORY_EVENT ||--o{ AUDIT_EVENT : revision_tags*
```

Every new relation containing tenant-owned IDs carries `tenant_id` and composite foreign keys to `(tenant_id, id)`. Cross-tenant links must fail at the database layer, not merely return no rows. Apply the same rule to evidence-to-version links, lineage, retraction, version-to-event references, conflict membership, and decision evidence references.

## 8. State transitions

### 8.1 Claim lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending: extracted / structured ingest
    pending --> accepted: authorized review decision
    pending --> disputed: incompatible comparable claim
    pending --> rejected: explicit rejection
    accepted --> disputed: newly discovered incompatible claim
    accepted --> superseded: explicit supported temporal transition
    accepted --> rejected: explicit review correction
    disputed --> accepted: explicit selection; alternatives preserved
    disputed --> rejected: explicit rejection of this claim
    disputed --> superseded: explicit safe supersession
    pending --> merged: exact duplicate linked to canonical
    accepted --> merged: exact duplicate linked to canonical
    superseded --> merged: only if exact duplicate lifecycle rules permit
    pending --> retracted: explicit retraction
    accepted --> retracted: explicit retraction
    disputed --> retracted: explicit retraction; conflict remains unresolved
    superseded --> retracted: explicit retraction of historical assertion
    rejected --> retracted: record withdrawal/correction of rejection if supported
    merged --> pending: explicit audited unmerge/split creates a new version
    retracted --> pending: explicit audited reinstatement with new evidence
```

This diagram describes valid committed transitions, not in-place status edits. A transaction that passes through several states records ordered internal operation events but materializes only its final state once per aggregate/revision; transient statuses are not externally queryable versions. Add `merged` and `retracted` to the proposed `ClaimVersion` lifecycle enum; do not overload the current projection's status silently. The compatibility projection must be updated only after all readers understand these statuses. Reinstatement or unmerge is an explicit operation, never a silent reversal.

### 8.2 Duplicate merge lifecycle

```mermaid
stateDiagram-v2
    [*] --> separate: independently ingested claims
    separate --> candidate: deterministic structured match
    candidate --> separate: ambiguous / interval or scope mismatch
    candidate --> merged: exact duplicate, transactionally linked
    merged --> split: audited correction / unmerge
    split --> separate: both identities again independently navigable
```

### 8.3 Conflict and decision lifecycle

```mermaid
stateDiagram-v2
    [*] --> open: incompatible same-scope claims or reviewable ambiguity
    open --> under_review: reviewer defers / begins review
    under_review --> resolved: explicit accept/reject/supersede with rationale
    open --> resolved: explicit authorized decision
    open --> dismissed: administrative dismissal with reason
    under_review --> dismissed: administrative dismissal with reason
    resolved --> open: future explicit reopen operation only
    dismissed --> open: future explicit reopen operation only
```

Conflict transitions also require immutable version/event history and follow the one-final-version-per-case/revision rule. A case with `conflict_type='scope_ambiguity'` is explicitly a review ambiguity, not a confirmed conflict; it does not set participating claims to disputed. Confirmed `value_mismatch`/`temporal_overlap` cases are created only by the criteria in §3.4. Dismissed does not mean the facts agree; resolved means a recorded policy/reviewer disposition, not semantic truth.

## 9. Database and forward-only migration plan

### 9.1 Proposed additions

| Table/field | Purpose and principal constraints |
|---|---|
| `claim_versions`* | Full claim business-state snapshots. PK UUID; tenant FK; `(tenant_id, claim_id, version_no)` and `(tenant_id, claim_id, tenant_revision)` unique; status check includes pending/accepted/rejected/superseded/disputed plus proposed merged/retracted; endpoint-state/value fields; system timestamp and revision coordinates; paired NULL/non-NULL end-coordinate check and lexicographic end pair greater than start pair; partial unique index allowing one current version per tenant/claim; indexes `(tenant_id, claim_id, system_revision_from DESC)`, `(tenant_id, subject_entity_id, normalized_predicate, status)`, and valid-time lookup fields. Business payload is immutable; an open system end may be closed once. Serialize mutations through tenant clock and claim locks; timestamp-only exclusion cannot represent tied timestamps correctly. |
| `tenant_history_clock` and `tenant_history_events`* | One locked clock row per tenant plus append-only `(tenant_id, revision, system_timestamp, operation_id)` records. Acquire it before any other write lock; allocate revision while holding the row lock through commit; unique `(tenant_id, revision)`. This provides commit-ordered tenant snapshots and exact revision cursors. |
| `audit_events.tenant_revision`* | Nullable/additive revision reference for new state-changing audit events; composite tenant FK to the tenant history event. Existing audit rows remain unversioned historical artifacts and cannot be assigned fabricated revisions. |
| `claim_evidence_links`* | Tenant-scoped, temporal link from evidence to claim/version, relation, original source claim, canonical target, merge operation and system interval. Unique active association for the same evidence/version/relation/operation. |
| `claim_lineage_events`* | Append-only duplicate/merge/split/canonical operations, source and canonical claims, actor/source, reason, idempotency key, operation/audit IDs, timestamp and tenant revision. Same-tenant composite FKs; no self-link. Acyclicity is enforced by serialized root locks and recursive validation before edge insertion. |
| `claim_merge_keys`* | Materialized lock rows keyed by `(tenant_id, identity_hash)` with canonical identity payload. Unique constraint creates missing keys safely through upsert; locking an absent claim row is never relied on. Used for serialization, not as a fact/merge assertion. |
| `claim_retractions`* | Immutable retraction operation with tenant, claim/version, reason code/rationale, actor/source, operation timestamp and tenant revision, evidence references, idempotency key, and reversal reference. Legal/privacy deletion reason codes are prohibited. |
| `claim_state_events`* | Typed operation/event record for transitions not naturally represented by a decision, with tenant, claim, before/after version IDs, actor/source, reason, policy version, idempotency key, tenant revision, and `event_ordinal` for multiple internal events in one transaction. Events do not create intermediate queryable snapshots. Avoid duplicating unrestricted JSON as the only record. |
| `claim_versions.scope` and valid endpoint states* | Nullable JSONB scope (`NULL` unknown; `{}` explicitly global); scope normalization version. Each valid endpoint has a state enum (`known`, `unknown`, `unbounded`) and nullable timestamp, with consistency checks and direction checks. |
| Claim projection columns (optional/additive) | `canonical_claim_id` or current lifecycle status may be added nullable to `claims` only if required for compatibility; authoritative history remains in version/lineage tables. Same-tenant composite FK and no self-reference. |
| `conflict_case_versions` and `memory_decision_versions`* | Snapshot conflict status/type/summary/associated claim IDs and reviewer decision state at a tenant revision. Unique `(tenant_id, aggregate_id, tenant_revision)` allows at most one final snapshot per aggregate/revision. Case types distinguish confirmed `value_mismatch`/`temporal_overlap` from `scope_ambiguity` and `insufficient_temporal_evidence`; ambiguity cases never imply disputed claim status. Decision version includes selected claim, reviewer identity, rationale, decision type, supporting evidence references, and system start/end timestamp plus revision. Use checks/composite tenant FKs and immutable business payloads. Existing `MemoryDecision` is append-only, but `ConflictCase.status` and claim statuses are mutable; appending decisions alone is insufficient. |

Avoid storing copied source content in history tables. Avoid deleting `Evidence`, `Episode`, `Claim`, `ConflictCase`, or `MemoryDecision` during ordinary merge/retraction.

### 9.2 Migration sequence

All revisions are forward-only and additive; do not rewrite applied migrations. Use a maintenance cutover with a database-enforced write fence. A parity query alone is not a write-safety mechanism.

1. **Expand schema while old writes still work:** add nullable/additive history tables and indexes, tenant clock, baseline progress table, and a cutover guard/control row. Do not require version rows yet. Preserve the existing app's behavior during this preparatory release. Ensure runtime DB roles are non-owner roles so their DML can be revoked; reserve a separate migration owner role.
2. **Fence and drain legacy writers:** announce a write maintenance window; stop all API replicas, scripts, schedulers, and workers that can mutate memory data. Revoke `INSERT/UPDATE/DELETE` on every application write table (episodes, entities, claims, evidence, conflicts/associations, decisions, audit, and outbox) from the old runtime role (and rotate/disable its credentials). Drain active transactions; inspect `pg_stat_activity` and terminate any remaining legacy writer sessions. Keep reads available if safe. Mutation endpoints return an explicit maintenance response with a correlation ID; log rejected attempts. Require idempotency keys on write operations so clients can retry safely after unfreeze. This is the snapshot boundary: every transaction committed before drain is in the baseline; no transaction can commit during backfill.
3. **Install version-write enforcement before backfill:** add deferred constraint triggers (or equivalent database-enforced checks) on mutable claim, conflict, and decision projections. Once enforcement is enabled, each changed aggregate must have exactly one matching final version at the tenant revision in that transaction; stale old binaries cannot write successfully even if they acquire a credential accidentally. Keep the guard closed to application writes while baseline work runs.
4. **Backfill under the fence:** after drain, record a stable per-tenant inventory manifest (IDs/counts/hashes) and reserve one baseline revision/timestamp per tenant. Snapshot claims, their existing evidence-attribution links, conflict cases/associations, and decisions in bounded batches that all use that same baseline revision; map legacy null valid endpoints and all legacy scope to unknown; do not synthesize earlier history. Persist each batch's cursor/checksum and progress marker transactionally. The write fence keeps the source projections static while batches run, so the assembled baseline is one cutover snapshot even though the batches commit separately. Do not open writes or historical reads until every aggregate and evidence link in the manifest is backfilled and the tenant is marked complete. Verify counts, IDs, tenant ownership, projection hashes, one-current-version constraints, and sample historical responses before marking complete. A repeated batch is a no-op only when the stored snapshot hash matches; otherwise stop for investigation.
5. **Deploy the dual-write release while writes remain fenced:** deploy the application that writes projections, versions, operation events, and audit with one tenant revision inside one transaction. Point it at a new versioned runtime DB role. Keep the legacy role revoked. Run read-only and canary validation against isolated test records, including the deferred guards and rollback path, without enabling production writes.
6. **Enable dual-write and unfreeze atomically:** only after every tenant baseline is complete and validated, grant DML to the versioned runtime role and open the DB guard in a single controlled operation. Start only the new application version. Old binaries remain fenced by revoked credentials and the database triggers. From this instant, all accepted writes dual-write and the trigger rejects any projection mutation lacking its matching same-revision version.
7. **Detect and reconcile missed writes:** during the fence, failed write attempts are visible as request/database errors and deployment logs; reconcile them by client retry/idempotency key after unfreeze. After unfreeze, deferred triggers reject unversioned writes at commit. Run continuous integrity queries for projection/version mismatch, missing current versions, duplicate versions per aggregate/revision, and revision gaps without matching history events; alert and stop writes on mismatch. Compare the pre-cutover inventory/hash manifest to the baseline, then compare post-cutover changes through tenant revision/event IDs. Never “repair” differences by guessing state; replay an idempotent source operation or create an audited correction.
8. **Recovery:** if schema expansion fails, old writes continue because the fence was not activated. If fencing or backfill fails, leave legacy DML revoked, keep the guard closed, and restart failed tenants from their atomic progress markers; a batch either commits its complete baseline or rolls back. If dual-write deployment/canary fails, keep writes fenced and roll application code back while leaving additive schema and baseline intact. Do not re-enable legacy writes after baseline because they cannot populate history; restore write service only with a corrected versioned writer. If a post-unfreeze integrity trigger rejects a write, that transaction rolls back wholly; fix the writer and retry with its same idempotency key.
9. **Read-path cutover and lifecycle enablement:** switch historical reads only after trigger enforcement and integrity checks are active. Use a single repeatable-read snapshot and one resolved timestamp/revision. Enable scope-aware reconciliation, merge, and retraction only after their complete versioned paths are deployed. Keep compatibility projections until a separately reviewed removal migration.

### 9.3 Legacy rows and rollback posture

Legacy scope is unknown (`NULL`), not global `{}`. Each legacy NULL valid endpoint maps to endpoint state `unknown`, not `unbounded`. Legacy current status/value/validity is copied as a cutover snapshot, not reconstructed at `recorded_at`. Existing equal/duplicate claims remain separate until a user-visible, evidence-backed merge operation is approved. Legacy evidence remains attached to its original claim and episode; a new canonical attribution link is added only for future approved merges.

An additive migration downgrade may remove only newly added tables/indexes/constraints if no new data depends on them, but doing so would discard newly accumulated history. Operational rollback should normally roll application code back while retaining additive schema/data; destructive downgrade is not a routine recovery mechanism. Migrations still need reversible DDL where safe, but data loss must be explicit and blocked when lifecycle data exists.

## 10. Service and API implications

| Area | Required behavior/change | Acceptance criteria |
|---|---|---|
| Extraction | Extract scope only from explicit evidence/structured input; unknown stays unknown. Normalize scope and predicate with versioned rules. Persist first `ClaimVersion`, evidence link, extraction audit, and reconciliation outcome atomically. Use extraction idempotency so retries do not duplicate versions/links. | Exact quoted evidence remains byte-for-byte source grounded; missing scope remains NULL; transaction rollback leaves no partial claim/version/evidence state. |
| Entity resolution | Continue exact normalized name/type within tenant; ambiguity creates review instead of fuzzy merge. Scope does not imply entity identity. | Cross-tenant candidates never appear; ambiguous names never produce automatic claim merge. |
| Reconciliation | Add scope comparability before value/valid-time comparison. Emit `scope_ambiguous` for incompatible values where scope may overlap but is unknown/compatible-unequal; emit `coexist` for a proven disjoint scope; reserve `conflict` for established scope+valid-time overlap and incompatible typed values. Temporal uncertainty after established scope overlap remains `unresolved`. | Only confirmed conflict marks eligible claims disputed. Scope ambiguity creates `scope_ambiguity` review case and preserves prior claim statuses. Different explicit values proven disjoint coexist. No unknown/compatible-unequal scope is mislabeled as factual conflict. |
| Duplicate service | Add explicit merge candidate/commit operation, canonical resolution, evidence attribution links, source lineage, audit and idempotency. Require human review for ambiguous candidates. | Concurrent same-pair merge results in one canonical root and one operation; evidence/episode/source claims survive; audited split restores prior identity view. |
| Conflict resolution | Version claim statuses and conflict-case statuses, decisions, evidence references, reviewer attribution, and effective system times atomically. Reopen must be an explicit new operation. | `known_as_of` before/after decision returns respective statuses/case state; dismissal never answers conflict as resolved; every action is tenant-scoped. |
| Retraction service | Authenticated tenant-scoped route/service, reason, actor/source, evidence refs, optimistic expected version, server operation time, idempotency. No automatic conflict winner. | Retry is idempotent; retracted claim disappears from affirmative current answers but remains in history/conflicts; alternative stays unverified. |
| Retrieval | Add `known_as_of`, scope filter, system-time selection, canonical and source-claim details, lineage/retraction history, completeness indicators, and relevant evidence links. Join/filter tenant on every table. | Valid-time and system-time axes can be independently set; truncated/ambiguous retrieval is disclosed; no cross-tenant IDs/evidence/decisions leak. |
| Answer policy | Remain deterministic/pure. Distinguish evidence types, claim status, scope ambiguity, retraction, conflict state, canonical duplicate support, and retrieval incompleteness. No ordinary `ANSWER` on unresolved comparable conflict or truncation. | Never silently choose disputed values; never treat pending/retracted/superseded as current fact; citations use existing evidence IDs only. |
| Audit | Add typed events for scope normalization, merge, unmerge, retraction, claim version transition, conflict reopen/decision, and migration baseline. Store actor/source, reason, operation/idempotency, before/after version IDs. | Each state change has a same-transaction audit reference; audit and current version cannot disagree after rollback/retry. |
| API contracts | Add scope to structured ingestion and query/list/detail; add `known_as_of` plus exact `known_as_of_revision` history cursor; represent validity endpoints as `{state, at}`; expose logical timestamp/revision and their non-commit-time semantics, version IDs, retraction and canonical lineage; expose reconciliation outcome and distinguish confirmed conflict cases from scope/temporal review cases; add explicit `POST /memories/{id}/retract`; optionally add merge preview/commit endpoints. Tenant comes only from auth context. Require idempotency keys for mutations to support safe retries across maintenance fencing. | OpenAPI documents half-open boundaries, `known`/`unknown`/`unbounded`, NULL/global scope, timestamp tie and delayed-commit limitations, exact revision cursor, outcome/case semantics, status semantics, idempotency, permissions and pagination; unauthorized tenant selection is impossible. |

Current APIs/services are demo-tenant scoped through server configuration and do not yet provide full user auth/RBAC. Before exposing merge, retraction, or reviewer decisions beyond the demo context, actor identity and authorization must be real server-side identities, not caller strings or fixed demo reviewer labels.

## 11. Example scenarios

### Scenario A: Production and staging differ

Two explicit claims for `runtime_version` have scopes `{environment: production}` and `{environment: staging}`. They are proven disjoint and coexist even if validity intervals overlap; no conflict case is created. A query scoped to production sees the production claim; an unscoped query must report that results are environment-specific and must not choose one as universal.

### Scenario B: Scope absent in legacy and new claim

An old row has no scope, therefore its baseline version is `NULL`. A new production claim has a different value and an overlapping known valid interval. The policy emits `scope_ambiguous` and creates a `scope_ambiguity` review case, not a confirmed value-conflict case; both claims keep their prior statuses. It does not rewrite the legacy row as production or global. User/reviewer clarification can create a new version with explicit scope, retaining the unknown-scope baseline.

### Scenario C: Compatible but unequal scopes

One claim is scoped to `{environment: production}` and another to `{project: billing}`. They have no contradictory shared dimension, so the scopes are potentially overlapping. If values differ, reconciliation emits `scope_ambiguous` and opens a scope review case; it does not mark either claim disputed or claim a factual conflict. If values agree, both assertions remain retrievable with their separate scopes and no conflict case is created.

### Scenario D: Explicit global versus scoped claim

An explicitly global `{}` claim applies to every scoped context. Different values with known overlapping valid intervals form a confirmed `conflict`; differing values with unknown valid boundaries form `unresolved` temporal review, not scope ambiguity. Neither case auto-selects a value.

### Scenario E: Exact duplicate source

Two episodes independently assert the same typed value, same entity/predicate, same explicitly known scope and same valid interval, with separate exact source evidence. The merge operation retains both source claim IDs and episodes, chooses/retains a stable canonical claim ID, attaches both evidence sources to the canonical version through auditable links, and marks the duplicate identity as merged in a new system-time version. A query before the merge sees two independent assertions; after merge it sees one canonical proposition with both sources.

### Scenario F: Similar language, different claim

“The server runs Python 3.12” and “The server will run Python 3.12 next quarter” may have similar words but different valid time/meaning. They are not merge candidates until structured value, scope, and interval rules agree. Ambiguous temporal extraction remains separate/pending.

### Scenario G: Retracted side of a conflict

Claims A and B conflict. A source owner retracts A due to a transcription error. A gets a retracted version and audit event; its source episode/evidence remains. The conflict case remains unresolved until an explicit review action. B is not promoted merely because A was retracted. The revision cursor before retraction shows A and B as then-recorded; the cursor after it shows the retraction while preserving case history.

### Scenario H: Late-arriving correction

At tenant revision R1 the system records “A held the role from Jan through Dec.” At later revision R2, new evidence establishes a change in June. The current valid-time history can become Jan–June and June–Dec, but `known_as_of_revision=R1` still shows the original full-year interval. R2 audit/version data explains why the current timeline changed. The associated timestamps are logical assignment times, not asserted commit times.

### Scenario I: Reviewer changes a decision

At revision R1 a reviewer accepts claim A in a conflict. At later revision R2, a new source reopens/revises the case and the decision is superseded by a new decision. `known_as_of_revision=R1` shows A selected; `known_as_of_revision=R2` shows the later decision and its supporting evidence. Neither status is silently rewritten. Timestamp queries are convenient filters, while the revision cursor is used for exact replay.

## 12. Test and verification plan

Use PostgreSQL integration tests for constraints, transactions, locks, tenant isolation, and as-of queries; use pure unit tests for normalization/comparability and deterministic policies; use API tests with configured tenant dependencies and fake extractors. Do not call live Gemini in automated tests.

### Scope

- Normalization: Unicode NFKC, case, whitespace, key collision, type preservation, invalid size/depth.
- Known global `{}` vs unknown NULL remain distinct through extraction, persistence, serialization, and retrieval.
- Same exact scope comparison; shared contradictory dimensions classify as disjoint; strict subset/superset and disjoint dimension sets with no contradictory shared key remain potentially overlapping and unresolved; unknown scope overlaps ambiguously; explicit global overlaps every known scope.
- Global-vs-scoped same value remains separate/non-duplicate; global-vs-scoped differing values enter review, never automatic supersession.
- Query with explicit scope returns matching explicit and global claims, excludes claims proven disjoint by contradictory shared dimensions, and flags unknown/potential overlap; unscoped query never presents one scoped value as universal.
- Cross-tenant scope lookups and association attempts fail.
- Unit/property tests cover symmetry and determinism of every pairwise scope relation, including empty object and key-disjoint maps.
- Exact scope cases: equal maps compare normally; `environment=production` vs `environment=staging` emits `coexist` with no case; `{environment: production}` vs `{project: billing}` emits `scope_ambiguous` and a `scope_ambiguity` case only when values differ; subset/superset and NULL-scope comparisons are review cases, not confirmed conflicts; same-valued ambiguous-scope pairs do not create a case.
- Explicit global `{}` vs a scoped claim with incompatible values and known overlapping validity emits confirmed `conflict`; with unknown validity it emits `unresolved/insufficient_temporal_evidence`; neither is mislabeled `scope_ambiguous`.
- Confirmed conflicts alone transition eligible claims to disputed. Scope-ambiguity and temporal-review cases preserve prior claim statuses.

### Duplicate merge

- Exact eligible duplicates select stable canonical identity and preserve each episode/evidence/source claim.
- Similar text with different typed value, scope, or validity does not merge.
- Unknown scope, interval mismatch, ambiguous entity, or competing canonical roots produce a review result.
- Retry with same key/payload is idempotent; same key/different payload is rejected.
- Concurrent two-session merge serializes; exactly one operation/canonical root and no duplicate links.
- PostgreSQL concurrency test starts with no merge-key row and proves concurrent upsert-then-lock creates one row and serializes attempts without sleeps.
- Concurrent attempts with overlapping candidate sets lock merge-key hashes lexicographically and claim/root IDs in stable order; verify no deadlock and one canonical root.
- Canonical-root tests reject self-link, pre-existing cycle, proposed cycle, and multiple canonical roots; same idempotency payload replays, different payload conflicts.
- Inject failure after key creation/version closure/link insertion and prove transaction rollback leaves no partial merge; retry succeeds.
- Tenant mismatch in source claim/evidence/canonical IDs fails.
- Reversal/split preserves old merge history and reconstructs before/after views.

### Retraction

- Reason and actor/source are required; operation time is server generated; tenant is server resolved.
- Idempotent repeated retraction; stale expected version returns conflict; failed transaction remains retryable.
- Source evidence/episodes remain unchanged.
- Current retrieval excludes retracted claims as affirmative facts but returns history and relevant conflicts.
- `known_as_of` immediately before, exactly at, and after retraction boundary follows `[from,to)` semantics.
- Retraction does not resolve a conflict or accept an alternative.
- Cross-tenant claim/evidence references are rejected.
- API tests reject missing reason, actor and authorization, caller-supplied tenant, invalid evidence references, and stale expected versions; matching idempotency retry returns the original retraction.
- API tests prove legal deletion/privacy erasure/retention expiry/offboarding are not ordinary retraction reason codes or endpoints.
- Documentation/API tests make no promise that ordinary retraction deletes content.

### Bitemporal history

- Version business state is immutable; each committed transaction that changes an aggregate closes at most one open version and creates at most one final next version for that aggregate/revision.
- Per-claim version numbers increase exactly by one under concurrent writes; tenant revisions increase in serialized commit order and each atomic operation shares one revision across affected records.
- Within one transaction, mutate one claim, conflict case, and decision multiple times. Verify one final version per aggregate/revision, ordered internal audit events, no zero-length versions, and no API-visible transient snapshots.
- PostgreSQL tests force equal `clock_timestamp()` precision and backwards clock readings. Verify effective logical timestamps never decrease, tenant revisions preserve exact order, tied timestamp lookup returns the highest visible revision, and revision cursors distinguish every committed snapshot.
- Use synchronization barriers to hold a writer after its logical timestamp/revision is allocated but before commit. Verify uncommitted state is invisible, then commit and show that `known_as_of` may resolve to it later (documented non-commit-time semantics); verify the earlier response's revision cursor still replays the exact earlier visible snapshot.
- `known_as_of` tests immediately before and exactly at logical timestamp boundaries; verify at the boundary the highest visible matching revision is included, and verify inconsistent timestamp/revision pairs are rejected.
- One-current-version and no-overlap checks use the full timestamp/revision pair; no empty/reversed system interval or out-of-order revision.
- Valid-time known start includes its instant, known end excludes it; unknown start/end do not behave as unbounded; explicitly unbounded endpoints do; equal known boundaries reject.
- Legacy migration test maps every NULL endpoint to unknown, preserves known timestamps, maps legacy scope to unknown, and creates only a cutover snapshot.
- Query matrix covers current system/current valid, historical system/current valid, current system/historical valid, and historical system/historical valid.
- Late-arriving evidence changes current valid timeline without changing earlier system-time result.
- Status, scope, value, merge, retraction, conflict and decision transitions are all visible at the correct timestamp/revision.
- Historical conflict consistency integration tests run claim changes, case transitions and reviewer decisions at multiple revisions; assert claims, case status, selected claim, reviewer identity, rationale and supporting evidence all come from one identical revision. Remove/version one linked history component and verify retrieval returns incomplete/integrity error rather than a mixed snapshot.
- One repeatable-read end-to-end retrieval test races a writer and proves response rows all reflect the selected revision.
- Baseline legacy versions have cutover system time and unknown scope; tests assert no invented older history.
- All version/evidence/lineage/conflict/decision joins remain tenant-scoped under adversarial IDs.

### End-to-end and reliability

- HTTP structured/natural ingestion → evidence → claim version → reconciliation → optional merge/conflict → retrieval with both time axes.
- Transaction rollback during any step leaves no partial version/evidence/audit/decision.
- Concurrent extraction, reconciliation, merge, retraction, and review operations do not create duplicate transitions or violate tenant boundaries.
- Retrieval limits/truncation are explicit; no dropped records are presented as complete.
- Migration upgrade from the current head and empty database; write-freeze/drain; legacy-role revocation; backfill manifest/checksums; deferred version guards; versioned-role dual-write; application rollback; and retry are exercised in PostgreSQL CI.
- Attempted writes from a legacy writer during backfill fail at the database boundary. Verify pre-fence committed writes appear in the baseline and no concurrent writes can be omitted.
- Inject backfill failure between batches; assert gate remains closed, old DML remains revoked, progress/checksum permits exact retry, and historical reads are unavailable until all manifest rows complete.
- After unfreeze, attempt a projection write without a same-revision version and verify the deferred guard rejects the entire transaction. Verify a valid dual-write transaction succeeds atomically.
- If post-backfill integrity checks find an unexpected row/hash mismatch, verify migration halts without guessing or repairing; recovery uses idempotent source replay or an audited correction.
- API round trips preserve each validity endpoint state, scope state, known-as-of timestamp/revision, truncation/integrity status, and tenant-derived identity.

## 13. Migration ordering and implementation dependency order

1. Obtain approval for the supported scope dimensions/ontology and actor authorization policy; the global, partial-overlap, endpoint-state, duplicate identity, lock, and timestamp/revision semantics in this document are the concrete proposed defaults.
2. Approve additive schema and baseline backfill/cutover semantics; inspect production-scale row counts and tenant-clock write contention.
3. Expand schema while legacy writes operate: add tenant clock/history-event and baseline-control tables first, then version/lifecycle tables and inactive enforcement triggers.
4. Enter the write maintenance window: stop replicas/jobs, drain transactions, revoke legacy DML credentials for all application write tables, install/activate deferred version-enforcement guards, and close the DB write fence.
5. Backfill from a stable manifest under the fence, using one per-tenant baseline revision, idempotent bounded batches, and checkpoints; do not enable reads or writes before complete validation.
6. Deploy the new dual-write application and isolated writer role while the fence remains closed; validate triggers/rollback. Then grant the new role and open the guard in one cutover action. Keep old writers fenced permanently.
7. Dual-write all state with one tenant revision and at most one final version per aggregate/revision; add scope normalization/comparison and separate `conflict`, `scope_ambiguous`, `coexist`, and temporal `unresolved` outcomes.
8. Add canonical merge preview and reviewed commit using merge-key rows; idempotency and lineage before enabling exact duplicate merge.
9. Add retraction API/service and its separate interaction with open conflicts.
10. Add consistent `known_as_of` logical timestamp plus exact revision retrieval and answer-policy semantics; enforce response completeness and historical snapshot integrity.
11. Add API/auth/RBAC, UI visibility, migration and deployment verification; benchmark tenant-clock contention, indexes, and backfill performance.

Do not enable automatic merges until version history, canonical links, evidence attribution, concurrency tests, and reversal procedures are all deployed. Do not expose retraction or review to untrusted clients before authentication and authorization exist.

## 14. Requirements-spec comparison

| Specification reference | Requirement | Design coverage | Current gap |
|---|---|---|---|
| §0.1, §0.2 | Preserve evidence/history; merge duplicates; coexist across scope; surface ambiguity; transactional, tenant-isolated changes | Immutable source records, versioned state, explicit scope, merge lineage, conservative unresolved cases, composite tenant FKs and atomic operations | Current claim scope and full version history are absent; duplicate outcome is not canonical merge. |
| §1.1 B | Normalize entities/claims and represent scope/context | Defined normalized scope; equal maps, contradictory shared dimensions, compatible unequal maps, unknown and explicit global have deterministic behavior | Scope is not persisted; no scope extraction or query contract. First-class vocabulary still needs product approval. |
| §1.1 C, §4.3–4.4 | Duplicate MERGE, different scope COEXIST, explicit correction/retraction, conflicts require review | Canonical lifecycle, evidence links, retraction, and distinct confirmed-conflict vs scope-ambiguity outcomes | Existing duplicate detection does not merge; no retraction; scope absent. |
| §1.1 D, §5.2 | Valid-time plus transaction-time; late-arriving correction; historical knowledge query | Endpoint state distinguishes known/unknown/unbounded; logical transaction timestamps plus tenant revision define order; exact commit-visible history is not claimed | Current nullable fields cannot distinguish unknown from unbounded; `recorded_at` is not transaction-time history; old states cannot be reconstructed. |
| §5.1 | Scope, claim evidence relationships, transaction end, supersession/provenance | Additive version, lineage, evidence links, retraction, conflict/decision snapshots, tenant revision clock and merge-key rows | Current schema lacks those version/relationship fields. |
| §7 | Tenant-first retrieval, apply entity/scope/time, expand provenance/conflicts, conservative response | One resolved tenant revision is applied to claims, evidence attribution, cases, decisions, and audit; timestamp lookup is explicitly logical and not exact commit history | Retrieval is service-level only; no scope or `known_as_of`; memory-query HTTP route missing. |
| §8.3–8.5 | Memory list/detail/query/search/retract, conflict, entity, audit routes | Describes route contract additions including `known_as_of` and retraction | Many memory/entity/audit endpoints remain missing per implementation audit. |
| §9, §10 | Authorization, auditability and reliability | Actor attribution, atomic operations, idempotency, replay-safe migration | Current demo tenant/reviewer is not auth/RBAC; background worker/outbox processing remains a separate missing phase. |
| §13, §18 | Tests for scope, duplicate detection, conflicts, temporal boundaries and release behavior | Concrete PostgreSQL, unit, concurrency and HTTP scenarios | Existing tests cover current behavior only; no tests can establish the newly designed capabilities. |

This design does not add embeddings, vector search, Redis, Neo4j, a worker, or another service. It does not claim semantic entailment, calibrated truth, full authentication, or production readiness.

## 15. Risks and unresolved design decisions

1. **Scope ontology approval:** The deterministic fallback is settled: equal maps are same scope; any contradictory shared dimension is disjoint; global `{}` overlaps everything; compatible unequal maps and unknown scope remain potentially overlapping/unresolved when values differ. A product owner still needs to approve the first-class dimension vocabulary, whether the `custom` namespace is enabled, and whether any future parent/child dimension semantics may refine this rule.
2. **Global-scope product confirmation:** This design recommends explicit `{}` as universal scope, while omitted extraction scope stays unknown. Confirm that this matches domain expectations before exposing structured ingestion. If the owner rejects global assertions, remove `{}` as an accepted meaning; do not repurpose NULL.
3. **Tenant clock throughput and physical commit-time requirement:** A per-tenant row lock gives commit-ordered revisions and consistent snapshots, but serializes writes within a busy tenant. The proposed `known_as_of` timestamp is a monotonic logical transaction timestamp allocated before commit, not exact external visibility time. Benchmark contention. If product requirements demand exact wall-clock commit visibility, select and validate a commit-timestamp mechanism (including PostgreSQL configuration, retention, queryability, and recovery) before claiming that capability; a normal in-transaction timestamp is insufficient.
4. **Authentication and authorization:** Existing server-configured demo tenant and fixed unauthenticated demo reviewer are not suitable actor identities. Choose the auth/RBAC mechanism and permitted actors before exposing merge/retraction/review operations.
5. **Retention and erasure policy:** Define legal basis, retention durations, backup/export handling, tenant offboarding, and the minimal permitted deletion receipt with privacy/legal owners. These are separate workflows, not ordinary retraction, and must be resolved before data erasure is implemented.
6. **Operational cutover details:** The safe strategy is a maintenance write fence, drained transactions, revoked legacy runtime DML, deferred database guards, per-tenant manifest/checkpoint backfill, then versioned-role unfreeze. Choose the downtime window and batch sizing from production row counts; do not substitute online writes plus a parity check. Prevent old binaries from writing claims without versions after cutover.
7. **Source correctness:** Exact quote validation proves source presence, not semantic entailment or truth. Decide how source reliability is captured and presented, without treating extraction confidence or reviewer identity as calibrated truth.

## 16. Definition of done

### Scope-aware memory

- Scope normalization is documented/versioned and applied consistently at ingestion, reconciliation, retrieval, and API serialization.
- Unknown/global/explicit scopes remain distinguishable in storage and responses.
- Same-scope contradictions conflict; only scopes proven disjoint by contradictory shared dimensions coexist automatically; compatible unequal scopes and unknown scope are surfaced as unresolved.
- No implicit scope inheritance or legacy inference occurs; tenant isolation and PostgreSQL tests pass.
- Pairwise comparison is deterministic for equal scopes, contradictory shared dimensions, subset/superset, disjoint dimension sets, NULL scope, and explicit global `{}`; compatible unequal maps remain unresolved pending ontology rules.
- Confirmed value conflict, `scope_ambiguous`, `coexist`, and temporal `unresolved` have distinct audit outcomes and ConflictCase types; only a confirmed conflict marks claims disputed.

### Duplicate lifecycle

- Exact duplicate criteria are deterministic and type/scope/time aware.
- Canonical claim choice is stable; ambiguous candidates remain separate.
- Source claim, episodes, evidence, and merge provenance survive merge and reversal.
- Merge is transactional, tenant-safe, concurrency-safe, idempotent, auditable, and reversible by a new operation.
- Merge-key row is created safely through unique upsert before `FOR UPDATE`; sorted lock order prevents absent-row races/deadlock; cycles and competing roots are rejected; failed transactions leave no partial merge.

### Retraction

- Authorized API/service requires reason, actor/source, expected version or concurrency control, and idempotency key.
- Retraction adds a version/event and preserves prior history/evidence.
- Current retrieval does not present retracted claims as current facts; historical `known_as_of` and conflicts remain accurate.
- Retraction never chooses an alternative or closes a conflict without a distinct explicit decision.
- Legal deletion, privacy erasure, retention expiry and tenant offboarding have separate approved workflows and are not represented as retraction.

### Bitemporal history

- Every answer-relevant claim and conflict/decision state transition is immutable and queryable at system time.
- Valid and system intervals are half-open, timezone-aware, non-empty, non-overlapping per version stream, and independently queryable.
- `known_as_of` is documented as a logical transaction-time cutoff assigned before commit, not exact externally visible commit-time knowledge; backwards wall-clock movement is clamped and exact order uses tenant revision cursors.
- Valid endpoints encode known/unknown/unbounded independently; API null/omitted input cannot silently turn unknown into unbounded.
- Per-claim version numbers are monotonic; database UTC timestamp plus tenant revision defines system ordering; timestamp-only queries document tie resolution and revision cursors can distinguish tied operations.
- Each claim, conflict case, and decision has at most one final version per tenant revision; multiple internal operations are coalesced and cannot create zero-length or unaddressable snapshots.
- Late-arriving corrections alter current valid-time view without rewriting older system-time snapshots.
- One effective timestamp/revision and one consistent database snapshot govern every claim, conflict, decision, selected-claim, reviewer, rationale and evidence-attribution row in a historical response.
- Historical reads return the highest visible revision for timestamp cutoffs, disclose the resolved cursor, and never combine conflict/decision state from a different revision.
- Backfilled legacy rows represent only a cutover snapshot with unknown scope; documentation and API never overstate reconstructable history.
- Backfill uses a database-enforced write freeze and drained writers, legacy credential revocation, deferred version guards, manifest/checksum checkpoints, and versioned-writer-only unfreeze; missed writes and failures are detected and safely retried.
- Query, migration, concurrency, tenant-isolation, rollback, and end-to-end tests pass on PostgreSQL.

**No implementation is complete by this document.** A design review must resolve the open decisions above before migrations or application changes begin.
