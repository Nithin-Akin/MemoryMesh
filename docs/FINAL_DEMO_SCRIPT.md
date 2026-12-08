# MemoryMesh live demo script

**Verified:** December 8, 2026. This runbook uses the existing development
Compose stack and the isolated `MemoryMesh Submission` tenant. It does not use
the separate presentation Compose stack.

## 1. Start and sign in

The existing stack uses API `http://127.0.0.1:8001`, frontend
`http://127.0.0.1:3001`, and its PostgreSQL service on host port `5433`.
The database volume is `memorymesh_memorymesh_postgres`. Do not connect to host
port 5432 or reset any volume.

Check the already-running services:

```sh
cd /Users/marcus/Desktop/MemoryMesh
docker compose -p memorymesh -f compose.yaml ps
curl -fsS http://127.0.0.1:8001/ready
```

Open `http://127.0.0.1:3001/login`. Enter:

- **Archive slug:** `memorymesh-submission-c7688ea6f7cf`
- **Email and password:** the existing owner account credentials

Choose **Enter the archive**. This tenant was created through the authenticated
owner API. It has one active owner membership and an active history cutover
gate. Its initial state was verified empty. The tenant now contains the demo
records listed below.

## 2. Show a genuine overlapping conflict

Open **Ask**. Add exact filters and ask:

- **Question:** Where did Avery Quinn work in October 2024?
- **Entity:** Avery Quinn
- **Predicate:** worked for
- **True at this moment:** `2024-10-01 00:00` UTC

Expected: `QUALIFIED_ANSWER`. The two stored records are Northstar Freight and
Harborline Systems. Both claims are disputed, both validity intervals include
the requested date, and each has its own exact source quote. The response says
neither value is established as fact and selects no winner. The open conflict
and its audit outcome are shown with the evidence.

These two claims were submitted through the authenticated structured-memory
API, where the quote is checked against the exact source content. They were not
extracted by Gemini.

## 3. Show sequential employment history

Ask these separately with entity `Morgan Vale`, predicate `worked for`, and the
indicated valid-time date:

- “Where did Morgan Vale work in July 2022?” — `2022-07-01 00:00` UTC; the
  returned pending record is Redgate Studio.
- “Where did Morgan Vale work in July 2023?” — `2023-07-01 00:00` UTC; the
  returned pending record is Slate Harbor.

Both are `QUALIFIED_ANSWER` because the records remain pending review. The
intervals are adjacent half-open periods and the queries return no conflict
case.

## 4. Show compatible values and honest abstention

- Ask “What technologies does Orion Analytics use?” with entity `Orion
  Analytics` and predicate `uses`. The answer lists Python and PostgreSQL as
  compatible stored values. The response says they are pending, have unknown
  validity boundaries, and do not establish global scope. Both point to the
  same source sentence.
- Ask “What is Avery Quinn’s favorite color?” with entity `Avery Quinn` and
  predicate `favorite color`. Expected: `ABSTAIN`, with no matching claim or
  evidence.

## 5. Show the live Gemini extraction path

Open **New entry**. The closure check submitted a natural-language entry through
`POST /api/v1/ingestions`, then ran the normal worker processing function once
for only that submission tenant. The configured Gemini adapter extracted one
claim for Riley Chen working at Summit Works. The outbox event completed at
attempt 1; one claim, one evidence row, and one completion audit were verified.

Ask “Where did Riley Chen work?” with entity `Riley Chen`, predicate `worked
at`, and valid-time `2022-06-01 00:00` UTC. Expected: `QUALIFIED_ANSWER`; the
claim is pending and the exact original source quote is displayed. This is a
live provider and worker demonstration; the conflict scenarios above remain
structured-ingestion examples.

The continuous worker remains stopped. Do not start a continuous worker for
this read-only demonstration. The one-shot execution has already completed.

## 6. Historical retrieval

Historical queries can be sent to `POST /api/v1/memories/query` with both
`known_as_of_revision` and `as_of_valid_time`. The submission tenant sequence
was recorded at revisions 3 and 4; at revision 3 only the earlier employment
record was known, while revision 4 includes both records. `as_of_valid_time`
selects when a claim applies in the world; `known_as_of_revision` selects what
was present in the tenant history at that revision.

Historical answers remain qualified when records are pending. Legacy rows
without a versioned baseline are not reconstructed as complete history.

## 7. Stop

For a normal presentation, close the browser. Leave the shared development
Compose services and persistent volume running. If an operator intentionally
needs to stop the existing stack, use `docker compose -p memorymesh -f
compose.yaml stop api frontend db`; do not add `--volumes`, `-v`, or `down`.

## Limitations to state plainly

- Pending claims are stored assertions, not verified facts.
- Exact-quote validation establishes lexical grounding, not semantic entailment
  or factual truth.
- Conflict decisions record reviewer actions; they do not independently prove
  which value is true.
- Historical replay is limited to versioned history and does not establish
  exact external commit visibility.
- Automated tests use fake extractors or mocked HTTP. The real Gemini check is
  a separate live integration verification.
