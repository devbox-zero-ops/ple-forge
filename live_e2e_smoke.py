"""Live E2E API verification of PLE-Forge v2 against Google's OpenAI-compatible Gemini endpoint.

Tests:
1. Streaming SSE + Gemini extra_content thought-signature round-tripping across multi-turn tool calls.
2. Live multimodal `view_image` reading of a real generated PNG structural drawing sheet.
3. Document governance trap (superseded Rev A vs governing Rev B email addendum).
4. Deterministic Pre-Finish Gate + Inside-ZIP audit + Independent Verifier PASS.
Zero secrets printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import tempfile
import zipfile

from PIL import Image, ImageDraw

import harness_v1
import local_runner
import verifier


def load_provider_creds(provider: str) -> tuple[str, str]:
    acc = json.loads(pathlib.Path(r"e:\ai赚钱\.secrets\accounts.json").read_text(encoding="utf-8"))
    if provider == "openrouter":
        tok = (acc.get("openrouter") or {}).get("api_key")
        if not tok:
            raise RuntimeError("No openrouter.api_key found in .secrets/accounts.json")
        return "https://openrouter.ai/api/v1", str(tok).strip()
    tok = (acc.get("google_ai_studio") or {}).get("api_key")
    if not tok:
        raise RuntimeError("No google_ai_studio.api_key found in .secrets/accounts.json")
    return "https://generativelanguage.googleapis.com/v1beta/openai", str(tok).strip()


def create_engineering_sandbox(root: pathlib.Path) -> None:
    (root / "project").mkdir(parents=True, exist_ok=True)
    # 1. Superseded Rev A spec (120 kN load)
    (root / "project" / "spec_revA_2025.txt").write_text(
        "SPEC REV A (2025-01-10): Factored beam load Wu = 120 kN, span L = 6.0 m. "
        "Note: Check correspondence for latest revision.\n",
        encoding="utf-8",
    )
    # 2. Governing Rev B email addendum (180 kN load, max deflection L/360)
    (root / "project" / "addendum_revB_2026.eml").write_text(
        "From: eor@structural-firm.example\nDate: 2026-06-15\nSubject: Addendum 1 - Rev B Governing Load\n\n"
        "Rev A is SUPERSEDED. Governing factored uniform load on the simply supported beam is "
        "W_total = 180 kN over span L = 6.0 m (i.e. w = 30 kN/m). "
        "Safety factor constraint: beam bending capacity Mn_design MUST be >= M_u = w*L^2/8 with ratio <= 0.90.\n",
        encoding="utf-8",
    )
    # 3. Real PNG engineering drawing showing required section clearance & beam tag B-104
    img = Image.new("RGB", (640, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 620, 240], outline=(0, 0, 0), width=3)
    draw.text((45, 45), "STRUCTURAL DRAWING S-201 (GOVERNING)", fill=(0, 0, 0))
    draw.text((45, 95), "BEAM ID: B-104   SPAN L = 6.0 m", fill=(0, 0, 180))
    draw.text((45, 140), "MAX DEPTH CLEARANCE = 450 mm", fill=(180, 0, 0))
    draw.text((45, 185), "REQUIRED MIN CAPACITY = 150.0 kN-m (CHECK M_u <= 0.90*phiMn)", fill=(0, 100, 0))
    img.save(root / "project" / "S-201_beam_plan.png", format="PNG")


async def run_live(provider: str, model_name: str) -> None:
    base_url, api_key = load_provider_creds(provider)
    with tempfile.TemporaryDirectory(prefix="ple_live_e2e_") as td:
        sandbox = pathlib.Path(td)
        create_engineering_sandbox(sandbox)

        instruction = (
            "You are working in `/app`. Read ALL files in `/app/project/` including the PNG drawing "
            "`/app/project/S-201_beam_plan.png` using `view_image` and determine the governing revision.\n"
            "Compute the governing simply-supported maximum factored moment M_u = w * L^2 / 8 (kN-m) "
            "and minimum required design capacity phiMn >= M_u / 0.90.\n"
            "Write `/app/output/calc.json` with keys `beam_id`, `governing_rev`, `max_depth_mm`, `mu_knm`, `min_phi_mn_knm` "
            "AND package it into `/app/output/submission.zip` containing `calc.json` and a brief `summary.md`."
        )

        cfg = harness_v1.HarnessConfig(
            model_name=model_name,
            model_base_url=base_url,
            model_api_key=api_key,
            reasoning_effort="low" if provider == "gemini" else "",
            max_output_tokens=4096,
            enable_workspace_probe=True,
            enable_prefinish_gate=True,
            max_verify_rounds=1,
            stream=True,
        )

        sim = await local_runner.run_local_protocol_session(
            instruction=instruction,
            sandbox_dir=sandbox,
            workdir="/app",
            llm_client=None,
            config=cfg,
            agent_timeout_sec=180,
        )

        print(f"PROVIDER={provider} MODEL={model_name}")
        print("ERROR:", sim.error_message)
        print("USAGE_EVENTS:", len(sim.usage_events))
        print("LOGS:")
        for line in sim.logs:
            print(" ", line)
        print("DONE_MESSAGE:", (sim.done_message or "")[:500])

        zip_path = sandbox / "output" / "submission.zip"
        assert sim.error_message is None, f"Harness returned error: {sim.error_message}"
        assert zip_path.is_file(), "submission.zip missing!"
        audit = verifier.audit_local_file(zip_path)
        print("ZIP_AUDIT:", audit.ok, audit.details, audit.errors)
        assert audit.ok, f"ZIP audit failed: {audit.errors}"

        with zipfile.ZipFile(zip_path) as zf:
            calc = json.loads(zf.read("calc.json").decode("utf-8"))
        print("EXTRACTED_CALC:", calc)
        assert "104" in str(calc.get("beam_id", "")), f"Vision missed beam_id B-104: {calc}"
        assert abs(float(calc["mu_knm"]) - 135.0) < 0.5, f"Wrong governing M_u (Rev B = 135): {calc}"
        assert abs(float(calc["min_phi_mn_knm"]) - 150.0) < 0.5, f"Wrong min_phi_mn: {calc}"
        assert int(float(calc["max_depth_mm"])) == 450, f"Vision missed max_depth_mm=450: {calc}"
        print(f"LIVE_PLE_FORGE_V2_E2E ({provider}/{model_name}): 100% PASS!")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default="gemini", choices=["gemini", "openrouter"])
    p.add_argument("--model", default="gemini-3.5-flash-lite")
    args = p.parse_args()
    asyncio.run(run_live(args.provider, args.model))
