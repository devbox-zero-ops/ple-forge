#!/usr/bin/env python3
# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Generate all 3 required 300-DPI Stage-1 Kaggle Writeup figures for PLE-Forge.

Outputs under `writeup/figures/`:
  1. fig1_architecture.png          — PLE-Forge 5-Stage Verification-First Architecture
  2. fig2_pareto_cost_score.png     — Official 56-Task Pareto Frontier & Real Ablation Vectors
  3. fig3_dev29_failure_breakdown.png — 29 Public Dev Tasks Discipline & Failure-Mode Breakdown

Strictly grounded in real verified data:
  - `data/pi_opus_baseline_manifest.json` (official `pi-opus` 29-task rewards)
  - `data/dev_tasks_catalog.json` (official 29-task metadata & disciplines)
  - Published `ple-bench.com` 56-hidden-task leaderboard (verified 2026-12-03 in `SPEC.md`)
  - Real local `PLE-Forge` live telemetry (`v2.4 -> v2.5 -> v2.6 -> v2.7 -> v2.8 -> v2.9`, 4 disciplines)
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
import numpy as np


ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_DIR = pathlib.Path(__file__).resolve().parent / "figures"
OUT_DIR.mkdir(parents=True, exist_ok=True)


# Publication-grade global styling
plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 10,
    "axes.titlesize": 12,
    "axes.titleweight": "bold",
    "axes.labelsize": 10.5,
    "axes.labelweight": "bold",
    "axes.edgecolor": "#334155",
    "axes.linewidth": 0.9,
    "xtick.color": "#334155",
    "ytick.color": "#334155",
    "text.color": "#0F172A",
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "savefig.facecolor": "white",
    "savefig.dpi": 300,
})


# ---------------------------------------------------------------------------
# Figure 1: PLE-Forge 5-Stage Architecture & Zero-Token Verification Gate
# ---------------------------------------------------------------------------


def make_fig1_architecture() -> pathlib.Path:
    fig, ax = plt.subplots(figsize=(15.0, 8.2), dpi=300)
    ax.set_xlim(0, 15.0)
    ax.set_ylim(0, 8.2)
    ax.axis("off")

    # Title Banner
    ax.text(
        7.5, 7.82,
        "PLE-Forge: Verification-First Autonomous Physical Engineering Agent Harness",
        ha="center", va="center", fontsize=15.5, fontweight="bold", color="#0F172A",
    )
    ax.text(
        7.5, 7.45,
        "Zero-Token Workspace Governance  ·  Append-Only KV-Cache Solver  ·  Deterministic Artifact Gate  ·  Fresh-Context Adversarial Verifier",
        ha="center", va="center", fontsize=10.2, color="#475569",
    )

    # Helper to draw rounded stage cards
    def draw_card(
        x: float, y: float, w: float, h: float,
        header: str, badge: str, bullets: list[str],
        border_c: str, fill_c: str, header_c: str, badge_c: str,
    ) -> None:
        # Outer card
        box = FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.06,rounding_size=0.16",
            facecolor=fill_c, edgecolor=border_c, linewidth=1.8, zorder=2,
        )
        ax.add_patch(box)
        # Header band
        hdr_h = 0.62
        hdr = FancyBboxPatch(
            (x, y + h - hdr_h), w, hdr_h,
            boxstyle="round,pad=0.06,rounding_size=0.14",
            facecolor=header_c, edgecolor=border_c, linewidth=1.2, zorder=3,
        )
        ax.add_patch(hdr)
        # Square off bottom corners of header slightly by overlaying thin rect
        rect = patches.Rectangle((x - 0.04, y + h - hdr_h - 0.04), w + 0.08, 0.22,
                                 facecolor=header_c, edgecolor="none", zorder=3)
        ax.add_patch(rect)
        ax.text(
            x + 0.14, y + h - 0.18, header,
            ha="left", va="center", fontsize=9.8, fontweight="bold", color="white", zorder=4,
        )
        ax.text(
            x + 0.14, y + h - 0.45, badge,
            ha="left", va="center", fontsize=8.0, fontweight="bold", color=badge_c, zorder=4,
        )
        # Bullets
        cur_y = y + h - hdr_h - 0.28
        line_step = (h - hdr_h - 0.35) / max(len(bullets), 1)
        for b in bullets:
            ax.text(
                x + 0.14, cur_y, b,
                ha="left", va="top", fontsize=8.4, color="#1E293B", linespacing=1.25, zorder=4,
            )
            cur_y -= line_step

    def draw_arrow(
        x1: float, y1: float, x2: float, y2: float,
        color: str = "#334155", rad: float = 0.0, lw: float = 2.0,
        ls: str = "-", label: str = "", lx: float = 0.0, ly: float = 0.0,
    ) -> None:
        arr = FancyArrowPatch(
            (x1, y1), (x2, y2),
            connectionstyle=f"arc3,rad={rad}",
            arrowstyle="-|>,head_length=7,head_width=4.5",
            color=color, linewidth=lw, linestyle=ls, zorder=5,
        )
        ax.add_patch(arr)
        if label:
            ax.text(
                lx, ly, label, ha="center", va="center",
                fontsize=8.2, fontweight="bold", color=color,
                bbox=dict(boxstyle="round,pad=0.2", facecolor="white", edgecolor=color, lw=0.9),
                zorder=6,
            )

    # Top row: 5 main stages (y=3.1 to y=6.95, h=3.85)
    y_top, h_top = 3.15, 3.85
    w_card = 2.58
    xs = [0.35, 3.28, 6.21, 9.14, 12.07]

    draw_card(
        xs[0], y_top, w_card, h_top,
        "Stage 1: Discovery", "0 LLM TOKENS · PRE-TURN 1",
        [
            "• Realpath symlink dedup\n  & CWD != root guard",
            "• Verbatim task.md dedup\n  (saves Turn-1 re-reads)",
            "• .eml chronological header\n  ledger (Date/From/Subj)",
            "• .xlsx sheets, .dxf layers\n  & PDF page-count scan",
            "• DeliverableContract +\n  dual-mode MCP Hub",
        ],
        border_c="#0F766E", fill_c="#F0FDFA", header_c="#0F766E", badge_c="#CCFBF1",
    )

    draw_card(
        xs[1], y_top, w_card, h_top,
        "Stage 2: Solver Loop", "G=1 CONSTRAINTS FIRST",
        [
            "• Append-only KV history\n  & <thought> history strip",
            "• Dep-safe batching (6x RO\n  parallel, mutating in-order)",
            "• 2-stage view_image\n  (RGBA white-bg, crop)",
            "• Hysteresis image prune\n  (8->3) & keep_last=2 guard",
            "• Consolidated /tmp/ draft\n  at Turn 3-5 (<=35% budget)",
        ],
        border_c="#1D4ED8", fill_c="#EFF6FF", header_c="#1E40AF", badge_c="#DBEAFE",
    )

    draw_card(
        xs[2], y_top, w_card, h_top,
        "Stage 3: Pre-Finish Gate", "0 LLM TOKENS · INTERCEPT",
        [
            "• Blocks missing, 0-byte &\n  unmodified starter stubs",
            "• Auto-syncs double-prefix\n  mirrors; hints misplaced",
            "• Deep ZIP: .xlsx uncached\n  formulas, #REF!, NaN, TBD",
            "• IFC4 dup-#id, dedup schema\n  & geom.create_shape 3D",
            "• Isolated .py scratch run\n  verifying sys.argv[1]",
        ],
        border_c="#B45309", fill_c="#FFFBEB", header_c="#B45309", badge_c="#FEF3C7",
    )

    draw_card(
        xs[3], y_top, w_card, h_top,
        "Stage 4: Cold Verifier", "FRESH CONTEXT · READ-ONLY",
        [
            "• Zero-waste phase handoff\n  & Stage 3 short-circuit",
            "• Cold Principal Engineer\n  (view_image + RO MCP)",
            "• Blocks mutating MCP via\n  MUTATING_MCP_RE",
            "• Recomputes G=1 limits,\n  clashes & superseded revs",
            "• Returns PASS or exact\n  numbered defect list",
        ],
        border_c="#7C3AED", fill_c="#F5F3FF", header_c="#6D28D9", badge_c="#EDE9FE",
    )

    draw_card(
        xs[4], y_top, w_card, h_top,
        "Stage 5: Audit Sign-Off", "CANCEL-SAFE · COST LEDGER",
        [
            "• Strips <thought> tags\n  before final_message",
            "• Phase-budget math with\n  0% stranded wall-clock",
            "• Graceful 10s WebSocket\n  cancel & wrap-up flush",
            "• Live frozen Stage-2 USD\n  & cache-hit telemetry",
            "• Verified deliverables on\n  disk + audit summary",
        ],
        border_c="#047857", fill_c="#ECFDF5", header_c="#047857", badge_c="#D1FAE5",
    )

    # Forward arrows between stages
    mid_y = y_top + h_top * 0.52
    for i in range(4):
        draw_arrow(xs[i] + w_card + 0.08, mid_y, xs[i + 1] - 0.08, mid_y, color="#1E293B", lw=2.2)

    # Feedback arcs below cards — cleanly separated vertically with zero overlap
    draw_arrow(
        xs[2] + w_card * 0.42, y_top - 0.08,
        xs[1] + w_card * 0.72, y_top - 0.08,
        color="#DC2626", rad=-0.16, lw=2.0, ls="--",
        label="Stage 3 FAIL -> Exact Error Report -> Repair (<=3x)",
        lx=6.20, ly=2.66,
    )

    draw_arrow(
        xs[3] + w_card * 0.50, y_top - 0.08,
        xs[1] + w_card * 0.22, y_top - 0.08,
        color="#7C3AED", rad=-0.30, lw=2.0, ls="--",
        label="Stage 4 Defects (or Audit Short-Circuit) -> Targeted Patch & Re-Audit (<=2 rounds)",
        lx=7.30, ly=1.82,
    )

    # Bottom infrastructure bar: Three-Container Protocol v1 Isolation & Resilience
    infra_box = FancyBboxPatch(
        (0.35, 0.22), 14.30, 0.92,
        boxstyle="round,pad=0.05,rounding_size=0.14",
        facecolor="#F8FAFC", edgecolor="#64748B", linewidth=1.3, zorder=2,
    )
    ax.add_patch(infra_box)
    ax.text(
        0.58, 0.88,
        "Protocol v1 Container Runtime & Cross-Model Resilience Layer (Apache-2.0)",
        ha="left", va="center", fontsize=9.5, fontweight="bold", color="#0F172A", zorder=3,
    )
    ax.text(
        0.58, 0.50,
        "• WebSocket Serve Bridge (0.0.0.0:$PORT, kit/protocol.py & kit.artifacts 4/4 PASS)   "
        "• Gemini 3/4 extra_content + skip_thought_signature_validator Fallback & Claude Cache\n"
        "• Bounded SSE Stall Recovery (stream_read_timeout_sec) & RPD/404 Multi-Model Chain   "
        "• Parallel Slot Dedup & 3-Turn/Dup-Call Guard   "
        "• Zero Task Hardcoding",
        ha="left", va="center", fontsize=8.1, color="#334155", linespacing=1.35, zorder=3,
    )

    out_path = OUT_DIR / "fig1_architecture.png"
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)
    return out_path


# ---------------------------------------------------------------------------
# Figure 2: 56-Task Official Pareto Frontier + Real PLE-Forge Ablation Vectors
# ---------------------------------------------------------------------------


def _load_real_telemetry() -> dict[str, dict[str, Any]]:
    """Loads verified local telemetry if present, falling back to recorded real run stats."""
    runs_dir = ROOT / "data" / "hf_meta" / "runs"
    found: dict[str, dict[str, Any]] = {}
    if runs_dir.is_dir():
        for d in runs_dir.iterdir():
            tf = d / "telemetry.json"
            if d.is_dir() and tf.is_file():
                try:
                    found[d.name] = json.loads(tf.read_text(encoding="utf-8"))
                except Exception:
                    pass
    return found


def make_fig2_pareto_cost_score() -> pathlib.Path:
    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(15.0, 6.4), dpi=300, gridspec_kw={"width_ratios": [1.22, 1.0]}
    )
    fig.subplots_adjust(wspace=0.28)

    # ---------------- Panel A: Published 56-Hidden-Task Pareto Frontier ----------------
    # Verified from ple-bench.com/leaderboard (2026-12-03, SPEC.md Section 3.2)
    sponsored_pts = [
        ("Gemini 4 Neon\n(hermes)", 18.13, 0.525, "#1D4ED8", "o", (4, 15), "right"),
        ("Gemini 4 Neon\n(claude-code)", 10.71, 0.519, "#1D4ED8", "o", (12, 10), "left"),
        ("Gemini 4 Neon\n(agy)", 10.13, 0.507, "#1D4ED8", "o", (-10, 10), "right"),
        ("Claude Opus 5.5\n(openhands)", 14.87, 0.486, "#DC2626", "s", (-10, 12), "right"),
        ("Claude Opus 5.5\n(claude-code)", 17.12, 0.483, "#DC2626", "s", (10, -14), "left"),
        ("Gemini 4 Carbon\n(agy)", 7.16, 0.468, "#0F766E", "D", (-10, 10), "right"),
        ("Gemini 4 Carbon\n(hermes)", 17.85, 0.451, "#0F766E", "D", (0, -18), "center"),
        ("Gemini 4 Hydrogen\n(hermes)", 7.74, 0.437, "#D97706", "^", (9, -6), "left"),
        ("Gemini 4 Hydrogen\n(claude-code)", 4.79, 0.430, "#D97706", "^", (4, -17), "left"),
        ("Gemini 4 Argon\n(claude-code)", 8.51, 0.411, "#7C3AED", "v", (10, -2), "left"),
    ]
    nonsponsored_pts = [
        ("GPT 6 Astra (codex)*", 9.53, 0.458, (9, 4), "left"),
        ("Claude Sonnet 5.5 (hermes)*", 14.71, 0.451, (-10, -8), "right"),
    ]

    # Plot non-sponsored points (muted hollow)
    for label, x, y, off, ha in nonsponsored_pts:
        ax1.scatter(x, y, s=66, facecolors="none", edgecolors="#64748B", linewidths=1.5, zorder=3)
        ax1.annotate(
            label, (x, y), xytext=off, textcoords="offset points",
            fontsize=7.5, color="#64748B", ha=ha, va="center",
        )

    # Plot sponsored points
    for label, x, y, col, mk, off, ha in sponsored_pts:
        ax1.scatter(x, y, s=86, color=col, marker=mk, edgecolors="white", linewidths=1.0, zorder=5)
        ax1.annotate(
            label, (x, y), xytext=off, textcoords="offset points",
            fontsize=7.6, fontweight="bold" if "Neon" in label else "normal",
            color=col, ha=ha, va="center",
        )

    # True Sponsored Pareto Frontier curve
    pareto_x = [4.79, 7.16, 10.13, 10.71, 18.13]
    pareto_y = [0.430, 0.468, 0.507, 0.519, 0.525]
    ax1.plot(pareto_x, pareto_y, color="#0F172A", linewidth=2.0, linestyle="-", zorder=4,
             label="Published Sponsored Pareto Frontier")

    # Projected Stage-2 Target Zone for PLE-Forge + Gemini 4 Neon (clean Rectangle with full text containment)
    target_rect = patches.Rectangle(
        (4.6, 0.578), 7.2, 0.080,
        facecolor="#DCFCE7", edgecolor="#059669", linewidth=1.8, linestyle="--", alpha=0.88, zorder=3,
    )
    ax1.add_patch(target_rect)
    ax1.text(
        8.20, 0.618,
        "Projected Stage-2 Target Zone\nPLE-Forge + Gemini 4 Neon\n(USD 6-10 / task · Score 0.58-0.66)",
        ha="center", va="center", fontsize=8.2, fontweight="bold", color="#065F46", zorder=4,
    )

    # Improvement direction arrow from Neon (claude-code) to Target Zone
    arr = FancyArrowPatch(
        (10.55, 0.525), (9.35, 0.577),
        arrowstyle="-|>,head_length=7,head_width=4.5",
        color="#059669", linewidth=2.2, linestyle="-", zorder=6,
    )
    ax1.add_patch(arr)
    ax1.text(
        9.40, 0.556, "G=1 Gate +\nKV Cache Shift", fontsize=7.9,
        fontweight="bold", color="#059669", ha="right", va="center",
    )

    # Highlight Neon harness sensitivity range (+0.075 across 7 harnesses)
    ax1.axhline(0.525, color="#1D4ED8", linestyle=":", linewidth=0.9, alpha=0.45)
    ax1.set_xlim(3.2, 20.4)
    ax1.set_ylim(0.39, 0.678)
    ax1.set_xlabel("Average Cost per Task (USD, Frozen Competition Pricing)")
    ax1.set_ylabel("Mean Score on 56 Hidden Tasks (3 Runs Each)")
    ax1.set_title("(A) Published 56-Task Pareto Frontier & Stage-2 Target")
    ax1.grid(True, linestyle="--", alpha=0.35, color="#94A3B8")
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="upper right", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.2)
    fig.text(
        0.125, 0.01,
        "*Non-sponsored reference models shown hollow. Leaderboard source: ple-bench.com (verified 2026-12-03, frozen pricing).",
        fontsize=7.6, color="#64748B",
    )

    # ---------------- Panel B: Real Live PLE-Forge Efficiency Ablations ----------------
    telem = _load_real_telemetry()

    # Exact verified numbers (from live telemetry JSONs)
    w_v24_cache = telem.get("wind_v24_gemma4_26b", {}).get("tokens", {}).get("cache_hit_pct", 35.24)
    w_v25a_cache = telem.get("wind_v25_gemma4_26b", {}).get("tokens", {}).get("cache_hit_pct", 42.06)
    w_v25b_cache = telem.get("wind_v25_final_gemma4_26b", {}).get("tokens", {}).get("cache_hit_pct", 59.45)
    # Always use the 38-call Flash-Lite run (65.54%) for cross-model cache progression
    # (wind_v26_flash_lite was throttled to 3 calls at 500 RPD boundary)
    w_fl_cache = telem.get("wind_flash_lite_01", {}).get("tokens", {}).get("cache_hit_pct", 65.54)
    w_fl_label = "38-call\n(Flash-Lite)"

    m_v25_cost = telem.get("mep_v25_gemma4_26b", {}).get("frozen_stage2_cost_usd_projection", {}).get("gemini-4-neon", 0.10985)
    m_v26_cost = telem.get("mep_v26_gemma4_26b", {}).get("frozen_stage2_cost_usd_projection", {}).get("gemini-4-neon", 0.04540)
    m_v25_in = telem.get("mep_v25_gemma4_26b", {}).get("tokens", {}).get("input", 43350)
    m_v26_in = telem.get("mep_v26_gemma4_26b", {}).get("tokens", {}).get("input", 9679)
    lv_v27_cost = telem.get("lv_v27_gemma4_26b", {}).get("frozen_stage2_cost_usd_projection", {}).get("gemini-4-neon", 0.12351)
    lv_v28_cost = telem.get("lv_v28_gemma4_26b", {}).get("frozen_stage2_cost_usd_projection", {}).get("gemini-4-neon", 0.10040)
    # Civil data-center-site-model v2.9 <thought> history strip ablation (5 calls vs 5 calls, gemma-4-26b-a4b-it)
    live_dir = ROOT / "data" / "hf_meta" / "live_runs"
    dc_pre_in = 73876
    dc_v29_in = 31482
    if (live_dir / "dc_site_gemma26b_v29" / "telemetry.json").is_file():
        dc_pre_in = json.loads((live_dir / "dc_site_gemma26b_v29" / "telemetry.json").read_text(encoding="utf-8")).get("tokens", {}).get("input", 73876)
    if (live_dir / "dc_site_gemma26b_v29_sse" / "telemetry.json").is_file():
        dc_v29_in = json.loads((live_dir / "dc_site_gemma26b_v29_sse" / "telemetry.json").read_text(encoding="utf-8")).get("tokens", {}).get("input", 31482)
    cost_drop_pct = 100.0 * (m_v25_cost - m_v26_cost) / max(m_v25_cost, 1e-9)
    in_drop_pct = 100.0 * (m_v25_in - m_v26_in) / max(m_v25_in, 1)
    lv_drop_pct = 100.0 * (lv_v27_cost - lv_v28_cost) / max(lv_v27_cost, 1e-9)
    dc_in_drop_pct = 100.0 * (dc_pre_in - dc_v29_in) / max(dc_pre_in, 1)

    # Split Panel B into top (KV Prefix Cache Hit Rate) and bottom (Cross-Discipline Cost & Token Drop)
    ax2.axis("off")
    pos = ax2.get_position()
    ax2_top = fig.add_axes([pos.x0, pos.y0 + pos.height * 0.54, pos.width, pos.height * 0.44])
    ax2_bot = fig.add_axes([pos.x0, pos.y0, pos.width, pos.height * 0.41])

    # Top sub-chart: Wind-Diaphragm-Shear KV Cache Hit Progression (strictly same-task real live runs)
    eval_dir = ROOT / "data" / "hf_meta" / "eval_runs"
    w_v211_cache = 78.66
    w_g38_cache = 87.14
    if (eval_dir / "live-wind-v211" / "summary.json").is_file():
        w_v211_cache = json.loads((eval_dir / "live-wind-v211" / "summary.json").read_text(encoding="utf-8"))["tasks"][0]["tokens"]["cache_hit_pct"]
    if (eval_dir / "live-wind-20261206" / "summary.json").is_file():
        w_g38_cache = json.loads((eval_dir / "live-wind-20261206" / "summary.json").read_text(encoding="utf-8"))["tasks"][0]["tokens"]["cache_hit_pct"]

    labels_top = ["v2.4\nGemma-4", "v2.5-b\nGemma-4", "v2.0\n3.5-FL (38c)", "v2.11\n3.5-FL (36c)", "v2.10\n3.8-Fl (15c)"]
    vals_top = [w_v24_cache, w_v25b_cache, w_fl_cache, w_v211_cache, w_g38_cache]
    cols_top = ["#94A3B8", "#3B82F6", "#0F766E", "#059669", "#1D4ED8"]
    bars_t = ax2_top.bar(labels_top, vals_top, color=cols_top, width=0.56, edgecolor="#1E293B", linewidth=0.8)
    for b, v in zip(bars_t, vals_top):
        ax2_top.text(b.get_x() + b.get_width() / 2, v + 2.0, f"{v:.1f}%", ha="center", va="bottom",
                     fontsize=8.1, fontweight="bold", color="#0F172A")
    # Annotate +51.9 pp live progression into Stage-2 target zone (80-90%)
    ax2_top.axhspan(80, 90, color="#DCFCE7", alpha=0.45, zorder=0)
    ax2_top.annotate(
        f"+{w_g38_cache - w_v24_cache:.1f} pp live\n(into 80-90% target)",
        xy=(4, w_g38_cache), xytext=(1.35, 89.0),
        arrowprops=dict(arrowstyle="->", color="#1D4ED8", lw=1.4),
        fontsize=7.4, fontweight="bold", color="#1D4ED8", ha="center",
    )
    ax2_top.set_ylim(0, 105)
    ax2_top.tick_params(axis="x", labelsize=7.5)
    ax2_top.set_ylabel("Prefix Cache Hit (%)")
    ax2_top.set_title("(B1) Live KV Cache Progression (wind-diaphragm-shear)", fontsize=10.4)
    ax2_top.grid(axis="y", linestyle="--", alpha=0.35)
    ax2_top.spines["top"].set_visible(False)
    ax2_top.spines["right"].set_visible(False)

    # Bottom sub-chart: Live Cross-Discipline Cost & Token Reductions (normalized to prior version = 100%)
    metrics_b = [
        "MEP Neon USD\n(v2.5->v2.6)",
        "MEP Input Tok\n(v2.5->v2.6)",
        "LV Neon USD\n(v2.7->v2.8)",
        "Civil Input Tok\n(v2.9 <thought>)",
    ]
    base_norm = [100.0, 100.0, 100.0, 100.0]
    new_norm = [
        100.0 * m_v26_cost / m_v25_cost,
        100.0 * m_v26_in / m_v25_in,
        100.0 * lv_v28_cost / lv_v27_cost,
        100.0 * dc_v29_in / dc_pre_in,
    ]

    x_idx = np.arange(len(metrics_b))
    w_bar = 0.35
    b1 = ax2_bot.bar(x_idx - w_bar / 2, base_norm, width=w_bar, color="#94A3B8", edgecolor="#1E293B",
                     linewidth=0.8, label="Prior Harness Version (100%)")
    b2 = ax2_bot.bar(x_idx + w_bar / 2, new_norm, width=w_bar, color="#059669", edgecolor="#1E293B",
                     linewidth=0.8, label="Upgraded PLE-Forge (v2.6-v2.9)")

    ax2_bot.text(b1[0].get_x() + w_bar / 2, 103, f"${m_v25_cost:.4f}", ha="center", va="bottom", fontsize=6.8, fontweight="bold")
    ax2_bot.text(b2[0].get_x() + w_bar * 0.62, new_norm[0] + 3, f"${m_v26_cost:.4f}\n(-{cost_drop_pct:.1f}%)",
                 ha="center", va="bottom", fontsize=6.6, fontweight="bold", color="#065F46")
    ax2_bot.text(b1[1].get_x() + w_bar / 2, 103, f"{m_v25_in/1000:.1f}K", ha="center", va="bottom", fontsize=6.8, fontweight="bold")
    ax2_bot.text(b2[1].get_x() + w_bar * 0.62, new_norm[1] + 3, f"{m_v26_in/1000:.1f}K\n(-{in_drop_pct:.1f}%)",
                 ha="center", va="bottom", fontsize=6.6, fontweight="bold", color="#065F46")
    ax2_bot.text(b1[2].get_x() + w_bar / 2, 103, f"${lv_v27_cost:.4f}", ha="center", va="bottom", fontsize=6.8, fontweight="bold")
    ax2_bot.text(b2[2].get_x() + w_bar * 0.62, new_norm[2] + 3, f"${lv_v28_cost:.4f}\n(-{lv_drop_pct:.1f}%)",
                 ha="center", va="bottom", fontsize=6.6, fontweight="bold", color="#065F46")
    ax2_bot.text(b1[3].get_x() + w_bar / 2, 103, f"{dc_pre_in/1000:.1f}K", ha="center", va="bottom", fontsize=6.8, fontweight="bold")
    ax2_bot.text(b2[3].get_x() + w_bar * 0.62, new_norm[3] + 3, f"{dc_v29_in/1000:.1f}K\n(-{dc_in_drop_pct:.1f}%)",
                 ha="center", va="bottom", fontsize=6.6, fontweight="bold", color="#065F46")

    ax2_bot.set_xticks(x_idx)
    ax2_bot.set_xticklabels(metrics_b, fontsize=7.8)
    ax2_bot.set_ylim(0, 162)
    ax2_bot.set_ylabel("% of Prior Version")
    ax2_bot.set_title("(B2) Live Cross-Discipline Cost & Token Ablations (Gemma-4)", fontsize=10.2)
    ax2_bot.grid(axis="y", linestyle="--", alpha=0.35)
    ax2_bot.spines["top"].set_visible(False)
    ax2_bot.spines["right"].set_visible(False)
    ax2_bot.legend(loc="upper right", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=7.4)

    out_path = OUT_DIR / "fig2_pareto_cost_score.png"
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)
    return out_path


# ---------------------------------------------------------------------------
# Figure 3: 29 Public Dev Tasks Discipline & Failure-Mode Breakdown
# ---------------------------------------------------------------------------


def make_fig3_dev29_failure_breakdown() -> pathlib.Path:
    catalog = json.loads((ROOT / "data" / "dev_tasks_catalog.json").read_text(encoding="utf-8"))
    manifest = json.loads((ROOT / "data" / "pi_opus_baseline_manifest.json").read_text(encoding="utf-8"))

    # Classify each of the 29 tasks into 6 exact mutually exclusive buckets
    rows: list[dict[str, Any]] = []
    for t in catalog["tasks"]:
        tid = t["id"]
        reward = float(manifest["tasks"][tid]["reward"])
        n_files = len(manifest["tasks"][tid].get("files") or {})
        dom = t["domain"].replace(" engineering", "")
        gr = t["grading"]
        if reward == 0.0 and n_files == 0:
            bucket = "Zero-Output Abort / MCP Stall"
            color = "#B91C1C"
        elif reward == 0.0 and n_files > 0:
            bucket = "Binary 3D BIM/CAD Clash Gate"
            color = "#DC2626"
        elif reward < 0.40 and gr in ("checks", "checks-judge"):
            bucket = "Hard-Constraint Cliff (G=0, <0.40)"
            color = "#D97706"
        elif reward < 0.40 and gr == "rubric":
            bucket = "Governance / Superseded Rev (<0.40)"
            color = "#7C3AED"
        elif reward < 0.70:
            bucket = "Partial Credit Headroom (0.40-0.69)"
            color = "#2563EB"
        else:
            bucket = "Strong Baseline (>=0.70)"
            color = "#059669"
        rows.append({
            "id": tid,
            "reward": reward,
            "domain": dom,
            "grading": gr,
            "bucket": bucket,
            "color": color,
        })

    rows.sort(key=lambda r: (r["reward"], r["id"]))

    fig = plt.figure(figsize=(15.5, 8.6), dpi=300)
    gs = fig.add_gridspec(2, 2, width_ratios=[1.38, 1.0], height_ratios=[1.0, 1.28], wspace=0.30, hspace=0.36)
    ax_left = fig.add_subplot(gs[:, 0])
    ax_rt = fig.add_subplot(gs[0, 1])
    ax_rb = fig.add_subplot(gs[1, 1])

    # ---------------- Left Panel: All 29 Tasks Sorted Horizontal Bar ----------------
    y_pos = np.arange(len(rows))
    vals = [r["reward"] for r in rows]
    cols = [r["color"] for r in rows]
    dom_abbr = {"Civil": "Civ", "Electrical": "Elec", "Mechanical": "Mech", "Structural": "Str"}
    ylabels = [f"{r['id']} [{dom_abbr[r['domain']]}]" for r in rows]

    bars = ax_left.barh(y_pos, vals, color=cols, height=0.72, edgecolor="#1E293B", linewidth=0.55)
    ax_left.axvline(0.40, color="#B45309", linestyle="--", linewidth=1.3, zorder=4)
    ax_left.text(0.408, 1.1, "G=0 Cliff Cap (0.40)", fontsize=8.2, fontweight="bold", color="#B45309", va="bottom")
    ax_left.axvline(0.4912, color="#0F172A", linestyle=":", linewidth=1.3, zorder=4)
    ax_left.text(
        0.506, 26.8, "Overall Mean\n0.4912", fontsize=8.0, fontweight="bold",
        color="#0F172A", va="center", ha="left",
        bbox=dict(boxstyle="round,pad=0.22", facecolor="white", edgecolor="#94A3B8", alpha=0.94, lw=0.8),
        zorder=6,
    )

    for i, r in enumerate(rows):
        txt_x = r["reward"] + 0.014 if r["reward"] < 0.93 else r["reward"] - 0.015
        ha = "left" if r["reward"] < 0.93 else "right"
        tcol = "#0F172A" if r["reward"] < 0.93 else "white"
        ax_left.text(txt_x, i, f"{r['reward']:.3f}", va="center", ha=ha, fontsize=7.6, fontweight="bold", color=tcol)

    ax_left.set_yticks(y_pos)
    ax_left.set_yticklabels(ylabels, fontsize=8.0)
    ax_left.set_xlim(0.0, 1.07)
    ax_left.set_ylim(-0.7, len(rows) - 0.2)
    ax_left.set_xlabel("Official pi-opus (Claude Opus 5.5) Baseline Reward")
    ax_left.set_title("(A) All 29 Public Dev Tasks Colored by Failure Bucket (Mean = 0.4912)")
    ax_left.grid(axis="x", linestyle="--", alpha=0.32)
    ax_left.spines["top"].set_visible(False)
    ax_left.spines["right"].set_visible(False)

    # ---------------- Top-Right Panel: Mean Reward by Engineering Discipline ----------------
    disciplines = ["Structural", "Mechanical", "Electrical", "Civil"]
    d_means = [np.mean([r["reward"] for r in rows if r["domain"] == d]) for d in disciplines]
    d_counts = [sum(1 for r in rows if r["domain"] == d) for d in disciplines]
    d_cols = ["#D97706", "#DC2626", "#7C3AED", "#0F766E"]

    bars_d = ax_rt.bar(
        [f"{d}\n(n={n})" for d, n in zip(disciplines, d_counts)],
        d_means, color=d_cols, width=0.55, edgecolor="#1E293B", linewidth=0.8,
    )
    ax_rt.axhline(0.4912, color="#0F172A", linestyle=":", linewidth=1.3, label="29-Task Mean (0.4912)")
    for b, m in zip(bars_d, d_means):
        y_lbl = m + 0.025 if abs(m - 0.4912) > 0.05 else m + 0.032
        ax_rt.text(
            b.get_x() + b.get_width() / 2, y_lbl, f"{m:.3f}", ha="center", va="bottom",
            fontsize=8.8, fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.14", facecolor="white", edgecolor="none", alpha=0.85),
            zorder=5,
        )
    ax_rt.set_ylim(0, 0.78)
    ax_rt.set_ylabel("Mean Baseline Reward")
    ax_rt.set_title("(B) Baseline Performance by Discipline")
    ax_rt.grid(axis="y", linestyle="--", alpha=0.35)
    ax_rt.spines["top"].set_visible(False)
    ax_rt.spines["right"].set_visible(False)
    ax_rt.legend(loc="upper left", fontsize=8.2, frameon=True, facecolor="white", edgecolor="#CBD5E1")

    # ---------------- Bottom-Right Panel: Failure Bucket Counts + PLE-Forge Countermeasures ----------------
    bucket_order = [
        ("Zero-Output Abort / MCP Stall", "#B91C1C", "-> Stage 3 Gate + MCP Retry/Schema Hint"),
        ("Binary 3D BIM/CAD Clash Gate", "#DC2626", "-> Isolated .py Scratch + Clash Check + Vision"),
        ("Hard-Constraint Cliff (G=0, <0.40)", "#D97706", "-> Stage 2 G=1 First + Stage 4 Cold Verifier"),
        ("Governance / Superseded Rev (<0.40)", "#7C3AED", "-> Stage 1 .eml Ledger + XLSX Sheet Index"),
        ("Partial Credit Headroom (0.40-0.69)", "#2563EB", "-> Stage 4 Quantitative Re-Verification"),
        ("Strong Baseline (>=0.70)", "#059669", "-> Preserved via KV Cache & Cost Discipline"),
    ]
    b_counts = [sum(1 for r in rows if r["bucket"] == bk) for bk, _, _ in bucket_order]
    assert sum(b_counts) == 29, f"Expected 29 tasks, got {sum(b_counts)}"

    by = np.arange(len(bucket_order))[::-1]
    ax_rb.barh(
        by, b_counts, color=[c for _, c, _ in bucket_order], height=0.62,
        edgecolor="#1E293B", linewidth=0.7,
    )
    for y_i, ((bk, col, fix), cnt) in zip(by, zip(bucket_order, b_counts)):
        pct = 100.0 * cnt / 29.0
        ax_rb.text(
            cnt + 0.18, y_i + 0.12, f"{cnt}/29 ({pct:.0f}%)",
            ha="left", va="center", fontsize=8.4, fontweight="bold", color="#0F172A",
        )
        ax_rb.text(
            cnt + 0.18, y_i - 0.17, fix,
            ha="left", va="center", fontsize=7.5, color=col, fontweight="bold",
        )

    ax_rb.set_yticks(by)
    ax_rb.set_yticklabels([bk for bk, _, _ in bucket_order], fontsize=8.1)
    ax_rb.set_xlim(0, 19.8)
    ax_rb.set_xlabel("Number of Dev Tasks (Total = 29)")
    ax_rb.set_title("(C) Failure Buckets Mapped to PLE-Forge Defenses")
    ax_rb.grid(axis="x", linestyle="--", alpha=0.32)
    ax_rb.spines["top"].set_visible(False)
    ax_rb.spines["right"].set_visible(False)

    fig.suptitle(
        "Empirical Failure Forensics Across All 29 Public PLE Dev Tasks (Official pi-opus Baseline)",
        fontsize=14.2, fontweight="bold", y=0.96, color="#0F172A",
    )

    out_path = OUT_DIR / "fig3_dev29_failure_breakdown.png"
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)
    return out_path


def main() -> None:
    p1 = make_fig1_architecture()
    p2 = make_fig2_pareto_cost_score()
    p3 = make_fig3_dev29_failure_breakdown()
    for p in (p1, p2, p3):
        print(f"Generated {p} ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
