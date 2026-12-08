"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch } from "@/lib/api/client";
import type { ConflictDetails, ConflictSummary, Page } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/AuthProvider";
import { ClaimLine, EmptyNotice, ErrorNotice, Eyebrow, EvidenceList, LoadingLine, SectionHeading, StatusMark } from "@/components/ArchiveUI";
import { displayDate, formatClaimText, humanizeIdentifier } from "@/lib/display.mjs";

type DecisionType = "accept" | "reject" | "supersede" | "defer" | "dismiss";
type PendingDecisionSubmission = {
  conflictId: string;
  path: string;
  idempotencyKey: string;
  body: string;
};

export default function DiscrepanciesPage() {
  const { user } = useAuth();
  const [status, setStatus] = useState("open");
  const [conflicts, setConflicts] = useState<Page<ConflictSummary> | null>(null);
  const [selected, setSelected] = useState<ConflictDetails | null>(null);
  const [decisionType, setDecisionType] = useState<DecisionType>("defer");
  const [claimId, setClaimId] = useState("");
  const [rationale, setRationale] = useState("");
  const [evidenceIds, setEvidenceIds] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [offset, setOffset] = useState(0);
  const pendingSubmission = useRef<PendingDecisionSubmission | null>(null);
  const [retryPending, setRetryPending] = useState(false);
  const canReview = Boolean(user && ["owner", "admin", "reviewer"].includes(user.role));

  const loadList = useCallback(async (pageOffset = 0) => {
    setBusy(true); setError("");
    try {
      const params = new URLSearchParams({ limit: "100", offset: String(pageOffset) });
      if (status) params.set("status", status);
      setConflicts(await apiFetch<Page<ConflictSummary>>(`/api/v1/conflicts?${params}`));
      setOffset(pageOffset);
    } catch (cause) { setError(cause instanceof ApiError ? cause.detail : "Conflict cases could not be loaded."); }
    finally { setBusy(false); }
  }, [status]);

  const openConflict = useCallback(async (id: string) => {
    if (pendingSubmission.current) {
      setError("Retry the pending action with its original payload before opening another case.");
      return;
    }
    setBusy(true); setError(""); setMessage("");
    try {
      const detail = await apiFetch<ConflictDetails>(`/api/v1/conflicts/${id}`);
      setSelected(detail); setClaimId(detail.claims[0]?.claim_id ?? ""); setEvidenceIds([]);
    } catch (cause) { setError(cause instanceof ApiError ? cause.detail : "Conflict detail could not be loaded."); }
    finally { setBusy(false); }
  }, []);

  useEffect(() => {
    // Starts an asynchronous API read; setters run after the request resolves.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadList();
  }, [loadList]);
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("conflict");
    if (id) {
      // Opens the deep-linked case through the tenant-scoped API.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      void openConflict(id);
    }
  }, [openConflict]);

  async function recordDecision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected) return;
    if (["accept", "reject", "supersede"].includes(decisionType) && !claimId) {
      setError("Choose the claim this reviewer action refers to."); return;
    }
    setBusy(true); setError(""); setMessage("");
    if (!pendingSubmission.current) {
      const idempotencyKey = crypto.randomUUID();
      const isDismiss = decisionType === "dismiss";
      const payload = isDismiss
        ? {
            expected_case_version_no: selected.case_version_no,
            rationale: rationale.trim(),
            supporting_evidence_ids: evidenceIds,
          }
        : {
            expected_case_version_no: selected.case_version_no,
            rationale: rationale.trim(),
            supporting_evidence_ids: evidenceIds,
            decision_type: decisionType,
            selected_claim_id: ["accept", "reject", "supersede"].includes(decisionType) ? claimId : null,
          };
      pendingSubmission.current = {
        conflictId: selected.conflict_id,
        path: `/api/v1/conflicts/${selected.conflict_id}/${isDismiss ? "dismiss" : "resolve"}`,
        idempotencyKey,
        body: JSON.stringify(payload),
      };
    }
    const submission = pendingSubmission.current;
    try {
      await apiFetch(submission.path, {
        method: "POST",
        headers: { "Idempotency-Key": submission.idempotencyKey },
        body: submission.body,
      });
      pendingSubmission.current = null;
      setRetryPending(false);
      setRationale("");
      await openConflict(selected.conflict_id);
      await loadList(offset);
      setMessage("The reviewer action was recorded by the API. It does not independently establish factual truth.");
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        pendingSubmission.current = null;
        setRetryPending(false);
        try {
          const latest = await apiFetch<ConflictDetails>(
            `/api/v1/conflicts/${selected.conflict_id}`,
          );
          setSelected(latest);
          setClaimId(latest.claims[0]?.claim_id ?? "");
          setEvidenceIds([]);
          setError("The case changed before this action was accepted. The latest version is loaded; review it before submitting again.");
        } catch {
          setError("The case changed before this action was accepted. Reload the case and review it before submitting again.");
        }
      } else if (cause instanceof ApiError && cause.status > 0 && cause.status < 500) {
        pendingSubmission.current = null;
        setRetryPending(false);
        setError(cause.detail);
      } else {
        setRetryPending(true);
        setError("The outcome is uncertain. Retry to resend the exact same action with the same idempotency key.");
      }
    }
    finally { setBusy(false); }
  }

  return (
    <div className="page-content">
      <header className="page-intro"><Eyebrow>06 · Review cases</Eyebrow><h1>Where records<br /><em>disagree.</em></h1><p>Compare both memories and the passages they came from. Reviewer decisions stay in the history; they do not independently prove which record is true.</p></header>
      {error && <ErrorNotice message={error} />}
      {message && <div className="notice" role="status"><span className="notice-symbol">✓</span><div><strong>Action recorded.</strong><p>{message}</p></div></div>}
      <section className="conflict-browser">
        <SectionHeading number="01" title="Cases to review" note="From this archive" />
        <div className="filter-row"><label><span className="field-label">Case status</span><select className="filter-select" value={status} onChange={(event) => setStatus(event.target.value)}><option value="open">Open</option><option value="under_review">Under review</option><option value="resolved">Resolved</option><option value="dismissed">Dismissed</option><option value="">All statuses</option></select></label><span className="scope-note">{conflicts ? `${conflicts.total} cases returned by the API` : "Cases load from the current tenant."}</span></div>
        {busy && !selected && <LoadingLine text="Reading discrepancy cases…" />}
        {conflicts?.items.length ? <><div className="conflict-list">{conflicts.items.map((item) => <button key={item.conflict_id} type="button" className={`conflict-row conflict-button ${selected?.conflict_id === item.conflict_id ? "selected" : ""}`} onClick={() => void openConflict(item.conflict_id)}><div className="conflict-row-head"><span className="eyebrow">{humanizeIdentifier(item.conflict_type)}</span><StatusMark value={item.status} /></div><h3>{item.description || "These records need a closer look."}</h3><div className="conflict-meta"><span>{humanizeIdentifier(item.severity)} priority</span><span>Updated {displayDate(item.updated_at)}</span></div></button>)}</div><div className="pagination-row"><button className="text-button" disabled={busy || offset === 0} onClick={() => void loadList(Math.max(0, offset - conflicts.limit))}>← Previous</button><span>{offset + 1}–{Math.min(offset + conflicts.items.length, conflicts.total)} of {conflicts.total}</span><button className="text-button" disabled={busy || offset + conflicts.limit >= conflicts.total} onClick={() => void loadList(offset + conflicts.limit)}>Next →</button></div></> : conflicts && !busy && <EmptyNotice title="No cases match this view">There are no review cases with this status. Some unresolved comparisons are recorded in history but do not appear here as a case.</EmptyNotice>}
      </section>

      {selected && <section className="conflict-details section-block">
        <div className="entity-detail-head"><div><span className="eyebrow">{humanizeIdentifier(selected.conflict_type)}</span><h2>{selected.description || "Records that need a closer look"}</h2><div className="conflict-meta"><StatusMark value={selected.status} /><span>{humanizeIdentifier(selected.severity)} priority</span><span>Created {displayDate(selected.created_at)}</span><span>Updated {displayDate(selected.updated_at)}</span></div><details className="record-reference"><summary>Case reference</summary><span>Case ID · {selected.conflict_id}</span></details></div><button className="text-button" onClick={() => setSelected(null)}>Close details ×</button></div>
        <SectionHeading number="02" title="Memories in this case" note={`${selected.claims.length} records`} />
        {selected.claims.length ? <div className="claim-list">{selected.claims.map((claim) => <ClaimLine key={claim.claim_id} claim={claim} evidence={selected.evidence.filter((item) => item.claim_id === claim.claim_id)} evidenceKnown />)}</div> : <EmptyNotice title="No claim details returned">The case summary is available, but the detail endpoint returned no claims.</EmptyNotice>}
        <section className="section-block"><SectionHeading number="03" title="Source passages" note={`${selected.evidence.length} returned`} /><EvidenceList evidence={selected.evidence} claims={selected.claims} /></section>
        <section className="section-block"><SectionHeading number="04" title="Decision history" note={`${selected.decisions.length} actions`} />{selected.decisions.length ? <div className="decision-history">{selected.decisions.map((decision) => <article className="decision-item" key={decision.decision_id}><span>{humanizeIdentifier(decision.decision_type)}<br />{displayDate(decision.decided_at)}</span><div><p>{decision.rationale}</p><p className="metric-note">Recorded by {decision.decided_by} · case is now {humanizeIdentifier(decision.case_status_after)}{decision.selected_claim_id ? " · a claim was selected" : ""}</p><details className="record-reference"><summary>Decision references</summary><span>Decision ID · {decision.decision_id}</span>{decision.selected_claim_id && <span>Selected claim ID · {decision.selected_claim_id}</span>}</details></div></article>)}</div> : <EmptyNotice title="No reviewer decisions recorded">This case remains represented by the records and its current status.</EmptyNotice>}</section>
        {canReview && selected.status !== "resolved" && selected.status !== "dismissed" && <form className="decision-box" onSubmit={(event) => void recordDecision(event)}><SectionHeading number="05" title="Record a reviewer action" note={`Case version ${selected.case_version_no}`} /><p>The decision is audit history. Accepting a claim records a reviewer selection; it does not change the evidence or independently establish a fact.</p><div className="decision-form"><label><span className="field-label">Action</span><select className="field-select" value={decisionType} disabled={retryPending} onChange={(event) => setDecisionType(event.target.value as DecisionType)}><option value="defer">Defer for review</option><option value="accept">Select a claim</option><option value="reject">Reject a claim</option><option value="supersede">Supersede an earlier claim</option><option value="dismiss">Dismiss this case</option></select></label>{["accept", "reject", "supersede"].includes(decisionType) && <label><span className="field-label">Memory</span><select className="field-select" value={claimId} disabled={retryPending} onChange={(event) => setClaimId(event.target.value)} required><option value="">Choose a memory…</option>{selected.claims.map((claim) => <option key={claim.claim_id} value={claim.claim_id}>{formatClaimText({ subject: claim.subject_entity_name, predicate: claim.predicate, object: claim.object_entity_name ?? claim.object_value ?? claim.object_data })}</option>)}</select></label>}<label className="wide"><span className="field-label">Rationale · required</span><textarea className="field-textarea rationale-input" value={rationale} onChange={(event) => setRationale(event.target.value)} disabled={retryPending} maxLength={10000} required placeholder="Explain why this action is being recorded…" /></label><div className="wide evidence-checks"><span className="field-label">Supporting evidence · optional</span>{selected.evidence.length ? selected.evidence.map((item) => <label className="evidence-check" key={item.evidence_id}><input type="checkbox" disabled={retryPending} checked={evidenceIds.includes(item.evidence_id)} onChange={(event) => setEvidenceIds((ids) => event.target.checked ? [...ids, item.evidence_id] : ids.filter((id) => id !== item.evidence_id))} /><span>{humanizeIdentifier(item.evidence_type)} source passage · {item.quote || "Quotation unavailable"}</span></label>) : <p className="form-note">No source passages were returned for this case.</p>}</div><div className="wide"><button className="button button-red" type="submit" disabled={busy || (!rationale.trim() && !retryPending)}>{busy ? "Recording…" : retryPending ? "Retry same action" : "Record action"}<span aria-hidden="true">↗</span></button></div></div></form>}
        {!canReview && selected.status !== "resolved" && selected.status !== "dismissed" && <p className="scope-note section-block">Your role is read-only for conflict review. Ask a tenant owner, admin, or reviewer to record a decision.</p>}
      </section>}
    </div>
  );
}
