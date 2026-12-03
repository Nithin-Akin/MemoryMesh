# MemoryMesh — Research & Reference Notes

**Track:** SNH-AI-03 — MemoryMesh: Conflict-Aware Long-Term AI Memory  
**Prepared:** 3 December 2026  
**Purpose:** Engineering research for an implementation built from scratch with AI coding agents.

---

## 1. Executive summary

MemoryMesh should not try to invent every component of long-term agent memory. Existing projects already demonstrate useful patterns for temporal knowledge graphs, memory extraction, persistent agent state, graph/vector retrieval, and long-horizon evaluation.

The opportunity for this hackathon project is a focused, inspectable system that treats **conflict as a first-class state** and preserves evidence and history rather than blindly overwriting facts.

Recommended references:

1. **Graphiti / Zep** — closest reference for temporal facts, validity intervals, provenance, and historical graph queries.
2. **Mem0** — useful reference for the memory ingestion/reconciliation pipeline and practical memory APIs.
3. **CoMMA** — directly relevant research on explicit conflict handling at answer time, including qualified answers, clarification, and abstention.
4. **LongMemEval** — benchmark for long-term memory capabilities, especially temporal reasoning, knowledge updates, and abstention.
5. **LoCoMo** — long conversational-memory dataset for broader retrieval and temporal reasoning tests.
6. **Letta / MemGPT, Cognee, LangMem** — useful secondary references for persistent agent state, graph construction, and memory management primitives.

Do not copy a large existing memory framework wholesale. Study their designs, cite them, and implement the project's own clearly defined conflict-resolution policy and evaluation.

---

## 2. Primary repositories and what to learn

### 2.1 Graphiti — temporal context graphs

- Repository: https://github.com/getzep/graphiti
- Paper: https://arxiv.org/abs/2501.13956
- Project documentation: https://help.getzep.com/graphiti

**Why it matters**

Graphiti is an open-source framework for building temporal context graphs. Its public README describes entities, temporal facts/relationships, and episodes that preserve the source material from which facts were derived. It supports incremental updates and historical queries rather than treating a knowledge graph as a static snapshot.

**Study these ideas**

- Represent facts/relationships with validity intervals.
- Preserve source episodes as provenance.
- Invalidate/supersede old facts without deleting historical evidence.
- Combine semantic, keyword, and graph retrieval.
- Separate a graph-construction framework from the application/service layer around it.

**What MemoryMesh should take from it**

Use explicit valid-time intervals and provenance links. Keep PostgreSQL as the authoritative store for the hackathon implementation. A graph projection is optional and must never become a second source of truth.

**What not to assume**

Graphiti is a framework, not a complete multi-tenant enterprise application. Authentication, tenant governance, API policy, operational controls, and application-specific conflict decisions remain our responsibility.

### 2.2 Mem0 — production-oriented memory layer

- Repository: https://github.com/mem0ai/mem0
- Paper: https://arxiv.org/abs/2504.19413
- Architecture reference: https://github.com/mem0ai/mem0/blob/main/skills/mem0/references/architecture.md

**Why it matters**

Mem0 provides a useful practical reference for a memory layer between an AI application and persistent storage. Its documentation describes extraction, deduplication, storage, retrieval, scoping, and lifecycle operations. The paper evaluates memory approaches on LoCoMo and discusses graph-based memory.

**Study these ideas**

- Keep a narrow `add` / `search` style API.
- Separate extraction from persistence and retrieval.
- Scope memory by user/application/agent or tenant.
- Consider hybrid retrieval instead of vector search alone.
- Evaluate memory quality and operational cost.

**Important design caution**

Mem0's current documented behavior and architecture may evolve. Do not assume its lifecycle semantics are identical to our requirements. MemoryMesh needs explicit version history, source provenance, valid-time semantics, and an inspectable `NEEDS_REVIEW` state.

### 2.3 CoMMA — conflict-aware read-time control

- ACL Anthology paper: https://aclanthology.org/2026.aacl-long.88/
- PDF: https://aclanthology.org/2026.aacl-long.88.pdf

**Why it matters**

CoMMA studies memory QA when claims are revised, corrected, or mutually inconsistent. Its abstract describes provenance-aware claims, conflict clusters, and a read-time controller that chooses among direct answers, qualified answers, clarification, and abstention.

**Study these ideas**

- Conflict should be represented explicitly, not hidden as a retrieval-score issue.
- A system should not retrieve more and guess when evidence is inconsistent.
- Retrieval-time answer policy can be separate from write-time memory reconciliation.
- Abstention and clarification are valid, useful outcomes.

**What MemoryMesh should take from it**

Build a transparent read-time policy:
- answer when one supported claim is valid for the requested time/context;
- qualify the answer when evidence is incomplete;
- ask for clarification when context is underspecified;
- abstain when incompatible claims remain unresolved.

Do not claim to reproduce CoMMA's method or results. Treat it as research inspiration.

### 2.4 Letta / MemGPT — stateful agents and memory management

- Current project: https://github.com/letta-ai/letta
- Current code: https://github.com/letta-ai/letta-code
- Original MemGPT paper: https://arxiv.org/abs/2310.08560

**Why it matters**

Letta is a reference for stateful agents and persistent memory. The original MemGPT work is useful for understanding hierarchical memory and managing information beyond a model's immediate context window.

**Study these ideas**

- Distinguish active/working context from long-term archival memory.
- Treat memory management as an explicit capability, not prompt stuffing.
- Keep memory operations inspectable and tool-driven.

**What MemoryMesh should take from it**

Use the idea of a stable memory service that can be called by external agents. Do not build a full autonomous agent runtime for this hackathon.

### 2.5 Cognee — knowledge graph and ingestion pipelines

- Repository: https://github.com/topoteretes/cognee
- Project site: https://www.cognee.ai/

**Why it matters**

Cognee is an open-source AI memory/knowledge-graph project. Its repository is useful for studying ingestion pipelines that turn documents and conversations into graph structures that can be queried.

**Study these ideas**

- Make ingestion stages visible and independently testable.
- Separate raw inputs, extracted facts, graph construction, and retrieval.
- Keep document/source lineage available.

**What MemoryMesh should take from it**

A staged ingestion pipeline with durable intermediate records. Avoid introducing Cognee as a dependency unless a specific component is clearly worth adopting.

### 2.6 LangMem — memory management primitives

- Repository: https://github.com/langchain-ai/langmem
- Documentation: https://langchain-ai.github.io/langmem/

**Why it matters**

LangMem provides primitives for extracting, updating, and searching agent memory, including background memory management and integration with LangGraph storage.

**Study these ideas**

- Memory extraction can be a bounded operation with a typed output.
- Memory management can happen in the background.
- Storage implementation should be separable from memory policy.

**What MemoryMesh should take from it**

Use typed extraction and clear interfaces. Keep the conflict policy deterministic and independently testable rather than delegating it to an agent.

---

## 3. Evaluation datasets and benchmarks

### 3.1 LongMemEval

- Repository and dataset: https://github.com/xiaowu0162/LongMemEval
- Paper: https://arxiv.org/abs/2410.10813
- ICLR 2025 proceedings information: https://mlanthology.org/iclr/2025/wu2025iclr-longmemeval/

LongMemEval evaluates long-term interactive memory across:
- information extraction;
- multi-session reasoning;
- temporal reasoning;
- knowledge updates;
- abstention.

It contains 500 questions embedded in user-assistant histories. Use it as a broader benchmark, but first make sure the dataset format and evaluation setup are understood. Do not claim a LongMemEval score unless the official evaluation protocol has actually been run.

### 3.2 LoCoMo

- Repository: https://github.com/snap-research/LoCoMo
- Dataset reference: https://github.com/snap-research/LoCoMo

LoCoMo contains long conversational data with QA and event-summarization annotations. It is useful for measuring long-term conversational retrieval and temporal reasoning. It is not, by itself, a dedicated conflict-resolution benchmark.

### 3.3 Our own conflict benchmark

Build a small, version-controlled, hand-labelled dataset before optimizing prompts. Start with 60–100 scenarios. Every scenario must include:
- input facts/events in a defined order;
- entity and attribute scope;
- expected memory operation;
- expected active fact(s);
- expected historical answer(s);
- whether the correct read-time response is answer / qualify / clarify / abstain;
- explanation of the expected outcome.

Include:
- exact duplicates;
- paraphrase duplicates;
- explicit corrections;
- explicit time-based changes;
- missing dates;
- contradictory sources;
- source authority differences;
- different entities with similar names;
- different scopes (prod/staging, office/home, personal/work);
- late-arriving historical events;
- out-of-order ingestion;
- ambiguous pronouns;
- unsupported claims;
- deletion/retention cases.

Report metrics separately:
- extraction field accuracy;
- operation classification accuracy;
- conflict precision/recall/F1;
- temporal query accuracy;
- historical retrieval accuracy;
- abstention precision/recall;
- provenance completeness;
- p50/p95 latency and model-call cost (if available).

Never combine all metrics into one misleading accuracy number.

---

## 4. Research-derived architecture decisions

### Decision A — Evidence is append-only; derived memory is revisable

Keep original input episodes and extracted claims as durable evidence. Derived active facts may be superseded or marked disputed, but never silently erase the evidence that led to the decision.

### Decision B — Model extraction and deterministic policy are separate

Use an LLM to extract structured claims from natural language. Validate the extraction with schemas. Use deterministic Python policy for:
- tenant/scope checks;
- exact and normalized duplicate detection;
- explicit valid-time comparisons;
- safe supersession;
- conflict creation;
- audit event creation.

Use an LLM only as a bounded semantic helper for ambiguous entity/claim matching or explanation, and never as the sole authority for truth.

### Decision C — Use bitemporal fields

Store:
- `valid_from`, `valid_to`: when the claim is true in the represented world;
- `recorded_at`, `superseded_at` (or transaction-time version fields): when the system learned/changed its representation.

This enables queries such as "what did we believe on date X?" and "what was true on date X?"

### Decision D — Conflicts need explicit state

A conflict is not merely two similar vectors. Model it as a record with:
- claim IDs;
- conflict type;
- scope;
- status (`OPEN`, `RESOLVED`, `DISMISSED`);
- resolution method;
- resolver/source;
- timestamps;
- rationale.

### Decision E — Abstention is a feature

If evidence does not justify a unique answer, return `NEEDS_REVIEW`, a qualified answer, a clarification request, or abstention. Do not hallucinate a winner.

### Decision F — PostgreSQL is the source of truth

For a six-day build, use PostgreSQL as the authoritative transactional database. Use pgvector only if semantic retrieval is implemented and tested. Neo4j should be a read-optimized projection or optional demo feature, updated asynchronously from committed database events. Do not dual-write PostgreSQL and Neo4j in the same request.

### Decision G — Modular monolith, not microservices

Use one FastAPI application with domain modules and one worker process. Containerize dependencies. Keep module boundaries clean, but do not spend the hackathon debugging distributed service discovery.

---

## 5. Recommended reading order

1. Graphiti README and Zep paper — temporal model and provenance.
2. Mem0 architecture document — ingestion and retrieval lifecycle.
3. CoMMA paper — conflict-aware answer policy.
4. LongMemEval paper and repository — benchmark design.
5. LangMem README — typed memory-management primitives.
6. Letta/MemGPT paper — agent memory concepts.
7. Cognee repository — graph ingestion patterns.

Suggested time-box: 60–90 minutes total for initial review. The purpose is to extract architecture decisions, not to read entire codebases before starting implementation.

---

## 6. References and source links

- Rasmussen et al., **Zep: A Temporal Knowledge Graph Architecture for Agent Memory** (2025): https://arxiv.org/abs/2501.13956
- Graphiti source repository: https://github.com/getzep/graphiti
- Chhikara et al., **Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory** (2025): https://arxiv.org/abs/2504.19413
- Mem0 source repository: https://github.com/mem0ai/mem0
- Wang et al., **CoMMA: Conflict-Aware Read-Time Control for Conversational Memory QA** (AACL-IJCNLP 2026): https://aclanthology.org/2026.aacl-long.88/
- Wu et al., **LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory** (ICLR 2025): https://arxiv.org/abs/2410.10813
- LongMemEval repository: https://github.com/xiaowu0162/LongMemEval
- LoCoMo repository: https://github.com/snap-research/LoCoMo
- Packer et al., **MemGPT: Towards LLMs as Operating Systems** (2023): https://arxiv.org/abs/2310.08560
- Letta repository: https://github.com/letta-ai/letta
- Cognee repository: https://github.com/topoteretes/cognee
- LangMem repository: https://github.com/langchain-ai/langmem

**Research integrity note:** Benchmark numbers reported in papers are author-reported results under their stated setups. They are not directly comparable unless datasets, models, prompts, metrics, and evaluation protocols are matched. Repository APIs and default behavior can change; inspect current source and pin versions before adopting dependencies.
