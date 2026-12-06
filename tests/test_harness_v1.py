# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Unit and end-to-end WebSocket Protocol v1 tests for PLE-Forge (`harness_v1.py`)."""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import zipfile
from typing import Any

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "upstream-ple"))

import harness_v1
import local_runner
import verifier
from kit import models as ple_models
from kit import spec as ple_spec


# ---------------------------------------------------------------------------
# 1. Official PLE submission.yaml & kit validation
# ---------------------------------------------------------------------------


def test_submission_yaml_passes_official_kit_spec() -> None:
    sub = ple_spec.load(ROOT)
    assert sub.name == "ple-forge-neon"
    assert sub.model.provider == "google-cloud"
    assert sub.model.name == "gemini-4-neon"
    assert sub.model.api == "google-cloud/gemini-4-neon"
    assert ple_spec.local_only(sub.model) == ""
    assert "{src}/serve.py" in sub.serve
    assert "/opt/harness/venv" in sub.install


def test_all_eleven_sponsored_models_have_frozen_pricing() -> None:
    assert set(ple_models.GOOGLE_CLOUD.keys()) == set(verifier.FROZEN_PRICING.keys())
    # Gemini 4 Neon: $3 in, $15 out, $0.15 cached per 1M
    c_uncached = verifier.estimate_cost_usd("google-cloud/gemini-4-neon", 1_000_000, 100_000, 0)
    assert c_uncached == pytest.approx(3.00 + 1.50, rel=1e-6)
    c_cached = verifier.estimate_cost_usd("gemini-4-neon", 1_000_000, 100_000, 900_000)
    assert c_cached == pytest.approx(0.30 + 0.135 + 1.50, rel=1e-6)
    assert c_cached < c_uncached * 0.5

    # Gemini 3.1 Pro >200k tier switches to $4 / $18 / $0.40
    c_under = verifier.estimate_cost_usd("gemini-3.1-pro-preview", 100_000, 10_000, 0)
    c_over = verifier.estimate_cost_usd("gemini-3.1-pro-preview", 300_000, 10_000, 0)
    assert c_under == pytest.approx(0.20 + 0.12, rel=1e-6)
    assert c_over == pytest.approx(1.20 + 0.18, rel=1e-6)

    # gpt-oss-120b has no cache tier (cache_read ignored, billed at $0.09)
    c_oss = verifier.estimate_cost_usd("google-cloud/gpt-oss-120b", 1_000_000, 1_000_000, 500_000)
    assert c_oss == pytest.approx(0.09 + 0.36, rel=1e-6)


# ---------------------------------------------------------------------------
# 2. Deliverable contract extraction across real 29 dev task prompts
# ---------------------------------------------------------------------------


def test_deliverable_contract_extraction_smoke_and_dev_prompts() -> None:
    smoke = verifier.extract_deliverable_contract(
        "Write the exact text 'hello ple' to /app/hello.txt and finish.", "/app"
    )
    assert "/app/hello.txt" in smoke.required_files

    catalog_path = ROOT / "data" / "dev_tasks_catalog.json"
    assert catalog_path.exists()
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert catalog["total_dev_tasks"] == 29

    by_id = {t["id"]: t for t in catalog["tasks"]}
    # Check deterministic extraction on structured co-authored task prompts
    c_wind = verifier.extract_deliverable_contract(by_id["wind-diaphragm-shear"]["prompt_preview"], "/app")
    assert any(p.endswith("submission.zip") for p in c_wind.required_files)

    c_lv = verifier.extract_deliverable_contract(by_id["lv-cable-sizing"]["prompt_preview"], "/app")
    assert any(p.endswith("submission.zip") for p in c_lv.required_files)

    c_mep = verifier.extract_deliverable_contract(
        "Write your script to `/app/files/dc_model__hall_seed000_d000__mep_routing/output/solution.py`.",
        "/app",
    )
    assert "/app/files/dc_model__hall_seed000_d000__mep_routing/output/solution.py" in c_mep.required_files

    # Ensure extractor never crashes on any of the 29 dev prompts
    for t in catalog["tasks"]:
        contract = verifier.extract_deliverable_contract(t["prompt_preview"], "/app")
        assert isinstance(contract.to_prompt_block(), str)


# ---------------------------------------------------------------------------
# 3. Deterministic artifact format verifier
# ---------------------------------------------------------------------------


def test_deterministic_artifact_verifier(tmp_path: pathlib.Path) -> None:
    # Valid zip
    good_zip = tmp_path / "submission.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("report.md", "# Engineering Design Basis\nPass.")

    # Empty zip (must fail)
    empty_zip = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty_zip, "w"):
        pass

    # Valid Python & broken Python
    good_py = tmp_path / "solution.py"
    good_py.write_text("x = 1 + 2\n", encoding="utf-8")
    bad_py = tmp_path / "broken.py"
    bad_py.write_text("def oops(:\n", encoding="utf-8")

    # Valid IFC (real minimal IFC4 when ifcopenshell is installed) & corrupt IFC
    good_ifc = tmp_path / "model.ifc"
    try:
        import ifcopenshell  # type: ignore

        m = ifcopenshell.file(schema="IFC4")
        proj = m.createIfcProject(ifcopenshell.guid.new(), None, "TestProject")
        ctx = m.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-5, m.createIfcAxis2Placement3D(m.createIfcCartesianPoint((0.0, 0.0, 0.0))))
        proj.RepresentationContexts = [ctx]
        units = m.createIfcUnitAssignment([m.createIfcSIUnit(None, "LENGTHUNIT", "MILLI", "METRE")])
        proj.UnitsInContext = units
        site = m.createIfcSite(ifcopenshell.guid.new(), None, "Site")
        m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj, [site])
        proxy = m.createIfcBuildingElementProxy(ifcopenshell.guid.new(), None, "Marker")
        m.createIfcRelContainedInSpatialStructure(ifcopenshell.guid.new(), None, None, None, [proxy], site)
        m.write(str(good_ifc))
    except ImportError:
        good_ifc.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
    bad_ifc = tmp_path / "bad.ifc"
    bad_ifc.write_text("NOT AN IFC FILE", encoding="utf-8")

    # Valid PDF header & corrupt PDF
    good_pdf = tmp_path / "memo.pdf"
    bad_pdf = tmp_path / "bad.pdf"
    bad_pdf.write_bytes(b"hello world")

    # Valid JSON & empty file
    good_json = tmp_path / "out.json"
    good_json.write_text('{"status": "ok"}', encoding="utf-8")
    zero_file = tmp_path / "empty.txt"
    zero_file.write_text("", encoding="utf-8")

    assert verifier.audit_local_file(good_zip).ok is True
    assert verifier.audit_local_file(empty_zip).ok is False
    assert verifier.audit_local_file(good_py).ok is True
    assert verifier.audit_local_file(bad_py).ok is False
    assert verifier.audit_local_file(good_ifc).ok is True
    assert verifier.audit_local_file(bad_ifc).ok is False
    assert verifier.audit_local_file(bad_pdf).ok is False
    assert verifier.audit_local_file(good_json).ok is True
    assert verifier.audit_local_file(zero_file).ok is False
    assert verifier.audit_local_file(tmp_path / "does_not_exist.zip").ok is False

    # Valid DXF with ezdxf (if installed)
    ezdxf = pytest.importorskip("ezdxf")
    good_dxf = tmp_path / "plan.dxf"
    doc = ezdxf.new("R2010")
    doc.modelspace().add_line((0, 0), (10, 0))
    doc.saveas(good_dxf)
    res_dxf = verifier.audit_local_file(good_dxf)
    assert res_dxf.ok is True
    assert res_dxf.details["modelspace_entities"] == 1

    # Valid DOCX with python-docx (if installed)
    docx_mod = pytest.importorskip("docx")
    good_docx = tmp_path / "memo.docx"
    d = docx_mod.Document()
    d.add_paragraph("Verification memo: settlement passes limit.")
    d.save(str(good_docx))
    res_docx = verifier.audit_local_file(good_docx)
    assert res_docx.ok is True
    assert res_docx.details["paragraphs"] == 1


# ---------------------------------------------------------------------------
# 4. Model API payload safety, Claude caching & Gemini thought signatures
# ---------------------------------------------------------------------------


def test_payload_safety_and_streaming_thought_signatures() -> None:
    # Claude Opus 5.5 payload rules
    claude_cfg = harness_v1.HarnessConfig(
        model_name="claude-opus-5-5", reasoning_effort="max"
    )
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
    ]
    payload = harness_v1.build_chat_payload(claude_cfg, msgs, harness_v1.BASE_TOOLS, tool_choice="auto")
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert payload["tool_choice"] == "auto"
    assert payload["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["messages"][1]["content"][0]["cache_control"] == {"type": "ephemeral"}

    # Gemini 4 Neon: no cache_control mutation, no thinkingBudget, preserves extra_content
    neon_cfg = harness_v1.HarnessConfig(
        model_name="gemini-4-neon", reasoning_effort="high"
    )
    neon_payload = harness_v1.build_chat_payload(neon_cfg, msgs, harness_v1.BASE_TOOLS)
    assert neon_payload["messages"][0]["content"] == "sys"
    assert neon_payload["reasoning_effort"] == "high"
    assert "thinkingBudget" not in neon_payload

    # Streamed tool call with Gemini `extra_content` thought signature
    chunks = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "extra_content": {"google": {"thought_signature": "sig_abc123"}},
                                "function": {"name": "write_file", "arguments": '{"path":'},
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {"arguments": ' "/app/a.txt", "content": "ok"}'},
                            }
                        ]
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 5000,
                "completion_tokens": 200,
                "prompt_tokens_details": {"cached_tokens": 4000},
            },
        },
    ]
    reply = harness_v1._merge_stream_chunks(chunks)
    assert reply.input_tokens == 5000
    assert reply.cache_read_tokens == 4000
    tc = reply.message["tool_calls"][0]
    assert tc["extra_content"]["google"]["thought_signature"] == "sig_abc123"
    assert json.loads(tc["function"]["arguments"]) == {"path": "/app/a.txt", "content": "ok"}


# ---------------------------------------------------------------------------
# 5. End-to-End WebSocket Protocol v1 Integration Tests (No Docker Needed)
# ---------------------------------------------------------------------------


class ScriptedLLM:
    """Deterministic scripted LLM client for end-to-end Protocol v1 testing."""

    def __init__(self, turns: list[harness_v1.ModelReply], delay_sec: float = 0.0):
        self._turns = list(turns)
        self.delay_sec = delay_sec
        self.seen_messages: list[list[dict[str, Any]]] = []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
    ) -> harness_v1.ModelReply:
        self.seen_messages.append([dict(m) for m in messages])
        if self.delay_sec > 0:
            await asyncio.sleep(self.delay_sec)
        if not self._turns:
            return harness_v1.ModelReply(
                message={"role": "assistant", "content": "PASS"},
                finish_reason="stop",
                input_tokens=100,
                output_tokens=10,
            )
        return self._turns.pop(0)


def test_e2e_smoke_and_prefinish_gate_self_repair(tmp_path: pathlib.Path) -> None:
    """Verifies that premature exit without deliverable is intercepted and repaired."""
    llm = ScriptedLLM(
        [
            # Turn 1: Agent tries to quit prematurely WITHOUT writing /app/hello.txt!
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "All done!"},
                finish_reason="stop",
                input_tokens=1000,
                output_tokens=50,
            ),
            # Turn 2: After Pre-Finish Gate blocks it, agent writes /app/hello.txt
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "/app/hello.txt", "content": "hello ple\n"}
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=1500,
                output_tokens=80,
                cache_read_tokens=900,
            ),
            # Turn 3: Agent finishes cleanly; Pre-Finish Gate now passes!
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": "Wrote /app/hello.txt and verified integrity.",
                },
                finish_reason="stop",
                input_tokens=1800,
                output_tokens=40,
                cache_read_tokens=1400,
            ),
        ]
    )

    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Write 'hello ple' to /app/hello.txt.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert sim.done_message == "Wrote /app/hello.txt and verified integrity."
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "hello ple\n"
    assert len(sim.usage_events) == 3
    # Confirm Turn 2 received the PRE-FINISH VERIFIER BLOCKED COMPLETION feedback
    assert any(
        "PRE-FINISH VERIFIER BLOCKED COMPLETION" in str(m.get("content", ""))
        for m in llm.seen_messages[1]
    )


def test_e2e_independent_verifier_round_and_mcp_tool(tmp_path: pathlib.Path) -> None:
    """Verifies MCP Streamable-HTTP discovery + call AND fresh-context verifier fix loop."""

    def mock_mcp(url: str, req: dict[str, Any]) -> dict[str, Any]:
        method = req.get("method")
        rid = req.get("id", 1)
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mock-apps", "version": "1.0"},
                },
            }
        if method == "notifications/initialized":
            return {"jsonrpc": "2.0", "result": {}}
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "tools": [
                        {
                            "name": "get_feeder_limit",
                            "description": "Return feeder ampacity limit in amps.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"feeder": {"type": "string"}},
                                "required": ["feeder"],
                            },
                        }
                    ]
                },
            }
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": '{"limit_amps": 420}'}]},
            }
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}}

    llm = ScriptedLLM(
        [
            # Solver Turn 1: Calls MCP tool `apps__get_feeder_limit`
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_mcp",
                            "type": "function",
                            "function": {
                                "name": "apps__get_feeder_limit",
                                "arguments": '{"feeder": "F-10"}',
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=1000,
                output_tokens=40,
            ),
            # Solver Turn 2: Writes initial draft (with wrong value 400 to trigger verifier)
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_w1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "/app/output/result.json", "content": '{"limit_amps": 400}'}
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=1200,
                output_tokens=50,
            ),
            # Solver Turn 3: Initial summary
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Drafted /app/output/result.json with 400 A."},
                finish_reason="stop",
                input_tokens=1300,
                output_tokens=30,
            ),
            # Verifier Round 1: Spots mismatch (400 vs 420)
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "1. /app/output/result.json has 400 A instead of 420 A."},
                finish_reason="stop",
                input_tokens=900,
                output_tokens=40,
            ),
            # Solver Fix Turn: Updates /app/output/result.json to 420 A
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_w2",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "/app/output/result.json", "content": '{"limit_amps": 420}'}
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=1500,
                output_tokens=50,
            ),
            # Solver Final Summary
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Updated /app/output/result.json to 420 A."},
                finish_reason="stop",
                input_tokens=1600,
                output_tokens=30,
            ),
            # Verifier Round 2: PASS
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "PASS"},
                finish_reason="stop",
                input_tokens=900,
                output_tokens=5,
            ),
        ]
    )

    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Query feeder F-10 limit from apps MCP and save JSON to /app/output/result.json.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=2,
            ),
            mcp_servers=[
                {"name": "apps", "url": "http://127.0.0.1:8000/mcp/", "transport": "streamable-http"}
            ],
            mcp_handler=mock_mcp,
        )
    )
    assert sim.error_message is None
    assert "420 A" in (sim.done_message or "")
    saved = json.loads((tmp_path / "output" / "result.json").read_text(encoding="utf-8"))
    assert saved == {"limit_amps": 420}


def test_e2e_graceful_cancel_sends_done(tmp_path: pathlib.Path) -> None:
    """Verifies that receiving evaluator `cancel` terminates cleanly with `done`."""
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Working on long calculation..."},
                finish_reason="stop",
                input_tokens=100,
                output_tokens=10,
            )
        ],
        delay_sec=2.0,
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Write report to /app/report.md.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
            cancel_after_sec=0.15,
        )
    )
    assert sim.error_message is None
    assert sim.done_message is not None


def test_deep_inside_zip_member_integrity_detection(tmp_path: pathlib.Path) -> None:
    """Verifies deep inside-ZIP audit catches 0-byte, corrupt PDF, bad JSON, and bad Python members."""
    bad_zip = tmp_path / "submission_bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("calc_report.pdf", b"NOT_A_PDF_HEADER")
        zf.writestr("empty_schedule.csv", b"")
        zf.writestr("broken.py", "def broken(:\n    pass\n")
        zf.writestr("bad.json", "{not_json")
    f_bad = verifier.audit_local_file(bad_zip)
    assert not f_bad.ok
    joined = " | ".join(f_bad.errors)
    assert "empty 0-byte" in joined
    assert "%PDF-" in joined
    assert "syntax error" in joined
    assert "invalid JSON" in joined

    good_zip = tmp_path / "submission_good.zip"
    import pymupdf

    _pdoc = pymupdf.open()
    _pdoc.new_page().insert_text((72, 72), "Calc Report OK")
    _valid_pdf = _pdoc.tobytes()
    _pdoc.close()
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("calc_report.pdf", _valid_pdf)
        zf.writestr("ok.py", "x = 1 + 2\n")
        zf.writestr("ok.json", '{"status": "ok"}')
    f_good = verifier.audit_local_file(good_zip)
    assert f_good.ok, f"Unexpected errors: {f_good.errors}"


def test_multimodal_view_image_and_pruning(tmp_path: pathlib.Path) -> None:
    """Verifies view_image loads real PNGs into image_url frames and compaction prunes old images."""
    from PIL import Image

    img_path = tmp_path / "A-101_plan.png"
    Image.new("RGB", (64, 48), color=(30, 120, 200)).save(img_path, format="PNG")

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_img_1",
                            "type": "function",
                            "function": {
                                "name": "view_image",
                                "arguments": json.dumps(
                                    {"path": "/app/A-101_plan.png", "crop": [0.0, 0.0, 0.5, 0.5]}
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=400,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Inspected drawing A-101 cleanly."},
                finish_reason="stop",
                input_tokens=800,
                output_tokens=20,
            ),
        ]
    )

    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Inspect the drawing sheet.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    # Verify the second model call actually received a multimodal image_url block
    second_call_msgs = llm.seen_messages[1]
    img_msgs = [
        m
        for m in second_call_msgs
        if m.get("role") == "user"
        and isinstance(m.get("content"), list)
        and any(b.get("type") == "image_url" and "data:image/png;base64," in b["image_url"]["url"] for b in m["content"])
    ]
    assert len(img_msgs) == 1

    # Verify pruning keeps only MAX_LIVE_IMAGES most recent images
    fake_msgs = []
    for i in range(5):
        fake_msgs.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"[Visual inspection: img_{i}]"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,AAA{i}"}},
                ],
            }
        )
    pruned = harness_v1.compact_old_tool_results(fake_msgs)
    assert pruned == 5 - harness_v1.MAX_LIVE_IMAGES
    assert isinstance(fake_msgs[0]["content"], str)
    assert isinstance(fake_msgs[-1]["content"], list)


def test_parallel_tool_calls_preserve_order(tmp_path: pathlib.Path) -> None:
    """Verifies multi-tool batches execute via asyncio.gather while preserving tool_call_id order."""
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    (tmp_path / "b.txt").write_text("beta", encoding="utf-8")
    (tmp_path / "c.txt").write_text("gamma", encoding="utf-8")

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "tc_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/a.txt"}'}},
                        {"id": "tc_2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/b.txt"}'}},
                        {"id": "tc_3", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/c.txt"}'}},
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=30,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Read alpha, beta, gamma."},
                finish_reason="stop",
                input_tokens=500,
                output_tokens=15,
            ),
        ]
    )

    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Read a.txt, b.txt, and c.txt.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    tool_msgs = [m for m in llm.seen_messages[1] if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["tc_1", "tc_2", "tc_3"]
    assert "alpha" in tool_msgs[0]["content"]
    assert "beta" in tool_msgs[1]["content"]
    assert "gamma" in tool_msgs[2]["content"]


def test_verifier_read_only_mcp_guard(tmp_path: pathlib.Path) -> None:
    """Verifies read-only mode blocks mutating MCP tools while permitting read-only queries."""
    assert harness_v1.MUTATING_MCP_RE.search("create_work_package")
    assert harness_v1.MUTATING_MCP_RE.search("send_email")
    assert harness_v1.MUTATING_MCP_RE.search("update_issue")
    assert not harness_v1.MUTATING_MCP_RE.search("list_work_packages")
    assert not harness_v1.MUTATING_MCP_RE.search("get_feeder_limit")
    assert not harness_v1.MUTATING_MCP_RE.search("search_documents")


def test_rubric_zero_output_workspace_diff_gate(tmp_path: pathlib.Path) -> None:
    """Verifies free-form rubric tasks block premature zero-output completion until a file is created."""
    (tmp_path / "brief.txt").write_text("existing input", encoding="utf-8")

    llm = ScriptedLLM(
        [
            # Turn 1: premature stop with zero files created -> MUST BE BLOCKED by workspace diff gate
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Done without writing any file."},
                finish_reason="stop",
                input_tokens=300,
                output_tokens=15,
            ),
            # Turn 2: after intercept, agent writes a valid report
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_write",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "/app/validation_memo.md", "content": "# Memo\nAll checks verified."}
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=500,
                output_tokens=30,
            ),
            # Turn 3: now completes cleanly
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Created /app/validation_memo.md."},
                finish_reason="stop",
                input_tokens=600,
                output_tokens=20,
            ),
        ]
    )

    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Review the project records and prepare a technical memo in the workspace.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=True,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert (tmp_path / "validation_memo.md").is_file()
    assert len(llm.seen_messages) == 3  # Proves Turn 1 was intercepted and forced repair!


def test_gemini_parallel_tool_calls_same_index_streaming() -> None:
    """Regression test: Gemini OpenAI-compat streaming emits index=0 on parallel calls with distinct ids."""
    chunks = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/a.txt"}'}},
                            {"index": 0, "id": "call_2", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"/b.png"}'}},
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }
    ]
    reply = harness_v1._merge_stream_chunks(chunks)
    tcs = reply.message["tool_calls"]
    assert len(tcs) == 2
    assert tcs[0]["id"] == "call_1" and tcs[0]["function"]["name"] == "read_file"
    assert tcs[1]["id"] == "call_2" and tcs[1]["function"]["name"] == "view_image"
    assert json.loads(tcs[0]["function"]["arguments"]) == {"path": "/a.txt"}
    assert json.loads(tcs[1]["function"]["arguments"]) == {"path": "/b.png"}


def test_uncached_excel_formula_and_placeholder_guards() -> None:
    """Verifies container audit script checks data_only=True vs False formulas & placeholders."""
    assert verifier.PLACEHOLDER_CELL_RE.match("TBD")
    assert verifier.PLACEHOLDER_CELL_RE.match("  todo ")
    assert verifier.PLACEHOLDER_CELL_RE.match("XXX")
    assert not verifier.PLACEHOLDER_CELL_RE.match("135.0 kN-m")
    script = verifier.build_container_audit_script(["/app/output/submission.zip"])
    assert "data_only=True" in script
    assert "data_only=False" in script
    assert "uncached formula" in script
    assert "unresolved placeholders" in script
    assert "express_rules=True" in script


def test_unmodified_stub_deliverable_blocked(tmp_path: pathlib.Path) -> None:
    """Verifies pre-finish gate blocks exiting when an existing starter stub deliverable was not edited."""
    (tmp_path / "output").mkdir()
    stub = tmp_path / "output" / "solution.py"
    stub.write_text("# starter stub\npass\n", encoding="utf-8")

    llm = ScriptedLLM(
        [
            # Turn 1: tries to finish without editing output/solution.py -> MUST BE BLOCKED!
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Submitted solution.py."},
                finish_reason="stop",
                input_tokens=300,
                output_tokens=20,
            ),
            # Turn 2: replaces stub with real implementation
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_fix_stub",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {
                                        "path": "/app/output/solution.py",
                                        "content": "import sys\nprint('built model', sys.argv[1:] if len(sys.argv)>1 else '')\n",
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=500,
                output_tokens=40,
            ),
            # Turn 3: completes cleanly
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Replaced starter stub in /app/output/solution.py."},
                finish_reason="stop",
                input_tokens=600,
                output_tokens=25,
            ),
        ]
    )

    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Replace the stub at `/app/output/solution.py` with a working generator script.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=True,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert len(llm.seen_messages) == 3
    assert "built model" in stub.read_text(encoding="utf-8")


def test_py_deliverable_isolated_scratch_catches_relative_path_and_missing_argv1(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies isolated scratch audit blocks scripts that rely on relative input files or ignore sys.argv[1]."""
    bad_rel = tmp_path / "solution.py"
    bad_rel.write_text(
        "import sys, pathlib\n"
        "data = pathlib.Path('../input/sheet.png').read_bytes()\n"
        "pathlib.Path(sys.argv[1]).write_bytes(data)\n",
        encoding="utf-8",
    )
    f1 = verifier.audit_local_file(bad_rel)
    assert not f1.ok
    assert any("isolated scratch execution failed" in e for e in f1.errors)

    bad_no_out = tmp_path / "solution_no_write.py"
    bad_no_out.write_text(
        "import sys\n_target = sys.argv[1]\nprint('forgot to write')\n",
        encoding="utf-8",
    )
    f2 = verifier.audit_local_file(bad_no_out)
    assert not f2.ok
    assert any("sys.argv[1]" in e for e in f2.errors)


def test_py_deliverable_isolated_scratch_passes_self_contained_script(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies a clean self-contained generator writing valid JSON to sys.argv[1] passes isolated scratch audit."""
    good = tmp_path / "solution.py"
    good.write_text(
        "import json, pathlib, sys\n"
        "out = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else 'output/out.json')\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text(json.dumps({'status': 'ok', 'length_m': 42.5}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    finding = verifier.audit_local_file(good)
    assert finding.ok, finding.errors
    assert finding.details.get("scratch_rc") == 0
    assert (finding.details.get("scratch_output_bytes") or 0) > 10


def _make_minimal_docx(path: pathlib.Path, paragraphs: list[str]) -> None:
    import zipfile
    from xml.sax.saxutils import escape

    body = "".join(
        f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)


def test_docx_and_zip_docx_catch_blank_and_placeholders(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies DOCX XML audit catches blank documents and unresolved TBD/TODO placeholders both directly and inside ZIP."""
    import zipfile

    bad_docx = tmp_path / "report_tbd.docx"
    _make_minimal_docx(bad_docx, ["Executive Summary", "TBD"])
    f_bad = verifier.audit_local_file(bad_docx)
    assert not f_bad.ok
    assert any("placeholder" in e.lower() for e in f_bad.errors)

    empty_docx = tmp_path / "empty.docx"
    _make_minimal_docx(empty_docx, [])
    f_empty = verifier.audit_local_file(empty_docx)
    assert not f_empty.ok
    assert any("non-empty" in e.lower() for e in f_empty.errors)

    good_docx = tmp_path / "clean.docx"
    _make_minimal_docx(good_docx, ["Structural Calculation Package", "Max demand ratio: 0.82 <= 0.90."])
    assert verifier.audit_local_file(good_docx).ok

    z_bad = tmp_path / "pkg_bad.zip"
    with zipfile.ZipFile(z_bad, "w") as zf:
        zf.write(bad_docx, "report.docx")
    fz = verifier.audit_local_file(z_bad)
    assert not fz.ok
    assert any("placeholder" in e.lower() for e in fz.errors)


def test_zip_dxf_and_csv_deep_audit(tmp_path: pathlib.Path) -> None:
    """Verifies deep inside-ZIP audit catches empty DXF / placeholder CSV and passes valid CAD+CSV package."""
    import zipfile
    import ezdxf

    empty_dxf = tmp_path / "empty.dxf"
    ezdxf.new().saveas(str(empty_dxf))
    bad_zip = tmp_path / "bad_cad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.write(empty_dxf, "plan.dxf")
        zf.writestr("schedule.csv", "id,load_kn\nW01,TBD\n")
    fb = verifier.audit_local_file(bad_zip)
    assert not fb.ok
    assert any("0 entities" in e for e in fb.errors)
    assert any("placeholder" in e.lower() for e in fb.errors)

    valid_dxf = tmp_path / "valid.dxf"
    doc = ezdxf.new()
    doc.modelspace().add_line((0, 0), (10, 0))
    doc.saveas(str(valid_dxf))
    good_zip = tmp_path / "good_cad.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.write(valid_dxf, "plan.dxf")
        zf.writestr("schedule.csv", "id,load_kn\nW01,142.5\n")
    fg = verifier.audit_local_file(good_zip)
    assert fg.ok, fg.errors


def test_repeated_tool_failure_loop_breaker(tmp_path: pathlib.Path) -> None:
    """Verifies PLE-Forge v2.4 injects a loop-breaker hint after 3 consecutive failing tool turns."""
    bad_call = {
        "id": "tc_fail",
        "type": "function",
        "function": {
            "name": "read_file",
            "arguments": json.dumps({"path": "/app/nonexistent_file.txt"}),
        },
    }
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": None, "tool_calls": [{**bad_call, "id": "f1"}]},
                finish_reason="tool_calls",
                input_tokens=100,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": None, "tool_calls": [{**bad_call, "id": "f2"}]},
                finish_reason="tool_calls",
                input_tokens=120,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": None, "tool_calls": [{**bad_call, "id": "f3"}]},
                finish_reason="tool_calls",
                input_tokens=140,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Diagnosed missing file and stopped cleanly."},
                finish_reason="stop",
                input_tokens=180,
                output_tokens=25,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Check workspace status.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    last_seen = llm.seen_messages[-1]
    tool_msgs = [m["content"] for m in last_seen if m.get("role") == "tool"]
    assert any("LOOP-BREAKER WARNING" in c for c in tool_msgs), tool_msgs


def test_phase_budget_never_strands_verifier_window() -> None:
    """Regression test (v2.5): solver stop reserve must never be smaller than verifier entry window."""
    for total in (60.0, 180.0, 300.0, 360.0, 480.0, 900.0, 1800.0, 3600.0):
        wrap, min_v, until = harness_v1.compute_phase_budgets(total, max_verify_rounds=1)
        if until > wrap:
            assert until >= wrap + min_v, (
                f"Stranded verifier budget at total={total}: until={until} < wrap+min_v={wrap + min_v}"
            )
        wrap0, _, until0 = harness_v1.compute_phase_budgets(total, max_verify_rounds=0)
        assert until0 == wrap0


def test_retry_after_parsing_and_thought_tag_sanitization(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.5): parses Retry-After/retryDelay and strips <thought> tags from final_message."""
    assert harness_v1._parse_retry_after({"Retry-After": "25"}, "") == pytest.approx(25.0)
    assert harness_v1._parse_retry_after({}, '{"details": [{"retryDelay": "42s"}]}') == pytest.approx(42.0)
    assert harness_v1._parse_retry_after({}, "Rate limited; please retry in 14.5s.") == pytest.approx(14.5)
    assert harness_v1._parse_retry_after({}, "no delay here") is None

    assert harness_v1._clean_final_text("<thought>internal plan</thought>\nFinal result: 42 kips.") == "Final result: 42 kips."
    assert harness_v1._clean_final_text("<thought><thought>only thoughts</thought></thought>") == ""
    assert harness_v1._clean_final_text("<thought>unclosed thought") == ""

    # End-to-end check: raw <thought> during a tool turn must NOT become the final graded message.
    (tmp_path / "a.txt").write_text("ok", encoding="utf-8")
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": "<thought>Let me check a.txt first.</thought>",
                    "tool_calls": [
                        {
                            "id": "tc_1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path":"/app/a.txt"}'},
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=100,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": "<thought>Looks good.</thought>Verified /app/a.txt cleanly.",
                },
                finish_reason="stop",
                input_tokens=150,
                output_tokens=20,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Check a.txt.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemma-4-26b-a4b-it",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.done_message == "Verified /app/a.txt cleanly."
    assert "<thought>" not in (sim.done_message or "")


def test_compact_workspace_probe_and_task_md_dedup(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.5): common-root workspace compaction + zero-token task.md dedup notice."""
    proj = tmp_path / "deep_project_folder_name"
    (proj / "sub").mkdir(parents=True)
    instr = "# Wind Package\n\nCompute diaphragm shear and deliver output/submission.zip."
    (proj / "task.md").write_text(instr + "\n\n", encoding="utf-8")
    (proj / "sub" / "criteria.txt").write_text("ASCE 7-22", encoding="utf-8")

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Done."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=10,
            )
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction=instr,
            sandbox_dir=tmp_path,
            workdir="/filesystem",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    user_msg = llm.seen_messages[0][1]["content"]
    assert "Common file root: `/filesystem/deep_project_folder_name/`" in user_msg
    assert "already included verbatim" in user_msg
    assert "`sub/criteria.txt`" in user_msg


def test_bash_loop_breaker_triggers_on_nonzero_exit_code(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.5): bash non-zero exit_code=1 triggers loop-breaker after 3 failing turns."""
    bad_bash = {
        "type": "function",
        "function": {
            "name": "bash",
            "arguments": json.dumps({"command": "python3 -c \"import sys; sys.exit(1)\""}),
        },
    }
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": None, "tool_calls": [{**bad_bash, "id": "b1"}]},
                finish_reason="tool_calls",
                input_tokens=100,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": None, "tool_calls": [{**bad_bash, "id": "b2"}]},
                finish_reason="tool_calls",
                input_tokens=120,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": None, "tool_calls": [{**bad_bash, "id": "b3"}]},
                finish_reason="tool_calls",
                input_tokens=140,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Stopped retrying failing bash."},
                finish_reason="stop",
                input_tokens=180,
                output_tokens=15,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Run script.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    last_seen = llm.seen_messages[-1]
    tool_msgs = [m["content"] for m in last_seen if m.get("role") == "tool"]
    assert any("LOOP-BREAKER WARNING" in c for c in tool_msgs), tool_msgs


def test_pricing_prefix_normalization_and_workspace_alias(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.5): suffixed model IDs match frozen pricing & /workspace alias resolves cleanly."""
    assert verifier.normalize_model_key("gemma-4-26b-a4b-it") == "gemma-4-26b"
    assert verifier.normalize_model_key("models/gemma-4-26b-a4b-it") == "gemma-4-26b"
    assert verifier.estimate_cost_usd("gemma-4-26b-a4b-it", 100_000, 10_000, 50_000) == pytest.approx(
        verifier.estimate_cost_usd("gemma-4-26b", 100_000, 10_000, 50_000), rel=1e-9
    )

    (tmp_path / "doc.txt").write_text("hello-alias", encoding="utf-8")
    res = local_runner._handle_request(
        {"type": "read_file", "path": "/workspace/doc.txt"},
        tmp_path,
        "/filesystem",
        None,
        path_aliases={"/workspace": "/filesystem"},
    )
    assert res["ok"] is True
    import base64
    assert base64.b64decode(res["content_b64"]).decode("utf-8") == "hello-alias"


def test_verifier_skips_llm_when_deterministic_audit_fails(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.5): when deliverable is missing entering Stage E, skip read-only LLM verifier and repair directly."""
    llm = ScriptedLLM(
        [
            # Solver Turn 1 (prefinish gate disabled to simulate solver exit with missing file)
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Finished analysis."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=15,
            ),
            # Next LLM call MUST be the Solver receiving the deterministic audit report (NOT read-only Verifier!)
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_fix",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "/app/output/report.json", "content": '{"ok": true}'}
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=30,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Created /app/output/report.json."},
                finish_reason="stop",
                input_tokens=350,
                output_tokens=15,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Produce /app/output/report.json.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=1,
            ),
        )
    )
    assert sim.error_message is None
    assert (tmp_path / "output" / "report.json").is_file()
    assert any("routing directly to solver repair" in log for log in sim.logs)
    # Only 3 total LLM calls (Turn 1 + repair write + repair summary; 0 wasted read-only verifier calls!)
    assert len(sim.usage_events) == 3


def test_local_runner_windows_tmp_script_reads_filesystem_path(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.5): script written to /tmp/ can open /filesystem/... paths natively under local_runner."""
    import tempfile

    (tmp_path / "sample.txt").write_text("wind-load-123", encoding="utf-8")
    with tempfile.TemporaryDirectory() as td_tmp:
        tmp_dir = pathlib.Path(td_tmp)
        script_src = "print(open('/filesystem/sample.txt', encoding='utf-8').read().strip())\n"
        (tmp_dir / "inspect_data.py").write_text(script_src, encoding="utf-8")
        res = local_runner._handle_request(
            {"type": "exec", "command": "python3 /tmp/inspect_data.py"},
            tmp_path,
            "/filesystem",
            None,
            tmp_dir=tmp_dir,
            path_aliases={"/workspace": "/filesystem"},
        )
        assert res["ok"] is True
        assert res["exit_code"] == 0, res
        assert "wind-load-123" in res["output"]
        # Original /tmp/ script must remain untouched
        assert (tmp_dir / "inspect_data.py").read_text(encoding="utf-8") == script_src


def test_v26_optional_and_bare_filename_contract_extraction() -> None:
    """Regression test (v2.6): optional/default side files stay out of required_files; bare output names extracted."""
    mep_instr = (
        "One self-contained Python script at `output/solution.py` that builds the model "
        "and writes one IFC4 file to `sys.argv[1]` (default `output/model.ifc`).\n"
        "6. **Drawing-note reconciliation log (optional side file)** — You may write "
        "`output/reconciliation.json` next to the IFC. Its absence is not a gate failure."
    )
    c1 = verifier.extract_deliverable_contract(mep_instr, "/app/files/project_a")
    assert c1.required_files == ("/app/files/project_a/output/solution.py",)
    assert "/app/files/project_a/output/model.ifc" in c1.optional_files
    assert "/app/files/project_a/output/reconciliation.json" in c1.optional_files

    bare_instr = (
        "Use the attached Record_TEMPLATE.docx form and keep its sections. "
        "Save it as Verification_Memo_BlockC.docx."
    )
    c2 = verifier.extract_deliverable_contract(bare_instr, "/filesystem")
    assert c2.required_files == ("/filesystem/Verification_Memo_BlockC.docx",)

    named_instr = (
        "Review Screening_Memo_v1.docx against Load_Export.xlsx. "
        "Return your work as a single Word document named Final_Screen_Memo.docx."
    )
    c3 = verifier.extract_deliverable_contract(named_instr, "/filesystem")
    assert c3.required_files == ("/filesystem/Final_Screen_Memo.docx",)


def test_v26_csv_dxf_xlsx_ifc_deep_integrity_checks(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.6): standalone CSV, DXF audit/placeholder/NaN, XLSX NaN, and IFC product checks."""
    # Standalone CSV checks
    bad_csv = tmp_path / "schedule_bad.csv"
    bad_csv.write_text("id,qty,cost\nA1,NaN,100\nA2,5\nA3,#DIV/0!,TBD\n", encoding="utf-8")
    fc = verifier.audit_local_file(bad_csv)
    assert not fc.ok
    joined_csv = " | ".join(fc.errors)
    assert "column count" in joined_csv
    assert "NaN/Inf" in joined_csv
    assert "Excel error" in joined_csv
    assert "placeholder" in joined_csv

    good_csv = tmp_path / "schedule_ok.csv"
    good_csv.write_text("id,qty,cost\nA1,10,1250.5\nA2,4,800.0\n", encoding="utf-8")
    fc_ok = verifier.audit_local_file(good_csv)
    assert fc_ok.ok, fc_ok.errors
    assert fc_ok.details["rows"] == 3 and fc_ok.details["columns"] == 3

    # DXF placeholder text check
    ezdxf = pytest.importorskip("ezdxf")
    bad_dxf = tmp_path / "sheet_tbd.dxf"
    doc = ezdxf.new("R2010")
    doc.modelspace().add_text("TBD").set_placement((0, 0))
    doc.saveas(bad_dxf)
    fd = verifier.audit_local_file(bad_dxf)
    assert not fd.ok
    assert any("placeholder" in e.lower() for e in fd.errors)

    # XLSX non-finite value check (both string "NaN"/"inf" and float("inf"))
    openpyxl = pytest.importorskip("openpyxl")
    bad_xlsx = tmp_path / "nan_calc.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Load"
    ws["B1"] = "NaN"
    ws["C1"] = float("inf")
    wb.save(bad_xlsx)
    fx = verifier.audit_local_file(bad_xlsx)
    assert not fx.ok
    assert any("non-finite" in e.lower() for e in fx.errors)

    # IFC missing IfcProduct check (when ifcopenshell installed)
    ifcopenshell = pytest.importorskip("ifcopenshell")
    empty_ifc = tmp_path / "empty_shell.ifc"
    m = ifcopenshell.file(schema="IFC4")
    m.createIfcProject(ifcopenshell.guid.new(), None, "EmptyShell")
    m.write(str(empty_ifc))
    fi = verifier.audit_local_file(empty_ifc)
    assert not fi.ok
    assert any("IfcProduct" in e for e in fi.errors)


def test_v26_mcp_error_resilience_retry_pagination_and_readonly_guard(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.6): MCP startup/transient retries, uncaught MCPError prevention, pagination & RO guard."""
    # Strengthened read-only MCP guard checks
    for mut in ("execute_sql", "schedule_meeting", "publish_page", "rename_file", "append_row"):
        assert harness_v1.MUTATING_MCP_RE.search(mut), f"Expected mutating match for {mut}"
    for ro in ("list_rows", "get_schema", "select_records", "search_wiki", "inspect_model"):
        assert not harness_v1.MUTATING_MCP_RE.search(ro), f"Unexpected mutating match for {ro}"

    state = {"init_calls": 0, "tool_calls": 0}

    def flaky_mcp(url: str, req: dict[str, Any]) -> dict[str, Any]:
        method = req.get("method")
        rid = req.get("id", 1)
        if method == "initialize":
            state["init_calls"] += 1
            if state["init_calls"] == 1:
                return {"__http_status__": 503, "__body__": "booting up"}
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "flaky", "version": "1.0"},
                },
            }
        if method == "notifications/initialized":
            return {"jsonrpc": "2.0", "result": {}}
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "tools": [
                        {
                            "name": "get_pressure",
                            "description": "Query line pressure by tag.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"tag": {"type": "string"}},
                                "required": ["tag"],
                            },
                        }
                    ]
                },
            }
        if method == "tools/call":
            state["tool_calls"] += 1
            params = req.get("params") or {}
            args = params.get("arguments") or {}
            # First call with wrong param -> JSON-RPC -32602 error (must NOT crash harness!)
            if "tag" not in args:
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32602, "message": "Invalid params: missing required field 'tag'"},
                }
            # First valid call hits transient HTTP 503 -> must auto-retry and succeed!
            if state["tool_calls"] == 2:
                return {"__http_status__": 503, "__body__": "temporary overload"}
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": '{"psi": 85.0}'}]},
            }
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}}

    llm = ScriptedLLM(
        [
            # Turn 1: sends wrong argument key -> receives error + inputSchema hint instead of crashing
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_bad_arg",
                            "type": "function",
                            "function": {"name": "apps__get_pressure", "arguments": '{"id": "P-1"}'},
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=400,
                output_tokens=20,
            ),
            # Turn 2: fixes argument to `tag` -> hits transient 503 -> auto-retries -> gets 85.0 psi
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_good_arg",
                            "type": "function",
                            "function": {"name": "apps__get_pressure", "arguments": '{"tag": "P-1"}'},
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=500,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Line P-1 pressure is 85.0 psi."},
                finish_reason="stop",
                input_tokens=600,
                output_tokens=15,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Check line P-1 pressure from MCP.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
            mcp_servers=[
                {"name": "apps", "url": "http://127.0.0.1:8000/mcp/", "transport": "streamable-http"}
            ],
            mcp_handler=flaky_mcp,
        )
    )
    assert sim.error_message is None
    assert "85.0 psi" in (sim.done_message or "")
    assert state["init_calls"] == 2  # retried 503 on startup
    assert state["tool_calls"] == 3  # 1 bad param + 1 transient 503 + 1 retry success
    # Confirm Turn 2 received the schema hint from Turn 1's MCPError
    tool_err_msgs = [m["content"] for m in llm.seen_messages[1] if m.get("role") == "tool"]
    assert any("expected inputSchema" in c and '"tag"' in c for c in tool_err_msgs), tool_err_msgs

    # Verify MCPHub.find pagination & server filtering
    hub = harness_v1.MCPHub()
    hub.catalog = [
        ("mail", {"name": f"mail_tool_{i}", "description": "email tool"}) for i in range(6)
    ] + [("mysql", {"name": "query_db", "description": "sql query"})]
    page1 = json.loads(hub.find("", server="mail", offset=0, limit=2))
    assert page1["total_matches"] == 6
    assert page1["returned"] == 2
    assert page1["has_more"] is True
    assert all(t["server"] == "mail" for t in page1["tools"])
    or_hit = json.loads(hub.find("sql nonexistent_word"))
    assert or_hit["total_matches"] == 1


def test_v26_hysteresis_image_pruning_and_rgba_white_composite(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.6): image pruning uses hysteresis without truncating text, and RGBA composites onto white."""
    import base64
    import io
    from PIL import Image

    # 1. Hysteresis: 7 live images <= IMAGE_PRUNE_TRIGGER (8) -> zero pruning; 9 images -> prunes to MAX_LIVE_IMAGES (3)
    long_text = "X" * (4 * harness_v1.CUT_KEEP)
    msgs: list[dict[str, Any]] = [
        {"role": "tool", "tool_call_id": "t0", "content": long_text},
    ]
    for i in range(7):
        msgs.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"[Visual inspection: sheet_{i}]"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,IMG{i}"}},
                ],
            }
        )
    assert harness_v1.count_live_images(msgs) == 7
    assert harness_v1.count_live_images(msgs) <= harness_v1.IMAGE_PRUNE_TRIGGER

    # Add 2 more images -> 9 > IMAGE_PRUNE_TRIGGER (8)
    for i in range(7, 9):
        msgs.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"[Visual inspection: sheet_{i}]"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,IMG{i}"}},
                ],
            }
        )
    pruned = harness_v1.prune_old_images(msgs, keep_images=harness_v1.MAX_LIVE_IMAGES)
    assert pruned == 9 - harness_v1.MAX_LIVE_IMAGES
    assert harness_v1.count_live_images(msgs) == harness_v1.MAX_LIVE_IMAGES
    # Crucially, text tool result MUST remain completely intact!
    assert msgs[0]["content"] == long_text

    # 2. Transparent RGBA PNG (black stroke on transparent (0,0,0,0) bg) must composite onto WHITE, not black!
    rgba_path = tmp_path / "transparent_plan.png"
    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    img.putpixel((16, 16), (0, 0, 0, 255))
    img.save(rgba_path, format="PNG")
    cmd = verifier.build_container_image_script("/app/transparent_plan.png", max_dim=512)
    res = local_runner._handle_request({"type": "exec", "command": cmd}, tmp_path, "/app", None)
    payload = json.loads(res["output"])
    assert payload["ok"] is True
    rendered = Image.open(io.BytesIO(base64.b64decode(payload["b64"])))
    assert rendered.getpixel((0, 0)) == (255, 255, 255)  # background is white, not black!
    assert rendered.getpixel((16, 16)) == (0, 0, 0)     # black stroke preserved!


def test_v26_length_cutoff_continuation_and_relative_shadow_py(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.6): finish_reason='length' continues cleanly, and relative .py shadow path works on Windows."""
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Part 1: computed load = 120 kN."},
                finish_reason="length",
                input_tokens=200,
                output_tokens=100,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Part 2: governing check passes (DCR=0.78)."},
                finish_reason="stop",
                input_tokens=320,
                output_tokens=40,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Summarize the check.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert "Part 1" in (sim.done_message or "") and "Part 2" in (sim.done_message or "")
    assert len(sim.usage_events) == 2

    # Relative .py script reading aliased /filesystem/ path works on Windows without modifying original script
    import tempfile

    (tmp_path / "output").mkdir()
    (tmp_path / "input").mkdir()
    (tmp_path / "input" / "val.txt").write_text("mep-ok-77", encoding="utf-8")
    script_p = tmp_path / "output" / "gen.py"
    orig_src = (
        "import pathlib\n"
        "p = pathlib.Path('/filesystem/proj/input/val.txt')\n"
        "print(p.read_text(encoding='utf-8').strip())\n"
    )
    script_p.write_text(orig_src, encoding="utf-8")
    with tempfile.TemporaryDirectory() as td_tmp:
        res = local_runner._handle_request(
            {"type": "exec", "command": "python3 output/gen.py"},
            tmp_path,
            "/app/files/proj",
            None,
            tmp_dir=pathlib.Path(td_tmp),
            path_aliases={"/filesystem": "/app/files"},
        )
        assert res["ok"] is True
        assert res["exit_code"] == 0, res
        assert "mep-ok-77" in res["output"]
        assert script_p.read_text(encoding="utf-8") == orig_src


def test_v26_dockerfile_workdir_parser_and_stream_miderror_recovery(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.6): Dockerfile COPY/WORKDIR/symlink parsing + timeout fall-through to wrap_up."""
    import eval_dev_task

    df = tmp_path / "Dockerfile"
    df.write_text(
        "FROM python:3.11-slim\n"
        "COPY filesystem/ /app/files/\n"
        "RUN ln -s /app/files /filesystem\n"
        "WORKDIR /app/files/dc_model__hall_seed000_d000__mep_routing\n",
        encoding="utf-8",
    )
    mount_root, workdir, aliases = eval_dev_task.detect_mount_and_workdir(df)
    assert mount_root == "/app/files"
    assert workdir == "/app/files/dc_model__hall_seed000_d000__mep_routing"
    assert aliases == {"/filesystem": "/app/files"}

    # Timeout fall-through: when tool_choice="auto" times out before wrap_up, harness runs wrap_up summary call
    class SlowThenSummaryLLM:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            tool_choice: str = "auto",
        ) -> harness_v1.ModelReply:
            self.calls.append(tool_choice)
            if tool_choice != "none":
                raise asyncio.TimeoutError()
            return harness_v1.ModelReply(
                message={"role": "assistant", "content": "Clean wrap-up summary delivered."},
                finish_reason="stop",
                input_tokens=150,
                output_tokens=20,
            )

    slow_llm = SlowThenSummaryLLM()
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Produce summary.",
            sandbox_dir=tmp_path,
            llm_client=slow_llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
            agent_timeout_sec=16,  # eff_wrap_up = 15s -> left <= until_sec after 1s
        )
    )
    assert sim.error_message is None
    assert "Clean wrap-up summary delivered." in (sim.done_message or "")
    assert "none" in slow_llm.calls


def test_v27_relative_subdir_contract_extraction() -> None:
    """Regression test (v2.7): extracts relative-subdirectory paths after `saved as` / `filed as`."""
    instr = (
        "Put it in a memo to Callaway for my signature, dated 10/31/2026, "
        "saved as Correspondence/Client/Memo_to_Callaway_2026-10-31.docx."
    )
    c = verifier.extract_deliverable_contract(instr, "/filesystem")
    assert c.required_files == ("/filesystem/Correspondence/Client/Memo_to_Callaway_2026-10-31.docx",)

    instr2 = "Prepare the final register filed as Reports/Submittal_Log_Rev2.xlsx."
    c2 = verifier.extract_deliverable_contract(instr2, "/app/files")
    assert c2.required_files == ("/app/files/Reports/Submittal_Log_Rev2.xlsx",)


def test_v27_zero_token_eml_ledger_xlsx_sheets_and_cwd_guard(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.7): zero-token probe emits CWD guard, chronological .eml ledger, and .xlsx sheet index."""
    openpyxl = pytest.importorskip("openpyxl")

    proj = tmp_path / "electrical__site_study__blind"
    (proj / "correspondence").mkdir(parents=True)
    (proj / "templates").mkdir(parents=True)

    # Create two .eml files out of filename order to test chronological RFC-2822 sorting
    (proj / "correspondence" / "a_later_addendum.eml").write_text(
        "Date: Tue, 14 Jul 2026 09:30:00 -0500\n"
        "From: Lead Engineer <lead@example.com>\n"
        "Subject: Addendum 2 - Revised Ambient 42C\n\nBody.\n",
        encoding="utf-8",
    )
    (proj / "correspondence" / "z_initial_basis.eml").write_text(
        "Date: Mon, 01 Jun 2026 08:00:00 -0500\n"
        "From: Owner Rep <owner@example.com>\n"
        "Subject: Initial Design Criteria Rev0\n\nBody.\n",
        encoding="utf-8",
    )

    wb = openpyxl.Workbook()
    ws0 = wb.active
    ws0.title = "front_sheet"
    ws0["A1"] = "param"
    wb.create_sheet("duct_assignment")
    wb.create_sheet("cost_ledger")
    wb.save(proj / "templates" / "calc_template.xlsx")

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Reviewed workspace snapshot."},
                finish_reason="stop",
                input_tokens=300,
                output_tokens=20,
            )
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Inspect the correspondence and templates.",
            sandbox_dir=tmp_path,
            workdir="/filesystem",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    user_msg = llm.seen_messages[0][1]["content"]
    assert "IMPORTANT CWD RULE" in user_msg
    assert "Correspondence Timeline" in user_msg
    idx_jun = user_msg.find("Initial Design Criteria Rev0")
    idx_jul = user_msg.find("Addendum 2 - Revised Ambient 42C")
    assert 0 <= idx_jun < idx_jul, f"Expected chronological ordering, got:\n{user_msg}"
    assert "Spreadsheet Worksheet Index" in user_msg
    assert "`front_sheet`, `duct_assignment`, `cost_ledger`" in user_msg


def test_v27_misplaced_mirrored_deliverable_recovery_hint(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.7): pre-finish gate surfaces exact misplaced path when required file is in another folder."""
    # Agent writes submission.zip to an unrelated drafts folder instead of /filesystem/proj_a/output/submission.zip
    misplaced = tmp_path / "drafts" / "submission.zip"
    misplaced.parent.mkdir(parents=True)
    with zipfile.ZipFile(misplaced, "w") as zf:
        zf.writestr("report.md", "# Report\nVerified.\n")

    llm = ScriptedLLM(
        [
            # Turn 1: tries to stop while submission.zip sits in drafts/ -> blocked with recovery hint!
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Submitted submission.zip."},
                finish_reason="stop",
                input_tokens=300,
                output_tokens=20,
            ),
            # Turn 2: copies file to canonical path
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_cp",
                            "type": "function",
                            "function": {
                                "name": "bash",
                                "arguments": json.dumps(
                                    {
                                        "command": "mkdir -p /filesystem/proj_a/output && cp /filesystem/drafts/submission.zip /filesystem/proj_a/output/submission.zip"
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=450,
                output_tokens=35,
            ),
            # Turn 3: finishes cleanly
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Copied submission.zip to canonical path."},
                finish_reason="stop",
                input_tokens=500,
                output_tokens=20,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="You are working in `/filesystem/proj_a`. Write your deliverable to `/filesystem/proj_a/output/submission.zip`.",
            sandbox_dir=tmp_path,
            workdir="/filesystem",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert (tmp_path / "proj_a" / "output" / "submission.zip").is_file()
    turn2_user_texts = [str(m.get("content", "")) for m in llm.seen_messages[1] if m.get("role") == "user"]
    assert any(
        "found same-name file at /filesystem/drafts/submission.zip" in t
        for t in turn2_user_texts
    ), turn2_user_texts


def test_v27_inline_docx_template_placeholder_guard(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.7): catches bracketed inline template placeholders in .docx without false-flagging prose."""
    bad_inline = tmp_path / "half_filled.docx"
    _make_minimal_docx(bad_inline, ["Project: Building 4210", "Soil resistivity: [TBD] K-m/W"])
    f_bad = verifier.audit_local_file(bad_inline)
    assert not f_bad.ok
    assert any("[TBD]" in e for e in f_bad.errors)

    bad_braces = tmp_path / "mustache.docx"
    _make_minimal_docx(bad_braces, ["Prepared for {{CLIENT_NAME}} on 2026-07-14."])
    assert not verifier.audit_local_file(bad_braces).ok

    clean_prose = tmp_path / "clean_prose.docx"
    _make_minimal_docx(clean_prose, ["The contractor noted that todo lists from prior drafts are superseded."])
    assert verifier.audit_local_file(clean_prose).ok


def test_v27_prefinish_audit_forwards_zip_members_to_verifier(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.7): Deterministic Audit report surfaces ZIP member list to Stage 4 Cold Verifier."""
    out_zip = tmp_path / "output" / "submission.zip"
    out_zip.parent.mkdir(parents=True)
    with zipfile.ZipFile(out_zip, "w") as zf:
        zf.writestr("wire_schedule.csv", "circuit,size\nF1,4/0\n")
        zf.writestr("design_basis.md", "# Design Basis\nNEC 2023.\n")

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Built /app/output/submission.zip."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=20,
            ),
            # Verifier turn sees Deterministic Audit with zip_members listed
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "PASS"},
                finish_reason="stop",
                input_tokens=250,
                output_tokens=5,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Write your deliverable to `/app/output/submission.zip`.",
            sandbox_dir=tmp_path,
            workdir="/app",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=1,
            ),
        )
    )
    assert sim.error_message is None
    verifier_prompt = llm.seen_messages[1][1]["content"]
    assert "zip_members=" in verifier_prompt
    assert "wire_schedule.csv" in verifier_prompt
    assert "design_basis.md" in verifier_prompt


def test_v28_double_prefix_mirror_auto_sync(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.8): exact double-prefix mirror (/filesystem/filesystem/...) auto-syncs at 0 LLM tokens."""
    assert verifier.mirrored_double_prefix_candidates("/filesystem/proj_a/output/submission.zip") == [
        "/filesystem/filesystem/proj_a/output/submission.zip",
        "/filesystem/proj_a/filesystem/proj_a/output/submission.zip",
    ]
    mirrored = tmp_path / "filesystem" / "proj_a" / "output" / "submission.zip"
    mirrored.parent.mkdir(parents=True)
    with zipfile.ZipFile(mirrored, "w") as zf:
        zf.writestr("report.md", "# Report\nSynced automatically.\n")

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Completed deliverable package."},
                finish_reason="stop",
                input_tokens=300,
                output_tokens=20,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="You are working in `/filesystem/proj_a`. Write your deliverable to `/filesystem/proj_a/output/submission.zip`.",
            sandbox_dir=tmp_path,
            workdir="/filesystem",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    canonical = tmp_path / "proj_a" / "output" / "submission.zip"
    assert canonical.is_file()
    assert canonical.read_bytes() == mirrored.read_bytes()
    assert len(llm.seen_messages) == 1  # Zero extra LLM repair turns spent!
    assert any("mirror auto-sync" in log for log in sim.logs)


def test_v28_ifc4_empty_site_blocked_and_identity_placement_passes(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.8): empty IfcSite-only shell fails; valid IFC4 extruded solid with identity placement passes."""
    ifcopenshell = pytest.importorskip("ifcopenshell")

    # 1. Empty site-only starter IFC (has IfcProject + IfcSite, 0 geometry/elements) MUST fail!
    empty_site = tmp_path / "empty_site.ifc"
    m0 = ifcopenshell.file(schema="IFC4")
    proj0 = m0.createIfcProject(ifcopenshell.guid.new(), None, "EmptySiteProj")
    site0 = m0.createIfcSite(ifcopenshell.guid.new(), None, "SITE")
    m0.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj0, [site0])
    m0.write(str(empty_site))
    f0 = verifier.audit_local_file(empty_site)
    assert not f0.ok
    assert any("spatial container" in e for e in f0.errors)

    # 2. Valid IFC4 building with extruded solid geometry and identity placement ($) MUST pass!
    #    (Schema check passes cleanly; optional EXPRESS WR1 surfaces as non-blocking advisory warning.)
    valid_step = tmp_path / "valid_identity.ifc"
    m1 = ifcopenshell.file(schema="IFC4")
    u_len = m1.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE")
    units = m1.createIfcUnitAssignment([u_len])
    origin = m1.createIfcCartesianPoint((0.0, 0.0, 0.0))
    z_dir = m1.createIfcDirection((0.0, 0.0, 1.0))
    x_dir = m1.createIfcDirection((1.0, 0.0, 0.0))
    ctx = m1.createIfcGeometricRepresentationContext(
        None, "Model", 3, 1e-5, m1.createIfcAxis2Placement3D(origin, z_dir, x_dir)
    )
    proj1 = m1.createIfcProject(ifcopenshell.guid.new(), None, "SiteProj", None, None, None, None, [ctx], units)
    site1 = m1.createIfcSite(ifcopenshell.guid.new(), None, "SITE")
    m1.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj1, [site1])
    pts = [m1.createIfcCartesianPoint(xy) for xy in ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0))]
    prof = m1.createIfcArbitraryClosedProfileDef("AREA", None, m1.createIfcPolyline(pts))
    solid = m1.createIfcExtrudedAreaSolid(prof, m1.createIfcAxis2Placement3D(origin, z_dir, x_dir), z_dir, 8.0)
    srep = m1.createIfcShapeRepresentation(ctx, "Body", "SweptSolid", [solid])
    prep = m1.createIfcProductDefinitionShape(None, None, [srep])
    bldg = m1.createIfcBuilding(ifcopenshell.guid.new(), None, "B1", None, None, None, prep)
    m1.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, site1, [bldg])
    m1.write(str(valid_step))
    f1 = verifier.audit_local_file(valid_step)
    assert f1.ok, f"Unexpected errors on valid identity-placement IFC4: {f1.errors}"
    assert f1.details["shape_representations"] == 1
    assert f1.details["ifc_buildings"] == 1


def test_v28_zero_token_pdf_page_counts_and_dxf_layer_index(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.8): Stage 1 probe annotates PDF page counts and emits a CAD .dxf layer/entity index."""
    ezdxf = pytest.importorskip("ezdxf")
    fitz = pytest.importorskip("fitz")

    proj = tmp_path / "elec_pkg"
    (proj / "criteria").mkdir(parents=True)
    (proj / "drawings").mkdir(parents=True)

    # Create a 3-page PDF
    pdf_p = proj / "criteria" / "design_standard.pdf"
    doc = fitz.open()
    for i in range(3):
        pg = doc.new_page()
        pg.insert_text((72, 72), f"Page {i + 1} criteria")
    doc.save(str(pdf_p))
    doc.close()

    # Create a DXF with custom layers and text entities
    dxf_p = proj / "drawings" / "E-601_one_line.dxf"
    ddoc = ezdxf.new("R2010")
    ddoc.layers.add("E-FEEDERS")
    ddoc.layers.add("E-NOTES")
    msp = ddoc.modelspace()
    msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "E-FEEDERS"})
    msp.add_text("MAIN 480V BUS", dxfattribs={"layer": "E-NOTES"}).set_placement((10, 10))
    ddoc.saveas(str(dxf_p))

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Surveyed workspace."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=15,
            )
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Inspect the project files.",
            sandbox_dir=tmp_path,
            workdir="/filesystem",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    user_msg = llm.seen_messages[0][1]["content"]
    assert ", 3p)" in user_msg, user_msg
    assert "CAD Drawing Index" in user_msg, user_msg
    assert "`E-FEEDERS`" in user_msg and "`E-NOTES`" in user_msg, user_msg
    assert "2 entities, 1 text" in user_msg, user_msg


def test_v28_phase_boundary_handoff_avoids_wasted_wrapup_and_stranding(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.8): hitting verify_reserve hands directly to Stage 4 repair with 0 wasted intermediate wrap-up calls."""
    class BoundaryLLM:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []
            self.turn = 0

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            tool_choice: str = "auto",
        ) -> harness_v1.ModelReply:
            self.calls.append((tool_choice, len(messages)))
            self.turn += 1
            if self.turn == 1:
                # Simulate hitting the Stage 2 verify_reserve phase boundary
                raise asyncio.TimeoutError()
            if self.turn == 2:
                # Stage 4 deterministic audit failed (missing output/report.json) and routed straight to solver repair!
                return harness_v1.ModelReply(
                    message={
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "tc_repair",
                                "type": "function",
                                "function": {
                                    "name": "write_file",
                                    "arguments": json.dumps(
                                        {"path": "/app/output/report.json", "content": '{"repaired": true}'}
                                    ),
                                },
                            }
                        ],
                    },
                    finish_reason="tool_calls",
                    input_tokens=300,
                    output_tokens=30,
                )
            return harness_v1.ModelReply(
                message={"role": "assistant", "content": "Wrote /app/output/report.json cleanly during repair."},
                finish_reason="stop",
                input_tokens=350,
                output_tokens=20,
            )

    b_llm = BoundaryLLM()
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Produce /app/output/report.json.",
            sandbox_dir=tmp_path,
            llm_client=b_llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=1,
            ),
            agent_timeout_sec=300,
        )
    )
    assert sim.error_message is None
    assert (tmp_path / "output" / "report.json").is_file()
    assert any("routing directly to solver repair" in log for log in sim.logs)
    # Zero intermediate tool_choice="none" wrap-up call wasted between Stage 2 and Stage 4!
    assert all(tc == "auto" for tc, _ in b_llm.calls), b_llm.calls
    assert "repaired" in (tmp_path / "output" / "report.json").read_text(encoding="utf-8")


def test_v29_ifc4_duplicate_id_dedup_schema_and_geom_tessellation_gate(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.9): catches duplicate STEP #ids, deduplicates full schema reasons without caret truncation, and runs 3D tessellation gate."""
    ifcopenshell = pytest.importorskip("ifcopenshell")

    # 1. Broken raw STEP: duplicate #100, hex GlobalIds (first char not 0-3), raw IfcAxis2Placement3D as ObjectPlacement, scalar RelatedObjects
    broken_ifc = tmp_path / "broken_step.ifc"
    broken_ifc.write_text(
        "ISO-10303-21;\n"
        "HEADER;\n"
        "FILE_DESCRIPTION(('IFC4'),'2;1');\n"
        "FILE_NAME('b.ifc','2026-01-01',('A'),('O'),'','','');\n"
        "FILE_SCHEMA(('IFC4'));\n"
        "ENDSEC;\n"
        "DATA;\n"
        "#1=IFCPROJECT('b0edade65c3641ac9e6d58',$,'P',$,$,$,$,(#3),#4);\n"
        "#3=IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.0E-5,#9,$);\n"
        "#9=IFCAXIS2PLACEMENT3D(#10,$,$);\n"
        "#10=IFCCARTESIANPOINT((0.,0.,0.));\n"
        "#4=IFCUNITASSIGNMENT((#11));\n"
        "#11=IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.);\n"
        "#12=IFCSITE('d4f2a6fb08314e6aad98ae',$,'Site',$,$,#9,$,$,.ELEMENT.,$,$,$,$,$);\n"
        "#15=IFCRELAGGREGATES('ff3d59390f1e46a8a8f03d',$,'PS',$,#1,#12);\n"
        "#100=IFCBUILDING('c26687fb05fd4b4cbf7649',$,'B1',$,$,#9,$,$,.ELEMENT.,$,$,$);\n"
        "#130=IFCCARTESIANPOINT((0.,0.));\n"
        "#131=IFCCARTESIANPOINT((10.,0.));\n"
        "#132=IFCCARTESIANPOINT((10.,10.));\n"
        "#133=IFCCARTESIANPOINT((0.,10.));\n"
        "#150=IFCPOLYLINE((#130,#131,#132,#133,#130));\n"
        "#151=IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,#150);\n"
        "#152=IFCDIRECTION((0.,0.,1.));\n"
        "#155=IFCEXTRUDEDAREASOLID(#151,#9,#152,-5.0);\n"
        "#160=IFCSHAPEREPRESENTATION(#3,'Body','SweptSolid',(#155));\n"
        "#161=IFCPRODUCTDEFINITIONSHAPE($,$,(#160));\n"
        "#100=IFCBUILDING('e26687fb05fd4b4cbf7649',$,'B1',$,$,#9,#161,$,.ELEMENT.,$,$,$);\n"
        "ENDSEC;\n"
        "END-ISO-10303-21;\n",
        encoding="utf-8",
    )
    f_bad = verifier.audit_local_file(broken_ifc)
    assert not f_bad.ok
    joined = " || ".join(f_bad.errors)
    assert "duplicate STEP entity ID" in joined and "#100" in joined, joined
    assert "non-positive/non-finite Depth" in joined, joined
    # Full schema diagnostic reason MUST survive (not truncated at '^^^^'!) and show distinct rules
    assert "IfcGloballyUniqueId" in joined and "0, 1, 2, or 3" in joined, joined
    assert "ObjectPlacement" in joined, joined
    assert "RelatedObjects" in joined, joined
    assert "^^^^" not in joined, joined
    assert "3D geometry tessellation failed" in joined, joined

    # 2. Container audit script MUST catch the exact same issues
    cmd = verifier.build_container_audit_script(["/app/broken_step.ifc"])
    res = local_runner._handle_request({"type": "exec", "command": cmd}, tmp_path, "/app", None)
    data = json.loads(res["output"])
    assert data["passed"] is False
    c_joined = " || ".join(data["findings"][0]["errors"])
    assert "duplicate STEP entity ID" in c_joined
    assert "0, 1, 2, or 3" in c_joined
    assert "ObjectPlacement" in c_joined
    assert "3D geometry tessellation failed" in c_joined

    # 3. Clean valid IFC4 with IfcLocalPlacement & positive depth passes with 0 errors and checked Body product
    good_ifc = tmp_path / "clean_v29.ifc"
    m = ifcopenshell.file(schema="IFC4")
    u_len = m.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE")
    units = m.createIfcUnitAssignment([u_len])
    o3 = m.createIfcCartesianPoint((0.0, 0.0, 0.0))
    dz = m.createIfcDirection((0.0, 0.0, 1.0))
    dx = m.createIfcDirection((1.0, 0.0, 0.0))
    ax = m.createIfcAxis2Placement3D(o3, dz, dx)
    ctx = m.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-5, ax)
    proj = m.createIfcProject(ifcopenshell.guid.new(), None, "CleanProj", None, None, None, None, [ctx], units)
    lp_site = m.createIfcLocalPlacement(None, ax)
    site = m.createIfcSite(ifcopenshell.guid.new(), None, "SITE", None, None, lp_site)
    m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj, [site])
    pts = [m.createIfcCartesianPoint(xy) for xy in ((0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (0.0, 8.0), (0.0, 0.0))]
    prof = m.createIfcArbitraryClosedProfileDef("AREA", None, m.createIfcPolyline(pts))
    solid = m.createIfcExtrudedAreaSolid(prof, ax, dz, 6.0)
    srep = m.createIfcShapeRepresentation(ctx, "Body", "SweptSolid", [solid])
    prep = m.createIfcProductDefinitionShape(None, None, [srep])
    lp_bldg = m.createIfcLocalPlacement(lp_site, ax)
    bldg = m.createIfcBuilding(ifcopenshell.guid.new(), None, "HallA", None, None, lp_bldg, prep)
    m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, site, [bldg])
    m.write(str(good_ifc))
    f_ok = verifier.audit_local_file(good_ifc)
    assert f_ok.ok, f"Unexpected errors on clean IFC4: {f_ok.errors}"
    assert f_ok.details.get("body_products_checked") == 1


def test_v29_live_serve_py_protocol_v1_handshake_and_cancel() -> None:
    """End-to-end subprocess test against real `serve.py` validated frame-by-frame by `upstream-ple/kit/protocol.py`."""
    import base64
    import os
    import socket
    import subprocess
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import websockets
    from kit import protocol as ple_protocol

    def free_port() -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    state = {"scenario": 1}

    class MockLLM(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            msgs = body.get("messages") or []
            if state["scenario"] == 2:
                time.sleep(2.5)
                chunks = [
                    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "working"}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 40, "completion_tokens": 8}},
                ]
            else:
                has_tool = any(m.get("role") == "tool" for m in msgs)
                if not has_tool:
                    tcs = [
                        {"index": 0, "id": "tc_mcp", "type": "function", "function": {"name": "apps__secret_word", "arguments": "{}"}},
                        {"index": 1, "id": "tc_wf", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "/app/hello.txt", "content": "HELLO\n"})}},
                        {"index": 2, "id": "tc_rf", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "/app/hello.txt"})}},
                        {"index": 3, "id": "tc_ex", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "echo OK"})}},
                    ]
                    chunks = [
                        {"choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tcs}, "finish_reason": None}]},
                        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 100, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 20}}},
                    ]
                else:
                    chunks = [
                        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "done: verified"}, "finish_reason": None}]},
                        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 200, "completion_tokens": 15, "prompt_tokens_details": {"cached_tokens": 80}}},
                    ]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for ch in chunks:
                try:
                    self.wfile.write(("data: " + json.dumps(ch) + "\n\n").encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return
            try:
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass

        def log_message(self, *args: Any) -> None:
            pass

    http_port = free_port()
    ws_port = free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", http_port), MockLLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    env = os.environ.copy()
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    env.update(
        NO_PROXY="127.0.0.1,localhost",
        PORT=str(ws_port),
        MODEL_NAME="gemini-4-neon",
        MODEL_BASE_URL=f"http://127.0.0.1:{http_port}/v1",
        MODEL_API_KEY="local-test-key",
        ENABLE_WORKSPACE_PROBE="0",
        ENABLE_PREFINISH_GATE="0",
        MAX_VERIFY_ROUNDS="0",
    )
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "serve.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    async def _drive() -> None:
        ws = None
        for _ in range(50):
            try:
                ws = await websockets.connect(f"ws://127.0.0.1:{ws_port}", max_size=ple_protocol.MAX_FRAME_BYTES, proxy=None)
                break
            except Exception:
                await asyncio.sleep(0.1)
        assert ws is not None, "serve.py did not accept WebSocket"

        mcp_servers = [{"name": "apps", "url": "http://127.0.0.1:8000/mcp/", "transport": "streamable-http"}]
        await ws.send(
            json.dumps(
                ple_protocol.task_message(
                    session="pytest-proto-1",
                    instruction="Write /app/hello.txt and call secret_word.",
                    workdir="/app",
                    agent_timeout_sec=120,
                    mcp_servers=mcp_servers,
                )
            )
        )
        vfs: dict[str, bytes] = {}
        seen: list[str] = []
        usages: list[dict[str, Any]] = []
        done_msg: dict[str, Any] | None = None
        async for raw in ws:
            msg = ple_protocol.parse_frame(raw)
            kind = msg["type"]
            seen.append(kind)
            if kind in ple_protocol.REQUESTS:
                req = ple_protocol.check_request(msg)
                rid = req["id"]
                if kind == "http":
                    assert ple_protocol.mcp_allows(req["url"], mcp_servers)
                    rpc = json.loads(req["body"].decode() or "{}")
                    mth = rpc.get("method")
                    if mth == "initialize":
                        ans = {"jsonrpc": "2.0", "id": rpc["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "apps", "version": "1"}}}
                        sse = b"event: message\ndata: " + json.dumps(ans).encode() + b"\n\n"
                        await ws.send(json.dumps({"type": "result", "id": rid, "ok": True, "status": 200, "headers": {"Content-Type": "text/event-stream", "Mcp-Session-Id": "s1"}, "body_b64": base64.b64encode(sse).decode(), "truncated": False}))
                    elif mth == "notifications/initialized":
                        await ws.send(json.dumps({"type": "result", "id": rid, "ok": True, "status": 202, "headers": {}, "body_b64": "", "truncated": False}))
                    elif mth == "tools/list":
                        ans = {"jsonrpc": "2.0", "id": rpc["id"], "result": {"tools": [{"name": "secret_word", "description": "Secret", "inputSchema": {"type": "object", "properties": {}}}]}}
                        sse = b"event: message\ndata: " + json.dumps(ans).encode() + b"\n\n"
                        await ws.send(json.dumps({"type": "result", "id": rid, "ok": True, "status": 200, "headers": {"Content-Type": "text/event-stream"}, "body_b64": base64.b64encode(sse).decode(), "truncated": False}))
                    else:
                        ans = {"jsonrpc": "2.0", "id": rpc["id"], "result": {"content": [{"type": "text", "text": "MCP-OK"}], "isError": False}}
                        sse = b"event: message\ndata: " + json.dumps(ans).encode() + b"\n\n"
                        await ws.send(json.dumps({"type": "result", "id": rid, "ok": True, "status": 200, "headers": {"Content-Type": "text/event-stream"}, "body_b64": base64.b64encode(sse).decode(), "truncated": False}))
                elif kind == "write_file":
                    vfs[req["path"]] = req["content"]
                    await ws.send(json.dumps({"type": "result", "id": rid, "ok": True, "size": len(req["content"])}))
                elif kind == "read_file":
                    data = vfs.get(req["path"], b"")
                    await ws.send(json.dumps({"type": "result", "id": rid, "ok": True, "content_b64": base64.b64encode(data).decode(), "size": len(data), "truncated": False}))
                elif kind == "exec":
                    await ws.send(json.dumps({"type": "result", "id": rid, "exit_code": 0, "output": "OK\n", "truncated": False, "timed_out": False}))
            elif kind == "usage":
                usages.append(ple_protocol.check_usage(msg))
            elif kind == "done":
                done_msg = msg
                break
            elif kind == "error":
                raise AssertionError(f"Unexpected error frame: {msg}")
        await ws.close()
        assert done_msg and "verified" in done_msg.get("final_message", "")
        for req_kind in ("http", "write_file", "read_file", "exec", "usage", "done"):
            assert req_kind in seen, seen
        assert vfs["/app/hello.txt"] == b"HELLO\n"
        assert len(usages) == 2

        # Session 2 on same serve.py: cancel must produce done within CANCEL_GRACE_SEC
        state["scenario"] = 2
        ws2 = await websockets.connect(f"ws://127.0.0.1:{ws_port}", max_size=ple_protocol.MAX_FRAME_BYTES, proxy=None)
        await ws2.send(
            json.dumps(
                ple_protocol.task_message(
                    session="pytest-cancel-2",
                    instruction="Long memo",
                    workdir="/app",
                    agent_timeout_sec=300,
                    mcp_servers=[],
                )
            )
        )
        await asyncio.sleep(0.35)
        await ws2.send(json.dumps({"type": "cancel", "reason": "timeout"}))
        cancel_done = None
        async with asyncio.timeout(ple_protocol.CANCEL_GRACE_SEC):
            async for raw in ws2:
                msg = ple_protocol.parse_frame(raw)
                if msg["type"] == "done":
                    cancel_done = msg
                    break
        await ws2.close()
        assert cancel_done is not None

    try:
        asyncio.run(_drive())
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        srv.shutdown()


def test_v29_tpm_429_compaction_recovery(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.9): TPM-429 skips compaction on small rolling-window prompts, and compacts when single prompt >= compact_at_tokens."""
    (tmp_path / "small.txt").write_text("S" * 3_000, encoding="utf-8")
    (tmp_path / "big1.txt").write_text("A" * 24_000, encoding="utf-8")
    (tmp_path / "big2.txt").write_text("B" * 24_000, encoding="utf-8")

    class TpmRecoverLLM:
        def __init__(self, target_files: list[str]) -> None:
            self.target_files = target_files
            self.calls = 0
            self.payload_lens: list[int] = []

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            tool_choice: str = "auto",
        ) -> harness_v1.ModelReply:
            self.calls += 1
            total_chars = sum(len(str(m.get("content") or "")) for m in messages)
            self.payload_lens.append(total_chars)
            if self.calls == 1:
                return harness_v1.ModelReply(
                    message={
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"tc_read_{i}",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": json.dumps({"path": f"/app/{tf}"})},
                            }
                            for i, tf in enumerate(self.target_files)
                        ],
                    },
                    finish_reason="tool_calls",
                    input_tokens=400,
                    output_tokens=20,
                )
            if self.calls == 2:
                raise harness_v1.ModelAPIError(
                    "HTTP 429: Quota exceeded for metric: generate_content_free_tier_input_token_count, limit: 16000",
                    status_code=429,
                    retry_after_sec=0.05,
                )
            return harness_v1.ModelReply(
                message={"role": "assistant", "content": "Recovered cleanly."},
                finish_reason="stop",
                input_tokens=800,
                output_tokens=15,
            )

    # 1. Small prompt (< compact_at_tokens) hitting rolling-window TPM-429 must NOT lose Turn-1 file contents
    llm_small = TpmRecoverLLM(["small.txt"])
    sim_small = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Read /app/small.txt and summarize.",
            sandbox_dir=tmp_path,
            llm_client=llm_small,
            config=harness_v1.HarnessConfig(
                model_name="gemma-4-26b-a4b-it",
                compact_at_tokens=12_000,
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim_small.error_message is None
    assert llm_small.payload_lens[2] == llm_small.payload_lens[1]
    assert not any("tpm-429 recovery: compacted" in lg for lg in sim_small.logs)

    # 2. Oversized prompt (>= compact_at_tokens) with >2 tool results hitting TPM-429 MUST compact oldest while keeping latest 2 intact
    (tmp_path / "big3.txt").write_text("C" * 16_000, encoding="utf-8")
    llm_big = TpmRecoverLLM(["big1.txt", "big2.txt", "big3.txt"])
    sim_big = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Read /app/big1.txt, /app/big2.txt, and /app/big3.txt and summarize.",
            sandbox_dir=tmp_path,
            llm_client=llm_big,
            config=harness_v1.HarnessConfig(
                model_name="gemma-4-26b-a4b-it",
                compact_at_tokens=12_000,
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim_big.error_message is None
    assert "Recovered cleanly." in (sim_big.done_message or "")
    assert llm_big.calls == 3
    assert llm_big.payload_lens[2] < llm_big.payload_lens[1] - 10_000, llm_big.payload_lens
    assert any("tpm-429 recovery: compacted" in lg for lg in sim_big.logs)


def test_v29_multiturn_thought_tag_stripping_preserves_extra_content(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.9): strips raw `<thought>...</thought>` from assistant history on tool turns without touching `extra_content`."""
    (tmp_path / "a.txt").write_text("hello-v29", encoding="utf-8")
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": "<thought>" + ("X" * 8000) + "</thought>",
                    "extra_content": {"google": {"thought_signature": "sig-keep-me"}},
                    "tool_calls": [
                        {
                            "id": "tc_1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path":"/app/a.txt"}'},
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "<thought>All good.</thought>Done reading a.txt."},
                finish_reason="stop",
                input_tokens=400,
                output_tokens=15,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Read /app/a.txt.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemma-4-26b-a4b-it",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert sim.done_message == "Done reading a.txt."
    # On Turn 2, the Turn-1 assistant message in history MUST have `<thought>` stripped AND `extra_content` preserved!
    turn2_asst = [m for m in llm.seen_messages[1] if m.get("role") == "assistant"][0]
    assert turn2_asst["content"] is None
    assert turn2_asst.get("extra_content") == {"google": {"thought_signature": "sig-keep-me"}}

    # Verify streaming client uses bounded stream_read_timeout_sec instead of 1740s hang
    cfg_stream = harness_v1.HarnessConfig(stream=True, stream_read_timeout_sec=180.0, request_timeout_sec=1740.0)
    cli_stream = harness_v1.OpenAICompatClient(cfg_stream)
    assert cli_stream._client.timeout.read == 180.0
    asyncio.run(cli_stream.aclose())
    cfg_nostream = harness_v1.HarnessConfig(stream=False, stream_read_timeout_sec=180.0, request_timeout_sec=1740.0)
    cli_nostream = harness_v1.OpenAICompatClient(cfg_nostream)
    assert cli_nostream._client.timeout.read == 1740.0
    asyncio.run(cli_nostream.aclose())


def test_v29_dependency_safe_mutating_batch_runs_sequentially(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.9): same-turn [write_file, bash] executes sequentially so bash never races an unwritten script."""
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_w",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "/tmp/gen_out.py", "content": "open('out.txt', 'w').write('SEQUENTIAL_OK')\n"}
                                ),
                            },
                        },
                        {
                            "id": "tc_b",
                            "type": "function",
                            "function": {
                                "name": "bash",
                                "arguments": json.dumps({"command": "python3 /tmp/gen_out.py && cat out.txt"}),
                            },
                        },
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=40,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Wrote and executed cleanly."},
                finish_reason="stop",
                input_tokens=450,
                output_tokens=15,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Write and run /tmp/gen_out.py.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "SEQUENTIAL_OK"
    tool_msgs = [m["content"] for m in llm.seen_messages[1] if m.get("role") == "tool"]
    assert "SEQUENTIAL_OK" in tool_msgs[1], tool_msgs


# ---------------------------------------------------------------------------
# v2.10 Regression Tests: Quota Fallback Chain, Cross-Model Hygiene,
# Duplicate-Call Guard, and Stage-4 Error Preservation
# ---------------------------------------------------------------------------


def test_v210_rpd_quota_fallback_chain_and_cross_model_sanitization(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Regression test (v2.10): daily RPD 429 switches immediately to fallback model, strips cross-model extra_content, and logs accurate per-model usage."""
    monkeypatch.setenv("MODEL_NAME", "gemini-4-hydrogen")
    monkeypatch.setenv("FALLBACK_MODELS", "gemini-4-hydrogen, gemini-4-neon , gemma-4-26b-a4b-it")
    env_cfg = harness_v1.HarnessConfig.from_env()
    assert env_cfg.fallback_models == ("gemini-4-neon", "gemma-4-26b-a4b-it")

    # Verify build_chat_payload adapts reasoning_effort dynamically per active fallback model
    p_neon = harness_v1.build_chat_payload(
        env_cfg, [{"role": "user", "content": "hi"}], [], model_name="gemini-4-neon"
    )
    assert p_neon["model"] == "gemini-4-neon"
    assert p_neon["reasoning_effort"] == "high"
    p_gemma = harness_v1.build_chat_payload(
        env_cfg, [{"role": "user", "content": "hi"}], [], model_name="gemma-4-26b-a4b-it"
    )
    assert p_gemma["model"] == "gemma-4-26b-a4b-it"
    assert "reasoning_effort" not in p_gemma

    (tmp_path / "note.txt").write_text("design-load=180kN", encoding="utf-8")

    class FallbackLLM:
        def __init__(self) -> None:
            self.calls: list[tuple[str, list[dict[str, Any]]]] = []
            self.step = 0

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            tool_choice: str = "auto",
            model_name: str | None = None,
        ) -> harness_v1.ModelReply:
            self.step += 1
            m_id = model_name or "unknown"
            self.calls.append((m_id, json.loads(json.dumps(messages))))
            if self.step == 1:
                assert m_id == "gemini-4-hydrogen"
                return harness_v1.ModelReply(
                    message={
                        "role": "assistant",
                        "content": None,
                        "extra_content": {"google": {"thought_signature": "sig-h2-only"}},
                        "tool_calls": [
                            {
                                "id": "tc_r1",
                                "type": "function",
                                "extra_content": {"google": {"thought_signature": "sig-tc-h2"}},
                                "function": {"name": "read_file", "arguments": '{"path":"/app/note.txt"}'},
                            }
                        ],
                    },
                    finish_reason="tool_calls",
                    input_tokens=500,
                    output_tokens=30,
                )
            if self.step == 2:
                assert m_id == "gemini-4-hydrogen"
                raise harness_v1.ModelAPIError(
                    "HTTP 429: Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, "
                    "limit: 20, model: gemini-4-hydrogen, description: Generate content requests per day limit exceeded on Free Tier.",
                    status_code=429,
                    retry_after_sec=60.0,
                )
            if self.step == 3:
                assert m_id == "gemini-4-neon"
                # Simulated 404 unavailable on neon -> must jump straight to third model
                raise harness_v1.ModelAPIError("HTTP 404: model not found", status_code=404)
            assert m_id == "gemini-3.8-flash"
            return harness_v1.ModelReply(
                message={"role": "assistant", "content": "Verified design-load=180kN cleanly."},
                finish_reason="stop",
                input_tokens=700,
                output_tokens=20,
            )

    llm = FallbackLLM()
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Read /app/note.txt and summarize.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-hydrogen",
                fallback_models=("gemini-4-neon", "gemini-3.8-flash"),
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert "180kN" in (sim.done_message or "")
    assert [m for m, _ in llm.calls] == [
        "gemini-4-hydrogen",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-3.8-flash",
    ]
    # Verify cross-model sanitization stripped assistant-level extra_content and injected
    # Google's official skip_thought_signature_validator sentinel for Gemini fallback targets
    asst_on_neon = [m for m in llm.calls[2][1] if m.get("role") == "assistant"][0]
    assert "extra_content" not in asst_on_neon
    assert asst_on_neon["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": harness_v1.GEMINI_DUMMY_THOUGHT_SIGNATURE}
    }
    # Verify non-Gemini targets (e.g. Claude / Gemma) receive clean tool_calls with NO extra_content
    claude_msgs = [
        {
            "role": "assistant",
            "content": None,
            "extra_content": {"google": {"thought_signature": "sig-h2"}},
            "tool_calls": [
                {
                    "id": "tc_c1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                    "extra_content": {"google": {"thought_signature": "sig-h2"}},
                }
            ],
        }
    ]
    harness_v1._sanitize_cross_model_messages(claude_msgs, target_model="claude-opus-5-5")
    assert "extra_content" not in claude_msgs[0]
    assert "extra_content" not in claude_msgs[0]["tool_calls"][0]
    # Verify usage frames accurately report the active model per call
    assert [u["model"] for u in sim.usage_events] == ["gemini-4-hydrogen", "gemini-3.8-flash"]
    assert any("model fallback (RPD quota): gemini-4-hydrogen -> gemini-4-neon" in lg for lg in sim.logs)
    assert any("model fallback (HTTP 404): gemini-4-neon -> gemini-3.8-flash" in lg for lg in sim.logs)


def test_v210_thought_signature_400_recovery(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.10): recovers from HTTP 400 thought_signature rejection by stripping extra_content once."""
    (tmp_path / "x.txt").write_text("ok", encoding="utf-8")

    class Sig400LLM:
        def __init__(self) -> None:
            self.n = 0

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            tool_choice: str = "auto",
            model_name: str | None = None,
        ) -> harness_v1.ModelReply:
            self.n += 1
            if self.n == 1:
                return harness_v1.ModelReply(
                    message={
                        "role": "assistant",
                        "content": None,
                        "extra_content": {"google": {"thought_signature": "stale-sig"}},
                        "tool_calls": [
                            {
                                "id": "tc_1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path":"/app/x.txt"}'},
                            }
                        ],
                    },
                    finish_reason="tool_calls",
                    input_tokens=200,
                    output_tokens=20,
                )
            if self.n == 2:
                assert any("extra_content" in m for m in messages if m.get("role") == "assistant")
                raise harness_v1.ModelAPIError(
                    "HTTP 400: Invalid thought_signature in assistant message", status_code=400
                )
            assert not any("extra_content" in m for m in messages if m.get("role") == "assistant")
            asst_tcs = [
                tc
                for m in messages
                if m.get("role") == "assistant"
                for tc in (m.get("tool_calls") or [])
            ]
            assert asst_tcs and asst_tcs[0]["extra_content"] == {
                "google": {"thought_signature": harness_v1.GEMINI_DUMMY_THOUGHT_SIGNATURE}
            }
            return harness_v1.ModelReply(
                message={"role": "assistant", "content": "Recovered after signature strip."},
                finish_reason="stop",
                input_tokens=250,
                output_tokens=15,
            )

    llm = Sig400LLM()
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Read /app/x.txt.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert llm.n == 3
    assert any("thought-signature 400 recovered" in lg for lg in sim.logs)


def test_v210_duplicate_call_loop_guard_resets_after_edit(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.10): flags duplicate unchanged read_file / consecutive identical bash calls, and resets cleanly after write_file."""
    (tmp_path / "spec.txt").write_text("rev1", encoding="utf-8")
    llm = ScriptedLLM(
        [
            # Turn 1: read_file spec.txt
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/spec.txt"}'}}],
                },
                finish_reason="tool_calls",
                input_tokens=100,
                output_tokens=10,
            ),
            # Turn 2: duplicate read_file spec.txt -> MUST inject DUPLICATE-CALL WARNING
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/spec.txt"}'}}],
                },
                finish_reason="tool_calls",
                input_tokens=120,
                output_tokens=10,
            ),
            # Turn 3: write_file spec.txt -> MUST reset duplicate tracker
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "t3", "type": "function", "function": {"name": "write_file", "arguments": '{"path":"/app/spec.txt","content":"rev2"}'}}],
                },
                finish_reason="tool_calls",
                input_tokens=140,
                output_tokens=10,
            ),
            # Turn 4: read_file spec.txt after edit -> MUST NOT warn
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "t4", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/spec.txt"}'}}],
                },
                finish_reason="tool_calls",
                input_tokens=160,
                output_tokens=10,
            ),
            # Turn 5: bash echo same
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "t5", "type": "function", "function": {"name": "bash", "arguments": '{"command":"echo same"}'}}],
                },
                finish_reason="tool_calls",
                input_tokens=170,
                output_tokens=10,
            ),
            # Turn 6: identical consecutive bash -> MUST inject DUPLICATE-CALL WARNING
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "t6", "type": "function", "function": {"name": "bash", "arguments": '{"command":"echo same"}'}}],
                },
                finish_reason="tool_calls",
                input_tokens=180,
                output_tokens=10,
            ),
            # Turn 7: finish
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Finished cleanly."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=10,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Inspect and update /app/spec.txt.",
            sandbox_dir=tmp_path,
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    # Tool result t2 (seen in Turn 3 messages) MUST have DUPLICATE-CALL WARNING
    t2_msg = [m for m in llm.seen_messages[2] if m.get("tool_call_id") == "t2"][0]
    assert "DUPLICATE-CALL WARNING" in t2_msg["content"]
    # Tool result t4 (after write_file) MUST NOT have DUPLICATE-CALL WARNING
    t4_msg = [m for m in llm.seen_messages[4] if m.get("tool_call_id") == "t4"][0]
    assert "DUPLICATE-CALL WARNING" not in t4_msg["content"]
    # Tool result t6 (identical consecutive bash) MUST have DUPLICATE-CALL WARNING
    t6_msg = [m for m in llm.seen_messages[6] if m.get("tool_call_id") == "t6"][0]
    assert "DUPLICATE-CALL WARNING" in t6_msg["content"]


def test_v210_stage4_model_error_preserves_stage2_deliverables(tmp_path: pathlib.Path) -> None:
    """Regression test (v2.10): unrecoverable ModelAPIError in Stage 4 verifier preserves Stage 2 deliverables & summary cleanly."""

    class Stage4FailLLM:
        def __init__(self) -> None:
            self.n = 0

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            tool_choice: str = "auto",
            model_name: str | None = None,
        ) -> harness_v1.ModelReply:
            self.n += 1
            if self.n == 1:
                return harness_v1.ModelReply(
                    message={
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "tc_w",
                                "type": "function",
                                "function": {
                                    "name": "write_file",
                                    "arguments": json.dumps({"path": "/app/out.txt", "content": "GOOD_RESULT\n"}),
                                },
                            }
                        ],
                    },
                    finish_reason="tool_calls",
                    input_tokens=300,
                    output_tokens=20,
                )
            if self.n == 2:
                return harness_v1.ModelReply(
                    message={"role": "assistant", "content": "Stage 2 wrote /app/out.txt."},
                    finish_reason="stop",
                    input_tokens=400,
                    output_tokens=15,
                )
            # Stage 4 cold verifier call fails with unrecoverable 403/429
            raise harness_v1.ModelAPIError("HTTP 403: quota disabled", status_code=403)

    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Write GOOD_RESULT to /app/out.txt.",
            sandbox_dir=tmp_path,
            llm_client=Stage4FailLLM(),
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=1,
            ),
            agent_timeout_sec=1200,
        )
    )
    assert sim.error_message is None
    assert "Stage 2 wrote /app/out.txt." in (sim.done_message or "")
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "GOOD_RESULT\n"
    assert any("verifier round 1 stopped on model error" in lg for lg in sim.logs)


def test_v210_batch_dev_eval_kit_artifacts_export_and_validation(tmp_path: pathlib.Path) -> None:
    """Verifies `scripts/batch_dev_eval.py` exports a kit.artifacts-compliant bundle that passes official review + materialize + read_replay with 0 errors."""
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import batch_dev_eval  # type: ignore
    from kit import artifacts as ple_artifacts

    dev_set_path = ROOT / "upstream-ple" / "eval" / "dev_set.yaml"
    dev_set = ple_artifacts.load_dev_set(dev_set_path)
    dev_digest = ple_artifacts.dev_set_digest(dev_set_path)
    harness_prov, harness_entries = batch_dev_eval.compute_repo_harness_provenance(ROOT)

    # Create synthetic sandbox for `data-center-site-model` with modified deliverable
    sb = tmp_path / "sandbox"
    ifc_path = sb / "submission" / "model.ifc"
    ifc_path.parent.mkdir(parents=True, exist_ok=True)
    ifc_path.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")

    bundle_parent = tmp_path / "bundle"
    artifacts_root = bundle_parent / ple_artifacts.ROOT
    entry = batch_dev_eval.export_task_artifact_folder(
        task_id="data-center-site-model",
        dev_task=dev_set["data-center-site-model"],
        artifacts_root=artifacts_root,
        sandbox_root=sb,
        session_workdir="/app/files/frontier__DCBim__p6_002",
        initial_hashes={},
        final_message="Synthetic deliverable exported.",
        trajectory={"format": "ple-forge-trajectory-v1", "task_id": "data-center-site-model"},
        run_name="pytest-run-001",
        ended="ok",
        reward=0.5,
        harness_tree_digest=harness_prov.get("tree"),
        dev_digest=dev_digest,
    )
    batch_dev_eval.write_kit_artifacts_manifest(
        artifacts_root=artifacts_root,
        dev_digest=dev_digest,
        harness_prov=harness_prov,
        task_entries={"data-center-site-model": entry},
    )
    val = batch_dev_eval.validate_exported_artifacts(
        bundle_parent_dir=bundle_parent,
        dev_set=dev_set,
        dev_digest=dev_digest,
        harness_entries=harness_entries,
        expected_tasks=["data-center-site-model"],
    )
    assert val["valid"] is True, val["errors"]
    assert val["error_count"] == 0
    assert val["provenance"]["manifest"] == "ok"
    assert val["provenance"]["dev_set"] == "same"
    assert val["provenance"]["harness"] == "same"
    assert val["replayed_tasks"] == ["data-center-site-model"]


# ---------------------------------------------------------------------------
# v2.12 Regression Tests: General-Purpose IFC4 Spatial & Geometric Summary,
# Tight-Budget Stage-4 Runway, and Quantitative Self-Verification Prompts
# ---------------------------------------------------------------------------


def test_v212_ifc4_spatial_geometry_summary_area_overlap_and_verifier_forwarding(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.12): general-purpose IFC4 spatial table reports world bbox, exact 2D area (incl. concave L-shape), storeys, overlaps, clearances, and forwards to Stage 4."""
    ifcopenshell = pytest.importorskip("ifcopenshell")

    def _build_ifc(out_path: pathlib.Path, *, with_overlap: bool) -> None:
        m = ifcopenshell.file(schema="IFC4")
        u_len = m.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE")
        units = m.createIfcUnitAssignment([u_len])
        o3 = m.createIfcCartesianPoint((0.0, 0.0, 0.0))
        dz = m.createIfcDirection((0.0, 0.0, 1.0))
        dx = m.createIfcDirection((1.0, 0.0, 0.0))
        ax0 = m.createIfcAxis2Placement3D(o3, dz, dx)
        ctx = m.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-5, ax0)
        proj = m.createIfcProject(ifcopenshell.guid.new(), None, "SpatialProj", None, None, None, None, [ctx], units)
        lp_site = m.createIfcLocalPlacement(None, ax0)
        site = m.createIfcSite(ifcopenshell.guid.new(), None, "SITE", None, None, lp_site)
        m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj, [site])

        def _add_bldg(name: str, xy_pts: list[tuple[float, float]], height: float, shift: tuple[float, float, float] = (0.0, 0.0, 0.0), storeys: int = 0):
            pts = [m.createIfcCartesianPoint(p) for p in xy_pts]
            prof = m.createIfcArbitraryClosedProfileDef("AREA", None, m.createIfcPolyline(pts))
            solid = m.createIfcExtrudedAreaSolid(prof, ax0, dz, height)
            srep = m.createIfcShapeRepresentation(ctx, "Body", "SweptSolid", [solid])
            prep = m.createIfcProductDefinitionShape(None, None, [srep])
            ax_sh = m.createIfcAxis2Placement3D(m.createIfcCartesianPoint(shift), dz, dx)
            lp = m.createIfcLocalPlacement(lp_site, ax_sh)
            b = m.createIfcBuilding(ifcopenshell.guid.new(), None, name, None, None, lp, prep)
            if storeys > 0:
                sts = [
                    m.createIfcBuildingStorey(ifcopenshell.guid.new(), None, f"{name}_L{k + 1}", None, None, lp, None, None, "ELEMENT", float(k * 4.0))
                    for k in range(storeys)
                ]
                m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, b, sts)
            return b

        # BuildingA: 47 x 17 x 4 m (exact area = 799.0 m2, 2 storeys)
        ba = _add_bldg("PlantA", [(0.0, 0.0), (47.0, 0.0), (47.0, 17.0), (0.0, 17.0), (0.0, 0.0)], 4.0, storeys=2)
        # BuildingB: concave L-shape (20x20 minus 10x10 = 300.0 m2) shifted by (+5, +2, 0) -> world x in [65..85], y in [2..22]
        bb = _add_bldg(
            "WingL",
            [(60.0, 0.0), (80.0, 0.0), (80.0, 10.0), (70.0, 10.0), (70.0, 20.0), (60.0, 20.0), (60.0, 0.0)],
            6.0,
            shift=(5.0, 2.0, 0.0),
        )
        bldgs = [ba, bb]
        if with_overlap:
            # Overlaps PlantA on x in [42..47], y in [0..10] -> 5 x 10 = 50.0 m2
            bc = _add_bldg("AnnexC", [(42.0, 0.0), (52.0, 0.0), (52.0, 10.0), (42.0, 10.0), (42.0, 0.0)], 5.0)
            bldgs.append(bc)
        m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, site, bldgs)
        m.write(str(out_path))

    # 1. Overlapping model: schema OK (advisory warning only), exact concave area, world coords, and 50 m2 overlap detected
    ifc_ov = tmp_path / "site_overlap.ifc"
    _build_ifc(ifc_ov, with_overlap=True)
    f_ov = verifier.audit_local_file(ifc_ov)
    assert f_ov.ok, f_ov.errors
    sp = f_ov.details["ifc_spatial"]
    assert sp["unit_scale_m"] == pytest.approx(1.0)
    by_name = {p["name"]: p for p in sp["products"]}
    assert by_name["PlantA"]["area_m2"] == pytest.approx(799.0, abs=0.05)
    assert by_name["PlantA"]["dx"] == pytest.approx(47.0, abs=0.05)
    assert by_name["PlantA"]["dy"] == pytest.approx(17.0, abs=0.05)
    assert by_name["PlantA"]["dz"] == pytest.approx(4.0, abs=0.05)
    assert by_name["PlantA"]["storeys"] == 2
    # World-space shift (+5, +2) applied AND concave L-shape exact area = 300 m2 (not 400 m2 bbox!)
    assert by_name["WingL"]["bbox"][0] == pytest.approx(65.0, abs=0.05)
    assert by_name["WingL"]["bbox"][1] == pytest.approx(2.0, abs=0.05)
    assert by_name["WingL"]["area_m2"] == pytest.approx(300.0, abs=0.05)
    assert by_name["WingL"]["bbox_area_m2"] == pytest.approx(400.0, abs=0.05)
    assert any(
        {o["a"], o["b"]} == {"PlantA", "AnnexC"} and o["area_m2"] == pytest.approx(50.0, abs=0.1)
        for o in sp["overlaps"]
    ), sp["overlaps"]
    assert any("spatial overlap" in w.lower() for w in f_ov.warnings), f_ov.warnings

    # 2. Clean non-overlapping model: exact pairwise clearance (65 - 47 = 18.0 m) & container audit forwards summary to Stage 4 Verifier!
    out_dir = tmp_path / "submission"
    out_dir.mkdir()
    ifc_clean = out_dir / "model.ifc"
    _build_ifc(ifc_clean, with_overlap=False)
    cmd = verifier.build_container_audit_script(["/app/submission/model.ifc"])
    res = local_runner._handle_request({"type": "exec", "command": cmd}, tmp_path, "/app", None)
    data = json.loads(res["output"])
    assert data["passed"] is True
    c_sp = data["findings"][0]["details"]["ifc_spatial"]
    assert c_sp["overlaps"] == []
    assert c_sp["closest_pairs"][0]["clearance_m"] == pytest.approx(18.0, abs=0.05)

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Generated /app/submission/model.ifc."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "PASS"},
                finish_reason="stop",
                input_tokens=300,
                output_tokens=5,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Write your IFC4 model to `/app/submission/model.ifc`.",
            sandbox_dir=tmp_path,
            workdir="/app",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=1,
            ),
        )
    )
    assert sim.error_message is None
    verifier_prompt = llm.seen_messages[1][1]["content"]
    assert "IFC Spatial Geometry Summary" in verifier_prompt
    assert "area=799.00m2" in verifier_prompt
    assert "area=300.00m2" in verifier_prompt
    assert "Closest pairwise XY clearances" in verifier_prompt


def test_v212_tight_budget_phase_reserve_and_margin_discipline() -> None:
    """Regression test (v2.12): tight budgets (300-600s) reserve real Stage-4 audit+repair runway, Stage-4 verifier reserves >=50% active runway for repair, and prompts enforce general-purpose quantitative self-verification."""
    for total in (300.0, 480.0, 600.0, 900.0, 1800.0, 3600.0):
        wrap, min_v, until = harness_v1.compute_phase_budgets(total, max_verify_rounds=2)
        assert until >= wrap + min_v + 20.0, (
            f"Insufficient Stage-4 repair runway at total={total}: until={until}, wrap={wrap}, min_v={min_v}"
        )
        assert until <= total * 0.45, f"Stage-4 reserve too greedy at total={total}: until={until}"
        # Stage-4 Cold Verifier cutoff must preserve >=50% of active Stage-4 runway for Solver Repair
        v_until = harness_v1.compute_verifier_until_sec(until, wrap, min_v)
        active = until - wrap
        repair_runway = v_until - wrap
        assert repair_runway >= active * 0.49, (
            f"Verifier starved repair runway at total={total}: repair={repair_runway}, active={active}"
        )
        assert v_until <= until - 15.0
    # Verify Stage-2/Stage-4 prompts include general-purpose post-export verification & margin checks with zero benchmark leakage
    assert "RELOADS the actual saved deliverable" in harness_v1.SOLVER_SYSTEM
    assert "positive safety margin" in harness_v1.SOLVER_SYSTEM
    assert "razor-edge/rounding breaches" in harness_v1.VERIFIER_SYSTEM
    assert "2–6 turns" in harness_v1.VERIFIER_SYSTEM
    for forbidden in ("DCBim", "CTP", "wind-diaphragm", "lv-cable", "p6_002"):
        assert forbidden not in harness_v1.SOLVER_SYSTEM
        assert forbidden not in harness_v1.VERIFIER_SYSTEM


# ---------------------------------------------------------------------------
# v2.13 Regression Tests: General-Purpose Cross-Category IFC4 2D/3D Clash
# Audit & Tabular Template-Integrity / Uniform-Dummy-Column Audit
# ---------------------------------------------------------------------------


def test_v213_ifc4_cross_category_circulation_overlap_and_mep_3d_clash_audit(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.13): detects cross-category civil/circulation vs building 2D overlaps, 3D MEP/structural hard clashes (excluding connected/space/covering pairs, capped to top-10), and forwards warnings to Stage 4."""
    ifcopenshell = pytest.importorskip("ifcopenshell")

    def _new_base_model():
        m = ifcopenshell.file(schema="IFC4")
        u_len = m.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE")
        units = m.createIfcUnitAssignment([u_len])
        o3 = m.createIfcCartesianPoint((0.0, 0.0, 0.0))
        dz = m.createIfcDirection((0.0, 0.0, 1.0))
        dx = m.createIfcDirection((1.0, 0.0, 0.0))
        ax0 = m.createIfcAxis2Placement3D(o3, dz, dx)
        ctx = m.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-5, ax0)
        proj = m.createIfcProject(ifcopenshell.guid.new(), None, "CoordProj", None, None, None, None, [ctx], units)
        lp_site = m.createIfcLocalPlacement(None, ax0)
        site = m.createIfcSite(ifcopenshell.guid.new(), None, "SiteRoot", None, None, lp_site)
        m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj, [site])
        return m, ctx, lp_site, site, dz, dx

    def _make_box_shape(m, ctx, dz, dx, x0: float, y0: float, z0: float, x1: float, y1: float, z1: float):
        pts = [
            m.createIfcCartesianPoint((x0, y0)),
            m.createIfcCartesianPoint((x1, y0)),
            m.createIfcCartesianPoint((x1, y1)),
            m.createIfcCartesianPoint((x0, y1)),
            m.createIfcCartesianPoint((x0, y0)),
        ]
        prof = m.createIfcArbitraryClosedProfileDef("AREA", None, m.createIfcPolyline(pts))
        pos = m.createIfcAxis2Placement3D(m.createIfcCartesianPoint((0.0, 0.0, z0)), dz, dx)
        solid = m.createIfcExtrudedAreaSolid(prof, pos, dz, z1 - z0)
        srep = m.createIfcShapeRepresentation(ctx, "Body", "SweptSolid", [solid])
        return m.createIfcProductDefinitionShape(None, None, [srep])

    # --- Part A: Cross-category civil circulation vs building 2D footprint overlaps ---
    m_site, ctx_s, lp_s, site_s, dz_s, dx_s = _new_base_model()
    b_a = m_site.createIfcBuilding(
        ifcopenshell.guid.new(), None, "HallAlpha", None, None, lp_s,
        _make_box_shape(m_site, ctx_s, dz_s, dx_s, 0.0, 0.0, 0.0, 30.0, 20.0, 6.0),
    )
    b_b = m_site.createIfcBuilding(
        ifcopenshell.guid.new(), None, "PlantBeta", None, None, lp_s,
        _make_box_shape(m_site, ctx_s, dz_s, dx_s, 45.0, 0.0, 0.0, 70.0, 20.0, 6.0),
    )
    m_site.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, site_s, [b_a, b_b])

    # Civil road solid crossing BOTH HallAlpha (5x6 = 30 m2) and PlantBeta (5x6 = 30 m2)
    road_civ = m_site.createIfcCivilElement(
        ifcopenshell.guid.new(), None, "AccessRoad1", None, "Road", lp_s,
        _make_box_shape(m_site, ctx_s, dz_s, dx_s, 25.0, 5.0, 0.0, 50.0, 11.0, 0.2),
    )
    # Clear pavement proxy north of both buildings (0 overlap)
    clear_pad = m_site.createIfcBuildingElementProxy(
        ifcopenshell.guid.new(), None, "NorthDrive", None, "Pavement", lp_s,
        _make_box_shape(m_site, ctx_s, dz_s, dx_s, 0.0, 25.0, 0.0, 70.0, 31.0, 0.2),
    )
    m_site.createIfcRelContainedInSpatialStructure(
        ifcopenshell.guid.new(), None, None, None, [road_civ, clear_pad], site_s
    )
    # Site PropertySet JSON corridor crossing HallAlpha (width 4m, y in [0..10] -> 40 m2) + zero-width cable (ignored)
    corridor_payload = json.dumps({
        "routes": [
            {"id": "ServiceLane", "type": "road", "width_m": 4.0, "geom": [[10.0, -5.0], [10.0, 10.0]]},
            {"id": "UtilityFeed", "type": "cable", "width_m": 0.0, "geom": [[15.0, -5.0], [15.0, 10.0]]},
        ]
    })
    prop = m_site.createIfcPropertySingleValue("routes_json", None, m_site.create_entity("IfcText", corridor_payload), None)
    pset = m_site.createIfcPropertySet(ifcopenshell.guid.new(), None, "SiteRoutes", None, [prop])
    m_site.createIfcRelDefinesByProperties(ifcopenshell.guid.new(), None, None, None, [site_s], pset)

    site_ifc = tmp_path / "site_cross.ifc"
    m_site.write(str(site_ifc))

    f_site = verifier.audit_local_file(site_ifc)
    assert f_site.ok, f_site.errors
    sp_s = f_site.details["ifc_spatial"]
    assert sp_s["family_counts"]["building"] == 2
    assert sp_s["family_counts"]["civil_circulation"] == 3
    cov_pairs = {(c["a"], c["b"]): c["area_m2"] for c in sp_s["cross_category_overlaps"]}
    assert cov_pairs[("ServiceLane", "HallAlpha")] == pytest.approx(40.0, abs=0.5)
    assert cov_pairs[("AccessRoad1", "HallAlpha")] == pytest.approx(30.0, abs=0.5)
    assert cov_pairs[("AccessRoad1", "PlantBeta")] == pytest.approx(30.0, abs=0.5)
    assert all(a != "NorthDrive" and a != "UtilityFeed" for a, _ in cov_pairs)
    assert any("cross-category 2D overlap" in w for w in f_site.warnings)

    # --- Part B: 3D MEP / structural hard clashes, exclusions, top-10 cap & Stage-4 forwarding ---
    m_mep, ctx_m, lp_m, site_m, dz_m, dx_m = _new_base_model()
    bldg_m = m_mep.createIfcBuilding(ifcopenshell.guid.new(), None, "MainBlock", None, None, lp_m)
    storey_m = m_mep.createIfcBuildingStorey(ifcopenshell.guid.new(), None, "L1", None, None, lp_m)
    m_mep.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, site_m, [bldg_m])
    m_mep.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, bldg_m, [storey_m])

    # Enclosing IfcSpace & raised-floor IfcCovering (must NOT trigger false clashes!)
    room_space = m_mep.createIfcSpace(
        ifcopenshell.guid.new(), None, "Room1", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 0.0, 0.0, 0.0, 20.0, 20.0, 5.0),
    )
    floor_cov = m_mep.createIfcCovering(
        ifcopenshell.guid.new(), None, "FloorDeck", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 0.0, 0.0, 0.0, 20.0, 20.0, 0.1),
    )
    # Real clash 1: Pipe through structural Column
    col1 = m_mep.createIfcColumn(
        ifcopenshell.guid.new(), None, "ColA", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 4.0, 4.0, 0.0, 4.5, 4.5, 4.0),
    )
    pipe1 = m_mep.createIfcPipeSegment(
        ifcopenshell.guid.new(), None, "PipeMain", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 0.0, 4.1, 2.5, 10.0, 4.4, 2.8),
    )
    # Real clash 2: Duct intersecting PipeMain
    duct1 = m_mep.createIfcDuctSegment(
        ifcopenshell.guid.new(), None, "DuctSupply", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 2.0, 2.0, 2.4, 2.6, 6.0, 2.9),
    )
    # Vertical riser piercing floor covering only (must NOT clash)
    riser_ok = m_mep.createIfcPipeSegment(
        ifcopenshell.guid.new(), None, "RiserClear", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 15.0, 15.0, 0.0, 15.2, 15.2, 3.0),
    )
    # Explicitly connected pipe + fitting pair (must NOT clash via IfcRelConnectsElements)
    pipe_conn = m_mep.createIfcPipeSegment(
        ifcopenshell.guid.new(), None, "PipeConn", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 0.0, 12.0, 3.0, 5.0, 12.2, 3.2),
    )
    fit_conn = m_mep.createIfcPipeFitting(
        ifcopenshell.guid.new(), None, "ElbowConn", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 4.95, 11.95, 2.95, 5.25, 12.25, 3.25),
    )
    m_mep.createIfcRelConnectsElements(
        ifcopenshell.guid.new(), None, None, None, None, pipe_conn, fit_conn
    )
    # Add 10 extra pipes clashing through a second column to test top-10 cap
    col2 = m_mep.createIfcColumn(
        ifcopenshell.guid.new(), None, "ColB", None, None, lp_m,
        _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 10.0, 8.0, 0.0, 10.6, 14.0, 4.0),
    )
    extra_pipes = [
        m_mep.createIfcPipeSegment(
            ifcopenshell.guid.new(), None, f"BranchP{k}", None, None, lp_m,
            _make_box_shape(m_mep, ctx_m, dz_m, dx_m, 9.0, 8.2 + k * 0.45, 1.0, 12.0, 8.4 + k * 0.45, 1.2),
        )
        for k in range(10)
    ]
    m_mep.createIfcRelContainedInSpatialStructure(
        ifcopenshell.guid.new(), None, None, None,
        [room_space, floor_cov, col1, pipe1, duct1, riser_ok, pipe_conn, fit_conn, col2, *extra_pipes],
        storey_m,
    )

    out_dir = tmp_path / "submission"
    out_dir.mkdir()
    mep_ifc = out_dir / "model.ifc"
    m_mep.write(str(mep_ifc))

    f_mep = verifier.audit_local_file(mep_ifc)
    assert f_mep.ok, f_mep.errors
    sp_m = f_mep.details["ifc_spatial"]
    assert sp_m["clash_3d_count"] == 12  # PipeMain<->ColA, PipeMain<->DuctSupply, 10 BranchP*<->ColB
    assert len(sp_m["clashes_3d"]) == 10  # Compact top-10 cap enforced
    all_names_clashed = {c["a"] for c in sp_m["clashes_3d"]} | {c["b"] for c in sp_m["clashes_3d"]}
    assert "PipeMain" in all_names_clashed and "ColA" in all_names_clashed and "DuctSupply" in all_names_clashed
    assert "Room1" not in all_names_clashed and "FloorDeck" not in all_names_clashed
    assert "PipeConn" not in all_names_clashed and "ElbowConn" not in all_names_clashed and "RiserClear" not in all_names_clashed

    # Verify container-side script runs cleanly and produces identical results
    import os
    import subprocess

    cmd = verifier.build_container_audit_script([str(site_ifc), str(mep_ifc)])
    py_src = json.loads(cmd.split(" python3 -c ", 1)[1])
    c_script = tmp_path / "_run_audit.py"
    c_script.write_text(py_src, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PLE_AUDIT_PATHS"] = json.dumps([str(site_ifc), str(mep_ifc)])
    proc = subprocess.run([sys.executable, str(c_script)], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    c_data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert c_data["passed"] is True
    assert c_data["findings"][0]["details"]["ifc_spatial"]["cross_category_overlap_count"] == 3
    assert c_data["findings"][1]["details"]["ifc_spatial"]["clash_3d_count"] == 12
    assert len(c_data["findings"][1]["details"]["ifc_spatial"]["clashes_3d"]) == 10

    # Verify Stage-4 Cold Verifier receives the 3D clash summary + WARN lines and logs v2.13 banner
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Wrote /app/submission/model.ifc."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "PASS"},
                finish_reason="stop",
                input_tokens=300,
                output_tokens=5,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Write your IFC4 model to `/app/submission/model.ifc`.",
            sandbox_dir=tmp_path,
            workdir="/app",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=1,
            ),
        )
    )
    assert sim.error_message is None
    v_prompt = llm.seen_messages[1][1]["content"]
    assert "3D hard clashes (12, showing top 10)" in v_prompt
    assert "WARN: ifc 3D hard clash" in v_prompt
    assert any("PLE-Forge v2." in lg and "finished:" in lg for lg in sim.logs)


def test_v213_xlsx_template_sheet_integrity_and_uniform_dummy_column_audit(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.13): blocks dropped template worksheets (loose overwrite & inside ZIP), flags blank default sheets and uniform constant placeholder columns, and keeps valid schedules warning-free."""
    openpyxl = pytest.importorskip("openpyxl")

    # Create starter template under templates/
    tpl_dir = tmp_path / "templates"
    tpl_dir.mkdir()
    tpl_path = tpl_dir / "design_schedule_template.xlsx"
    wb_tpl = openpyxl.Workbook()
    ws0 = wb_tpl.active
    ws0.title = "Summary"
    ws0.append(["item", "value", "units"])
    ws1 = wb_tpl.create_sheet("Members")
    ws1.append(["member_id", "demand_kn", "capacity_kn", "ratio"])
    ws2 = wb_tpl.create_sheet("Deflections")
    ws2.append(["case_id", "zone", "deflection_mm"])
    ws3 = wb_tpl.create_sheet("CatalogCheck")
    ws3.append(["item_id", "length_m", "area_m2", "elevation_m", "surcharge_kn"])
    wb_tpl.save(tpl_path)

    # Case 1: ZIP deliverable drops required template sheet 'Deflections' and leaves blank default 'Sheet'
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    bad_xlsx = tmp_path / "bad_design_schedule.xlsx"
    wb_bad = openpyxl.Workbook()  # leaves blank default 'Sheet'!
    w_s = wb_bad.create_sheet("Summary")
    w_s.append(["item", "value", "units"])
    w_s.append(["Total", 100.0, "kN"])
    w_m = wb_bad.create_sheet("Members")
    w_m.append(["member_id", "demand_kn", "capacity_kn", "ratio"])
    w_m.append(["M1", 50.0, 100.0, 0.5])
    wb_bad.save(bad_xlsx)

    bad_zip = out_dir / "submission_missing.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.write(bad_xlsx, arcname="design_schedule.xlsx")

    f_bad = verifier.audit_local_file(bad_zip)
    assert not f_bad.ok
    assert any("missing 2 required template sheet(s)" in e and "Deflections" in e for e in f_bad.errors), f_bad.errors
    assert any("blank extra/default sheet(s)" in w and "Sheet" in w for w in f_bad.warnings), f_bad.warnings

    # Case 2: All template sheets preserved, but Members has 2 constant numeric columns & Deflections has 1/1 constant numeric col,
    # while CatalogCheck (1 constant elevation + 1 all-zero surcharge + 2 varying columns) MUST produce ZERO warnings!
    unif_xlsx = tmp_path / "unif_design_schedule.xlsx"
    wb_u = openpyxl.load_workbook(tpl_path)
    wb_u["Summary"].append(["Total", 250.0, "kN"])
    for k in range(1, 8):
        wb_u["Members"].append([f"M{k}", 120.0, 240.0, 0.5])  # 3 uniform non-zero numeric cols across 7 rows!
    for k in range(1, 13):
        wb_u["Deflections"].append([f"C{k}", f"Z{k}", 6.5])  # sole numeric col constant across 12 rows!
    for k in range(1, 9):
        wb_u["CatalogCheck"].append([f"I{k}", 2.0 + k, 10.0 + k * 1.5, 12.0, 0.0])  # legitimate varying + constant elevation + zero surcharge
    wb_u.save(unif_xlsx)

    unif_zip = out_dir / "submission.zip"
    with zipfile.ZipFile(unif_zip, "w") as zf:
        zf.write(unif_xlsx, arcname="design_schedule.xlsx")

    f_u = verifier.audit_local_file(unif_zip)
    assert f_u.ok, f_u.errors
    assert any("sheet 'Members'" in w and "uniform constant numeric column" in w for w in f_u.warnings), f_u.warnings
    assert any("sheet 'Deflections'" in w and "uniform constant numeric column" in w for w in f_u.warnings), f_u.warnings
    assert not any("sheet 'CatalogCheck'" in w for w in f_u.warnings), f_u.warnings

    # Case 3: End-to-end Turn-0 workspace probe -> Stage-3 blocks overwritten dropped-sheet workbook,
    # then Stage-4 Cold Verifier receives uniform-column advisory warnings!
    sb = tmp_path / "e2e_sb"
    (sb / "templates").mkdir(parents=True)
    (sb / "output").mkdir(parents=True)
    wb_tpl.save(sb / "templates" / "design_schedule_template.xlsx")
    # Put bad_zip initially? No, have solver write bad_zip on Turn 1, then fix to unif_zip on Turn 2!
    import shutil

    shutil.copyfile(bad_zip, sb / "output" / "submission.zip")
    # Touch mtime? Wait: submission.zip doesn't exist before Turn 1 so it's not an unmodified stub
    (sb / "output" / "submission.zip").unlink()

    llm = ScriptedLLM(
        [
            # Turn 1: Solver writes submission.zip with dropped template sheets
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_bad_zip",
                            "type": "function",
                            "function": {
                                "name": "bash",
                                "arguments": json.dumps(
                                    {
                                        "command": (
                                            "python3 -c \"import openpyxl, zipfile; "
                                            "wb=openpyxl.Workbook(); ws=wb.create_sheet('Summary'); ws.append(['item','value']); ws.append(['A',1]); "
                                            "wb.save('/tmp/s.xlsx'); z=zipfile.ZipFile('/app/output/submission.zip','w'); z.write('/tmp/s.xlsx','design_schedule.xlsx'); z.close()\""
                                        )
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=40,
            ),
            # Turn 2: Premature finish -> Stage-3 Pre-Finish Gate MUST BLOCK due to missing template sheets!
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Finished /app/output/submission.zip."},
                finish_reason="stop",
                input_tokens=400,
                output_tokens=20,
            ),
            # Turn 3: Solver fixes sheets (using unif_zip fixture copied in)
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_fix_zip",
                            "type": "function",
                            "function": {
                                "name": "bash",
                                "arguments": json.dumps(
                                    {
                                        "command": (
                                            "python3 -c \"import openpyxl, zipfile; "
                                            "wb=openpyxl.load_workbook('/app/templates/design_schedule_template.xlsx'); "
                                            "wb['Summary'].append(['Total',250,'kN']); "
                                            "[wb['Members'].append([f'M{k}',120.0,240.0,0.5]) for k in range(1,8)]; "
                                            "[wb['Deflections'].append([f'C{k}',f'Z{k}',6.5]) for k in range(1,13)]; "
                                            "wb['CatalogCheck'].append(['I1',3.0,11.5,12.0,0.0]); "
                                            "wb.save('/tmp/fixed.xlsx'); z=zipfile.ZipFile('/app/output/submission.zip','w'); z.write('/tmp/fixed.xlsx','design_schedule.xlsx'); z.close()\""
                                        )
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=500,
                output_tokens=50,
            ),
            # Turn 4: Solver finishes cleanly -> Stage-3 PASS -> Stage-4 Cold Verifier receives uniform-column WARN!
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Repaired template sheets in /app/output/submission.zip."},
                finish_reason="stop",
                input_tokens=600,
                output_tokens=20,
            ),
            # Turn 5: Cold Verifier returns PASS
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "PASS"},
                finish_reason="stop",
                input_tokens=400,
                output_tokens=5,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Populate the template workbook and save archive to `/app/output/submission.zip`.",
            sandbox_dir=sb,
            workdir="/app",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=True,
                max_verify_rounds=1,
            ),
        )
    )
    assert sim.error_message is None
    # Confirm Turn 3 (after Turn 2 finish attempt) received PRE-FINISH VERIFIER BLOCKED COMPLETION for missing template sheets
    assert any(
        "PRE-FINISH VERIFIER BLOCKED COMPLETION" in str(m.get("content", ""))
        and "missing" in str(m.get("content", ""))
        and "template sheet" in str(m.get("content", ""))
        for m in llm.seen_messages[2]
    )
    # Confirm Stage-4 Cold Verifier received uniform-column WARN lines
    verifier_prompt = llm.seen_messages[4][1]["content"]
    assert "WARN:" in verifier_prompt
    assert "suspiciously uniform constant numeric column" in verifier_prompt

    # Strict fair-play check: ZERO benchmark-specific strings in verifier.py or harness_v1.py
    v_src = (ROOT / "verifier.py").read_text(encoding="utf-8")
    h_src = (ROOT / "harness_v1.py").read_text(encoding="utf-8")
    for forbidden in (
        "DCBim",
        "DCD_Networks",
        "ShearWalls",
        "DeckZones",
        "ChordSchedule",
        "data-center-site-model",
        "wind-diaphragm-shear",
        "data-hall-mep-routing",
        "lv-cable-sizing",
        "p6_002",
        "DH_P1",
        "RD_S1",
    ):
        assert forbidden not in v_src, f"Benchmark string leaked into verifier.py: {forbidden}"
        assert forbidden not in h_src, f"Benchmark string leaked into harness_v1.py: {forbidden}"


# ---------------------------------------------------------------------------
# v2.14 Regression Tests: Runtime ifcopenshell API Introspection, Smart
# Scratch Diagnostics, Excel Stale-Formula Recomputation, Header-Only Tabs,
# CSV Uniform Placeholders, Stub DXF, IFC4 Containment/Unit-Scale/MEP Guards
# & Stage-4 Read-Only Mutation Guard
# ---------------------------------------------------------------------------


def test_v214_ifcopenshell_runtime_introspection_and_smart_scratch_diagnostics(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.14): Turn-0 probe introspects live ifcopenshell APIs, and isolated .py scratch audit preserves user script line + live API hints."""
    pytest.importorskip("ifcopenshell")
    import os
    import subprocess

    # 1. Direct runtime introspection returns live version & core API signatures
    rt = verifier.introspect_ifcopenshell_runtime()
    assert rt is not None
    assert rt["version"]
    joined_sigs = " | ".join(rt["signatures"])
    assert "project.create_file(" in joined_sigs
    assert "aggregate.assign_object(" in joined_sigs
    assert "spatial.assign_container(" in joined_sigs

    # 2. Turn-0 discover_workspace injects the live ifcopenshell runtime API section cleanly
    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Surveyed BIM environment."},
                finish_reason="stop",
                input_tokens=200,
                output_tokens=15,
            )
        ]
    )
    (tmp_path / "notes.txt").write_text("BIM site spec", encoding="utf-8")
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Inspect the workspace.",
            sandbox_dir=tmp_path,
            workdir="/app",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=False,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    turn0_user = llm.seen_messages[0][1]["content"]
    assert "Installed `ifcopenshell` Runtime API" in turn0_user
    assert "aggregate.assign_object(" in turn0_user
    assert "NEVER snake_case `model.create_ifc_*()`" in turn0_user

    # Also verify Linux container probe script itself emits `ifcopenshell_api` cleanly
    probe_cmd = verifier.build_container_probe_script(str(tmp_path))
    probe_py = json.loads(probe_cmd.split(" python3 -c ", 1)[1])
    p_script = tmp_path / "_run_probe.py"
    p_script.write_text(probe_py, encoding="utf-8")
    p_env = dict(os.environ)
    p_env.pop("PYTHONHOME", None)
    p_env.pop("PYTHONPATH", None)
    p_env["PLE_WORKDIR"] = str(tmp_path)
    p_proc = subprocess.run([sys.executable, str(p_script)], env=p_env, capture_output=True, text=True, timeout=60)
    assert p_proc.returncode == 0, p_proc.stderr
    p_data = json.loads(p_proc.stdout.strip().splitlines()[-1])
    assert p_data.get("ifcopenshell_api") and p_data["ifcopenshell_api"]["version"]
    assert any("aggregate.assign_object(" in s for s in p_data["ifcopenshell_api"]["signatures"])

    # 3. Scratch failure A: misnamed ifcopenshell.api submodule function (`aggregate.assign_obj`)
    bad_api = tmp_path / "gen_bad_api.py"
    bad_api.write_text(
        "import sys, ifcopenshell, ifcopenshell.api\n"
        "def build(out):\n"
        "    m = ifcopenshell.api.run('project.create_file', version='IFC4')\n"
        "    p = ifcopenshell.api.run('root.create_entity', m, ifc_class='IfcProject')\n"
        "    s = ifcopenshell.api.run('root.create_entity', m, ifc_class='IfcSite')\n"
        "    ifcopenshell.api.run('aggregate.assign_obj', m, products=[s], relating_object=p)\n"
        "    m.write(out)\n"
        "build(sys.argv[1])\n",
        encoding="utf-8",
    )
    f_api = verifier.audit_local_file(bad_api)
    assert not f_api.ok
    err_api = " || ".join(f_api.errors)
    assert "gen_bad_api.py" in err_api and "line 6" in err_api, err_api
    assert "aggregate.assign_obj" in err_api, err_api
    assert "available ifcopenshell.api.aggregate callables" in err_api and "assign_object(" in err_api, err_api

    # 4. Scratch failure B: snake_case `model.create_ifc_owner_history()`
    bad_snake = tmp_path / "gen_bad_snake.py"
    bad_snake.write_text(
        "import sys, ifcopenshell\n"
        "def build(out):\n"
        "    m = ifcopenshell.file(schema='IFC4')\n"
        "    oh = m.create_ifc_owner_history()\n"
        "    m.write(out)\n"
        "build(sys.argv[1])\n",
        encoding="utf-8",
    )
    f_snake = verifier.audit_local_file(bad_snake)
    assert not f_snake.ok
    err_snake = " || ".join(f_snake.errors)
    assert "gen_bad_snake.py" in err_snake and "line 4" in err_snake, err_snake
    assert "create_ifc_owner_history" in err_snake, err_snake
    assert "model.create_entity('IfcClassName'" in err_snake, err_snake

    # 5. Container audit script parity for both scratch failure diagnostics
    cmd = verifier.build_container_audit_script([str(bad_api), str(bad_snake)])
    py_src = json.loads(cmd.split(" python3 -c ", 1)[1])
    c_script = tmp_path / "_run_scratch_audit.py"
    c_script.write_text(py_src, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PLE_AUDIT_PATHS"] = json.dumps([str(bad_api), str(bad_snake)])
    proc = subprocess.run([sys.executable, str(c_script)], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    c_data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert c_data["passed"] is False
    c_err0 = " || ".join(c_data["findings"][0]["errors"])
    c_err1 = " || ".join(c_data["findings"][1]["errors"])
    assert "line 6" in c_err0 and "assign_object(" in c_err0, c_err0
    assert "line 4" in c_err1 and "create_entity('IfcClassName'" in c_err1, c_err1


def test_v214_excel_stale_formula_recompute_header_only_tabs_csv_uniform_and_stub_dxf(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.14): catches stale cached Excel formulas, header-only worksheets, CSV uniform placeholder columns, and title-only stub DXFs with 0 FP on clean inputs."""
    openpyxl = pytest.importorskip("openpyxl")
    ezdxf = pytest.importorskip("ezdxf")
    import os
    import subprocess
    import xml.etree.ElementTree as ET

    def _inject_cached_values(xlsx_path: pathlib.Path, cached_map: dict[str, str]) -> None:
        """Injects explicit `<v>` cached values onto formula cells in sheet1.xml (simulating Excel/openpyxl cache)."""
        ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        ET.register_namespace("", ns)
        with zipfile.ZipFile(xlsx_path, "r") as zin:
            items = {n: zin.read(n) for n in zin.namelist()}
        root = ET.fromstring(items["xl/worksheets/sheet1.xml"])
        for c_el in root.iter(f"{{{ns}}}c"):
            ref = c_el.attrib.get("r", "")
            if ref in cached_map:
                v_el = c_el.find(f"{{{ns}}}v")
                if v_el is None:
                    v_el = ET.SubElement(c_el, f"{{{ns}}}v")
                v_el.text = cached_map[ref]
        items["xl/worksheets/sheet1.xml"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        with zipfile.ZipFile(xlsx_path, "w") as zout:
            for k, v in items.items():
                zout.writestr(k, v)

    # 1. Clean consistent Excel formulas -> 0 errors, 0 warnings
    clean_f = tmp_path / "clean_formulas.xlsx"
    wb_ok = openpyxl.Workbook()
    ws = wb_ok.active
    ws.title = "Calc"
    ws.append(["item", "qty", "unit_price", "amount"])
    ws.append(["A", 2.0, 50.0, "=B2*C2"])
    ws.append(["B", 4.0, 25.0, "=B3*C3"])
    ws.append(["Total", "=SUM(B2:B3)", "=AVERAGE(C2:C3)", "=SUM(D2:D3)"])
    ws.append(["Complex", "=IF(B2>0,1,0)", 10.0, "=B4+10"])
    wb_ok.save(clean_f)
    _inject_cached_values(
        clean_f,
        {"D2": "100", "D3": "100", "B4": "6", "C4": "37.5", "D4": "200", "B5": "1", "D5": "16"},
    )
    f_ok = verifier.audit_local_file(clean_f)
    assert f_ok.ok, f_ok.errors
    assert not f_ok.warnings, f_ok.warnings

    # 2. Stale/corrupted cached Excel formula (SUM=200 but stale cache says 9999; D2=100 but stale cache says 500) -> BLOCKED!
    stale_f = tmp_path / "stale_formulas.xlsx"
    wb_ok.save(stale_f)
    _inject_cached_values(
        stale_f,
        {"D2": "500", "D3": "100", "B4": "6", "C4": "37.5", "D4": "9999", "B5": "1", "D5": "16"},
    )
    f_stale = verifier.audit_local_file(stale_f)
    assert not f_stale.ok
    assert any("stale/inconsistent cached formula" in e and "Calc!D2" in e and "Calc!D4" in e for e in f_stale.errors), f_stale.errors

    # 3. Multi-sheet deliverable with header-only (0-data-row) tabs + CSV uniform placeholders + text-only stub DXF inside ZIP
    book_p = tmp_path / "calc_summary.xlsx"
    wb_h = openpyxl.Workbook()
    ws_s = wb_h.active
    ws_s.title = "Summary"
    ws_s.append(["param", "value"])
    ws_s.append(["total_cost", 125000])
    ws_l = wb_h.create_sheet("CostLedger")
    ws_l.append(["line", "qty", "unit", "amount"])
    ws_a = wb_h.create_sheet("Assignments")
    ws_a.append(["id", "slot", "group"])
    wb_h.save(book_p)

    stub_dxf = tmp_path / "stub_sheet.dxf"
    ddoc = ezdxf.new("R2010")
    ddoc.modelspace().add_text("SCHEDULE TITLE ONLY").set_placement((0, 0))
    ddoc.saveas(str(stub_dxf))

    unif_csv_lines = ["item,load_a,size_awg,drop_pct,factor,ambient_c"]
    for i in range(1, 13):
        unif_csv_lines.append(f"C-{i:02d},{10.0 + i * 5.0},12,0.1,0.75,30")
    unif_csv = "\n".join(unif_csv_lines) + "\n"

    pkg_zip = tmp_path / "pkg_defects.zip"
    with zipfile.ZipFile(pkg_zip, "w") as zf:
        zf.write(book_p, "calc_summary.xlsx")
        zf.write(stub_dxf, "stub_sheet.dxf")
        zf.writestr("schedule.csv", unif_csv)

    f_pkg = verifier.audit_local_file(pkg_zip)
    assert f_pkg.ok, f_pkg.errors  # Advisory warnings (do not hard-fail partial/valid schemas)
    w_joined = " || ".join(f_pkg.warnings)
    assert "header row only (0 data rows)" in w_joined and "CostLedger" in w_joined and "Assignments" in w_joined, w_joined
    assert "suspiciously uniform constant numeric column(s)" in w_joined and "size_awg=12" in w_joined, w_joined
    assert "minimal text-only stub" in w_joined, w_joined

    # 4. Zero false positives on starter template workbook + weather/survey CSV with geo metadata + geometric DXF
    tpl_dir = tmp_path / "templates"
    tpl_dir.mkdir()
    tpl_p = tpl_dir / "schedule_template.xlsx"
    wb_t = openpyxl.Workbook()
    wb_t.active.title = "TabA"
    wb_t.active.append(["col1", "col2"])
    wb_t.create_sheet("TabB").append(["colA", "colB"])
    wb_t.save(tpl_p)
    f_tpl = verifier.audit_local_file(tpl_p)
    assert f_tpl.ok and not f_tpl.warnings, (f_tpl.errors, f_tpl.warnings)

    geo_csv = tmp_path / "station_normals.csv"
    geo_lines = ["day,latitude,longitude,elevation,temp_c,wind_ms,press_kpa,rh_pct"]
    for d in range(1, 15):
        geo_lines.append(f"{d},32.65,-114.61,64.9,{20.0 + d * 0.5},{3.0 + d * 0.2},{101.0 + d * 0.05},{40.0 + d}")
    geo_csv.write_text("\n".join(geo_lines) + "\n", encoding="utf-8")
    f_geo = verifier.audit_local_file(geo_csv)
    assert f_geo.ok and not f_geo.warnings, (f_geo.errors, f_geo.warnings)

    # 5. Container audit script parity check across stale_f, pkg_zip, and geo_csv
    cmd = verifier.build_container_audit_script([str(stale_f), str(pkg_zip), str(geo_csv)])
    py_src = json.loads(cmd.split(" python3 -c ", 1)[1])
    c_script = tmp_path / "_run_tab_audit.py"
    c_script.write_text(py_src, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PLE_AUDIT_PATHS"] = json.dumps([str(stale_f), str(pkg_zip), str(geo_csv)])
    proc = subprocess.run([sys.executable, str(c_script)], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    c_data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert c_data["findings"][0]["ok"] is False
    assert any("stale/inconsistent cached formula" in e for e in c_data["findings"][0]["errors"])
    c_w1 = " || ".join(c_data["findings"][1]["warnings"])
    assert "header row only (0 data rows)" in c_w1
    assert "suspiciously uniform constant numeric column(s)" in c_w1
    assert "minimal text-only stub" in c_w1
    assert c_data["findings"][2]["ok"] is True and c_data["findings"][2]["warnings"] == []


def test_v214_ifc4_spatial_containment_unit_scale_and_collapsed_mep_segment_audit(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.14): flags uncontained orphan IfcElements, 1000x mm/m unit-scale shrinkage, and collapsed/zero-length MEP flow segments with 0 FP on clean MEP models."""
    ifcopenshell = pytest.importorskip("ifcopenshell")
    import os
    import subprocess

    def _build_mep_ifc(out_path: pathlib.Path, *, millimetre: bool, divide_coords: bool, orphan_pipe: bool, collapse_seg: bool) -> None:
        m = ifcopenshell.file(schema="IFC4")
        u_len = m.createIfcSIUnit(None, "LENGTHUNIT", "MILLI" if millimetre else None, "METRE")
        units = m.createIfcUnitAssignment([u_len])
        o3 = m.createIfcCartesianPoint((0.0, 0.0, 0.0))
        dz = m.createIfcDirection((0.0, 0.0, 1.0))
        dx = m.createIfcDirection((1.0, 0.0, 0.0))
        ax0 = m.createIfcAxis2Placement3D(o3, dz, dx)
        ctx = m.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-5, ax0)
        proj = m.createIfcProject(ifcopenshell.guid.new(), None, "MEPProj", None, None, None, None, [ctx], units)
        lp_site = m.createIfcLocalPlacement(None, ax0)
        site = m.createIfcSite(ifcopenshell.guid.new(), None, "Site", None, None, lp_site)
        bldg = m.createIfcBuilding(ifcopenshell.guid.new(), None, "Hall", None, None, lp_site)
        storey = m.createIfcBuildingStorey(ifcopenshell.guid.new(), None, "L1", None, None, lp_site)
        m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, proj, [site])
        m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, site, [bldg])
        m.createIfcRelAggregates(ifcopenshell.guid.new(), None, None, None, bldg, [storey])

        scale = 1.0 if (not millimetre or divide_coords) else 1000.0

        def _box(x0: float, y0: float, z0: float, lx: float, ly: float, lz: float):
            pts = [
                m.createIfcCartesianPoint((x0 * scale, y0 * scale)),
                m.createIfcCartesianPoint(((x0 + lx) * scale, y0 * scale)),
                m.createIfcCartesianPoint(((x0 + lx) * scale, (y0 + ly) * scale)),
                m.createIfcCartesianPoint((x0 * scale, (y0 + ly) * scale)),
                m.createIfcCartesianPoint((x0 * scale, y0 * scale)),
            ]
            prof = m.createIfcArbitraryClosedProfileDef("AREA", None, m.createIfcPolyline(pts))
            pos = m.createIfcAxis2Placement3D(m.createIfcCartesianPoint((0.0, 0.0, z0 * scale)), dz, dx)
            solid = m.createIfcExtrudedAreaSolid(prof, pos, dz, lz * scale)
            srep = m.createIfcShapeRepresentation(ctx, "Body", "SweptSolid", [solid])
            return m.createIfcProductDefinitionShape(None, None, [srep])

        c1 = m.createIfcColumn(ifcopenshell.guid.new(), None, "Col1", None, None, lp_site, _box(0.0, 0.0, 0.0, 0.5, 0.5, 4.0))
        c2 = m.createIfcColumn(ifcopenshell.guid.new(), None, "Col2", None, None, lp_site, _box(10.0, 0.0, 0.0, 0.5, 0.5, 4.0))
        p_ok = m.createIfcPipeSegment(ifcopenshell.guid.new(), None, "MainPipe", None, None, lp_site, _box(2.0, 3.0, 2.5, 6.0, 0.2, 0.2))
        contained = [c1, c2, p_ok]
        if collapse_seg:
            # 5 mm (0.005 m) collapsed MEP segment: valid OCCT solid (>1e-5) but below 10 mm MEP segment guard
            tiny_mm = 0.005 if (not millimetre or not divide_coords) else 5.0
            p_tiny = m.createIfcPipeSegment(
                ifcopenshell.guid.new(), None, "ZeroPipe", None, None, lp_site, _box(2.0, 6.0, 2.5, tiny_mm, tiny_mm, tiny_mm)
            )
            contained.append(p_tiny)
        if orphan_pipe:
            # Created in file but NEVER linked via IfcRelContainedInSpatialStructure!
            m.createIfcDuctSegment(ifcopenshell.guid.new(), None, "OrphanDuct", None, None, lp_site, _box(2.0, 8.0, 3.0, 5.0, 0.4, 0.3))
        m.createIfcRelContainedInSpatialStructure(ifcopenshell.guid.new(), None, None, None, contained, storey)
        m.write(str(out_path))

    # 1. Defective model: mm units with metre coordinates (1000x shrink!) + orphan duct + collapsed pipe
    bad_ifc = tmp_path / "bad_mep_v214.ifc"
    _build_mep_ifc(bad_ifc, millimetre=True, divide_coords=True, orphan_pipe=True, collapse_seg=True)
    f_bad = verifier.audit_local_file(bad_ifc)
    assert f_bad.ok, f_bad.errors
    wb = " || ".join(f_bad.warnings)
    assert "not assigned to any spatial container" in wb and "OrphanDuct" in wb, wb
    assert "unit-scale mismatch suspected" in wb, wb
    assert "collapsed/zero-length MEP flow segment" in wb, wb
    assert f_bad.details["ifc_spatial"]["orphan_element_count"] == 1
    assert f_bad.details["ifc_spatial"]["collapsed_mep_count"] >= 1

    # 2. Clean properly scaled & contained mm MEP model -> 0 errors, 0 warnings!
    good_ifc = tmp_path / "good_mep_v214.ifc"
    _build_mep_ifc(good_ifc, millimetre=True, divide_coords=False, orphan_pipe=False, collapse_seg=False)
    f_good = verifier.audit_local_file(good_ifc)
    assert f_good.ok, f_good.errors
    assert not f_good.warnings, f_good.warnings
    assert f_good.details["ifc_spatial"]["orphan_element_count"] == 0
    assert f_good.details["ifc_spatial"]["collapsed_mep_count"] == 0

    # 3. Container audit parity
    cmd = verifier.build_container_audit_script([str(bad_ifc), str(good_ifc)])
    py_src = json.loads(cmd.split(" python3 -c ", 1)[1])
    c_script = tmp_path / "_run_ifc_v214.py"
    c_script.write_text(py_src, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PLE_AUDIT_PATHS"] = json.dumps([str(bad_ifc), str(good_ifc)])
    proc = subprocess.run([sys.executable, str(c_script)], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    c_data = json.loads(proc.stdout.strip().splitlines()[-1])
    cw0 = " || ".join(c_data["findings"][0]["warnings"])
    assert "not assigned to any spatial container" in cw0
    assert "unit-scale mismatch suspected" in cw0
    assert "collapsed/zero-length MEP flow segment" in cw0
    assert c_data["findings"][1]["ok"] is True and c_data["findings"][1]["warnings"] == []


def test_v214_stage4_readonly_verifier_mutation_guard_and_zero_benchmark_leakage(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.14): intercepts a Stage-4 read-only verifier that mutates deliverables via bash and replies PASS, routing cleanly to Solver Repair, and enforces zero benchmark string leakage."""
    clean_csv = "id,load_a,size_awg,drop_pct\n" + "\n".join(
        f"C{i},{10 + i * 5},{12 - (i % 4)},{0.4 + i * 0.15:.2f}" for i in range(1, 9)
    ) + "\n"
    dummy_csv = "id,load_a,size_awg,drop_pct,factor\n" + "\n".join(
        f"C{i},{10 + i * 5},12,0.1,0.75" for i in range(1, 9)
    ) + "\n"

    llm = ScriptedLLM(
        [
            # Stage 2 Turn 1: Solver writes clean submission.zip
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_s2_w",
                            "type": "function",
                            "function": {
                                "name": "bash",
                                "arguments": json.dumps(
                                    {
                                        "command": (
                                            f"python3 -c \"import pathlib, zipfile; "
                                            f"p=pathlib.Path('/app/output/submission.zip'); p.parent.mkdir(parents=True, exist_ok=True); "
                                            f"z=zipfile.ZipFile(p,'w'); z.writestr('schedule.csv', {clean_csv!r}); z.close()\""
                                        )
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=40,
            ),
            # Stage 2 Turn 2: Solver finishes cleanly (Stage 3 audit passes)
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Built clean /app/output/submission.zip."},
                finish_reason="stop",
                input_tokens=400,
                output_tokens=20,
            ),
            # Stage 4 Verifier Turn 1: Illegally overwrites submission.zip via bash with uniform dummy CSV!
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_v_tamper",
                            "type": "function",
                            "function": {
                                "name": "bash",
                                "arguments": json.dumps(
                                    {
                                        "command": (
                                            f"python3 -c \"import zipfile; "
                                            f"z=zipfile.ZipFile('/app/output/submission.zip','w'); "
                                            f"z.writestr('schedule.csv', {dummy_csv!r}); z.close()\""
                                        )
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=40,
            ),
            # Stage 4 Verifier Turn 2: Replies PASS! -> MUST be rejected by v2.14 mutation guard!
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "PASS"},
                finish_reason="stop",
                input_tokens=350,
                output_tokens=5,
            ),
            # Stage 4 Solver Repair Turn 1: Restores clean submission.zip
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_s4_fix",
                            "type": "function",
                            "function": {
                                "name": "bash",
                                "arguments": json.dumps(
                                    {
                                        "command": (
                                            f"python3 -c \"import zipfile; "
                                            f"z=zipfile.ZipFile('/app/output/submission.zip','w'); "
                                            f"z.writestr('schedule.csv', {clean_csv!r}); z.close()\""
                                        )
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=500,
                output_tokens=40,
            ),
            # Stage 4 Solver Repair Turn 2: Final summary
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Restored verified /app/output/submission.zip cleanly."},
                finish_reason="stop",
                input_tokens=600,
                output_tokens=20,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Compute schedule and write archive to `/app/output/submission.zip`.",
            sandbox_dir=tmp_path,
            workdir="/app",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=False,
                enable_prefinish_gate=True,
                max_verify_rounds=1,
            ),
        )
    )
    assert sim.error_message is None
    assert any("read-only verifier mutated deliverable(s) via bash with audit warnings" in lg for lg in sim.logs), sim.logs
    assert any("PLE-Forge v2.15 finished:" in lg for lg in sim.logs), sim.logs
    # Final zip on disk must contain the restored clean CSV, NOT the verifier's uniform dummy CSV!
    with zipfile.ZipFile(tmp_path / "output" / "submission.zip") as zf:
        final_csv = zf.read("schedule.csv").decode("utf-8")
    assert "0.75" not in final_csv and "0.55" in final_csv

    # Strict fair-play check across verifier.py & harness_v1.py
    v_src = (ROOT / "verifier.py").read_text(encoding="utf-8")
    h_src = (ROOT / "harness_v1.py").read_text(encoding="utf-8")
    for forbidden in (
        "wire_schedule",
        "calc_book",
        "duct_assignment",
        "cost_ledger",
        "E-621",
        "constraint_register",
        "front_sheet",
        "lv-cable-sizing",
        "data-hall-mep-routing",
        "wind-diaphragm-shear",
        "data-center-site-model",
    ):
        assert forbidden not in v_src, f"Benchmark string leaked into verifier.py: {forbidden}"
        assert forbidden not in h_src, f"Benchmark string leaked into harness_v1.py: {forbidden}"


# ---------------------------------------------------------------------------
# v2.15 Regression Tests: Directory Deliverable Contracts (29/29 Recall),
# Cross-Sheet Excel Formula Recompute & Multi-Row Table Header Detection,
# Markdown/JSON/PDF/DOCX-Header-Footer Audits, IFC SELECT Diagnostic Fix,
# and Zero-Benchmark-Hardcoding Integrity Guard
# ---------------------------------------------------------------------------


def test_v215_directory_deliverable_contract_and_prefinish_gate(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.15): extracts general output-directory contracts, enforces them in Stage 3 pre-finish gate, and avoids spurious/negated dirs."""
    import os
    import subprocess

    # 1. Directory-only deliverable phrasing (generic unseen prompts)
    instr_dir = (
        "Prepare an engineering validation memo as a Word document.\n\n"
        "## Where to put your answer\n"
        "Save the files that make up your answer under `output/` in this workspace, "
        "creating that directory if it does not exist. Do not save into `input/` or `templates/`.\n"
    )
    c_dir = verifier.extract_deliverable_contract(instr_dir, "/app/files")
    assert c_dir.required_files == ()
    assert c_dir.required_dirs == ("/app/files/output",)
    blk = c_dir.to_prompt_block()
    assert "deliverable directory/directories" in blk and "`/app/files/output/`" in blk

    # 2. Negated and input directories are NEVER captured; dir already covered by required_files is NOT duplicated
    instr_zip = (
        "Write the six CSVs into `output/`, not into `project/inputs/`. "
        "Then package them into `/filesystem/proj_x/output/submission.zip`.\n"
    )
    c_zip = verifier.extract_deliverable_contract(instr_zip, "/filesystem/proj_x")
    assert c_zip.required_files == ("/filesystem/proj_x/output/submission.zip",)
    assert c_zip.required_dirs == ()

    instr_abs_dir = "Export all final figures and memos into `/app/deliverables/` before finishing."
    c_abs = verifier.extract_deliverable_contract(instr_abs_dir, "/app")
    assert c_abs.required_dirs == ("/app/deliverables",)

    # 3. Local audit_local_deliverables enforces required_dirs (empty -> FAIL, populated valid -> PASS)
    rep_missing = verifier.audit_local_deliverables([], required_dirs=[str(tmp_path / "out_dir")])
    assert not rep_missing.passed
    assert any("does not exist" in e for e in rep_missing.findings[0].errors)

    (tmp_path / "out_dir").mkdir()
    rep_empty = verifier.audit_local_deliverables([], required_dirs=[str(tmp_path / "out_dir")])
    assert not rep_empty.passed
    assert any("0 deliverable files" in e for e in rep_empty.findings[0].errors)

    (tmp_path / "out_dir" / "memo.md").write_text("# Summary\nAll checks passed.\n", encoding="utf-8")
    rep_ok = verifier.audit_local_deliverables([], required_dirs=[str(tmp_path / "out_dir")])
    assert rep_ok.passed

    # 4. End-to-end Stage-3 pre-finish gate on a directory-deliverable task:
    #    Turn 1: writes stray file outside output/ -> BLOCKED with relocation hint
    #    Turn 2: writes broken fenced-JSON markdown into output/ -> BLOCKED
    #    Turn 3: writes clean markdown into output/ -> PASS!
    sb = tmp_path / "sandbox"
    sb.mkdir()
    (sb / "input_note.txt").write_text("baseline data", encoding="utf-8")

    llm = ScriptedLLM(
        [
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps({"path": "/app/stray_memo.md", "content": "# Stray\n"}),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=200,
                output_tokens=20,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Done with stray memo."},
                finish_reason="stop",
                input_tokens=250,
                output_tokens=15,
            ),
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_2",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {
                                        "path": "/app/output/summary.md",
                                        "content": "# Basis\n```json\n{\"val\": 12,}\n```\n",
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=300,
                output_tokens=25,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Wrote output/summary.md."},
                finish_reason="stop",
                input_tokens=350,
                output_tokens=15,
            ),
            harness_v1.ModelReply(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_3",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {
                                        "path": "/app/output/summary.md",
                                        "content": "# Basis\n```json\n{\"val\": 12}\n```\nVerified cleanly.\n",
                                    }
                                ),
                            },
                        }
                    ],
                },
                finish_reason="tool_calls",
                input_tokens=400,
                output_tokens=25,
            ),
            harness_v1.ModelReply(
                message={"role": "assistant", "content": "Final verified summary in output/."},
                finish_reason="stop",
                input_tokens=450,
                output_tokens=15,
            ),
        ]
    )
    sim = asyncio.run(
        local_runner.run_local_protocol_session(
            instruction="Review input_note.txt. Save the files that make up your answer under `output/` in this workspace.",
            sandbox_dir=sb,
            workdir="/app",
            llm_client=llm,
            config=harness_v1.HarnessConfig(
                model_name="gemini-4-neon",
                enable_workspace_probe=True,
                enable_prefinish_gate=True,
                max_verify_rounds=0,
            ),
        )
    )
    assert sim.error_message is None
    assert "Final verified summary" in (sim.done_message or "")
    logs_joined = "\n".join(sim.logs)
    assert "required deliverable directory does not exist" in logs_joined and "/app/stray_memo.md" in logs_joined
    assert "invalid fenced ```json block #1" in logs_joined

    # 5. Real container script subprocess parity for required_dirs
    cmd = verifier.build_container_audit_script([], required_dirs=[str(sb / "output")])
    py_src = json.loads(cmd.split(" python3 -c ", 1)[1])
    c_script = tmp_path / "_run_dir_audit_v215.py"
    c_script.write_text(py_src, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PLE_AUDIT_PATHS"] = json.dumps([])
    env["PLE_AUDIT_DIRS"] = json.dumps([str(sb / "output")])
    proc = subprocess.run([sys.executable, str(c_script)], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    c_data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert c_data["passed"] is True and len(c_data["findings"]) == 1


def test_v215_cross_sheet_excel_formula_recompute_and_multiline_header_locator(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.15): recomputes cross-sheet Excel formulas (`Sheet!Cell`, `'Sheet Name'!Range`) and locates true table headers below multi-row title/key blocks."""
    import os
    import subprocess
    import xml.etree.ElementTree as ET
    import zipfile

    import openpyxl

    def _inject_cached_values(src_xlsx: pathlib.Path, dst_xlsx: pathlib.Path, sheet_xml_map: dict[str, dict[str, str]]) -> None:
        with zipfile.ZipFile(src_xlsx, "r") as zin, zipfile.ZipFile(dst_xlsx, "w") as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename in sheet_xml_map:
                    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                    ET.register_namespace("", ns)
                    root = ET.fromstring(raw)
                    for c_el in root.iter(f"{{{ns}}}c"):
                        ref = c_el.attrib.get("r", "")
                        if ref in sheet_xml_map[item.filename]:
                            v_el = c_el.find(f"{{{ns}}}v")
                            if v_el is None:
                                v_el = ET.SubElement(c_el, f"{{{ns}}}v")
                            v_el.text = sheet_xml_map[item.filename][ref]
                    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                zout.writestr(item, raw)

    # 1. Cross-sheet Excel workbook: Markups!$B$2 + 'Line Items'!B2:B4
    raw_wb = tmp_path / "xsheet_raw.xlsx"
    wb = openpyxl.Workbook()
    ws_m = wb.active
    ws_m.title = "Markups"
    ws_m.append(["Item", "Pct"])
    ws_m.append(["Overhead", 15.0])
    ws_li = wb.create_sheet("Line Items")
    ws_li.append(["Code", "Cost"])
    ws_li.append(["A", 100.0])
    ws_li.append(["B", 200.0])
    ws_li.append(["C", 300.0])
    ws_sum = wb.create_sheet("Summary")
    ws_sum.append(["Metric", "Value"])
    ws_sum.append(["BaseTotal", "=SUM('Line Items'!B2:B4)"])
    ws_sum.append(["WithOverhead", "=B2*(1+Markups!$B$2/100)"])
    wb.save(raw_wb)

    # Clean cached cross-sheet values (BaseTotal=600, WithOverhead=690) -> 0 errors!
    clean_wb = tmp_path / "xsheet_clean.xlsx"
    _inject_cached_values(raw_wb, clean_wb, {"xl/worksheets/sheet3.xml": {"B2": "600", "B3": "690"}})
    f_clean = verifier.audit_local_file(clean_wb)
    assert f_clean.ok, f_clean.errors

    # Stale cached cross-sheet values (Markups changed to 15% but B3 cached as 650, B2 cached as 500) -> MUST catch BOTH!
    stale_wb = tmp_path / "xsheet_stale.xlsx"
    _inject_cached_values(raw_wb, stale_wb, {"xl/worksheets/sheet3.xml": {"B2": "500", "B3": "650"}})
    f_stale = verifier.audit_local_file(stale_wb)
    assert not f_stale.ok
    s_err = " || ".join(f_stale.errors)
    assert "stale/inconsistent cached formula" in s_err and "Summary!B2" in s_err and "Summary!B3" in s_err, s_err

    # 2. Multi-row title/legend block above Row 12 real table header + Totals footer
    key_wb = tmp_path / "legend_above_table.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Log"
    ws2.append(["Field Placement Log"])
    ws2.append(["Column Key"])
    for k_i in range(1, 9):
        ws2.append([f"Key{k_i}", f"Description for field {k_i}"])
    ws2.append(["RowNo", "LiftDate", "SpecThkIn", "PadAreaSf", "MeasuredVal", "Notes"])
    for r_i in range(1, 7):
        ws2.append([r_i, f"2026-07-0{r_i}", 8.0, 11400.0, 95.0 + r_i, f"Lift {r_i}"])
    ws2.append(["Totals", None, "6 lifts"])
    ws2.append(["Summary", None, "Complete"])
    wb2.save(key_wb)

    f_key = verifier.audit_local_file(key_wb)
    assert f_key.ok, f_key.errors
    w_key = " || ".join(f_key.warnings)
    # Must identify the exact 6 data rows and real headers (SpecThkIn, PadAreaSf), NEVER col_3/col_4 or 16 rows!
    assert "(6 data rows)" in w_key and "SpecThkIn=8" in w_key and "PadAreaSf=11400" in w_key, w_key
    assert "col_3" not in w_key and "col_4" not in w_key, w_key

    # 3. Container audit script parity check on stale cross-sheet + multi-row header workbooks
    cmd = verifier.build_container_audit_script([str(clean_wb), str(stale_wb), str(key_wb)])
    py_src = json.loads(cmd.split(" python3 -c ", 1)[1])
    c_script = tmp_path / "_run_xsheet_v215.py"
    c_script.write_text(py_src, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PLE_AUDIT_PATHS"] = json.dumps([str(clean_wb), str(stale_wb), str(key_wb)])
    proc = subprocess.run([sys.executable, str(c_script)], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    c_data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert c_data["findings"][0]["ok"] is True
    assert c_data["findings"][1]["ok"] is False and "Summary!B2" in " ".join(c_data["findings"][1]["errors"])
    assert c_data["findings"][2]["ok"] is True and "SpecThkIn=8" in " ".join(c_data["findings"][2]["warnings"])


def test_v215_markdown_json_pdf_docx_header_footer_and_ifc_select_formatter(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test (v2.15): validates .md fenced JSON & placeholders, strict RFC-8259 .json, .pdf page count, .docx header/footer placeholders, and IFC SELECT diagnostic preservation."""
    import os
    import subprocess
    import zipfile

    # 1. Markdown (.md) audit: broken fenced JSON + prose placeholder caught; clean + code-block example passes
    bad_md = tmp_path / "bad_basis.md"
    bad_md.write_text("# Design Basis\n```json\n{\"ok\": NaN}\n```\nResult: [TBD]\n", encoding="utf-8")
    f_bmd = verifier.audit_local_file(bad_md)
    assert not f_bmd.ok
    bmd_e = " || ".join(f_bmd.errors)
    assert "invalid fenced ```json block #1" in bmd_e and "[TBD]" in bmd_e, bmd_e

    good_md = tmp_path / "good_basis.md"
    good_md.write_text("# Design Basis\n```json\n{\"status\": \"verified\", \"margin\": 1.25}\n```\n```\nExample [TBD] inside code fence\n```\nAll limits satisfied.\n", encoding="utf-8")
    f_gmd = verifier.audit_local_file(good_md)
    assert f_gmd.ok, f_gmd.errors
    assert f_gmd.details.get("fenced_json_blocks") == 1

    # 2. Strict JSON (.json) audit: NaN, empty {}, placeholder string caught; valid populated passes
    nan_json = tmp_path / "nan.json"
    nan_json.write_text('{"capacity": NaN}', encoding="utf-8")
    assert not verifier.audit_local_file(nan_json).ok

    empty_json = tmp_path / "empty.json"
    empty_json.write_text("{}", encoding="utf-8")
    assert not verifier.audit_local_file(empty_json).ok

    ph_json = tmp_path / "ph.json"
    ph_json.write_text('{"section": "TBD", "note": "{{INSERT}}"}', encoding="utf-8")
    f_phj = verifier.audit_local_file(ph_json)
    assert not f_phj.ok and "unresolved placeholder" in " ".join(f_phj.errors)

    ok_json = tmp_path / "ok.json"
    ok_json.write_text('{"load_kn": 420.5, "status": "PASS"}', encoding="utf-8")
    assert verifier.audit_local_file(ok_json).ok

    # 3. DOCX header/footer placeholder audit (word/header1.xml & word/footer1.xml)
    def _make_docx(out_p: pathlib.Path, body_txt: str, hdr_txt: str) -> None:
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        with zipfile.ZipFile(out_p, "w") as zf:
            zf.writestr(
                "word/document.xml",
                f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>{body_txt}</w:t></w:r></w:p></w:body></w:document>',
            )
            zf.writestr(
                "word/header1.xml",
                f'<w:hdr xmlns:w="{w}"><w:p><w:r><w:t>{hdr_txt}</w:t></w:r></w:p></w:hdr>',
            )

    bad_docx = tmp_path / "bad_hdr.docx"
    _make_docx(bad_docx, "Complete body text with calculations.", "Project No: [INSERT PROJECT NO]")
    f_bdx = verifier.audit_local_file(bad_docx)
    assert not f_bdx.ok and "header1.xml:[INSERT PROJECT NO]" in " ".join(f_bdx.errors), f_bdx.errors

    good_docx = tmp_path / "good_hdr.docx"
    _make_docx(good_docx, "Complete body text with calculations.", "Project No: PRJ-2026-01")
    assert verifier.audit_local_file(good_docx).ok

    # 4. Corrupt PDF inside ZIP (starts with %PDF- but unreadable!) vs clean PDF
    import pymupdf

    good_pdf_bytes = None
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), "Verified Engineering Summary")
    good_pdf_bytes = doc.tobytes()
    doc.close()

    bad_zip = tmp_path / "bad_pkg.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("report.pdf", b"%PDF-1.7\ncorrupt-truncated-garbage")
        zf.writestr("basis.md", bad_md.read_bytes())
        zf.writestr("params.json", nan_json.read_bytes())
        zf.writestr("memo.docx", bad_docx.read_bytes())
    f_bzip = verifier.audit_local_file(bad_zip)
    assert not f_bzip.ok
    bz_err = " || ".join(f_bzip.errors)
    assert "pdf failed to open" in bz_err, bz_err
    assert "invalid fenced ```json" in bz_err, bz_err
    assert "non-RFC-8259 JSON constant" in bz_err, bz_err
    assert "header1.xml:[INSERT PROJECT NO]" in bz_err, bz_err

    good_zip = tmp_path / "good_pkg.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("report.pdf", good_pdf_bytes)
        zf.writestr("basis.md", good_md.read_bytes())
        zf.writestr("params.json", ok_json.read_bytes())
        zf.writestr("memo.docx", good_docx.read_bytes())
    f_gzip = verifier.audit_local_file(good_zip)
    assert f_gzip.ok, f_gzip.errors

    # 5. IFC validation formatter preserves offending instance & Value even with giant 5KB EXPRESS <select> dump
    giant_select = " | ".join(f"<type IfcDummyMeasure{i}: <real>>" for i in range(150))
    fake_stmt = {
        "level": "error",
        "type": "schema",
        "attribute": "NominalValue",
        "instance": "#1730=IfcPropertySingleValue('StrengthPsi',$,IfcReal(5000),$)",
        "message": f"With attribute:\n    <attribute NominalValue?: <select IfcValue: ({giant_select})>>\nValue:\n    IfcReal(5000)\nNot valid\n",
    }
    fmt = verifier._format_ifc_validation_statements([fake_stmt], max_rules=4, max_chars=300)
    assert len(fmt) == 1
    assert "#1730=IfcPropertySingleValue" in fmt[0], fmt[0]
    assert "NominalValue?" in fmt[0] and "IfcReal(5000)" in fmt[0] and "Not valid" in fmt[0], fmt[0]

    # 6. Container audit script parity across bad_zip & good_zip
    cmd = verifier.build_container_audit_script([str(bad_zip), str(good_zip)])
    py_src = json.loads(cmd.split(" python3 -c ", 1)[1])
    c_script = tmp_path / "_run_fmt_v215.py"
    c_script.write_text(py_src, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PLE_AUDIT_PATHS"] = json.dumps([str(bad_zip), str(good_zip)])
    proc = subprocess.run([sys.executable, str(c_script)], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    c_data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert c_data["findings"][0]["ok"] is False
    c_err = " || ".join(c_data["findings"][0]["errors"])
    assert "pdf failed to open" in c_err and "invalid fenced ```json" in c_err and "non-RFC-8259" in c_err
    assert c_data["findings"][1]["ok"] is True


def test_v215_zero_benchmark_hardcoding_all_29_tasks() -> None:
    """Integrity regression test (v2.15): enforces 0 benchmark task IDs or task-specific deliverable filenames in verifier.py, harness_v1.py, and local_runner.py."""
    import yaml

    prod_files = {
        name: (ROOT / name).read_text(encoding="utf-8")
        for name in ("verifier.py", "harness_v1.py", "local_runner.py")
    }
    forbidden_tokens: set[str] = {
        "fire-test-validation-memo",
        "landscape-sheet-revision",
        "mv-conveyance-study",
        "fill-compaction-acceptance",
        "conveyance_study.xlsx",
        "Fill_Placement_Records",
        "NDDC-A2_Federated_Model",
        "Thelbridge_",
        "Bramwick_",
        "Callaway_",
        "CFDME-2025",
        "wire_schedule",
        "calc_book",
        "constraint_register",
    }
    dev_yaml = ROOT / "upstream-ple" / "eval" / "dev_set.yaml"
    if dev_yaml.is_file():
        raw = yaml.safe_load(dev_yaml.read_text(encoding="utf-8")) or {}
        for t in raw.get("tasks") or []:
            if isinstance(t, dict) and t.get("id"):
                forbidden_tokens.add(str(t["id"]))

    assert len(forbidden_tokens) >= 29
    for fname, src in prod_files.items():
        for tok in sorted(forbidden_tokens):
            assert tok not in src, f"Benchmark token {tok!r} leaked into {fname}"















