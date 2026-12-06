# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""General-purpose local multi-task PLE benchmark runner, native grader & kit.artifacts exporter.

Launches the real `serve.py` submission process over WebSocket using official
`upstream-ple/kit/protocol.py` frames, stages each task in an isolated temporary
workspace copy, executes native official task graders on Windows/Linux, records
cost/latency/token/cache telemetry, exports a `kit.artifacts`-compliant bundle,
and validates it programmatically via `upstream-ple/kit/artifacts.py` (`review` +
`materialize` + `read_replay`).

Zero task-specific hardcoding or memorized answers. Safe `--dry-run` mode drives
the real `serve.py` subprocess against an embedded local stub OpenAI SSE endpoint
without consuming any remote LLM API quota.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as dt
import hashlib
import importlib.util
import json
import os
import pathlib
import posixpath
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
UPSTREAM_PLE = REPO_ROOT / "upstream-ple"

for _p in (str(REPO_ROOT), str(UPSTREAM_PLE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import websockets  # noqa: E402

import eval_dev_task  # noqa: E402
import local_runner  # noqa: E402
import verifier  # noqa: E402
from kit import artifacts as ple_artifacts  # noqa: E402
from kit import protocol as ple_protocol  # noqa: E402
from kit import spec as ple_spec  # noqa: E402

DEFAULT_TASKS = (
    "data-center-site-model",
    "lv-cable-sizing",
    "wind-diaphragm-shear",
    "data-hall-mep-routing",
)

# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_py_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def _cut_utf8(data: bytes, limit: int) -> bytes:
    if len(data) <= limit:
        return data
    end = limit
    while end > 0 and (data[end] & 0xC0) == 0x80:
        end -= 1
    return data[:end]


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_module_from_path(name: str, path: pathlib.Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_gemini_creds() -> tuple[str, str]:
    env_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if env_key:
        return "https://generativelanguage.googleapis.com/v1beta/openai", env_key.strip()
    secrets_path = pathlib.Path(r"e:\ai赚钱\.secrets\accounts.json")
    if secrets_path.is_file():
        acc = json.loads(secrets_path.read_text(encoding="utf-8"))
        tok = (acc.get("google_ai_studio") or {}).get("api_key")
        if tok:
            return "https://generativelanguage.googleapis.com/v1beta/openai", str(tok).strip()
    raise RuntimeError(
        "Missing GEMINI_API_KEY / GOOGLE_API_KEY and google_ai_studio.api_key in .secrets/accounts.json"
    )


def _load_dev_domains(dev_set_path: pathlib.Path) -> dict[str, str]:
    import yaml  # local dependency already required by kit.artifacts

    raw = yaml.safe_load(dev_set_path.read_text(encoding="utf-8")) or {}
    return {
        str(t["id"]): str(t.get("domain") or "")
        for t in (raw.get("tasks") or [])
        if isinstance(t, dict) and t.get("id")
    }


# ---------------------------------------------------------------------------
# Embedded strictly general-purpose dry-run OpenAI SSE stub server
# ---------------------------------------------------------------------------

_DRY_RUN_IFC_GEN = """
import pathlib, sys
out = pathlib.Path(sys.argv[1])
out.parent.mkdir(parents=True, exist_ok=True)
try:
    import ifcopenshell, ifcopenshell.guid
    m = ifcopenshell.file(schema="IFC4")
    proj = m.createIfcProject(ifcopenshell.guid.new(), None, "DryRunProject")
    origin = m.createIfcCartesianPoint((0.0, 0.0, 0.0))
    axis_z = m.createIfcDirection((0.0, 0.0, 1.0))
    axis_x = m.createIfcDirection((1.0, 0.0, 0.0))
    ax3 = m.createIfcAxis2Placement3D(origin, axis_z, axis_x)
    ctx = m.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-5, ax3)
    subctx = m.createIfcGeometricRepresentationSubContext("Body", "Model", None, None, None, None, ctx, None, "MODEL_VIEW", None)
    proj.RepresentationContexts = [ctx]
    proj.UnitsInContext = m.createIfcUnitAssignment([m.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE")])
    lp_site = m.createIfcLocalPlacement(None, ax3)
    site = m.createIfcSite(ifcopenshell.guid.new(), None, "Site", None, None, lp_site)
    lp_bldg = m.createIfcLocalPlacement(lp_site, ax3)
    bldg = m.createIfcBuilding(ifcopenshell.guid.new(), None, "Building", None, None, lp_bldg)
    m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj, [site])
    m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, site, [bldg])
    prof = m.createIfcRectangleProfileDef("AREA", "StubRect", None, 2.0, 2.0)
    solid = m.createIfcExtrudedAreaSolid(prof, ax3, axis_z, 3.0)
    rep = m.createIfcShapeRepresentation(subctx, "Body", "SweptSolid", [solid])
    pdef = m.createIfcProductDefinitionShape(None, None, [rep])
    lp_el = m.createIfcLocalPlacement(lp_bldg, ax3)
    el = m.createIfcBuildingElementProxy(ifcopenshell.guid.new(), None, "DryRunStub", None, None, lp_el, pdef)
    m.createIfcRelContainedInSpatialStructure(ifcopenshell.guid.new(), None, None, None, [el], bldg)
    m.write(str(out))
except ImportError:
    out.write_text("ISO-10303-21;\\nHEADER;\\nFILE_DESCRIPTION(('DryRun'),'2;1');\\nFILE_NAME('stub.ifc','2026-01-01',(''),(''),'','','');\\nFILE_SCHEMA(('IFC4'));\\nENDSEC;\\nDATA;\\nENDSEC;\\nEND-ISO-10303-21;\\n", encoding="utf-8")
print("WROTE_IFC", out)
""".strip()

_DRY_RUN_PY_SCRIPT = '''#!/usr/bin/env python3
"""Minimal syntactically valid dry-run deliverable script (zero task hardcoding)."""
from __future__ import annotations

import pathlib
import sys


def main() -> None:
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("model.ifc")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "ISO-10303-21;\\nHEADER;\\nFILE_DESCRIPTION(('DryRun'),'2;1');\\n"
        "FILE_NAME('stub.ifc','2026-01-01',(''),(''),'','','');\\n"
        "FILE_SCHEMA(('IFC4'));\\nENDSEC;\\nDATA;\\nENDSEC;\\nEND-ISO-10303-21;\\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
'''


def _extract_target_path_from_messages(messages: list[dict[str, Any]]) -> str:
    """Extracts the first candidate deliverable path from the system/user prompt generically."""
    sys_text = ""
    user_text = ""
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        txt = content if isinstance(content, str) else json.dumps(content or "")
        if role == "system" and not sys_text:
            sys_text = txt
        elif role == "user" and not user_text:
            user_text = txt
    # 1. Check harness auto-detected contract block in system prompt
    if "Auto-detected candidate deliverable path(s)" in sys_text:
        for line in sys_text.splitlines():
            s = line.strip()
            if s.startswith("- `") and s.endswith("`"):
                cand = s[3:-1].strip()
                if cand.startswith("/"):
                    return cand
    # 2. Fallback to general-purpose extractor on user instruction
    contract = verifier.extract_deliverable_contract(user_text, "/app")
    if contract.required_files:
        return contract.required_files[0]
    return "/app/dry_run_output.md"


def _build_dry_run_tool_calls(target_path: str) -> list[dict[str, Any]]:
    ext = posixpath.splitext(target_path)[1].lower()
    if ext == ".ifc":
        return [
            {
                "index": 0,
                "id": "dry_tc_1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": json.dumps({"path": "/tmp/dry_gen_ifc.py", "content": _DRY_RUN_IFC_GEN}),
                },
            },
            {
                "index": 1,
                "id": "dry_tc_2",
                "type": "function",
                "function": {
                    "name": "bash",
                    "arguments": json.dumps({"command": f'python3 /tmp/dry_gen_ifc.py "{target_path}"'}),
                },
            },
        ]
    if ext == ".zip":
        py_zip = (
            "import pathlib, sys, zipfile; "
            "p = pathlib.Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); "
            "zf = zipfile.ZipFile(p, 'w'); zf.writestr('summary.md', '# Dry-run placeholder archive\\n'); zf.close(); "
            "print('WROTE_ZIP', p)"
        )
        return [
            {
                "index": 0,
                "id": "dry_tc_1",
                "type": "function",
                "function": {
                    "name": "bash",
                    "arguments": json.dumps({"command": f'python3 -c {json.dumps(py_zip)} "{target_path}"'}),
                },
            }
        ]
    if ext == ".py":
        return [
            {
                "index": 0,
                "id": "dry_tc_1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": json.dumps({"path": target_path, "content": _DRY_RUN_PY_SCRIPT}),
                },
            }
        ]
    if ext == ".json":
        content = json.dumps({"status": "dry_run_placeholder"}, indent=2) + "\n"
    else:
        content = "# Dry-Run Placeholder Deliverable\nGenerated by synthetic dry-run stub.\n"
    return [
        {
            "index": 0,
            "id": "dry_tc_1",
            "type": "function",
            "function": {
                "name": "write_file",
                "arguments": json.dumps({"path": target_path, "content": content}),
            },
        }
    ]


class _DryRunOpenAIServer:
    """Local OpenAI-compatible SSE stub server for zero-quota `--dry-run` E2E verification."""

    def __init__(self) -> None:
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}/v1"
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "_DryRunOpenAIServer":
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                msgs = body.get("messages") or []
                has_tool = any(m.get("role") == "tool" for m in msgs)
                stream = bool(body.get("stream", True))

                if not has_tool:
                    target = _extract_target_path_from_messages(msgs)
                    tcs = _build_dry_run_tool_calls(target)
                    usage = {
                        "prompt_tokens": 1200,
                        "completion_tokens": 180,
                        "prompt_tokens_details": {"cached_tokens": 0},
                    }
                    if stream:
                        chunks = [
                            {"choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tcs}, "finish_reason": None}]},
                            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}], "usage": usage},
                        ]
                    else:
                        non_stream = {
                            "choices": [{"index": 0, "message": {"role": "assistant", "content": None, "tool_calls": tcs}, "finish_reason": "tool_calls"}],
                            "usage": usage,
                        }
                else:
                    target = _extract_target_path_from_messages(msgs)
                    summary = (
                        f"Dry-run synthetic agent generated deliverable `{target}` via real `serve.py` Protocol v1 session "
                        "and passed deterministic pre-finish checks."
                    )
                    usage = {
                        "prompt_tokens": 1600,
                        "completion_tokens": 60,
                        "prompt_tokens_details": {"cached_tokens": 960},
                    }
                    if stream:
                        chunks = [
                            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": summary}, "finish_reason": None}]},
                            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage},
                        ]
                    else:
                        non_stream = {
                            "choices": [{"index": 0, "message": {"role": "assistant", "content": summary}, "finish_reason": "stop"}],
                            "usage": usage,
                        }

                self.send_response(200)
                if stream:
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for ch in chunks:
                        try:
                            self.wfile.write(("data: " + json.dumps(ch) + "\n\n").encode("utf-8"))
                            self.wfile.flush()
                        except OSError:
                            return
                    try:
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                else:
                    raw = json.dumps(non_stream).encode("utf-8")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


# ---------------------------------------------------------------------------
# Workspace staging & container-path mapping
# ---------------------------------------------------------------------------


def stage_task_workspace(
    task_dir: pathlib.Path, sandbox_root: pathlib.Path
) -> dict[str, Any]:
    """Stages an official task's `environment/filesystem/` into `sandbox_root` matching Dockerfile layout."""
    mount_root, workdir, path_aliases = eval_dev_task.detect_mount_and_workdir(
        task_dir / "environment" / "Dockerfile"
    )
    src_fs = task_dir / "environment" / "filesystem"
    if not src_fs.is_dir():
        src_fs = task_dir / "environment" / "files"
    if not src_fs.is_dir():
        raise FileNotFoundError(f"Missing environment/filesystem or environment/files in {task_dir}")

    ignore_pat = shutil.ignore_patterns("__pycache__", "*.pyc")
    src_fs_effective = src_fs
    if workdir == mount_root:
        staged_fs = sandbox_root
        shutil.copytree(src_fs, staged_fs, dirs_exist_ok=True, ignore=ignore_pat)
        session_workdir = workdir
        staged_container_prefix = workdir.rstrip("/")
    elif mount_root.startswith(workdir.rstrip("/") + "/"):
        rel_mount = mount_root[len(workdir.rstrip("/")) + 1 :]
        staged_fs = sandbox_root / rel_mount
        shutil.copytree(src_fs, staged_fs, ignore=ignore_pat)
        session_workdir = workdir
        staged_container_prefix = mount_root.rstrip("/")
    elif workdir.startswith(mount_root.rstrip("/") + "/") and (
        src_fs / workdir[len(mount_root.rstrip("/")) + 1 :]
    ).is_dir():
        rel_wd = workdir[len(mount_root.rstrip("/")) + 1 :]
        src_fs_effective = src_fs / rel_wd
        staged_fs = sandbox_root
        shutil.copytree(src_fs_effective, staged_fs, dirs_exist_ok=True, ignore=ignore_pat)
        session_workdir = workdir
        staged_container_prefix = workdir.rstrip("/")
    else:
        mount_rel = mount_root.lstrip("/")
        staged_fs = sandbox_root / mount_rel
        shutil.copytree(src_fs, staged_fs, ignore=ignore_pat)
        session_workdir = "/"
        staged_container_prefix = mount_root.rstrip("/")

    # Snapshot initial file hashes for exact created/modified/deleted diff
    initial_hashes: dict[str, str] = {}
    for p in sorted(sandbox_root.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        rel = p.relative_to(sandbox_root).as_posix()
        initial_hashes[rel] = _sha256_file(p)

    return {
        "mount_root": mount_root,
        "dockerfile_workdir": workdir,
        "session_workdir": session_workdir,
        "staged_fs": staged_fs,
        "staged_container_prefix": staged_container_prefix,
        "path_aliases": path_aliases,
        "initial_hashes": initial_hashes,
    }


def _sandbox_rel_to_container_path(rel_posix: str, session_workdir: str) -> str:
    wd = (session_workdir or "/").rstrip("/")
    if not wd:
        return "/" + rel_posix.lstrip("/")
    return f"{wd}/{rel_posix.lstrip('/')}"


def _locate_candidate_deliverable(
    dev_task: ple_artifacts.DevTask,
    sandbox_root: pathlib.Path,
    session_workdir: str,
    path_aliases: dict[str, str],
) -> tuple[pathlib.Path | None, str | None]:
    """Finds the first existing candidate deliverable file matching `dev_task.deliverables`."""
    for d in dev_task.deliverables:
        if d.endswith("/"):
            continue
        try:
            cand = local_runner._resolve_sandbox_path(
                d, sandbox_root, session_workdir, path_aliases=path_aliases
            )
            if cand.is_file():
                return cand, d
        except ValueError:
            continue
    return None, None


# ---------------------------------------------------------------------------
# Real `serve.py` WebSocket driver using official `kit.protocol`
# ---------------------------------------------------------------------------


async def run_task_over_serve_ws(
    *,
    ws_url: str,
    task_id: str,
    run_id: str,
    instruction: str,
    sandbox_root: pathlib.Path,
    session_workdir: str,
    path_aliases: dict[str, str],
    timeout_sec: int,
) -> dict[str, Any]:
    """Connects to running `serve.py` over WebSocket and executes one official `kit.protocol` session."""
    logs: list[str] = []
    usage_events: list[dict[str, Any]] = []
    requests_trace: list[dict[str, Any]] = []
    done_message: str | None = None
    error_message: str | None = None
    protocol_frames_validated = 0
    protocol_errors: list[str] = []
    cancel_sent = False

    started = time.monotonic()

    with tempfile.TemporaryDirectory(prefix=f"ple_batch_tmp_{task_id}_") as tmp_td:
        tmp_dir = pathlib.Path(tmp_td)
        async with websockets.connect(
            ws_url,
            max_size=ple_protocol.MAX_FRAME_BYTES,
            ping_interval=None,
            proxy=None,
        ) as ws:
            task_frame = ple_protocol.task_message(
                session=f"{run_id}-{task_id}",
                instruction=instruction,
                workdir=session_workdir,
                agent_timeout_sec=timeout_sec,
                mcp_servers=[],
            )
            await ws.send(json.dumps(task_frame))

            deadline = time.monotonic() + float(timeout_sec) + 15.0

            async def _watchdog() -> None:
                nonlocal cancel_sent
                rem = deadline - time.monotonic()
                if rem > 0:
                    await asyncio.sleep(rem)
                cancel_sent = True
                try:
                    await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))
                except Exception:
                    pass

            wd_task = asyncio.create_task(_watchdog())
            try:
                while True:
                    wait_lim = (
                        ple_protocol.CANCEL_GRACE_SEC + 5.0
                        if cancel_sent
                        else max(10.0, deadline - time.monotonic() + ple_protocol.CANCEL_GRACE_SEC)
                    )
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=wait_lim)
                    except (asyncio.TimeoutError, websockets.exceptions.ConnectionClosed):
                        if done_message is None and error_message is None:
                            error_message = "WebSocket closed or timed out before done frame"
                        break

                    try:
                        msg = ple_protocol.parse_frame(raw)
                        protocol_frames_validated += 1
                    except ple_protocol.ProtocolError as exc:
                        protocol_errors.append(str(exc))
                        if exc.rid:
                            await ws.send(json.dumps(ple_protocol.error_result(exc.rid, str(exc))))
                        continue

                    kind = msg["type"]
                    if kind == "log":
                        logs.append(str(msg.get("text") or ""))
                    elif kind == "usage":
                        try:
                            usage_events.append(ple_protocol.check_usage(msg))
                        except ple_protocol.ProtocolError as exc:
                            protocol_errors.append(str(exc))
                    elif kind == "done":
                        done_message = str(msg.get("final_message") or "")
                        break
                    elif kind == "error":
                        error_message = str(msg.get("message") or "")
                        break
                    elif kind in ple_protocol.REQUESTS:
                        try:
                            req = ple_protocol.check_request(msg)
                        except ple_protocol.ProtocolError as exc:
                            protocol_errors.append(str(exc))
                            if exc.rid:
                                await ws.send(json.dumps(ple_protocol.error_result(exc.rid, str(exc))))
                            continue
                        requests_trace.append(
                            {
                                "type": req["type"],
                                "id": req["id"],
                                "path": req.get("path"),
                                "command": (str(req.get("command") or "")[:400] if req["type"] == "exec" else None),
                            }
                        )
                        reply = await asyncio.to_thread(
                            local_runner._handle_request,
                            msg,
                            sandbox_root,
                            session_workdir,
                            None,
                            tmp_dir=tmp_dir,
                            path_aliases=path_aliases,
                        )
                        await ws.send(json.dumps({"type": "result", "id": req["id"], **reply}))
            finally:
                if not wd_task.done():
                    wd_task.cancel()

    elapsed_sec = round(time.monotonic() - started, 2)
    return {
        "elapsed_sec": elapsed_sec,
        "done_message": done_message,
        "error_message": error_message,
        "logs": logs,
        "usage_events": usage_events,
        "requests_trace": requests_trace,
        "protocol_frames_validated": protocol_frames_validated,
        "protocol_errors": protocol_errors,
        "cancel_sent": cancel_sent,
    }


# ---------------------------------------------------------------------------
# Official native Windows/Linux task graders
# ---------------------------------------------------------------------------


def grade_task_native(
    *,
    task_id: str,
    task_dir: pathlib.Path,
    candidate_path: pathlib.Path | None,
    grade_out_dir: pathlib.Path,
) -> dict[str, Any]:
    """Runs the task's official native grader on `candidate_path` and returns normalized reward + metrics."""
    grade_out_dir.mkdir(parents=True, exist_ok=True)
    tests_dir = task_dir / "tests"
    env = _clean_py_env()
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")

    if candidate_path is None or not candidate_path.is_file():
        res = {
            "graded": True,
            "grader_kind": "missing_deliverable",
            "reward": 0.0,
            "grader_score": 0.0,
            "paper_score": 0.0,
            "exec_status": "ERR_NO_SUBMISSION",
            "note": "Required deliverable file not found in workspace",
            "metrics": {"combined_score": 0.0, "valid": 0.0, "exec_status": "ERR_NO_SUBMISSION"},
        }
        (grade_out_dir / "grader_metrics.json").write_text(
            json.dumps(res["metrics"], indent=2), encoding="utf-8"
        )
        return res

    # 1. Frontier IFC site evaluator (`data-center-site-model`, etc.)
    dc_eval = tests_dir / "evaluator" / "frontier_eval" / "evaluate.py"
    if dc_eval.is_file():
        with tempfile.TemporaryDirectory(prefix=f"ple_grade_{task_id}_") as gtd:
            proc = subprocess.run(
                [sys.executable, str(dc_eval), str(candidate_path)],
                cwd=gtd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
            m_path = pathlib.Path(gtd) / "metrics.json"
            metrics = (
                json.loads(m_path.read_text(encoding="utf-8"))
                if m_path.is_file()
                else {"combined_score": 0.0, "valid": 0.0, "grader_stderr": proc.stderr[-500:]}
            )
        score = float(metrics.get("combined_score") or 0.0)
        score = min(max(score, 0.0), 1.0)
        (grade_out_dir / "grader_metrics.json").write_text(
            json.dumps(metrics, indent=2), encoding="utf-8"
        )
        return {
            "graded": True,
            "grader_kind": "frontier_eval/evaluate.py",
            "reward": round(score, 6),
            "grader_score": round(score, 6),
            "paper_score": round(score, 6),
            "exec_status": str(metrics.get("verdict") or ("ok" if proc.returncode == 0 else f"rc={proc.returncode}")),
            "note": (
                f"verdict={metrics.get('verdict')} valid={metrics.get('valid')} "
                f"cfrac={metrics.get('constraint_fraction', '-')}"
            ),
            "metrics": metrics,
        }

    # 2. Frontier MEP script evaluator (`data-hall-mep-routing`, `data-hall-mep-routing-offset`)
    mep_eval = tests_dir / "evaluator" / "frontier_eval" / "evaluate_submission.py"
    if mep_eval.is_file():
        m_out = grade_out_dir / "grader_metrics.json"
        a_out = grade_out_dir / "grader_artifacts.json"
        proc = subprocess.run(
            [
                sys.executable,
                str(mep_eval),
                "--candidate",
                str(candidate_path),
                "--benchmark-dir",
                str(tests_dir / "evaluator"),
                "--metrics-out",
                str(m_out),
                "--artifacts-out",
                str(a_out),
                "--unsandboxed",
            ],
            cwd=str(grade_out_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        metrics = (
            json.loads(m_out.read_text(encoding="utf-8"))
            if m_out.is_file()
            else {"combined_score": 0.0, "valid": 0.0, "exec_status": "ERR_GRADE", "stderr": proc.stderr[-500:]}
        )
        score = min(max(float(metrics.get("combined_score") or 0.0), 0.0), 1.0)
        return {
            "graded": True,
            "grader_kind": "frontier_eval/evaluate_submission.py --unsandboxed",
            "reward": round(score, 6),
            "grader_score": round(score, 6),
            "paper_score": round(score, 6),
            "exec_status": str(metrics.get("exec_status") or "unknown"),
            "note": f"status={metrics.get('exec_status')} clashes={metrics.get('clash_count', '-')} reason={str(metrics.get('reason') or '')[:80]}",
            "metrics": metrics,
        }

    # 3. Electrical checks-judge evaluator (`lv-cable-sizing`)
    lv_eval = tests_dir / "grading" / "verification" / "run_grade.py"
    if lv_eval.is_file():
        m_out = grade_out_dir / "grader_metrics.json"
        a_out = grade_out_dir / "grader_artifacts.json"
        proc = subprocess.run(
            [
                sys.executable,
                str(lv_eval),
                str(candidate_path),
                "--metrics-out",
                str(m_out),
                "--artifacts-out",
                str(a_out),
                "--no-judge",
            ],
            cwd=str(grade_out_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        metrics = (
            json.loads(m_out.read_text(encoding="utf-8"))
            if m_out.is_file()
            else {"combined_score": 0.0, "valid": 0.0, "exec_status": "ERR_GRADE", "stderr": proc.stderr[-500:]}
        )
        art = json.loads(a_out.read_text(encoding="utf-8")) if a_out.is_file() else {}
        grader_score = min(max(float(metrics.get("combined_score") or 0.0), 0.0), 1.0)
        paper_val = grader_score
        paper_note = "no-judge raw score"
        ps_file = tests_dir / "paper_score.py"
        if ps_file.is_file():
            try:
                ps_mod = _load_module_from_path(f"paper_score_{task_id.replace('-', '_')}", ps_file)
                bundle = {
                    "grade": {
                        "exec_status": metrics.get("exec_status"),
                        "valid": metrics.get("valid"),
                        "metrics": metrics,
                        "artifacts": art,
                        "reward": grader_score,
                    },
                    "reward": grader_score,
                }
                rs = ps_mod.rescore(bundle)
                paper_val = min(max(float(rs.get("eq1", grader_score)), 0.0), 1.0)
                paper_note = str(rs.get("note") or "")
            except Exception as exc:
                paper_note = f"paper_score fallback ({type(exc).__name__}: {exc})"
        return {
            "graded": True,
            "grader_kind": "grading/verification/run_grade.py --no-judge + paper_score",
            "reward": round(paper_val, 6),
            "grader_score": round(grader_score, 6),
            "paper_score": round(paper_val, 6),
            "exec_status": str(metrics.get("exec_status") or f"rc={proc.returncode}"),
            "note": f"no-judge; {paper_note}",
            "metrics": metrics,
        }

    # 4. Corrino structural evaluator (`wind-diaphragm-shear`, etc.) — invokes `grading.grade.grade` directly for Windows compatibility
    corrino_dir = tests_dir / "corrino"
    if corrino_dir.is_dir():
        pkg_roots = [
            p.parent
            for p in corrino_dir.rglob("grade.py")
            if p.parent.name == "grading"
        ]
        if pkg_roots:
            gpkg_parent = pkg_roots[0].parent
            m_out = grade_out_dir / "grader_metrics.json"
            driver = (
                "import json, pathlib, sys; "
                f"sys.path.insert(0, {str(gpkg_parent)!r}); "
                "from grading.grade import grade; "
                f"m = grade({str(candidate_path)!r}, 'heldout'); "
                "m.pop('_detail', None); "
                f"pathlib.Path({str(m_out)!r}).write_text(json.dumps(m, indent=2, default=str), encoding='utf-8'); "
                "print(json.dumps({'status': m.get('status'), 'parse_ok': m.get('parse_ok'), 'combined_score': m.get('combined_score')}))"
            )
            proc = subprocess.run(
                [sys.executable, "-c", driver],
                cwd=str(grade_out_dir),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
            metrics = (
                json.loads(m_out.read_text(encoding="utf-8"))
                if m_out.is_file()
                else {"combined_score": 0.0, "status": "ERR_GRADE", "parse_ok": False, "stderr": proc.stderr[-500:]}
            )
            status = str(metrics.get("status") or "ERR_GRADE")
            parse_ok = bool(metrics.get("parse_ok"))
            valid = 1.0 if status.lower() == "ok" and parse_ok else 0.0
            grader_score = min(max(float(metrics.get("combined_score") or 0.0), 0.0), 1.0) if valid > 0 else 0.0
            paper_val = grader_score
            paper_note = f"parse_ok={parse_ok}"
            ps_file = tests_dir / "paper_score.py"
            if ps_file.is_file():
                try:
                    ps_mod = _load_module_from_path(f"paper_score_{task_id.replace('-', '_')}", ps_file)
                    norm_m = {**metrics, "exec_status": status, "valid": valid}
                    rs = ps_mod.rescore({"metrics": norm_m, "reward": grader_score})
                    paper_val = min(max(float(rs.get("eq1", grader_score)), 0.0), 1.0)
                    paper_note = str(rs.get("note") or paper_note)
                except Exception as exc:
                    paper_note = f"paper_score fallback ({type(exc).__name__}: {exc})"
            return {
                "graded": True,
                "grader_kind": "corrino grading.grade + paper_score",
                "reward": round(paper_val, 6),
                "grader_score": round(grader_score, 6),
                "paper_score": round(paper_val, 6),
                "exec_status": status,
                "note": paper_note,
                "metrics": metrics,
            }

    return {
        "graded": False,
        "grader_kind": "unsupported",
        "reward": 0.0,
        "grader_score": 0.0,
        "paper_score": 0.0,
        "exec_status": "UNSUPPORTED_GRADER",
        "note": f"No native grader adapter matched under {tests_dir}",
        "metrics": {},
    }


# ---------------------------------------------------------------------------
# Official `kit.artifacts` bundle exporter & programmatic validator
# ---------------------------------------------------------------------------


def compute_repo_harness_provenance(
    repo_root: pathlib.Path,
) -> tuple[dict[str, Any], list[ple_artifacts.Entry] | None]:
    """Computes official `manifest.json` `harness` metadata from `repo_root`."""
    sub = ple_spec.load(repo_root)
    entries = ple_artifacts.worktree_entries(repo_root)
    if entries is None:
        return (
            {
                "name": sub.name,
                "model_api": sub.model.api,
                "tree": None,
                "files": None,
                "commit": None,
                "dirty": False,
            },
            None,
        )
    commit_raw = ple_artifacts.git_output(repo_root, "rev-parse", "HEAD") or b""
    commit = os.fsdecode(commit_raw).strip() or None
    porcelain = ple_artifacts.git_output(
        repo_root, "status", "--porcelain", "-z", "--untracked-files=all"
    ) or b""
    dirty = False
    for rec in os.fsdecode(porcelain).split("\0"):
        if len(rec) < 4:
            continue
        p = rec[3:]
        if p != ple_artifacts.ENV_FILE and not ple_artifacts.bundle_excluded(p):
            dirty = True
            break
    prov = {
        "name": sub.name,
        "model_api": sub.model.api,
        "tree": ple_artifacts.harness_tree(entries),
        "files": ple_artifacts.harness_files(entries),
        "commit": commit,
        "dirty": bool(commit) and dirty,
    }
    return prov, entries


def export_task_artifact_folder(
    *,
    task_id: str,
    dev_task: ple_artifacts.DevTask,
    artifacts_root: pathlib.Path,
    sandbox_root: pathlib.Path,
    session_workdir: str,
    initial_hashes: dict[str, str],
    final_message: str,
    trajectory: dict[str, Any],
    run_name: str,
    ended: str,
    reward: float,
    harness_tree_digest: str | None,
    dev_digest: str,
) -> dict[str, Any]:
    """Writes one `<artifacts_root>/<task_id>/` folder in exact `kit.artifacts` layout."""
    task_out = artifacts_root / task_id
    if task_out.exists():
        shutil.rmtree(task_out)
    task_out.mkdir(parents=True, exist_ok=True)

    exported_files: dict[str, str] = {}
    skipped: list[dict[str, str]] = []
    deleted: list[str] = []
    total_bytes = 0

    # 1. Export created or modified files covered by `dev_task.deliverables`
    current_rels: set[str] = set()
    for p in sorted(sandbox_root.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        rel_sb = p.relative_to(sandbox_root).as_posix()
        current_rels.add(rel_sb)
        container_path = _sandbox_rel_to_container_path(rel_sb, session_workdir)
        if not dev_task.covers(container_path):
            continue
        if ple_artifacts.git_own(rel_sb) or ple_artifacts.junk(rel_sb):
            continue
        # Export only created or modified files (grading starts from a clean container)
        cur_hash = _sha256_file(p)
        if initial_hashes.get(rel_sb) == cur_hash:
            continue
        rel_no_slash = container_path.lstrip("/")
        if ple_artifacts.path_problem(f"{ple_artifacts.FILES}/{rel_no_slash}"):
            skipped.append({"path": rel_no_slash, "reason": "invalid artifact path"})
            continue
        fsize = p.stat().st_size
        if fsize > ple_artifacts.MAX_FILE_BYTES:
            skipped.append({"path": rel_no_slash, "reason": "over 95 MiB"})
            continue
        if total_bytes + fsize > ple_artifacts.MAX_TASK_BYTES:
            skipped.append({"path": rel_no_slash, "reason": "task folder over 256 MiB"})
            continue
        target = task_out / ple_artifacts.FILES / rel_no_slash
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, target)
        exported_files[rel_no_slash] = ple_artifacts.file_blob_id(target)
        total_bytes += fsize

    # 2. Record any deliverable files that existed initially and were deleted
    for rel_sb in sorted(set(initial_hashes) - current_rels):
        container_path = _sandbox_rel_to_container_path(rel_sb, session_workdir)
        if dev_task.covers(container_path):
            deleted.append(container_path)
    if deleted:
        del_bytes = "".join(f"{d}\n" for d in deleted).encode("utf-8")
        (task_out / ple_artifacts.DELETED).write_bytes(del_bytes)
        total_bytes += len(del_bytes)

    # 3. Write `final_message.md` (truncated cleanly on UTF-8 boundary to MAX_MESSAGE_BYTES)
    raw_msg = (final_message or "").encode("utf-8")
    cut_msg = _cut_utf8(raw_msg, ple_artifacts.MAX_MESSAGE_BYTES)
    if len(cut_msg) < len(raw_msg):
        skipped.append(
            {
                "path": ple_artifacts.FINAL_MESSAGE,
                "reason": f"cut at {ple_artifacts.MAX_MESSAGE_BYTES >> 20} MiB",
            }
        )
    (task_out / ple_artifacts.FINAL_MESSAGE).write_bytes(cut_msg)
    total_bytes += len(cut_msg)

    # 4. Write `trajectory.json` (evidence only, omitted if over size caps)
    traj_bytes = (json.dumps(trajectory, indent=2, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    if len(traj_bytes) <= ple_artifacts.MAX_TRAJECTORY_BYTES and (
        total_bytes + len(traj_bytes) <= ple_artifacts.MAX_TASK_BYTES
    ):
        (task_out / ple_artifacts.TRAJECTORY).write_bytes(traj_bytes)
    else:
        skipped.append({"path": ple_artifacts.TRAJECTORY, "reason": "omitted due to size cap"})

    return {
        "run": run_name,
        "trial": f"{task_id}__{uuid.uuid4().hex[:8]}",
        "ended": ended,
        "reward": round(float(reward), 6),
        "tree": harness_tree_digest,
        "dev_set": dev_digest,
        "files": exported_files,
        "final_message": ple_artifacts.blob_id(cut_msg),
        "deleted": deleted,
        "skipped": skipped,
    }


def write_kit_artifacts_manifest(
    *,
    artifacts_root: pathlib.Path,
    dev_digest: str,
    harness_prov: dict[str, Any],
    task_entries: dict[str, dict[str, Any]],
) -> pathlib.Path:
    """Writes `.gitattributes`, `.gitignore`, and `manifest.json` in exact `kit.artifacts` format."""
    artifacts_root.mkdir(parents=True, exist_ok=True)
    (artifacts_root / ple_artifacts.ATTRIBUTES).write_text(
        ple_artifacts.ATTRIBUTES_TEXT, encoding="utf-8", newline="\n"
    )
    (artifacts_root / ple_artifacts.IGNORE).write_text(
        ple_artifacts.IGNORE_TEXT, encoding="utf-8", newline="\n"
    )
    manifest = {
        "format": ple_artifacts.FORMAT,
        "dev_set": dev_digest,
        "created": _utc_now_iso(),
        "harness": harness_prov,
        "tasks": task_entries,
    }
    manifest_path = artifacts_root / ple_artifacts.MANIFEST
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest_path


def validate_exported_artifacts(
    *,
    bundle_parent_dir: pathlib.Path,
    dev_set: dict[str, ple_artifacts.DevTask],
    dev_digest: str,
    harness_entries: list[ple_artifacts.Entry] | None,
    expected_tasks: list[str],
) -> dict[str, Any]:
    """Validates `<bundle_parent_dir>/artifacts/` programmatically using official `kit.artifacts`.

    Verifies:
    1. `artifacts.review()` accepts the bundle with 0 root problems, valid manifest,
       matching `dev_set` digest, matching `harness` tree digest, and 0 post-export edits.
    2. Every task in `expected_tasks` has `status == "ok"`, 0 problems, 0 warnings, and `edited == False`.
    3. `artifacts.materialize()` + `artifacts.read_replay()` succeed for every expected task.
    """
    # Use `git=None` so a bundle staged inside gitignored `data/hf_meta/eval_runs/` is
    # inspected byte-for-byte with SHA-1 blob IDs without parent `.gitignore` hiding it.
    entries = ple_artifacts.from_directory(bundle_parent_dir, hashes=True, git=None)
    root_resolved = bundle_parent_dir.resolve()

    def _read_local_cross_platform(rel: str) -> bytes | None:
        """Cross-platform replacement for `kit.artifacts.read_local` (avoids Unix-only os.O_NOFOLLOW on Windows)."""
        if os.name != "nt":
            return ple_artifacts.read_local(bundle_parent_dir)(rel)
        p = bundle_parent_dir / rel
        try:
            st = os.lstat(p)
            import stat as _stat
            if not _stat.S_ISREG(st.st_mode):
                return None
            if root_resolved not in p.resolve().parents and p.resolve() != root_resolved:
                return None
            with open(p, "rb") as fh:
                return fh.read(ple_artifacts.MAX_MANIFEST_BYTES + 1)
        except OSError:
            return None

    rv = ple_artifacts.review(
        entries,
        dev_set,
        read=_read_local_cross_platform,
        dev_digest=dev_digest,
        harness_entries=harness_entries,
    )

    errors: list[str] = []
    if rv.unreadable:
        errors.append("Review marked bundle unreadable")
    if not rv.accepted:
        errors.extend(f"root problem: {p}" for p in rv.problems)
    prov = rv.provenance or {}
    if prov.get("manifest") != "ok":
        errors.append(f"manifest status is {prov.get('manifest')!r}, expected 'ok'")
    if prov.get("dev_set") != "same":
        errors.append(f"dev_set provenance is {prov.get('dev_set')!r}, expected 'same'")
    if harness_entries is not None and prov.get("harness") not in ("same", "docs-only"):
        errors.append(f"harness provenance is {prov.get('harness')!r}, expected 'same'")
    if prov.get("edited"):
        errors.append(f"post-export edited tasks: {prov.get('edited')}")

    for tid in expected_tasks:
        tr = rv.tasks.get(tid)
        if tr is None:
            errors.append(f"task {tid}: missing from review")
            continue
        if tr.status != ple_artifacts.OK:
            errors.append(f"task {tid}: status={tr.status!r} problems={tr.problems}")
        if tr.problems:
            errors.extend(f"task {tid} problem: {p}" for p in tr.problems)
        if tr.warnings:
            errors.extend(f"task {tid} warning: {w}" for w in tr.warnings)
        if tr.edited:
            errors.append(f"task {tid}: marked edited against manifest")

    # Materialize + replay check (identical to official replay server)
    replayed_tasks: list[str] = []
    if not errors:
        with tempfile.TemporaryDirectory(prefix="ple_mat_verify_") as mat_td:
            mat_root = pathlib.Path(mat_td)

            def _open_rel(rel_path: str):
                return open(bundle_parent_dir / rel_path, "rb")

            rv_mat = ple_artifacts.materialize(
                rv, dev_set, _open_rel, mat_root, only=expected_tasks
            )
            for tid in expected_tasks:
                tr_m = rv_mat.tasks[tid]
                if tr_m.status != ple_artifacts.OK:
                    errors.append(f"materialize {tid}: status={tr_m.status} problems={tr_m.problems}")
                    continue
                try:
                    replay_data = ple_artifacts.read_replay(mat_root / tid)
                    if replay_data.get("task") != tid:
                        errors.append(f"replay.json task mismatch for {tid}")
                    else:
                        replayed_tasks.append(tid)
                except Exception as exc:
                    errors.append(f"read_replay {tid} failed: {exc}")

    return {
        "valid": len(errors) == 0,
        "error_count": len(errors),
        "errors": errors,
        "accepted": rv.accepted,
        "provenance": rv.provenance,
        "counts": rv.counts(),
        "replayed_tasks": replayed_tasks,
        "review_lines": [ln for ln in rv.lines() if not ln.strip().startswith("missing ")],
    }


# ---------------------------------------------------------------------------
# Summary Markdown generator (drop-in ready for writeup/WRITEUP_DRAFT.md)
# ---------------------------------------------------------------------------


def build_summary_markdown(summary: dict[str, Any]) -> str:
    mode = "DRY-RUN (Synthetic Stub via real `serve.py` + real native graders)" if summary["dry_run"] else "LIVE"
    lines = [
        f"# PLE-Forge Multi-Discipline Benchmark Summary ({mode})",
        "",
        f"- **Run ID:** `{summary['run_id']}` · **Timestamp (UTC):** `{summary['created_utc']}`",
        f"- **Primary Model:** `{summary['model']}` · **Fallback Chain:** `{', '.join(summary['fallback_models']) or 'none'}`",
        f"- **Harness Commit:** `{summary['harness_commit'] or 'unknown'}` (`tree={str(summary['harness_tree'] or '')[:16]}`)",
        f"- **`kit.artifacts` Validation:** `{'PASS (0 errors)' if summary['artifacts_validation']['valid'] else 'FAIL'}` "
        f"(manifest=`{summary['artifacts_validation']['provenance'].get('manifest')}`, "
        f"dev_set=`{summary['artifacts_validation']['provenance'].get('dev_set')}`, "
        f"harness=`{summary['artifacts_validation']['provenance'].get('harness')}`, "
        f"replayed=`{len(summary['artifacts_validation']['replayed_tasks'])}/{len(summary['tasks'])}`)",
        "",
        "| Task | Domain | Model(s) Used | Calls | Tool Reqs | Input Tok | Cache Hit | Output Tok | Wall (s) | Proj. Neon USD | Grader Score | Official Score | Artifact |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for t in summary["tasks"]:
        toks = t["tokens"]
        models_s = "->".join(t["models_used"]) or summary["model"]
        art_stat = t["artifact_status"]
        lines.append(
            f"| `{t['task_id']}` | {t['domain']} | `{models_s}` | {t['llm_calls']} | {t['tool_requests']} | "
            f"{toks['input']:,} | {toks['cache_hit_pct']:.1f}% | {toks['output']:,} | "
            f"{t['elapsed_sec']:.1f} | \\${t['projected_neon_usd']:.4f} | "
            f"{t['grader']['grader_score']:.4f} | **{t['grader']['reward']:.4f}** | `{art_stat}` |"
        )
    agg = summary["aggregate"]
    lines.append(
        f"| **Aggregate ({agg['task_count']} tasks)** | All | — | {agg['total_llm_calls']} | {agg['total_tool_requests']} | "
        f"{agg['total_input_tokens']:,} | {agg['overall_cache_hit_pct']:.1f}% | {agg['total_output_tokens']:,} | "
        f"{agg['total_elapsed_sec']:.1f} | **\\${agg['total_projected_neon_usd']:.4f}** | "
        f"{agg['mean_grader_score']:.4f} | **{agg['mean_reward']:.4f}** | "
        f"`{'PASS' if summary['artifacts_validation']['valid'] else 'FAIL'}` |"
    )
    lines.append("")
    lines.append("## Per-Task Grader Diagnostics")
    lines.append("")
    for t in summary["tasks"]:
        g = t["grader"]
        lines.append(
            f"- **`{t['task_id']}`** (`{g['grader_kind']}`): `reward={g['reward']:.4f}`, "
            f"`status={g['exec_status']}`, `deliverable={t['exported_files'] or 'none'}`, {g['note']}"
        )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main batch orchestrator
# ---------------------------------------------------------------------------


async def _wait_for_port(port: int, proc: subprocess.Popen[str], timeout_sec: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"serve.py exited early (rc={proc.returncode}): {stderr[-800:]}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            await asyncio.sleep(0.1)
    raise TimeoutError(f"serve.py did not listen on 127.0.0.1:{port} within {timeout_sec}s")


async def run_batch(args: argparse.Namespace) -> dict[str, Any]:
    task_ids = [t.strip() for t in str(args.tasks).split(",") if t.strip()]
    if not task_ids:
        raise ValueError("--tasks must specify at least one task ID")

    dev_set = ple_artifacts.load_dev_set(args.dev_set)
    dev_digest = ple_artifacts.dev_set_digest(args.dev_set)
    dev_domains = _load_dev_domains(args.dev_set)

    for tid in task_ids:
        if tid not in dev_set:
            raise ValueError(f"Unknown dev task ID {tid!r} (not in {args.dev_set})")
        tdir = args.tasks_root / tid
        if not (tdir / "instruction.md").is_file():
            raise FileNotFoundError(f"Task directory missing instruction.md: {tdir}")

    fallback_models = [
        m.strip()
        for m in str(args.fallback_models or "").split(",")
        if m.strip() and m.strip() != args.model
    ]

    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_id = f"{'dryrun' if args.dry_run else 'live'}-{ts}"
    out_dir: pathlib.Path = (
        args.output_dir
        if args.output_dir is not None
        else REPO_ROOT / "data" / "hf_meta" / "eval_runs" / run_id
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts_root = out_dir / ple_artifacts.ROOT

    harness_prov, repo_harness_entries = compute_repo_harness_provenance(REPO_ROOT)

    max_verify_rounds = (
        args.max_verify_rounds
        if args.max_verify_rounds is not None
        else (0 if args.dry_run else 1)
    )
    reasoning_effort = (
        args.reasoning_effort
        if args.reasoning_effort is not None
        else ("" if args.dry_run else "high")
    )

    ws_port = _free_port()
    ws_url = f"ws://127.0.0.1:{ws_port}"

    stub_ctx: Any = _DryRunOpenAIServer() if args.dry_run else None
    if stub_ctx is not None:
        stub_ctx.__enter__()
        base_url, api_key = stub_ctx.url, "dry-run-stub-key"
    else:
        base_url, api_key = _load_gemini_creds()

    serve_env = _clean_py_env()
    if args.dry_run:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            serve_env.pop(k, None)
        serve_env["NO_PROXY"] = serve_env["no_proxy"] = "127.0.0.1,localhost"
    else:
        existing_no = serve_env.get("NO_PROXY") or serve_env.get("no_proxy") or ""
        local_no = "127.0.0.1,localhost"
        serve_env["NO_PROXY"] = serve_env["no_proxy"] = (
            f"{local_no},{existing_no}" if existing_no else local_no
        )

    serve_env.update(
        PORT=str(ws_port),
        MODEL_NAME=args.model,
        MODEL_BASE_URL=base_url,
        MODEL_API_KEY=api_key,
        FALLBACK_MODELS=",".join(fallback_models),
        REASONING_EFFORT=reasoning_effort,
        MAX_OUTPUT_TOKENS=str(args.max_output_tokens),
        COMPACT_AT_TOKENS=str(args.compact_at_tokens),
        MAX_VERIFY_ROUNDS=str(max_verify_rounds),
        ENABLE_WORKSPACE_PROBE="1",
        ENABLE_PREFINISH_GATE="1",
        PLE_STREAM="0" if args.no_stream else "1",
        STREAM_READ_TIMEOUT_SEC=str(args.stream_read_timeout),
    )

    serve_proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "serve.py")],
        cwd=str(REPO_ROOT),
        env=serve_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    task_reports: list[dict[str, Any]] = []
    manifest_tasks: dict[str, dict[str, Any]] = {}

    try:
        await _wait_for_port(ws_port, serve_proc, timeout_sec=30.0)
        print(
            f"[batch_dev_eval] serve.py listening on {ws_url} | mode={'DRY-RUN' if args.dry_run else 'LIVE'} | "
            f"model={args.model} | fallbacks={fallback_models or ['none']} | tasks={task_ids}",
            flush=True,
        )

        for tid in task_ids:
            tdir = args.tasks_root / tid
            dev_task = dev_set[tid]
            instruction = (tdir / "instruction.md").read_text(encoding="utf-8", errors="replace")
            task_out_dir = out_dir / "tasks" / tid
            task_out_dir.mkdir(parents=True, exist_ok=True)

            print(f"[batch_dev_eval] >>> Starting task `{tid}` ({dev_domains.get(tid, '')}) ...", flush=True)
            with tempfile.TemporaryDirectory(prefix=f"ple_eval_{tid}_") as sb_td:
                sandbox_root = pathlib.Path(sb_td)
                staged = stage_task_workspace(tdir, sandbox_root)

                sim = await run_task_over_serve_ws(
                    ws_url=ws_url,
                    task_id=tid,
                    run_id=run_id,
                    instruction=instruction,
                    sandbox_root=sandbox_root,
                    session_workdir=staged["session_workdir"],
                    path_aliases=staged["path_aliases"],
                    timeout_sec=args.timeout_sec,
                )

                # Token & cost accounting
                usage_events = sim["usage_events"]
                tot_in = sum(int(u.get("input_tokens") or 0) for u in usage_events)
                tot_out = sum(int(u.get("output_tokens") or 0) for u in usage_events)
                tot_cache = sum(int(u.get("cache_read_tokens") or 0) for u in usage_events)
                cache_pct = round(100.0 * tot_cache / max(1, tot_in), 2)
                models_used: list[str] = []
                for u in usage_events:
                    m = str(u.get("model") or args.model)
                    if not models_used or models_used[-1] != m:
                        models_used.append(m)
                proj_neon = round(
                    sum(
                        verifier.estimate_cost_usd(
                            "gemini-4-neon",
                            int(u.get("input_tokens") or 0),
                            int(u.get("output_tokens") or 0),
                            int(u.get("cache_read_tokens") or 0),
                        )
                        for u in usage_events
                    ),
                    5,
                )
                actual_model_usd = round(
                    sum(
                        verifier.estimate_cost_usd(
                            str(u.get("model") or args.model),
                            int(u.get("input_tokens") or 0),
                            int(u.get("output_tokens") or 0),
                            int(u.get("cache_read_tokens") or 0),
                        )
                        for u in usage_events
                    ),
                    5,
                )

                # Run native official grader
                cand_path, cand_container = _locate_candidate_deliverable(
                    dev_task, sandbox_root, staged["session_workdir"], staged["path_aliases"]
                )
                if args.no_grade:
                    grade_res = {
                        "graded": False,
                        "grader_kind": "skipped",
                        "reward": 0.0,
                        "grader_score": 0.0,
                        "paper_score": 0.0,
                        "exec_status": "SKIPPED",
                        "note": "--no-grade",
                        "metrics": {},
                    }
                else:
                    grade_res = grade_task_native(
                        task_id=tid,
                        task_dir=tdir,
                        candidate_path=cand_path,
                        grade_out_dir=task_out_dir,
                    )

                ended_status = (
                    "error"
                    if sim["error_message"]
                    else ("cancelled" if sim["cancel_sent"] else "ok")
                )

                trajectory_doc = {
                    "format": "ple-forge-trajectory-v1",
                    "run_id": run_id,
                    "task_id": tid,
                    "dry_run": bool(args.dry_run),
                    "primary_model": args.model,
                    "models_used": models_used,
                    "ended": ended_status,
                    "elapsed_sec": sim["elapsed_sec"],
                    "protocol_frames_validated": sim["protocol_frames_validated"],
                    "protocol_errors": sim["protocol_errors"],
                    "tokens": {
                        "input": tot_in,
                        "cached": tot_cache,
                        "output": tot_out,
                        "cache_hit_pct": cache_pct,
                    },
                    "usage_events": usage_events,
                    "requests": sim["requests_trace"],
                    "logs": sim["logs"],
                    "grader": {k: v for k, v in grade_res.items() if k != "metrics"},
                }

                # Export into `kit.artifacts` directory layout
                manifest_entry = export_task_artifact_folder(
                    task_id=tid,
                    dev_task=dev_task,
                    artifacts_root=artifacts_root,
                    sandbox_root=sandbox_root,
                    session_workdir=staged["session_workdir"],
                    initial_hashes=staged["initial_hashes"],
                    final_message=sim["done_message"] or "",
                    trajectory=trajectory_doc,
                    run_name=run_id,
                    ended=ended_status,
                    reward=grade_res["reward"],
                    harness_tree_digest=harness_prov.get("tree"),
                    dev_digest=dev_digest,
                )
                manifest_tasks[tid] = manifest_entry

                # Persist per-task diagnostics outside artifacts/
                (task_out_dir / "full_logs.txt").write_text("\n".join(sim["logs"]), encoding="utf-8")
                (task_out_dir / "requests_trace.json").write_text(
                    json.dumps(sim["requests_trace"], indent=2, ensure_ascii=False), encoding="utf-8"
                )
                task_report = {
                    "task_id": tid,
                    "domain": dev_domains.get(tid, ""),
                    "grading": dev_task.grading,
                    "ended": ended_status,
                    "elapsed_sec": sim["elapsed_sec"],
                    "error_message": sim["error_message"],
                    "models_used": models_used,
                    "llm_calls": len(usage_events),
                    "tool_requests": len(sim["requests_trace"]),
                    "protocol_frames_validated": sim["protocol_frames_validated"],
                    "protocol_errors": sim["protocol_errors"],
                    "tokens": {
                        "input": tot_in,
                        "cached": tot_cache,
                        "output": tot_out,
                        "cache_hit_pct": cache_pct,
                    },
                    "projected_neon_usd": proj_neon,
                    "actual_model_usd": actual_model_usd,
                    "candidate_deliverable": cand_container,
                    "exported_files": sorted(manifest_entry["files"].keys()),
                    "grader": {k: v for k, v in grade_res.items() if k != "metrics"},
                    "artifact_status": "pending",
                }
                (task_out_dir / "telemetry.json").write_text(
                    json.dumps(task_report, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                task_reports.append(task_report)

                print(
                    f"[batch_dev_eval] <<< Finished `{tid}`: reward={grade_res['reward']:.4f} "
                    f"({grade_res['exec_status']}) | calls={len(usage_events)} | reqs={len(sim['requests_trace'])} | "
                    f"cache={cache_pct:.1f}% | wall={sim['elapsed_sec']:.1f}s | exported={len(manifest_entry['files'])} file(s)",
                    flush=True,
                )
    finally:
        serve_proc.terminate()
        try:
            serve_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            serve_proc.kill()
        if stub_ctx is not None:
            stub_ctx.__exit__(None, None, None)

    # Write manifest.json + .gitattributes + .gitignore and run official kit.artifacts validation!
    write_kit_artifacts_manifest(
        artifacts_root=artifacts_root,
        dev_digest=dev_digest,
        harness_prov=harness_prov,
        task_entries=manifest_tasks,
    )
    validation = validate_exported_artifacts(
        bundle_parent_dir=out_dir,
        dev_set=dev_set,
        dev_digest=dev_digest,
        harness_entries=repo_harness_entries,
        expected_tasks=task_ids,
    )
    (out_dir / "kit_artifacts_validation.json").write_text(
        json.dumps(validation, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    # Backfill per-task artifact status from validation review
    replayed_set = set(validation["replayed_tasks"])
    for rep in task_reports:
        tid = rep["task_id"]
        if validation["valid"] and tid in replayed_set:
            rep["artifact_status"] = "ok"
        else:
            rep["artifact_status"] = "check_errors"

    tot_in_all = sum(t["tokens"]["input"] for t in task_reports)
    tot_cache_all = sum(t["tokens"]["cached"] for t in task_reports)
    tot_out_all = sum(t["tokens"]["output"] for t in task_reports)
    n_tasks = max(1, len(task_reports))
    summary = {
        "run_id": run_id,
        "created_utc": _utc_now_iso(),
        "dry_run": bool(args.dry_run),
        "model": args.model,
        "fallback_models": fallback_models,
        "output_dir": str(out_dir),
        "artifacts_dir": str(artifacts_root),
        "harness_commit": harness_prov.get("commit"),
        "harness_tree": harness_prov.get("tree"),
        "dev_set_digest": dev_digest,
        "tasks": task_reports,
        "aggregate": {
            "task_count": len(task_reports),
            "total_llm_calls": sum(t["llm_calls"] for t in task_reports),
            "total_tool_requests": sum(t["tool_requests"] for t in task_reports),
            "total_input_tokens": tot_in_all,
            "total_cached_tokens": tot_cache_all,
            "total_output_tokens": tot_out_all,
            "overall_cache_hit_pct": round(100.0 * tot_cache_all / max(1, tot_in_all), 2),
            "total_elapsed_sec": round(sum(t["elapsed_sec"] for t in task_reports), 2),
            "total_projected_neon_usd": round(sum(t["projected_neon_usd"] for t in task_reports), 5),
            "mean_grader_score": round(sum(t["grader"]["grader_score"] for t in task_reports) / n_tasks, 6),
            "mean_reward": round(sum(t["grader"]["reward"] for t in task_reports) / n_tasks, 6),
        },
        "artifacts_validation": validation,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    md = build_summary_markdown(summary)
    (out_dir / "summary.md").write_text(md, encoding="utf-8")

    print("\n" + md, flush=True)
    if not validation["valid"]:
        print(f"[batch_dev_eval] ERROR: kit.artifacts validation failed: {validation['errors']}", file=sys.stderr)
    else:
        print(
            f"[batch_dev_eval] SUCCESS: kit.artifacts validation passed with 0 errors "
            f"(replayed {len(validation['replayed_tasks'])}/{len(task_ids)} tasks) -> {out_dir}",
            flush=True,
        )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--tasks",
        default=",".join(DEFAULT_TASKS),
        help="Comma-separated dev task IDs (default: all 4 multi-discipline tasks).",
    )
    ap.add_argument(
        "--model",
        default="gemini-4-neon",
        help="Primary model ID passed to serve.py (default: gemini-4-neon).",
    )
    ap.add_argument(
        "--fallback-models",
        default="",
        help="Optional comma-separated fallback models on RPD/429/503 (e.g. gemini-4-neon,gemini-3.8-flash).",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Run real serve.py against an embedded local stub SSE server (0 remote LLM calls), still running real native graders & kit.artifacts validation.",
    )
    ap.add_argument("--timeout-sec", type=int, default=900, help="Per-task agent timeout in seconds.")
    ap.add_argument("--max-verify-rounds", type=int, default=None, help="Cold verifier rounds (default: 0 dry-run, 1 live).")
    ap.add_argument("--reasoning-effort", default=None, help="Reasoning effort (default: '' dry-run, 'high' live).")
    ap.add_argument("--compact-at-tokens", type=int, default=160_000)
    ap.add_argument("--max-output-tokens", type=int, default=32_000)
    ap.add_argument("--stream-read-timeout", type=float, default=240.0)
    ap.add_argument("--no-stream", action="store_true")
    ap.add_argument("--no-grade", action="store_true")
    ap.add_argument("--tasks-root", type=pathlib.Path, default=REPO_ROOT / "data" / "hf_meta" / "tasks")
    ap.add_argument("--dev-set", type=pathlib.Path, default=UPSTREAM_PLE / "eval" / "dev_set.yaml")
    ap.add_argument("--output-dir", type=pathlib.Path, default=None)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    summary = asyncio.run(run_batch(args))
    return 0 if summary["artifacts_validation"]["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
