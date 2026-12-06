# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""General-purpose local evaluator for official PLE dev tasks (no Docker required).

Stages any task package (`instruction.md`, `environment/Dockerfile`, `environment/filesystem/`),
runs `PLE-Forge` over Protocol v1 WebSocket (`local_runner.py`), audits produced deliverables
with `verifier.py`, and emits Stage 1 Score-vs-Cost telemetry using frozen competition pricing.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import re
import shutil
import tempfile
import time
from typing import Any

import harness_v1
import local_runner
import verifier


def load_api_creds(provider: str) -> tuple[str, str]:
    if provider == "gemini":
        env_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if env_key:
            return "https://generativelanguage.googleapis.com/v1beta/openai", env_key.strip()
        acc = json.loads(pathlib.Path(r"e:\ai赚钱\.secrets\accounts.json").read_text(encoding="utf-8"))
        tok = (acc.get("google_ai_studio") or {}).get("api_key")
        if not tok:
            raise RuntimeError("Missing GEMINI_API_KEY and google_ai_studio.api_key")
        return "https://generativelanguage.googleapis.com/v1beta/openai", str(tok).strip()
    env_key = os.environ.get("OPENROUTER_API_KEY")
    if env_key:
        return "https://openrouter.ai/api/v1", env_key.strip()
    acc = json.loads(pathlib.Path(r"e:\ai赚钱\.secrets\accounts.json").read_text(encoding="utf-8"))
    tok = (acc.get("openrouter") or {}).get("api_key")
    if not tok:
        raise RuntimeError("Missing OPENROUTER_API_KEY and openrouter.api_key")
    return "https://openrouter.ai/api/v1", str(tok).strip()


def detect_mount_and_workdir(dockerfile_path: pathlib.Path) -> tuple[str, str, dict[str, str]]:
    """Parses COPY destination, WORKDIR, and `ln -s` aliases from an official task Dockerfile."""
    mount_root = "/filesystem"
    workdir = "/filesystem"
    aliases: dict[str, str] = {}
    if not dockerfile_path.is_file():
        return mount_root, workdir, aliases
    text = dockerfile_path.read_text(encoding="utf-8", errors="replace")
    m_copy = re.search(r"^\s*COPY\s+filesystem/\s+(/[^\s]+)", text, re.M)
    if m_copy:
        mount_root = m_copy.group(1).rstrip("/")
    m_wd = re.search(r"^\s*WORKDIR\s+(/[^\s]+)", text, re.M)
    if m_wd:
        workdir = m_wd.group(1).rstrip("/")
    for m_ln in re.finditer(r"\bln\s+-s(?:fn)?\s+(/[^\s;&|]+)\s+(/[^\s;&|]+)", text):
        src_p = m_ln.group(1).rstrip("/")
        dst_p = m_ln.group(2).rstrip("/")
        if src_p and dst_p and src_p != dst_p:
            aliases[dst_p] = src_p
    return mount_root, workdir, aliases


async def run_dev_task(
    task_dir: pathlib.Path,
    provider: str,
    model_name: str,
    timeout_sec: int,
    max_verify_rounds: int,
    out_dir: pathlib.Path | None,
    reasoning_effort: str | None = None,
    compact_at_tokens: int = 160_000,
    stream_read_timeout_sec: float = 120.0,
    max_output_tokens: int = 16384,
    stream: bool = True,
    fallback_models: tuple[str, ...] = (),
) -> dict[str, Any]:
    instr_path = task_dir / "instruction.md"
    if not instr_path.is_file():
        raise FileNotFoundError(f"Missing instruction.md in {task_dir}")
    instruction = instr_path.read_text(encoding="utf-8", errors="replace")
    mount_root, workdir, path_aliases = detect_mount_and_workdir(task_dir / "environment" / "Dockerfile")

    src_fs = task_dir / "environment" / "filesystem"
    if not src_fs.is_dir():
        src_fs = task_dir / "environment" / "files"
    if not src_fs.is_dir():
        raise FileNotFoundError(f"Missing environment/filesystem or files in {task_dir}")

    base_url, api_key = load_api_creds(provider)
    started = time.monotonic()

    with tempfile.TemporaryDirectory(prefix=f"ple_dev_{task_dir.name}_") as td:
        sandbox_root = pathlib.Path(td)
        # Stage filesystem contents matching the container's WORKDIR + mount_root layout
        src_fs_effective = src_fs
        ignore_pat = shutil.ignore_patterns("__pycache__", "*.pyc")
        if workdir == mount_root:
            staged_fs = sandbox_root
            shutil.copytree(src_fs, staged_fs, dirs_exist_ok=True, ignore=ignore_pat)
            session_workdir = workdir
        elif mount_root.startswith(workdir.rstrip("/") + "/"):
            rel_mount = mount_root[len(workdir.rstrip("/")) + 1 :]
            staged_fs = sandbox_root / rel_mount
            shutil.copytree(src_fs, staged_fs, ignore=ignore_pat)
            session_workdir = workdir
        elif workdir.startswith(mount_root.rstrip("/") + "/") and (
            src_fs / workdir[len(mount_root.rstrip("/")) + 1 :]
        ).is_dir():
            rel_wd = workdir[len(mount_root.rstrip("/")) + 1 :]
            src_fs_effective = src_fs / rel_wd
            staged_fs = sandbox_root
            shutil.copytree(src_fs_effective, staged_fs, dirs_exist_ok=True, ignore=ignore_pat)
            session_workdir = workdir
        else:
            mount_rel = mount_root.lstrip("/")
            staged_fs = sandbox_root / mount_rel
            shutil.copytree(src_fs, staged_fs, ignore=ignore_pat)
            session_workdir = "/"

        eff = reasoning_effort if reasoning_effort is not None else ("low" if provider == "gemini" else "")
        cfg = harness_v1.HarnessConfig(
            model_name=model_name,
            model_base_url=base_url,
            model_api_key=api_key,
            reasoning_effort=eff,
            max_output_tokens=max_output_tokens,
            compact_at_tokens=compact_at_tokens,
            enable_workspace_probe=True,
            enable_prefinish_gate=True,
            max_verify_rounds=max_verify_rounds,
            stream=stream,
            stream_read_timeout_sec=stream_read_timeout_sec,
            request_timeout_sec=240.0 if not stream else 1740.0,
            fallback_models=fallback_models,
        )

        sim = await local_runner.run_local_protocol_session(
            instruction=instruction,
            sandbox_dir=sandbox_root,
            workdir=session_workdir,
            llm_client=None,
            config=cfg,
            agent_timeout_sec=timeout_sec,
            path_aliases=path_aliases,
        )
        elapsed = round(time.monotonic() - started, 2)

        # Collect token usage & frozen-pricing Pareto projections
        tot_in = sum(int(e.get("input_tokens") or 0) for e in sim.usage_events)
        tot_out = sum(int(e.get("output_tokens") or 0) for e in sim.usage_events)
        tot_cache = sum(int(e.get("cache_read_tokens") or 0) for e in sim.usage_events)
        cache_pct = round(100.0 * tot_cache / max(1, tot_in), 2)

        cost_projections = {
            m: round(
                sum(
                    verifier.estimate_cost_usd(
                        m,
                        int(e.get("input_tokens") or 0),
                        int(e.get("output_tokens") or 0),
                        int(e.get("cache_read_tokens") or 0),
                    )
                    for e in sim.usage_events
                ),
                5,
            )
            for m in ("gemini-4-neon", "gemini-4-hydrogen", "gemini-3.8-flash", "claude-opus-5-5", "gemma-4-26b")
        }

        # Find created/modified files under staged_fs
        created_outputs: list[dict[str, Any]] = []
        for p in sorted(staged_fs.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            rel = p.relative_to(staged_fs)
            orig = src_fs_effective / rel
            if not orig.exists() or orig.stat().st_size != p.stat().st_size or orig.read_bytes() != p.read_bytes():
                audit = verifier.audit_local_file(p)
                created_outputs.append(
                    {
                        "rel_path": rel.as_posix(),
                        "bytes": p.stat().st_size,
                        "audit_ok": audit.ok,
                        "audit_errors": audit.errors[:5],
                        "audit_details": audit.details,
                    }
                )
                if out_dir is not None:
                    dst = out_dir / "outputs" / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, dst)

        contract = verifier.extract_deliverable_contract(instruction, session_workdir)
        report = {
            "task_id": task_dir.name,
            "provider": provider,
            "model_name": model_name,
            "mount_root": mount_root,
            "dockerfile_workdir": workdir,
            "path_aliases": path_aliases,
            "deliverable_contract": {
                "required_files": list(contract.required_files),
                "optional_files": list(contract.optional_files),
            },
            "elapsed_sec": elapsed,
            "error_message": sim.error_message,
            "llm_calls": len(sim.usage_events),
            "tool_requests": len(sim.requests),
            "tokens": {
                "input": tot_in,
                "cached": tot_cache,
                "output": tot_out,
                "cache_hit_pct": cache_pct,
            },
            "frozen_stage2_cost_usd_projection": cost_projections,
            "created_or_modified_files": created_outputs,
            "logs_tail": sim.logs[-25:],
            "done_message_preview": (sim.done_message or "")[:600],
        }
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "telemetry.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            (out_dir / "full_logs.txt").write_text(
                "\n".join(sim.logs), encoding="utf-8"
            )
            compact_reqs = [
                {
                    "type": r.get("type"),
                    "path": r.get("path"),
                    "command": (str(r.get("command") or "")[:400] if r.get("type") == "exec" else None),
                }
                for r in sim.requests
            ]
            (out_dir / "requests_trace.json").write_text(
                json.dumps(compact_reqs, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--task-dir", required=True, type=pathlib.Path)
    ap.add_argument("--provider", default="gemini", choices=["gemini", "openrouter"])
    ap.add_argument("--model", default="gemini-3.5-flash-lite")
    ap.add_argument("--timeout-sec", type=int, default=180)
    ap.add_argument("--max-verify-rounds", type=int, default=1)
    ap.add_argument("--reasoning-effort", default=None)
    ap.add_argument("--compact-at-tokens", type=int, default=160_000)
    ap.add_argument("--stream-read-timeout", type=float, default=120.0)
    ap.add_argument("--max-output-tokens", type=int, default=16384)
    ap.add_argument("--fallback-models", default="")
    ap.add_argument("--no-stream", action="store_true")
    ap.add_argument("--out-dir", type=pathlib.Path, default=None)
    args = ap.parse_args()
    fb_models = tuple(m.strip() for m in str(args.fallback_models or "").split(",") if m.strip())
    rep = asyncio.run(
        run_dev_task(
            args.task_dir,
            args.provider,
            args.model,
            args.timeout_sec,
            args.max_verify_rounds,
            args.out_dir,
            reasoning_effort=args.reasoning_effort,
            compact_at_tokens=args.compact_at_tokens,
            stream_read_timeout_sec=args.stream_read_timeout,
            max_output_tokens=args.max_output_tokens,
            stream=not args.no_stream,
            fallback_models=fb_models,
        )
    )
    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
