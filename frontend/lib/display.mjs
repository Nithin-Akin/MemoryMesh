export function displayValue(value) {
  if (value === null || value === undefined || value === "") return "Not recorded";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

const predicatePhrases = new Map([
  ["works_at", "works at"],
  ["lives_in", "lives in"],
  ["located_in", "is located in"],
  ["based_in", "is based in"],
  ["reports_to", "reports to"],
  ["managed_by", "is managed by"],
  ["part_of", "is part of"],
  ["member_of", "is a member of"],
  ["founded", "founded"],
  ["prefers", "prefers"],
  ["uses", "uses"],
  ["knows", "knows"],
  ["owns", "owns"],
  ["works_on", "works on"],
  ["studies_at", "studies at"],
  ["studies", "studies"],
  ["born_in", "was born in"],
  ["has_role", "has the role of"],
  ["has_title", "has the title"],
  ["is", "is"],
  ["has", "has"],
]);

function titleCaseName(value) {
  return value.split(/([\s'-]+)/).map((part) => {
    if (!part || /^[\s'-]+$/.test(part) || /^[A-Z0-9]{2,}$/.test(part)) return part;
    if (/[A-Z]/.test(part.slice(1))) return part;
    return part.charAt(0).toUpperCase() + part.slice(1).toLowerCase();
  }).join("");
}

export function formatPredicate(predicate) {
  const raw = String(predicate ?? "").trim();
  if (!raw) return "";
  const normalized = raw.toLowerCase().replace(/[\s-]+/g, "_").replace(/_+/g, "_");
  const embeddedWork = raw.replace(/[\s-]+/g, "_").replace(/_+/g, "_").match(/^works_at_(.+)_as_(a|an)$/i);
  if (embeddedWork) {
    const organization = titleCaseName(embeddedWork[1].replaceAll("_", " "));
    return `works at ${organization} as ${embeddedWork[2].toLowerCase()}`;
  }
  if (predicatePhrases.has(normalized)) return predicatePhrases.get(normalized);
  return raw.replace(/[\s-]+/g, "_").split("_").filter(Boolean).map((word) =>
    /^[A-Z0-9]{2,}$/.test(word) || /[A-Z]/.test(word.slice(1)) ? word : word.toLowerCase(),
  ).join(" ");
}

function sentenceCase(value) {
  const clean = value.trim();
  if (!clean) return "";
  const first = clean.search(/[\p{L}\p{N}]/u);
  return first < 0 ? clean : `${clean.slice(0, first)}${clean[first].toLocaleUpperCase()}${clean.slice(first + 1)}`;
}

export function formatClaimText({ subject, predicate, object }) {
  const rawSubject = String(subject ?? "").trim();
  const subjectText = rawSubject && rawSubject === rawSubject.toLowerCase() ? titleCaseName(rawSubject) : rawSubject;
  let predicateText = formatPredicate(predicate);
  const objectText = object === null || object === undefined || object === "" ? "" : displayValue(object).trim();
  if (subjectText && predicateText.toLocaleLowerCase().startsWith(`${subjectText.toLocaleLowerCase()} `)) {
    predicateText = predicateText.slice(subjectText.length).trimStart();
  }
  if (objectText && predicateText.toLocaleLowerCase().endsWith(objectText.toLocaleLowerCase())) {
    predicateText = `${predicateText.slice(0, -objectText.length)}${objectText}`;
  }
  if (!predicateText) {
    if (subjectText && objectText) return `${subjectText}: ${objectText.replace(/[.!?…]+$/, "")}.`;
    if (subjectText) return `${subjectText}: no further details were recorded.`;
    if (objectText) return `Recorded value: ${objectText.replace(/[.!?…]+$/, "")}.`;
    return "Claim details are incomplete.";
  }
  const parts = [subjectText, predicateText].filter(Boolean);
  if (objectText && !predicateText.toLocaleLowerCase().endsWith(objectText.toLocaleLowerCase())) parts.push(objectText);
  let sentence = sentenceCase(parts.join(objectText ? " " : " — "));
  if (!sentence) return "Claim details are incomplete.";
  if (!objectText) sentence += " (value not recorded)";
  if (!/[.!?…]$/.test(sentence)) sentence += ".";
  return sentence;
}

export function humanizeIdentifier(value) {
  const raw = String(value ?? "").trim();
  if (!raw) return "Not specified";
  const normalized = raw.toLowerCase().replace(/[_-]+/g, " ").replace(/\s+/g, " ");
  const labels = {
    pending: "Pending review",
    accepted: "Accepted by the archive",
    disputed: "In dispute",
    rejected: "Rejected",
    superseded: "Superseded",
    merged: "Merged",
    retracted: "Retracted",
    open: "Open for review",
    under_review: "Under review",
    resolved: "Resolved",
    dismissed: "Dismissed",
    accept: "Accept a claim",
    reject: "Reject a claim",
    supersede: "Supersede a claim",
    defer: "Defer for review",
    user_statement: "Your statement",
    meeting_note: "Meeting note",
    organization: "Organization",
    person: "Person",
    place: "Place",
    concept: "Concept",
    other: "Other",
  };
  return labels[raw.toLowerCase()] ?? normalized.replace(/\b\w/g, (letter) => letter.toUpperCase());
}

export function ingestionStatusLabel(status) {
  return ({
    received: "Memory received",
    queued: "Queued for processing",
    processing: "Extracting claims",
    completed: "Claims extracted",
    failed: "Extraction failed",
  })[status] ?? humanizeIdentifier(status);
}

export function scopeLabel(state) {
  return ({
    unknown: "Scope not specified",
    global: "Applies generally",
    scoped: "Applies in a specific context",
  })[state] ?? "Scope not specified";
}

export function confidenceLabel(confidence) {
  return confidence === null || confidence === undefined
    ? "Confidence not recorded"
    : `${Math.round(confidence * 100)}% confidence`;
}

export function displayDate(value) {
  if (!value) return "Not recorded";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Date unavailable";
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(date);
}

export function validityLabel(from, to) {
  if (!from && !to) return "Dates not established";
  return `${from ? displayDate(from) : "Start date not established"} — ${to ? displayDate(to) : "End date not established"}`;
}

export function statusLabel(value) {
  return humanizeIdentifier(value);
}

export function answerLabel(status) {
  return ({
    ANSWER: "Answer from your records",
    QUALIFIED_ANSWER: "A qualified answer",
    CLARIFY: "More detail needed",
    ABSTAIN: "No supported answer",
  })[status] ?? "Memory response";
}

export function isOpenConflict(status) {
  return status === "open" || status === "under_review";
}
