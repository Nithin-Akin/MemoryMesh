"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ApiError, apiFetch } from "@/lib/api/client";
import type { AuditEvent, Claim, ConflictSummary, EntityItem, Page } from "@/lib/api/types";
import { ClaimLine, EmptyNotice, ErrorNotice, Eyebrow, LoadingLine, SectionHeading, StatusMark } from "@/components/ArchiveUI";
import { useAuth } from "@/lib/auth/AuthProvider";
import { humanizeIdentifier } from "@/lib/display.mjs";

export default function ArchivePage() {
  const { user } = useAuth();
  const [claims, setClaims] = useState<Page<Claim> | null>(null);
  const [entityCount, setEntityCount] = useState<number | null>(null);
  const [conflicts, setConflicts] = useState<Page<ConflictSummary> | null>(null);
  const [reviewCases, setReviewCases] = useState<ConflictSummary[]>([]);
  const [underReviewCount, setUnderReviewCount] = useState(0);
  const [activity, setActivity] = useState<Page<AuditEvent> | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);

  const load = useCallback(async () => {
    setBusy(true); setError("");
    try {
      const [claimPage, entityPage, conflictPage, reviewPage] = await Promise.all([
        apiFetch<Page<Claim>>("/api/v1/memories?limit=5&offset=0"),
        apiFetch<Page<EntityItem>>("/api/v1/entities?limit=1&offset=0"),
        apiFetch<Page<ConflictSummary>>("/api/v1/conflicts?status=open&limit=5&offset=0"),
        apiFetch<Page<ConflictSummary>>("/api/v1/conflicts?status=under_review&limit=5&offset=0"),
      ]);
      setClaims(claimPage); setEntityCount(entityPage.total); setConflicts(conflictPage); setReviewCases(reviewPage.items); setUnderReviewCount(reviewPage.total);
      if (user && ["owner", "admin", "reviewer"].includes(user.role)) {
        try { setActivity(await apiFetch<Page<AuditEvent>>("/api/v1/audit?limit=5&offset=0")); }
        catch { setActivity(null); }
      }
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : "The archive could not be loaded.");
    } finally { setBusy(false); }
  }, [user]);

  useEffect(() => {
    // Reads tenant-scoped totals and rows asynchronously from the backend.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);
  const attentionCases = [...(conflicts?.items ?? []), ...reviewCases]
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
    .slice(0, 5);

  return (
    <div className="page-content">
      <header className="page-intro">
        <Eyebrow>01 · Your archive</Eyebrow>
        <h1>A home for<br /><em>what matters.</em></h1>
        <p>Keep the decisions, details and stories you may need again. MemoryMesh preserves each original entry, connects it to the claims it supports, and leaves changes visible.</p>
        <div className="hero-actions"><Link href="/new-entry" className="button button-dark">Add a memory <span aria-hidden="true">↗</span></Link><Link href="/ask" className="button button-outline">Ask your archive <span aria-hidden="true">↗</span></Link></div>
      </header>
      {error && <ErrorNotice message={error} onRetry={() => void load()} />}
      {busy && !claims ? <LoadingLine text="Opening the archive…" /> : <>
        <div className="metric-row" aria-label="Archive totals from the MemoryMesh API">
          <div className="metric"><span className="big-number">{claims?.total ?? "—"}</span><span className="metric-label">Claims in the archive</span></div>
          <div className="metric"><span className="big-number">{entityCount ?? "—"}</span><span className="metric-label">People and things named</span></div>
          <div className="metric"><span className="big-number">{conflicts ? conflicts.total + underReviewCount : "—"}</span><span className="metric-label">Cases open for review</span></div>
        </div>
        <p className="metric-note">Live counts from {user?.tenant_slug ?? "your archive"}. These count claims and entities, not original entries.</p>

        <div className="page-grid section-block">
          <section>
            <SectionHeading number="01" title="Recently added to your archive" note="Latest claims" />
            {busy && !claims && <LoadingLine />}
            {claims?.items.length ? <div className="claim-list">{claims.items.map((claim) => <ClaimLine key={claim.claim_id} claim={claim} detailHref={`/index?entity=${claim.subject_entity_id}`} />)}</div> : !busy && <EmptyNotice title="The archive is quiet">No claims have been returned for this tenant yet. Start with one memory, and its evidence will stay beside it.</EmptyNotice>}
            <Link href="/index" className="link-arrow section-block">Explore the index <span aria-hidden="true">↗</span></Link>
          </section>
          <aside>
            <SectionHeading number="02" title="Needs a closer look" note="Cases for review" />
            {attentionCases.length ? <div className="conflict-list">{attentionCases.map((conflict) => <Link key={conflict.conflict_id} href={`/discrepancies?conflict=${conflict.conflict_id}`} className="conflict-row"><div className="conflict-row-head"><span className="eyebrow">{humanizeIdentifier(conflict.conflict_type)}</span><StatusMark value={conflict.status} /></div><h3>{conflict.description || "Two records may not agree."}</h3><div className="conflict-meta"><span>{humanizeIdentifier(conflict.severity)} priority</span><span>Updated {new Date(conflict.updated_at).toLocaleDateString("en-GB", { timeZone: "UTC" })}</span></div></Link>)}</div> : !busy && <EmptyNotice title="Nothing needs review right now">A case appears here when the archive records an unresolved disagreement. You can compare both memories and their sources.</EmptyNotice>}
            <Link href="/discrepancies" className="link-arrow section-block">Review all cases <span aria-hidden="true">↗</span></Link>
          </aside>
        </div>
        <section className="section-block quick-entry">
          <SectionHeading number="03" title="Keep a detail for later" note="Add to the archive" />
          <div className="page-grid page-grid-equal">
            <p className="display-serif" style={{ fontSize: "clamp(24px, 3vw, 36px)", lineHeight: 1.2, margin: "15px 0" }}>A note, a decision, a detail you’ll want to find again.</p>
            <div style={{ paddingTop: 14 }}><p className="metric-note">New entries are queued for extraction. This archive only marks them complete when the backend confirms processing.</p><Link href="/new-entry" className="button button-dark">Write a new entry <span aria-hidden="true">↗</span></Link></div>
          </div>
        </section>
        {activity && <section className="section-block"><SectionHeading number="04" title="Recent activity" note="Archive history" />{activity.items.length ? <div className="activity-list">{activity.items.map((item) => <article className="activity-line" key={item.audit_event_id}><div><strong>{item.description || humanizeIdentifier(item.action)}</strong><p>{humanizeIdentifier(item.resource_type)} · {new Date(item.created_at).toLocaleString("en-GB", { timeZone: "UTC" })} UTC</p><details className="record-reference"><summary>Event details</summary><span>{item.tenant_revision ? `Tenant revision · ${item.tenant_revision}` : "No tenant revision recorded"}</span>{item.resource_id && <span>Related record ID · {item.resource_id}</span>}<span>Audit event ID · {item.audit_event_id}</span></details></div></article>)}</div> : <EmptyNotice title="No activity to show">No recent history is available for this archive.</EmptyNotice>}</section>}
      </>}
    </div>
  );
}
