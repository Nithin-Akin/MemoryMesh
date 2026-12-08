import assert from "node:assert/strict";
import test from "node:test";
import { mergePolledIngestionStatus } from "../lib/ingestion-status.mjs";

const polledStatus = {
  ingestion_id: "ingestion-1",
  episode_id: "episode-1",
  status: "completed",
  created: false,
};

test("polling preserves that a newly submitted ingestion was created", () => {
  const result = mergePolledIngestionStatus(polledStatus, true);
  assert.equal(result.status, "completed");
  assert.equal(result.created, true);
});

test("genuine idempotency replay remains identified after polling", () => {
  const result = mergePolledIngestionStatus(polledStatus, false);
  assert.equal(result.created, false);
});

test("a GET response cannot overwrite the original POST creation metadata", () => {
  const result = mergePolledIngestionStatus({ ...polledStatus, created: true }, false);
  assert.equal(result.created, false);
  assert.equal(mergePolledIngestionStatus(polledStatus, true).created, true);
});
