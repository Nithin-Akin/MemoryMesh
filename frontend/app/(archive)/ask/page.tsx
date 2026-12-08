"use client";

import { FormEvent, useState } from "react";
import Link from "next/link";
import { ApiError, apiFetch } from "@/lib/api/client";
import { isMemoryQueryResponse } from "@/lib/api/guards";
import type { MemoryQueryResponse } from "@/lib/api/types";
import { ClaimLine, EvidenceList, ErrorNotice, Eyebrow, LoadingLine, SectionHeading, StatusMark } from "@/components/ArchiveUI";
import { answerLabel, humanizeIdentifier } from "@/lib/display.mjs";

const examples = ["Where does Alex work?", "What changed about the launch date?", "Which tools has the team decided to use?"];
const truncationLabels: Record<string, string> = {
  candidates_truncated: "More candidate memories may exist.",
  conflict_expansion_truncated: "Not every claim in a conflict could be included.",
  audit_pair_expansion_truncated: "A reconciliation pair may be incomplete.",
  evidence_truncated: "Some evidence was omitted by the response bound.",
  conflicts_truncated: "Some conflict cases were omitted by the response bound.",
  reconciliation_outcomes_truncated: "Some reconciliation outcomes were omitted.",
  historical_coverage_incomplete: "The historical record has a coverage gap.",
  integrity_errors_detected: "The backend detected a history integrity issue.",
};

export default function AskPage() {
  const [query, setQuery] = useState("");
  const [entityName, setEntityName] = useState("");
  const [predicate, setPredicate] = useState("");
  const [validDate, setValidDate] = useState("");
  const [advanced, setAdvanced] = useState(false);
  const [result, setResult] = useState<MemoryQueryResponse | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (!query.trim()) return;
    setBusy(true); setError(""); setResult(null);
    try {
      setResult(await apiFetch<MemoryQueryResponse>("/api/v1/memories/query", {
        method: "POST",
        body: JSON.stringify({
          query: query.trim(), limit: 10,
          ...(entityName.trim() ? { entity_name: entityName.trim() } : {}),
          ...(predicate.trim() ? { predicate: predicate.trim() } : {}),
          ...(validDate ? { as_of_valid_time: new Date(validDate).toISOString() } : {}),
        }),
      }, { validate: isMemoryQueryResponse }));
    } catch (cause) { setError(cause instanceof ApiError ? cause.detail : "The archive could not be queried."); }
    finally { setBusy(false); }
  }

  const incomplete = result ? Object.entries(result.retrieval_completeness).filter(([key, value]) => value && key in truncationLabels) : [];
  return (
    <div className="page-content">
      <header className="page-intro"><Eyebrow>03 · Ask your archive</Eyebrow><h1>Ask what<br /><em>stayed.</em></h1><p>Ask in your own words. MemoryMesh searches this archive and shows the records and source passages behind its response, including when memories disagree.</p></header>
      <form onSubmit={(event) => void submit(event)}>
        <SectionHeading number="01" title="What would you like to know?" note="Ask a question" />
        <div className="search-box"><textarea className="field-textarea" aria-label="Ask the archive a question" maxLength={2000} value={query} onChange={(event) => setQuery(event.target.value)} placeholder="What do I know about…" required /><button className="button button-dark" type="submit" disabled={busy || !query.trim()}>{busy ? "Searching…" : "Ask the archive"}<span aria-hidden="true">↗</span></button></div>
        <div className="example-queries" aria-label="Example questions">{examples.map((example) => <button key={example} type="button" className="query-chip" onClick={() => setQuery(example)}>{example}</button>)}</div>
        <p className="answer-reason">A month and year in your question are evaluated at noon UTC on the 15th of that month. Add an exact date filter to choose a different day.</p>
        <button type="button" className="text-button" aria-expanded={advanced} onClick={() => setAdvanced((value) => !value)}>{advanced ? "Hide filters −" : "Add exact filters +"}</button>
        {advanced && <div className="search-controls"><label><span className="field-label">Exact entity name</span><input className="text-input" value={entityName} onChange={(event) => setEntityName(event.target.value)} maxLength={255} /></label><label><span className="field-label">Predicate</span><input className="text-input" value={predicate} onChange={(event) => setPredicate(event.target.value)} maxLength={150} placeholder="e.g. works at" /></label><label><span className="field-label">True at this moment · your local time</span><input className="field-input" type="datetime-local" value={validDate} onChange={(event) => setValidDate(event.target.value)} /></label></div>}
      </form>
      {error && <ErrorNotice message={error} />}
      {busy && <LoadingLine text="Searching tenant-scoped memories…" />}

      {result && <div className="answer-block" aria-live="polite">
        <div className="answer-heading"><SectionHeading number="02" title={answerLabel(result.status)} note="From the records" /><span className={`answer-status answer-${result.status.toLowerCase()}`}>{answerLabel(result.status)}</span></div>
        {result.answer ? <p className="answer-copy">{result.answer}</p> : <p className="answer-copy answer-empty">No natural-language answer was returned.</p>}
        <p className="answer-reason">{result.reason}</p>
        {result.known_as_of_revision !== null && <details className="technical-note"><summary>About this historical snapshot</summary><p>Tenant revision {result.known_as_of_revision}{result.resolved_system_timestamp ? ` · logical system timestamp ${result.resolved_system_timestamp}` : ""}. The timestamp orders recorded versions; it does not guarantee the exact moment they became externally visible.</p></details>}
        {result.historical_coverage_complete === false && <div className="notice notice-error" role="status"><span className="notice-symbol">!</span><div><strong>Historical coverage is incomplete.</strong><p>Some older records do not have versioned history. This response cannot represent them as a complete historical account.</p></div></div>}
        {incomplete.length > 0 && <div className="notice notice-error" role="status"><span className="notice-symbol">!</span><div><strong>Retrieval is incomplete.</strong><p>This result may omit relevant records. The policy response is shown with that limitation.</p><ul>{incomplete.map(([key]) => <li key={key}>{truncationLabels[key]}</li>)}</ul></div></div>}
        {result.conflicts.map((conflict) => <div className="conflict-strip" key={conflict.conflict_id}><strong>{humanizeIdentifier(conflict.conflict_type)} · {humanizeIdentifier(conflict.status)}</strong><p>{conflict.description || "These claims remain associated with a case. The stored records are shown below."}</p></div>)}
        {result.reconciliation_outcomes.length > 0 && <section className="section-block"><SectionHeading number="03" title="How these records compare" note="Why records were grouped" /><div className="outcome-list">{result.reconciliation_outcomes.map((outcome) => <article className="outcome-item" key={outcome.audit_event_id}><div><StatusMark value={outcome.outcome} /><details className="reference-details"><summary>Audit reference</summary><span>Event ID · {outcome.audit_event_id}</span></details></div><strong>{humanizeIdentifier(outcome.outcome)}</strong><p>{outcome.reason || "No additional explanation was recorded."}</p>{outcome.claim_ids.length > 0 && <span className="outcome-meta">{outcome.claim_ids.length} related claims</span>}</article>)}</div></section>}

        {result.claims.length > 0 && <section className="section-block"><SectionHeading number="04" title="Records considered" note={`${result.claims.length} records`} /><div className="claim-list">{result.claims.map((claim) => <ClaimLine key={claim.claim_id} claim={claim} evidence={result.evidence.filter((item) => item.claim_id === claim.claim_id)} evidenceKnown detailHref={`/index?entity=${claim.subject_entity_id}`} />)}</div></section>}
        <section className="section-block"><SectionHeading number="05" title="Source passages" note={`${result.evidence.length} returned`} /><EvidenceList evidence={result.evidence} claims={result.claims} /></section>
        {result.entity_matches.length > 0 && <section className="section-block"><SectionHeading number="06" title="Names matched" note={`${result.entity_matches.length} found`} /><div className="entity-list">{result.entity_matches.map((entity) => <Link href={`/index?entity=${entity.entity_id}`} className="entity-row" key={entity.entity_id}><span className="entity-name">{entity.name}</span><span className="entity-type">{humanizeIdentifier(entity.entity_type)}</span><span className="entity-count">View record</span><span>↗</span></Link>)}</div></section>}
      </div>}
    </div>
  );
}
