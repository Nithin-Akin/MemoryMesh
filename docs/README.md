# MemoryMesh Hackathon Build Pack

This folder contains the two primary documents for building MemoryMesh (SNH-AI-03).

- `PROJECT_BUILD_SPEC.md` — end-to-end implementation specification and coding-agent instructions.
- `RESEARCH_REFERENCES.md` — repositories, papers, benchmarks, and architecture lessons.

## How to use

1. Create a new Git repository named `memorymesh`.
2. Copy both Markdown files into its root.
3. Ask your coding agent to read `PROJECT_BUILD_SPEC.md` fully.
4. Start with section 17: First coding-agent task.
5. Keep the spec updated when an architecture decision is deliberately changed.

The project spec deliberately prioritizes a correct modular-monolith memory engine. Neo4j, Redis, vector search, and other extensions are conditional; do not add them before the core correctness tests pass.
