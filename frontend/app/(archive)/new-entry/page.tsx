"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch } from "@/lib/api/client";
import { isIngestionResponse } from "@/lib/api/guards";
import type { ExtractionResponse, IngestionDetail, IngestionResponse } from "@/lib/api/types";
import { ErrorNotice, Eyebrow, LoadingLine, SectionHeading, StatusMark } from "@/components/ArchiveUI";
import { ingestionStatusLabel } from "@/lib/display.mjs";
import { mergePolledIngestionStatus } from "@/lib/ingestion-status.mjs";

function submissionHeading(status: string) {
  return ({
    received: "Your memory is safely received",
    queued: "Your memory is in the processing queue",
    processing: "Claims are being extracted",
    completed: "Claims have been extracted",
    failed: "Extraction needs attention",
  })[status] ?? "Memory status updated";
}

function submissionMessage(status: string) {
  return ({
    received: "The original entry is stored. Processing has not started yet.",
    queued: "The original entry is stored and waiting for a worker.",
    processing: "The original entry is stored. The archive is identifying claims and their source passages.",
    completed: "The backend confirmed that claim extraction finished for this entry.",
    failed: "The original entry remains stored, but claim extraction did not finish.",
  })[status] ?? "The backend returned an updated processing status.";
}

export default function NewEntryPage() {
  const [content, setContent] = useState("");
  const [sourceType, setSourceType] = useState("user_statement");
  const [sourceRef, setSourceRef] = useState("");
  const [occurredAt, setOccurredAt] = useState("");
  const [result, setResult] = useState<IngestionResponse | IngestionDetail | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [retrySummary, setRetrySummary] = useState("");
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => { if (pollTimer.current) clearTimeout(pollTimer.current); }, []);

  const monitor = useCallback(async function pollStatus(id: string, created: boolean, attemptsLeft: number) {
    try {
      const status = await apiFetch<IngestionDetail>(`/api/v1/ingestions/${id}`);
      setResult(mergePolledIngestionStatus(status, created));
      if ((status.status === "queued" || status.status === "processing" || status.status === "received") && attemptsLeft > 0) {
        pollTimer.current = setTimeout(() => void pollStatus(id, created, attemptsLeft - 1), 2000);
      } else { setWaiting(false); }
    } catch (cause) {
      setWaiting(false);
      setError(cause instanceof ApiError ? cause.detail : "The processing status could not be checked.");
    }
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError(""); setResult(null); setWaiting(false); setRetrySummary("");
    try {
      const response = await apiFetch<IngestionResponse>("/api/v1/ingestions", {
        method: "POST",
        body: JSON.stringify({
          content,
          source_type: sourceType,
          ...(sourceRef.trim() ? { source_ref: sourceRef.trim() } : {}),
          ...(occurredAt ? { occurred_at: new Date(occurredAt).toISOString() } : {}),
          idempotency_key: crypto.randomUUID(),
        }),
      }, { validate: isIngestionResponse });
      setResult(response);
      if (response.status === "queued" || response.status === "processing" || response.status === "received") {
        setWaiting(true);
        pollTimer.current = setTimeout(() => void monitor(response.ingestion_id, response.created, 29), 1500);
      }
      setContent("");
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : "The entry could not be accepted.");
    } finally { setBusy(false); }
  }

  async function retryExtraction() {
    if (!result) return;
    setBusy(true); setError(""); setRetrySummary("");
    try {
      const extraction = await apiFetch<ExtractionResponse>(`/api/v1/ingestions/${result.episode_id}/extract`, { method: "POST" });
      setResult((current) => current ? { ...current, status: extraction.status === "already_completed" ? "completed" : extraction.status } : current);
      setRetrySummary(`${extraction.claim_count} claims are persisted for this episode.`);
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : "Extraction could not be retried.");
    } finally { setBusy(false); }
  }

  return (
    <div className="page-content">
      <header className="page-intro"><Eyebrow>02 · Add a memory</Eyebrow><h1>Put it<br /><em>on record.</em></h1><p>Write a note, decision or detail in your own words. The original stays intact while the archive works to identify claims and their supporting passages.</p></header>
      <div className="page-grid page-grid-equal">
        <form onSubmit={submit}>
          <SectionHeading number="01" title="A new memory" note="Your original words are preserved" />
          <label className="field-label" htmlFor="entry-content">What should the archive remember?</label>
          <textarea id="entry-content" className="field-textarea" maxLength={100000} minLength={1} required value={content} onChange={(event) => setContent(event.target.value)} placeholder="On Tuesday, we agreed to…" />
          <p className="form-note">Include enough context to make this useful later. The source text is kept exactly as submitted.</p>
          <div className="field-row">
            <div><label className="field-label" htmlFor="source-type">Where is this from?</label><select id="source-type" className="field-select" value={sourceType} onChange={(event) => setSourceType(event.target.value)}><option value="user_statement">Your statement</option><option value="meeting_note">Meeting note</option><option value="document">Document</option><option value="email">Email</option><option value="other">Another source</option></select></div>
            <div><label className="field-label" htmlFor="source-ref">Source title or reference <span className="optional-label">Optional</span></label><input id="source-ref" className="field-input" maxLength={255} value={sourceRef} onChange={(event) => setSourceRef(event.target.value)} placeholder="A title or reference" /></div>
          </div>
          <label className="field-label" htmlFor="occurred-at">When did this happen? <span className="optional-label">Optional · your local time</span></label>
          <input id="occurred-at" className="field-input" type="datetime-local" value={occurredAt} onChange={(event) => setOccurredAt(event.target.value)} />
          {error && <ErrorNotice message={error} />}
          <div className="form-actions"><button className="button button-dark" type="submit" disabled={busy || !content.trim()}>{busy ? "Saving your memory…" : "Save this memory"}<span aria-hidden="true">↗</span></button></div>
        </form>
        <aside className="entry-aside"><SectionHeading number="02" title="What happens next" note="A short explanation" /><ol className="process-list"><li><span>01</span><div><strong>Received</strong><p>Your original entry is stored.</p></div></li><li><span>02</span><div><strong>Queued</strong><p>A worker picks it up for processing.</p></div></li><li><span>03</span><div><strong>Claims extracted</strong><p>Claims and source passages become available when processing completes.</p></div></li></ol><p className="scope-note">A received or queued entry is not yet an extracted memory. We show the backend’s current status below.</p></aside>
      </div>

      {busy && <LoadingLine text="Submitting your original entry…" />}
      {result && <section className={`status-panel status-panel-${result.status}`} aria-live="polite"><span className="status-panel-icon">{result.status === "completed" ? "✓" : result.status === "failed" ? "!" : "↻"}</span><div><h3>{submissionHeading(result.status)}</h3><p>{submissionMessage(result.status)}</p><div className="status-panel-meta"><StatusMark value={result.status} label={ingestionStatusLabel(result.status)} />{result.created === false && <span>This matched an earlier request.</span>}</div><details className="record-reference"><summary>Technical reference</summary><span>Ingestion ID · {result.ingestion_id}</span><span>Episode ID · {result.episode_id}</span></details>{result.status === "failed" && <><p>The original entry remains in the archive. You can retry extraction now.</p><button className="button button-outline button-small" type="button" onClick={() => void retryExtraction()} disabled={busy}>{busy ? "Retrying extraction…" : "Retry extraction"} ↗</button></>}{retrySummary && <p>{retrySummary}</p>}</div></section>}
      {waiting && <LoadingLine text="Checking processing status…" />}
      {result && result.status !== "failed" && result.status !== "completed" && !waiting && <p className="form-note">Processing is still underway. You can leave this page and return later; the original entry is safely stored.</p>}
    </div>
  );
}
