# PLE-Forge

**Verification-First Autonomous Agent Harness for Physical-Engineering's Last Exam (PLE)**

PLE-Forge is an open-source (Apache-2.0) multi-stage engineering agent harness designed for the Kaggle × Google [Physical-Engineering's Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam) benchmark across civil, structural, mechanical, and electrical engineering deliverables.

## Core Architecture (`v2.2`)

1. **Contract-First Engineering Planner**: Extracts authoritative specification hierarchy (AHJ letters, Rev B / addendum overrides, unit conventions, and deliverable schemas) before authoring deliverables.
2. **Multimodal Inspection & Bounded Parallel Tooling**:
   - High-resolution `view_image` tool (`2000px` PNG/JPG/PDF rasterization + normalized `[x0, y0, x1, y1]` region cropping) with automatic sliding-window image context pruning (`MAX_LIVE_IMAGES=3`).
   - Bounded 6-way parallel tool execution (`asyncio.gather`) with Gemini OpenAI-compatible parallel streaming tool-call slot deduplication (`id_to_slot` + `idx_to_slot`).
   - Prefix-cache-preserving append-only history (`95%` cached-input discount compatibility on Google Cloud sponsored models).
3. **Deterministic Pre-Finish Artifact Gate (`verifier.py`)**:
   - Deep recursive ZIP content inspection (`.xlsx`, `.docx`, `.pdf`, `.dxf`, `.ifc`, `.csv`, `.json`, `.py`).
   - **Excel Uncached Formula Guard**: Detects openpyxl-written formulas (`data_only=False`) whose cached value (`data_only=True`) is `None` (preventing automatic `G=0` grader failures).
   - **IFC Express Validation**: Runs `ifcopenshell.validate(..., express_rules=True)` on BIM outputs.
   - **Placeholder & Unmodified Stub Blocker**: Rejects `TBD`/`TBA`/`TODO`/`XXX` placeholders and unmodified starter templates.
   - **Rubric Workspace-Diff Hygiene**: Flags stray temporary files or accidental edits to read-only input documents.
   - **Independent Read-Only Verifier Sub-Pass**: Dedicated read-only verifier turn (mutating MCP tools blocked via `MUTATING_MCP_RE`) with `view_image` access to visually inspect generated drawings and schedules before finalizing.

## Repository Layout

- `submission.yaml` — Target Stage 2 model declaration (`google-cloud/gemini-4-neon`)
- `serve.py` — Official TaskBridge HTTP server entrypoint
- `harness_v1.py` — Core agent loop, multimodal tooling, parallel execution, and context/cache management
- `verifier.py` — Deterministic artifact gate & independent read-only verifier
- `local_runner.py` — Cross-platform local harness runner & sandbox adapter
- `taskbridge.py` — TaskBridge client/protocol bindings
- `live_e2e_smoke.py` — End-to-end live model verification harness
- `tests/test_harness_v1.py` — Unit & regression test suite (`16/16` passing)
- `SPEC.md` — Competition specification, frozen pricing table, and engineering architecture notes

## Quick Start

```bash
pip install -r requirements.txt
pytest tests/test_harness_v1.py
```

## License

Apache License 2.0 — see [LICENSE](./LICENSE).
