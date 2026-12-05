# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Local Protocol v1 WebSocket simulator for testing `harness_v1.py` without Docker.

Implements the evaluator side of `docs/protocol.md` (sending `task`, handling
`exec`, `read_file`, `write_file`, `http` to a mock MCP handler, recording
`log`/`usage`/`done`/`error`, and optionally injecting a `cancel` frame).
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import os
import pathlib
import subprocess
import sys
from typing import Any, Callable

import websockets

import harness_v1
import taskbridge
import verifier


@dataclasses.dataclass
class SimulationResult:
    """Captured transcript and deliverables from one local Protocol v1 run."""

    done_message: str | None = None
    error_message: str | None = None
    logs: list[str] = dataclasses.field(default_factory=list)
    usage_events: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    requests: list[dict[str, Any]] = dataclasses.field(default_factory=list)


def _resolve_sandbox_path(raw: str, sandbox_root: pathlib.Path, workdir: str) -> pathlib.Path:
    """Maps a POSIX container path inside `workdir` into a local temp sandbox directory."""
    wd = (workdir or "/app").rstrip("/")
    if raw == wd:
        rel = ""
    elif raw.startswith(wd + "/"):
        rel = raw[len(wd) + 1 :]
    elif raw.startswith("/"):
        rel = raw.lstrip("/")
    else:
        rel = raw
    target = (sandbox_root / rel).resolve()
    root_resolved = sandbox_root.resolve()
    if root_resolved != target and root_resolved not in target.parents:
        raise ValueError(f"path escapes sandbox: {raw}")
    return target


async def run_local_protocol_session(
    *,
    instruction: str,
    sandbox_dir: pathlib.Path,
    workdir: str = "/app",
    llm_client: Any,
    config: harness_v1.HarnessConfig | None = None,
    mcp_servers: list[dict[str, Any]] | None = None,
    mcp_handler: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    agent_timeout_sec: int = 3600,
    cancel_after_sec: float | None = None,
) -> SimulationResult:
    """Spins up a real local WebSocket server for `harness_v1` and drives it as the evaluator."""
    cfg = config or harness_v1.HarnessConfig(
        model_name="gemini-4-neon",
        enable_workspace_probe=False,
        max_verify_rounds=0,
    )
    result = SimulationResult()

    async def _serve_one(ws: Any) -> None:
        raw = await ws.recv()
        task = json.loads(raw)
        session = taskbridge.Session(ws, task)
        reader = asyncio.create_task(session._read())
        h = harness_v1.PLEForgeHarness(cfg, llm_client=llm_client)
        try:
            final = await h.solve(session)
            await session.send({"type": "done", "final_message": final})
        except taskbridge.Cancelled:
            await session.send(
                {"type": "done", "final_message": session.final_message or "Cancelled cleanly."}
            )
        except Exception as exc:
            await session.send({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        finally:
            reader.cancel()
            await h.aclose()

    async with websockets.serve(
        _serve_one, "127.0.0.1", 0, max_size=taskbridge.MAX_FRAME, ping_interval=None
    ) as server:
        port = server.sockets[0].getsockname()[1]
        async with websockets.connect(
            f"ws://127.0.0.1:{port}",
            max_size=taskbridge.MAX_FRAME,
            ping_interval=None,
            proxy=None,
        ) as ws:
            await ws.send(
                json.dumps(
                    {
                        "type": "task",
                        "protocol": 1,
                        "session": "local-sim-001",
                        "instruction": instruction,
                        "workdir": workdir,
                        "limits": {
                            "agent_timeout_sec": agent_timeout_sec,
                            "exec_timeout_sec": 600,
                            "max_output_bytes": 100_000,
                            "max_write_bytes": 10_000_000,
                        },
                        "mcp_servers": mcp_servers or [],
                    }
                )
            )

            cancel_task: asyncio.Task[None] | None = None
            if cancel_after_sec is not None:
                async def _send_cancel() -> None:
                    await asyncio.sleep(cancel_after_sec)
                    await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))

                cancel_task = asyncio.create_task(_send_cancel())

            try:
                async for frame in ws:
                    msg = json.loads(frame)
                    kind = msg.get("type")
                    if kind == "log":
                        result.logs.append(str(msg.get("text") or ""))
                    elif kind == "usage":
                        result.usage_events.append(msg)
                    elif kind == "done":
                        result.done_message = str(msg.get("final_message") or "")
                        break
                    elif kind == "error":
                        result.error_message = str(msg.get("message") or "")
                        break
                    elif kind in ("exec", "read_file", "write_file", "http"):
                        result.requests.append(msg)
                        rid = msg["id"]
                        reply = _handle_request(
                            msg, sandbox_dir, workdir, mcp_handler
                        )
                        await ws.send(json.dumps({"type": "result", "id": rid, **reply}))
            finally:
                if cancel_task and not cancel_task.done():
                    cancel_task.cancel()

    return result


def _handle_request(
    msg: dict[str, Any],
    sandbox_dir: pathlib.Path,
    workdir: str,
    mcp_handler: Callable[[str, dict[str, Any]], dict[str, Any]] | None,
) -> dict[str, Any]:
    kind = msg["type"]
    try:
        if kind == "write_file":
            target = _resolve_sandbox_path(msg["path"], sandbox_dir, workdir)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(msg["content_b64"])
            mode = "ab" if msg.get("append") else "wb"
            with open(target, mode) as fh:
                fh.write(data)
            return {"ok": True, "size": len(data)}

        if kind == "read_file":
            target = _resolve_sandbox_path(msg["path"], sandbox_dir, workdir)
            if not target.is_file():
                return {"ok": False, "error": f"not found: {msg['path']}"}
            raw = target.read_bytes()
            return {
                "ok": True,
                "content_b64": base64.b64encode(raw).decode("ascii"),
                "size": len(raw),
                "truncated": False,
            }

        if kind == "exec":
            cmd = str(msg["command"])
            # Support `PLE_AUDIT_PATHS=... python3 -c ...` cross-platform on Windows too!
            if "PLE_AUDIT_PATHS=" in cmd and "python3 -c" in cmd:
                # Extract paths and run verifier.audit_local_deliverables mapped to sandbox
                m = cmd.split("PLE_AUDIT_PATHS=", 1)[1].split(" python3 -c", 1)[0]
                raw_paths = json.loads(json.loads(m))
                mapped = [
                    str(_resolve_sandbox_path(p, sandbox_dir, workdir))
                    for p in raw_paths
                ]
                rep = verifier.audit_local_deliverables(mapped)
                payload = {
                    "passed": rep.passed,
                    "findings": [
                        {
                            "path": orig,
                            "ok": f.ok,
                            "size": f.size,
                            "mtime": int(pathlib.Path(mp).stat().st_mtime) if pathlib.Path(mp).exists() else 0,
                            "errors": f.errors,
                            "warnings": f.warnings,
                            "details": f.details,
                        }
                        for orig, mp, f in zip(raw_paths, mapped, rep.findings)
                    ],
                }
                return {
                    "ok": True,
                    "exit_code": 0,
                    "output": json.dumps(payload),
                    "truncated": False,
                    "timed_out": False,
                }
            # Support PLE_WORKDIR / PLE_INIT_SNAP / PLE_IMG_PATH cross-platform on Windows too!
            if "PLE_INIT_SNAP=" in cmd and "python3 -c" in cmd:
                snap_raw = cmd.split("PLE_INIT_SNAP=", 1)[1].split(" python3 -c", 1)[0]
                init_snap = json.loads(json.loads(snap_raw))
                changed = []
                for p in sorted(sandbox_dir.rglob("*")):
                    if not p.is_file() or p.name.startswith("_ple_") or p.name.startswith("."):
                        continue
                    rel = p.relative_to(sandbox_dir).as_posix()
                    posix_p = f"{workdir.rstrip('/')}/{rel}"
                    st = p.stat()
                    prev = init_snap.get(posix_p)
                    if prev is None or prev[0] != st.st_size or prev[1] != int(st.st_mtime):
                        changed.append({"path": posix_p, "size": st.st_size, "is_new": prev is None})
                return {
                    "ok": True,
                    "exit_code": 0,
                    "output": json.dumps({"changed_count": len(changed), "changed": changed[:50]}),
                    "truncated": False,
                    "timed_out": False,
                }
            if "PLE_WORKDIR=" in cmd and "python3 -c" in cmd:
                files = []
                for p in sorted(sandbox_dir.rglob("*")):
                    if not p.is_file():
                        continue
                    rel = p.relative_to(sandbox_dir).as_posix()
                    st = p.stat()
                    files.append({"path": f"{workdir.rstrip('/')}/{rel}", "size": st.st_size, "mtime": int(st.st_mtime)})
                return {
                    "ok": True,
                    "exit_code": 0,
                    "output": json.dumps({"workdir": workdir, "file_count": len(files), "files": files, "python_packages": ["numpy", "PIL"]}),
                    "truncated": False,
                    "timed_out": False,
                }
            if "PLE_IMG_PATH=" in cmd and "python3 -c" in cmd:
                raw_img_p = json.loads(cmd.split("PLE_IMG_PATH=", 1)[1].split(" PLE_IMG_PAGE=", 1)[0])
                crop_s = json.loads(cmd.split("PLE_IMG_CROP=", 1)[1].split(" PLE_IMG_MAXDIM=", 1)[0])
                target = _resolve_sandbox_path(raw_img_p, sandbox_dir, workdir)
                if not target.is_file():
                    payload = {"ok": False, "error": f"not found: {raw_img_p}"}
                else:
                    import io
                    from PIL import Image
                    im = Image.open(target)
                    if crop_s:
                        box = json.loads(crop_s)
                        w0, h0 = im.size
                        im = im.crop((int(box[0] * w0), int(box[1] * h0), int(box[2] * w0), int(box[3] * h0)))
                    buf = io.BytesIO()
                    im.save(buf, format="PNG")
                    out_b = buf.getvalue()
                    payload = {
                        "ok": True,
                        "mime": "image/png",
                        "width": im.size[0],
                        "height": im.size[1],
                        "page": 1,
                        "total_pages": 1,
                        "bytes": len(out_b),
                        "b64": base64.b64encode(out_b).decode("ascii"),
                    }
                return {
                    "ok": True,
                    "exit_code": 0,
                    "output": json.dumps(payload),
                    "truncated": False,
                    "timed_out": False,
                }
            # Fallback simple Python / shell exec inside sandbox_dir (map POSIX workdir on Windows)
            exec_cmd = cmd
            if os.name == "nt":
                sb_posix = sandbox_dir.resolve().as_posix()
                wd_clean = (workdir or "").rstrip("/")
                if wd_clean and wd_clean != "/":
                    exec_cmd = exec_cmd.replace(wd_clean + "/", sb_posix + "/").replace(wd_clean, sb_posix)
                else:
                    for top in ("filesystem", "app", "workspace"):
                        if (sandbox_dir / top).exists():
                            exec_cmd = exec_cmd.replace(f"/{top}/", f"{sb_posix}/{top}/").replace(
                                f"'/{top}'", f"'{sb_posix}/{top}'"
                            ).replace(f'"/{top}"', f'"{sb_posix}/{top}"')
                exec_cmd = exec_cmd.replace("python3 ", f'"{sys.executable}" ')
            proc = subprocess.run(
                exec_cmd,
                shell=True,
                cwd=str(sandbox_dir),
                capture_output=True,
                text=True,
                timeout=min(int(msg.get("timeout_sec") or 30), 60),
            )
            return {
                "ok": True,
                "exit_code": proc.returncode,
                "output": (proc.stdout + proc.stderr)[:100_000],
                "truncated": False,
                "timed_out": False,
            }

        if kind == "http":
            if mcp_handler is None:
                return {"ok": False, "error": "no mock MCP handler configured"}
            body = base64.b64decode(msg.get("body_b64") or b"")
            req_json = json.loads(body.decode("utf-8")) if body else {}
            resp_json = mcp_handler(msg["url"], req_json)
            resp_bytes = json.dumps(resp_json).encode("utf-8")
            return {
                "ok": True,
                "status": 200,
                "headers": {
                    "content-type": "application/json",
                    "mcp-session-id": "sim-session-1",
                },
                "body_b64": base64.b64encode(resp_bytes).decode("ascii"),
                "truncated": False,
            }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": False, "error": f"unsupported request type: {kind}"}
