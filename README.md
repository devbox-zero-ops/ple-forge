# PLE-Forge

**Verification-First Autonomous Agent Harness for Physical-Engineering's Last Exam (PLE)**

PLE-Forge is an open-source (Apache-2.0) multi-stage engineering agent harness designed for the Kaggle × Google [Physical-Engineering's Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam) benchmark across civil, structural, mechanical, and electrical engineering deliverables.

## Core Architecture (`v2.7`)

1. **Contract-First Engineering Planner & Zero-Token Workspace Probe**:
   - Deterministic `discover_workspace` probes files with symlink-realpath deduplication (`/workspace`, `/filesystem`, `/app/files`, `/app`), common-root compaction + explicit `CWD != common_root` guard, verbatim `task.md` deduplication, chronological `.eml` correspondence header ledger (`Date`/`From`/`Subject`), zero-token `.xlsx` worksheet-name index (`xl/workbook.xml`), and connected MCP server inventory before Turn 1.
   - `extract_deliverable_contract` distinguishes mandatory deliverables (including bare & relative-subdirectory paths named after `saved as ...` / `filed as ...` / `named ...`, capturing `27/29` explicit dev-task targets) from explicitly optional or CLI-default side files (`optional_files`).
2. **Multimodal Inspection, MCP Resilience & Bounded Parallel Tooling**:
   - High-resolution `view_image` tool (1600px full-sheet overview / 2000px normalized `[x0, y0, x1, y1]` zoom crop, RGBA white-background compositing, PNG/JPG/PDF rasterization) with hysteresis image pruning (`IMAGE_PRUNE_TRIGGER=8` → `MAX_LIVE_IMAGES=3`, decoupled from text truncation) so multi-sheet drawing surveys preserve KV prefix cache.
   - Dual-mode Streamable-HTTP MCP hub (`direct` vs paginated `catalog` with `server`/`offset`/`limit` & OR-fallback), parallel startup retries, session-expired auto-reinitialization, transient 5xx retry for read-only calls, `-32602` schema hints, and full `MCPError` containment.
   - Bounded 6-way parallel tool execution (`asyncio.gather`), Gemini parallel streaming slot deduplication, mid-stream error & premature-EOS recovery, `finish_reason="length"` continuation, server-aware `Retry-After` backoff, and graceful phase wrap-up fall-through.
3. **Deterministic Pre-Finish Artifact Gate (`verifier.py`)**:
   - Deep recursive ZIP and standalone integrity checks across `.xlsx`, `.docx`, `.pdf`, `.dxf`, `.ifc`, `.csv`, `.json`, and `.py`:
     - **CSV**: header/ragged-column checks, `NaN`/`Inf`, Excel error tokens, and placeholders (standalone and inside ZIP).
     - **DXF**: `ezdxf` `doc.audit()`, entity/layer counts, `TEXT`/`MTEXT` placeholder checks, and finite coordinate validation.
     - **Excel**: uncached formula guard (`data_only=True` vs `data_only=False`), error tokens, `NaN`/`Inf`, and placeholder checks.
     - **IFC4 BIM**: `IfcProject`/`IfcProduct` presence, finite `IfcCartesianPoint` coordinates, and `ifcopenshell.validate(..., express_rules=True)`.
     - **Isolated `.py` Deliverable Scratch Execution**: runs `[python, script, tmp_out]` in an empty scratch directory, verifying `sys.argv[1]` output creation and auditing the generated artifact.
   - **Placeholder & Unmodified Stub Blocker**, **Inline `.docx` Template Marker Guard (`[TBD]`/`[INSERT ...]`/`{{...}}`)**, **Misplaced/Mirrored Deliverable Path Recovery Hint** (e.g., `/filesystem/filesystem/...` vs `/filesystem/...`), and **Rubric Workspace-Diff Hygiene**.
   - **Independent Read-Only Verifier Sub-Pass**: Deterministic-audit short-circuit on missing/corrupt deliverables; otherwise dedicated read-only verifier turn (with zero-token ZIP-member & XLSX-sheet inventory forwarded in the audit summary, `view_image`, and read-only MCP via `MUTATING_MCP_RE`).

## Repository Layout

- `submission.yaml` — Target Stage 2 model declaration (`google-cloud/gemini-4-neon`)
- `serve.py` — Official TaskBridge HTTP/WebSocket v1 server entrypoint
- `harness_v1.py` — Core agent loop, multimodal tooling, resilient MCP hub, parallel execution, and context/cache management
- `verifier.py` — Deterministic artifact gate, deliverable contract parser, and frozen competition pricing
- `local_runner.py` — Cross-platform local Protocol v1 WebSocket runner & Windows sandbox adapter
- `eval_dev_task.py` — General-purpose local dev-task evaluator with Dockerfile `COPY`/`WORKDIR`/`ln -s` staging & Pareto telemetry
- `taskbridge.py` — Official PLE TaskBridge Protocol v1 client/server bindings
- `live_e2e_smoke.py` — End-to-end live model smoke test
- `tests/test_harness_v1.py` — Unit & Protocol v1 regression test suite (`39/39` passing)
- `writeup/` — Stage-1 Kaggle Writeup draft (`WRITEUP_DRAFT.md`) and 300-DPI automated figure generator (`generate_figures.py`)
- `SPEC.md` — Competition specification, frozen pricing table, and engineering architecture notes

## Quick Start

```bash
pip install -r requirements.txt
pytest tests/test_harness_v1.py
```

## License

Apache License 2.0 — see [LICENSE](./LICENSE).
