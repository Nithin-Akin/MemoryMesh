"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ApiError, apiFetch } from "@/lib/api/client";
import type { EntityItem, EntityTimelinePage, Page } from "@/lib/api/types";
import { EmptyNotice, ErrorNotice, Eyebrow, LoadingLine, SectionHeading, StatusMark } from "@/components/ArchiveUI";
import { displayDate, formatClaimText, humanizeIdentifier, validityLabel } from "@/lib/display.mjs";

export default function ChronologyPage() {
  const [entities, setEntities] = useState<EntityItem[]>([]);
  const [entityId, setEntityId] = useState("");
  const [timeline, setTimeline] = useState<EntityTimelinePage | null>(null);
  const [timelineOffset, setTimelineOffset] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const loadEntities = useCallback(async () => {
    try {
      const page = await apiFetch<Page<EntityItem>>("/api/v1/entities?limit=100&offset=0");
      setEntities(page.items);
      const requested = new URLSearchParams(window.location.search).get("entity");
      if (requested && page.items.some((item) => item.entity_id === requested)) setEntityId(requested);
    } catch (cause) { setError(cause instanceof ApiError ? cause.detail : "The entity index could not be loaded."); }
  }, []);

  const loadTimeline = useCallback(async (id: string, pageOffset = 0) => {
    if (!id) { setTimeline(null); return; }
    setBusy(true); setError("");
    try {
      setTimeline(await apiFetch<EntityTimelinePage>(`/api/v1/entities/${id}/timeline?limit=100&offset=${pageOffset}`));
      setTimelineOffset(pageOffset);
    }
    catch (cause) { setError(cause instanceof ApiError ? cause.detail : "The chronology could not be loaded."); setTimeline(null); }
    finally { setBusy(false); }
  }, []);

  useEffect(() => {
    // Starts an asynchronous API read; setters run after the request resolves.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadEntities();
  }, [loadEntities]);
  useEffect(() => {
    if (!entityId) return;
    // Timeline loading is an external request; the loading state follows it.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadTimeline(entityId);
  }, [entityId, loadTimeline]);
  const selected = entities.find((item) => item.entity_id === entityId);

  return (
    <div className="page-content">
      <header className="page-intro"><Eyebrow>05 · Chronology</Eyebrow><h1>Time leaves<br /><em>its marks.</em></h1><p>Follow how a memory changed. Dates about the world and dates when the archive recorded a version are shown separately.</p></header>
      <section className="chronology-controls"><SectionHeading number="01" title="Choose a name" note="Versioned records only" /><label className="field-label" htmlFor="chronology-entity">Person or entity</label><select id="chronology-entity" className="field-select" value={entityId} onChange={(event) => setEntityId(event.target.value)}><option value="">Choose a name…</option>{entities.map((entity) => <option value={entity.entity_id} key={entity.entity_id}>{entity.name} · {humanizeIdentifier(entity.entity_type)}</option>)}</select></section>
      {error && <ErrorNotice message={error} onRetry={() => entityId ? void loadTimeline(entityId) : void loadEntities()} />}
      {busy && <LoadingLine text="Reading historical versions…" />}
      {selected && timeline && <>
        <div className="entity-detail-head section-block"><div><span className="eyebrow">{humanizeIdentifier(selected.entity_type)}</span><h2>{selected.name}</h2><span className="entity-count">{timeline.total} {timeline.total === 1 ? "versioned record" : "versioned records"}</span></div><Link className="text-button" href={`/index?entity=${selected.entity_id}`}>Open this name ↗</Link></div>
        <div className="notice"><span className="notice-symbol">i</span><div><strong>Two kinds of dates.</strong><p>“True during” describes when a claim is said to apply in the world. “Recorded by the archive” describes the order of versions. The recording timestamp is a logical clock, not the exact moment a change became visible. Older records without version history are not shown here.</p></div></div>
        {timeline.items.length ? <><div className="timeline">{timeline.items.map((item) => <article className="timeline-item" key={item.claim_version_id}>
          <div className="timeline-date"><span>True during</span><strong>{validityLabel(item.valid_from, item.valid_to)}</strong></div>
          <div className="timeline-content"><div className="claim-line-top"><span className="claim-kind">Version {item.version_no}</span><StatusMark value={item.status} /></div><h3>{formatClaimText({ subject: selected.name, predicate: item.predicate, object: item.object_entity_name ?? item.object_value ?? item.object_data })}</h3><p>Recorded by the archive {displayDate(item.system_valid_from)}.</p><details className="technical-note"><summary>Version and context details</summary><p>Tenant revision {item.system_revision_from}{item.system_revision_to ? ` through ${item.system_revision_to}` : " · current version"}. These revisions order saved states and do not establish exact commit visibility.</p><p>Recording timestamp: {item.system_valid_from}{item.system_valid_to ? ` · version ended at ${item.system_valid_to}` : " · still current"}</p>{item.scope ? <p>Recorded context: {JSON.stringify(item.scope)}</p> : <p>Context was not recorded for this version.</p>}<span>Version reference · {item.claim_version_id}</span></details></div>
        </article>)}</div><div className="pagination-row"><button className="text-button" disabled={busy || timelineOffset === 0} onClick={() => void loadTimeline(selected.entity_id, Math.max(0, timelineOffset - timeline.limit))}>← Newer</button><span>{timelineOffset + 1}–{Math.min(timelineOffset + timeline.items.length, timeline.total)} of {timeline.total}</span><button className="text-button" disabled={busy || timelineOffset + timeline.limit >= timeline.total} onClick={() => void loadTimeline(selected.entity_id, timelineOffset + timeline.limit)}>Older →</button></div></> : <EmptyNotice title="No versioned entries returned">This entity may have legacy claims with no historical version record. The API does not backfill a fictional timeline.</EmptyNotice>}
      </>}
      {!busy && !error && !entityId && <EmptyNotice title="Choose a name to begin">Select a person or entity to see the versioned memories associated with it.</EmptyNotice>}
    </div>
  );
}
