# PLE-Forge

**Verification-First Autonomous Agent Harness for Physical-Engineering's Last Exam (PLE)**

PLE-Forge is an open-source (Apache-2.0) multi-stage engineering agent harness designed for the Kaggle × Google [Physical-Engineering's Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam) benchmark across civil, structural, mechanical, and electrical engineering deliverables.

## Core Architecture (`v2.15`)

1. **Contract-First Engineering Planner & Zero-Token Workspace Probe**:
   - Deterministic `discover_workspace` probes files with symlink-realpath deduplication (`/workspace`, `/filesystem`, `/app/files`, `/app`), common-root compaction + explicit `CWD != common_root` guard, verbatim `task.md` deduplication, chronological `.eml` correspondence header ledger (`Date`/`From`/`Subject`), zero-token `.xlsx` worksheet-name index (`xl/workbook.xml`), PDF page-count annotation, `.dxf` layer/entity index, **`v2.14` live `ifcopenshell` runtime API introspection** (version + exact live signatures of core `ifcopenshell.api` entrypoints + PascalCase `model.create_entity` & unit-consistency guidance at 0 tokens whenever installed), and connected MCP server inventory before Turn 1.
   - `extract_deliverable_contract` captures **`29/29` public dev-task deliverable contracts** (`27` explicit file targets including bare & relative-subdirectory paths + **`v2.15` `2` directory-level `required_dirs` contracts** via general `save/write ... under output/` phrasing, with `0` missed tasks and `0` spurious paths) while distinguishing explicitly optional or CLI-default side files (`optional_files`).
2. **Multimodal Inspection, MCP Resilience, Cache Discipline & Dependency-Safe Batching**:
   - High-resolution `view_image` tool (1600px full-sheet overview / 2000px normalized `[x0, y0, x1, y1]` zoom crop, RGBA white-background compositing, PNG/JPG/PDF rasterization) with hysteresis image pruning (`IMAGE_PRUNE_TRIGGER=8` → `MAX_LIVE_IMAGES=3`, decoupled from text truncation) so multi-sheet drawing surveys preserve KV prefix cache.
   - Multi-turn `<thought>...</thought>` history stripping for open-weight thinking models (`Gemma 4`, preserving `extra_content` thought signatures for Gemini 4 and Claude thinking blocks, plus `v2.11` `skip_thought_signature_validator` cross-model Gemini fallback) and `keep_last=2` compaction protection (preventing Turn-1 file-read loss under TPM compaction).
   - Dual-mode Streamable-HTTP MCP hub (`direct` vs paginated `catalog` with `server`/`offset`/`limit` & OR-fallback), parallel startup retries, session-expired auto-reinitialization, transient 5xx retry for read-only calls, `-32602` schema hints, and full `MCPError` containment.
   - Dependency-safe bounded parallel execution (pure read-only batches run 6-way parallel via `asyncio.gather`; batches containing mutating tools like `[write_file, bash]` execute sequentially in exact order to prevent file-write races), bounded per-chunk `stream_read_timeout_sec` SSE stall recovery (`240s` Stage-2 default), Gemini parallel streaming slot deduplication, mid-stream error recovery, `finish_reason="length"` continuation, server-aware `Retry-After` backoff, and zero-waste Stage 2→4 handoff.
3. **Deterministic Pre-Finish Artifact Gate (`verifier.py`)**:
   - Deep recursive ZIP, standalone, and (**`v2.15`**) **directory-level (`required_dirs`)** integrity checks (with misplaced-file relocation hints) across `.xlsx`, `.docx`, `.pdf`, `.dxf`, `.ifc`, `.csv`, `.json`, `.md`, and `.py`:
     - **CSV**: header/ragged-column checks, `NaN`/`Inf`, Excel error tokens, placeholders, plus **`v2.14` uniform-constant numeric placeholder column audit** (with geo/ID metadata filtering and full container warning parity, standalone and inside ZIP).
     - **DXF**: `ezdxf` `doc.audit()`, entity/layer counts, `TEXT`/`MTEXT` placeholder checks, finite coordinate validation, plus **`v2.14` minimal text-only stub DXF guard** (forwarded out of ZIP archives).
     - **Excel**: uncached formula guard (`data_only=True` vs `data_only=False`), **`v2.14`–`v2.15` safe single-sheet & cross-sheet (`Sheet!Cell`, `'Sheet Name'!Range`) cached-formula recomputation audit** without `eval()`, error tokens, `NaN`/`Inf`, placeholder checks, **`v2.14` multi-sheet header-only (0-data-row) worksheet audit**, **`v2.15` multi-row title/legend table-header locator** (exact column names & row counts below cover/key blocks), plus **`v2.13` template-sheet integrity & uniform-constant placeholder audit**.
     - **Markdown, JSON, PDF & DOCX (`v2.15`)**: strict RFC-8259 `.json` audit (rejects `NaN`/`Infinity`, empty `{}`/`[]`, and placeholder values); `.md` audit (non-empty check, strict fenced ` ```json ` block validation, outside-fence template placeholder guard); full `pymupdf`/`pypdf` `.pdf` page-count parity (standalone, inside ZIP, and container script); and `.docx` body **plus `word/header*.xml`/`footer*.xml`** placeholder checks.
     - **IFC4 BIM**: STEP duplicate `#id` guard, `IfcProject`/`IfcProduct`/`IfcShapeRepresentation` presence, finite `IfcCartesianPoint` coordinates, positive `IfcExtrudedAreaSolid.Depth`, rule-deduplicated non-truncated `ifcopenshell.validate(..., express_rules=False)` schema gate (**`v2.15`** collapses multi-kilobyte EXPRESS `<select IfcValue>` union dumps to preserve the exact offending instance and invalid value), `ifcopenshell.geom.create_shape` 3D Body tessellation gate, **`v2.12`–`v2.13` single-pass IFC4 spatial geometry + cross-category 2D/3D clash audit**, plus **`v2.14` uncontained orphan `IfcElement`, 1000× mm/m unit-scale mismatch, and collapsed `<10mm` MEP flow-segment guards** (zero false alarms across all clean reference/starter files).
     - **Isolated `.py` Deliverable Scratch Execution**: runs `[python, script, tmp_out]` in an empty scratch directory, verifying `sys.argv[1]` output creation, auditing the generated artifact, and (**`v2.14`**) preserving the exact offending user-script line with dynamic `ifcopenshell.api` callable/PascalCase runtime diagnostics instead of raw caret-truncated stderr tails.
   - **Placeholder & Unmodified Stub Blocker**, **Inline `.docx` Template Marker Guard (`[TBD]`/`[INSERT ...]`/`{{...}}`)**, **Zero-Token Double-Prefix Mirror Auto-Sync (`/filesystem/filesystem/...` → `/filesystem/...`)**, **Misplaced Deliverable Path Recovery Hints**, and **Rubric Workspace-Diff Hygiene**.
   - **Independent Read-Only Verifier Sub-Pass, Stage-4 Repair Runway & Mutation Guard (`v2.12`–`v2.14`)**: Deterministic-audit short-circuit on missing/corrupt deliverables; otherwise dedicated read-only verifier turn bounded by `compute_verifier_until_sec()` (50/50 split + `max_turns=10` cap so repair runway is never starved), with zero-token ZIP-member & XLSX-sheet inventory forwarded in the audit summary, `view_image`, read-only MCP via `MUTATING_MCP_RE`, and **`v2.14` post-`bash` deliverable fingerprint re-audit** (blocking read-only verifiers from silently mutating/corrupting deliverables and returning a stale `PASS`).

## Pre-Submission Verification Status

- Official `upstream-ple/kit` non-Docker checks: `submission.yaml` (`google-cloud/gemini-4-neon`) **PASS**, `KEY_RE` secret scan (`0` hits), `0` LFS pointers/submodules/CRLF scripts, `git ls-files data/hf_meta` **EMPTY** (`0` files).
- Live 4-discipline graded benchmark & `v2.15` `--dry-run` (`scripts/batch_dev_eval.py` via real `serve.py` Protocol v1 WebSocket): **`4/4` `kit.artifacts` export & replay validation PASS (`0` errors)**, peak live KV prefix cache hit **`87.1%`**, **`29/29`** dev-task deliverable contract recall (`0` false-positive `ERROR`s across all 66 starter files & 30 upstream reference artifacts), official native Windows graders live-verified (`wind-diaphragm-shear` `parse_ok=True`, `register.precision=1.0`, `O_raw=1.0`; `data-center-site-model` `extraction_gate` `7/7` + `1_schema` `0` errors).
- Unit & end-to-end Protocol v1 regression suite: **`65/65` pytest passing**.

## Repository Layout

- `submission.yaml` — Target Stage 2 model declaration (`google-cloud/gemini-4-neon`)
- `serve.py` — Official TaskBridge HTTP/WebSocket v1 server entrypoint
- `harness_v1.py` — Core agent loop, multimodal tooling, resilient MCP hub, dependency-safe execution, and context/cache management
- `verifier.py` — Deterministic artifact gate (including IFC4 3D tessellation, spatial geometry/clash audit, template-sheet integrity & schema dedup), deliverable contract parser, and frozen competition pricing
- `local_runner.py` — Cross-platform local Protocol v1 WebSocket runner & Windows sandbox adapter
- `eval_dev_task.py` — General-purpose local dev-task evaluator with Dockerfile `COPY`/`WORKDIR`/`ln -s` staging & Pareto telemetry
- `scripts/batch_dev_eval.py` — 4-discipline Protocol v1 batch evaluator with official native graders & `kit.artifacts` validation
- `taskbridge.py` — Official PLE TaskBridge Protocol v1 client/server bindings
- `live_e2e_smoke.py` — End-to-end live model smoke test
- `tests/test_harness_v1.py` — Unit & live subprocess Protocol v1 regression test suite (`65/65` passing)
- `writeup/` — Stage-1 Kaggle Writeup draft (`WRITEUP_DRAFT.md`) and 300-DPI automated figure generator (`generate_figures.py`)
- `SPEC.md` — Competition specification, frozen pricing table, and engineering architecture notes

## Quick Start

```bash
pip install -r requirements.txt
pytest tests/test_harness_v1.py
```

## License

Apache License 2.0 — see [LICENSE](./LICENSE).
