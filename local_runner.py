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
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from typing import Any, Callable

import websockets

import harness_v1
import taskbridge
import verifier

_PROBE_PKGS = (
    "numpy",
    "scipy",
    "sympy",
    "pandas",
    "openpyxl",
    "docx",
    "ifcopenshell",
    "ezdxf",
    "shapely",
    "trimesh",
    "fitz",
    "pdfplumber",
    "pypdf",
    "pulp",
    "ortools",
    "z3",
    "matplotlib",
    "reportlab",
)


def _find_windows_bash() -> str | None:
    if os.name != "nt":
        return None
    for cand in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
    ):
        if os.path.isfile(cand):
            return cand
    return None


@dataclasses.dataclass
class SimulationResult:
    """Captured transcript and deliverables from one local Protocol v1 run."""

    done_message: str | None = None
    error_message: str | None = None
    logs: list[str] = dataclasses.field(default_factory=list)
    usage_events: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    requests: list[dict[str, Any]] = dataclasses.field(default_factory=list)


def _apply_aliases(raw: str, path_aliases: dict[str, str] | None) -> str:
    if not path_aliases:
        return raw
    for alias, target in sorted(path_aliases.items(), key=lambda kv: -len(kv[0])):
        a = alias.rstrip("/")
        t = target.rstrip("/")
        if raw == a:
            return t or "/"
        if raw.startswith(a + "/"):
            return (t + raw[len(a) :]) if t else raw[len(a) :]
    return raw


def _resolve_sandbox_path(
    raw: str,
    sandbox_root: pathlib.Path,
    workdir: str,
    *,
    tmp_dir: pathlib.Path | None = None,
    path_aliases: dict[str, str] | None = None,
) -> pathlib.Path:
    """Maps a POSIX container path inside `workdir` (or `/tmp`) into a local sandbox directory."""
    raw = _apply_aliases(raw, path_aliases)
    if tmp_dir is not None and (raw == "/tmp" or raw.startswith("/tmp/")):
        sub = raw[5:] if raw.startswith("/tmp/") else ""
        target = (tmp_dir / sub).resolve()
        tmp_resolved = tmp_dir.resolve()
        if tmp_resolved != target and tmp_resolved not in target.parents:
            raise ValueError(f"path escapes /tmp sandbox: {raw}")
        return target
    wd = (workdir or "/app").rstrip("/")
    if raw == wd:
        rel = ""
    elif wd and raw.startswith(wd + "/"):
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
    path_aliases: dict[str, str] | None = None,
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

    with tempfile.TemporaryDirectory(prefix="ple_sim_tmp_") as tmp_td:
        tmp_dir = pathlib.Path(tmp_td)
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
                                msg,
                                sandbox_dir,
                                workdir,
                                mcp_handler,
                                tmp_dir=tmp_dir,
                                path_aliases=path_aliases,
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
    *,
    tmp_dir: pathlib.Path | None = None,
    path_aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    kind = msg["type"]
    try:
        if kind == "write_file":
            target = _resolve_sandbox_path(
                msg["path"], sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(msg["content_b64"])
            mode = "ab" if msg.get("append") else "wb"
            with open(target, mode) as fh:
                fh.write(data)
            return {"ok": True, "size": len(data)}

        if kind == "read_file":
            target = _resolve_sandbox_path(
                msg["path"], sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
            )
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
            # Support `PLE_SYNC_PATHS=... python3 -c ...` cross-platform on Windows too!
            if "PLE_SYNC_PATHS=" in cmd and "python3 -c" in cmd:
                import shutil

                m = cmd.split("PLE_SYNC_PATHS=", 1)[1].split(" python3 -c", 1)[0]
                raw_paths = json.loads(json.loads(m))
                synced = []
                for orig in raw_paths:
                    dst = _resolve_sandbox_path(
                        orig, sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
                    )
                    if dst.exists() and not dst.is_symlink() and dst.is_file() and dst.stat().st_size > 0:
                        continue
                    for cand in verifier.mirrored_double_prefix_candidates(orig):
                        try:
                            src = _resolve_sandbox_path(
                                cand, sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
                            )
                        except ValueError:
                            continue
                        if src.exists() and not src.is_symlink() and src.is_file() and src.stat().st_size > 0:
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src, dst)
                            synced.append({"src": cand, "dst": orig, "bytes": dst.stat().st_size})
                            break
                return {
                    "ok": True,
                    "exit_code": 0,
                    "output": json.dumps({"synced": synced}),
                    "truncated": False,
                    "timed_out": False,
                }
            # Support `PLE_AUDIT_PATHS=... python3 -c ...` cross-platform on Windows too!
            if "PLE_AUDIT_PATHS=" in cmd and "python3 -c" in cmd:
                def _extract_env_json(prefix: str) -> Any:
                    m_env = re.search(rf'(?:^|\s){re.escape(prefix)}=("(?:[^"\\]|\\.)*")', cmd)
                    if not m_env:
                        return None
                    return json.loads(json.loads(m_env.group(1)))

                mapped_tpls: list[dict[str, Any]] | None = None
                parsed_t = _extract_env_json("PLE_XLSX_TEMPLATES")
                if isinstance(parsed_t, list):
                    mapped_tpls = []
                    for item_t in parsed_t:
                        if not isinstance(item_t, dict) or not item_t.get("sheets"):
                            continue
                        tp = str(item_t.get("path") or "")
                        try:
                            mp_t = str(
                                _resolve_sandbox_path(
                                    tp, sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
                                )
                            )
                        except ValueError:
                            mp_t = tp
                        mapped_tpls.append({**item_t, "path": mp_t})
                raw_paths = _extract_env_json("PLE_AUDIT_PATHS") or []
                raw_dirs = _extract_env_json("PLE_AUDIT_DIRS") or []
                audit_init_snap = _extract_env_json("PLE_AUDIT_INIT_SNAP") or {}

                def _local_to_posix(lp: pathlib.Path) -> str:
                    try:
                        rel_p = lp.resolve().relative_to(sandbox_dir.resolve()).as_posix()
                        wd_c = (workdir or "/").rstrip("/")
                        return f"{wd_c}/{rel_p}" if wd_c else f"/{rel_p}"
                    except ValueError:
                        return str(lp)

                mapped = [
                    str(
                        _resolve_sandbox_path(
                            p, sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
                        )
                    )
                    for p in raw_paths
                ]
                rep = verifier.audit_local_deliverables(mapped, template_baselines=mapped_tpls)
                findings_out = []
                seen_real_sb = {os.path.realpath(mp) for mp in mapped}
                for orig, mp, f in zip(raw_paths, mapped, rep.findings):
                    errs = list(f.errors)
                    if not pathlib.Path(mp).exists():
                        bname = pathlib.Path(orig).name
                        alters: list[str] = []
                        if bname:
                            for cand in sorted(sandbox_dir.rglob(bname)):
                                if cand.is_file() and cand.stat().st_size > 0 and str(cand.resolve()) != str(pathlib.Path(mp).resolve()):
                                    alters.append(_local_to_posix(cand))
                            if tmp_dir is not None and tmp_dir.is_dir():
                                for cand in sorted(tmp_dir.rglob(bname)):
                                    if cand.is_file() and cand.stat().st_size > 0:
                                        rel_t = cand.relative_to(tmp_dir).as_posix()
                                        alters.append(f"/tmp/{rel_t}")
                        if alters:
                            errs = [
                                (
                                    f"missing (found same-name file at {', '.join(alters[:3])} — "
                                    "verify and move/copy to exact required path)"
                                )
                                if e == "file does not exist"
                                else e
                                for e in errs
                            ]
                    findings_out.append(
                        {
                            "path": orig,
                            "ok": f.ok,
                            "size": f.size,
                            "mtime": int(pathlib.Path(mp).stat().st_mtime) if pathlib.Path(mp).exists() else 0,
                            "errors": errs,
                            "warnings": f.warnings,
                            "details": f.details,
                        }
                    )
                for d_orig in raw_dirs:
                    dp = _resolve_sandbox_path(
                        d_orig, sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
                    )
                    if not dp.is_dir():
                        err_msg = "required deliverable directory does not exist"
                        if isinstance(audit_init_snap, dict) and audit_init_snap:
                            alts: list[str] = []
                            for cand in sorted(sandbox_dir.rglob("*")):
                                if (
                                    not cand.is_file()
                                    or cand.name.startswith(".")
                                    or cand.name.startswith("_ple_")
                                    or "__pycache__" in cand.parts
                                    or cand.suffix == ".pyc"
                                ):
                                    continue
                                cp = _local_to_posix(cand)
                                if cp not in audit_init_snap:
                                    alts.append(cp)
                                if len(alts) >= 3:
                                    break
                            if alts:
                                err_msg += (
                                    f" (found newly created file(s) outside required dir: {', '.join(alts[:3])} — "
                                    f"move/copy into {d_orig})"
                                )
                        findings_out.append(
                            {
                                "path": d_orig,
                                "ok": False,
                                "size": 0,
                                "mtime": 0,
                                "errors": [err_msg],
                                "warnings": [],
                                "details": {},
                            }
                        )
                        continue
                    found_cands: list[pathlib.Path] = []
                    for cand in sorted(dp.rglob("*")):
                        if (
                            not cand.is_file()
                            or cand.name.startswith(".")
                            or cand.name.startswith("_ple_")
                            or "__pycache__" in cand.parts
                            or cand.suffix == ".pyc"
                        ):
                            continue
                        rp_c = os.path.realpath(str(cand))
                        if rp_c in seen_real_sb:
                            continue
                        cp_c = _local_to_posix(cand)
                        st_c = cand.stat()
                        prev_c = audit_init_snap.get(cp_c) if isinstance(audit_init_snap, dict) else None
                        if prev_c is not None and prev_c[0] == st_c.st_size and prev_c[1] == int(st_c.st_mtime):
                            continue
                        seen_real_sb.add(rp_c)
                        found_cands.append(cand)
                    if not found_cands:
                        findings_out.append(
                            {
                                "path": d_orig,
                                "ok": False,
                                "size": 0,
                                "mtime": 0,
                                "errors": ["required deliverable directory contains 0 new/modified deliverable files"],
                                "warnings": [],
                                "details": {},
                            }
                        )
                        continue
                    for cand in found_cands[:20]:
                        cf = verifier.audit_local_file(cand, template_baselines=mapped_tpls)
                        findings_out.append(
                            {
                                "path": _local_to_posix(cand),
                                "ok": cf.ok,
                                "size": cf.size,
                                "mtime": int(cand.stat().st_mtime),
                                "errors": cf.errors,
                                "warnings": cf.warnings,
                                "details": cf.details,
                            }
                        )
                payload = {
                    "passed": all(x["ok"] for x in findings_out) if findings_out else True,
                    "findings": findings_out,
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
                    if (
                        not p.is_file()
                        or p.name.startswith("_ple_")
                        or p.name.startswith(".")
                        or "__pycache__" in p.parts
                        or p.suffix == ".pyc"
                    ):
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
                import email.parser
                import email.utils
                import xml.etree.ElementTree as ET
                import zipfile

                files = []
                eml_ledger = []
                xlsx_sheets = []
                dxf_index = []
                hp = email.parser.HeaderParser()
                fitz_mod = None
                pypdf_mod = None
                ezdxf_mod = None
                try:
                    import pymupdf as fitz_mod  # type: ignore
                except Exception:
                    try:
                        import fitz as fitz_mod  # type: ignore
                    except Exception:
                        try:
                            import pypdf as pypdf_mod  # type: ignore
                        except Exception:
                            pass
                try:
                    import ezdxf as ezdxf_mod  # type: ignore
                except Exception:
                    pass
                pdf_checked = 0
                for p in sorted(sandbox_dir.rglob("*")):
                    if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc":
                        continue
                    rel = p.relative_to(sandbox_dir).as_posix()
                    st = p.stat()
                    posix_p = f"{workdir.rstrip('/')}/{rel}"
                    entry: dict[str, Any] = {"path": posix_p, "size": st.st_size, "mtime": int(st.st_mtime)}
                    low_s = p.suffix.lower()
                    if low_s == ".pdf" and pdf_checked < 40 and 0 < st.st_size <= 80 * 1024 * 1024:
                        pdf_checked += 1
                        try:
                            if fitz_mod is not None:
                                doc = fitz_mod.open(str(p))
                                entry["pages"] = len(doc)
                                doc.close()
                            elif pypdf_mod is not None:
                                entry["pages"] = len(pypdf_mod.PdfReader(str(p)).pages)
                        except Exception:
                            pass
                    files.append(entry)
                    if low_s == ".eml" and len(eml_ledger) < 30 and st.st_size <= 10 * 1024 * 1024:
                        try:
                            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                                emsg = hp.parsestr(fh.read(8192), headersonly=True)
                            date_s = str(emsg.get("Date") or "").strip()[:60]
                            from_s = str(emsg.get("From") or "").strip()[:80]
                            subj_s = str(emsg.get("Subject") or "").strip()[:120]
                            ts = 0.0
                            try:
                                dt = email.utils.parsedate_to_datetime(date_s) if date_s else None
                                if dt is not None:
                                    ts = dt.timestamp()
                            except Exception:
                                ts = 0.0
                            eml_ledger.append({"path": posix_p, "date": date_s, "from": from_s, "subject": subj_s, "ts": ts})
                        except Exception:
                            pass
                    elif low_s == ".xlsx" and len(xlsx_sheets) < 25 and 0 < st.st_size <= 25 * 1024 * 1024:
                        try:
                            meta_x = verifier._read_xlsx_template_meta(p) if verifier._is_template_xlsx_path(posix_p) else None
                            if meta_x is not None:
                                entry_x = {"path": posix_p, "sheets": meta_x["sheets"][:25]}
                                if meta_x.get("headers"):
                                    entry_x["headers"] = meta_x["headers"]
                                xlsx_sheets.append(entry_x)
                            else:
                                with zipfile.ZipFile(p, "r") as zf:
                                    if "xl/workbook.xml" in zf.namelist():
                                        xroot = ET.fromstring(zf.read("xl/workbook.xml"))
                                        names = [
                                            el.attrib.get("name", "")
                                            for el in xroot.iter()
                                            if el.tag.endswith("}sheet") or el.tag == "sheet"
                                        ]
                                        names = [n for n in names if n]
                                        if names:
                                            xlsx_sheets.append({"path": posix_p, "sheets": names[:25]})
                        except Exception:
                            pass
                    elif low_s == ".dxf" and ezdxf_mod is not None and len(dxf_index) < 20 and 0 < st.st_size <= 15 * 1024 * 1024:
                        try:
                            ddoc = ezdxf_mod.readfile(str(p))
                            msp = ddoc.modelspace()
                            n_ent = len(msp)
                            n_txt = sum(1 for e in msp if e.dxftype() in ("TEXT", "MTEXT"))
                            layers = [l.dxf.name for l in ddoc.layers if l.dxf.name not in ("0", "Defpoints")][:12]
                            dxf_index.append({"path": posix_p, "entities": n_ent, "texts": n_txt, "layers": layers})
                        except Exception:
                            pass
                eml_ledger.sort(key=lambda e: (e["ts"] == 0.0, e["ts"], e["path"]))
                avail_pkgs = [pkg for pkg in _PROBE_PKGS if importlib.util.find_spec(pkg) is not None]
                ifc_api_info = (
                    verifier.introspect_ifcopenshell_runtime()
                    if "ifcopenshell" in avail_pkgs
                    else None
                )
                return {
                    "ok": True,
                    "exit_code": 0,
                    "output": json.dumps({
                        "workdir": workdir,
                        "file_count": len(files),
                        "files": files[:180],
                        "eml_ledger": [
                            {"path": e["path"], "date": e["date"], "from": e["from"], "subject": e["subject"]}
                            for e in eml_ledger
                        ],
                        "xlsx_sheets": xlsx_sheets,
                        "dxf_index": dxf_index,
                        "python_packages": avail_pkgs,
                        "ifcopenshell_api": ifc_api_info,
                    }),
                    "truncated": False,
                    "timed_out": False,
                }
            if "PLE_IMG_PATH=" in cmd and "python3 -c" in cmd:
                raw_img_p = json.loads(cmd.split("PLE_IMG_PATH=", 1)[1].split(" PLE_IMG_PAGE=", 1)[0])
                page_s = json.loads(cmd.split("PLE_IMG_PAGE=", 1)[1].split(" PLE_IMG_CROP=", 1)[0])
                crop_s = json.loads(cmd.split("PLE_IMG_CROP=", 1)[1].split(" PLE_IMG_MAXDIM=", 1)[0])
                max_dim_s = json.loads(cmd.split("PLE_IMG_MAXDIM=", 1)[1].split(" python3 -c", 1)[0])
                page_num = int(page_s or "1")
                max_dim = max(256, min(int(max_dim_s or "2000"), 2400))
                target = _resolve_sandbox_path(
                    raw_img_p, sandbox_dir, workdir, tmp_dir=tmp_dir, path_aliases=path_aliases
                )
                if not target.is_file():
                    payload = {"ok": False, "error": f"not found: {raw_img_p}"}
                else:
                    import io
                    from PIL import Image

                    total_pages = 1
                    mime = "image/png"
                    if target.suffix.lower() == ".pdf":
                        try:
                            import pymupdf as fitz  # type: ignore
                        except ImportError:
                            import fitz  # type: ignore

                        doc = fitz.open(str(target))
                        total_pages = len(doc)
                        idx = max(0, min(page_num - 1, total_pages - 1))
                        zoom = 2.0 if not crop_s else 3.0
                        pix = doc[idx].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                        im = Image.open(io.BytesIO(pix.tobytes("png")))
                        doc.close()
                    else:
                        im = Image.open(target)
                    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                        rgba = im.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[3])
                        im = bg
                    elif im.mode not in ("RGB", "L"):
                        im = im.convert("RGB")
                    if crop_s:
                        box = json.loads(crop_s)
                        if isinstance(box, list) and len(box) == 4:
                            w0, h0 = im.size
                            x0 = max(0, min(w0 - 1, int(float(box[0]) * w0)))
                            y0 = max(0, min(h0 - 1, int(float(box[1]) * h0)))
                            x1 = max(x0 + 1, min(w0, int(float(box[2]) * w0)))
                            y1 = max(y0 + 1, min(h0, int(float(box[3]) * h0)))
                            im = im.crop((x0, y0, x1, y1))
                    if max(im.size) > max_dim:
                        im.thumbnail((max_dim, max_dim))
                    buf = io.BytesIO()
                    im.save(buf, format="PNG", optimize=True)
                    out_b = buf.getvalue()
                    if len(out_b) > 1_200_000:
                        buf = io.BytesIO()
                        im.convert("RGB").save(buf, format="JPEG", quality=85)
                        out_b = buf.getvalue()
                        mime = "image/jpeg"
                    payload = {
                        "ok": True,
                        "mime": mime,
                        "width": im.size[0],
                        "height": im.size[1],
                        "page": page_num,
                        "total_pages": total_pages,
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
            # Fallback Python / shell exec inside sandbox_dir (map POSIX paths + Git Bash on Windows)
            exec_cmd = cmd
            run_env = dict(os.environ)
            run_env.pop("PYTHONHOME", None)
            run_env.pop("PYTHONPATH", None)
            run_env["PYTHONDONTWRITEBYTECODE"] = "1"
            run_env["PYTHONUTF8"] = "1"
            timeout_lim = min(int(msg.get("timeout_sec") or 120), 180)
            if os.name == "nt":
                sb_posix = sandbox_dir.resolve().as_posix()
                wd_clean = (workdir or "").rstrip("/")

                def _rewrite_posix_paths(text: str) -> str:
                    out_t = text
                    if path_aliases:
                        for alias, target in sorted(path_aliases.items(), key=lambda kv: -len(kv[0])):
                            a = alias.rstrip("/")
                            t = target.rstrip("/")
                            out_t = re.sub(
                                rf"(?<![A-Za-z0-9._-]){re.escape(a)}(?=/|['\"\s,;:\)\]]|$)",
                                t,
                                out_t,
                            )
                    if tmp_dir is not None:
                        tmp_posix = tmp_dir.resolve().as_posix()
                        out_t = re.sub(
                            r"(?<![A-Za-z0-9._-])/tmp(?=/|['\"\s,;:\)\]]|$)",
                            tmp_posix,
                            out_t,
                        )
                    if wd_clean and wd_clean != "/":
                        out_t = re.sub(
                            rf"(?<![A-Za-z0-9._-]){re.escape(wd_clean)}(?=/|['\"\s,;:\)\]]|$)",
                            sb_posix,
                            out_t,
                        )
                    else:
                        for top in ("filesystem", "app", "workspace"):
                            if (sandbox_dir / top).exists():
                                out_t = re.sub(
                                    rf"(?<![A-Za-z0-9._-])/{top}(?=/|['\"\s,;:\)\]]|$)",
                                    f"{sb_posix}/{top}",
                                    out_t,
                                )
                    return out_t

                exec_cmd = _rewrite_posix_paths(exec_cmd)
                # Shadow-translate POSIX container paths inside invoked Python scripts (read-only on originals)
                if tmp_dir is not None:
                    shadow_dir = tmp_dir / ".ple_win_shadow"
                    shadow_dir.mkdir(exist_ok=True)
                    tmp_posix = tmp_dir.resolve().as_posix()

                    def _shadow_py(m: re.Match[str]) -> str:
                        py_path_str = m.group(1)
                        p = pathlib.Path(py_path_str)
                        if not p.is_absolute():
                            p = sandbox_dir / py_path_str
                        if p.is_file():
                            try:
                                src = p.read_text(encoding="utf-8", errors="replace")
                                rewritten = _rewrite_posix_paths(src)
                                if rewritten != src:
                                    sp = shadow_dir / p.name
                                    sp.write_text(rewritten, encoding="utf-8")
                                    return sp.resolve().as_posix()
                            except OSError:
                                pass
                        return py_path_str

                    exec_cmd = re.sub(
                        rf"({re.escape(tmp_posix)}/[^\s'\";&|]+\.py|{re.escape(sb_posix)}/[^\s'\";&|]+\.py|(?<=[\s'\"])(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+\.py(?=$|[\s'\";&|]))",
                        _shadow_py,
                        exec_cmd,
                    )
                py_posix = pathlib.Path(sys.executable).resolve().as_posix()
                py_dir = str(pathlib.Path(sys.executable).resolve().parent)
                run_env["PATH"] = py_dir + os.pathsep + run_env.get("PATH", "")
                run_env["MSYS_NO_PATHCONV"] = "1"
                run_env["MSYS2_ARG_CONV_EXCL"] = "*"
                git_bash = _find_windows_bash()
                if git_bash:
                    exec_cmd = re.sub(r"\bpython3\b", f'"{py_posix}"', exec_cmd)
                    proc = subprocess.run(
                        [git_bash, "-c", exec_cmd],
                        cwd=str(sandbox_dir),
                        env=run_env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout_lim,
                    )
                else:
                    exec_cmd = re.sub(r"\bpython3\b", f'"{sys.executable}"', exec_cmd)
                    proc = subprocess.run(
                        exec_cmd,
                        shell=True,
                        cwd=str(sandbox_dir),
                        env=run_env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout_lim,
                    )
            else:
                proc = subprocess.run(
                    exec_cmd,
                    shell=True,
                    cwd=str(sandbox_dir),
                    env=run_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_lim,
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
            status = 200
            if isinstance(resp_json, dict) and "__http_status__" in resp_json:
                status = int(resp_json["__http_status__"])
                body_payload = resp_json.get("__body__", resp_json)
                resp_bytes = (
                    body_payload.encode("utf-8")
                    if isinstance(body_payload, str)
                    else json.dumps(body_payload).encode("utf-8")
                )
            else:
                resp_bytes = json.dumps(resp_json).encode("utf-8")
            return {
                "ok": True,
                "status": status,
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
