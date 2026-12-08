import assert from "node:assert/strict";
import test from "node:test";
import { answerLabel, confidenceLabel, displayDate, displayValue, formatClaimText, formatPredicate, humanizeIdentifier, ingestionStatusLabel, isOpenConflict, scopeLabel, validityLabel } from "../lib/display.mjs";
import { apiPath } from "../lib/api/path.mjs";

test("displayValue preserves false, zero, strings, and missing values", () => {
  assert.equal(displayValue(false), "No");
  assert.equal(displayValue(0), "0");
  assert.equal(displayValue(" Acme "), " Acme ");
  assert.equal(displayValue(null), "Not recorded");
});

test("displayDate uses UTC and handles malformed values", () => {
  assert.equal(displayDate("2025-01-01T23:00:00-05:00"), "02 Jan 2025");
  assert.equal(displayDate("not-a-date"), "Date unavailable");
  assert.equal(displayDate(null), "Not recorded");
});

test("validityLabel exposes unknown boundaries instead of implying a range", () => {
  assert.equal(validityLabel(null, null), "Dates not established");
  assert.equal(validityLabel("2024-01-01T00:00:00Z", null), "01 Jan 2024 — End date not established");
});

test("claim formatter turns known snake_case predicates into readable sentences", () => {
  assert.equal(formatClaimText({ subject: "Riley", predicate: "works_at_cedar_labs_as_a", object: "data engineer" }), "Riley works at Cedar Labs as a data engineer.");
  assert.equal(formatClaimText({ subject: "Jordan", predicate: "lives_in", object: "Hyderabad" }), "Jordan lives in Hyderabad.");
  assert.equal(formatClaimText({ subject: "Jordan", predicate: "prefers", object: "Python" }), "Jordan prefers Python.");
});

test("claim formatter reads the API object without mutating it", () => {
  const claim = Object.freeze({
    subject_entity_name: "Jordan",
    predicate: "lives_in",
    object_value: "Hyderabad",
  });
  const before = { ...claim };
  assert.equal(formatClaimText({ subject: claim.subject_entity_name, predicate: claim.predicate, object: claim.object_value }), "Jordan lives in Hyderabad.");
  assert.deepEqual(claim, before);
});

test("claim formatter preserves acronym case and meaningful fallback predicate words", () => {
  assert.equal(formatPredicate("uses_API_v2"), "uses API v2");
  assert.equal(formatClaimText({ subject: "Riley", predicate: "works_with_API_v2", object: "SDK" }), "Riley works with API v2 SDK.");
});

test("claim formatter avoids duplicated subject or object text and handles missing fields", () => {
  assert.equal(formatClaimText({ subject: "Riley", predicate: "Riley_works_at", object: "Cedar Labs" }), "Riley works at Cedar Labs.");
  assert.equal(formatClaimText({ subject: "Jordan", predicate: "prefers_python", object: "Python" }), "Jordan prefers Python.");
  assert.equal(formatClaimText({ subject: "Jordan", predicate: "lives_in", object: null }), "Jordan — lives in (value not recorded).");
  assert.equal(formatClaimText({ subject: "Jordan", object: "Hyderabad" }), "Jordan: Hyderabad.");
  assert.equal(formatClaimText({}), "Claim details are incomplete.");
});

test("presentation labels distinguish workflow status from review status", () => {
  assert.equal(humanizeIdentifier("pending"), "Pending review");
  assert.equal(ingestionStatusLabel("queued"), "Queued for processing");
  assert.equal(ingestionStatusLabel("completed"), "Claims extracted");
  assert.equal(scopeLabel("unknown"), "Scope not specified");
  assert.equal(confidenceLabel(null), "Confidence not recorded");
  assert.equal(confidenceLabel(0.8), "80% confidence");
});

test("answer status wording reflects backend policy and conflict openness", () => {
  assert.equal(answerLabel("QUALIFIED_ANSWER"), "A qualified answer");
  assert.equal(isOpenConflict("dismissed"), false);
  assert.equal(isOpenConflict("under_review"), true);
});

test("API paths stay same-origin behind the Next server proxy", () => {
  assert.equal(apiPath("/api/v1/memories"), "/backend-api/api/v1/memories");
  assert.equal(apiPath("api/v1/auth/me"), "/backend-api/api/v1/auth/me");
});
