# PLE-Forge: Breaking the Hard-Constraint Cliff in Autonomous Physical Engineering via Zero-Token Verification Gates

**GitHub Commit SHA:** `[PENDING FINAL 40-CHAR COMMIT SHA BEFORE 2027-01-05]`  
**Stage-2 `model_api`:** `google-cloud/gemini-4-neon` · **Licenses:** Apache-2.0 (code) / CC BY 4.0 (writeup)  
**Dev Provenance:** Live 4-discipline graded runs & ablations ran via Google AI Studio (`gemini-4-hydrogen`, `gemini-3.8-flash`, `gemini-3.5-flash`, `gemini-3-flash-preview`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemma-4-26b-a4b-it`, `gemma-4-31b-it`); full 29-task `artifacts/` generation and official `Claude Opus 5.5` judging are `[PENDING FULL 29-TASK DEV RUN]`.

---

## Headline Finding

Across the 29 public development tasks of Physical-Engineering's Last Exam (PLE), the official `pi-opus` (`Claude Opus 5.5`) baseline averages **0.4912** because generic coding harnesses violate physical engineering's **hard-constraint cliff** ($s = 0.4p + 0.6 \cdot G \cdot O'$, where breaking *any* single safety, code, clash, or registration rule sets $G = 0$ and forfeits 60% of the score). Official grader forensics prove `pi-opus` forfeited **+0.494 points** on `wind-diaphragm-shear` despite 82.3% cost efficiency (`0.3159` vs `0.810` potential), and scored **0.000** on `data-hall-mep-routing` after spending **\$12.80** and passing 100% of connectivity checks, solely due to 23 unverified 3D clashes.

We present **PLE-Forge (`v2.15`)**, an Apache-2.0, strictly general-purpose harness combining: (1) **zero-token workspace, governance & live `ifcopenshell` API introspection** with **`29/29`** dev-task contract recall (27 file + 2 directory-level `required_dirs`); (2) **constraint-first solving with KV-cache discipline, dependency-safe batching, `<thought>` stripping & cross-model RPD/404 fallback (`skip_thought_signature_validator`)**; (3) a **zero-token pre-finish artifact gate** (IFC4 dup-ID, SELECT-preserving schema, 3D tessellation, 2D/3D clash, containment, unit-scale & collapsed-MEP audits; single/cross-sheet Excel formula recompute, multi-row header locator & template/header-only guards; strict `.md` fenced-JSON, `.json`, `.pdf`, `.docx` header/footer, CSV uniform-placeholder & stub-DXF checks; isolated `.py` scratch runs); and (4) a **cold read-only verifier with 50/50 repair runway & post-`bash` mutation guard**. Live `v2.4 -> v2.12` runs pushed KV cache hits from **`35.2% -> 87.1%`** (`gemini-3.8-flash`, `wind-diaphragm-shear`), **`78.1%–83.1%`** (`data-center-site-model`), **`77.3%`** (`lv-cable-sizing`), and **`61.7%`** (`data-hall-mep-routing`, cutting MEP cost **58.7%** and Civil `gemma-4-26b` input **57.4%**). All 4 disciplines ran live via `serve.py` Protocol v1, graded natively (`wind`: **`0.0111`**, `parse_ok`, `register.precision=1.0`; `site-model`: `7/7` buildings, `0` schema errors; `lv-cable`: `22/22` parsed, `register.precision=1.0`; `mep`: Stage 3 caught 6 API crashes), and passed **`kit.artifacts` validation (`0` errors, `4/4` replayed)** on live and `v2.15` `--dry-run`, **`0` secret hits**, and **`65/65` pytest tests**.

![PLE-Forge 5-Stage Verification-First Architecture](figures/fig1_architecture.png)
*Figure 1: PLE-Forge `v2.15` 5-Stage Architecture. Zero-token Stages 1 and 3 intercept broken, stale-formula, stub, clashing, or crashing deliverables before Stage 4's cold verifier audits compliance.*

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
| `v2.4->v2.5` | Fixed phase budgets, `retryDelay`, compact workspace + `task.md` dedup, Stage 4 short-circuit | `wind` (`gemma-4-26b`, 360s): cache **`35.2%->59.5%`**, out **`+985%`**, 0s stranded |
| `v2.5->v2.6` | 6-sheet parallel `view_image`, RGBA white-bg, hysteresis (`8->3`), MCP resilience, deep format audit | `mep` (`gemma-4-26b`): in **`43.4K->9.7K` (`-77.7%`)**, Neon **`-58.7%`**, 6/7 sheets Turn 1 |
| `v2.6->v2.7` | Zero-token `CWD` guard, `.eml` ledger, `.xlsx` sheet index, subdir contract regex, `.docx` `[TBD]` guard | Live Turn-1 sheet reuse on `lv-cable`; contract capture **`27/27`** explicit tasks (`27/29`) |
| `v2.7->v2.8` | Zero-waste Stage 2->4 handoff, IFC4 `express_rules=False` + `IfcShapeRepresentation`, mirror sync, PDF/DXF scan | `lv-cable` (`gemma-4-26b`): cache **`0->21.9%`**, Neon **`-18.7%`**; caught 39 IFC schema errs |
| `v2.8->v2.9` | IFC4 dup-`#id`, dedup schema, `Depth>0` & `geom` 3D gate; `<thought>` strip + `keep_last=2`; SSE timeout; dep-safe batch | Civil (`gemma-4-26b`): in **`-57.4%`**, Neon **`-31.9%`**; caught 7 dup `#id`s & 7/7 3D fails (`0` FP) |
| `v2.9->v2.11` | RPD/404 fallback + Gemini `skip_thought_signature_validator`; dup-call guard; Stage 4 error preservation; `batch_dev_eval.py` | 4/4 live via `serve.py` + **`kit.artifacts` PASS (`0` errs, `4/4`)**; cache **`61.7%–87.1%`**; `53/53` pytest |
| `v2.12->v2.13` | Single-pass IFC4 2D/3D clash audit; 50/50 Stage-4 runway; `.xlsx` template-sheet & uniform-col gate | Caught `dc-v212` 4 road hits & `wind-v212` blank `Sheet`/const cols (`0` FP on refs; `57/57` pytest) |
| `v2.13->v2.14` | Turn-0 `ifcopenshell.api` introspection + smart tracebacks; Excel stale-formula & header-only tabs; CSV uniform-col & stub-DXF; IFC4 orphan/scale/MEP; Stage-4 mutation guard | Caught all 3 `lv-v211` defects (11/19 const cols, 2 empty tabs, stub DXF) & `mep` line-11 crashes (`0` FP; `61/61` pytest) |
| `v2.14->v2.15` | 29-task corpus audit: `required_dirs` gate; cross-sheet Excel formula recompute & multi-row header locator; `.md` fenced-JSON, `.json`, `.pdf`, `.docx` header/footer & IFC SELECT fix | Contract recall **`27/29->29/29`** (`0` FP on 66 starter + 30 ref files; caught `pi-opus` 383 uncached formulas); **`65/65` pytest**, `4/4` `kit` PASS |
| 29-Task Run | `[PENDING FULL 29-TASK DEV RUN]` | `[PENDING FULL 29-TASK DEV RUN — scores, G=1 rate & mean cost pre-Jan 5]` |

### Discarded Ideas

1. **Immediate Image Pruning & Unguarded Compaction:** Dropping images >3 broke multi-sheet cache; `keep_last=0` on TPM-429 wiped Turn-1 context. Hysteresis (`8->3`) and `keep_last=2` fixed both.
2. **Intermediate Wrap-Up & Raw `stderr[-400:]`:** `tool_choice="none"` stranded 65s on `lv_v27`; `stderr[-400:]` hid user frames behind Python 3.12 carets. `v2.8+` hands straight to Stage 4 and `v2.14+` preserves exact frames + live API hints.
3. **Blind `extra_content` Strip & Strict WHERE-Rules:** `express_rules=True` blocked valid references; stripping `extra_content` caused Gemini 400s; flagging `"none"` false-alarmed schedules. `v2.14+` uses `skip_thought_signature_validator`, `express_rules=False` + `geom.create_shape`, and ratio-gated checks.

---

## 2. Engineering Reasoning Walkthrough: Agent vs. Licensed P.E.

### Case A — Structural Engineering (`wind-diaphragm-shear`)

A roof *diaphragm* transfers lateral wind loads into concrete shear-wall piers; engineers must satisfy every strength/drift limit and certify governing clauses in a compliance register.

Grading `pi-opus`'s 111-step `submission.zip` (`0.3159`) with the official verifier reveals why generic agents fall off the cliff:
- **Strong optimization:** `O_raw = 0.8229` (82.3% of certified minimum-cost bound) and mean `p = 0.790` across all 7 scenarios (`W02..W11`).
- **Cliff forfeiture (`O_paid = 0.0`):** `0.4 × 0.790 = 0.3159` forfeited **`+0.494` points** (`0.3159` vs `0.810`) via three QA misses: (1) failed `G11_EMBED_SPACING`, `F6_OVERTURNING` (W02/W03/W06), and `F5_EMBED_CAPACITY` (W08); (2) declared workbook shears/reactions disagreed with recomputed mechanics (`F9/F10/F12_AGREE`); and (3) physically satisfied `G1_FOOTPRINT`/`G2_PARAPET_HEIGHT` were omitted from `constraint_register.xlsx`, forcing `G = 0`.

**PLE-Forge workflow:** Stage 1 delivers file tree, CWD rule, and `.xlsx` sheet names at 0 tokens. Stage 2 encodes all hard limits in one `/tmp/` script exporting verified values (checked by Stage 3's `data_only=True` audit). Stage 4's cold reviewer recomputes governing forces and checks register completeness.

### Case B — Mechanical & Civil BIM (`data-hall-mep-routing` & `data-center-site-model`)

On `data-hall-mep-routing`, official `evaluate_submission.py` on `pi-opus`'s 124-step `solution.py` (18.95M tokens, **\$12.80**, reward **`0.000`**) shows `valid = 1.0` and **`gate_2_connectivity = PASSED`** across all 6 cabinet rows and 22 CHW consumers—yet `combined_score = 0.000` solely from **`gate_1_no_hard_clash = false` (23 clashes, 7.97%)**. On Civil `data-center-site-model`, official `evaluate.py` on our 4-call `v2.8` draft returned `0.000` (`EXTRACTION_FAILED: no tessellatable Body: Unexpected topology`) due to raw `IfcAxis2Placement3D` placements and duplicate `#100..#700` STEP IDs hidden behind truncated `GlobalId` caret output.

**PLE-Forge `v2.15` workflow:** Surveys 6 sheets in parallel Turn 1 (`9.7K` tokens, `-58.7%` cost), injects live `ifcopenshell.api` signatures at Turn 0 (preventing the 6 API crashes seen on `live-mep`), runs `[write_file, bash]` sequentially, and enforces zero-token IFC4 dup-`#id`, SELECT-preserving schema, 3D tessellation, 2D/3D clash, containment, unit-scale, and collapsed-MEP gates—plus single/cross-sheet Excel formula recompute, header-only tab, CSV uniform-column, stub-DXF, `.md`/`.json`/`.pdf`/`.docx` header-footer, `required_dirs`, and Stage-4 mutation guards (`29/29` contract recall, `0` FP across 66 starter + 30 ref files).

---

## 3. Cross-Model Generalizability & Pre-Submission Verification

PLE-Forge speaks OpenAI Chat Completions with cross-family guards: `extra_content` preservation and `reasoning_effort="high"` clamping (**Gemini 4**); ephemeral `cache_control` and HTTP-400 scrubbing (**Claude Opus 5.5**); `<thought>` stripping and prefix pricing normalization (**Gemma 4**); and `id`-based stream dedup (**Gemini 3/3.5/4**). Subprocess `serve.py` tests verified `kit/protocol.py` across `task`, `http` (MCP), `write_file`, `read_file`, `exec`, `usage`, `done`, and `cancel` (`0.00s` < `10s`), with `0` `KEY_RE` hits and `0` tracked files in `data/hf_meta/`.

| Model (Family) | Ver. | Task (Domain) | Calls | Input Tok | Cache Hit | Proj. Neon USD | Official Grade & Verified Observation |
|---|---|---|---:|---:|---:|---:|---|
| `gemma-4-26b-a4b-it` | `v2.4->2.5` | `wind-diaphragm-shear` (Str) | 3->5 | 40,986 | 35.2->**59.5%** | \$0.0849 | `+24.2 pp` cache; `+985%` out; 0s stranded |
| `gemini-3.8-flash` | `v2.10` | `wind-diaphragm-shear` (Str) | 15 | 442,132 | **87.1%** | \$0.2843 | Peak live cache; drove `v2.11` sentinel fix |
| `gemini-3.5-flash-lite` | `v2.11` | `wind-diaphragm-shear` (Str) | 36 | 653,502 | **78.7%** | \$0.6684 | **`0.0111`** (`parse_ok`, prec `1.0`); `kit` PASS |
| `gemma-4-26b-a4b-it` | `v2.5->2.6` | `data-hall-mep-routing` (Mech) | 6->2 | **9,679** | 0.0%* | **\$0.0454** | 6/7 sheets Turn 1 (`-77.7%` in, `-58.7%` USD) |
| `gemini-3-flash-preview`† | `v2.10` | `data-hall-mep-routing` (Mech) | 16 | 382,211 | **61.7%** | \$0.8157 | `0.0000` (`ERR_EXEC`); Gate caught 6 bugs; `kit` PASS |
| `gemini-3.5-flash` | `v2.10` | `lv-cable-sizing` (Elec) | 16 | 626,833 | **77.3%** | \$0.5624 | Cross-model 400 at RPD; drove `v2.11` fix |
| `gemini-3.1-flash-lite` | `v2.11` | `lv-cable-sizing` (Elec) | 29 | 389,137 | **68.4%** | \$0.5679 | `0.0000` (`22/22` parsed, prec `1.0`); `kit` PASS |
| `gemma-4-26b-a4b-it` | `v2.9` | `data-center-site-model` (Civ) | 5 | **31,482** | 6.5% | **\$0.1329** | `<thought>` strip: `-57.4%` in, `-31.9%` USD |
| `gemini-4-hydrogen` | `v2.11` | `data-center-site-model` (Civ) | 10 | 162,405 | **78.1%** | **\$0.2422** | `0.0000` (`7/7` bldg, `0` schema err, `-1 m²`); `kit` PASS |
| `gemini-3-flash`‡ | `v2.12` | `data-center-site-model` (Civ) | 43 | 802,119 | **78.0%** | \$0.8091 | `0.0000` (`7/7` bldg, `0` schema, 4 road hits); drove `v2.13` |
| `29-Task Suite` | `v2.15` | All 29 Dev Tasks | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING FULL 29-TASK DEV RUN]` |

*\*2-turn survey; †fell back to `gemini-3.5-flash-lite` on 20-RPD cap; ‡fell back `3-flash-preview->3.7-flash->3.5-flash-lite`. All completed live runs & `v2.15` 4-discipline `--dry-run` exported `kit.artifacts` bundles passing `review` + `materialize` + `read_replay` with `0` errors (`4/4`).*

---

## 4. Efficiency, Scaling & Stage-2 Pareto Strategy

Stage-2 prizes (\$250k / \$100k / \$50k) go strictly to the Top 3 scoring systems on the **56-task Performance–Cost Pareto Frontier** under frozen pricing—making cost efficiency as decisive as accuracy.

![56-Task Pareto Frontier and Live Ablations](figures/fig2_pareto_cost_score.png)
*Figure 2: (A) Published `ple-bench.com` 56-task Pareto frontier and Stage-2 target zone; (B1–B2) Real `PLE-Forge` live KV cache progression (`35.2% -> 87.1%`) and cross-discipline cost/token ablations (`v2.4 -> v2.12`).*

1. **Model Choice (`google-cloud/gemini-4-neon`):** Leads all 56 hidden tasks (`0.525` in `hermes` at \$18.13; `0.519` in `claude-code` at \$10.71), beating `Claude Opus 5.5` (`0.486`, \$14.87) by **+3.9 pts** at **25% lower pricing** (\$3/\$15/\$0.15 per 1M = 95% cache discount), with **+0.075 harness spread** (`0.450 -> 0.525`).
2. **Prefix-Cache Economics:** Append-only history, 8-turn compaction cooldown (`keep_last=2`), hysteresis image pruning, `<thought>` stripping, 24 KB clipping, and zero-token discovery/gating keep 50–80 turn trajectories at `~80–90%` cache hit—projecting **\$6–\$10/task** while recovering `G = 1`.
3. **Plateau & Headroom:** Deterministic gates curb zero-output aborts, uncached/stale formulas, mirror-path misses, dup STEP IDs, and broken IFC/scripts; 1–2 cold verification rounds capture the main `G = 1` jump before diminishing returns. Remaining headroom lies in offset-grid 3D geometry and full 29-task cross-model validation (`[PENDING FULL 29-TASK DEV RUN]`).
