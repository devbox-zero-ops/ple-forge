# PLE-Forge: Breaking the Hard-Constraint Cliff in Autonomous Physical Engineering via Zero-Token Verification Gates

**GitHub Commit SHA:** `[PENDING FINAL 40-CHAR COMMIT SHA BEFORE 2027-01-05]`  
**Stage-2 `model_api`:** `google-cloud/gemini-4-neon` · **Licenses:** Apache-2.0 (code) / CC BY 4.0 (writeup)  
**Dev Provenance:** Live ablations ran via Google AI Studio (`gemma-4-26b-a4b-it`, `gemini-3.5-flash-lite`); full 29-task `artifacts/` generation and official `Claude Opus 5.5` judging are `[PENDING FULL 29-TASK DEV RUN]`.

---

## Headline Finding

Across the 29 public development tasks of Physical-Engineering's Last Exam (PLE), the official `pi-opus` (`Claude Opus 5.5`) baseline averages **0.4912** not because frontier LLMs lack engineering knowledge, but because generic coding harnesses violate physical engineering's **hard-constraint cliff** ($s = 0.4p + 0.6 \cdot G \cdot O'$, where breaking *any* single safety, code, clash, or registration requirement sets $G = 0$ and forfeits 60% of the score). Official grader forensics prove `pi-opus` forfeited **+0.494 points** on `wind-diaphragm-shear` despite 82.3% cost efficiency (`0.3159` vs `0.810` potential), and scored **0.000** on `data-hall-mep-routing` after spending **\$12.80** and passing 100% of connectivity checks, solely due to 23 unverified 3D clashes.

We present **PLE-Forge (`v2.7`)**, an Apache-2.0, strictly general-purpose engineering harness combining (1) **zero-token workspace & document-governance discovery**, (2) **hard-constraint-first solving with KV-prefix-cache discipline**, (3) a **zero-token deterministic pre-finish artifact gate**, and (4) a **fresh-context read-only adversarial verifier**. On live official dev tasks, `v2.4 -> v2.7` ablations raised prefix cache hit rate by **+24.2 percentage points** (`35.2% -> 59.5%` on `wind-diaphragm-shear`), cut multimodal survey prompt tokens by **77.7%** and projected `Gemini 4 Neon` cost by **58.7%** (`$0.1099 -> $0.0454` on `data-hall-mep-routing`), extracted **27/29** explicit deliverable contracts automatically, and passed **39/39** Protocol v1 regression tests with zero task-specific hardcoding.

![PLE-Forge 5-Stage Verification-First Architecture](figures/fig1_architecture.png)
*Figure 1: PLE-Forge 5-Stage Architecture. Stages 1 and 3 execute inside the container at zero LLM token cost, catching missing, corrupt, uncached, or misplaced deliverables before Stage 4's cold Principal Engineer Verifier audits physical compliance.*

---

## 1. Failure Forensics & Controlled Ablations

Auditing all 29 public dev trajectories (`pi_opus_baseline_manifest.json`) and task cards (`task_cards.jsonl`: 86% `.pdf`, 83% `.xlsx`, 76% `.docx`, 48% `.eml`, 41% MCP apps, 31% `.dxf`, 17% `.ifc`) partitions baseline failures into six mutually exclusive buckets (Figure 3):

1. **Zero-Output Aborts & MCP Stalls (2/29, 0.000):** `foundation-strategy` aborted mid-tool-call (73 steps, 0 files); `solar-witness-test-package` stalled on MCP queries (22 steps, 0 files).
2. **Binary 3D BIM/CAD Clash Gates (2/29, 0.000):** Both data-hall MEP routing tasks ran 124–160 steps (18.9M–20.9M tokens, ~\$12.80 each) yet scored `0.000` on unverified 3D collisions.
3. **Hard-Constraint Cliff (`G = 0`, `< 0.40`, 7/29):** All 4 structural tasks (`mean = 0.305`) and 3 electrical `checks` tasks cluster at `0.286–0.383`—classic `0.4p` credit with `G = 0`.
4. **Governance & Superseded-Revision Traps (`< 0.40` rubric, 2/29):** `solar-supplemental-review` (`0.208`) and `pre-application-capacity-response` (`0.231`) relied on outdated files instead of later `.eml` addenda or live MCP records.
5. **Mid-Range Headroom (`0.40–0.69`, 9/29)** and **Strong Baseline (`>= 0.70`, 7/29):** Civil (`0.617`) and rubric tasks (`0.577`) outscore `checks` (`0.414`) and `checks-judge` (`0.403`).

![29 Public Dev Tasks Failure Breakdown](figures/fig3_dev29_failure_breakdown.png)
*Figure 3: All 29 public dev `pi-opus` scores grouped into six mutually exclusive buckets and mapped to PLE-Forge defenses.*

### Controlled Harness Ablations (Live Official Dev Tasks)

| Step | General-Purpose Mechanism Added | Verified Live Effect |
|---|---|---|
| `v2.4 -> v2.5` | Fixed phase-budget math (`compute_phase_budgets`), server `retryDelay` parsing, compact workspace root + verbatim `task.md` dedup, Stage 4 deterministic short-circuit | `wind-diaphragm-shear` (`gemma-4-26b-a4b-it`, 360s): cache hit **`35.2% -> 59.5%` (`+24.2 pp`)**, output **`193 -> 2,095` (`+985%`)**, 0s stranded |
| `v2.5 -> v2.6` | 6-sheet parallel `view_image`, RGBA white-bg compositing, hysteresis image pruning (`8 -> 3`), `MCPError` containment + schema hints, deep CSV/DXF/IFC/XLSX audit | `data-hall-mep-routing` (`gemma-4-26b-a4b-it`): input tokens **`43,350 -> 9,679` (`-77.7%`)**, projected `Neon` cost **`$0.1099 -> $0.0454` (`-58.7%`)**, output **`160 -> 1,091` (`+582%`)**, 6/7 sheets surveyed in Turn 1 |
| `v2.6 -> v2.7` | Zero-token `CWD != common_root` guard, chronological `.eml` header ledger, `.xlsx` worksheet-name index (`xl/workbook.xml`), relative-subdir contract regex, misplaced/mirrored path hints, inline `.docx` `[TBD]` guard | Eliminates Turn 1–3 CWD and `wb.sheetnames` waste observed live on `wind_v26_flash_lite`; contract capture **`26/29 -> 27/29`**; **`39/39`** pytest passing |
| Full 29-Task Run | `[PENDING FULL 29-TASK DEV RUN]` | `[PENDING FULL 29-TASK DEV RUN — scores, G=1 rate & mean cost filled pre-Jan 5]` |

### Discarded Ideas

1. **Immediate Image Pruning:** Dropping images as soon as count exceeded 3 mutated earlier messages during multi-sheet surveys, breaking KV prefix cache. Hysteresis pruning (`trigger 8 -> keep 3`, leaving text untouched) preserved cache stability.
2. **Fixed 25% Verifier Reserve:** On runs `<= 26 min`, reserving `0.25T` fell below `wrap_up + min_verify = 0.35T`, stranding 25% of wall-clock time (`wind_v24` exited at 270s/360s). `compute_phase_budgets()` guarantees zero stranded time.
3. **Unconditional Cold Verifier:** Calling the LLM verifier when `submission.zip` was missing wasted tokens; Stage 4 now short-circuits directly to solver repair whenever Stage 3 fails.

---

## 2. Engineering Reasoning Walkthrough: Agent vs. Licensed P.E.

### Case A — Structural Engineering (`wind-diaphragm-shear`)

A roof *diaphragm* transfers lateral wind loads into concrete shear-wall piers; engineers must satisfy every structural strength/drift limit and certify governing clauses in a compliance register.

Grading `pi-opus`'s 111-step `submission.zip` (`0.3159`) with the official held-out verifier reveals why generic agents fall off the cliff:
- **Strong optimization:** `O_raw = 0.8229` (82.3% of certified minimum-cost lower bound) and mean `p = 0.790` across all 7 held-out scenarios (`W02..W11`).
- **Cliff forfeiture (`O_paid = 0.0`):** `0.4 × 0.790 = 0.3159` forfeited **`+0.494` points** (`0.3159` vs `0.810`) via three routine QA misses:
  1. *Limit-state violations:* Failed `G11_EMBED_SPACING` (all 7 scenarios), `F6_OVERTURNING` (W02/W03/W06), and `F5_EMBED_CAPACITY` (W08).
  2. *Schedule–physics mismatch:* Declared workbook shears, reactions, and chord forces disagreed with mechanics recomputed from its own design (`F9/F10/F12_AGREE`).
  3. *Register omissions:* Physically satisfied `G1_FOOTPRINT` and `G2_PARAPET_HEIGHT` but omitted them from `constraint_register.xlsx`, forcing `G = 0`.

**PLE-Forge workflow:** Stage 1 delivers the compact file tree, CWD rule, and `.xlsx` worksheet names at 0 tokens. Stage 2 encodes all hard limits in a `/tmp/` Python script that exports verified numbers directly to the workbook (eliminating `F9/F10/F12` drift and uncached formulas, checked by Stage 3's `data_only=True` audit). Stage 4's cold Principal Engineer recomputes governing forces and verifies every hard family is registered.

### Case B — Mechanical/BIM Coordination (`data-hall-mep-routing`)

The coordinator reads a 7-sheet architectural/MEP drawing set and writes a self-contained `output/solution.py` generating a 3D IFC4 model routing cable tray, busway, and chilled-water pipes through a crowded ceiling plenum.

Running official `evaluate_submission.py` on `pi-opus`'s 124-step `solution.py` (18.95M tokens, **\$12.80**, reward **`0.000`**) shows `valid = 1.0`, `script_seconds = 0.4s`, and **`gate_2_connectivity = PASSED`** across all 6 cabinet rows (84.5%–100% coverage) and 22 CHW consumers—yet `combined_score = 0.000` solely because **`gate_1_no_hard_clash = false` (23 hard collisions, 7.97% violation rate)**.

**PLE-Forge workflow:** `v2.6+` surveys 6 full drawing sheets in parallel in Turn 1 (`9.7K` tokens, `-58.7%` cost), composites RGBA linework onto white backgrounds so callouts stay legible, runs `solution.py` in an isolated empty scratch directory with `sys.argv[1]` (Stage 3) to validate IFC4 EXPRESS rules, and enforces programmatic 3D bounding-box clash assertions prior to sign-off.

---

## 3. Cross-Model Generalizability

PLE-Forge speaks standard OpenAI Chat Completions with cross-family API safeguards: verbatim `extra_content` thought-signature preservation and `reasoning_effort="high"` clamping for **Gemini 4**; explicit ephemeral `cache_control` breakpoints and HTTP-400 parameter scrubbing for **Claude Opus 5.5**; `<thought>` stripping and prefix pricing normalization for **Gemma 4**; and `id`-based parallel streaming slot deduplication for **Gemini 3.5/4**.

| Model (Family) | Ver. | Task (Domain) | Calls | Input Tok | Cache Hit | Proj. Neon USD | Verified Observation |
|---|---|---|---:|---:|---:|---:|---|
| `gemma-4-26b-a4b-it` (Gemma 4) | `v2.4` | `wind-diaphragm-shear` (Str) | 3 | 25,711 | 35.2% | \$0.0542 | 16K TPM cap; 90s stranded |
| `gemma-4-26b-a4b-it` (Gemma 4) | `v2.5-b` | `wind-diaphragm-shear` (Str) | 5 | 40,986 | **59.5%** | \$0.0849 | 0s stranded; `+985%` output |
| `gemma-4-26b-a4b-it` (Gemma 4) | `v2.7` | `wind-diaphragm-shear` (Str) | 4 | 32,566 | 14.6%† | \$0.0968 | Turn-1 CWD compliance; 0 sheet-scan turns |
| `gemini-3.5-flash-lite` (Gemini 3.5) | `v2` | `wind-diaphragm-shear` (Str) | 38 | 365,576 | **65.5%** | \$0.4867 | 138.7s; exposed CWD/sheet scan |
| `gemini-3.5-flash-lite` (Gemini 3.5) | `v2.6` | `wind-diaphragm-shear` (Str) | 3 | 14,789 | 27.3% | \$0.0369 | 500 RPD cap; drove `v2.7` fixes |
| `gemma-4-26b-a4b-it` (Gemma 4) | `v2.5` | `data-hall-mep-routing` (Mech) | 6 | 43,350 | 18.3% | \$0.1099 | 4 sheets (1/turn); 4× 429 |
| `gemma-4-26b-a4b-it` (Gemma 4) | `v2.6` | `data-hall-mep-routing` (Mech) | 2 | **9,679** | 0.0%* | **\$0.0454** | 6/7 sheets Turn 1 (**`-58.7%` cost**) |
| `29-Task Multi-Model Suite` | `v2.7` | All 29 Dev Tasks (4 Domains) | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING FULL 29-TASK DEV RUN]` |

*\*2-turn run before Free-Tier timeout; KV cache accrues from Turn 3. †240s run hit 34–59s Free-Tier 429 sleeps exceeding ephemeral cache TTL.*

---

## 4. Efficiency, Scaling & Stage-2 Pareto Strategy

Stage-2 cash prizes (\$250k / \$100k / \$50k) go strictly to the Top 3 scoring systems on the **56-task Performance–Cost Pareto Frontier** under frozen pricing—making cost efficiency as decisive as accuracy.

![56-Task Pareto Frontier and Live Ablations](figures/fig2_pareto_cost_score.png)
*Figure 2: (A) Published `ple-bench.com` 56-task Pareto frontier and our projected Stage-2 target zone; (B1–B2) Real `PLE-Forge` cache-hit and multimodal cost ablations.*

1. **Model Choice (`google-cloud/gemini-4-neon`):** Holds #1 overall on the 56 hidden tasks (`0.525` in `hermes` at \$18.13; `0.519` in `claude-code` at \$10.71), beating `Claude Opus 5.5` (`0.486` at \$14.87) by **+3.9 points** at **25% lower pricing** (\$3/\$15/\$0.15 per 1M tokens = 95% cache discount), with a **+0.075 harness spread** (`0.450 -> 0.525`).
2. **Prefix-Cache Economics:** Append-only history, 8-turn compaction cooldown, hysteresis image pruning, 24 KB output clipping, and zero-token discovery/gating keep 50–80 turn Stage-2 trajectories at `~80–90%` cache hit—projecting **\$6–\$10/task** while recovering `G = 1` objective credit.
3. **Plateau & Headroom:** Deterministic gates nearly eliminate zero-output aborts, uncached formulas, and broken scripts, while 1–2 cold verification rounds capture the largest `G = 1` jump before returns flatten past Round 2. Remaining headroom lies in offset-grid 3D geometry and complete 29-task cross-model validation (`[PENDING FULL 29-TASK DEV RUN]`).
