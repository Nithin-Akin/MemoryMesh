"use client";

import { useState } from "react";
import Link from "next/link";
import { ApiError, apiFetch } from "@/lib/api/client";
import type { Claim, Evidence, IngestionDetail } from "@/lib/api/types";
import { confidenceLabel, displayDate, formatClaimText, humanizeIdentifier, ingestionStatusLabel, scopeLabel, statusLabel, validityLabel } from "@/lib/display.mjs";

export function Eyebrow({ children }: { children: React.ReactNode }) {
  return <span className="eyebrow">{children}</span>;
}

export function SectionHeading({ number, title, note }: { number: string; title: string; note?: string }) {
  return <div className="section-kicker"><span>{number} — {title}</span>{note && <span>{note}</span>}</div>;
}

export function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return <div className="notice notice-error" role="alert"><span className="notice-symbol">!</span><div><strong>That didn’t come through.</strong><p>{message}</p>{onRetry && <button className="text-button" onClick={onRetry}>Try again ↗</button>}</div></div>;
}

export function EmptyNotice({ title, children }: { title: string; children: React.ReactNode }) {
  return <div className="empty-notice"><span className="empty-symbol">∅</span><div><strong>{title}</strong><p>{children}</p></div></div>;
}

export function StatusMark({ value, label }: { value: string; label?: string }) {
  const title = value === "accepted" ? "Accepted is a workflow status and does not guarantee factual truth." : undefined;
  return <span className={`status-mark status-${value.toLowerCase()}`} title={title}>{label ?? statusLabel(value)}</span>;
}

export function ClaimLine({ claim, evidence, evidenceKnown = false, detailHref }: { claim: Claim; evidence?: Evidence[]; evidenceKnown?: boolean; detailHref?: string }) {
  const sourceEvidence = evidence ?? [];
  const title = formatClaimText({
    subject: claim.subject_entity_name,
    predicate: claim.predicate,
    object: claim.object_entity_name ?? claim.object_value ?? claim.object_data,
  });
  const supportingCount = sourceEvidence.filter((item) => item.evidence_type === "supporting").length;
  return (
    <article className="claim-line">
      <div className="claim-line-top"><span className="claim-kind">Memory</span><StatusMark value={claim.status} /></div>
      <h3>{detailHref ? <Link href={detailHref}>{title}</Link> : title}</h3>
      <div className="claim-meta">
        <span>{validityLabel(claim.valid_from, claim.valid_to)}</span>
        <span>{confidenceLabel(claim.confidence)}</span>
        <span>{scopeLabel(claim.scope_state)}</span>
        {sourceEvidence.length > 0 ? <><span>{sourceEvidence.length} {sourceEvidence.length === 1 ? "source passage" : "source passages"}</span>{supportingCount === 0 && <span>No supporting source passage</span>}</> : <span>{evidenceKnown ? "No supporting source passage attached" : detailHref ? "Open the related name to inspect sources" : "Source passages are not included here"}</span>}
      </div>
      {sourceEvidence.length > 0 && <div className="claim-evidence-preview"><span className="quote-mark">“</span><span>{sourceEvidence.find((item) => item.evidence_type === "supporting")?.quote ?? sourceEvidence[0].quote ?? "No quotation was returned for this evidence record."}</span></div>}
      <details className="claim-reference"><summary>Record details</summary><span>Claim ID · {claim.claim_id}</span></details>
    </article>
  );
}

export function EvidenceList({ evidence, claims = [] }: { evidence: Evidence[]; claims?: Claim[] }) {
  if (!evidence.length) return <EmptyNotice title="No source passages returned">There are no evidence records attached to this response.</EmptyNotice>;
  const claimById = new Map(claims.map((claim) => [claim.claim_id, claim]));
  return <div className="evidence-list">{evidence.map((item) => <EvidenceItem key={item.evidence_id} evidence={item} claim={claimById.get(item.claim_id)} />)}</div>;
}

function EvidenceItem({ evidence, claim }: { evidence: Evidence; claim?: Claim }) {
  const [source, setSource] = useState<IngestionDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function revealSource() {
    if (source) { setSource(null); return; }
    setBusy(true); setError("");
    try { setSource(await apiFetch<IngestionDetail>(`/api/v1/ingestions/${evidence.episode_id}`)); }
    catch (cause) { setError(cause instanceof ApiError ? cause.detail : "Source could not be loaded."); }
    finally { setBusy(false); }
  }
  return (
    <article className="evidence-item">
      <div className="evidence-kind"><span className={`evidence-dot evidence-${evidence.evidence_type}`} />{humanizeIdentifier(evidence.evidence_type)} source passage <details className="reference-details"><summary>Reference</summary><span>Evidence ID · {evidence.evidence_id}</span></details></div>
      {claim && <p className="evidence-claim">Supports the record: <strong>{formatClaimText({ subject: claim.subject_entity_name, predicate: claim.predicate, object: claim.object_entity_name ?? claim.object_value ?? claim.object_data })}</strong></p>}
      <blockquote>{evidence.quote ? `“${evidence.quote}”` : "The API returned an evidence record without a quotation."}</blockquote>
      <div className="evidence-footer"><span>{confidenceLabel(evidence.confidence)}</span><button className="text-button" onClick={revealSource} disabled={busy} aria-expanded={Boolean(source)} aria-controls={`source-${evidence.evidence_id}`}>{busy ? "Loading source…" : source ? "Hide original entry" : "Read the original entry ↗"}</button></div>
      {error && <p className="inline-error">{error}</p>}
      {source && <div className="source-episode" id={`source-${evidence.evidence_id}`}><div className="source-heading"><span className="eyebrow">Original entry</span><span>{displayDate(source.recorded_at)} · {ingestionStatusLabel(source.status)}</span></div><p>{source.content}</p></div>}
    </article>
  );
}

export function LoadingLine({ text = "Reading the archive…" }: { text?: string }) {
  return <div className="loading-line" role="status"><span className="loading-stamp">···</span>{text}</div>;
}
