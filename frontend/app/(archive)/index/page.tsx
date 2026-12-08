"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError, apiFetch } from "@/lib/api/client";
import type { EntityDetails, EntityItem, EntityType, Page } from "@/lib/api/types";
import { ClaimLine, EmptyNotice, ErrorNotice, Eyebrow, EvidenceList, LoadingLine, SectionHeading } from "@/components/ArchiveUI";
import { humanizeIdentifier } from "@/lib/display.mjs";

const entityTypes: Array<EntityType | ""> = ["", "person", "organization", "place", "concept", "other"];

export default function IndexPage() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [entityType, setEntityType] = useState<EntityType | "">("");
  const [entities, setEntities] = useState<Page<EntityItem> | null>(null);
  const [details, setDetails] = useState<EntityDetails | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [initialized, setInitialized] = useState(false);
  const [offset, setOffset] = useState(0);

  async function search(event?: FormEvent<HTMLFormElement>, nextOffset = 0) {
    event?.preventDefault(); setBusy(true); setError(""); setDetails(null); setOffset(nextOffset);
    try {
      const query = new URLSearchParams({ limit: "50", offset: String(nextOffset) });
      if (name.trim()) query.set("name", name.trim());
      if (entityType) query.set("entity_type", entityType);
      setEntities(await apiFetch<Page<EntityItem>>(`/api/v1/entities?${query.toString()}`));
    } catch (cause) { setError(cause instanceof ApiError ? cause.detail : "The entity index could not be loaded."); }
    finally { setBusy(false); setInitialized(true); }
  }

  async function openEntity(id: string) {
    setBusy(true); setError("");
    try { setDetails(await apiFetch<EntityDetails>(`/api/v1/entities/${id}`)); }
    catch (cause) { setError(cause instanceof ApiError ? cause.detail : "That entity could not be opened."); }
    finally { setBusy(false); }
  }

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("entity");
    if (id) {
      // Opens the deep-linked entity through the tenant-scoped API.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      void openEntity(id);
    } else {
      // Initial index data is fetched asynchronously from the backend.
      void search();
    }
  // Initial URL handling only; filters are submitted by the user.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="page-content">
      <header className="page-intro"><Eyebrow>04 · The index</Eyebrow><h1>Names make<br /><em>the map.</em></h1><p>Find the people, places and organisations connected to your memories. Search uses exact names, so the archive never guesses at a match.</p></header>
      {details ? <>
        <div className="entity-detail-head"><div><span className="eyebrow">{humanizeIdentifier(details.entity_type)}</span><h2>{details.name}</h2><span className="entity-count">{details.claim_count} linked {details.claim_count === 1 ? "claim" : "claims"}</span><details className="record-reference"><summary>Entity reference</summary><span>Entity ID · {details.entity_id}</span></details></div><button className="text-button" onClick={() => { setDetails(null); router.replace("/index"); void search(); }}>← Back to index</button></div>
        <div className="entity-tabs"><Link href={`/chronology?entity=${details.entity_id}`}>View chronology ↗</Link><span>{humanizeIdentifier(details.entity_type)}</span><span>{details.claim_count} linked {details.claim_count === 1 ? "claim" : "claims"}</span></div>
        <section className="section-block"><SectionHeading number="01" title="Associated memories" note="Current records" />{details.claims.length ? <div className="claim-list">{details.claims.map((claim) => <ClaimLine key={claim.claim_id} claim={claim} evidence={details.evidence.filter((item) => item.claim_id === claim.claim_id)} evidenceKnown />)}</div> : <EmptyNotice title="No memories returned">This entity has no associated claim details in the API response.</EmptyNotice>}</section>
        <section className="section-block"><SectionHeading number="02" title="Source passages" note={`${details.evidence.length} returned`} /><EvidenceList evidence={details.evidence} claims={details.claims} /></section>
        {details.claims.some((claim) => claim.object_entity_id) && <p className="scope-note section-block">Some claims reference other entities. The API exposes those references through claim object fields; no separate relationship graph endpoint is available.</p>}
      </> : <>
        <form onSubmit={(event) => void search(event)} className="index-filter">
          <SectionHeading number="01" title="Find a name" note="Exact name match" />
          <div className="filter-row"><label className="filter-grow"><span className="field-label">Name</span><input className="text-input" value={name} onChange={(event) => setName(event.target.value)} maxLength={255} placeholder="A person, place, organisation…" /></label><label><span className="field-label">Kind</span><select className="filter-select" value={entityType} onChange={(event) => setEntityType(event.target.value as EntityType | "")}><option value="">All types</option>{entityTypes.slice(1).map((type) => <option key={type} value={type}>{humanizeIdentifier(type)}</option>)}</select></label><button className="button button-outline button-small" type="submit" disabled={busy}>{busy ? "Searching…" : "Search"} ↗</button></div>
        </form>
        {error && <ErrorNotice message={error} onRetry={() => void search()} />}
        {busy && <LoadingLine text="Looking through tenant entities…" />}
        {initialized && entities && <section className="section-block"><SectionHeading number="02" title="Names in your archive" note={`${entities.total} found`} />{entities.items.length ? <><div className="entity-list">{entities.items.map((entity) => <button className="entity-row entity-row-button" key={entity.entity_id} onClick={() => { router.replace(`/index?entity=${entity.entity_id}`); void openEntity(entity.entity_id); }}><span className="entity-name">{entity.name}</span><span className="entity-type">{humanizeIdentifier(entity.entity_type)}</span><span className="entity-count">{entity.claim_count} {entity.claim_count === 1 ? "claim" : "claims"}</span><span aria-hidden="true">↗</span></button>)}</div><div className="pagination-row"><button className="text-button" disabled={busy || offset === 0} onClick={() => void search(undefined, Math.max(0, offset - entities.limit))}>← Previous</button><span>{offset + 1}–{Math.min(offset + entities.items.length, entities.total)} of {entities.total}</span><button className="text-button" disabled={busy || offset + entities.limit >= entities.total} onClick={() => void search(undefined, offset + entities.limit)}>Next →</button></div></> : <EmptyNotice title="No matching names">Try another spelling or kind. The archive checks exact names after normalizing them.</EmptyNotice>}</section>}
      </>}
      <section className="section-block index-guide"><SectionHeading number="03" title="How this index works" note="About matching" /><p className="display-serif" style={{ fontSize: 23, maxWidth: 640 }}>Names appear here when they are attached to a claim. A relationship appears only when a stored claim explicitly refers to another entity.</p></section>
    </div>
  );
}
