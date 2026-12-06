# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""PLE-Forge v1: Constraint-First Verified Engineering Agent Harness.

Speaks the official PLE WebSocket serve protocol (v1) via `taskbridge.py` and
targets any Google-sponsored `google-cloud/<id>` model (default:
`google-cloud/gemini-4-neon`) or local OpenAI-compatible endpoint.

Key architectural mechanisms:
1. Zero-Token Workspace & Deliverable Contract Discovery (`discover_workspace`).
2. Dual-mode Streamable-HTTP MCP tool integration (direct schemas or `mcp_find`
   + `mcp_call` when catalogs exceed 40 KB / 120 tools).
3. Streaming OpenAI-compatible HTTP client (`httpx`, proxy-aware) preserving
   Gemini thought signatures (`extra_content`) and explicit Claude prompt-cache
   breakpoints (`cache_control: {"type": "ephemeral"}`), while avoiding every
   known HTTP 400 pitfall across Gemini 4 and Claude Opus 5.5.
4. Deterministic Pre-Finish Artifact Gate (`verifier.py`) that intercepts
   premature completion if expected deliverables are missing or corrupt.
5. Fresh-context Independent Adversarial Verifier pass (`MAX_VERIFY_ROUNDS`)
   enforcing hard constraints (G = 1) before objective optimization (O').
6. Live frozen-price cost accounting and graceful timeout/cancel wrap-up.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import inspect
import json
import os
import posixpath
import re
import time
from typing import Any, Awaitable, Callable

import httpx

import taskbridge
import verifier

# ---------------------------------------------------------------------------
# Runtime configuration (read from env; safe defaults for all 11 sponsored models)
# ---------------------------------------------------------------------------

MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
RETRY_WAITS = (5, 15, 30, 60, 120)
TRANSIENT_RETRY_WAITS = (2, 5, 10, 20, 30)
MAX_API_RETRIES = 8
TOOL_RESULT_CHARS = 24_000
DIRECT_MCP_CHARS = 40_000
MAX_TOOLS = 120
KEEP_RECENT_RESULTS = 12
MAX_LIVE_IMAGES = 3
IMAGE_PRUNE_TRIGGER = 8
MAX_CONCURRENT_TOOLS = 6
COMPACT_COOLDOWN_TURNS = 8
CUT_KEEP = 1000
WRAP_UP_SEC = 210
MIN_VERIFY_SEC = 180
MAX_PREFINISH_REPAIRS = 3
MAX_EMPTY_NUDGES = 3

MUTATING_MCP_RE = re.compile(
    r"(?:^|[_-])(create|add|new|insert|post|put|patch|update|edit|set|write|"
    r"delete|remove|rm|drop|send|reply|submit|approve|reject|close|assign|move|upload|"
    r"execute|run|save|commit|publish|merge|mark|archive|rename|copy|share|invite|"
    r"book|schedule|cancel|revoke|flush|reset|clear|replace|append|mkdir|touch|chmod)(?:[_-]|$)",
    re.I,
)

CONTEXT_FULL_RE = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
TPM_LIMIT_RE = re.compile(
    r"input_token_count|tokens?\s+per\s+minute|\btpm\b",
    re.I,
)
RPD_QUOTA_RE = re.compile(
    r"requests?\s+per\s+day|PerDay|daily\s+(?:request\s+)?(?:quota|limit)"
    r"|GenerateRequestsPerDay|limit:\s*0\b",
    re.I,
)
THOUGHT_SIG_ERROR_RE = re.compile(
    r"thought_signature|extra_content|invalid[^.\n]{0,40}signature",
    re.I,
)
GEMINI_DUMMY_THOUGHT_SIGNATURE = "skip_thought_signature_validator"

# Fields handled explicitly when merging streamed OpenAI deltas; any extra field
# (such as Gemini's `extra_content` thought signature) is preserved verbatim.
_CALL_FIELDS = {"index", "id", "type", "function"}
_FUNC_FIELDS = {"name", "arguments"}
_DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

SOLVER_SYSTEM = """You are PLE-Forge, a licensed-grade autonomous physical engineering agent operating inside an isolated Linux container (no internet access).
Your tools act inside the container (`bash` starts in {workdir}, plus `read_file`, `view_image`, `write_file`, `edit_file`{mcp_clause}).

MANDATORY ENGINEERING PROTOCOL:
1. DOCUMENT GOVERNANCE & BATCHING FIRST: The Workspace Snapshot below already lists workspace files — do NOT waste Turn 1 running `ls`/`find` on already-listed directories. Before calculating anything, inspect ALL correspondence (`.eml`, RFIs, addenda, memos) and governing criteria/specs to identify which revision governs and ignore superseded revisions. Batch independent tool calls in parallel (up to 6 per turn) or write one Python inspection script under `/tmp/` to extract key sections from multiple PDFs/spreadsheets/CAD files in a single turn instead of reading one file per turn. For large multi-page reference PDFs (>20 pages), query by TOC/keyword in Python rather than dumping full text to stdout.
2. TWO-STAGE PARALLEL VISUAL INSPECTION OF DRAWINGS & SCHEMATICS: Whenever the project includes engineering drawings, plans, sections, schedules, or schematics (`.png`, `.jpg`, `.pdf`), batch independent `view_image(path)` calls in parallel (4-6 sheets per turn, not 1 per turn!) to survey full sheets quickly while preserving KV prefix cache. Record exact dimensions, schedules, and coordinates in your notes or `/tmp/` immediately after viewing, then zoom into dense callout zones (plan grid, notes, schedules, title/revision block) using normalized `crop=[x0, y0, x1, y1]` — NEVER guess blurry callouts, grid letters, or revision dates from a downscaled overview.
3. HARD CONSTRAINTS BEFORE OPTIMIZATION (G = 1 GATE) & QUANTITATIVE SELF-VERIFICATION: Many tasks score `0.4*p + 0.6*G*O'` where breaking ANY single hard safety, code, clearance, or schema constraint sets G = 0 and forfeits 60% of the score. List every hard constraint first and verify ALL of them programmatically with Python (`scipy`, `numpy`, `ifcopenshell`, `ezdxf`, `shapely`, `pulp`, `ortools`, `z3`, `openpyxl`, `python-docx`, `pymupdf`) — NEVER rely on mental math, eyeballing drawings, or fabricated/uniform placeholder tables when physics or geometry inputs exist. After writing deliverables to disk, ALWAYS run a deterministic Python verification script that RELOADS the actual saved deliverable file(s) from disk and asserts every quantitative requirement (`>=`, `<=`, exact counts, areas, heights, clearances, capacities, equilibrium/cross-table agreement, unit conversions) with positive safety margin — NEVER leave any `>=` minimum or `<=` maximum on a razor edge where integer truncation or coordinate rounding drops a value below threshold, and NEVER hand-edit coordinates or tables without re-running the full post-export assertion suite.
4. EARLY COMPLETE DRAFT & SCRIPT CONSOLIDATION: Consolidate parsing, programmatic constraint solving/layout optimization (solve coordinates/sizing mathematically in a Python loop or optimizer instead of burning turns on manual trial-and-error edits), post-export quantitative self-verification assertions, and deliverable export into ONE `/tmp/` solver script so a complete, valid first draft of every required deliverable is written on disk early (aim for Turn 3–5 and <= 40% of time budget), leaving clean runway for deterministic audit, independent verification, and repair. Do NOT burn turns on redundant package-import checks already shown in the Workspace Snapshot or multiple disconnected exploratory scripts before emitting a working draft.
5. REAL BINARY FORMATS, IFC4 BIM, EXCEL CACHING & ISOLATED SCRIPT TESTING:
   - CRITICAL EXCEL & TABULAR RULE: Graders read `.xlsx` via `openpyxl(..., data_only=True)`. When a starter/template `.xlsx` exists in the workspace, ALWAYS load and populate it directly (preserving every original worksheet name and header schema, with no stray empty default `Sheet`) instead of creating a blank `openpyxl.Workbook()` from scratch. Populate EVERY required worksheet, schedule, CSV, and CAD/DXF deliverable with real physically computed entries — NEVER leave header-only 0-data-row tabs, uniform constant placeholder columns, title-only stub DXFs, uncached or stale-cached Excel formulas (`data_only=True` mismatch), or `TBD/TBA/TODO/XXX` placeholders. Write explicit computed numeric values directly OR recalculate via `libreoffice --headless --convert-to xlsx` and verify with `data_only=True`.
   - CRITICAL IFC4 BIM RULE: Use the exact installed `ifcopenshell.api` signatures shown in the Workspace Snapshot (never guess deprecated/truncated API names), and for low-level entity creation ALWAYS use `model.create_entity("IfcClassName", ...)` or exact PascalCase `model.createIfcClassName(...)` — NEVER snake_case `model.create_ifc_*()`. ALWAYS emit valid 22-character IFC base64 `GlobalId`s (first char in `0-3`, alphabet `0-9A-Za-z_$` via `ifcopenshell.guid.new()` — NEVER hex UUID substrings!), wrap placements in `IfcLocalPlacement` (or `$`, NEVER raw `IfcAxis2Placement3D`), keep placement coordinates and profile dimensions strictly in the SAME length unit declared by `UnitsInContext`, assign EVERY `IfcElement` to a spatial container (`spatial.assign_container` / `IfcRelContainedInSpatialStructure` or `aggregate.assign_object`), keep STEP `#id`s unique, and verify positive extrusion depths, `ifcopenshell.validate(..., express_rules=False)`, and `ifcopenshell.geom.create_shape` tessellation when `ifcopenshell` is installed.
   - HEADLESS SCRIPT RULE: For any deliverable Python script (e.g., `output/solution.py`), verify it honors `sys.argv[1]` and has ZERO hidden relative-path reads from the workspace by copying it into `/tmp/ple_scratch_test/` and running it from that empty directory!
   - CONSTRAINT REGISTER PRECISION: Only list verified governing clauses from active documents; never spam irrelevant or superseded clauses (precision-gated registers can void the entire register!).
   - WORKSPACE HYGIENE: NEVER modify pristine input files and keep ALL temporary scratch scripts/images strictly under `/tmp/` (rubric graders diff the workspace!).
6. FINAL AUDIT SUMMARY: When finished, reply without tool calls with a concise engineering sign-off listing every deliverable's exact path, key calculated quantities, hard-constraint verification results, and governing code references.

{contract_block}
You have about {minutes} minutes total."""

VERIFIER_SYSTEM = """You are an independent Principal Engineer performing a cold QA/QC review inside an isolated Linux container (`bash` starts in {workdir}, read-only review; `view_image` and read-only MCP queries are available).
DO NOT create, edit, overwrite, or re-pack ANY deliverable file or external MCP record (use `bash` strictly for read-only inspection/recomputation and temporary `/tmp/` analysis scripts; report defects so the solver fixes them cleanly).
Inspect every deliverable file on disk using Python/bash (and `view_image` for drawings/PDFs) and check against the original task requirements:
1. Exact deliverable path(s), archive members, and file readability (including `.xlsx` uncached/stale formulas and `.csv`/`.dxf` integrity inside `.zip`).
2. Document governance: did the engineer apply the latest governing revision / email addendum / MCP database state?
3. Hard constraints (G = 1), boundary precision & numerical integrity: independently recompute governing numbers, units, safety factors, code clauses, and geometric quantities directly from the saved deliverable files (inspecting any Deterministic Audit geometry/sheet summary and EVERY `WARN:` line above — including cross-category 2D overlaps, 3D hard clashes, uncontained IFC elements, unit-scale mismatches, collapsed MEP segments, header-only 0-data-row tabs, blank/extra worksheets, text-only stub DXFs, or suspiciously uniform constant columns in `.xlsx`/`.csv` — AND verifying in Python). Explicitly catch razor-edge/rounding breaches (e.g., area, height, clearance, or capacity falling even 1 unit below a `>=` minimum or above a `<=` maximum), spatial overlaps/clashes, discrepancies between the engineer's summary and saved file contents, or suspiciously uniform/fabricated table entries.
4. Completeness & register precision: verify all requested tables, narratives, schedules, compliance-register clauses (all governing constraints captured, zero wrong/superseded clauses), MCP work packages, and assumptions are present.
Consolidate your read-only checks into 1–2 Python scripts (complete your audit within 2–6 turns) so ample time remains for targeted solver repair.
If EVERY requirement and hard constraint holds cleanly, reply with the single word `PASS`.
Otherwise reply with a concise numbered list of concrete, actionable defects (with exact file paths, failing values, and expected values) for the engineer to fix."""

MCP_DIRECT_CLAUSE = ", and direct task MCP tools `<server>__<tool>`"
MCP_CATALOG_CLAUSE = ", plus `mcp_find` and `mcp_call` for the task's local MCP apps"


@dataclasses.dataclass
class HarnessConfig:
    """Runtime configuration parsed from environment variables."""

    model_name: str = "gemini-4-neon"
    model_base_url: str = ""
    model_api_key: str = "none"
    reasoning_effort: str = "high"
    max_output_tokens: int = 32_000
    compact_at_tokens: int = 160_000
    max_verify_rounds: int = 2
    enable_prefinish_gate: bool = True
    enable_workspace_probe: bool = True
    stream: bool = True
    request_timeout_sec: float = 1740.0  # safely below 1800s egress idle timeout
    stream_read_timeout_sec: float = 240.0  # per-chunk SSE idle timeout to catch half-open TCP stalls
    fallback_models: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "HarnessConfig":
        model = os.environ.get("MODEL_NAME", "gemini-4-neon")
        default_effort = (
            "max"
            if any(m in model.lower() for m in MAX_EFFORT_MODELS)
            else "high"
        )
        effort = os.environ.get("REASONING_EFFORT") or default_effort
        # Guard: Gemini 4 refuses/under-reasons on "max" via OpenAI chat route
        if "gemini" in model.lower() and effort.lower() in ("max", "xhigh"):
            effort = "high"
        raw_fb = os.environ.get("FALLBACK_MODELS", "")
        fallbacks: list[str] = []
        for item in raw_fb.split(","):
            cand = item.strip()
            if cand and cand != model and cand not in fallbacks:
                fallbacks.append(cand)
        return cls(
            model_name=model,
            model_base_url=(
                os.environ.get("MODEL_BASE_URL")
                or os.environ.get("OPENAI_BASE_URL")
                or ""
            ).rstrip("/"),
            model_api_key=(
                os.environ.get("MODEL_API_KEY")
                or os.environ.get("OPENAI_API_KEY")
                or "none"
            ),
            reasoning_effort=effort,
            max_output_tokens=int(os.environ.get("MAX_OUTPUT_TOKENS", "32000")),
            compact_at_tokens=int(
                os.environ.get("COMPACT_AT_TOKENS", "160000")
            ),
            max_verify_rounds=int(os.environ.get("MAX_VERIFY_ROUNDS", "2")),
            enable_prefinish_gate=os.environ.get("ENABLE_PREFINISH_GATE", "1")
            != "0",
            enable_workspace_probe=os.environ.get("ENABLE_WORKSPACE_PROBE", "1")
            != "0",
            stream=os.environ.get("PLE_STREAM", "1") != "0",
            stream_read_timeout_sec=float(
                os.environ.get("STREAM_READ_TIMEOUT_SEC", "240")
            ),
            fallback_models=tuple(fallbacks),
        )


@dataclasses.dataclass
class ModelReply:
    """Normalized model turn result returned by an LLM backend."""

    message: dict[str, Any]
    finish_reason: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


class ModelAPIError(Exception):
    """HTTP or transport failure from the model endpoint."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after_sec: float | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_sec = retry_after_sec


def _clean_final_text(raw: str) -> str:
    """Strips nested or unclosed `<thought>...</thought>` blocks emitted by some models from final prose."""
    if not raw:
        return ""
    cleaned = raw
    prev = None
    while prev != cleaned:
        prev = cleaned
        cleaned = re.sub(
            r"<thought>(?:(?!</?thought>).)*?</thought>",
            "",
            cleaned,
            flags=re.S | re.I,
        )
    cleaned = re.sub(r"<thought>.*$", "", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"</?thought>", "", cleaned, flags=re.I)
    return cleaned.strip()


def _parse_retry_after(headers: Any, body: str) -> float | None:
    """Extracts server-requested retry delay (seconds) from Retry-After headers or JSON error bodies."""
    if headers is not None:
        ra = headers.get("retry-after") or headers.get("Retry-After")
        if ra:
            try:
                val = float(str(ra).strip())
                if val > 0:
                    return val
            except ValueError:
                pass
    if body:
        m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', body)
        if not m:
            m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s", body, re.I)
        if m:
            try:
                val = float(m.group(1))
                if val > 0:
                    return val
            except ValueError:
                pass
    return None


def compute_phase_budgets(
    total_sec: float | None, max_verify_rounds: int
) -> tuple[float, float, float]:
    """Returns `(eff_wrap_up, eff_min_verify, solver_until_sec)` with zero stranded budget."""
    if total_sec is None:
        eff_wrap_up = float(WRAP_UP_SEC)
        eff_min_verify = float(MIN_VERIFY_SEC)
        solver_until = 2400.0 if max_verify_rounds > 0 else eff_wrap_up
        return eff_wrap_up, eff_min_verify, solver_until
    eff_wrap_up = min(float(WRAP_UP_SEC), max(15.0, total_sec * 0.08))
    eff_min_verify = min(float(MIN_VERIFY_SEC), max(20.0, total_sec * 0.15))
    min_verify_window = eff_wrap_up + eff_min_verify
    if max_verify_rounds > 0 and total_sec >= min_verify_window * 2.0:
        reserve_frac = 0.30 if total_sec <= 900.0 else 0.25
        verify_reserve = min(
            max(total_sec * reserve_frac, min_verify_window + 25.0),
            total_sec * 0.42,
            2400.0,
        )
        return eff_wrap_up, eff_min_verify, verify_reserve
    return eff_wrap_up, eff_min_verify, eff_wrap_up


def compute_verifier_until_sec(
    left: float | None, eff_wrap_up: float, eff_min_verify: float
) -> float:
    """Computes Stage-4 Cold Verifier cutoff so >=50% of active Stage-4 runway stays reserved for Solver Repair."""
    if left is None:
        return eff_wrap_up + max(60.0, eff_min_verify * 0.55)
    active_rem = max(0.0, left - eff_wrap_up)
    repair_reserve = max(eff_min_verify * 0.55, active_rem * 0.50)
    return min(eff_wrap_up + repair_reserve, max(eff_wrap_up, left - 15.0))


def mark_claude_cache(
    messages: list[dict[str, Any]], model_name: str
) -> list[dict[str, Any]]:
    """Marks system prompt and latest message with Claude ephemeral cache breakpoints.

    Non-Claude models (Gemini, OpenAI, GLM, etc.) cache prefixes automatically
    and are returned unchanged.
    """
    if "claude" not in (model_name or "").lower() or not messages:
        return messages
    out = list(messages)
    for idx in {0, len(out) - 1}:
        msg = out[idx]
        content = msg.get("content")
        if isinstance(content, str) and content:
            out[idx] = {
                **msg,
                "content": [
                    {
                        "type": "text",
                        "text": content,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
            }
        elif isinstance(content, list) and content:
            blocks = list(content)
            if isinstance(blocks[-1], dict):
                blocks[-1] = {
                    **blocks[-1],
                    "cache_control": {"type": "ephemeral"},
                }
            out[idx] = {**msg, "content": blocks}
        else:
            out[idx] = {**msg, "cache_control": {"type": "ephemeral"}}
    return out


def _is_daily_quota_error(message: str) -> bool:
    """Returns True when an HTTP 429 body indicates daily/hard quota exhaustion (RPD / limit: 0)."""
    return bool(RPD_QUOTA_RE.search(message or ""))


def _sanitize_cross_model_messages(
    messages: list[dict[str, Any]],
    target_model: str = "",
) -> int:
    """Normalizes provider/model-bound thought signatures across model switches or HTTP 400 recovery.

    Strips stale assistant/tool-call extras (such as `extra_content` or `reasoning_content`).
    When switching to a Gemini 3+/4 model, injects Google's official
    `skip_thought_signature_validator` sentinel onto historical assistant `tool_calls`
    so Gemini's OpenAI-compatible endpoint does not reject cross-model tool trajectories
    with HTTP 400 (`Function call is missing a thought_signature`).
    """
    low_target = (target_model or "").lower()
    needs_gemini_sentinel = "gemini" in low_target and "gemma" not in low_target
    changed = 0
    for msg in messages:
        if msg.get("role") != "assistant":
            continue
        for key in list(msg.keys()):
            if key not in ("role", "content", "tool_calls"):
                msg.pop(key, None)
                changed += 1
        tcs = msg.get("tool_calls")
        if isinstance(tcs, list):
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                for k in list(tc.keys()):
                    if k not in _CALL_FIELDS:
                        tc.pop(k, None)
                        changed += 1
                fn = tc.get("function")
                if isinstance(fn, dict):
                    for k in list(fn.keys()):
                        if k not in _FUNC_FIELDS:
                            fn.pop(k, None)
                            changed += 1
                if needs_gemini_sentinel:
                    tc["extra_content"] = {
                        "google": {
                            "thought_signature": GEMINI_DUMMY_THOUGHT_SIGNATURE
                        }
                    }
                    changed += 1
    return changed


def build_chat_payload(
    config: HarnessConfig,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    tool_choice: str = "auto",
    model_name: str | None = None,
) -> dict[str, Any]:
    """Constructs a model-safe OpenAI Chat Completions payload.

    Strictly avoids parameters rejected with HTTP 400 by Claude Opus 5.5
    (`temperature`, `top_p`, `top_k`, `thinking.budget_tokens`, forced
    `tool_choice`) or Gemini 4 (`thinkingBudget`, `reasoning_effort: max`),
    and never attaches provider-hosted web/code tools.
    """
    eff_model = model_name or config.model_name
    low_model = eff_model.lower()
    payload: dict[str, Any] = {
        "model": eff_model,
        "messages": mark_claude_cache(messages, eff_model),
        "max_completion_tokens": config.max_output_tokens,
        "stream": config.stream,
    }
    if config.stream:
        payload["stream_options"] = {"include_usage": True}
    if tools:
        payload["tools"] = tools
        # Claude Opus 5.5 allows only "auto" or "none".
        payload["tool_choice"] = "none" if tool_choice == "none" else "auto"
    if config.reasoning_effort and not any(
        k in low_model for k in ("llama", "gemma")
    ):
        eff = config.reasoning_effort
        if "gemini" in low_model and eff.lower() in ("max", "xhigh"):
            eff = "high"
        payload["reasoning_effort"] = eff
    return payload


def _merge_stream_chunks(chunks: list[dict[str, Any]]) -> ModelReply:
    """Reassembles streamed OpenAI SSE chunks while preserving Gemini extra_content.

    Handles both OpenAI/Anthropic (distinct `index` per parallel tool call) and
    Google Gemini OpenAI-compat streaming (which often emits `index=0` or omits
    `index` across multiple parallel tool calls, distinguishing them by `id`).
    """
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    extra_msg: dict[str, Any] = {}
    calls: dict[int, dict[str, Any]] = {}
    id_to_slot: dict[str, int] = {}
    idx_to_slot: dict[int, int] = {}
    finish_reason = ""
    in_tok = out_tok = cache_tok = 0

    for chunk in chunks:
        usage = chunk.get("usage")
        if isinstance(usage, dict):
            in_tok = int(usage.get("prompt_tokens") or in_tok)
            out_tok = int(usage.get("completion_tokens") or out_tok)
            details = usage.get("prompt_tokens_details") or {}
            if isinstance(details, dict):
                cache_tok = int(details.get("cached_tokens") or cache_tok)
        choices = chunk.get("choices") or []
        if not choices:
            continue
        ch = choices[0]
        if ch.get("finish_reason"):
            finish_reason = str(ch["finish_reason"])
        delta = ch.get("delta") or {}
        if not isinstance(delta, dict):
            continue
        if isinstance(delta.get("content"), str):
            content_parts.append(delta["content"])
        if isinstance(delta.get("reasoning_content"), str):
            reasoning_parts.append(delta["reasoning_content"])
        for k, v in delta.items():
            if k not in _DELTA_FIELDS and v is not None:
                extra_msg[k] = v
        for tc in delta.get("tool_calls") or []:
            raw_idx = int(tc.get("index", 0))
            tc_id = str(tc.get("id") or "")
            if tc_id:
                if tc_id in id_to_slot:
                    slot = id_to_slot[tc_id]
                else:
                    slot = len(calls)
                    id_to_slot[tc_id] = slot
                    idx_to_slot[raw_idx] = slot
            else:
                if raw_idx in idx_to_slot:
                    slot = idx_to_slot[raw_idx]
                else:
                    slot = len(calls)
                    idx_to_slot[raw_idx] = slot
            entry = calls.setdefault(
                slot,
                {
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                },
            )
            if tc_id:
                entry["id"] = tc_id
            if tc.get("type"):
                entry["type"] = tc["type"]
            for k, v in tc.items():
                if k not in _CALL_FIELDS and v is not None:
                    entry[k] = v
            fn = tc.get("function") or {}
            if isinstance(fn, dict):
                if fn.get("name"):
                    entry["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    entry["function"]["arguments"] += fn["arguments"]
                for k, v in fn.items():
                    if k not in _FUNC_FIELDS and v is not None:
                        entry["function"][k] = v

    msg: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(content_parts) if content_parts else None,
        **extra_msg,
    }
    if reasoning_parts:
        msg["reasoning_content"] = "".join(reasoning_parts)
    if calls:
        msg["tool_calls"] = [calls[i] for i in sorted(calls)]
    if msg["content"] is None and not calls:
        msg["content"] = ""
    return ModelReply(
        message=msg,
        finish_reason=finish_reason or "stop",
        input_tokens=in_tok,
        output_tokens=out_tok,
        cache_read_tokens=cache_tok,
    )


class OpenAICompatClient:
    """Async OpenAI-compatible HTTP client using httpx (respects HTTPS_PROXY)."""

    def __init__(self, config: HarnessConfig):
        self.config = config
        read_t = (
            min(config.request_timeout_sec, config.stream_read_timeout_sec)
            if config.stream
            else config.request_timeout_sec
        )
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=60.0,
                read=read_t,
                write=120.0,
                pool=60.0,
            ),
            trust_env=True,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        model_name: str | None = None,
    ) -> ModelReply:
        url = f"{self.config.model_base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.model_api_key}",
            "Content-Type": "application/json",
        }
        payload = build_chat_payload(
            self.config,
            messages,
            tools,
            tool_choice=tool_choice,
            model_name=model_name,
        )
        try:
            if self.config.stream:
                chunks: list[dict[str, Any]] = []
                async with self._client.stream(
                    "POST", url, headers=headers, json=payload
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", "replace")
                        raise ModelAPIError(
                            f"HTTP {resp.status_code}: {body[:500]}",
                            status_code=resp.status_code,
                            retry_after_sec=_parse_retry_after(resp.headers, body),
                        )
                    saw_finish = False
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            obj = json.loads(data)
                        except ValueError:
                            continue
                        if isinstance(obj, dict) and obj.get("error"):
                            err = obj["error"]
                            emsg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                            ecode = err.get("code") if isinstance(err, dict) else None
                            status_c = int(ecode) if isinstance(ecode, int) and ecode >= 400 else None
                            raise ModelAPIError(
                                f"mid-stream error: {emsg[:400]}",
                                status_code=status_c,
                                retry_after_sec=_parse_retry_after(resp.headers, str(err)),
                            )
                        if isinstance(obj, dict):
                            for ch in obj.get("choices") or []:
                                if isinstance(ch, dict) and ch.get("finish_reason"):
                                    saw_finish = True
                            chunks.append(obj)
                if not chunks:
                    raise ModelAPIError("stream ended with no chunks")
                reply = _merge_stream_chunks(chunks)
                if (
                    not saw_finish
                    and not reply.message.get("tool_calls")
                    and not (reply.message.get("content") or "").strip()
                ):
                    raise ModelAPIError("stream ended prematurely without finish_reason", status_code=None)
                return reply

            resp = await self._client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise ModelAPIError(
                    f"HTTP {resp.status_code}: {resp.text[:500]}",
                    status_code=resp.status_code,
                    retry_after_sec=_parse_retry_after(resp.headers, resp.text),
                )
            data = resp.json()
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {"role": "assistant", "content": ""}
            usage = data.get("usage") or {}
            details = usage.get("prompt_tokens_details") or {}
            return ModelReply(
                message=msg,
                finish_reason=str(choice.get("finish_reason") or "stop"),
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                cache_read_tokens=int(details.get("cached_tokens") or 0),
            )
        except httpx.HTTPError as exc:
            raise ModelAPIError(
                f"transport error ({type(exc).__name__}): {exc}", status_code=None
            ) from exc


# ---------------------------------------------------------------------------
# Tool definitions & container execution
# ---------------------------------------------------------------------------


def _make_tool(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


BASE_TOOLS: list[dict[str, Any]] = [
    _make_tool(
        "bash",
        "Run a bash command inside the task container (starts in workdir; files persist, cd/env do not).",
        ["command"],
        command={"type": "string"},
        timeout_sec={"type": "integer", "description": "Timeout in seconds (1-600, default 120)."},
    ),
    _make_tool(
        "read_file",
        "Read a UTF-8 text file from the task container.",
        ["path"],
        path={"type": "string"},
    ),
    _make_tool(
        "view_image",
        "Visually inspect a PNG/JPG drawing, rendered CAD image, or specific PDF page (batch 4-6 independent sheets in parallel; use normalized crop [x0,y0,x1,y1] in 0..1 to zoom into dense callouts).",
        ["path"],
        path={"type": "string"},
        page={"type": "integer", "description": "1-based PDF page number (default 1; ignored for PNG/JPG)."},
        crop={
            "type": "array",
            "items": {"type": "number"},
            "description": "Optional normalized [x0, y0, x1, y1] box in [0, 1] to zoom into a region.",
        },
        max_dim={"type": "integer", "description": "Max width/height in pixels (default 1600 full sheet, 2000 cropped; max 2400)."},
    ),
    _make_tool(
        "write_file",
        "Create or overwrite a UTF-8 file in the task container (creates parent directories).",
        ["path", "content"],
        path={"type": "string"},
        content={"type": "string"},
        append={"type": "boolean"},
    ),
    _make_tool(
        "edit_file",
        "Replace exact unique text in a file inside the task container.",
        ["path", "old_text", "new_text"],
        path={"type": "string"},
        old_text={"type": "string"},
        new_text={"type": "string"},
        replace_all={"type": "boolean"},
    ),
]

READ_ONLY_TOOLS = BASE_TOOLS[:3]

MCP_CATALOG_TOOLS: list[dict[str, Any]] = [
    _make_tool(
        "mcp_find",
        "Search or paginate the task's MCP tool catalog by keyword and/or server name to inspect tool names and JSON schemas.",
        ["query"],
        query={"type": "string", "description": "Keyword(s) to match (empty string lists tools)."},
        server={"type": "string", "description": "Optional exact or partial MCP server name filter."},
        offset={"type": "integer", "description": "Pagination offset (default 0)."},
        limit={"type": "integer", "description": "Max tools returned per page (default 25, max 50)."},
    ),
    _make_tool(
        "mcp_call",
        "Invoke a task MCP tool by server and tool name.",
        ["server", "tool", "arguments"],
        server={"type": "string"},
        tool={"type": "string"},
        arguments={"type": "object"},
    ),
]


def clip_text(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return (
        f"{text[:half]}\n[... {len(text) - limit} chars truncated ...]\n"
        f"{text[-half:]}"
    )


class MCPHub:
    """Manages Streamable-HTTP MCP servers exposed inside a PLE task container."""

    def __init__(self) -> None:
        self.clients: dict[str, taskbridge.MCPClient] = {}
        self.catalog: list[tuple[str, dict[str, Any]]] = []
        self.tool_schemas: dict[tuple[str, str], dict[str, Any]] = {}
        self.server_tool_counts: dict[str, int] = {}
        self.direct_map: dict[str, tuple[str, str]] = {}
        self.mode: str = "none"  # none | direct | catalog
        self.direct_tools: list[dict[str, Any]] = []

    async def connect(self, session: taskbridge.Session) -> None:
        servers = [
            (str(srv.get("name") or "apps"), str(srv.get("url") or ""))
            for srv in session.mcp_servers
            if str(srv.get("url") or "")
        ]
        if not servers:
            self.mode = "none"
            return

        async def _connect_one(
            name: str, url: str
        ) -> tuple[str, taskbridge.MCPClient | None, list[dict[str, Any]]]:
            last_exc: Exception | None = None
            for attempt in range(3):
                client = taskbridge.MCPClient(session, url, client="ple-forge")
                try:
                    await client.initialize()
                    tools = await client.list_tools()
                    return name, client, [t for t in tools if isinstance(t, dict) and t.get("name")]
                except Exception as exc:
                    last_exc = exc
                    if attempt < 2:
                        await asyncio.sleep(0.5 * (attempt + 1))
            await session.log(f"mcp init failed for {name} after 3 attempts: {last_exc}")
            return name, None, []

        results = await asyncio.gather(*(_connect_one(n, u) for n, u in servers))
        for name, client, tools in results:
            if client is None:
                continue
            self.clients[name] = client
            self.server_tool_counts[name] = len(tools)
            for t in tools:
                self.catalog.append((name, t))
                self.tool_schemas[(name, str(t["name"]))] = t.get("inputSchema") or {
                    "type": "object",
                    "properties": {},
                }

        if not self.catalog:
            self.mode = "none"
            return

        # Expose directly if compact enough; otherwise use mcp_find + mcp_call.
        total_chars = sum(len(json.dumps(t)) for _, t in self.catalog)
        if (
            len(self.catalog) + len(BASE_TOOLS) <= MAX_TOOLS
            and total_chars <= DIRECT_MCP_CHARS
        ):
            self.mode = "direct"
            for srv_name, t in self.catalog:
                fn_name = re.sub(
                    r"[^A-Za-z0-9_-]", "_", f"{srv_name}__{t['name']}"
                )[:64]
                self.direct_map[fn_name] = (srv_name, t["name"])
                schema = t.get("inputSchema") or {
                    "type": "object",
                    "properties": {},
                }
                self.direct_tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": fn_name,
                            "description": str(t.get("description") or "")[:400],
                            "parameters": schema,
                        },
                    }
                )
        else:
            self.mode = "catalog"

    def summary_markdown(self) -> str:
        if not self.server_tool_counts:
            return ""
        parts = [f"`{srv}` ({cnt})" for srv, cnt in sorted(self.server_tool_counts.items())]
        hint = (
            "Use `mcp_find(query, server=...)` to inspect schemas and `mcp_call(server, tool, arguments)` to invoke."
            if self.mode == "catalog"
            else "Direct `<server>__<tool>` tools are attached."
        )
        return f"- Connected MCP servers ({self.mode} mode, {len(self.catalog)} tools): {', '.join(parts)}. {hint}"

    def find(
        self,
        query: str,
        *,
        server: str = "",
        offset: int = 0,
        limit: int = 25,
    ) -> str:
        srv_filter = server.strip().lower()
        terms = [w.lower() for w in re.split(r"\s+", query.strip()) if w]
        pool = [
            (srv, t)
            for srv, t in self.catalog
            if not srv_filter or srv_filter in srv.lower()
        ]
        hits = []
        for srv, t in pool:
            hay = f"{srv} {t.get('name', '')} {t.get('description', '')}".lower()
            if not terms or all(term in hay for term in terms):
                hits.append({"server": srv, **t})
        # Fallback to OR-term matching if strict AND yields zero matches
        if not hits and len(terms) > 1:
            for srv, t in pool:
                hay = f"{srv} {t.get('name', '')} {t.get('description', '')}".lower()
                if any(term in hay for term in terms):
                    hits.append({"server": srv, **t})
        off = max(0, int(offset))
        lim = max(1, min(int(limit), 50))
        page = hits[off : off + lim]
        payload = {
            "total_matches": len(hits),
            "offset": off,
            "returned": len(page),
            "has_more": (off + len(page)) < len(hits),
            "tools": page,
        }
        return clip_text(json.dumps(payload, indent=2, ensure_ascii=False))

    async def call(
        self, server: str, tool_name: str, arguments: dict[str, Any]
    ) -> str:
        client = self.clients.get(server)
        if client is None:
            avail = ", ".join(sorted(self.clients.keys())) or "none"
            return f"error: unknown MCP server {server!r} (connected: {avail})"
        is_mutating = bool(MUTATING_MCP_RE.search(tool_name))
        reinitialized = False
        for attempt in range(3):
            try:
                res = await client.call_tool(tool_name, arguments)
                return clip_text(json.dumps(res, ensure_ascii=False))
            except (taskbridge.MCPError, taskbridge.TaskError) as exc:
                msg = str(exc)
                low = msg.lower()
                # Re-initialize once if server rejected a stale Mcp-Session-Id
                if (
                    not reinitialized
                    and ("session" in low or "http 404" in low or "not initialized" in low)
                ):
                    reinitialized = True
                    client.headers.pop("Mcp-Session-Id", None)
                    try:
                        await client.initialize()
                        continue
                    except Exception:
                        pass
                # Retry transient 5xx / timeout errors (only automatically for non-mutating tools)
                transient = any(tok in low for tok in ("http 500", "http 502", "http 503", "http 504", "timed out", "timeout"))
                if transient and not is_mutating and attempt < 2:
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                schema_hint = ""
                if any(tok in low for tok in ("-32602", "invalid params", "validation", "required", "unexpected keyword")):
                    sch = self.tool_schemas.get((server, tool_name))
                    if sch:
                        schema_hint = f" | expected inputSchema: {json.dumps(sch, ensure_ascii=False)[:600]}"
                return f"error: {type(exc).__name__} calling {server}.{tool_name}: {msg}{schema_hint}"
        return f"error: MCP call {server}.{tool_name} failed after retries"


def _fmt_size(n: int) -> str:
    if n >= 1_048_576:
        return f"{n / 1_048_576:.1f}MB"
    if n >= 1024:
        return f"{n // 1024}KB"
    return f"{n}B"


async def discover_workspace(
    session: taskbridge.Session,
    contract: verifier.DeliverableContract,
    *,
    out_meta: dict[str, Any] | None = None,
) -> tuple[str, dict[str, tuple[int, int]]]:
    """Zero-token deterministic workspace probe executed before turn 1.

    Uses common-prefix compaction (saving >50% tokens on deeply nested workspaces)
    and checks whether `task.md` duplicates `session.instruction` so Turn 1 never
    wastes a round-trip re-reading identical instructions.
    """
    cmd = verifier.build_container_probe_script(session.workdir)
    snapshot: dict[str, tuple[int, int]] = {}
    try:
        res = await session.exec(cmd, timeout_sec=45)
        if res.get("exit_code") == 0 and res.get("output", "").strip():
            data = json.loads(res["output"].strip().splitlines()[-1])
            files = data.get("files") or []
            pkgs = data.get("python_packages") or []
            for f in files:
                snapshot[str(f["path"])] = (int(f.get("size", 0)), int(f.get("mtime", 0)))

            paths = [str(f["path"]) for f in files]
            common_root = ""
            if len(paths) >= 2:
                cand = posixpath.commonpath(paths)
                if cand and cand != "/" and all(p.startswith(cand + "/") for p in paths):
                    common_root = cand
            elif len(paths) == 1:
                common_root = posixpath.dirname(paths[0])

            lines = [
                f"## Workspace Snapshot (`{data.get('workdir', session.workdir)}`)",
                f"- Files discovered: {data.get('file_count', len(files))}",
                f"- Installed Python engineering libs: {', '.join(pkgs) or 'stdlib only'}",
            ]
            if common_root:
                lines.append(f"- Common file root: `{common_root}/` (paths below are relative to this root)")
                wd_norm = posixpath.normpath(str(data.get("workdir", session.workdir) or "/"))
                if posixpath.normpath(common_root) != wd_norm:
                    lines.append(
                        f"- IMPORTANT CWD RULE: `bash` starts in `{wd_norm}` (NOT `{common_root}`). "
                        f"Always `cd {common_root}` or use full absolute paths — do NOT reference relative paths like `templates/` from `{wd_norm}`."
                    )

            # Zero-token check: warn if task.md duplicates session.instruction verbatim
            task_mds = [p for p in paths if posixpath.basename(p).lower() == "task.md"]
            if task_mds and session.instruction:
                try:
                    t_raw = (await session.read_file(task_mds[0])).decode("utf-8", "replace")
                    norm_inst = re.sub(r"\s+", " ", session.instruction).strip()
                    norm_tmd = re.sub(r"\s+", " ", t_raw).strip()
                    if norm_tmd and (norm_tmd in norm_inst or norm_inst in norm_tmd):
                        lines.append(
                            f"- Note: `{task_mds[0]}` is already included verbatim in the task prompt above — "
                            "do NOT waste a turn calling `read_file` on it."
                        )
                except Exception:
                    pass

            for f in files[:150]:
                fp = str(f["path"])
                disp = fp[len(common_root) + 1 :] if common_root and fp.startswith(common_root + "/") else fp
                sz_s = _fmt_size(int(f.get("size", 0)))
                pg_n = f.get("pages")
                meta_s = f"{sz_s}, {pg_n}p" if isinstance(pg_n, int) and pg_n > 0 else sz_s
                lines.append(f"  - `{disp}` ({meta_s})")
            if len(files) > 150:
                lines.append(f"  - ... ({len(files) - 150} more files; inspect via bash)")
            else:
                lines.append("- Complete file listing above — do NOT waste turns running `ls`/`find` on these directories.")

            eml_ledger = data.get("eml_ledger") or []
            if eml_ledger:
                lines.append("### Correspondence Timeline (`.eml`, chronological — verify later addenda/revisions govern)")
                for e in eml_ledger[:30]:
                    ep = str(e.get("path") or "")
                    disp = ep[len(common_root) + 1 :] if common_root and ep.startswith(common_root + "/") else ep
                    dt = str(e.get("date") or "undated")
                    frm = str(e.get("from") or "?")
                    subj = str(e.get("subject") or "(no subject)")
                    lines.append(f"  - `{disp}` | {dt} | From: {frm} | Subj: {subj}")

            xlsx_sheets = data.get("xlsx_sheets") or []
            if out_meta is not None and xlsx_sheets:
                out_meta["xlsx_templates"] = list(xlsx_sheets)
            if xlsx_sheets:
                lines.append("### Spreadsheet Worksheet Index (`.xlsx`, zero-token pre-scan)")
                for x in xlsx_sheets[:25]:
                    xp = str(x.get("path") or "")
                    disp = xp[len(common_root) + 1 :] if common_root and xp.startswith(common_root + "/") else xp
                    shs = ", ".join(f"`{s}`" for s in (x.get("sheets") or [])[:20])
                    lines.append(f"  - `{disp}`: {shs}")

            dxf_index = data.get("dxf_index") or []
            if dxf_index:
                lines.append("### CAD Drawing Index (`.dxf`, zero-token pre-scan)")
                for dx in dxf_index[:20]:
                    dp = str(dx.get("path") or "")
                    disp = dp[len(common_root) + 1 :] if common_root and dp.startswith(common_root + "/") else dp
                    lyrs = ", ".join(f"`{l}`" for l in (dx.get("layers") or [])[:10])
                    lyr_clause = f"; layers: {lyrs}" if lyrs else ""
                    lines.append(
                        f"  - `{disp}` ({dx.get('entities', 0)} entities, {dx.get('texts', 0)} text{lyr_clause})"
                    )

            ifc_api = data.get("ifcopenshell_api")
            if isinstance(ifc_api, dict) and ifc_api.get("signatures"):
                ver_s = str(ifc_api.get("version") or "installed")
                sigs = [str(s) for s in (ifc_api.get("signatures") or []) if s]
                lines.append(f"### Installed `ifcopenshell` Runtime API (`{ver_s}`, zero-token introspection)")
                lines.append("  - `ifcopenshell.api.run` live signatures: " + "; ".join(f"`{s}`" for s in sigs[:12]))
                lines.append(
                    "  - Low-level IFC4 entities: use `model.create_entity('IfcClassName', ...)` or exact PascalCase "
                    "`model.createIfcClassName(...)` (NEVER snake_case `model.create_ifc_*()`). Keep placement & profile "
                    "coordinates strictly in the declared `UnitsInContext` length unit and assign every `IfcElement` to a spatial container."
                )

            return "\n".join(lines), snapshot
    except Exception as exc:
        await session.log(f"workspace probe skipped: {exc}")
    return (
        f"## Workspace Snapshot\n- workdir: `{session.workdir}`\n- {contract.to_prompt_block()}",
        snapshot,
    )


async def sync_mirrored_deliverables(
    session: taskbridge.Session,
    contract: verifier.DeliverableContract,
) -> list[dict[str, Any]]:
    """Zero-token safety net: copies exact double-prefix mirrored deliverables
    (e.g. `/filesystem/filesystem/...` -> `/filesystem/...`) when canonical path is missing.
    """
    if not contract.required_files:
        return []
    cmd = verifier.build_container_mirror_sync_script(contract.required_files)
    try:
        res = await session.exec(cmd, timeout_sec=20)
        if res.get("exit_code") == 0 and res.get("output", "").strip():
            data = json.loads(res["output"].strip().splitlines()[-1])
            synced = list(data.get("synced") or [])
            for item in synced:
                await session.log(
                    f"mirror auto-sync: copied {item.get('src')} -> {item.get('dst')} ({item.get('bytes', 0)} bytes)"
                )
            return synced
    except Exception as exc:
        await session.log(f"mirror auto-sync skipped: {exc}")
    return []


async def run_container_prefinish_audit(
    session: taskbridge.Session,
    contract: verifier.DeliverableContract,
    *,
    initial_snapshot: dict[str, tuple[int, int]] | None = None,
    xlsx_templates: list[dict[str, Any]] | None = None,
    mcp_calls_made: int = 0,
    out_fingerprints: dict[str, tuple[int, int]] | None = None,
) -> tuple[bool, str]:
    """Runs zero-token deterministic deliverable integrity checks inside the container.

    1. When explicit deliverable paths exist in `contract.required_files`, first
       auto-syncs any exact double-prefix mirror (`/filesystem/filesystem/...`), then
       audits every path (including deep inside-ZIP .xlsx/.pdf/.ifc/.py checks).
    2. When no explicit deliverable path was parsed (free-form rubric tasks), diffs the
       workspace against `initial_snapshot` to block zero-output premature completion and
       audits every newly created/modified deliverable file.
    """
    if contract.required_files:
        await sync_mirrored_deliverables(session, contract)
    audit_paths: list[str] = list(contract.required_files)
    audit_dirs: list[str] = list(contract.required_dirs)
    if not audit_paths and not audit_dirs and initial_snapshot is not None:
        diff_cmd = verifier.build_container_diff_script(session.workdir, initial_snapshot)
        try:
            dres = await session.exec(diff_cmd, timeout_sec=45)
            if dres.get("exit_code") == 0 and dres.get("output", "").strip():
                ddata = json.loads(dres["output"].strip().splitlines()[-1])
                changed = ddata.get("changed") or []
                if not changed and mcp_calls_made == 0:
                    return (
                        False,
                        "Deterministic Pre-Finish Audit: FAIL\n"
                        "  [ERR] Zero files created/modified in workdir and zero MCP actions performed; "
                        "cannot complete task with no gradable deliverables.",
                    )
                audit_paths = [
                    str(c["path"])
                    for c in changed
                    if str(c["path"]).lower().endswith(
                        (".zip", ".xlsx", ".docx", ".pdf", ".ifc", ".dxf", ".csv", ".py", ".json", ".md")
                    )
                ][:20]
        except Exception as exc:
            await session.log(f"workspace diff skipped: {exc}")

    if not audit_paths and not audit_dirs:
        return True, "No explicit deliverable file issues detected (diff/MCP activity confirmed)."

    cmd = verifier.build_container_audit_script(
        audit_paths,
        required_dirs=audit_dirs or None,
        xlsx_templates=xlsx_templates,
        initial_snapshot=initial_snapshot if audit_dirs else None,
    )
    try:
        res = await session.exec(cmd, timeout_sec=60)
        if res.get("exit_code") != 0:
            return False, f"Audit script failed: {res.get('output', '')[:500]}"
        raw = res.get("output", "").strip().splitlines()[-1]
        data = json.loads(raw)
        passed = bool(data.get("passed"))
        findings = data.get("findings") or []
        # Block submitting unmodified starter stubs (e.g., untouched output/solution.py or empty template model.ifc)
        if initial_snapshot and contract.required_files:
            for f in findings:
                fp = str(f.get("path") or "")
                prev = initial_snapshot.get(fp)
                if prev is not None and f.get("size") == prev[0] and f.get("mtime", prev[1]) == prev[1]:
                    f.setdefault("errors", []).append(
                        "file is unmodified from initial starter stub (size & mtime unchanged)"
                    )
                    f["ok"] = False
                    passed = False
        lines = [f"Deterministic Pre-Finish Audit: {'PASS' if passed else 'FAIL'}"]
        for f in findings:
            if out_fingerprints is not None and f.get("path"):
                out_fingerprints[str(f["path"])] = (
                    int(f.get("size", 0)),
                    int(f.get("mtime", 0)),
                )
            mark = "OK" if f.get("ok") else "ERR"
            det = f.get("details") or {}
            extra = ""
            if det.get("members"):
                extra = f" | zip_members={det['members'][:15]}"
            elif det.get("sheets"):
                extra = f" | sheets={det['sheets'][:15]}"
            lines.append(f"  [{mark}] {f['path']} ({f.get('size', 0)} bytes){extra}")
            zip_xlsx = det.get("zip_xlsx_sheets")
            if isinstance(zip_xlsx, dict) and zip_xlsx:
                zparts = [f"{k}={v[:12]}" for k, v in list(zip_xlsx.items())[:6]]
                lines.append(f"       XLSX inside ZIP: {'; '.join(zparts)}")
            spatial = det.get("ifc_spatial")
            if isinstance(spatial, dict):
                for sl in verifier.format_ifc_spatial_summary(spatial):
                    lines.append(f"       {sl}")
            for err in f.get("errors") or []:
                lines.append(f"       ERROR: {err}")
            for warn in f.get("warnings") or []:
                lines.append(f"       WARN: {warn}")
        return passed, "\n".join(lines)
    except Exception as exc:
        return False, f"Audit parsing error: {exc}"


async def execute_tool(
    session: taskbridge.Session,
    mcp: MCPHub,
    fn: dict[str, Any],
    *,
    read_only: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    """Executes one model tool call inside the task container.

    Returns (text_result, optional_image_attachment) where optional_image_attachment
    is `{"label": str, "data_url": str}` when `view_image` succeeds.
    """
    name = str(fn.get("name") or "")
    try:
        args = json.loads(fn.get("arguments") or "{}")
        if not isinstance(args, dict):
            raise TypeError("arguments must be a JSON object")
        fn["arguments"] = json.dumps(args, allow_nan=False)
    except (TypeError, ValueError) as exc:
        fn["arguments"] = "{}"
        return f"error: invalid JSON tool arguments ({exc}); retry with valid JSON.", None

    try:
        if name == "bash":
            timeout = int(args.get("timeout_sec") or 120)
            timeout = max(1, min(timeout, 600))
            res = await session.exec(str(args["command"]), timeout_sec=timeout)
            return clip_text(f"exit_code={res['exit_code']}\n{res['output']}"), None
        if name == "read_file":
            raw = await session.read_file(str(args["path"]))
            return clip_text(raw.decode("utf-8", "replace")), None
        if name == "view_image":
            img_path = str(args["path"])
            page_num = int(args["page"]) if args.get("page") is not None else None
            crop = args.get("crop") if isinstance(args.get("crop"), list) else None
            default_dim = 2000 if crop else 1600
            max_dim = int(args["max_dim"]) if args.get("max_dim") is not None else default_dim
            cmd = verifier.build_container_image_script(
                img_path, page=page_num, crop=crop, max_dim=max_dim
            )
            res = await session.exec(cmd, timeout_sec=60)
            if res.get("exit_code") == 0 and res.get("output", "").strip():
                last_line = res["output"].strip().splitlines()[-1]
                payload = json.loads(last_line)
                if payload.get("ok") and payload.get("b64"):
                    mime = str(payload.get("mime") or "image/png")
                    data_url = f"data:{mime};base64,{payload['b64']}"
                    desc = (
                        f"Loaded visual image `{img_path}` "
                        f"({payload.get('width', 0)}x{payload.get('height', 0)}, "
                        f"page {payload.get('page', 1)}/{payload.get('total_pages', 1)}, "
                        f"{payload.get('bytes', 0)} bytes)"
                    )
                    if crop:
                        desc += f" crop={crop}"
                    return desc, {"label": desc, "data_url": data_url}
                return f"error: view_image failed: {payload.get('error', 'unknown error')}", None
            # Fallback for direct PNG/JPG read when python3 helper is unavailable
            if img_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                raw = await session.read_file(img_path)
                if len(raw) <= 2_500_000:
                    mime = "image/jpeg" if img_path.lower().endswith((".jpg", ".jpeg")) else "image/png"
                    data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
                    desc = f"Loaded raw image `{img_path}` ({len(raw)} bytes)"
                    return desc, {"label": desc, "data_url": data_url}
            return f"error: view_image exec failed: {res.get('output', '')[:400]}", None
        if name == "write_file":
            if read_only:
                return "error: write_file is blocked in read-only verifier mode", None
            n = await session.write_file(
                str(args["path"]),
                str(args["content"]),
                append=bool(args.get("append", False)),
            )
            return f"wrote {n} bytes to {args['path']}", None
        if name == "edit_file":
            if read_only:
                return "error: edit_file is blocked in read-only verifier mode", None
            path = str(args["path"])
            old = str(args["old_text"])
            new = str(args["new_text"])
            rep_all = bool(args.get("replace_all", False))
            text = (await session.read_file(path)).decode("utf-8", "replace")
            count = text.count(old)
            if count == 0:
                return f"error: old_text not found in {path}", None
            if count > 1 and not rep_all:
                return (
                    f"error: old_text matched {count} times in {path};"
                    " pass replace_all=true or provide more context",
                    None,
                )
            updated = text.replace(old, new) if rep_all else text.replace(old, new, 1)
            n = await session.write_file(path, updated)
            return f"edited {path} ({count if rep_all else 1} replacement(s), {n} bytes)", None
        if name == "mcp_find":
            return (
                mcp.find(
                    str(args.get("query") or ""),
                    server=str(args.get("server") or ""),
                    offset=int(args.get("offset") or 0),
                    limit=int(args.get("limit") or 25),
                ),
                None,
            )
        if name == "mcp_call":
            tname = str(args["tool"])
            if read_only and MUTATING_MCP_RE.search(tname):
                return f"error: mutating MCP tool {tname!r} is blocked in read-only verifier mode", None
            return (
                await mcp.call(
                    str(args["server"]),
                    tname,
                    dict(args.get("arguments") or {}),
                ),
                None,
            )
        if name in mcp.direct_map:
            srv, tool_name = mcp.direct_map[name]
            if read_only and MUTATING_MCP_RE.search(tool_name):
                return f"error: mutating MCP tool {tool_name!r} is blocked in read-only verifier mode", None
            return await mcp.call(srv, tool_name, args), None
        return f"error: unknown tool {name!r}", None
    except (taskbridge.MCPError, taskbridge.TaskError, KeyError, ValueError, json.JSONDecodeError) as exc:
        return f"error: {type(exc).__name__}: {exc}", None


def count_live_images(messages: list[dict[str, Any]]) -> int:
    """Counts individual live `image_url` blocks currently in conversation messages."""
    total = 0
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), list):
            total += sum(
                1
                for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "image_url"
            )
    return total


def prune_old_images(
    messages: list[dict[str, Any]], keep_images: int = MAX_LIVE_IMAGES
) -> int:
    """Prunes oldest base64 `image_url` blocks while keeping at most `keep_images` newest images intact.

    Never truncates text tool outputs, so normal visual surveys preserve text context
    and only invalidate KV prefix cache when hysteresis (`IMAGE_PRUNE_TRIGGER`) is crossed.
    """
    positions: list[tuple[int, int]] = []
    for mi, m in enumerate(messages):
        if m.get("role") == "user" and isinstance(m.get("content"), list):
            for bi, b in enumerate(m["content"]):
                if isinstance(b, dict) and b.get("type") == "image_url":
                    positions.append((mi, bi))
    excess = len(positions) - max(0, keep_images)
    if excess <= 0:
        return 0
    to_drop = set(positions[:excess])
    affected_msgs = sorted({mi for mi, _ in to_drop})
    for mi in affected_msgs:
        blocks = messages[mi]["content"]
        new_blocks = []
        for bi, b in enumerate(blocks):
            if (mi, bi) in to_drop:
                continue
            new_blocks.append(b)
        has_img = any(isinstance(b, dict) and b.get("type") == "image_url" for b in new_blocks)
        if not has_img:
            labels = [
                b.get("text", "")
                for b in new_blocks
                if isinstance(b, dict) and b.get("type") == "text"
            ]
            messages[mi]["content"] = (
                " ".join(labels).strip() + " [earlier image pruned to preserve token budget]"
            )
        else:
            messages[mi]["content"] = new_blocks
    return excess


def compact_old_tool_results(
    messages: list[dict[str, Any]], keep_last: int = 2
) -> int:
    """Shortens older tool outputs and prunes older base64 images to preserve context & cost."""
    pruned = prune_old_images(messages, keep_images=MAX_LIVE_IMAGES)

    # 2. Shorten older long tool outputs (protecting the most recent `keep_last` outputs)
    tool_indices = [
        i
        for i, m in enumerate(messages)
        if m.get("role") == "tool"
        and isinstance(m.get("content"), str)
        and len(m["content"]) > 2 * CUT_KEEP
    ]
    if keep_last > 0 and len(tool_indices) <= keep_last:
        cut: list[int] = []
    elif len(tool_indices) <= KEEP_RECENT_RESULTS:
        end_cut = max(1, len(tool_indices) // 2) if tool_indices else 0
        if keep_last > 0:
            end_cut = min(end_cut, max(0, len(tool_indices) - keep_last))
        cut = tool_indices[:end_cut]
    else:
        cut = tool_indices[: -max(KEEP_RECENT_RESULTS, keep_last)]
    for idx in cut:
        messages[idx]["content"] = (
            messages[idx]["content"][:CUT_KEEP]
            + "\n[... truncated older tool output to save context ...]"
        )
        pruned += 1
    return pruned


def _is_parallel_safe_tool(name: str, mcp: MCPHub) -> bool:
    """Returns True only for pure read-only tools safe to run concurrently via asyncio.gather."""
    if name in ("read_file", "view_image", "mcp_find"):
        return True
    if name in mcp.direct_map and not MUTATING_MCP_RE.search(name):
        return True
    return False


class PLEForgeHarness:
    """Core stateful agent orchestrator for a single PLE task session."""

    def __init__(
        self,
        config: HarnessConfig,
        llm_client: Any | None = None,
    ):
        self.config = config
        self._owns_client = llm_client is None
        self.llm = llm_client or OpenAICompatClient(config)
        self.total_cost_usd = 0.0
        self.total_calls = 0
        self.total_input_tokens = 0
        self.total_cache_read_tokens = 0
        self.mcp_calls_made = 0
        self._last_compact_call = -COMPACT_COOLDOWN_TURNS
        chain: list[str] = [config.model_name]
        for fb in config.fallback_models:
            if fb and fb not in chain:
                chain.append(fb)
        self._model_chain: list[str] = chain
        self._model_idx: int = 0
        self.active_model_name: str = chain[0]
        self._rpd_exhausted_models: set[str] = set()
        self.models_used: list[str] = []
        try:
            sig = inspect.signature(self.llm.chat)
            self._llm_accepts_model = "model_name" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            self._llm_accepts_model = False

    def _switch_fallback_model(
        self,
        messages: list[dict[str, Any]],
        *,
        mark_exhausted: bool = False,
    ) -> tuple[str, str] | None:
        """Advances to the next non-exhausted model in `self._model_chain`, sanitizing cross-model extras."""
        prev = self.active_model_name
        if mark_exhausted:
            self._rpd_exhausted_models.add(prev)
        n = len(self._model_chain)
        if n <= 1:
            return None
        for offset in range(1, n):
            idx = (self._model_idx + offset) % n
            cand = self._model_chain[idx]
            if cand != prev and cand not in self._rpd_exhausted_models:
                self._model_idx = idx
                self.active_model_name = cand
                _sanitize_cross_model_messages(messages, target_model=cand)
                return prev, cand
        return None

    async def aclose(self) -> None:
        if self._owns_client and hasattr(self.llm, "aclose"):
            await self.llm.aclose()

    async def _call_model(
        self,
        session: taskbridge.Session,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
        until_sec: float,
    ) -> ModelReply:
        rate_idx = 0
        transient_idx = 0
        rpd_single_retries = 0
        sig_sanitized = False
        attempts = 0
        max_total_attempts = min(24, MAX_API_RETRIES * max(1, len(self._model_chain)))
        while True:
            left = session.time_left()
            call_timeout: float | None = None
            if left is not None:
                budget = max(5.0, left - until_sec) if tool_choice != "none" else max(5.0, min(WRAP_UP_SEC, left))
                call_timeout = budget
            try:
                if self._llm_accepts_model:
                    coro = self.llm.chat(
                        messages,
                        tools,
                        tool_choice=tool_choice,
                        model_name=self.active_model_name,
                    )
                else:
                    coro = self.llm.chat(messages, tools, tool_choice=tool_choice)
                chat_task = asyncio.create_task(coro)
                cancel_task = asyncio.create_task(session.cancelled.wait())
                try:
                    done_set, pending = await asyncio.wait(
                        {chat_task, cancel_task},
                        timeout=call_timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for p in pending:
                        p.cancel()
                    if not done_set:
                        raise asyncio.TimeoutError()
                    if cancel_task in done_set and session.cancelled.is_set():
                        raise taskbridge.Cancelled()
                    reply = chat_task.result()
                finally:
                    if not cancel_task.done():
                        cancel_task.cancel()
                    if not chat_task.done():
                        chat_task.cancel()
            except ModelAPIError as exc:
                err_text = str(exc)
                if exc.status_code == 400 and CONTEXT_FULL_RE.search(err_text):
                    n = compact_old_tool_results(messages, keep_last=0)
                    if n > 0:
                        await session.log(f"context overflow recovered: compacted {n} tool outputs")
                        continue
                    raise
                if (
                    exc.status_code == 400
                    and not sig_sanitized
                    and THOUGHT_SIG_ERROR_RE.search(err_text)
                ):
                    sig_sanitized = True
                    n_sig = _sanitize_cross_model_messages(
                        messages, target_model=self.active_model_name
                    )
                    if n_sig > 0:
                        await session.log(
                            f"thought-signature 400 recovered: normalized {n_sig} cross-model field(s)"
                        )
                        continue
                    raise
                if exc.status_code == 404 and len(self._model_chain) > 1:
                    switched = self._switch_fallback_model(messages, mark_exhausted=True)
                    if switched is not None:
                        old_m, new_m = switched
                        rate_idx = 0
                        transient_idx = 0
                        await session.log(f"model fallback (HTTP 404): {old_m} -> {new_m}")
                        continue
                    raise
                retryable = (
                    exc.status_code is None
                    or exc.status_code in (408, 409, 429)
                    or exc.status_code >= 500
                )
                attempts += 1
                if not retryable or attempts > max_total_attempts:
                    raise
                if exc.status_code == 429:
                    if _is_daily_quota_error(err_text):
                        switched = self._switch_fallback_model(messages, mark_exhausted=True)
                        if switched is not None:
                            old_m, new_m = switched
                            rate_idx = 0
                            transient_idx = 0
                            rpd_single_retries = 0
                            await session.log(f"model fallback (RPD quota): {old_m} -> {new_m}")
                            continue
                        # No fallback model remaining: avoid burning 8x65s on a hard daily cap
                        max_rpd_retries = 1 if len(self._model_chain) > 1 else 2
                        if rpd_single_retries >= max_rpd_retries:
                            raise
                        rpd_single_retries += 1
                    else:
                        if TPM_LIMIT_RE.search(err_text) and self.config.compact_at_tokens <= 32_000:
                            est_toks = sum(len(str(m.get("content") or "")) for m in messages) // 3
                            if est_toks >= self.config.compact_at_tokens:
                                n_tpm = compact_old_tool_results(messages)
                                if n_tpm > 0:
                                    await session.log(f"tpm-429 recovery: compacted {n_tpm} older tool output(s)")
                        if rate_idx >= 2 and len(self._model_chain) > 1:
                            switched = self._switch_fallback_model(messages, mark_exhausted=False)
                            if switched is not None:
                                old_m, new_m = switched
                                rate_idx = 0
                                transient_idx = 0
                                await session.log(f"model fallback (persistent 429): {old_m} -> {new_m}")
                                continue
                    if exc.retry_after_sec is not None:
                        wait = max(1.0, min(exc.retry_after_sec + 1.0, 65.0))
                    else:
                        wait = float(RETRY_WAITS[min(rate_idx, len(RETRY_WAITS) - 1)])
                    rate_idx += 1
                else:
                    if transient_idx >= 3 and len(self._model_chain) > 1:
                        switched = self._switch_fallback_model(messages, mark_exhausted=False)
                        if switched is not None:
                            old_m, new_m = switched
                            rate_idx = 0
                            transient_idx = 0
                            await session.log(
                                f"model fallback (persistent {exc.status_code or 'transport'}): {old_m} -> {new_m}"
                            )
                            continue
                    wait = float(TRANSIENT_RETRY_WAITS[min(transient_idx, len(TRANSIENT_RETRY_WAITS) - 1)])
                    transient_idx += 1
                rem_after = session.time_left()
                if rem_after is not None:
                    avail = (rem_after - until_sec) if tool_choice != "none" else rem_after
                    if avail <= 6.0:
                        raise asyncio.TimeoutError()
                    wait = min(wait, max(1.0, avail - 5.0))
                await session.log(f"retrying model error ({exc}) in {wait:.1f}s")
                await asyncio.sleep(wait)
                continue

            self.total_calls += 1
            if not self.models_used or self.models_used[-1] != self.active_model_name:
                self.models_used.append(self.active_model_name)
            if reply.input_tokens or reply.output_tokens:
                self.total_input_tokens += reply.input_tokens
                self.total_cache_read_tokens += reply.cache_read_tokens
                call_cost = verifier.estimate_cost_usd(
                    self.active_model_name,
                    reply.input_tokens,
                    reply.output_tokens,
                    reply.cache_read_tokens,
                )
                self.total_cost_usd = round(self.total_cost_usd + call_cost, 6)
                await session.usage(
                    self.active_model_name,
                    input_tokens=reply.input_tokens,
                    output_tokens=reply.output_tokens,
                    cache_read_tokens=reply.cache_read_tokens,
                )
                eff_cooldown = 2 if self.config.compact_at_tokens <= 32_000 else COMPACT_COOLDOWN_TURNS
                if (
                    reply.input_tokens >= self.config.compact_at_tokens
                    and (self.total_calls - self._last_compact_call) >= eff_cooldown
                ):
                    n_comp = compact_old_tool_results(messages)
                    if n_comp > 0:
                        self._last_compact_call = self.total_calls
                        await session.log(f"proactive compaction pruned {n_comp} items (prefix-cache cooldown={eff_cooldown})")
            return reply

    async def _run_loop(
        self,
        session: taskbridge.Session,
        mcp: MCPHub,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        until_sec: float,
        *,
        contract: verifier.DeliverableContract | None = None,
        initial_snapshot: dict[str, tuple[int, int]] | None = None,
        xlsx_templates: list[dict[str, Any]] | None = None,
        enable_prefinish: bool = False,
        record_final: bool = False,
        read_only: bool = False,
        emit_wrap_up_summary: bool = True,
        max_turns: int = 220,
    ) -> str:
        prefinish_repairs = 0
        empty_nudges = 0
        nudged_draft = False
        force_wrap_up = False
        total_budget = session.time_left()
        sem = asyncio.Semaphore(MAX_CONCURRENT_TOOLS)
        consecutive_tool_failures = 0
        seen_readonly_calls: dict[tuple[str, str], int] = {}
        last_bash_sig: str | None = None
        same_bash_streak = 0
        cut_head = ""

        for _ in range(max_turns):
            left = session.time_left()
            wrap_up = force_wrap_up or (left is not None and left <= until_sec)
            if wrap_up:
                if not emit_wrap_up_summary:
                    return cut_head or session.final_message or ""
                if not messages or messages[-1].get("role") != "user" or "Time budget for this phase" not in str(messages[-1].get("content", "")):
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Time budget for this phase is reached. Stop tool"
                                " calls and write a concise summary of deliverables"
                                " written on disk and key results."
                            ),
                        }
                    )
            elif (
                record_final
                and not nudged_draft
                and total_budget is not None
                and total_budget >= 240
                and left is not None
                and left <= total_budget - 0.50 * max(1.0, total_budget - until_sec)
            ):
                nudged_draft = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Milestone checkpoint (~50% of solver phase elapsed): ensure a"
                            " complete valid first draft of all required deliverables is"
                            " written to disk now, run a Python verification script"
                            " reloading the saved file(s) to assert every quantitative"
                            " constraint with positive margin, and preserve runway for"
                            " Stage 3–4 audit and repair."
                        ),
                    }
                )

            try:
                reply = await self._call_model(
                    session,
                    messages,
                    tools,
                    tool_choice="none" if wrap_up else "auto",
                    until_sec=until_sec,
                )
            except asyncio.TimeoutError:
                # At a non-final phase boundary, hand straight off to Stage 4 without
                # burning an intermediate wrap-up LLM call or stranding verify_reserve.
                if not emit_wrap_up_summary:
                    return cut_head or session.final_message or ""
                # If a normal tool-calling turn timed out at the final deadline,
                # switch immediately into the wrap-up summary call instead of aborting early.
                rem_now = session.time_left()
                if not wrap_up and (rem_now is None or rem_now > 8.0):
                    force_wrap_up = True
                    continue
                return cut_head or session.final_message or "Timed out during model call."

            msg = dict(reply.message)
            text = (msg.get("content") or "").strip() if isinstance(msg.get("content"), str) else ""
            clean_text = _clean_final_text(text)
            tool_calls = msg.get("tool_calls") or []
            # Strip raw `<thought>...</thought>` tags from multi-turn assistant history
            # (Gemma 4 / open-weight thinking models emit literal `<thought>` in content;
            # Gemini 4 `extra_content` signatures & Claude thinking blocks stay untouched).
            if isinstance(msg.get("content"), str) and "<thought>" in msg["content"].lower():
                msg["content"] = clean_text if clean_text else (None if tool_calls else "")
            full_clean = f"{cut_head}\n{clean_text}".strip() if cut_head and clean_text else (cut_head or clean_text)
            if record_final and full_clean and (not tool_calls or not session.final_message):
                session.final_message = full_clean
            if wrap_up or not tool_calls:
                msg.pop("tool_calls", None)
                if text or wrap_up:
                    messages.append(msg)

                # Recover from output-limit truncation or empty non-tool turns before exiting
                if (
                    not wrap_up
                    and (reply.finish_reason == "length" or not clean_text)
                    and empty_nudges < MAX_EMPTY_NUDGES
                ):
                    empty_nudges += 1
                    if clean_text:
                        cut_head = full_clean
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Your reply hit the output token limit before emitting a tool call or final answer. Keep reasoning concise and emit your concrete tool call(s) now."
                                if (reply.finish_reason == "length" and not clean_text)
                                else (
                                    "Your reply was cut off at the output limit; continue cleanly where you stopped."
                                    if reply.finish_reason == "length"
                                    else "Continue the task and produce your deliverables or final engineering summary."
                                )
                            ),
                        }
                    )
                    continue

                # Deterministic Pre-Finish Artifact Gate (explicit paths OR rubric diff gate)
                if (
                    not wrap_up
                    and enable_prefinish
                    and contract is not None
                    and (contract.required_files or contract.required_dirs or initial_snapshot is not None)
                    and prefinish_repairs < MAX_PREFINISH_REPAIRS
                ):
                    ok, report = await run_container_prefinish_audit(
                        session,
                        contract,
                        initial_snapshot=initial_snapshot,
                        xlsx_templates=xlsx_templates,
                        mcp_calls_made=self.mcp_calls_made,
                    )
                    await session.log(report)
                    if not ok:
                        prefinish_repairs += 1
                        cut_head = ""
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "PRE-FINISH VERIFIER BLOCKED COMPLETION."
                                    " Required deliverable checks failed:\n"
                                    f"{report}\n\nFix every ERROR above, verify"
                                    " the file(s) on disk, then provide your"
                                    " final engineering summary."
                                ),
                            }
                        )
                        continue
                return full_clean or text

            empty_nudges = 0
            cut_head = ""
            messages.append(msg)

            async def _run_one(tc: dict[str, Any]) -> tuple[str, str, str, str, dict[str, Any] | None]:
                fn = tc["function"]
                tname = str(fn.get("name") or "")
                raw_args = str(fn.get("arguments") or "")
                await session.log(f"tool {tname} {raw_args[:160]}")
                async with sem:
                    res_str, img_att = await execute_tool(session, mcp, fn, read_only=read_only)
                if tname in ("mcp_call",) or tname in mcp.direct_map:
                    if not res_str.startswith("error:"):
                        self.mcp_calls_made += 1
                canon_args = str(fn.get("arguments") or raw_args)
                return tc["id"], tname, canon_args, res_str, img_att

            if len(tool_calls) > 1 and all(
                _is_parallel_safe_tool(str((tc.get("function") or {}).get("name") or ""), mcp)
                for tc in tool_calls
            ):
                batch_results = await asyncio.gather(*(_run_one(tc) for tc in tool_calls))
            else:
                batch_results = [await _run_one(tc) for tc in tool_calls]

            attached_images: list[dict[str, Any]] = []
            batch_all_failed = True
            duplicate_call_triggered = False
            for tc_id, tname, canon_args, result_str, img_att in batch_results:
                is_err = (
                    result_str.startswith("error:")
                    or (
                        result_str.startswith("exit_code=")
                        and not (
                            result_str == "exit_code=0"
                            or result_str.startswith("exit_code=0\n")
                        )
                    )
                )
                if not is_err:
                    batch_all_failed = False
                # Track duplicate read-only / consecutive identical bash calls without intervening file edits
                if tname in ("write_file", "edit_file") or (
                    (tname == "mcp_call" or tname in mcp.direct_map)
                    and MUTATING_MCP_RE.search(tname + " " + canon_args[:120])
                ):
                    seen_readonly_calls.clear()
                    last_bash_sig = None
                    same_bash_streak = 0
                elif tname == "bash":
                    seen_readonly_calls.clear()
                    if canon_args == last_bash_sig:
                        same_bash_streak += 1
                        if same_bash_streak >= 2:
                            duplicate_call_triggered = True
                    else:
                        last_bash_sig = canon_args
                        same_bash_streak = 1
                elif tname in ("read_file", "view_image", "mcp_find"):
                    sig = (tname, canon_args)
                    seen_readonly_calls[sig] = seen_readonly_calls.get(sig, 0) + 1
                    if seen_readonly_calls[sig] >= 2:
                        duplicate_call_triggered = True
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": result_str,
                    }
                )
                if img_att is not None:
                    attached_images.append(img_att)

            if batch_all_failed and batch_results:
                consecutive_tool_failures += 1
            else:
                consecutive_tool_failures = 0

            if consecutive_tool_failures >= 3 and messages[-1]["role"] == "tool":
                messages[-1]["content"] += (
                    f"\n[LOOP-BREAKER WARNING: {consecutive_tool_failures} consecutive failing tool turns. "
                    "Stop retrying the same inline command! Read the exact error message, inspect pwd/files, "
                    "or write a clean .py script via write_file instead of inline shell quoting.]"
                )
            elif duplicate_call_triggered and messages[-1]["role"] == "tool":
                messages[-1]["content"] += (
                    "\n[DUPLICATE-CALL WARNING: You already ran this exact tool call with no file edits in between. "
                    "Do NOT repeat exploratory reads/listings; use the prior output and proceed directly to writing/executing your solver script.]"
                )

            if left is not None and messages[-1]["role"] == "tool":
                rem_min = max(0, int((session.time_left() or 0) // 60))
                messages[-1]["content"] += f"\n[{rem_min} min remaining]"

            if attached_images:
                blocks: list[dict[str, Any]] = []
                for att in attached_images:
                    blocks.append({"type": "text", "text": f"[Visual inspection: {att['label']}]"})
                    blocks.append({"type": "image_url", "image_url": {"url": att["data_url"]}})
                messages.append({"role": "user", "content": blocks})
                # Hysteresis image pruning: keep up to IMAGE_PRUNE_TRIGGER live images
                # so standard multi-sheet drawing surveys never shatter KV prefix cache,
                # and prune ONLY old image blocks (never text tool outputs) when exceeded.
                if count_live_images(messages) > IMAGE_PRUNE_TRIGGER:
                    pruned_imgs = prune_old_images(messages, keep_images=MAX_LIVE_IMAGES)
                    if pruned_imgs > 0:
                        await session.log(
                            f"pruned {pruned_imgs} older image(s) (hysteresis trigger={IMAGE_PRUNE_TRIGGER} -> keep={MAX_LIVE_IMAGES})"
                        )

        return session.final_message or "Reached max turns."

    async def solve(self, session: taskbridge.Session) -> str:
        """Executes the full PLE-Forge v2 pipeline for one WebSocket task session."""
        contract = verifier.extract_deliverable_contract(
            session.instruction, session.workdir
        )
        mcp = MCPHub()
        await mcp.connect(session)

        workspace_meta: dict[str, Any] = {}
        if self.config.enable_workspace_probe:
            probe_md, initial_snapshot = await discover_workspace(
                session, contract, out_meta=workspace_meta
            )
        else:
            probe_md = f"workdir: `{session.workdir}`"
            initial_snapshot = None
        xlsx_templates = workspace_meta.get("xlsx_templates") or None

        mcp_summary = mcp.summary_markdown()
        if mcp_summary:
            probe_md = f"{probe_md}\n{mcp_summary}"

        if mcp.mode == "direct":
            solver_tools = BASE_TOOLS + mcp.direct_tools
            mcp_clause = MCP_DIRECT_CLAUSE
            verifier_tools = READ_ONLY_TOOLS + [
                t for t in mcp.direct_tools if not MUTATING_MCP_RE.search(t["function"]["name"])
            ]
        elif mcp.mode == "catalog":
            solver_tools = BASE_TOOLS + MCP_CATALOG_TOOLS
            mcp_clause = MCP_CATALOG_CLAUSE
            verifier_tools = READ_ONLY_TOOLS + MCP_CATALOG_TOOLS
        else:
            solver_tools = list(BASE_TOOLS)
            mcp_clause = ""
            verifier_tools = list(READ_ONLY_TOOLS)

        total_sec = session.time_left()
        minutes = int(total_sec // 60) if total_sec is not None else 360
        eff_wrap_up, eff_min_verify, verify_reserve = compute_phase_budgets(
            total_sec, self.config.max_verify_rounds
        )

        sys_prompt = SOLVER_SYSTEM.format(
            workdir=session.workdir,
            mcp_clause=mcp_clause,
            contract_block=contract.to_prompt_block(),
            minutes=minutes,
        )
        user_prompt = f"{session.instruction}\n\n{probe_md}"
        work_msgs: list[dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ]

        use_verify_handoff = self.config.max_verify_rounds > 0 and verify_reserve > eff_wrap_up
        summary = await self._run_loop(
            session,
            mcp,
            work_msgs,
            solver_tools,
            until_sec=verify_reserve if use_verify_handoff else eff_wrap_up,
            contract=contract,
            initial_snapshot=initial_snapshot,
            xlsx_templates=xlsx_templates,
            enable_prefinish=self.config.enable_prefinish_gate,
            record_final=True,
            emit_wrap_up_summary=not use_verify_handoff,
        )

        # Stage E: Fresh-context independent adversarial verifier loop (with vision + read-only MCP).
        for rnd in range(self.config.max_verify_rounds):
            left = session.time_left()
            if left is not None and left < eff_wrap_up + 12.0:
                break
            pre_v_fps: dict[str, tuple[int, int]] = {}
            audit_ok, audit_report = await run_container_prefinish_audit(
                session,
                contract,
                initial_snapshot=initial_snapshot,
                xlsx_templates=xlsx_templates,
                mcp_calls_made=self.mcp_calls_made,
                out_fingerprints=pre_v_fps,
            )
            if not audit_ok:
                # Zero-token deterministic audit already caught missing/corrupt deliverable(s):
                # skip read-only LLM verifier cost and hand directly back to solver to produce/repair!
                await session.log(f"verifier round {rnd + 1}: deterministic audit failed; routing directly to solver repair")
                verdict = audit_report
            else:
                if left is not None and left < eff_wrap_up + eff_min_verify:
                    await session.log(f"verifier round {rnd + 1}: deterministic audit passed; skipping LLM verifier due to remaining time ({left:.1f}s)")
                    break
                v_msgs: list[dict[str, Any]] = [
                    {
                        "role": "system",
                        "content": VERIFIER_SYSTEM.format(workdir=session.workdir),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"## Task Instruction\n{session.instruction}\n\n"
                            f"## Deterministic Audit\n{audit_report}\n\n"
                            f"## Engineer's Summary\n{summary}"
                        ),
                    },
                ]
                try:
                    verdict = await self._run_loop(
                        session,
                        mcp,
                        v_msgs,
                        verifier_tools,
                        until_sec=compute_verifier_until_sec(left, eff_wrap_up, eff_min_verify),
                        record_final=False,
                        read_only=True,
                        max_turns=10,
                    )
                except ModelAPIError as exc:
                    await session.log(
                        f"verifier round {rnd + 1} stopped on model error ({exc}); keeping Stage 2 deliverables"
                    )
                    break
                await session.log(f"verifier round {rnd + 1}: {verdict[:400]}")
                if verdict.strip("*_. \r\n\t").upper() in ("", "PASS"):
                    verifier_ran_bash = any(
                        str((tc.get("function") or {}).get("name") or "") == "bash"
                        for m in v_msgs
                        if m.get("role") == "assistant"
                        for tc in (m.get("tool_calls") or [])
                    )
                    if verifier_ran_bash:
                        post_v_fps: dict[str, tuple[int, int]] = {}
                        post_ok, post_report = await run_container_prefinish_audit(
                            session,
                            contract,
                            initial_snapshot=initial_snapshot,
                            xlsx_templates=xlsx_templates,
                            mcp_calls_made=self.mcp_calls_made,
                            out_fingerprints=post_v_fps,
                        )
                        mutated = bool(pre_v_fps and post_v_fps != pre_v_fps)
                        if not post_ok:
                            await session.log(
                                f"verifier round {rnd + 1}: read-only verifier broke deliverable(s) via bash; routing to solver repair"
                            )
                            verdict = (
                                "Read-only verifier modified deliverable(s) and post-check audit FAILED:\n"
                                f"{post_report}"
                            )
                        elif mutated and "WARN:" in post_report:
                            await session.log(
                                f"verifier round {rnd + 1}: read-only verifier mutated deliverable(s) via bash with audit warnings; routing to solver repair"
                            )
                            verdict = (
                                "Read-only verifier mutated deliverable(s) via bash and left audit warnings:\n"
                                f"{post_report}"
                            )
                        else:
                            if mutated:
                                await session.log(
                                    f"verifier round {rnd + 1}: note — deliverable fingerprint changed during read-only bash pass (post-audit clean)"
                                )
                            break
                    else:
                        break
            rem_fix = session.time_left()
            if rem_fix is not None and rem_fix <= eff_wrap_up + 12.0:
                break
            work_msgs.append(
                {
                    "role": "user",
                    "content": (
                        "An independent principal engineer audited your"
                        f" deliverables and found these issues:\n{verdict}\n\n"
                        "Fix every issue in your solver/generator script, EXECUTE"
                        " it immediately to regenerate the deliverable(s) on disk,"
                        " re-verify all hard constraints on the reloaded files,"
                        " then reply with your updated final summary."
                    ),
                }
            )
            try:
                summary = (
                    await self._run_loop(
                        session,
                        mcp,
                        work_msgs,
                        solver_tools,
                        until_sec=eff_wrap_up,
                        contract=contract,
                        initial_snapshot=initial_snapshot,
                        xlsx_templates=xlsx_templates,
                        enable_prefinish=self.config.enable_prefinish_gate,
                        record_final=True,
                        emit_wrap_up_summary=True,
                    )
                    or summary
                )
            except ModelAPIError as exc:
                await session.log(
                    f"verifier round {rnd + 1} repair stopped on model error ({exc}); preserving prior deliverables"
                )
                break

        # Final zero-token safety net: ensure any exact double-prefix mirror is synced to canonical path
        if contract.required_files:
            await sync_mirrored_deliverables(session, contract)

        # If Stage 2 handed off without emitting a summary and Stage 4 exited cleanly without repair,
        # emit one concise final wrap-up sign-off if time permits.
        if not (summary or session.final_message):
            rem_end = session.time_left()
            if rem_end is None or rem_end > 8.0:
                try:
                    summary = await self._run_loop(
                        session,
                        mcp,
                        work_msgs,
                        solver_tools,
                        until_sec=max(rem_end or 0.0, 999_999.0),
                        contract=None,
                        enable_prefinish=False,
                        record_final=True,
                        emit_wrap_up_summary=True,
                        max_turns=1,
                    )
                except ModelAPIError as exc:
                    await session.log(f"final wrap-up skipped on model error ({exc})")

        cache_pct = (
            100.0 * self.total_cache_read_tokens / max(self.total_input_tokens, 1)
        )
        models_clause = (
            f" models={'->'.join(self.models_used)}"
            if len(self.models_used) > 1
            else ""
        )
        await session.log(
            f"PLE-Forge v2.15 finished: calls={self.total_calls} "
            f"cache_hit={cache_pct:.1f}% est_cost_usd=${self.total_cost_usd:.4f}{models_clause}"
        )
        return summary or session.final_message


async def solve(session: taskbridge.Session) -> str:
    """Top-level `taskbridge.run(solve)` callback."""
    cfg = HarnessConfig.from_env()
    harness = PLEForgeHarness(cfg)
    try:
        return await harness.solve(session)
    finally:
        await harness.aclose()


def main() -> None:
    taskbridge.run(solve)


if __name__ == "__main__":
    main()
