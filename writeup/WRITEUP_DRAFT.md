# PLE-Forge: Breaking the Hard-Constraint Cliff in Autonomous Physical Engineering via Zero-Token Verification Gates

**GitHub Commit SHA:** `[PENDING FINAL 40-CHAR COMMIT SHA BEFORE 2027-01-05]`  
**Stage-2 `model_api`:** `google-cloud/gemini-4-neon` · **Licenses:** Apache-2.0 (code) / CC BY 4.0 (writeup)  
**Dev Provenance:** Live 4-discipline ablations ran via Google AI Studio (`gemini-4-hydrogen`, `gemma-4-26b-a4b-it`, `gemma-4-31b-it`, `gemini-3.7-flash`, `gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-3.1-flash-lite-preview`, `gemini-3-flash-preview`); full 29-task `artifacts/` generation and official `Claude Opus 5.5` judging are `[PENDING FULL 29-TASK DEV RUN]`.

---

## Headline Finding

Across the 29 public development tasks of Physical-Engineering's Last Exam (PLE), the official `pi-opus` (`Claude Opus 5.5`) baseline averages **0.4912** because generic coding harnesses violate physical engineering's **hard-constraint cliff** ($s = 0.4p + 0.6 \cdot G \cdot O'$, where breaking *any* single safety, code, clash, or registration rule sets $G = 0$ and forfeits 60% of the score). Official grader forensics prove `pi-opus` forfeited **+0.494 points** on `wind-diaphragm-shear` despite 82.3% cost efficiency (`0.3159` vs `0.810` potential), and scored **0.000** on `data-hall-mep-routing` after spending **\$12.80** and passing 100% of connectivity checks, solely due to 23 unverified 3D clashes.

We present **PLE-Forge (`v2.9`)**, an Apache-2.0, strictly general-purpose engineering harness combining (1) **zero-token workspace & document-governance discovery**, (2) **hard-constraint-first solving with KV-prefix-cache discipline, dependency-safe batching & `<thought>` history stripping**, (3) a **zero-token deterministic pre-finish artifact gate** (IFC4 STEP duplicate-ID, rule-deduplicated schema & `ifcopenshell.geom` 3D tessellation), and (4) a **fresh-context read-only adversarial verifier**. Across all four PLE disciplines, `v2.4 -> v2.9` ablations raised cache hit rate **+24.2 pp** on `wind-diaphragm-shear` (`35.2% -> 59.5%`) and **+21.9 pp** on `lv-cable-sizing` (`0.0% -> 21.9%`, `-18.7%` cost), cut MEP survey tokens **77.7%** and projected `Neon` cost **58.7%** (`\$0.1099 -> \$0.0454`), cut Civil `gemma-4-26b-a4b-it` input tokens **57.4%** (`73,876 -> 31,482`, `-31.9%` Neon cost, `+2,823%` output), and caught **7** duplicate STEP `#id`s, **39** schema violations (3 root rules), and **7/7** 3D tessellation failures pre-submission on Civil `data-center-site-model` (`0` FP on `example.ifc` and `1.000` references). All non-Docker `upstream-ple/kit` checks (`submission.yaml`, `0` secret hits across `2.44 MiB`), a live subprocess `serve.py` Protocol v1 handshake (`0.53s` listen, `http`/`write_file`/`read_file`/`exec`/`usage`/`done` + `0.00s` `cancel`), and **`48/48` pytest tests** pass cleanly.

![PLE-Forge 5-Stage Verification-First Architecture](figures/fig1_architecture.png)
*Figure 1: PLE-Forge `v2.9` 5-Stage Architecture. Zero-token Stages 1 and 3 intercept missing, corrupt, uncached, non-tessellatable, or misplaced deliverables before Stage 4's cold verifier audits physical compliance.*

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
| `v2.4->v2.5` | Fixed phase budgets, server `retryDelay`, compact workspace + `task.md` dedup, Stage 4 short-circuit | `wind-diaphragm-shear` (`gemma-4-26b`, 360s): cache **`35.2%->59.5%` (`+24.2 pp`)**, output **`193->2,095` (`+985%`)**, 0s stranded |
| `v2.5->v2.6` | 6-sheet parallel `view_image`, RGBA white-bg, hysteresis pruning (`8->3`), MCP resilience, deep CSV/DXF/IFC/XLSX audit | `data-hall-mep-routing` (`gemma-4-26b`): input **`43,350->9,679` (`-77.7%`)**, Neon cost **`\$0.1099->\$0.0454` (`-58.7%`)**, 6/7 sheets Turn 1 |
| `v2.6->v2.7` | Zero-token `CWD` guard, `.eml` ledger, `.xlsx` sheet index, relative-subdir contract regex, inline `.docx` `[TBD]` guard | Live Turn-1 sheet reuse (`Connected loads`, `Equipment`) on `lv-cable-sizing`; contract capture **`27/27`** explicit tasks (`27/29` total) |
| `v2.7->v2.8` | Zero-waste Stage 2->4 handoff, IFC4 `express_rules=False` + `IfcShapeRepresentation` gate, mirror auto-sync, PDF/DXF index | `lv-cable-sizing` (`gemma-4-26b`): **`0.0%->21.9%`** cache, **`\$0.1235->\$0.1004` (`-18.7%`)**, 0s stranded; Civil IFC caught 39 schema errors |
| `v2.8->v2.9` | IFC4 dup-`#id`, rule-dedup full-reason schema, `Depth>0` & `geom.create_shape` 3D gate; `<thought>` strip + `keep_last=2`; SSE `stream_read_timeout_sec`; dep-safe `[write_file, bash]` batching | `data-center-site-model` (`gemma-4-26b`): input **`73,876->31,482` (`-57.4%`)**, output **`101->2,952` (`+2,823%`)**, Neon **`\$0.1952->\$0.1329` (`-31.9%`)**; caught 7 dup `#id`s, 3 rules & 7/7 3D tessellation fails (`0` FP; **`48/48` pytest**) |
| 29-Task Run | `[PENDING FULL 29-TASK DEV RUN]` | `[PENDING FULL 29-TASK DEV RUN — scores, G=1 rate & mean cost pre-Jan 5]` |

### Discarded Ideas

1. **Immediate Image Pruning & Unguarded TPM Compaction:** Dropping images >3 shattered multi-sheet KV cache; compacting on rolling-window TPM-429 (`keep_last=0`) wiped Turn-1 `agent_view.json` and caused re-read loops. Hysteresis pruning (`8->3`) and `keep_last=2` fixed both.
2. **Intermediate Wrap-Up at `verify_reserve`:** Burning `tool_choice="none"` stranded 65s on `lv_v27` (`235s/300s`); `v2.8+` hands straight into Stage 4 zero-token audit/repair (0s stranded).
3. **Hard-Blocking EXPRESS WHERE-Rules & `1740s` SSE Read Timeout:** `express_rules=True` false-blocked `example.ifc` and `1.000` `pi-opus`; `read=1740s` hung 500s on half-open SSE sockets. `v2.9` gates on `express_rules=False` + dup-`#id` + `geom.create_shape` and bounded `stream_read_timeout_sec` (`240s`).

---

## 2. Engineering Reasoning Walkthrough: Agent vs. Licensed P.E.

### Case A — Structural Engineering (`wind-diaphragm-shear`)

A roof *diaphragm* transfers lateral wind loads into concrete shear-wall piers; engineers must satisfy every strength/drift limit and certify governing clauses in a compliance register.

Grading `pi-opus`'s 111-step `submission.zip` (`0.3159`) with the official verifier reveals why generic agents fall off the cliff:
- **Strong optimization:** `O_raw = 0.8229` (82.3% of certified minimum-cost bound) and mean `p = 0.790` across all 7 scenarios (`W02..W11`).
- **Cliff forfeiture (`O_paid = 0.0`):** `0.4 × 0.790 = 0.3159` forfeited **`+0.494` points** (`0.3159` vs `0.810`) via three QA misses: (1) failed `G11_EMBED_SPACING`, `F6_OVERTURNING` (W02/W03/W06), and `F5_EMBED_CAPACITY` (W08); (2) declared workbook shears/reactions disagreed with recomputed mechanics (`F9/F10/F12_AGREE`); and (3) physically satisfied `G1_FOOTPRINT`/`G2_PARAPET_HEIGHT` were omitted from `constraint_register.xlsx`, forcing `G = 0`.

**PLE-Forge workflow:** Stage 1 delivers file tree, CWD rule, and `.xlsx` sheet names at 0 tokens. Stage 2 encodes all hard limits in one consolidated `/tmp/` script exporting verified values directly (checked by Stage 3's `data_only=True` audit). Stage 4's cold Principal Engineer recomputes governing forces and checks register completeness.

### Case B — Mechanical & Civil BIM (`data-hall-mep-routing` & `data-center-site-model`)

On `data-hall-mep-routing`, official `evaluate_submission.py` on `pi-opus`'s 124-step `solution.py` (18.95M tokens, **\$12.80**, reward **`0.000`**) shows `valid = 1.0` and **`gate_2_connectivity = PASSED`** across all 6 cabinet rows and 22 CHW consumers—yet `combined_score = 0.000` solely from **`gate_1_no_hard_clash = false` (23 clashes, 7.97%)**. On Civil `data-center-site-model`, official `evaluate.py` on our 4-call `v2.8` draft returned `0.000` (`EXTRACTION_FAILED: no tessellatable Body: Unexpected topology`) due to raw `IfcAxis2Placement3D` placements and duplicate `#100..#700` STEP IDs hidden behind truncated `GlobalId` caret output.

**PLE-Forge `v2.9` workflow:** Surveys 6 drawing sheets in parallel Turn 1 (`9.7K` tokens, `-58.7%` cost), executes same-turn `[write_file, bash]` sequentially race-free, tests `.py` scripts in an isolated scratch directory, and enforces zero-token IFC4 dup-`#id`, rule-deduplicated schema, and `geom.create_shape` 3D tessellation gates before sign-off.

---

## 3. Cross-Model Generalizability & Pre-Submission Verification

PLE-Forge speaks OpenAI Chat Completions with cross-family safeguards: `extra_content` preservation and `reasoning_effort="high"` clamping (**Gemini 4**); ephemeral `cache_control` breakpoints and HTTP-400 scrubbing (**Claude Opus 5.5**); multi-turn `<thought>` stripping and prefix pricing normalization (**Gemma 4**); and `id`-based streaming slot dedup (**Gemini 3/3.5/4**). Live subprocess `serve.py` Protocol v1 tests verified `kit/protocol.py` compliance across `task`, `http` (MCP), `write_file`, `read_file`, `exec`, `usage`, `done`, and `cancel` (`0.00s` < `10s`), with `0` `KEY_RE` secret hits and `0` tracked files in `data/hf_meta/`.

| Model (Family) | Ver. | Task (Domain) | Calls | Input Tok | Cache Hit | Proj. Neon USD | Verified Observation |
|---|---|---|---:|---:|---:|---:|---|
| `gemma-4-26b-a4b-it` | `v2.4` | `wind-diaphragm-shear` (Str) | 3 | 25,711 | 35.2% | \$0.0542 | 16K TPM; 90s stranded |
| `gemma-4-26b-a4b-it` | `v2.5-b` | `wind-diaphragm-shear` (Str) | 5 | 40,986 | **59.5%** | \$0.0849 | 0s stranded; `+985%` out |
| `gemini-3.5-flash-lite` | `v2` | `wind-diaphragm-shear` (Str) | 38 | 365,576 | **65.5%** | \$0.4867 | 138.7s; drove `v2.7` fixes |
| `gemma-4-26b-a4b-it` | `v2.5` | `data-hall-mep-routing` (Mech) | 6 | 43,350 | 18.3% | \$0.1099 | 4 sheets (1/turn); 4× 429 |
| `gemma-4-26b-a4b-it` | `v2.6` | `data-hall-mep-routing` (Mech) | 2 | **9,679** | 0.0%* | **\$0.0454** | 6/7 sheets Turn 1 (`-58.7%`) |
| `gemma-4-26b-a4b-it` | `v2.8` | `lv-cable-sizing` (Elec) | 4 | 40,040 | **21.9%** | **\$0.1004** | `-18.7%` vs `v2.7`, 0s stranded |
| `gemini-3-flash-preview` | `v2.8` | `data-center-site-model` (Civ) | 4 | 50,994 | **28.0%** | \$0.3976 | `11.2KB` IFC (`0.000`); drove `v2.9` |
| `gemini-4-hydrogen` | `v2.8` | `data-center-site-model` (Civ) | 5 | 62,823 | **26.3%** | \$0.2265 | Sponsored (`\$0.1132` H2); 20 RPD |
| `gemma-4-26b-a4b-it` | `v2.9-pre` | `data-center-site-model` (Civ) | 5 | 73,876 | 13.3% | \$0.1952 | Raw `<thought>` (`14.8K`/call) |
| `gemma-4-26b-a4b-it` | `v2.9` | `data-center-site-model` (Civ) | 5 | **31,482** | 6.5%† | **\$0.1329** | **`-57.4%` in, `+2,823%` out, `-31.9%` USD** |
| `29-Task Suite` | `v2.9` | All 29 Dev Tasks | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING FULL 29-TASK DEV RUN]` |

*\*1–2 turn runs; †503/TPM waits exceeded cache TTL (2-call clean run hit **45.4%** cache at `4,474` in/call). Native graders verified locally on Electrical (`lv-cable-sizing`: `0.000` empty, `0.6797`/`0.907` `pi-opus`) and Civil (`data-center-site-model`: `0.000` starter/4-call draft, `1.000` `pi-opus`; unthrottled live solve pending reset/paid quota).*

---

## 4. Efficiency, Scaling & Stage-2 Pareto Strategy

Stage-2 prizes (\$250k / \$100k / \$50k) go strictly to the Top 3 scoring systems on the **56-task Performance–Cost Pareto Frontier** under frozen pricing—making cost efficiency as decisive as accuracy.

![56-Task Pareto Frontier and Live Ablations](figures/fig2_pareto_cost_score.png)
*Figure 2: (A) Published `ple-bench.com` 56-task Pareto frontier and Stage-2 target zone; (B1–B2) Real `PLE-Forge` cache-hit and cross-discipline cost/token ablations (`v2.4 -> v2.9`).*

1. **Model Choice (`google-cloud/gemini-4-neon`):** Leads all 56 hidden tasks (`0.525` in `hermes` at \$18.13; `0.519` in `claude-code` at \$10.71), beating `Claude Opus 5.5` (`0.486` at \$14.87) by **+3.9 points** at **25% lower pricing** (\$3/\$15/\$0.15 per 1M = 95% cache discount), with **+0.075 harness spread** (`0.450 -> 0.525`).
2. **Prefix-Cache Economics:** Append-only history, 8-turn compaction cooldown (`keep_last=2`), hysteresis image pruning, multi-turn `<thought>` stripping, 24 KB clipping, and zero-token discovery/gating keep 50–80 turn Stage-2 trajectories at `~80–90%` cache hit—projecting **\$6–\$10/task** while recovering `G = 1`.
3. **Plateau & Headroom:** Deterministic gates curb zero-output aborts, uncached formulas, mirror-path misses, duplicate STEP IDs, and broken IFC/scripts; 1–2 cold verification rounds capture the main `G = 1` jump before diminishing returns. Remaining headroom lies in offset-grid 3D geometry and full 29-task cross-model validation (`[PENDING FULL 29-TASK DEV RUN]`).
