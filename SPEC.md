# Kaggle \$400k — Google Agent Harness on Physical-Engineering's Last Exam (PLE)

> **Verified Technical Specification & Winning Engineering Architecture**
> Last Verified: `2026-12-03` (against live Kaggle Overview/Rules/Discussion, `ple-bench.com`, `google-research/ple`, `physical-engineerings-last-exam/submission-template`, HF `google/physical-engineerings-last-exam`, and `arXiv:2610.30537`).

---

## 1. Executive Summary & Competition Facts

| Item | Verified Specification |
|---|---|
| **Competition Title** | Google — Agent Harness on Physical-Engineering's Last Exam |
| **Platform & Format** | Kaggle **Featured Hackathon** (`https://www.kaggle.com/competitions/physical-engineerings-last-exam`) — **NO public Kaggle CSV leaderboard**; submissions are Kaggle Writeups linked to a GitHub commit |
| **Sponsor** | Google LLC (Google Cloud AI Research + Mercor + Stanford, NYU, UW, UNC, Harvard, Columbia) |
| **Prize Pool (Pure Cash)** | **\$400,000 USD** — 1st: **\$250,000** · 2nd: **\$100,000** · 3rd: **\$50,000** (No Kaggle Points/Medals) |
| **Timeline (UTC 23:59)** | Start: `2026-11-09` · **Final Submission Deadline: `2027-01-05`** · Stage 1 Writeup Results (Top 100): `2027-01-19` · Stage 2 Hidden Test & Winners: `2027-01-26` |
| **Active Participation (as of 2026-12-03)** | `6,766` Entrants · `170` Participants · `168` Teams · `168` Submissions |
| **Eligibility (Mainland China & Solo)** | **CONFIRMED ELIGIBLE.** Rules §C.1(a)-(b) exclude ONLY Crimea, DNR/LNR, Cuba, Iran, North Korea, and US OFAC-sanctioned persons/entities. Mainland China is **NOT** restricted. Solo entry allowed (max team size 5; 1 submission per team). |
| **KYC & Tax Timing** | **Strictly Post-Win.** Rules §B.7(c) & §C.9(d): Eligibility certifications, releases, and IRS **Form W-8BEN** (foreign residents) or W-9 (US) are required within 2 weeks *after* winner notification. No purchase required (§C.4(a)). |
| **Open-Source Winner License** | **Apache 2.0 or MIT** for agent harness & software code; **CC BY 4.0** for Kaggle Writeup & documentation. |
| **Official Resources** | Site: `https://ple-bench.com` · Kit Repo: `https://github.com/google-research/ple` · Starter Repo: `https://github.com/physical-engineerings-last-exam/submission-template` · Dev Dataset: `https://huggingface.co/datasets/google/physical-engineerings-last-exam` (`gated: auto`) · Paper: `https://arxiv.org/abs/2610.30537` |

---

## 2. Two-Stage Evaluation & Winning Prize Math

### Stage 1 — Qualification Gate (Top 100 Advance to Stage 2)

Submit **1 Kaggle Writeup** (`<= 2,000` words, un-submitted drafts are NOT judged) before `2027-01-05 23:59 UTC`:

1. **Required Writeup Assets**:
   - Media Gallery cover image.
   - **3 Required Figures**: (1) Architecture diagram, (2) Score-vs-cost plot, (3) Failure breakdown across the 29 public dev tasks.
   - GitHub repository URL under *Project Links* + exact **40-character commit SHA** (`git rev-parse HEAD`) at the top of the Writeup.
2. **Required GitHub Commit Layout** (at repo root; private repo allowed during competition if `ple-submission` GitHub App is installed, must become public at close):
   - `submission.yaml` with `model_api` set to one of the **11 `google-cloud/<id>` sponsored models** (no API keys anywhere in repo).
   - `serve.py` / `harness.py` (or `harness_v1.py`) + dependencies.
   - `LICENSE` (Apache-2.0 or MIT).
   - Unpacked `artifacts/` directory produced by `uv run python eval/run.py` (no archives, no Git LFS, no symlinks; `<= 512 MiB` and `<= 10,000` files total; `<= 95 MiB` per file; `<= 256 MiB` and `<= 2,000` files per task; full repo + `.git` history `<= 1 GiB`).
   - Must pass `uv run python -m kit check` and `uv run python -m kit artifacts`.
3. **100-Point Stage 1 Rubric** (scored by Google Research Scientists Yufan Zhuang, Rujun Han, Arijit Ray, Chen-Yu Lee):
   - **Insight & Failure Analysis (25 pts)**: Real dev-set failures, controlled ablations (`"Added X -> dev score A to B"`), and failed ideas.
   - **Engineering Reasoning (25 pts)**: Deep walkthrough of a concrete dev task comparing agent trajectory vs licensed engineer workflow.
   - **Cross-Model Generalizability (15 pts)**: Tested on the 29 dev tasks with **at least 2 models** (ideally across families, local/personal models allowed) + comparison table.
   - **Efficiency & Scaling (20 pts)**: Dev score vs compute budget (calls, tokens, runtime, verification passes), plateau & headroom analysis.
   - **Clarity & Visuals (15 pts)**: Readable by ML researchers without civil/mech/elec backgrounds; headline finding near top; `<= 2,000` words.
4. **Official Cost-Saving Clarification (Addison Howard, Kaggle Staff, Discussion #761330)**:
   - You **do NOT** need a paid GCP/Vertex AI billing account for local development.
   - You may generate dev-set `artifacts/` with a cheaper, local open-weight, or personal API model, and switch `model_api` in `submission.yaml` to your target `google-cloud/<id>` model before final commit (a `manifest.json` warning from switching `submission.yaml` does NOT disqualify you).
   - You MUST document in your Writeup which model & judge generated `artifacts/` vs the declared Stage 2 `model_api`, and verify API format compatibility with your target Stage 2 model. Organizers re-score `artifacts/` using the official `Claude Opus 5.5` judge and live-reproduce a random dev subset.

### Stage 2 — Hidden Test Evaluation & Pareto Prize Ranking (100% Google-Sponsored Compute)

The Top 100 finalists run live on **56 hidden test tasks** (6 Structural, 9 Civil, 18 Electrical, 23 Mechanical) × **3 independent runs = 168 trials per finalist** (Google supplies the evaluation API key at `$0` cost to participants):

1. **Task Scoring (`0.0` to `1.0`)**:
   - **Constraint + Objective tasks (`tests/paper_score.py`, 37/41 co-authored tasks)**:
     $$s = 0.4 \cdot p + 0.6 \cdot G \cdot O'$$
     - $p \in [0, 1]$: fraction of constraints satisfied.
     - $G \in \{0, 1\}$: **hard-constraint cliff** — `1` iff *every* hard constraint (safety, code compliance, feasibility, clash-free geometry) is met, else `0` (capping the item at `0.40`!).
     - $O' = \mathrm{clip}\!\left(\frac{O - O_{\text{naive}}}{1 - O_{\text{naive}}}, 0, 1\right)$: normalized design objective (e.g., certified lower bound divided by design cost).
   - **All-or-nothing geometry/BIM gates** (e.g., IFC site model & MEP routing): binary or strict schema/clash gate before credit.
   - **Rubric & `checks-judge` tasks**: Graded by **Claude Opus 5.5** judge (fallback to Opus 5 only on judge refusal) inspecting deliverable files + `done.final_message` (for `final_message: true` tasks).
   - **Mean score**: Unweighted mean over all 56 hidden tasks × 3 runs (168 trials); missing deliverables, crashes, HTTP 400 invalid requests, or unrecovered timeouts score `0.0` (files already on disk before timeout/error ARE graded).
2. **Performance-Cost Pareto Frontier Prize Rule**:
   - Minimum eligibility threshold: Stage 2 mean score **$\ge 0.138$**.
   - Every finalist is plotted on `(Average Cost per Task, Mean Stage 2 Score)` using the **frozen competition pricing table** below.
   - **Prizes (\$250k / \$100k / \$50k) go to the Top 3 systems (ranked by mean score) that lie on the Performance-Cost Pareto Frontier.**
   - **Strategic Consequence**:
     - The #1 highest mean-score system is *always* on the Pareto frontier.
     - A #2 or #3 score system can be **knocked out of the prizes** if a higher-scoring system ALSO has lower average cost! Therefore, both **accuracy maximization** AND **cost discipline (prefix caching + concise verification)** directly govern winning probability.
   - Ties break by: (1) Stage 1 Writeup score, (2) earlier Kaggle submission timestamp.

---

## 3. Sponsored Models, Frozen Pricing & Verified Leaderboard Benchmarks

### 3.1 All 11 Google-Sponsored Models & Frozen Stage 2 Pricing (Kaggle Discussion #761530)

Prices below (USD per 1M tokens) are **permanently frozen** for Stage 2 Pareto calculations regardless of promotional changes:

| `model_api` Identifier | Model Name | Supported APIs | Input (/1M) | Output (/1M) | Cached Input (/1M) | Cache Discount | Default Effort (Proxy) |
|---|---|---|---:|---:|---:|---:|---|
| **`google-cloud/gemini-4-neon`** | **Gemini 4 Neon** *(Post-launch)* | OpenAI Chat, Gemini | **\$3.00** | **\$15.00** | **\$0.15** | **95% (20×)** | `high` (XHIGH on native) |
| **`google-cloud/claude-opus-5-5`** | **Claude Opus 5.5** | OpenAI Chat, Anthropic | **\$4.00** | **\$20.00** | **\$0.20** | **95% (20×)** | `max` |
| `google-cloud/gemini-4-carbon` | Gemini 4 Carbon *(Post-launch)* | OpenAI Chat, Gemini | \$4.00 | \$20.00 | \$0.20 | 95% (20×) | `high` |
| **`google-cloud/gemini-4-hydrogen`** | **Gemini 4 Hydrogen** *(Post-launch)* | OpenAI Chat, Gemini | **\$1.50** | **\$7.50** | **\$0.075** | **95% (20×)** | `high` |
| `google-cloud/gemini-4-argon` | Gemini 4 Argon | OpenAI Chat, Gemini | \$4.00 | \$20.00 | \$0.20 | 95% (20×) | `high` (NO `thinkingBudget`!) |
| `google-cloud/gemini-3.8-flash` | Gemini 3.8 Flash | OpenAI Chat, Gemini | \$1.50 | \$7.50 | \$0.15 | 90% (10×) | `high` |
| `google-cloud/gemini-3.1-pro-preview` | Gemini 3.1 Pro (Preview) | OpenAI Chat, Gemini | \$2.00* | \$12.00* | \$0.20* | 90% | `high` (*>200K: \$4/\$18/\$0.40) |
| `google-cloud/glm-5.2` | GLM 5.2 (Open-Weight) | OpenAI Chat | \$1.40 | \$4.40 | \$0.14 | 90% | `max` |
| `google-cloud/llama-4-maverick` | Llama 4 Maverick 17B 128E | OpenAI Chat | \$0.35 | \$1.15 | N/A | — | n/a |
| `google-cloud/gemma-4-26b` | Gemma 4 26B A4B | OpenAI Chat | \$0.15 | \$0.60 | \$0.015 | 90% | thinking on |
| `google-cloud/gpt-oss-120b` | gpt-oss 120B (Open-Weight) | OpenAI Chat | \$0.09 | \$0.36 | N/A | — | `high` |

> **Critical API Gotchas (Verified in `docs/models.md` & `kit/model_proxy/effort_default.py`)**:
> 1. **Gemini 4 family**: Returns HTTP `400` if `thinkingBudget` is passed; uses `reasoning_effort` (`low`/`medium`/`high` — do NOT send `max`, as `effort_default.py` notes Argon's `MAX` thinks less than `HIGH`). **MUST echo back tool-call thought signatures (`extra_content`) verbatim** in assistant messages or Gemini rejects follow-up turns! Context window `1,048,576`, max output `65,536`. Caches prefixes automatically.
> 2. **Claude Opus 5.5**: Returns HTTP `400` if you pass `temperature`, `top_p`, `top_k`, `thinking.budget_tokens`, `thinking: {"type": "disabled"}`, or forced `tool_choice` (`required`/named). Use `tool_choice: "auto"` or `"none"`, `max_completion_tokens: 32000`. **MUST set explicit `"cache_control": {"type": "ephemeral"}`** on system prompt + latest message (2 of 4 breakpoints), otherwise every turn pays full \$4.00/1M uncached input!
> 3. **Blocked Provider Tools**: Passing `web_search_options`, `google_search`, `url_context`, `code_execution`, `code_interpreter`, `file_search`, `computer_use`, or `mcp` in request body causes an immediate **HTTP 400** from the evaluation proxy (and counts against your score!).

### 3.2 Official Benchmark Leaderboard (`ple-bench.com/leaderboard`, Verified 2026-12-03)

**56 Hidden Test Tasks (3 runs per pair, scored 0–1; bold = best harness per model):**

| Rank | Model | Sponsored in Kaggle? | Best Score (Harness) | Cost / Task | Avg Time | Native Harness Score | Range Across 7 Harnesses |
|---:|---|:---:|---|---:|---:|---|---|
| **1** | **Gemini 4 Neon** | **YES** | **0.525 (`hermes`)** · 0.519 (`claude-code`) | **\$18.13** · **\$10.71** | 76m · 52m | 0.507 ± 0.003 (`agy`, \$10.13) | 0.450 – 0.525 (`+0.075`) |
| **2** | **Claude Opus 5.5** | **YES** | **0.486 (`openhands`)** · 0.483 (`claude-code`) | **\$14.87** · **\$17.12** | 66m · 63m | 0.483 ± 0.014 (`claude-code`) | 0.464 – 0.486 (`+0.022`) |
| **3** | **Gemini 4 Carbon** | **YES** | **0.468 (`agy`)** · 0.451 (`hermes`) | **\$7.16** · \$17.85 | 52m · 142m | 0.468 ± 0.012 (`agy`) | 0.238 – 0.468 (`+0.230`) |
| 4 | GPT 6 Astra | No | **0.458 (`codex`)** | \$9.53 | 26m | 0.458 (`codex`) | codex-only |
| 5 | Claude Sonnet 5.5 | No | **0.451 (`hermes`)** | \$14.71 | 87m | 0.435 (`claude-code`, \$18.68) | 0.407 – 0.451 (`+0.044`) |
| **6** | **Gemini 4 Hydrogen** | **YES** | **0.437 (`hermes`)** · 0.430 (`claude-code`) | **\$7.74** · **\$4.79** | 49m · 38m | 0.401 (`agy`, \$5.40) | 0.291 – 0.437 (`+0.146`) |
| 7 | Claude Opus 5 | No | **0.426 (`openhands`)** | \$17.13 | 66m | 0.400 (`claude-code`) | 0.389 – 0.426 (`+0.037`) |
| 8 | Claude Fable 5.1 | No | **0.417 (`hermes`/`codex`)** | \$22.19 | 46m | 0.416 (`claude-code`) | 0.399 – 0.417 (`+0.018`) |
| **9** | **Gemini 4 Argon** | **YES** | **0.411 (`claude-code`)** | \$8.51 | 67m | 0.406 (`agy`, \$7.70) | 0.290 – 0.411 (`+0.121`) |
| 10 | Claude Fable 5 | No | **0.345 (`claude-code`/`codex`)** | \$26.46 | 45m | 0.345 (`claude-code`) | 0.325 – 0.345 (`+0.020`) |

**29 Public Dev Tasks Top Scores (`ple-bench.com`):**
- **#1 Claude Opus 5.5**: `0.576` (`openhands`, \$14.87), `0.563` (`claude-code`, \$17.12), `0.546` (`pi`, \$13.35).
- **#2 Gemini 4 Neon**: `0.569` (`hermes`, \$18.13), `0.567` (`agy`, \$10.13), `0.555` (`pi`, ≈\$8.78), `0.545` (`claude-code`, \$10.71).
- **#6 Gemini 4 Hydrogen**: `0.522` (`openhands`, \$18.30), `0.492` (`opencode`, \$4.43).

**Key Model Selection Finding**:
- **Primary Stage 2 Target: `google-cloud/gemini-4-neon`**. It holds **#1 overall on the 56 hidden tasks (0.525)**, beats Claude Opus 5.5 by **+3.9 points**, costs **25% less per token** (\$3/\$15/\$0.15 vs \$4/\$20/\$0.20), AND shows a **+7.5 point sensitivity to harness quality** (0.450 → 0.525 across generic coding harnesses — meaning a domain-specialized engineering harness has massive headroom to push Gemini 4 Neon past **0.60–0.70+ at \$7–\$10/task**, dominating BOTH score and cost on the Pareto frontier!).
- **Secondary Cross-Model Ablation Pair (Stage 1 Rubric Criterion 3)**: `google-cloud/claude-opus-5-5` + `google-cloud/gemini-4-hydrogen` (or local/OpenRouter/AI Studio models during dev iteration).

---

## 4. Submission Protocol, Runtime Containers & Engineering Toolchain

### 4.1 Three-Container Execution Architecture (`kit/README.md`, `docs/protocol.md`)

```text
  [Build Container (once)]          [Serve Container (1/task)]            [Task Container (1/task)]
  debian:bookworm + uv + Node 22    builder image + RO /opt/harness       Air-gapped (NO internet)
  root + internet (30 min cap)      uid 1000, 2 CPU, 4 GB RAM, 512 PIDs   2-4 CPU, 4-12 GB RAM
  Packs ONLY /opt/harness           1 GB /tmp, 1 GB $HOME                 6h limit (21,600 s)
  (<= 2 GiB packed / 8 GiB raw)     Egress proxy -> single model host     Project files + local MCP
            |                                   |    ^                         ^
            +---- /opt/harness bundle ----------+    +--- WebSocket v1 --------+
                                                 (0.0.0.0:$PORT, bind <=120s)
```

### 4.2 WebSocket Serve Protocol v1 Limits

| Mechanism | Exact Constraint |
|---|---|
| **Startup** | Bind `0.0.0.0:$PORT` within **120 s** (`ping_interval=None`, `max_size=16 MiB`). |
| **Concurrency** | Up to **8 concurrent requests** in flight (`exec`, `read_file`, `write_file`, `http`); 9th blocks until one finishes. |
| **`exec`** | `bash -c <cmd>` in `workdir`; non-persistent shell state (`cd`/env reset per call), persistent filesystem. `timeout_sec` default 120s, max **600s**. Combined stdout+stderr capped at **100 KB** (head+tail preserved). Timeout -> `exit_code=124, timed_out=true`. |
| **`read_file` / `write_file`** | Base64 raw bytes, max **10 MB per call** (`append: true` for larger files); auto-creates parent dirs. |
| **`http`** | Strictly restricted to task's `mcp_servers` URLs (Streamable HTTP JSON-RPC: `initialize`, `notifications/initialized`, `tools/list`, `tools/call`; reuse `Mcp-Session-Id` & `MCP-Protocol-Version`; handle JSON or SSE; catalog can exceed 500 KB / hundreds of tools). |
| **One-way frames** | `log`, `usage` (`model`, `input_tokens`, `output_tokens`, `cache_read_tokens`), `done` (`final_message`), `error`. |
| **Timeout / Cancel** | Evaluator sends `{"type": "cancel", "reason": "timeout"}` and holds socket open **10 seconds** for `done` + `final_message`. |
| **Network Egress** | Idle connection timeout **30 minutes (1800 s)** -> always **stream** long reasoning calls! Egress proxy RAM limit **256 MiB**. |
| **Malformed frames** | Max **20** malformed frames per task before forced termination. |

### 4.3 Observed Engineering Packages Inside Task Containers (Verified from 29 Dev Trajectories)

From auditing all 29 trajectories in `upstream-submission-template/artifacts/`:
- **Numeric / Optimization / Symbolic**: `numpy`, `scipy`, `pandas`, `ortools`, `pulp`, `z3` (plus `sympy` can be installed in `/opt/harness/venv` for serve-side analytical checks).
- **CAD / BIM / Geometry / FEA / CFD**: `ifcopenshell` (IFC4 BIM), `ezdxf` (DXF CAD), `shapely`, `trimesh`, `freecad`, `openfoam`, `ccx` (CalculiX FEA).
- **Office / Document / Vision / PDF**: `openpyxl`, `python-docx`, `pymupdf` (`fitz`), `pdfplumber`, `pypdf`, `reportlab`, `matplotlib`, `PIL`, `cv2`, `libreoffice`/`soffice`, `pdftotext`, `pdftoppm`, `tesseract`.
- **Interactive Enterprise Apps (12 world-environment rubric tasks)**: Local Streamable-HTTP MCP servers (email, documents, spreadsheets, OpenProject case tracking, CAD apps on `http://127.0.0.1:8000/mcp/`).
- **Serve-container packages**: Any pure-Python / manylinux wheel installed via `uv pip install` into `/opt/harness/venv` during `install` is available inside the serve container (within 2 CPU / 4 GB RAM / 2 GiB packed bundle). Note: system `apt-get` installs outside `/opt/harness` are **discarded**!

---

## 5. Dev Set Breakdown, Baseline Failure Forensics & Data Readiness

### 5.1 29 Public Dev Tasks (`eval/dev_set.yaml`) vs 56 Hidden Tasks

| Discipline | Public Dev (29) | Hidden Test (56) | Total (85) | Dev Grading Breakdown |
|---|---:|---:|---:|---|
| **Mechanical Engineering** | 7 | 23 | 30 | 4 `checks`, 3 `rubric` |
| **Electrical Engineering** | 9 | 18 | 27 | 3 `checks`, 5 `rubric`, 1 `checks-judge` |
| **Civil Engineering** | 9 | 9 | 18 | 2 `checks`, 6 `rubric`, 1 `checks-judge` |
| **Structural Engineering** | 4 | 6 | 10 | 3 `checks`, 1 `checks-judge` |
| **Total** | **29** | **56** | **85** | **12 `checks` · 14 `rubric` · 3 `checks-judge`** |

- **15/29 dev tasks** (`checks` + `checks-judge`) have `final_message: false` — anything written only in prose without landing at the exact deliverable path scores `0.0`.
- **4/29 dev tasks** (`eor-review-corrections`, `foundation-strategy`, `frame-extension-method`, `lv-cable-sizing`) declare **mirrored deliverable paths** in `dev_set.yaml` (`/filesystem/<task>/output/submission.zip` AND `/filesystem/filesystem/<task>/output/submission.zip`).
- **Average project corpus**: 61 files/task (up to 207 files); Co-authored tasks average 38.1 MB/task and require 4.9 deliverable files/task (vs 3.0 MB and 1.1 files for expert-authored tasks).

### 5.2 Empirical Failure Forensics (`arXiv:2610.30537` + Official `pi-opus` 29-Task Baseline `0.4912`)

Analyzing the official `submission-template` `pi-opus` baseline (mean `0.4912` across 29 dev tasks) alongside the paper's 85-task failure taxonomy reveals **five high-leverage failure buckets**:

1. **Catastrophic Zero-Score Aborts / Missing Deliverables (`foundation-strategy: 0.000`, `solar-witness-test-package: 0.000`)**:
   - In `foundation-strategy` (73 steps), `pi-opus` terminated mid-tool-call with `final_message = "[tool call]"` and `0` exported files!
   - In `solar-witness-test-package` (22 steps), `pi-opus` stalled trying to query OpenProject MCP/API and exited with `0` files and an 88-byte `final_message`.
   - Paper-wide: **25.3% of all zero-score runs** fail to emit any gradable deliverable!
2. **Hard-Constraint Cliff (`G = 0` in `s = 0.4p + 0.6 G O'`) — Biggest Single Score Leak**:
   - Paper §5.3: Even `Claude Opus 5.5` in `Claude Code` satisfies **91% of constraints on average**, yet only **41.3% of deliverable items satisfy ALL hard constraints** (`G = 1`), forfeiting up to `0.60` objective credit on **58.7%** of items!
   - Seen directly in dev structural tasks: `roof-deck-design` (`0.286`), `wind-diaphragm-shear` (`0.316`), `seismic-diaphragm-shear` (`0.316`), `mv-conveyance-study` (`0.353`) — all clustered near `0.28–0.38` (classic `G = 0` hard-constraint cap!).
3. **All-or-Nothing 3D Geometry / BIM / Clash Gates (`data-hall-mep-routing: 0.000`, `data-hall-mep-routing-offset: 0.000`)**:
   - Both MEP routing tasks ran 124–160 steps and produced `solution.py`, yet scored **0.000** because subtle geometric mismatches (offset structural grid, clearance envelopes, sprinkler/column clashes, IFC spatial hierarchy, or reading drawing callouts inaccurately) tripped the binary clash/geometry gate.
4. **Document Governance & Superseded Revisions (`solar-supplemental-review: 0.208`, `pre-application-capacity-response: 0.231`, `eor-review-corrections: 0.302`)**:
   - Environments intentionally contain superseded drawings, email addenda, RFIs, and regulatory memos. Agents read the first matching PDF instead of building a chronological **Document Governance Ledger** across all `.eml`/`.pdf`/`.docx`/`.xlsx` + MCP DB state.
5. **Pareto Cost Inflation & Cache Misses**:
   - Generic harnesses burn `$14.87–$42.32/task` due to uncached prompt mutations, dumping 50KB raw tool outputs into context, and unguided trial-and-error loops. With 95% prefix caching on `Gemini 4 Neon` (`$0.15/1M` cached input), an append-only architecture can run 100+ verified steps for **`$6–$10/task`**.

### 5.3 Local Data & Credential Readiness (Checked Silently)

| Resource | Status | Action Needed |
|---|---|---|
| `google-research/ple` starter kit | **Downloaded** (`upstream-ple/`) | Ready (no login required) |
| `submission-template` (with 29 baseline trajectories & `manifest.json`) | **Downloaded** (`upstream-submission-template/`) | Ready; parsed into `data/dev_tasks_catalog.json` |
| HF Dev Dataset `google/physical-engineerings-last-exam` (29 full tasks + graders) | `gated: auto` (HTTP 401 anonymously) | Log in to HF (account exists in `.secrets/accounts.json`), click Accept once (auto-approved, **NO Kaggle phone verification required**), export `HF_TOKEN` |
| Kaggle Account Credentials | **Not in `.secrets/accounts.json`**; no `~/.kaggle/kaggle.json` | Register/sign in to Kaggle before final Writeup submission (`2027-01-05`) |
| Local Dev LLM API Keys | `google_ai_studio` & `openrouter` keys exist in `.secrets/accounts.json` | Can run dev ablations locally without GCP Vertex billing |
| Local Docker / `uv` / Harbor 0.20.0 | Not in Windows PATH (`wsl.exe` IS present) | Install/run inside **WSL 2** (`eval/README.md` explicitly mandates WSL 2 on Windows for `kit check` & `eval/run.py`) or Linux VPS |

---

## 6. Winning Engineering Architecture: `PLE-Forge` (Constraint-First Verified Harness)

To break past the `0.525` (`Gemini 4 Neon + hermes`) ceiling toward **0.65–0.75+ at \$7–\$10/task** (dominating the Stage 2 Pareto frontier), our harness (`harness_v1.py`) introduces six targeted engineering loops directly mapped to PLE's five failure modes:

```mermaid
flowchart TD
    T["Incoming Task Frame (WebSocket v1)"] --> A["Stage A: Zero-Token Workspace & Contract Probe\n(File Tree, Revision Dates, Installed Solvers, MCP Catalog, DeliverableContract)"]
    A --> B["Stage B: Document Governance & Constraint Extraction\n(Chronological Addendum Ledger + Hard Constraints G + Objective O)"]
    B --> C["Stage C: Cache-Preserving Solver Loop\n(Append-Only History, Offloaded >24KB Logs, Streaming, Early Draft @ 35% Budget)"]
    C --> D{"Stage D: Deterministic Pre-Finish Gate\n(0-Token Container Audit: Paths, ZIP/XLSX/DOCX/PDF/IFC/DXF/PY Integrity)"}
    D -- "Missing / Corrupt / Formula Errors" --> C
    D -- "Artifacts Valid" --> E["Stage E: Independent Adversarial Verifier\n(Fresh Context: Recompute Hard Constraints G=1, 3D Clash Check, Optimize Objective O')"]
    E -- "Gaps Found & Time Left" --> C
    E -- "PASS or Wrap-Up Budget" --> F["Stage F: Structured Audit Summary + Done\n(Deliverable Map, Key Calculations, Code Clauses, Live Frozen-Price Usage)"]
```

### Core Architectural Innovations (Ideal for Stage 1 100-Point Writeup Ablations!)

1. **Zero-Token Deterministic Workspace Discovery (`discover_workspace`)**:
   - Runs a single Python probe in the task container *before* turn 1: lists all files with sizes and timestamps, flags `task.md`/`README.md`, detects installed engineering solvers (`ifcopenshell`, `ezdxf`, `scipy`, `ortools`, `pulp`, `z3`, `openpyxl`, `python-docx`, `pymupdf`, `freecad`, `openfoam`, `ccx`), inspects MCP server tool catalogs (`MCPClient`), and extracts a machine-checkable `DeliverableContract` (exact required file/dir paths & extensions from the prompt).
   - **Ablation hypothesis**: Eliminates 10–25 wasted exploratory shell turns (~15% cost reduction) and prevents missing hidden/deeply-nested addenda or MCP tools (`solar-witness-test-package`).
2. **Hard-Constraint-First Engineering Protocol (`G = 1` Before `O'`)**:
   - Explicitly instructs the solver to encode *every* code/safety/geometric/schema constraint as an executable Python assertion script (`_ple_check.py`, placed in `/tmp/` so deliverables stay clean!) BEFORE optimizing cost or drafting prose.
   - For optimization tasks (cable sizing, roof deck, structural members, cooling tower LCC, MEP routing), uses deterministic solvers (`scipy.optimize`, `pulp`, `ortools`, `z3`, exact AABB/BVH clash tests in `shapely`/`trimesh`/`ifcopenshell`) rather than manual arithmetic.
   - For 2D/3D CAD & PDF drawings, mandates programmatic extraction (`pymupdf`/`pdfplumber`/`ezdxf`/`ifcopenshell`) + rendered PNG sanity cross-checks (`pdftoppm` / `matplotlib`) to eliminate callout misreads.
3. **Strict Prefix-Cache & Cost Discipline (Pareto Frontier Engine)**:
   - **Append-only message history** until context hits `COMPACT_AT_TOKENS` (`160,000` tokens): never mutates earlier system/user/tool messages so Gemini 4 Neon (automatic 95% cache discount: `$0.15/1M`) and Claude Opus 5.5 (explicit `cache_control: {"type": "ephemeral"}` breakpoints: `$0.20/1M`) achieve **>85% cache hit rate**.
   - **Artifact Log Offloading**: Tool outputs exceeding `24,000` chars are truncated symmetrically (head+tail) rather than bloating context, keeping per-turn cached tokens compact.
   - **Thought-Signature Preservation**: Preserves all non-standard assistant/tool-call fields (`extra_content`, `reasoning_content`) verbatim across streaming chunks so Gemini 4 Neon never throws HTTP 400 on multi-turn tool chains.
   - **Dual-Mode MCP Exposure**: Exposes MCP tools directly when total schema JSON `<= 40 KB` and tool count `<= 120`, otherwise seamlessly switches to indexed `mcp_find` + `mcp_call` (preventing 500 KB catalog blowups on world-environment tasks).
4. **Deterministic Pre-Finish Artifact Gate (`verifier.py` -> Zero-Token Intercept)**:
   - Whenever the model attempts to stop without tool calls, the harness **intercepts completion** and runs an automated deterministic audit script inside the task container verifying:
     - Every required deliverable path from `DeliverableContract` exists, is non-empty, and is a regular file (not a symlink).
     - `.zip`: opens cleanly, lists members, rejects empty/corrupt archives.
     - `.xlsx`: opens with `openpyxl`, scans *every* cell of *every* sheet for Excel formula errors (`#REF!`, `#DIV/0!`, `#VALUE!`, `#NAME?`, `#N/A`, `#NUM!`) and checks non-empty data.
     - `.docx` / `.pdf`: opens cleanly with `python-docx` / `pypdf` / `fitz`, verifies non-zero extracted text.
     - `.ifc`: validates `ISO-10303-21;` STEP header + `ifcopenshell.open()` entity count.
     - `.dxf`: validates via `ezdxf.readfile()` entity count.
     - `.py`: passes `py_compile` syntax check.
   - If ANY check fails (and time remains), the harness injects the exact failure report back into the loop instead of letting the agent exit with `0.0`! (Directly eliminates the `foundation-strategy` & `solar-witness-test-package` `0.000` failure class!)
5. **Fresh-Context Adversarial Verifier Pass (`MAX_VERIFY_ROUNDS = 2`)**:
   - Once deterministic checks pass, spawns a fresh read-only verifier conversation (with `task` + `DeliverableContract` + deterministic audit report + worker summary) that independently opens the deliverables, recomputes governing numbers & hard constraints from scratch, checks for superseded-document traps, and returns `PASS` or numbered actionable gaps for the worker to patch.
6. **Deadline-Aware Early-Draft & Cancel Safety**:
   - Tracks `session.time_left()` continuously: injects an early-draft reminder at 35% elapsed time, reserves 20% of budget for verification/fix rounds, updates `session.final_message` after every milestone, handles `Cancelled` cleanly within the 10-second WebSocket grace window, and reports accurate `usage` frames + live frozen-price cost estimates.

### `PLE-Forge v2` Empirical Upgrades (Grounded in All 29 Official HF `task_cards.jsonl`)

Auditing all 29 unlocked HF dev task cards (`data/hf_meta/task_cards.jsonl`, 409 KB) confirmed the exact input-modality prevalence across PLE: `.pdf` (`25/29`, 86%), `.xlsx` (`24/29`, 83%), `.docx` (`22/29`, 76%), `.eml` correspondence/addenda (`14/29`, 48%), local Streamable-HTTP MCP apps (`12/29`, 41%), `.dxf` CAD (`9/29`, 31%), `.png` drawing sheets (`6/29`, 21%), `.ifc` BIM (`5/29`, 17%), and `.fcstd` FreeCAD (`3/29`, 10%). Five concrete `v2` capabilities were implemented and verified (`13/13` pytest passing):

1. **Multimodal Drawing & PDF Inspection (`view_image`)**: Renders `.png`/`.jpg` drawings and multi-page `.pdf` sheets inside the container with normalized `[x0, y0, x1, y1]` zoom cropping (`<= 1600 px`, `<= 1.2 MB`), attaches `image_url` frames compatible with Gemini 4 & Claude Opus 5.5 OpenAI Chat routes, and automatically prunes older images beyond `MAX_LIVE_IMAGES = 3` to protect Pareto token cost.
2. **Bounded Parallel Tool Execution (`MAX_CONCURRENT_TOOLS = 6`)**: Executes multi-tool batches concurrently via `asyncio.gather` under Protocol v1's 8-request concurrency ceiling while preserving exact `tool_call_id` ordering.
3. **Deep Inside-ZIP Deliverable Audit (`verifier.py`)**: Inspects inside every `.zip` deliverable for 0-byte members, Excel formula errors (`#REF!`, `#DIV/0!`, `#VALUE!`, `#NAME?`, `#N/A`, `#NUM!`) inside zipped `.xlsx` schedules, invalid `.pdf`/`.ifc` headers, broken JSON, and Python syntax errors.
4. **Workspace-Diff Zero-Output Gate for Rubric Tasks**: Snapshots turn-0 workspace state (`path -> (size, mtime)`) and blocks zero-output premature exits on free-form rubric tasks lacking hardcoded deliverable filenames (`6/29` dev tasks) unless new/modified files or MCP writes exist.
5. **Verifier Read-Only MCP Access & Prefix-Cache Cooldown**: Grants the independent Principal Engineer Verifier `view_image` + read-only MCP lookup (blocking mutating verbs via `MUTATING_MCP_RE`), enforces an `8`-turn compaction cooldown to eliminate prefix-cache thrashing, and logs live `cache_hit` percentage.

---

## 7. Local Project Layout & Next Execution Steps

```text
e:\ai赚钱\projects\kaggle-ple-400k\
├── SPEC.md                          # This verified specification & architecture blueprint
├── submission.yaml                  # Official PLE submission spec (google-cloud/gemini-4-neon)
├── serve.py                         # Official WebSocket entrypoint (calls harness_v1.main())
├── harness_v1.py                    # PLE-Forge Protocol v1 harness (streaming, MCP, cache, verifier gate)
├── verifier.py                      # Deterministic DeliverableContract extractor, artifact auditor & frozen cost model
├── taskbridge.py                    # Official Google PLE WebSocket/Relay/MCP protocol bridge
├── local_runner.py                  # Local WebSocket v1 mock evaluator & dry-run test harness (no Docker needed)
├── requirements.txt                 # Pinned serve-container dependencies
├── LICENSE                          # Apache-2.0 License
├── .gitattributes                   # LF line-ending enforcement for Windows->Linux builds
├── data/
│   ├── dev_set.yaml                 # Official 29 dev-task manifest
│   ├── dev_tasks_catalog.json       # Parsed 29-task metadata, domains, deliverables & pi-opus baseline rewards
│   ├── pi_opus_baseline_manifest.json
│   └── sample_task_briefs.md        # Extracted representative task briefs across all 4 disciplines
├── tests/
│   └── test_harness_v1.py           # Full unit + async WebSocket integration test suite
├── upstream-ple/                    # Read-only mirror of google-research/ple
└── upstream-submission-template/    # Read-only mirror of physical-engineerings-last-exam/submission-template
```

### Immediate Roadmap to Top-3 Cash Prize (Before `2027-01-05`)
1. **Week 1 (Data & WSL2 Eval Pipeline)**: Accept `google/physical-engineerings-last-exam` gated terms on HF (auto-approved), export `HF_TOKEN`, set up WSL2 + Docker + `uv` + `harbor==0.20.0`, and run `kit check` on `harness_v1.py`.
2. **Week 2 (Ablations on 29 Dev Tasks across 2+ Models)**: Benchmark `harness_v1.py` vs ablations (baseline loop -> +Zero-Token Discovery -> +Pre-Finish Deterministic Gate -> +Adversarial Verifier -> +Domain Solver Recipes for IFC/DXF/NEC/ASCE-7) on 2+ models (`gemini-4-neon` / `gemini-3.8-flash` / `claude-opus-5-5` / `gemini-4-hydrogen`), logging per-task score, tokens, and frozen cost.
3. **Week 3 (Target Zero-Score & Low-Score Dev Clusters)**: Iterate on generalizable (non-task-specific!) CAD/IFC 3D clash verification, drawing callout cross-checking, chronological document governance, and hard-constraint optimization recipes until dev mean exceeds **0.65+** at **<\$10/task**.
4. **Week 4 (Clean Final Run, Verification & Writeup)**: Run full 29-task `eval/run.py`, verify `kit artifacts` & `kit check` (`ready to submit`), draft a crisp `<2,000`-word Kaggle Writeup with all 3 required figures + 5 rubric criteria, and submit on Kaggle before `2027-01-05`.
