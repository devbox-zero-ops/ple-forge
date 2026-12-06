# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Deterministic engineering deliverable verification and frozen-price cost accounting.

Fair-play note: This module contains strictly general-purpose engineering checks
(file existence, archive/CAD/BIM/spreadsheet/document integrity, Excel formula
error detection, Python syntax verification, and frozen model pricing). It never
fingerprints or hardcodes any benchmark task.
"""

from __future__ import annotations

import ast
import csv
import dataclasses
import importlib
import inspect
import io
import json
import math
import os
import pathlib
import posixpath
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

# Frozen Stage 2 competition pricing (USD per 1M tokens) from official Kaggle
# announcement (Discussion #761530, Addison Howard, Kaggle Staff).
# Format: (input_per_1m, output_per_1m, cached_input_per_1m_or_none)
FROZEN_PRICING: dict[str, tuple[float, float, float | None]] = {
    "gemini-4-carbon": (4.00, 20.00, 0.20),
    "gemini-4-neon": (3.00, 15.00, 0.15),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-4-argon": (4.00, 20.00, 0.20),
    "gemini-3.8-flash": (1.50, 7.50, 0.15),
    "gemini-3.1-pro-preview": (2.00, 12.00, 0.20),
    "gemma-4-26b": (0.15, 0.60, 0.015),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "gpt-oss-120b": (0.09, 0.36, None),
    "glm-5.2": (1.40, 4.40, 0.14),
    "llama-4-maverick": (0.35, 1.15, None),
}

# Gemini 3.1 Pro >200k prompt context tier from Discussion #761530.
GEMINI_31_PRO_OVER_200K = (4.00, 18.00, 0.40)

EXCEL_ERROR_TOKENS = frozenset({
    "#REF!",
    "#DIV/0!",
    "#VALUE!",
    "#NAME?",
    "#N/A",
    "#NUM!",
    "#NULL!",
})
PLACEHOLDER_CELL_RE = re.compile(r"^\s*(tbd|tba|todo|xxx+|\?\?\+)\s*$", re.I)
INLINE_TEMPLATE_PLACEHOLDER_RE = re.compile(
    r"(?:\[\s*(?:tbd|tba|todo|xxx+|insert\b[^\]]{0,40})\s*\]"
    r"|<<\s*(?:tbd|tba|todo|insert\b[^>]{0,40})\s*>>"
    r"|\{\{\s*[A-Za-z0-9_.-]{2,40}\s*\}\})",
    re.I,
)

MAX_DELIVERABLE_BYTES = 95 * 1024 * 1024  # 95 MiB (kit/artifacts.py limit)

_DELIVERABLE_EXTS = (
    ".zip",
    ".ifc",
    ".dxf",
    ".docx",
    ".xlsx",
    ".pdf",
    ".py",
    ".json",
    ".csv",
    ".md",
    ".txt",
)

# Regex capturing explicit output file paths mentioned in instructions, e.g.
# `/app/hello.txt`, `/filesystem/.../output/submission.zip`, `submission/model.ifc`,
# `output/solution.py`.
_PATH_TOKEN_RE = re.compile(
    r"(?:^|[\s`\"'(])"
    r"((?:/[A-Za-z0-9._/@+-]+|(?:output|submission|deliverables?)/[A-Za-z0-9._/@+-]+)"
    r"\.(?:zip|ifc|dxf|docx|xlsx|pdf|py|json|csv|md|txt))"
    r"(?=$|[\s`\"'),.;:])"
)

# Phrases that strongly signal a deliverable target path vs an input reference file.
_TARGET_CONTEXT_RE = re.compile(
    r"(?:write|save|deliver|output|create|generate|produce|submit|place|put|store|export|return)"
    r"[^\n]{0,180}",
    re.IGNORECASE,
)

# Bare or relative-subdirectory deliverable filenames explicitly named after strong
# output-naming cues, e.g. `Save it as Report_RevA.docx`, `saved as Correspondence/Memo.docx`,
# or `document named Screen_Memo.docx`.
_BARE_OUTPUT_FILE_RE = re.compile(
    r"(?:saved?(?:\s+(?:it|this|the\s+\w+))?\s+as"
    r"|filed(?:\s+(?:it|this))?\s+as"
    r"|return(?:\s+your\s+work)?\s+as\s+(?:a\s+)?(?:single\s+)?(?:\w+\s+){0,3}?(?:named|called)"
    r"|(?:document|file|memo|report|workbook|spreadsheet|script|archive)\s+(?:named|called)"
    r"|deliver(?:\s+it)?\s+as"
    r"|write(?:\s+it)?\s+(?:as|to))\s+[`\"']?"
    r"((?:[A-Za-z0-9._-]+/)*[A-Za-z0-9][A-Za-z0-9._-]{2,120}\.(?:zip|ifc|dxf|docx|xlsx|pdf|py|json|csv|md|txt))"
    r"[`\"']?(?=$|[\s.,;:)])",
    re.IGNORECASE,
)

# Advisory/optional phrasing around a mentioned path so optional side files
# never block completion in the deterministic pre-finish gate.
_OPTIONAL_CONTEXT_RE = re.compile(
    r"\b(?:optional(?:\s+side\s+file)?|you\s+may\s+(?:also\s+)?write|may\s+write|"
    r"if\s+desired|if\s+provided|not\s+a\s+gate\s+failure|absence\s+is\s+not|"
    r"not\s+required)\b",
    re.IGNORECASE,
)

# Explicit deliverable directory directives, e.g. `Save the files that make up your answer
# under \`output/\` in this workspace` or `write deliverables into /app/output/`.
_OUTPUT_DIR_RE = re.compile(
    r"(?:save|write|place|put|deliver|store|export|output)"
    r"[^\n.;]{0,100}\b(?:under|into|in|to)\s+[`\"']?"
    r"((?:/[A-Za-z0-9._/@+-]+|(?:output|submission|deliverables?)(?:/[A-Za-z0-9._/@+-]*)?)/)"
    r"[`\"']?(?=$|[\s.,;:)])",
    re.IGNORECASE,
)
_INPUT_DIR_SEGMENTS = frozenset({
    "templates",
    "template",
    "starters",
    "starter",
    "project",
    "docs",
    "reference",
    "references",
    "inputs",
    "input",
    "tmp",
    "criteria",
})
_NEGATED_DIR_PRE_RE = re.compile(
    r"\b(?:not|never|do\s+not|don't)\s+(?:under|into|in|to)\s+[`\"']?$",
    re.IGNORECASE,
)

_CSV_NONFINITE_RE = re.compile(r"^\s*(?:nan|[+-]?inf(?:inity)?)\s*$", re.I)

_XLSX_TEMPLATE_DIR_RE = re.compile(r"(?:^|[\\/])(?:templates?|starters?|forms?)(?:[\\/]|$)", re.I)
_XLSX_TEMPLATE_NAME_RE = re.compile(r"(?:^|[_\-\s])(template|blank|starter|form)(?:[_\-\s]|$)", re.I)
_XLSX_ID_COL_RE = re.compile(
    r"^(?:id|no|num|number|index|idx|row|seq|phase|year|rev|revision|code|flag|status|"
    r"type|class|tier|level|grade|item|line|sheet|zone|mark|tag|"
    r"latitude|longitude|lat|lon|lng|elevation|altitude|hour|day|month|station)$"
    r"|(?:^|_)(?:id|no|idx|code|flag|phase|year|rev|num)$",
    re.I,
)
_XLSX_DEFAULT_BLANK_SHEETS = frozenset({"sheet", "sheet1"})
_IFC_MEP_FLOW_SEGMENT_TYPES = frozenset({
    "IfcPipeSegment",
    "IfcDuctSegment",
    "IfcCableSegment",
    "IfcCableCarrierSegment",
    "IfcFlowSegment",
})
_IFC_CORE_API_FUNCS: tuple[str, ...] = (
    "project.create_file",
    "unit.assign_unit",
    "context.add_context",
    "root.create_entity",
    "aggregate.assign_object",
    "spatial.assign_container",
    "geometry.edit_object_placement",
    "geometry.add_profile_representation",
    "geometry.add_mesh_representation",
    "geometry.assign_representation",
    "pset.add_pset",
    "pset.edit_pset",
)

_IFC_CIRCULATION_HINT_RE = re.compile(
    r"(?:^|[^a-z])(road|roadway|pavement|corridor|driveway|lane|walkway|sidewalk|"
    r"apron|parking|circulation|pad|haul|pathway|access[_\s-]?way|fire[_\s-]?lane)(?:$|[^a-z])",
    re.I,
)
_IFC_BUILDING_HINT_RE = re.compile(
    r"(?:^|[^a-z])(building|massing|facility|hall|plant|structure|block|wing|annex|tower)(?:$|[^a-z])",
    re.I,
)
_IFC_CIRCULATION_TYPES = frozenset({
    "IfcRoad",
    "IfcRoadPart",
    "IfcPavement",
    "IfcCourse",
    "IfcCivilElement",
    "IfcGeographicElement",
    "IfcTransportElement",
    "IfcBridge",
    "IfcBridgePart",
    "IfcRailway",
    "IfcRailwayPart",
})
_IFC_STRUCTURAL_TYPES = frozenset({
    "IfcBeam",
    "IfcBeamStandardCase",
    "IfcColumn",
    "IfcColumnStandardCase",
    "IfcSlab",
    "IfcSlabStandardCase",
    "IfcWall",
    "IfcWallStandardCase",
    "IfcFooting",
    "IfcPile",
    "IfcMember",
    "IfcMemberStandardCase",
    "IfcPlate",
    "IfcPlateStandardCase",
    "IfcRoof",
    "IfcStair",
    "IfcStairFlight",
    "IfcRamp",
    "IfcRampFlight",
    "IfcRailing",
})
_IFC_SPATIAL_ZONE_TYPES = frozenset({
    "IfcSpace",
    "IfcZone",
    "IfcOpeningElement",
    "IfcOpeningStandardCase",
    "IfcVirtualElement",
    "IfcGrid",
    "IfcAnnotation",
    "IfcBuildingStorey",
})
_IFC_FINISH_TYPES = frozenset({
    "IfcCovering",
    "IfcDoor",
    "IfcDoorStandardCase",
    "IfcWindow",
    "IfcWindowStandardCase",
    "IfcCurtainWall",
})
_IFC_MAX_GEOM_PRODUCTS = 500
_IFC_GEOM_TIME_BUDGET_SEC = 12.0


def normalize_model_key(model_name: str) -> str:
    """Normalizes `google-cloud/<id>`, `models/<id>`, or suffixed IDs into a `FROZEN_PRICING` key."""
    key = (model_name or "").strip().lower()
    if "/" in key:
        key = key.split("/", 1)[1]
    if key in FROZEN_PRICING:
        return key
    # Match longest known pricing key prefix followed by `-` or `_` (e.g., `gemma-4-26b-a4b-it` -> `gemma-4-26b`).
    for cand in sorted(FROZEN_PRICING.keys(), key=len, reverse=True):
        if key.startswith(cand + "-") or key.startswith(cand + "_"):
            return cand
    return key


def estimate_cost_usd(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
) -> float:
    """Computes frozen competition cost in USD for a single model call.

    Per `docs/protocol.md` & `sample_submissions/hermes-opus/serve.py`,
    `input_tokens` includes cached prompt tokens (`cache_read_tokens`), so
    uncached input tokens = `max(0, input_tokens - cache_read_tokens)`.
    """
    key = normalize_model_key(model_name)
    pricing = FROZEN_PRICING.get(key)
    if pricing is None:
        return 0.0
    if key == "gemini-3.1-pro-preview" and input_tokens > 200_000:
        in_rate, out_rate, cache_rate = GEMINI_31_PRO_OVER_200K
    else:
        in_rate, out_rate, cache_rate = pricing

    total_in = max(0, int(input_tokens))
    cached = min(total_in, max(0, int(cache_read_tokens)))
    out_tok = max(0, int(output_tokens))

    if cache_rate is None:
        in_cost = (total_in / 1_000_000.0) * in_rate
    else:
        uncached = total_in - cached
        in_cost = (uncached / 1_000_000.0) * in_rate + (
            cached / 1_000_000.0
        ) * cache_rate
    out_cost = (out_tok / 1_000_000.0) * out_rate
    return round(in_cost + out_cost, 6)


@dataclasses.dataclass(frozen=True)
class DeliverableContract:
    """Extracted expected deliverable paths & directories from a task prompt."""

    workdir: str
    required_files: tuple[str, ...]
    expected_extensions: tuple[str, ...]
    optional_files: tuple[str, ...] = ()
    required_dirs: tuple[str, ...] = ()

    def to_prompt_block(self) -> str:
        """Formats the contract as a compact prompt checklist."""
        if not self.required_files and not self.required_dirs and not self.optional_files:
            return (
                "No single hard-coded file path was auto-extracted; carefully"
                " verify the exact deliverable path(s), filenames, and formats"
                " stated in the task instruction and project docs (e.g. task.md)."
            )
        lines: list[str] = []
        if self.required_files:
            lines.append("Auto-detected candidate deliverable path(s) to verify before finishing:")
            for p in self.required_files:
                lines.append(f"  - `{p}`")
        if self.required_dirs:
            lines.append("Auto-detected candidate deliverable directory/directories to populate and verify before finishing:")
            for d in self.required_dirs:
                lines.append(f"  - `{d.rstrip('/')}/`")
        if self.optional_files:
            lines.append("Optional/default side path(s) mentioned (not required to pass pre-finish gate):")
            for p in self.optional_files:
                lines.append(f"  - `{p}`")
        return "\n".join(lines)


def _resolve_posix(path: str, workdir: str) -> str:
    if path.startswith("/"):
        return posixpath.normpath(path)
    return posixpath.normpath(posixpath.join(workdir or "/", path))


def _is_optional_mention(instruction: str, token: str) -> bool:
    """Returns True if every mention of `token` in `instruction` is inside an optional/default-arg context."""
    text = instruction or ""
    matches = [m for m in re.finditer(re.escape(token), text)]
    if not matches:
        return False
    for m in matches:
        start = max(0, m.start() - 160)
        end = min(len(text), m.end() + 140)
        window = text[start:end]
        # Check if this occurrence is clearly optional or a parenthetical CLI default like `(default output/model.ifc)`
        pre = text[max(0, m.start() - 40) : m.start()]
        is_cli_default = bool(re.search(r"\(\s*default\s+[`\"']?$", pre, re.I))
        is_opt = bool(_OPTIONAL_CONTEXT_RE.search(window))
        if not (is_opt or is_cli_default):
            return False
    return True


def extract_deliverable_contract(
    instruction: str, workdir: str = "/app"
) -> DeliverableContract:
    """Extracts candidate required and optional deliverable paths from a task instruction.

    Prioritizes paths appearing in explicit output/write/deliver clauses,
    bare filenames after strong output-naming cues (`Save it as ...`), and
    paths under `output/` or `submission/`, while filtering out reference docs
    and classifying explicitly optional or CLI-default paths separately.
    """
    candidates: list[str] = []
    optionals: list[str] = []

    def _add(raw: str, *, force_optional: bool = False) -> None:
        cleaned = raw.strip().rstrip(".,;:")
        base = posixpath.basename(cleaned).lower()
        if base in ("task.md", "readme.md", "instructions.md") or "template" in base:
            return
        resolved = _resolve_posix(cleaned, workdir)
        is_opt = force_optional or _is_optional_mention(instruction or "", cleaned)
        if is_opt:
            if resolved not in candidates and resolved not in optionals:
                optionals.append(resolved)
        else:
            if resolved in optionals:
                optionals.remove(resolved)
            if resolved not in candidates:
                candidates.append(resolved)

    # Pass 1: paths inside explicit write/deliver/save/submit clauses.
    for clause in _TARGET_CONTEXT_RE.findall(instruction or ""):
        for match in _PATH_TOKEN_RE.findall(clause):
            _add(match)

    # Pass 2: explicit bare filenames after strong output-naming cues (e.g. `Save it as Report.docx`).
    for match in _BARE_OUTPUT_FILE_RE.findall(instruction or ""):
        _add(match)

    # Pass 3: explicit output/ or submission/ relative or absolute targets.
    for match in _PATH_TOKEN_RE.findall(instruction or ""):
        low = match.lower()
        if (
            "/output/" in low
            or low.startswith("output/")
            or "/submission/" in low
            or low.startswith("submission/")
            or low.endswith("submission.zip")
            or low.endswith("model.ifc")
            or low.endswith("solution.py")
        ):
            _add(match)

    # Check if instruction explicitly names a project subdir (e.g. `/filesystem/<proj>`),
    # and resolve bare `output/submission.zip` relative to that project dir too.
    proj_dir_match = re.search(
        r"working in\s+`?(/[A-Za-z0-9._/@+-]+)`?", instruction or "", re.I
    )
    if proj_dir_match:
        proj_dir = proj_dir_match.group(1).rstrip("/")
        rel_marker = posixpath.join(workdir or "/app", "output/")

        def _rewrite_list(items: list[str]) -> list[str]:
            out: list[str] = []
            for p in items:
                if p.startswith(rel_marker) and proj_dir != (workdir or "/app"):
                    alt = posixpath.normpath(
                        posixpath.join(proj_dir, p[len((workdir or "/app").rstrip("/")) + 1 :])
                    )
                    if alt not in out:
                        out.append(alt)
                elif p not in out:
                    out.append(p)
            return out

        candidates = _rewrite_list(candidates)
        optionals = [p for p in _rewrite_list(optionals) if p not in candidates]

    # Pass 4: explicit deliverable directories (e.g., `Save the files ... under \`output/\``)
    # when not already covered by a concrete file path inside that directory.
    req_dirs: list[str] = []
    instr_text = instruction or ""
    wd_norm = posixpath.normpath(workdir or "/app").rstrip("/") or "/"
    proj_dir = proj_dir_match.group(1).rstrip("/") if proj_dir_match else None
    for m_dir in _OUTPUT_DIR_RE.finditer(instr_text):
        raw_dir = m_dir.group(1).strip()
        pre_ctx = instr_text[max(0, m_dir.start(1) - 36) : m_dir.start(1)]
        if _NEGATED_DIR_PRE_RE.search(pre_ctx):
            continue
        segs = [s.lower() for s in raw_dir.strip("/").split("/") if s]
        if not segs or any(seg in _INPUT_DIR_SEGMENTS for seg in segs):
            continue
        if _is_optional_mention(instr_text, raw_dir):
            continue
        if raw_dir.startswith("/"):
            res_dir = posixpath.normpath(raw_dir)
        else:
            base_dir = (
                proj_dir
                if (proj_dir and raw_dir.lower().startswith(("output/", "submission/", "deliverable")))
                else (workdir or "/app")
            )
            res_dir = posixpath.normpath(posixpath.join(base_dir, raw_dir))
        if res_dir in ("/", wd_norm):
            continue
        dir_prefix = res_dir.rstrip("/") + "/"
        if any(rf.startswith(dir_prefix) for rf in candidates):
            continue
        if res_dir not in req_dirs:
            req_dirs.append(res_dir)

    exts = tuple(
        sorted({posixpath.splitext(p)[1].lower() for p in candidates if "." in posixpath.basename(p)})
    )
    return DeliverableContract(
        workdir=workdir or "/app",
        required_files=tuple(candidates),
        expected_extensions=exts,
        optional_files=tuple(optionals),
        required_dirs=tuple(req_dirs),
    )


@dataclasses.dataclass
class ArtifactFinding:
    """Single deterministic audit finding for one file."""

    path: str
    ok: bool
    size: int = 0
    errors: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)
    details: dict[str, Any] = dataclasses.field(default_factory=dict)


def format_ifc_spatial_summary(
    spatial: dict[str, Any], max_items: int = 20
) -> list[str]:
    """Formats a compact general-purpose IFC4 spatial geometry table for audit reports and cold verifiers."""
    prods = spatial.get("products") or []
    cross_ov = spatial.get("cross_category_overlaps") or []
    clashes_3d = spatial.get("clashes_3d") or []
    if not prods and not cross_ov and not clashes_3d:
        return []
    u = spatial.get("unit_scale_m")
    u_str = f"unit_scale_m={u:g}" if isinstance(u, (int, float)) else "unit_scale_m=unknown"
    ext = spatial.get("scene_extent_m")
    ext_str = f", scene_extent={ext:.2f}m" if isinstance(ext, (int, float)) else ""
    total_n = int(spatial.get("product_count") or len(prods))
    fam_counts = spatial.get("family_counts") or {}
    fam_str = ""
    if isinstance(fam_counts, dict) and fam_counts:
        parts = [f"{k}={v}" for k, v in sorted(fam_counts.items()) if v]
        if parts:
            fam_str = f" [{', '.join(parts)}]"
    lines = [f"IFC Spatial Geometry Summary ({u_str}, {total_n} Body product(s){ext_str}){fam_str}:"]
    for item in prods[:max_items]:
        bb = item.get("bbox") or [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        st = int(item.get("storeys") or 0)
        st_s = f", storeys={st}" if st else ""
        fam = item.get("family")
        fam_tag = f"[{fam}] " if fam else ""
        lines.append(
            f"  - {fam_tag}{item.get('type', 'IfcProduct')} '{item.get('name', '?')}': "
            f"bbox=[{bb[0]:.2f},{bb[1]:.2f},{bb[2]:.2f}..{bb[3]:.2f},{bb[4]:.2f},{bb[5]:.2f}] "
            f"size={item.get('dx', 0.0):.2f}x{item.get('dy', 0.0):.2f}x{item.get('dz', 0.0):.2f}m "
            f"area={item.get('area_m2', 0.0):.2f}m2{st_s}"
        )
    if len(prods) > max_items:
        lines.append(f"  - ... ({len(prods) - max_items} additional Body product(s) omitted)")
    overlaps = spatial.get("overlaps") or []
    if overlaps:
        ov_s = ", ".join(f"{o['a']}<->{o['b']}({o['area_m2']:.2f}m2)" for o in overlaps[:6])
        lines.append(f"  - Same-category 2D overlaps ({len(overlaps)}): {ov_s}")
    if cross_ov:
        total_co = int(spatial.get("cross_category_overlap_count") or len(cross_ov))
        co_s = ", ".join(
            f"{o['a']}[{o.get('a_family', '?')}]<->{o['b']}[{o.get('b_family', '?')}]({o['area_m2']:.2f}m2)"
            for o in cross_ov[:10]
        )
        lines.append(f"  - Cross-category 2D overlaps ({total_co}): {co_s}")
    if clashes_3d:
        total_c3 = int(spatial.get("clash_3d_count") or len(clashes_3d))
        c3_s = ", ".join(
            f"{c['a']}<->{c['b']}({c.get('ox', 0):.2f}x{c.get('oy', 0):.2f}x{c.get('oz', 0):.2f}m)"
            for c in clashes_3d[:10]
        )
        lines.append(f"  - 3D hard clashes ({total_c3}, showing top {min(len(clashes_3d), 10)}): {c3_s}")
    closest = spatial.get("closest_pairs") or []
    if closest:
        cl_s = ", ".join(f"{c['a']}<->{c['b']}={c['clearance_m']:.2f}m" for c in closest[:5])
        lines.append(f"  - Closest pairwise XY clearances: {cl_s}")
    orph = int(spatial.get("orphan_element_count") or 0)
    if orph > 0:
        lines.append(f"  - Uncontained orphan IfcElement(s): {orph} (missing spatial containment)")
    coll = int(spatial.get("collapsed_mep_count") or 0)
    if coll > 0:
        lines.append(f"  - Collapsed/zero-length MEP segment(s): {coll}")
    return lines


@dataclasses.dataclass
class AuditReport:
    """Aggregate result of deterministic pre-finish deliverable verification."""

    passed: bool
    findings: list[ArtifactFinding]

    def summary(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        lines = [f"Deterministic Pre-Finish Audit: {status}"]
        for f in self.findings:
            mark = "OK" if f.ok else "ERR"
            lines.append(f"  [{mark}] {f.path} ({f.size} bytes)")
            spatial = (f.details or {}).get("ifc_spatial")
            if isinstance(spatial, dict):
                for sl in format_ifc_spatial_summary(spatial):
                    lines.append(f"       {sl}")
            for err in f.errors:
                lines.append(f"       ERROR: {err}")
            for warn in f.warnings:
                lines.append(f"       WARN: {warn}")
        return "\n".join(lines)


def _normalize_xlsx_stem(name_or_path: str) -> str:
    """Normalizes an `.xlsx` filename stem by stripping generic template/starter affixes."""
    base = posixpath.basename(str(name_or_path).replace("\\", "/")).lower()
    if base.endswith(".xlsx"):
        base = base[:-5]
    cleaned = re.sub(r"(?:^|[_\-\s]+)(?:template|blank|starter|form)(?=$|[_\-\s]+)", "_", base)
    cleaned = re.sub(r"[_\-\s]+", "_", cleaned).strip("_")
    return cleaned or base


def _is_template_xlsx_path(path_str: str) -> bool:
    """Returns True if a workspace `.xlsx` path clearly represents a starter/template workbook."""
    norm = str(path_str).replace("\\", "/")
    base = posixpath.basename(norm)
    stem = base[:-5] if base.lower().endswith(".xlsx") else base
    return bool(_XLSX_TEMPLATE_DIR_RE.search(norm) or _XLSX_TEMPLATE_NAME_RE.search(stem))


def _read_xlsx_template_meta(path: pathlib.Path) -> dict[str, Any] | None:
    """Extracts worksheet names (and optional top-row headers) from a starter `.xlsx` file."""
    try:
        if not path.is_file() or path.stat().st_size == 0 or path.stat().st_size > 25 * 1024 * 1024:
            return None
        sheets: list[str] = []
        headers: dict[str, list[str]] = {}
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            sheets = list(wb.sheetnames[:30])
            for sn in sheets[:20]:
                ws = wb[sn]
                for r_idx, row in enumerate(ws.iter_rows(min_row=1, max_row=5, max_col=30, values_only=True), start=1):
                    strs = [str(v).strip() for v in row if isinstance(v, str) and v.strip()]
                    if len(strs) >= 2 or (r_idx == 1 and strs):
                        headers[sn] = strs[:25]
                        break
            wb.close()
        except ImportError:
            with zipfile.ZipFile(path, "r") as zf:
                if "xl/workbook.xml" in zf.namelist():
                    xroot = ET.fromstring(zf.read("xl/workbook.xml"))
                    sheets = [
                        el.attrib.get("name", "")
                        for el in xroot.iter()
                        if el.tag.endswith("}sheet") or el.tag == "sheet"
                    ]
                    sheets = [s for s in sheets if s][:30]
        if not sheets:
            return None
        return {"path": str(path), "sheets": sheets, "headers": headers}
    except Exception:
        return None


def _discover_local_xlsx_templates(target_path: pathlib.Path) -> list[dict[str, Any]]:
    """Auto-discovers starter template `.xlsx` files in sibling/parent `templates/` directories (<= 2 levels up)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        target_real = os.path.realpath(str(target_path))
    except OSError:
        target_real = str(target_path)
    cur = target_path.parent
    for _ in range(3):
        if not cur or not cur.exists() or cur == cur.parent:
            break
        cand_dirs = [cur]
        for sub_name in ("templates", "template", "starters", "starter", "forms"):
            sd = cur / sub_name
            if sd.is_dir():
                cand_dirs.append(sd)
        for d in cand_dirs:
            try:
                for p in sorted(d.glob("*.xlsx")):
                    rp = os.path.realpath(str(p))
                    if rp == target_real or rp in seen:
                        continue
                    if not _is_template_xlsx_path(str(p)):
                        continue
                    meta = _read_xlsx_template_meta(p)
                    if meta is not None:
                        seen.add(rp)
                        out.append(meta)
            except OSError:
                pass
        cur = cur.parent
    return out


def _normalize_template_baselines(
    template_baselines: dict[str, list[str]] | list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if not template_baselines:
        return []
    if isinstance(template_baselines, dict):
        return [
            {"path": str(k), "sheets": list(v), "headers": {}}
            for k, v in template_baselines.items()
            if isinstance(v, (list, tuple)) and v
        ]
    out: list[dict[str, Any]] = []
    for item in template_baselines:
        if isinstance(item, dict) and item.get("sheets"):
            out.append(item)
    return out


def _match_xlsx_template(
    source_path: str | None,
    member_name: str,
    baselines: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Matches a deliverable `.xlsx` against Turn-0 workspace baselines (exact overwrite OR template-stem match)."""
    if not baselines:
        return None
    if source_path:
        norm_src = posixpath.normpath(str(source_path).replace("\\", "/"))
        for b in baselines:
            bp = posixpath.normpath(str(b.get("path") or "").replace("\\", "/"))
            if bp and bp == norm_src:
                return b
    target_stem = _normalize_xlsx_stem(member_name)
    if not target_stem:
        return None
    for b in baselines:
        bp = str(b.get("path") or "")
        if not _is_template_xlsx_path(bp):
            continue
        if _normalize_xlsx_stem(bp) == target_stem:
            return b
    return None


_EXCEL_SHEET_PREFIX_EXPR = r"(?:(?:'((?:[^']|'')+)'|([A-Za-z0-9_.]+))!)?"
_EXCEL_CELL_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_.!'])"
    + _EXCEL_SHEET_PREFIX_EXPR
    + r"\$?([A-Za-z]{1,3})\$?([1-9]\d*)(?![A-Za-z0-9_(])"
)
_EXCEL_RANGE_RE = re.compile(
    r"^(?:(?:'((?:[^']|'')+)'|([A-Za-z0-9_. -]+))!)?\$?([A-Za-z]{1,3})\$?([1-9]\d*):\$?([A-Za-z]{1,3})\$?([1-9]\d*)$"
)
_EXCEL_SINGLE_CELL_ARG_RE = re.compile(
    r"^(?:(?:'((?:[^']|'')+)'|([A-Za-z0-9_. -]+))!)?\$?([A-Za-z]{1,3})\$?([1-9]\d*)$"
)
_EXCEL_AGG_RE = re.compile(r"^=\s*(SUM|AVERAGE|AVG|MIN|MAX|COUNT)\s*\(([^()]+)\)\s*$", re.I)


def _norm_sheet_ref(quoted: str | None, plain: str | None, current_sheet: str) -> str:
    if quoted is not None:
        return quoted.replace("''", "'").strip().lower()
    if plain is not None:
        return plain.strip().lower()
    return current_sheet.lower()


def _col_letters_to_idx(col: str) -> int:
    idx = 0
    for ch in col.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _idx_to_col_letters(idx: int) -> str:
    chars: list[str] = []
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _safe_eval_arith_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _safe_eval_arith_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp):
        v = _safe_eval_arith_ast(node.operand)
        if isinstance(node.op, ast.UAdd):
            return v
        if isinstance(node.op, ast.USub):
            return -v
        raise ValueError("unsupported unary op")
    if isinstance(node, ast.BinOp):
        lv = _safe_eval_arith_ast(node.left)
        rv = _safe_eval_arith_ast(node.right)
        if isinstance(node.op, ast.Add):
            return lv + rv
        if isinstance(node.op, ast.Sub):
            return lv - rv
        if isinstance(node.op, ast.Mult):
            return lv * rv
        if isinstance(node.op, ast.Div):
            if rv == 0.0:
                raise ZeroDivisionError("div0")
            return lv / rv
        if isinstance(node.op, ast.Pow):
            if abs(rv) > 20.0 or (lv < 0.0 and not float(rv).is_integer()):
                raise ValueError("unsafe pow")
            return lv**rv
        raise ValueError("unsupported bin op")
    raise ValueError("unsupported ast node")


def _eval_simple_excel_formula(
    formula: str,
    cell_values: dict[str, float],
    uncached_or_err_coords: set[str],
    *,
    workbook_values: dict[str, dict[str, float]] | None = None,
    workbook_bad: dict[str, set[str]] | None = None,
    current_sheet: str = "",
) -> float | None:
    """Safely recomputes common single-sheet and cross-sheet Excel formulas (`SUM/AVERAGE/MIN/MAX/COUNT` & basic arithmetic) without eval().

    Returns None for unsupported Excel functions, unknown sheets, or missing/uncached inputs so there are zero false positives.
    """
    f = (formula or "").strip()
    if not f.startswith("=") or len(f) > 240:
        return None
    cur_k = current_sheet.lower()
    wb_vals = workbook_values if workbook_values is not None else {cur_k: cell_values}
    wb_bad = workbook_bad if workbook_bad is not None else {cur_k: uncached_or_err_coords}
    if "!" in f and workbook_values is None:
        return None

    m_agg = _EXCEL_AGG_RE.match(f)
    if m_agg:
        fn = m_agg.group(1).upper()
        args = [a.strip() for a in m_agg.group(2).split(",")]
        vals: list[float] = []
        for arg in args:
            if not arg:
                return None
            m_rng = _EXCEL_RANGE_RE.match(arg)
            if m_rng:
                sh_k = _norm_sheet_ref(m_rng.group(1), m_rng.group(2), cur_k)
                if sh_k not in wb_vals:
                    return None
                s_vals = wb_vals[sh_k]
                s_bad = wb_bad.get(sh_k, set())
                c1 = _col_letters_to_idx(m_rng.group(3))
                r1 = int(m_rng.group(4))
                c2 = _col_letters_to_idx(m_rng.group(5))
                r2 = int(m_rng.group(6))
                c_lo, c_hi = min(c1, c2), max(c1, c2)
                r_lo, r_hi = min(r1, r2), max(r1, r2)
                if (c_hi - c_lo + 1) * (r_hi - r_lo + 1) > 10_000:
                    return None
                for rr in range(r_lo, r_hi + 1):
                    for cc in range(c_lo, c_hi + 1):
                        coord = f"{_idx_to_col_letters(cc)}{rr}"
                        if coord in s_bad:
                            return None
                        if coord in s_vals:
                            vals.append(s_vals[coord])
            else:
                m_cell = _EXCEL_SINGLE_CELL_ARG_RE.match(arg)
                if m_cell:
                    sh_k = _norm_sheet_ref(m_cell.group(1), m_cell.group(2), cur_k)
                    if sh_k not in wb_vals:
                        return None
                    coord = f"{m_cell.group(3).upper()}{m_cell.group(4)}"
                    if coord in wb_bad.get(sh_k, set()):
                        return None
                    if coord in wb_vals[sh_k]:
                        vals.append(wb_vals[sh_k][coord])
                else:
                    try:
                        fv = float(arg)
                        if not math.isfinite(fv):
                            return None
                        vals.append(fv)
                    except ValueError:
                        return None
        if fn == "SUM":
            return float(sum(vals))
        if fn == "COUNT":
            return float(len(vals))
        if not vals:
            return None
        if fn in ("AVERAGE", "AVG"):
            return float(sum(vals) / len(vals))
        if fn == "MIN":
            return float(min(vals))
        if fn == "MAX":
            return float(max(vals))
        return None

    expr = f[1:].strip()
    if ":" in expr or re.search(r"[A-Za-z_]\s*\(", expr):
        return None
    missing = False

    def _sub_ref(match: re.Match[str]) -> str:
        nonlocal missing
        sh_k = _norm_sheet_ref(match.group(1), match.group(2), cur_k)
        coord = f"{match.group(3).upper()}{match.group(4)}"
        if sh_k not in wb_vals:
            missing = True
            return "0"
        if coord in wb_bad.get(sh_k, set()) or coord not in wb_vals[sh_k]:
            missing = True
            return "0"
        return repr(wb_vals[sh_k][coord])

    subbed = _EXCEL_CELL_REF_RE.sub(_sub_ref, expr)
    if missing:
        return None
    subbed = subbed.replace("^", "**")
    if not re.match(r"^[0-9.\s+\-*/()Ee]+$", subbed):
        return None
    try:
        tree = ast.parse(subbed, mode="eval")
        res = _safe_eval_arith_ast(tree)
        return res if math.isfinite(res) else None
    except Exception:
        return None


def _locate_xlsx_table_header(
    rows_vals: list[list[Any]],
) -> tuple[list[Any], list[list[Any]]]:
    """Finds the true table header row (even below multi-row title/legend blocks) and trims trailing summary footers."""
    best_idx = 0
    best_str_cnt = -1
    scan_lim = min(30, max(0, len(rows_vals) - 5))
    for ri in range(scan_lim):
        row = rows_vals[ri]
        str_cnt = sum(1 for v in row if isinstance(v, str) and v.strip())
        num_cnt = sum(
            1 for v in row if isinstance(v, (int, float)) and not isinstance(v, bool)
        )
        if str_cnt >= 2 and str_cnt >= num_cnt and str_cnt > best_str_cnt:
            best_str_cnt = str_cnt
            best_idx = ri
    hdr_row = rows_vals[best_idx]
    raw_data = rows_vals[best_idx + 1 :]
    if best_str_cnt >= 4:
        min_row_cells = max(2, best_str_cnt // 3)
        trimmed: list[list[Any]] = []
        for r in raw_data:
            non_blank = sum(1 for v in r if v is not None and str(v).strip() != "")
            first_s = str(r[0]).strip().lower() if r and isinstance(r[0], str) else ""
            if non_blank < min_row_cells or (
                trimmed
                and non_blank <= 3
                and re.match(r"^(?:totals?|summary|notes?|subtotal)\b", first_s)
            ):
                if trimmed:
                    break
                continue
            trimmed.append(r)
        return hdr_row, trimmed
    return hdr_row, raw_data


def _find_uniform_constant_columns(
    headers: list[Any], data_rows: list[list[Any]]
) -> list[tuple[str, float, int]]:
    """Detects suspiciously uniform non-zero numeric placeholder columns across >=5 data rows (0 FP on geo/ID metadata)."""
    if len(data_rows) < 5:
        return []
    max_cols = max((len(r) for r in data_rows), default=0)
    uniform_cols: list[tuple[str, float, int]] = []
    numeric_cols_total = 0
    for ci in range(max_cols):
        h_raw = headers[ci] if ci < len(headers) else None
        h_str = str(h_raw).strip() if isinstance(h_raw, str) and h_raw.strip() else f"col_{ci + 1}"
        if _XLSX_ID_COL_RE.match(h_str.replace(" ", "_").lower()):
            continue
        col_non_empty = [
            r[ci]
            for r in data_rows
            if ci < len(r) and r[ci] is not None and str(r[ci]).strip() != ""
        ]
        if len(col_non_empty) < 5:
            continue
        nums: list[float] = []
        for v in col_non_empty:
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                fv = float(v)
                if math.isfinite(fv):
                    nums.append(fv)
            elif isinstance(v, str):
                sv = v.strip().replace(",", "")
                if sv:
                    try:
                        fv = float(sv)
                        if math.isfinite(fv):
                            nums.append(fv)
                    except ValueError:
                        pass
        if len(nums) < 5 or len(nums) < 0.8 * len(col_non_empty):
            continue
        numeric_cols_total += 1
        uniq = {round(x, 6) for x in nums}
        if len(uniq) == 1:
            const_val = next(iter(uniq))
            if const_val != 0.0:
                uniform_cols.append((h_str, const_val, len(nums)))
    if (
        len(uniform_cols) >= 2 and len(uniform_cols) >= 0.25 * max(numeric_cols_total, 1)
    ) or (
        len(data_rows) >= 10 and numeric_cols_total == 1 and len(uniform_cols) == 1
    ):
        return uniform_cols
    return []


def _compact_signature_str(fn: Any) -> str:
    """Formats a compact parameter list without verbose typing annotations."""
    try:
        sig = inspect.signature(fn)
        parts: list[str] = []
        for pname, p in sig.parameters.items():
            if p.default is inspect.Parameter.empty:
                parts.append(pname)
            else:
                d_repr = repr(p.default)
                if len(d_repr) > 28:
                    d_repr = "..."
                parts.append(f"{pname}={d_repr}")
        return f"({', '.join(parts[:8])})"
    except Exception:
        return "(...)"


def introspect_ifcopenshell_runtime() -> dict[str, Any] | None:
    """Zero-hardcoding live runtime introspection of installed `ifcopenshell` version and core API signatures."""
    try:
        import ifcopenshell  # type: ignore

        ver = str(getattr(ifcopenshell, "version", "") or getattr(ifcopenshell, "__version__", "") or "unknown")
        sigs: list[str] = []
        for dotted in _IFC_CORE_API_FUNCS:
            mod_name, fn_name = dotted.split(".", 1)
            try:
                mod = importlib.import_module(f"ifcopenshell.api.{mod_name}")
                fn = getattr(mod, fn_name, None)
                if callable(fn):
                    sigs.append(f"{dotted}{_compact_signature_str(fn)}")
            except Exception:
                pass
        return {"version": ver, "signatures": sigs}
    except Exception:
        return None


def _format_scratch_py_error(script_name: str, stderr: str, stdout: str = "") -> str:
    """Extracts the exact offending user-script line, exception message, and live runtime API hints from scratch stderr."""
    raw = (stderr or stdout or "").strip()
    if not raw:
        return "no stderr output"
    lines = [
        ln.rstrip()
        for ln in raw.splitlines()
        if ln.strip() and not (set(ln.strip()) <= {"^", "~"})
    ]
    user_frame = ""
    for i, ln in enumerate(lines):
        if 'File "' in ln and script_name in ln:
            code_ln = lines[i + 1].strip() if (i + 1 < len(lines) and not lines[i + 1].lstrip().startswith("File \"")) else ""
            user_frame = f"{ln.strip()} -> {code_ln}" if code_ln else ln.strip()

    exc_lines: list[str] = []
    for ln in reversed(lines):
        if ln.lstrip().startswith("File \"") or ln.lstrip().startswith("Traceback "):
            break
        exc_lines.append(ln.strip())
        if len(exc_lines) >= 4:
            break
    exc_lines.reverse()
    exc_summary = " | ".join(exc_lines) if exc_lines else raw[-300:]

    hints: list[str] = []
    m_mod = re.search(r"No module named ['\"]ifcopenshell\.api\.([a-z0-9_]+)\.[a-z0-9_]+['\"]", raw, re.I)
    if not m_mod:
        m_mod = re.search(r"module ['\"]ifcopenshell\.api\.([a-z0-9_]+)['\"] has no attribute", raw, re.I)
    if m_mod:
        submod = m_mod.group(1)
        try:
            mod = importlib.import_module(f"ifcopenshell.api.{submod}")
            avail = [
                f"{n}{_compact_signature_str(getattr(mod, n))}"
                for n in sorted(dir(mod))
                if not n.startswith("_") and n != "wrap_usecases" and callable(getattr(mod, n))
            ]
            if avail:
                hints.append(f"Hint: available ifcopenshell.api.{submod} callables: {', '.join(avail[:6])}")
        except Exception:
            pass
    if re.search(r"Entity with name ['\"]_[a-z0-9_]+['\"] not found", raw, re.I):
        hints.append(
            "Hint: model.create<Type>() strips 'create' literally — use model.create_entity('IfcClassName', ...) "
            "or exact PascalCase model.createIfcClassName(...), NEVER snake_case model.create_ifc_*()"
        )

    parts = [p for p in (user_frame, exc_summary, *hints) if p]
    return " || ".join(parts)[:780]


def _audit_xlsx_bytes(
    raw_bytes: bytes,
    label: str,
    errors: list[str],
    warnings: list[str],
    details: dict[str, Any] | None = None,
    *,
    source_path: str | None = None,
    member_name: str | None = None,
    template_baselines: list[dict[str, Any]] | None = None,
) -> None:
    """General-purpose `.xlsx` integrity, template-preservation, and uniform-column audit."""
    try:
        import openpyxl  # type: ignore
    except ImportError:
        if not zipfile.is_zipfile(io.BytesIO(raw_bytes)):
            errors.append(f"{label}: not a valid ZIP/OOXML container")
            return
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                errors.append(f"{label}: missing xl/workbook.xml")
            if details is not None:
                details["zip_members"] = len(names)
        return

    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        wb_f = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False)
    except Exception as exc:
        errors.append(f"{label}: failed xlsx parse: {exc}")
        return

    sheetnames = list(wb.sheetnames)
    if details is not None and "sheets" not in details:
        details["sheets"] = sheetnames
    if not sheetnames:
        errors.append(f"{label}: xlsx has zero worksheets")
        return

    formula_errs: list[str] = []
    uncached_formulas: list[str] = []
    stale_formulas: list[str] = []
    placeholders: list[str] = []
    non_finite: list[str] = []
    non_empty = 0
    sheet_non_empty: dict[str, int] = {}
    sheet_row_counts: dict[str, int] = {}
    sheet_hdr_str_counts: dict[str, int] = {}
    sheet_top_tokens: dict[str, set[str]] = {}
    uniform_findings: list[dict[str, Any]] = []
    wb_num_vals: dict[str, dict[str, float]] = {}
    wb_bad_coords: dict[str, set[str]] = {}
    wb_formula_cells: dict[str, list[tuple[str, str, Any]]] = {}

    for sname in sheetnames:
        ws = wb[sname]
        ws_f = wb_f[sname]
        s_non_empty = 0
        rows_vals: list[list[Any]] = []
        top_toks: set[str] = set()
        sheet_num_vals: dict[str, float] = {}
        sheet_bad_coords: set[str] = set()
        sheet_formula_cells: list[tuple[str, str, Any]] = []
        for r_idx, row in enumerate(ws.iter_rows(values_only=False), start=1):
            row_vals: list[Any] = []
            row_has_data = False
            for c_idx, cell in enumerate(row, start=1):
                val = cell.value
                raw_val = ws_f.cell(r_idx, c_idx).value
                coord_u = str(cell.coordinate).upper()
                row_vals.append(val)
                if val is not None and val != "":
                    non_empty += 1
                    s_non_empty += 1
                    row_has_data = True
                    if r_idx <= 5 and isinstance(val, str):
                        top_toks.add(val.strip().lower())
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                        sheet_num_vals[coord_u] = float(val)
                    if isinstance(raw_val, str) and raw_val.strip().startswith("="):
                        sheet_formula_cells.append((coord_u, raw_val.strip(), val))
                elif isinstance(raw_val, str) and raw_val.startswith("="):
                    uncached_formulas.append(f"{sname}!{cell.coordinate}")
                    sheet_bad_coords.add(coord_u)
                if isinstance(val, float) and not math.isfinite(val):
                    non_finite.append(f"{sname}!{cell.coordinate}={val}")
                    sheet_bad_coords.add(coord_u)
                elif isinstance(val, str):
                    sv = val.strip()
                    if sv in EXCEL_ERROR_TOKENS:
                        formula_errs.append(f"{sname}!{cell.coordinate}={sv}")
                        sheet_bad_coords.add(coord_u)
                    elif _CSV_NONFINITE_RE.match(sv):
                        non_finite.append(f"{sname}!{cell.coordinate}={sv}")
                        sheet_bad_coords.add(coord_u)
                    elif PLACEHOLDER_CELL_RE.match(sv):
                        placeholders.append(f"{sname}!{cell.coordinate}={sv}")
            if row_has_data:
                rows_vals.append(row_vals)
        sheet_non_empty[sname] = s_non_empty
        sheet_row_counts[sname] = len(rows_vals)
        sheet_hdr_str_counts[sname] = (
            sum(1 for v in rows_vals[0] if isinstance(v, str) and v.strip())
            if len(rows_vals) == 1
            else 0
        )
        sheet_top_tokens[sname] = top_toks
        wb_num_vals[sname.lower()] = sheet_num_vals
        wb_bad_coords[sname.lower()] = sheet_bad_coords
        wb_formula_cells[sname] = sheet_formula_cells

        # General-purpose uniform-constant numeric column audit across multi-row tables
        if len(rows_vals) >= 6:
            hdr_row, data_rows = _locate_xlsx_table_header(rows_vals)
            uniform_cols = _find_uniform_constant_columns(hdr_row, data_rows)
            if uniform_cols:
                cols_desc = ", ".join(f"{c}={v:g}" for c, v, _ in uniform_cols[:6])
                warnings.append(
                    f"{label}: sheet '{sname}' ({len(data_rows)} data rows) has suspiciously uniform "
                    f"constant numeric column(s) ({cols_desc}) — verify values are physically computed "
                    f"rather than repeated placeholders"
                )
                uniform_findings.append(
                    {
                        "sheet": sname,
                        "rows": len(data_rows),
                        "columns": [{"col": c, "value": v, "count": n} for c, v, n in uniform_cols[:6]],
                    }
                )

    # Pass 2: General-purpose single-sheet & cross-sheet cached-formula consistency audit
    for sname in sheetnames:
        sk = sname.lower()
        s_num = wb_num_vals.get(sk, {})
        s_bad = wb_bad_coords.get(sk, set())
        for coord_u, f_str, cached_v in wb_formula_cells.get(sname, ()):
            if not (isinstance(cached_v, (int, float)) and not isinstance(cached_v, bool) and math.isfinite(float(cached_v))):
                continue
            expected_v = _eval_simple_excel_formula(
                f_str,
                s_num,
                s_bad,
                workbook_values=wb_num_vals,
                workbook_bad=wb_bad_coords,
                current_sheet=sk,
            )
            if expected_v is None:
                continue
            cv = float(cached_v)
            tol = max(1e-3, 1e-3 * abs(expected_v))
            if abs(cv - expected_v) > tol:
                stale_formulas.append(
                    f"{sname}!{coord_u}: '{f_str}' recomputes to {expected_v:.6g} != cached {cv:.6g}"
                )

    # General-purpose header-only (0-data-row) worksheet audit for multi-sheet deliverables
    is_self_template = bool(source_path and _is_template_xlsx_path(source_path))
    if len(sheetnames) >= 2 and not is_self_template and any(cnt >= 2 for cnt in sheet_row_counts.values()):
        hdr_only = [
            s for s in sheetnames
            if sheet_row_counts.get(s, 0) == 1 and sheet_hdr_str_counts.get(s, 0) >= 2
        ]
        if hdr_only:
            warnings.append(
                f"{label}: worksheet(s) {hdr_only[:6]} have a header row only (0 data rows) alongside "
                f"populated sheet(s) — verify no required engineering table/ledger was left unpopulated"
            )
            if details is not None:
                details["header_only_sheets"] = hdr_only[:10]

    if details is not None:
        if "non_empty_cells" not in details:
            details["non_empty_cells"] = non_empty
        if uniform_findings:
            details.setdefault("xlsx_uniform_tables", []).extend(uniform_findings[:10])

    # Template-integrity check against starter workspace `.xlsx` baselines
    matched_tpl = _match_xlsx_template(source_path, member_name or label, template_baselines or [])
    if matched_tpl is not None:
        tpl_sheets = [str(s) for s in (matched_tpl.get("sheets") or []) if s]
        tpl_name = posixpath.basename(str(matched_tpl.get("path") or "template.xlsx").replace("\\", "/"))
        missing_sheets = [s for s in tpl_sheets if s not in sheetnames]
        if missing_sheets:
            errors.append(
                f"{label}: missing {len(missing_sheets)} required template sheet(s) from '{tpl_name}': "
                f"{missing_sheets[:10]} (found: {sheetnames[:12]})"
            )
        blank_extra = [
            s for s in sheetnames
            if s not in tpl_sheets and sheet_non_empty.get(s, 0) == 0
        ]
        if blank_extra:
            warnings.append(
                f"{label}: contains blank extra/default sheet(s) {blank_extra[:4]} not present in "
                f"template '{tpl_name}' — workbook appears recreated from scratch instead of loading template"
            )
        tpl_headers = matched_tpl.get("headers") or {}
        if isinstance(tpl_headers, dict):
            for sn, req_hdrs in tpl_headers.items():
                if sn not in sheetnames or not isinstance(req_hdrs, list) or len(req_hdrs) < 2:
                    continue
                present = sheet_top_tokens.get(sn) or set()
                miss_h = [h for h in req_hdrs if str(h).strip().lower() not in present]
                if len(miss_h) >= max(2, (len(req_hdrs) + 1) // 2):
                    warnings.append(
                        f"{label}: sheet '{sn}' missing {len(miss_h)}/{len(req_hdrs)} template header(s) "
                        f"from '{tpl_name}': {miss_h[:6]}"
                    )
    elif len(sheetnames) >= 2:
        blank_defaults = [
            s for s in sheetnames
            if s.strip().lower() in _XLSX_DEFAULT_BLANK_SHEETS and sheet_non_empty.get(s, 0) == 0
        ]
        if blank_defaults:
            warnings.append(
                f"{label}: contains empty default worksheet(s) {blank_defaults} (0 non-empty cells) "
                f"alongside populated tabs — verify workbook was not recreated from scratch missing template schema"
            )

    if non_empty == 0:
        errors.append(f"{label}: xlsx contains zero non-empty cells")
    if uncached_formulas:
        sample = ", ".join(uncached_formulas[:8])
        errors.append(
            f"{label}: xlsx has {len(uncached_formulas)} uncached formula cell(s) reading None under data_only=True ({sample}); "
            "write computed values or recalculate via LibreOffice"
        )
    if stale_formulas:
        sample = "; ".join(stale_formulas[:6])
        errors.append(
            f"{label}: xlsx has {len(stale_formulas)} stale/inconsistent cached formula(s) ({sample}); "
            "recalculate via LibreOffice or write fresh computed values"
        )
    if formula_errs:
        sample = ", ".join(formula_errs[:10])
        errors.append(
            f"{label}: xlsx contains {len(formula_errs)} Excel formula error(s): {sample}"
        )
    if non_finite:
        sample = ", ".join(non_finite[:8])
        errors.append(
            f"{label}: xlsx contains {len(non_finite)} non-finite numeric cell(s) (NaN/Inf): {sample}"
        )
    if placeholders:
        sample = ", ".join(placeholders[:8])
        errors.append(
            f"{label}: xlsx contains {len(placeholders)} unresolved placeholder(s): {sample}"
        )


def _check_xlsx(
    path: pathlib.Path,
    finding: ArtifactFinding,
    *,
    template_baselines: list[dict[str, Any]] | None = None,
) -> None:
    baselines = list(template_baselines or [])
    if not baselines:
        baselines = _discover_local_xlsx_templates(path)
    _audit_xlsx_bytes(
        path.read_bytes(),
        path.name,
        finding.errors,
        finding.warnings,
        finding.details,
        source_path=str(path),
        member_name=path.name,
        template_baselines=baselines,
    )


def _audit_docx_bytes(raw_bytes: bytes, label: str, errors: list[str], details: dict[str, Any] | None = None) -> None:
    if not zipfile.is_zipfile(io.BytesIO(raw_bytes)):
        errors.append(f"{label}: not a valid ZIP/OOXML archive")
        return
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as dzf:
            names = dzf.namelist()
            if "word/document.xml" not in names:
                errors.append(f"{label}: missing word/document.xml")
                return
            root = ET.fromstring(dzf.read("word/document.xml"))
            w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            paras: list[str] = []
            placeholders: list[str] = []
            for p_el in root.iter(f"{w_ns}p"):
                txt = "".join(t.text or "" for t in p_el.iter(f"{w_ns}t")).strip()
                if txt:
                    paras.append(txt)
                    if PLACEHOLDER_CELL_RE.match(txt):
                        placeholders.append(txt)
                    else:
                        m_in = INLINE_TEMPLATE_PLACEHOLDER_RE.search(txt)
                        if m_in:
                            placeholders.append(m_in.group(0))
            for hf_name in names:
                if re.match(r"^word/(?:header|footer)\d*\.xml$", hf_name):
                    try:
                        hf_root = ET.fromstring(dzf.read(hf_name))
                        for p_el in hf_root.iter(f"{w_ns}p"):
                            txt = "".join(t.text or "" for t in p_el.iter(f"{w_ns}t")).strip()
                            if not txt:
                                continue
                            if PLACEHOLDER_CELL_RE.match(txt):
                                placeholders.append(f"{posixpath.basename(hf_name)}:{txt}")
                            else:
                                m_in = INLINE_TEMPLATE_PLACEHOLDER_RE.search(txt)
                                if m_in:
                                    placeholders.append(f"{posixpath.basename(hf_name)}:{m_in.group(0)}")
                    except Exception:
                        pass
            tables = list(root.iter(f"{w_ns}tbl"))
            if details is not None:
                details["paragraphs"] = len(paras)
                details["tables"] = len(tables)
            if not paras and not tables:
                errors.append(f"{label}: has no non-empty paragraphs or tables")
            if placeholders:
                errors.append(
                    f"{label}: contains {len(placeholders)} unresolved placeholder(s): {', '.join(placeholders[:6])}"
                )
    except Exception as exc:
        errors.append(f"{label}: docx XML parse error: {exc}")


def _check_docx(path: pathlib.Path, finding: ArtifactFinding) -> None:
    _audit_docx_bytes(path.read_bytes(), path.name, finding.errors, finding.details)


def _audit_pdf_bytes(
    raw_bytes: bytes,
    label: str,
    errors: list[str],
    warnings: list[str] | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """General-purpose PDF integrity check (header + PyMuPDF/pypdf page count) for standalone and inside-ZIP PDFs."""
    if not raw_bytes.startswith(b"%PDF-"):
        errors.append(f"{label}: pdf missing %PDF- header")
        return
    fitz_mod = None
    pypdf_mod = None
    try:
        import pymupdf as fitz_mod  # type: ignore
    except ImportError:
        try:
            import fitz as fitz_mod  # type: ignore
        except ImportError:
            try:
                import pypdf as pypdf_mod  # type: ignore
            except ImportError:
                pass
    if fitz_mod is not None:
        try:
            doc = fitz_mod.open(stream=raw_bytes, filetype="pdf")
            pages = len(doc)
            text_len = sum(len(page.get_text("text").strip()) for page in doc)
            doc.close()
            if details is not None:
                details["pages"] = pages
                details["text_chars"] = text_len
            if pages == 0:
                errors.append(f"{label}: pdf has 0 pages")
        except Exception as exc:
            errors.append(f"{label}: pdf failed to open: {exc}")
    elif pypdf_mod is not None:
        try:
            reader = pypdf_mod.PdfReader(io.BytesIO(raw_bytes))
            pages = len(reader.pages)
            if details is not None:
                details["pages"] = pages
            if pages == 0:
                errors.append(f"{label}: pdf has 0 pages")
        except Exception as exc:
            errors.append(f"{label}: pdf failed to open: {exc}")
    elif warnings is not None:
        warnings.append(f"{label}: pymupdf/pypdf unavailable; checked %PDF- header only")


def _check_pdf(path: pathlib.Path, finding: ArtifactFinding) -> None:
    _audit_pdf_bytes(path.read_bytes(), path.name, finding.errors, finding.warnings, finding.details)


def _reject_json_nonfinite(tok: str) -> Any:
    raise ValueError(f"non-RFC-8259 JSON constant: {tok}")


def _audit_json_bytes(
    raw_bytes: bytes,
    label: str,
    errors: list[str],
    details: dict[str, Any] | None = None,
) -> None:
    """Strict RFC-8259 JSON audit (rejects syntax errors, NaN/Infinity, empty root, and unresolved placeholder strings)."""
    try:
        obj = json.loads(
            raw_bytes.decode("utf-8-sig"),
            parse_constant=_reject_json_nonfinite,
        )
    except Exception as exc:
        errors.append(f"{label}: invalid JSON: {exc}")
        return
    if obj is None or (isinstance(obj, (dict, list, str)) and len(obj) == 0):
        errors.append(f"{label}: JSON root is empty")
        return
    phs: list[str] = []
    visited = 0

    def _walk(val: Any, depth: int = 0) -> None:
        nonlocal visited
        if depth > 12 or visited > 20_000 or len(phs) >= 8:
            return
        visited += 1
        if isinstance(val, str):
            sv = val.strip()
            if sv:
                if PLACEHOLDER_CELL_RE.match(sv):
                    phs.append(sv[:40])
                else:
                    m_in = INLINE_TEMPLATE_PLACEHOLDER_RE.search(sv)
                    if m_in:
                        phs.append(m_in.group(0)[:40])
        elif isinstance(val, dict):
            for v in val.values():
                _walk(v, depth + 1)
        elif isinstance(val, list):
            for v in val:
                _walk(v, depth + 1)

    _walk(obj)
    if details is not None:
        details["json_type"] = type(obj).__name__
        if isinstance(obj, (dict, list)):
            details["json_items"] = len(obj)
    if phs:
        errors.append(
            f"{label}: JSON contains {len(phs)} unresolved placeholder(s): {', '.join(phs[:6])}"
        )


_FENCED_JSON_BLOCK_RE = re.compile(r"```json[ \t]*\r?\n(.*?)```", re.S | re.I)
_FENCED_ANY_BLOCK_RE = re.compile(r"```.*?```", re.S)


def _audit_markdown_bytes(
    raw_bytes: bytes,
    label: str,
    errors: list[str],
    details: dict[str, Any] | None = None,
) -> None:
    """General-purpose Markdown deliverable audit (non-empty, strict fenced ```json blocks, no template placeholders)."""
    txt = raw_bytes.decode("utf-8-sig", errors="replace")
    if not txt.strip():
        errors.append(f"{label}: markdown file is empty/whitespace-only")
        return
    json_blocks = _FENCED_JSON_BLOCK_RE.findall(txt)
    if details is not None:
        details["chars"] = len(txt)
        if json_blocks:
            details["fenced_json_blocks"] = len(json_blocks)
    for bi, blk in enumerate(json_blocks, start=1):
        try:
            json.loads(blk, parse_constant=_reject_json_nonfinite)
        except Exception as exc:
            errors.append(f"{label}: invalid fenced ```json block #{bi}: {exc}")
    prose = _FENCED_ANY_BLOCK_RE.sub("", txt)
    phs: list[str] = []
    for m_in in INLINE_TEMPLATE_PLACEHOLDER_RE.finditer(prose):
        phs.append(m_in.group(0))
        if len(phs) >= 8:
            break
    if phs:
        errors.append(
            f"{label}: markdown contains {len(phs)} unresolved template placeholder(s): {', '.join(phs[:6])}"
        )


def _audit_csv_bytes(
    raw_bytes: bytes,
    label: str,
    errors: list[str],
    warnings: list[str] | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    try:
        txt = raw_bytes.decode("utf-8-sig", errors="replace")
        rows = [r for r in csv.reader(io.StringIO(txt)) if any(c.strip() for c in r)]
    except Exception as exc:
        errors.append(f"{label}: invalid csv ({exc})")
        return
    if not rows:
        errors.append(f"{label}: csv has 0 non-empty rows")
        return
    header = rows[0]
    ncols = len(header)
    if details is not None:
        details["rows"] = len(rows)
        details["columns"] = ncols
    if all(not c.strip() for c in header):
        errors.append(f"{label}: csv header row is blank")
    if len(rows) == 1:
        if warnings is not None:
            warnings.append(f"{label}: csv has header row only (0 data rows)")
    ragged = [i + 1 for i, r in enumerate(rows[1:], start=1) if len(r) != ncols]
    if ragged and ncols > 1:
        sample = ", ".join(str(x) for x in ragged[:6])
        errors.append(
            f"{label}: csv has {len(ragged)} row(s) with column count != header ({ncols}) at row(s) {sample}"
        )
    phs: list[str] = []
    excel_errs: list[str] = []
    non_finite: list[str] = []
    for r_i, r in enumerate(rows, start=1):
        for c_i, cell in enumerate(r, start=1):
            sv = cell.strip()
            if not sv:
                continue
            if sv in EXCEL_ERROR_TOKENS:
                excel_errs.append(f"R{r_i}C{c_i}={sv}")
            elif PLACEHOLDER_CELL_RE.match(sv):
                phs.append(f"R{r_i}C{c_i}={sv}")
            elif r_i > 1 and _CSV_NONFINITE_RE.match(sv):
                non_finite.append(f"R{r_i}C{c_i}={sv}")
    if excel_errs:
        errors.append(f"{label}: csv contains Excel error token(s): {', '.join(excel_errs[:8])}")
    if non_finite:
        errors.append(f"{label}: csv contains non-finite value(s) (NaN/Inf): {', '.join(non_finite[:8])}")
    if phs:
        errors.append(f"{label}: csv contains {len(phs)} unresolved placeholder(s): {', '.join(phs[:6])}")
    if len(rows) >= 6 and warnings is not None:
        ucols = _find_uniform_constant_columns(header, rows[1:])
        if ucols:
            cols_desc = ", ".join(f"{c}={v:g}" for c, v, _ in ucols[:6])
            warnings.append(
                f"{label}: csv ({len(rows) - 1} data rows) has suspiciously uniform constant numeric "
                f"column(s) ({cols_desc}) — verify values are physically computed rather than repeated placeholders"
            )
            if details is not None:
                details["csv_uniform_columns"] = [
                    {"col": c, "value": v, "count": n} for c, v, n in ucols[:8]
                ]


def _check_csv(path: pathlib.Path, finding: ArtifactFinding) -> None:
    _audit_csv_bytes(path.read_bytes(), path.name, finding.errors, finding.warnings, finding.details)


def _format_ifc_validation_statements(
    statements: list[Any], max_rules: int = 6, max_chars: int = 300
) -> list[str]:
    """Formats & deduplicates `ifcopenshell.validate` messages, preserving offending instance/attribute/value even when giant EXPRESS SELECT unions appear."""
    grouped: dict[str, list[Any]] = {}
    for stmt in statements:
        raw = str(stmt.get("message", stmt)) if isinstance(stmt, dict) else str(stmt)
        inst = ""
        attr_name = ""
        if isinstance(stmt, dict):
            inst_obj = stmt.get("instance")
            if inst_obj is not None:
                inst = str(inst_obj).strip()[:100]
            attr_name = str(stmt.get("attribute") or "").strip()
        lines = [
            ln.strip()
            for ln in raw.splitlines()
            if ln.strip() and not (set(ln.strip()) <= {"^", "~", "-"})
        ]
        rest: list[str] = []
        prev_on_inst = False
        for ln in lines:
            if ln == "On instance:":
                prev_on_inst = True
                continue
            if prev_on_inst:
                prev_on_inst = False
                if ln.startswith("#"):
                    if not inst:
                        inst = ln[:100]
                    continue
            if ln.startswith("#") and inst and (ln == inst or ln.startswith(inst)):
                continue
            if ln.startswith("#") and not inst and (not rest or rest[-1] != "Value:"):
                inst = ln[:100]
                continue
            if len(ln) > 160 and ln.startswith("<attribute "):
                m_a = re.match(r"^<attribute\s+([A-Za-z0-9_?]+)", ln)
                aname = m_a.group(1) if m_a else (attr_name or "value")
                rest.append(f"<attribute {aname}: <select ...>>")
            else:
                rest.append(ln)
        reason = " | ".join(rest) if rest else raw.strip()
        key = re.sub(r"#\d+", "#N", re.sub(r"'[^']*'", "'...'", reason))[:140]
        summary = f"{inst} -> {reason}" if inst else reason
        if key not in grouped:
            grouped[key] = [1, summary[:max_chars]]
        else:
            grouped[key][0] += 1
    out: list[str] = []
    for cnt, msg in list(grouped.values())[:max_rules]:
        out.append(f"[{cnt}x] {msg}" if cnt > 1 else msg)
    return out


def _find_duplicate_step_ids(text: str) -> list[str]:
    """Returns duplicate STEP entity IDs (`#100=...`) in an IFC file's DATA section."""
    seen: set[str] = set()
    dups: list[str] = []
    for eid in re.findall(r"^\s*(#\d+)\s*=", text, re.M):
        if eid in seen and eid not in dups:
            dups.append(eid)
        seen.add(eid)
    return dups


def _product_has_3d_body(prod: Any) -> bool:
    """Returns True if an IfcProduct carries a 3D Body/solid representation (excluding 2D-only curves/axes)."""
    rep_def = getattr(prod, "Representation", None)
    if rep_def is None:
        return False
    reps = getattr(rep_def, "Representations", None) or ()
    for r in reps:
        rid = str(getattr(r, "RepresentationIdentifier", "") or "").lower()
        rtype = str(getattr(r, "RepresentationType", "") or "").lower()
        if rid == "body" or rtype in (
            "sweptsolid",
            "brep",
            "tessellation",
            "csg",
            "clipping",
            "advancedsweptsolid",
            "mappedrepresentation",
        ):
            return True
    return False


def _ifc_is_a_safe(ent: Any, type_name: str) -> bool:
    try:
        return bool(ent.is_a(type_name))
    except Exception:
        return False


def _classify_ifc_family(prod: Any) -> str:
    """Classifies an IfcProduct into a general-purpose engineering geometry family."""
    ptype = prod.is_a()
    if ptype == "IfcSite":
        return "site_boundary"
    if (
        ptype in _IFC_SPATIAL_ZONE_TYPES
        or _ifc_is_a_safe(prod, "IfcSpace")
        or _ifc_is_a_safe(prod, "IfcOpeningElement")
    ):
        return "spatial_zone"
    if ptype in _IFC_FINISH_TYPES or _ifc_is_a_safe(prod, "IfcCovering"):
        return "finish"
    if ptype == "IfcBuilding" or _ifc_is_a_safe(prod, "IfcBuilding"):
        return "building"
    if (
        ptype in _IFC_CIRCULATION_TYPES
        or _ifc_is_a_safe(prod, "IfcCivilElement")
        or _ifc_is_a_safe(prod, "IfcGeographicElement")
        or _ifc_is_a_safe(prod, "IfcTransportElement")
    ):
        return "civil_circulation"
    low_t = ptype.lower()
    if _ifc_is_a_safe(prod, "IfcDistributionElement") or any(
        tok in low_t
        for tok in ("pipe", "duct", "cable", "flow", "distribution", "terminal", "fitting", "conduit", "busbar")
    ):
        return "mep_flow"
    if (
        ptype in _IFC_STRUCTURAL_TYPES
        or _ifc_is_a_safe(prod, "IfcBeam")
        or _ifc_is_a_safe(prod, "IfcColumn")
        or _ifc_is_a_safe(prod, "IfcSlab")
        or _ifc_is_a_safe(prod, "IfcWall")
        or _ifc_is_a_safe(prod, "IfcFooting")
        or _ifc_is_a_safe(prod, "IfcPile")
        or _ifc_is_a_safe(prod, "IfcMember")
        or _ifc_is_a_safe(prod, "IfcPlate")
        or _ifc_is_a_safe(prod, "IfcRoof")
    ):
        return "structural"
    if _ifc_is_a_safe(prod, "IfcFurnishingElement") or "furniture" in low_t:
        return "equipment_furniture"
    if ptype in ("IfcBuildingElementProxy", "IfcProxy") or _ifc_is_a_safe(prod, "IfcBuildingElementProxy"):
        hint = " ".join(
            str(getattr(prod, attr, "") or "")
            for attr in ("ObjectType", "PredefinedType", "Name")
        )
        if _IFC_CIRCULATION_HINT_RE.search(hint):
            return "civil_circulation"
        if _IFC_BUILDING_HINT_RE.search(hint):
            return "building"
    return "other"


def _iter_ifc_entities(val: Any) -> tuple[Any, ...]:
    """Safely iterates an IFC aggregation/relation attribute even on malformed STEP files with scalar values."""
    if isinstance(val, (tuple, list)):
        return tuple(x for x in val if hasattr(x, "id"))
    if hasattr(val, "id"):
        return (val,)
    return ()


def _build_ifc_linked_pairs(model: Any) -> set[tuple[int, int]]:
    """Collects entity ID pairs linked by containment, aggregation, nesting, voids, or explicit connections."""
    linked: set[tuple[int, int]] = set()
    port_owner: dict[int, int] = {}

    def _add(a: Any, b: Any) -> None:
        if not (hasattr(a, "id") and hasattr(b, "id")):
            return
        ia, ib = int(a.id()), int(b.id())
        if ia != ib:
            linked.add((ia, ib) if ia < ib else (ib, ia))

    for rtype in ("IfcRelAggregates", "IfcRelNests"):
        try:
            rels = model.by_type(rtype)
        except Exception:
            rels = ()
        for rel in rels:
            parent = getattr(rel, "RelatingObject", None)
            for ch in _iter_ifc_entities(getattr(rel, "RelatedObjects", None)):
                _add(parent, ch)
                if hasattr(parent, "id") and _ifc_is_a_safe(ch, "IfcPort"):
                    port_owner[int(ch.id())] = int(parent.id())

    try:
        for rel in model.by_type("IfcRelContainedInSpatialStructure"):
            parent = getattr(rel, "RelatingStructure", None)
            for ch in _iter_ifc_entities(getattr(rel, "RelatedElements", None)):
                _add(parent, ch)
    except Exception:
        pass

    try:
        for rel in model.by_type("IfcRelConnectsPortToElement"):
            pt = getattr(rel, "RelatingPort", None)
            el = getattr(rel, "RelatedElement", None)
            if hasattr(pt, "id") and hasattr(el, "id"):
                port_owner[int(pt.id())] = int(el.id())
                _add(pt, el)
    except Exception:
        pass

    try:
        for rel in model.by_type("IfcRelConnectsPorts"):
            p1 = getattr(rel, "RelatingPort", None)
            p2 = getattr(rel, "RelatedPort", None)
            if hasattr(p1, "id") and hasattr(p2, "id"):
                o1 = port_owner.get(int(p1.id()))
                o2 = port_owner.get(int(p2.id()))
                if o1 is not None and o2 is not None and o1 != o2:
                    linked.add((o1, o2) if o1 < o2 else (o2, o1))
            rz = getattr(rel, "RealizingElement", None)
            if hasattr(rz, "id"):
                for p in (p1, p2):
                    if hasattr(p, "id") and int(p.id()) in port_owner:
                        o = port_owner[int(p.id())]
                        ir = int(rz.id())
                        if o != ir:
                            linked.add((o, ir) if o < ir else (ir, o))
    except Exception:
        pass

    for rtype, a_attr, b_attr in (
        ("IfcRelConnectsElements", "RelatingElement", "RelatedElement"),
        ("IfcRelVoidsElement", "RelatingBuildingElement", "RelatedOpeningElement"),
        ("IfcRelFillsElement", "RelatingOpeningElement", "RelatedBuildingElement"),
    ):
        try:
            rels = model.by_type(rtype)
        except Exception:
            rels = ()
        for rel in rels:
            _add(getattr(rel, a_attr, None), getattr(rel, b_attr, None))
            for rz in _iter_ifc_entities(getattr(rel, "RealizingElements", None)):
                _add(getattr(rel, a_attr, None), rz)
                _add(getattr(rel, b_attr, None), rz)

    return linked


def _extract_ifc_pset_corridors(
    model: Any, has_shapely: bool
) -> list[tuple[dict[str, Any], Any]]:
    """Extracts 2D surface circulation corridors encoded in JSON PropertySets on IfcSite/IfcProject."""
    out: list[tuple[dict[str, Any], Any]] = []
    if has_shapely:
        from shapely.geometry import LineString as _ShLineString  # type: ignore
        from shapely.geometry import Polygon as _ShPolygon  # type: ignore
    else:
        _ShLineString = None  # type: ignore
        _ShPolygon = None  # type: ignore

    def _parse_xy_pts(raw_geom: Any) -> list[tuple[float, float]] | None:
        if not isinstance(raw_geom, list) or len(raw_geom) < 2:
            return None
        pts: list[tuple[float, float]] = []
        for p in raw_geom:
            if not isinstance(p, (list, tuple)) or len(p) < 2:
                return None
            x, y = p[0], p[1]
            if (
                not isinstance(x, (int, float))
                or isinstance(x, bool)
                or not isinstance(y, (int, float))
                or isinstance(y, bool)
            ):
                return None
            fx, fy = float(x), float(y)
            if not (math.isfinite(fx) and math.isfinite(fy)):
                return None
            pts.append((fx, fy))
        return pts if len(pts) >= 2 else None

    def _collect_items(obj: Any, depth: int = 0) -> None:
        if depth > 2 or len(out) >= 120:
            return
        if isinstance(obj, list):
            for el in obj:
                if isinstance(el, dict):
                    raw_geom = None
                    for gk in ("geom", "polyline", "points", "coords", "path", "vertices"):
                        if isinstance(el.get(gk), list):
                            raw_geom = el[gk]
                            break
                    pts = _parse_xy_pts(raw_geom) if raw_geom is not None else None
                    if pts is None:
                        continue
                    width = 0.0
                    for wk in ("width_m", "width", "corridor_width", "lane_width"):
                        wv = el.get(wk)
                        if isinstance(wv, (int, float)) and not isinstance(wv, bool) and math.isfinite(float(wv)) and float(wv) > 0.0:
                            width = float(wv)
                            break
                    ctype = str(el.get("type") or el.get("category") or el.get("kind") or "corridor")
                    is_closed_poly = len(pts) >= 4 and pts[0] == pts[-1]
                    if width <= 0.0 and not (is_closed_poly and _IFC_CIRCULATION_HINT_RE.search(ctype)):
                        continue
                    cid = str(el.get("id") or el.get("name") or f"corridor_{len(out) + 1}")
                    xs = [q[0] for q in pts]
                    ys = [q[1] for q in pts]
                    pad = width / 2.0 if width > 0.0 else 0.0
                    x0, x1 = min(xs) - pad, max(xs) + pad
                    y0, y1 = min(ys) - pad, max(ys) + pad
                    fp_poly = None
                    area_m2 = (x1 - x0) * (y1 - y0)
                    if has_shapely:
                        try:
                            if width > 0.0:
                                fp_poly = _ShLineString(pts).buffer(width / 2.0, cap_style=2, join_style=2)
                            else:
                                fp_poly = _ShPolygon(pts)
                            if fp_poly is not None and not fp_poly.is_valid:
                                fp_poly = fp_poly.buffer(0)
                            if fp_poly is not None and not fp_poly.is_empty:
                                b = fp_poly.bounds
                                x0, y0, x1, y1 = float(b[0]), float(b[1]), float(b[2]), float(b[3])
                                area_m2 = float(fp_poly.area)
                        except Exception:
                            fp_poly = None
                    out.append(
                        (
                            {
                                "id": None,
                                "type": f"PsetCorridor({ctype})",
                                "name": cid,
                                "family": "civil_circulation",
                                "bbox": [round(x0, 3), round(y0, 3), 0.0, round(x1, 3), round(y1, 3), 0.0],
                                "dx": round(x1 - x0, 3),
                                "dy": round(y1 - y0, 3),
                                "dz": 0.0,
                                "area_m2": round(area_m2, 3),
                                "bbox_area_m2": round((x1 - x0) * (y1 - y0), 3),
                                "storeys": 0,
                            },
                            fp_poly,
                        )
                    )
        elif isinstance(obj, dict):
            for v in obj.values():
                if isinstance(v, (list, dict)):
                    _collect_items(v, depth + 1)

    try:
        rels = model.by_type("IfcRelDefinesByProperties")
    except Exception:
        rels = ()
    for rel in rels:
        objs = _iter_ifc_entities(getattr(rel, "RelatedObjects", None))
        if not any(_ifc_is_a_safe(o, "IfcSite") or _ifc_is_a_safe(o, "IfcProject") for o in objs):
            continue
        pdef = getattr(rel, "RelatingPropertyDefinition", None)
        if not hasattr(pdef, "id") or not _ifc_is_a_safe(pdef, "IfcPropertySet"):
            continue
        for prop in _iter_ifc_entities(getattr(pdef, "HasProperties", None)):
            nv = getattr(prop, "NominalValue", None)
            val = getattr(nv, "wrappedValue", None) if nv is not None else None
            if isinstance(val, str) and len(val) <= 2 * 1024 * 1024:
                sv = val.strip()
                if sv.startswith("{") or sv.startswith("["):
                    try:
                        parsed = json.loads(sv)
                        _collect_items(parsed, 0)
                    except Exception:
                        pass
    return out


def _mep_trade_token(ifc_type: str) -> str:
    low = ifc_type.lower()
    if "pipe" in low:
        return "pipe"
    if "duct" in low:
        return "duct"
    if "cablecarrier" in low:
        return "cablecarrier"
    if "cable" in low:
        return "cable"
    if "flow" in low:
        return "flow"
    return low


def _is_adjacent_mep_fitting_touch(
    a: dict[str, Any], b: dict[str, Any], ox: float, oy: float, oz: float
) -> bool:
    """Returns True when a same-trade MEP segment and fitting overlap only at an endpoint socket."""
    ta, tb = str(a.get("type", "")), str(b.get("type", ""))
    a_fit = "fitting" in ta.lower()
    b_fit = "fitting" in tb.lower()
    if not (a_fit ^ b_fit):
        return False
    if _mep_trade_token(ta) != _mep_trade_token(tb):
        return False
    seg = b if a_fit else a
    long_dim = max(float(seg.get("dx", 0.0)), float(seg.get("dy", 0.0)), float(seg.get("dz", 0.0)))
    if long_dim <= 0.0:
        return False
    return min(ox, oy, oz) <= min(0.15, long_dim * 0.15)


def _check_ifc(path: pathlib.Path, finding: ArtifactFinding) -> None:
    raw_bytes = path.read_bytes()
    head = raw_bytes[:256].decode("utf-8", errors="replace")
    if "ISO-10303-21" not in head:
        finding.errors.append("ifc missing ISO-10303-21 STEP header")
        return
    if len(raw_bytes) <= 40 * 1024 * 1024:
        dups = _find_duplicate_step_ids(raw_bytes.decode("utf-8", errors="replace"))
        if dups:
            finding.errors.append(
                f"ifc contains {len(dups)} duplicate STEP entity ID(s): {', '.join(dups[:8])}"
            )
    try:
        import ifcopenshell  # type: ignore

        model = ifcopenshell.open(str(path))
        finding.details["schema"] = model.schema
        finding.details["entities"] = len(list(model))
        if finding.details["entities"] < 5:
            finding.errors.append("ifc contains fewer than 5 entities")
        projects = list(model.by_type("IfcProject"))
        products = list(model.by_type("IfcProduct"))
        buildings = list(model.by_type("IfcBuilding"))
        elements = list(model.by_type("IfcElement"))
        shape_reps = list(model.by_type("IfcShapeRepresentation"))
        finding.details["ifc_projects"] = len(projects)
        finding.details["ifc_products"] = len(products)
        finding.details["ifc_buildings"] = len(buildings)
        finding.details["ifc_elements"] = len(elements)
        finding.details["shape_representations"] = len(shape_reps)
        if not projects:
            finding.errors.append("ifc missing IfcProject spatial root")
        if not products:
            finding.errors.append("ifc contains 0 IfcProduct entities")
        elif not shape_reps and not elements:
            finding.errors.append(
                "ifc contains spatial container(s) only (0 IfcShapeRepresentation and 0 IfcElement geometric content)"
            )
        elif buildings and not shape_reps:
            finding.errors.append(
                f"ifc contains {len(buildings)} IfcBuilding(s) but 0 IfcShapeRepresentation geometry"
            )
        bad_pts = 0
        for pt in model.by_type("IfcCartesianPoint"):
            coords = getattr(pt, "Coordinates", None) or ()
            if any(isinstance(v, float) and not math.isfinite(v) for v in coords):
                bad_pts += 1
        if bad_pts:
            finding.errors.append(f"ifc contains {bad_pts} IfcCartesianPoint(s) with NaN/Inf coordinates")
        bad_depths = 0
        for ext in model.by_type("IfcExtrudedAreaSolid"):
            d = getattr(ext, "Depth", None)
            if not isinstance(d, (int, float)) or not math.isfinite(d) or d <= 0:
                bad_depths += 1
        if bad_depths:
            finding.errors.append(f"ifc contains {bad_depths} IfcExtrudedAreaSolid(s) with non-positive/non-finite Depth")
        try:
            import ifcopenshell.validate  # type: ignore

            # Hard gate: strict IFC schema/type/attribute conformance (0 false positives on valid identity-placement IFC4).
            v_schema = ifcopenshell.validate.json_logger()
            ifcopenshell.validate.validate(model, v_schema, express_rules=False)
            if v_schema.statements:
                sample = _format_ifc_validation_statements(v_schema.statements, max_rules=6, max_chars=300)
                finding.errors.append(
                    f"ifc schema validation failed ({len(v_schema.statements)} violations across {len(sample)} rule(s)): {'; '.join(sample)}"
                )
            else:
                # Advisory: EXPRESS WHERE-rules (e.g. optional ObjectPlacement WR1) surfaced as warnings, never hard-blocking valid STEP solids.
                v_expr = ifcopenshell.validate.json_logger()
                ifcopenshell.validate.validate(model, v_expr, express_rules=True)
                if v_expr.statements:
                    sample = _format_ifc_validation_statements(v_expr.statements, max_rules=3, max_chars=180)
                    finding.warnings.append(
                        f"ifc EXPRESS WHERE-rule advisory ({len(v_expr.statements)}): {'; '.join(sample)}"
                    )
        except ImportError:
            pass
        try:
            import ifcopenshell.geom  # type: ignore

            unit_scale_m: float | None = None
            try:
                import ifcopenshell.util.unit as _ifc_unit  # type: ignore

                unit_scale_m = float(_ifc_unit.calculate_unit_scale(model))
            except Exception:
                unit_scale_m = None

            storey_counts: dict[int, int] = {}
            for rel in model.by_type("IfcRelAggregates"):
                parent = getattr(rel, "RelatingObject", None)
                if hasattr(parent, "id") and _ifc_is_a_safe(parent, "IfcBuilding"):
                    st_cnt = sum(
                        1
                        for ch in _iter_ifc_entities(getattr(rel, "RelatedObjects", None))
                        if _ifc_is_a_safe(ch, "IfcBuildingStorey")
                    )
                    if st_cnt:
                        storey_counts[parent.id()] = storey_counts.get(parent.id(), 0) + st_cnt

            linked_pairs = _build_ifc_linked_pairs(model)
            fam_rank = {
                "building": 0,
                "civil_circulation": 1,
                "mep_flow": 2,
                "structural": 3,
                "equipment_furniture": 4,
                "other": 5,
                "finish": 6,
                "spatial_zone": 7,
                "site_boundary": 8,
            }
            prod_families: dict[int, str] = {}
            body_raw = [pr for pr in products if _product_has_3d_body(pr)]
            for pr in body_raw:
                prod_families[int(pr.id())] = _classify_ifc_family(pr)

            def _prod_sort_key(pr: Any) -> tuple[int, str, int]:
                fam = prod_families.get(int(pr.id()), "other")
                return (fam_rank.get(fam, 5), str(getattr(pr, "Name", "") or ""), int(pr.id()))

            body_prods = sorted(body_raw, key=_prod_sort_key)
            if body_prods:
                settings = ifcopenshell.geom.settings()
                try:
                    settings.set("use-world-coords", True)
                except Exception:
                    try:
                        settings.set(settings.USE_WORLD_COORDS, True)
                    except Exception:
                        pass
                try:
                    from shapely.geometry import MultiPoint as _ShMultiPoint  # type: ignore
                    from shapely.geometry import Polygon as _ShPolygon  # type: ignore
                    from shapely.ops import unary_union as _sh_union  # type: ignore

                    has_shapely = True
                except ImportError:
                    has_shapely = False

                geom_errs: list[str] = []
                spatial_items: list[dict[str, Any]] = []
                poly_map: list[Any] = []
                checked_count = 0
                t_geom_start = time.monotonic()
                use_exact_union_all = len(body_prods) <= 80
                for pr in body_prods[:_IFC_MAX_GEOM_PRODUCTS]:
                    if checked_count >= 40 and (time.monotonic() - t_geom_start) > _IFC_GEOM_TIME_BUDGET_SEC:
                        break
                    checked_count += 1
                    pname = str(getattr(pr, "Name", "") or f"#{pr.id()}")
                    fam = prod_families.get(int(pr.id()), "other")
                    try:
                        sh = ifcopenshell.geom.create_shape(settings, pr)
                        verts = getattr(sh.geometry, "verts", ())
                        faces = getattr(sh.geometry, "faces", ())
                        if len(verts) < 9:
                            geom_errs.append(f"{pr.is_a()}({pname}): <3 vertices")
                            continue
                        pts = [
                            (float(verts[i]), float(verts[i + 1]), float(verts[i + 2]))
                            for i in range(0, len(verts) - 2, 3)
                        ]
                        xs = [q[0] for q in pts]
                        ys = [q[1] for q in pts]
                        zs = [q[2] for q in pts]
                        x0, x1 = min(xs), max(xs)
                        y0, y1 = min(ys), max(ys)
                        z0, z1 = min(zs), max(zs)
                        dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
                        bbox_area = dx * dy
                        fp_poly = None
                        area_m2 = bbox_area
                        if has_shapely:
                            try:
                                need_exact = use_exact_union_all or fam in ("building", "civil_circulation")
                                if need_exact and faces and len(faces) <= 9000:
                                    tris = []
                                    for fi in range(0, len(faces) - 2, 3):
                                        p0 = pts[faces[fi]]
                                        p1 = pts[faces[fi + 1]]
                                        p2 = pts[faces[fi + 2]]
                                        a2 = abs(
                                            (p1[0] - p0[0]) * (p2[1] - p0[1])
                                            - (p2[0] - p0[0]) * (p1[1] - p0[1])
                                        )
                                        if a2 > 1e-8:
                                            tp = _ShPolygon(
                                                [(p0[0], p0[1]), (p1[0], p1[1]), (p2[0], p2[1])]
                                            )
                                            if tp.is_valid and tp.area > 1e-8:
                                                tris.append(tp)
                                    if tris:
                                        fp_poly = _sh_union(tris)
                                if fp_poly is None or fp_poly.is_empty:
                                    fp_poly = _ShMultiPoint([(q[0], q[1]) for q in pts]).convex_hull
                                if not fp_poly.is_valid:
                                    fp_poly = fp_poly.buffer(0)
                                area_m2 = float(fp_poly.area)
                            except Exception:
                                fp_poly = None
                                area_m2 = bbox_area
                        if dz <= 1e-6 or area_m2 <= 1e-6:
                            finding.warnings.append(
                                f"ifc degenerate geometry on {pr.is_a()} '{pname}' (dz={dz:.4f}m, area={area_m2:.4f}m2)"
                            )
                        spatial_items.append(
                            {
                                "id": int(pr.id()),
                                "type": pr.is_a(),
                                "name": pname,
                                "family": fam,
                                "bbox": [round(x0, 3), round(y0, 3), round(z0, 3), round(x1, 3), round(y1, 3), round(z1, 3)],
                                "dx": round(dx, 3),
                                "dy": round(dy, 3),
                                "dz": round(dz, 3),
                                "area_m2": round(area_m2, 3),
                                "bbox_area_m2": round(bbox_area, 3),
                                "storeys": storey_counts.get(pr.id(), 0),
                            }
                        )
                        poly_map.append(fp_poly)
                    except Exception as gexc:
                        geom_errs.append(f"{pr.is_a()}({pname}): {str(gexc)[:110]}")

                # Also extract general 2D polyline corridors encoded on IfcSite/IfcProject PropertySets
                pset_corridors = _extract_ifc_pset_corridors(model, has_shapely)
                corridor_items: list[dict[str, Any]] = []
                corridor_polys: list[Any] = []
                for c_item, c_poly in pset_corridors:
                    corridor_items.append(c_item)
                    corridor_polys.append(c_poly)

                finding.details["body_products_checked"] = checked_count
                if spatial_items:
                    sx0 = min(it["bbox"][0] for it in spatial_items)
                    sy0 = min(it["bbox"][1] for it in spatial_items)
                    sz0 = min(it["bbox"][2] for it in spatial_items)
                    sx1 = max(it["bbox"][3] for it in spatial_items)
                    sy1 = max(it["bbox"][4] for it in spatial_items)
                    sz1 = max(it["bbox"][5] for it in spatial_items)

                    fam_counts: dict[str, int] = {}
                    for it in spatial_items:
                        f_k = it["family"]
                        fam_counts[f_k] = fam_counts.get(f_k, 0) + 1
                    for it in corridor_items:
                        f_k = it["family"]
                        fam_counts[f_k] = fam_counts.get(f_k, 0) + 1

                    # 1. Building-vs-building 2D overlaps & closest XY clearances
                    bldg_idxs = [i for i, it in enumerate(spatial_items) if it["family"] == "building"]
                    check_bldg_mode = len(bldg_idxs) >= 2
                    overlaps: list[dict[str, Any]] = []
                    clearances: list[dict[str, Any]] = []
                    if check_bldg_mode:
                        for ii in range(len(bldg_idxs)):
                            ia = bldg_idxs[ii]
                            a = spatial_items[ia]
                            ba = a["bbox"]
                            pa = poly_map[ia]
                            for jj in range(ii + 1, len(bldg_idxs)):
                                ib = bldg_idxs[jj]
                                b = spatial_items[ib]
                                bb = b["bbox"]
                                pb = poly_map[ib]
                                bx_ov = max(0.0, min(ba[3], bb[3]) - max(ba[0], bb[0]))
                                by_ov = max(0.0, min(ba[4], bb[4]) - max(ba[1], bb[1]))
                                inter_a = 0.0
                                dist_m: float | None = None
                                if pa is not None and pb is not None:
                                    try:
                                        if bx_ov > 0.0 and by_ov > 0.0:
                                            inter_a = float(pa.intersection(pb).area)
                                        dist_m = float(pa.distance(pb))
                                    except Exception:
                                        inter_a = bx_ov * by_ov
                                else:
                                    inter_a = bx_ov * by_ov
                                    gx = max(0.0, max(ba[0] - bb[3], bb[0] - ba[3]))
                                    gy = max(0.0, max(ba[1] - bb[4], bb[1] - ba[4]))
                                    dist_m = math.hypot(gx, gy)
                                if inter_a > 0.05:
                                    overlaps.append(
                                        {"a": a["name"], "b": b["name"], "area_m2": round(inter_a, 3)}
                                    )
                                elif dist_m is not None:
                                    clearances.append(
                                        {"a": a["name"], "b": b["name"], "clearance_m": round(dist_m, 3)}
                                    )

                    # 2. Cross-category 2D footprint overlaps (civil_circulation vs building)
                    cross_overlaps: list[dict[str, Any]] = []
                    circ_entries: list[tuple[dict[str, Any], Any]] = [
                        (spatial_items[i], poly_map[i])
                        for i, it in enumerate(spatial_items)
                        if it["family"] == "civil_circulation"
                    ]
                    for ci_item, ci_poly in zip(corridor_items, corridor_polys):
                        circ_entries.append((ci_item, ci_poly))
                    if bldg_idxs and circ_entries:
                        for c_item, c_poly in circ_entries:
                            bc = c_item["bbox"]
                            cid = c_item.get("id")
                            for ib in bldg_idxs:
                                b_item = spatial_items[ib]
                                bid = b_item.get("id")
                                if cid is not None and bid is not None:
                                    pair_k = (cid, bid) if cid < bid else (bid, cid)
                                    if pair_k in linked_pairs:
                                        continue
                                bb = b_item["bbox"]
                                bx_ov = max(0.0, min(bc[3], bb[3]) - max(bc[0], bb[0]))
                                by_ov = max(0.0, min(bc[4], bb[4]) - max(bc[1], bb[1]))
                                if bx_ov <= 0.0 or by_ov <= 0.0:
                                    continue
                                pb = poly_map[ib]
                                if c_poly is not None and pb is not None:
                                    try:
                                        inter_a = float(c_poly.intersection(pb).area)
                                    except Exception:
                                        inter_a = bx_ov * by_ov
                                else:
                                    inter_a = bx_ov * by_ov
                                if inter_a > 0.05:
                                    cross_overlaps.append(
                                        {
                                            "a": c_item["name"],
                                            "a_family": "civil_circulation",
                                            "a_type": c_item["type"],
                                            "b": b_item["name"],
                                            "b_family": "building",
                                            "b_type": b_item["type"],
                                            "area_m2": round(inter_a, 3),
                                        }
                                    )

                    # 3. 3D hard clash sweep-line across mep_flow / structural / equipment_furniture
                    clashes_3d: list[dict[str, Any]] = []
                    clash_elig = [
                        i
                        for i, it in enumerate(spatial_items)
                        if it["family"] in ("mep_flow", "structural", "equipment_furniture")
                    ]
                    if len(clash_elig) >= 2:
                        clash_elig.sort(key=lambda idx: spatial_items[idx]["bbox"][0])
                        for ii in range(len(clash_elig)):
                            ia = clash_elig[ii]
                            a = spatial_items[ia]
                            ba = a["bbox"]
                            fa = a["family"]
                            pa = poly_map[ia]
                            id_a = a["id"]
                            for jj in range(ii + 1, len(clash_elig)):
                                ib = clash_elig[jj]
                                b = spatial_items[ib]
                                bb = b["bbox"]
                                if bb[0] >= ba[3] - 0.01:
                                    break
                                fb = b["family"]
                                # Avoid structural-vs-structural beam/column touch noise & furniture-vs-furniture flush racks
                                if fa != "mep_flow" and fb != "mep_flow":
                                    if fa == fb:
                                        continue
                                id_b = b["id"]
                                pair_k = (id_a, id_b) if id_a < id_b else (id_b, id_a)
                                if pair_k in linked_pairs:
                                    continue
                                ox = min(ba[3], bb[3]) - max(ba[0], bb[0])
                                oy = min(ba[4], bb[4]) - max(ba[1], bb[1])
                                oz = min(ba[5], bb[5]) - max(ba[2], bb[2])
                                pen_tol = 0.02 if (fa != "mep_flow" and fb != "mep_flow") else 0.01
                                if ox <= pen_tol or oy <= pen_tol or oz <= pen_tol:
                                    continue
                                if fa == "mep_flow" and fb == "mep_flow" and _is_adjacent_mep_fitting_touch(a, b, ox, oy, oz):
                                    continue
                                pb = poly_map[ib]
                                xy_area = ox * oy
                                if pa is not None and pb is not None:
                                    try:
                                        xy_area = float(pa.intersection(pb).area)
                                    except Exception:
                                        xy_area = ox * oy
                                if xy_area <= 1e-4:
                                    continue
                                vol_m3 = xy_area * oz
                                clashes_3d.append(
                                    {
                                        "a": a["name"],
                                        "a_family": fa,
                                        "a_type": a["type"],
                                        "b": b["name"],
                                        "b_family": fb,
                                        "b_type": b["type"],
                                        "ox": round(ox, 3),
                                        "oy": round(oy, 3),
                                        "oz": round(oz, 3),
                                        "vol_m3": round(vol_m3, 5),
                                    }
                                )

                    overlaps.sort(key=lambda o: -o["area_m2"])
                    cross_overlaps.sort(key=lambda o: -o["area_m2"])
                    clashes_3d.sort(key=lambda c: -c["vol_m3"])
                    clearances.sort(key=lambda c: c["clearance_m"])
                    scene_ext_m = round(max(sx1 - sx0, sy1 - sy0), 3)

                    # 4. General-purpose spatial containment (orphan IfcElement), unit-scale & collapsed MEP checks
                    contained_ids: set[int] = set()
                    for rel in model.by_type("IfcRelContainedInSpatialStructure"):
                        for ch in _iter_ifc_entities(getattr(rel, "RelatedElements", None)):
                            contained_ids.add(int(ch.id()))
                    for rtype in ("IfcRelAggregates", "IfcRelNests"):
                        try:
                            for rel in model.by_type(rtype):
                                for ch in _iter_ifc_entities(getattr(rel, "RelatedObjects", None)):
                                    contained_ids.add(int(ch.id()))
                        except Exception:
                            pass
                    try:
                        for rel in model.by_type("IfcRelFillsElement"):
                            ch = getattr(rel, "RelatedBuildingElement", None)
                            if hasattr(ch, "id"):
                                contained_ids.add(int(ch.id()))
                    except Exception:
                        pass
                    orphan_elems: list[str] = []
                    for el in elements:
                        if _ifc_is_a_safe(el, "IfcFeatureElement") or _ifc_is_a_safe(el, "IfcVirtualElement"):
                            continue
                        if int(el.id()) not in contained_ids:
                            orphan_elems.append(f"{el.is_a()} '{getattr(el, 'Name', None) or f'#{el.id()}'}'")
                    if orphan_elems:
                        finding.warnings.append(
                            f"ifc has {len(orphan_elems)}/{len(elements)} IfcElement(s) not assigned to any spatial "
                            f"container (IfcRelContainedInSpatialStructure/IfcRelAggregates): {', '.join(orphan_elems[:5])}"
                        )

                    if len(spatial_items) >= 3 and isinstance(unit_scale_m, (int, float)):
                        if unit_scale_m <= 0.01 and scene_ext_m < 0.25:
                            finding.warnings.append(
                                f"ifc unit-scale mismatch suspected: length unit scale is {unit_scale_m:g}m (mm/cm) "
                                f"yet {len(spatial_items)} Body products span only {scene_ext_m:.4f}m — verify placement "
                                "coordinates were not divided by 1000"
                            )
                        elif unit_scale_m >= 0.5 and scene_ext_m > 50_000.0:
                            finding.warnings.append(
                                f"ifc unit-scale mismatch suspected: length unit scale is {unit_scale_m:g}m yet "
                                f"{len(spatial_items)} Body products span {scene_ext_m:.1f}m (>50 km) — verify "
                                "coordinates were not written in millimetres inside a metre model"
                            )

                    collapsed_mep: list[str] = []
                    for it in spatial_items:
                        if it["type"] in _IFC_MEP_FLOW_SEGMENT_TYPES:
                            max_d = max(float(it["dx"]), float(it["dy"]), float(it["dz"]))
                            min_d = min(float(it["dx"]), float(it["dy"]), float(it["dz"]))
                            if max_d < 0.01 or min_d <= 1e-5:
                                collapsed_mep.append(
                                    f"{it['type']} '{it['name']}' ({it['dx']:.4f}x{it['dy']:.4f}x{it['dz']:.4f}m)"
                                )
                    if collapsed_mep:
                        finding.warnings.append(
                            f"ifc has {len(collapsed_mep)} collapsed/zero-length MEP flow segment(s): {', '.join(collapsed_mep[:6])}"
                        )

                    for ov in overlaps[:6]:
                        finding.warnings.append(
                            f"ifc spatial overlap between '{ov['a']}' and '{ov['b']}' (2D overlap={ov['area_m2']:.2f} m2)"
                        )
                    for cov in cross_overlaps[:10]:
                        finding.warnings.append(
                            f"ifc cross-category 2D overlap ({cov['a_family']} vs {cov['b_family']}): "
                            f"'{cov['a']}' intersects '{cov['b']}' (2D overlap={cov['area_m2']:.2f} m2)"
                        )
                    for cl in clashes_3d[:10]:
                        finding.warnings.append(
                            f"ifc 3D hard clash ({cl['a_family']} vs {cl['b_family']}): "
                            f"{cl['a_type']} '{cl['a']}' <-> {cl['b_type']} '{cl['b']}' "
                            f"(overlap={cl['ox']:.2f}x{cl['oy']:.2f}x{cl['oz']:.2f}m, vol={cl['vol_m3']:.4f}m3)"
                        )
                    # Strip internal entity IDs before storing compact summary payload
                    compact_prods = [
                        {k: v for k, v in it.items() if k != "id"}
                        for it in spatial_items[:40]
                    ]
                    finding.details["ifc_spatial"] = {
                        "unit_scale_m": unit_scale_m,
                        "product_count": len(body_prods),
                        "products_checked": checked_count,
                        "family_counts": fam_counts,
                        "scene_bbox": [round(sx0, 3), round(sy0, 3), round(sz0, 3), round(sx1, 3), round(sy1, 3), round(sz1, 3)],
                        "scene_extent_m": scene_ext_m,
                        "products": compact_prods,
                        "overlaps": overlaps[:10],
                        "cross_category_overlaps": cross_overlaps[:10],
                        "cross_category_overlap_count": len(cross_overlaps),
                        "clashes_3d": clashes_3d[:10],
                        "clash_3d_count": len(clashes_3d),
                        "closest_pairs": clearances[:6],
                        "orphan_element_count": len(orphan_elems),
                        "collapsed_mep_count": len(collapsed_mep),
                    }
                if geom_errs:
                    finding.errors.append(
                        f"ifc 3D geometry tessellation failed on {len(geom_errs)}/{max(checked_count, 1)} Body product(s): {'; '.join(geom_errs[:4])}"
                    )
        except ImportError:
            pass
    except ImportError:
        finding.warnings.append("ifcopenshell unavailable; checked STEP header only")
    except Exception as exc:
        finding.errors.append(f"ifc failed to open: {exc}")


def _check_dxf(path: pathlib.Path, finding: ArtifactFinding) -> None:
    try:
        import ezdxf  # type: ignore

        doc = ezdxf.readfile(str(path))
        msp = doc.modelspace()
        msp_count = len(msp)
        finding.details["dxf_version"] = doc.dxfversion
        finding.details["modelspace_entities"] = msp_count
        finding.details["layers"] = len(doc.layers)
        if msp_count == 0:
            finding.errors.append("dxf modelspace has 0 entities")
            return
        aud = doc.audit()
        if aud.has_errors:
            sample = [str(e)[:120] for e in aud.errors[:5]]
            finding.errors.append(f"dxf audit found {len(aud.errors)} structural error(s): {'; '.join(sample)}")
        text_count = 0
        placeholders: list[str] = []
        non_finite = 0
        for ent in msp:
            dxft = ent.dxftype()
            if dxft in ("TEXT", "MTEXT"):
                text_count += 1
                txt = (ent.dxf.text if dxft == "TEXT" else ent.plain_text()).strip()
                if txt and PLACEHOLDER_CELL_RE.match(txt):
                    placeholders.append(txt)
            for attr in ("start", "end", "center", "insert"):
                if ent.dxf.hasattr(attr):
                    pt = ent.dxf.get(attr)
                    if any(isinstance(c, float) and not math.isfinite(c) for c in pt):
                        non_finite += 1
                        break
        finding.details["text_entities"] = text_count
        geom_count = msp_count - text_count
        finding.details["geom_entities"] = geom_count
        if non_finite:
            finding.errors.append(f"dxf contains {non_finite} entity/entities with NaN/Inf coordinates")
        if placeholders:
            finding.errors.append(
                f"dxf contains {len(placeholders)} unresolved placeholder text entity/entities: {', '.join(placeholders[:6])}"
            )
        if geom_count == 0 and text_count <= 2 and not placeholders:
            finding.warnings.append(
                f"dxf appears to be a minimal text-only stub ({text_count} text entity/entities, 0 geometric entities) — "
                "verify drawing geometry / schedule entities were actually populated"
            )
    except ImportError:
        txt = path.read_text(encoding="utf-8", errors="replace")
        if "EOF" not in txt or "SECTION" not in txt:
            finding.errors.append("dxf missing SECTION/EOF markers")
    except Exception as exc:
        finding.errors.append(f"dxf failed to parse: {exc}")


def _check_zip(
    path: pathlib.Path,
    finding: ArtifactFinding,
    *,
    template_baselines: list[dict[str, Any]] | None = None,
) -> None:
    baselines = list(template_baselines or [])
    if not baselines:
        baselines = _discover_local_xlsx_templates(path)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                finding.errors.append(f"corrupt zip member: {bad}")
                return
            infos = [i for i in zf.infolist() if not i.is_dir()]
            finding.details["member_count"] = len(infos)
            finding.details["members"] = [i.filename for i in infos[:30]]
            if not infos:
                finding.errors.append("zip archive contains 0 files")
                return
            empty_members = [i.filename for i in infos if i.file_size == 0]
            if empty_members:
                finding.errors.append(
                    f"zip contains empty 0-byte member(s): {', '.join(empty_members[:5])}"
                )
            # Deep inside-ZIP inspection for common engineering deliverables
            for info in infos:
                if info.file_size == 0 or info.file_size > 40 * 1024 * 1024:
                    continue
                mext = pathlib.Path(info.filename).suffix.lower()
                if mext == ".xlsx":
                    sub_det: dict[str, Any] = {}
                    _audit_xlsx_bytes(
                        zf.read(info.filename),
                        f"zip member {info.filename}",
                        finding.errors,
                        finding.warnings,
                        sub_det,
                        source_path=None,
                        member_name=info.filename,
                        template_baselines=baselines,
                    )
                    if sub_det.get("sheets"):
                        finding.details.setdefault("zip_xlsx_sheets", {})[info.filename] = sub_det["sheets"][:20]
                    if sub_det.get("xlsx_uniform_tables"):
                        finding.details.setdefault("xlsx_uniform_tables", []).extend(
                            sub_det["xlsx_uniform_tables"][:10]
                        )
                elif mext == ".docx":
                    _audit_docx_bytes(zf.read(info.filename), f"zip:{info.filename}", finding.errors)
                elif mext == ".dxf":
                    raw_dxf = zf.read(info.filename)
                    with tempfile.TemporaryDirectory(prefix="ple_zip_dxf_") as td:
                        tmp_dxf = pathlib.Path(td) / "member.dxf"
                        tmp_dxf.write_bytes(raw_dxf)
                        sub_f = ArtifactFinding(path=info.filename, ok=False)
                        _check_dxf(tmp_dxf, sub_f)
                        for e in sub_f.errors:
                            finding.errors.append(f"zip member {info.filename}: {e}")
                        for w in sub_f.warnings:
                            finding.warnings.append(f"zip member {info.filename}: {w}")
                elif mext == ".pdf":
                    _audit_pdf_bytes(zf.read(info.filename), f"zip member {info.filename}", finding.errors, finding.warnings)
                elif mext == ".ifc":
                    raw_ifc = zf.read(info.filename)
                    with tempfile.TemporaryDirectory(prefix="ple_zip_ifc_") as td:
                        tmp_ifc = pathlib.Path(td) / "member.ifc"
                        tmp_ifc.write_bytes(raw_ifc)
                        sub_f = ArtifactFinding(path=info.filename, ok=False)
                        _check_ifc(tmp_ifc, sub_f)
                        for e in sub_f.errors:
                            finding.errors.append(f"zip member {info.filename}: {e}")
                        for w in sub_f.warnings:
                            finding.warnings.append(f"zip member {info.filename}: {w}")
                        if "ifc_spatial" in sub_f.details and "ifc_spatial" not in finding.details:
                            finding.details["ifc_spatial"] = sub_f.details["ifc_spatial"]
                elif mext == ".csv":
                    _audit_csv_bytes(zf.read(info.filename), f"zip member {info.filename}", finding.errors, finding.warnings)
                elif mext == ".json":
                    _audit_json_bytes(zf.read(info.filename), f"zip member {info.filename}", finding.errors)
                elif mext == ".md":
                    _audit_markdown_bytes(zf.read(info.filename), f"zip member {info.filename}", finding.errors)
                elif mext == ".py":
                    try:
                        compile(zf.read(info.filename).decode("utf-8", errors="replace"), info.filename, "exec")
                    except SyntaxError as exc:
                        finding.errors.append(f"zip member {info.filename} python syntax error: {exc}")
    except zipfile.BadZipFile as exc:
        finding.errors.append(f"invalid zip archive: {exc}")


def _infer_script_output_name(src: str) -> str:
    low = src.lower()
    if "ifcopenshell" in low or ".ifc" in low:
        return "model.ifc"
    if "ezdxf" in low or ".dxf" in low:
        return "out.dxf"
    if ".xlsx" in low:
        return "out.xlsx"
    if ".zip" in low:
        return "submission.zip"
    if ".json" in low:
        return "out.json"
    return "artifact.out"


def _check_py_deliverable(path: pathlib.Path, finding: ArtifactFinding) -> None:
    try:
        py_compile.compile(str(path), doraise=True)
    except py_compile.PyCompileError as exc:
        finding.errors.append(f"python syntax error: {exc}")
        return
    # Skip isolated execution for library modules or test files
    if path.name.startswith("test_") or path.name == "__init__.py":
        return
    src = path.read_text(encoding="utf-8", errors="replace")
    uses_argv1 = bool(re.search(r"sys\.argv\s*\[\s*1\s*\]", src))
    is_cli_gen = uses_argv1 or ("if __name__" in src and ("argparse" in src or "ifcopenshell" in src or "output/" in src))
    if not is_cli_gen:
        return
    out_name = _infer_script_output_name(src)
    with tempfile.TemporaryDirectory(prefix="ple_py_scratch_") as td:
        td_path = pathlib.Path(td)
        (td_path / "output").mkdir()
        tmp_script = td_path / path.name
        shutil.copyfile(path, tmp_script)
        tmp_out = td_path / out_name
        try:
            proc = subprocess.run(
                [sys.executable, str(tmp_script), str(tmp_out)],
                cwd=str(td_path),
                capture_output=True,
                text=True,
                timeout=45,
            )
        except subprocess.TimeoutExpired:
            finding.errors.append("isolated scratch execution timed out (>45s)")
            return
        finding.details["scratch_rc"] = proc.returncode
        if proc.returncode != 0:
            err_diag = _format_scratch_py_error(path.name, proc.stderr or "", proc.stdout or "")
            finding.errors.append(
                f"isolated scratch execution failed (rc={proc.returncode}): {err_diag} — "
                "deliverable script must run self-contained from any working directory without relative input paths"
            )
            return
        if uses_argv1 and (not tmp_out.is_file() or tmp_out.stat().st_size == 0):
            finding.errors.append(
                f"script references sys.argv[1] but wrote no non-empty deliverable to sys.argv[1] ({out_name})"
            )
            return
        if tmp_out.is_file() and tmp_out.stat().st_size > 0:
            finding.details["scratch_output_bytes"] = tmp_out.stat().st_size
            if tmp_out.suffix.lower() in (".ifc", ".dxf", ".xlsx", ".zip", ".json", ".pdf", ".docx"):
                sub = audit_local_file(tmp_out)
                for e in sub.errors:
                    finding.errors.append(f"generated {out_name}: {e}")
                for w in sub.warnings:
                    finding.warnings.append(f"generated {out_name}: {w}")
                if "ifc_spatial" in sub.details and "ifc_spatial" not in finding.details:
                    finding.details["ifc_spatial"] = sub.details["ifc_spatial"]


def audit_local_file(
    path: str | pathlib.Path,
    *,
    template_baselines: dict[str, list[str]] | list[dict[str, Any]] | None = None,
) -> ArtifactFinding:
    """Runs deterministic format and integrity checks on a single local file."""
    p = pathlib.Path(path)
    finding = ArtifactFinding(path=str(p), ok=False)
    if p.is_symlink():
        finding.errors.append("deliverable must be a regular file, not a symlink")
        return finding
    if not p.exists():
        finding.errors.append("file does not exist")
        return finding
    if not p.is_file():
        finding.errors.append("path is not a regular file")
        return finding

    size = p.stat().st_size
    finding.size = size
    if size == 0:
        finding.errors.append("file is empty (0 bytes)")
        return finding
    if size > MAX_DELIVERABLE_BYTES:
        finding.errors.append(
            f"file exceeds 95 MiB competition limit ({size} bytes)"
        )
        return finding

    norm_baselines = _normalize_template_baselines(template_baselines)
    ext = p.suffix.lower()
    if ext == ".zip":
        _check_zip(p, finding, template_baselines=norm_baselines)
    elif ext == ".xlsx":
        _check_xlsx(p, finding, template_baselines=norm_baselines)
    elif ext == ".docx":
        _check_docx(p, finding)
    elif ext == ".pdf":
        _check_pdf(p, finding)
    elif ext == ".ifc":
        _check_ifc(p, finding)
    elif ext == ".dxf":
        _check_dxf(p, finding)
    elif ext == ".csv":
        _check_csv(p, finding)
    elif ext == ".py":
        _check_py_deliverable(p, finding)
    elif ext == ".json":
        _audit_json_bytes(p.read_bytes(), p.name, finding.errors, finding.details)
    elif ext == ".md":
        _audit_markdown_bytes(p.read_bytes(), p.name, finding.errors, finding.details)

    finding.ok = len(finding.errors) == 0
    return finding


def audit_local_deliverables(
    paths: list[str] | tuple[str, ...],
    *,
    required_dirs: list[str] | tuple[str, ...] = (),
    template_baselines: dict[str, list[str]] | list[dict[str, Any]] | None = None,
) -> AuditReport:
    """Audits explicit local deliverable files and optional required deliverable directories."""
    findings = [audit_local_file(p, template_baselines=template_baselines) for p in paths]
    seen_real: set[str] = set()
    for p in paths:
        try:
            seen_real.add(os.path.realpath(str(p)))
        except OSError:
            pass
    for d_raw in required_dirs:
        dp = pathlib.Path(d_raw)
        if not dp.is_dir():
            findings.append(
                ArtifactFinding(
                    path=str(dp),
                    ok=False,
                    errors=["required deliverable directory does not exist"],
                )
            )
            continue
        discovered: list[pathlib.Path] = []
        for cand in sorted(dp.rglob("*")):
            if (
                not cand.is_file()
                or cand.name.startswith(".")
                or cand.name.startswith("_ple_")
                or "__pycache__" in cand.parts
                or ".git" in cand.parts
                or cand.suffix == ".pyc"
            ):
                continue
            try:
                rp = os.path.realpath(str(cand))
            except OSError:
                rp = str(cand)
            if rp in seen_real:
                continue
            seen_real.add(rp)
            discovered.append(cand)
        if not discovered:
            findings.append(
                ArtifactFinding(
                    path=str(dp),
                    ok=False,
                    errors=["required deliverable directory contains 0 deliverable files"],
                )
            )
            continue
        for cand in discovered[:20]:
            findings.append(audit_local_file(cand, template_baselines=template_baselines))
    passed = all(f.ok for f in findings) if findings else True
    return AuditReport(passed=passed, findings=findings)


def mirrored_double_prefix_candidates(canonical_posix: str) -> list[str]:
    """Returns deterministic double-prefix mirrored path candidates for a canonical POSIX path.

    Example: `/filesystem/proj/output/submission.zip` ->
      [`/filesystem/filesystem/proj/output/submission.zip`]
    Example: `/app/files/proj/submission/model.ifc` ->
      [`/app/files/app/files/proj/submission/model.ifc`, `/app/app/files/proj/submission/model.ifc`]
    Strictly general-purpose: never guesses arbitrary directories.
    """
    norm = posixpath.normpath(canonical_posix or "")
    if not norm.startswith("/") or norm == "/":
        return []
    parts = [p for p in norm.split("/") if p]
    if len(parts) < 2:
        return []
    cands: list[str] = []
    # 1-segment repeat: /top/rest -> /top/top/rest
    c1 = "/" + "/".join([parts[0], parts[0]] + parts[1:])
    if c1 != norm:
        cands.append(c1)
    # 2-segment repeat: /a/b/rest -> /a/b/a/b/rest
    if len(parts) >= 3:
        c2 = "/" + "/".join(parts[:2] + parts[:2] + parts[2:])
        if c2 != norm and c2 not in cands:
            cands.append(c2)
    return cands


def build_container_probe_script(workdir: str) -> str:
    """Returns a compact bash+python one-shot probe run inside the task container.

    Collects file inventory (paths, sizes, mtimes, PDF page counts), chronological
    `.eml` header ledger (Date/From/Subject), multi-sheet `.xlsx` worksheet names,
    `.dxf` drawing layer/entity index, and available engineering solvers without
    spending any LLM tokens.
    """
    py_code = r"""
import email.parser, email.utils, importlib, json, os, pathlib, xml.etree.ElementTree as ET, zipfile

wd = os.environ.get("PLE_WORKDIR", os.getcwd())
roots = []
seen_roots = set()
for cand in (wd, "/workspace", "/filesystem", "/app/files", "/app"):
    if os.path.isdir(cand):
        rp = os.path.realpath(cand)
        if rp not in seen_roots:
            seen_roots.add(rp)
            roots.append(cand)

files = []
seen_real = set()
for root in roots:
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in sorted(dns) if d not in (".git", "__pycache__", "node_modules", ".venv")]
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            rp = os.path.realpath(full)
            if rp in seen_real:
                continue
            seen_real.add(rp)
            try:
                st = os.stat(full)
                files.append({"path": full, "size": st.st_size, "mtime": int(st.st_mtime)})
            except OSError:
                pass
        if len(files) >= 300:
            break

# Zero-token PDF page counts so agents avoid blindly dumping 100+ page standards to stdout
pdf_checked = 0
fitz_mod = None
pypdf_mod = None
try:
    import pymupdf as fitz_mod
except Exception:
    try:
        import fitz as fitz_mod
    except Exception:
        try:
            import pypdf as pypdf_mod
        except Exception:
            pass
if fitz_mod is not None or pypdf_mod is not None:
    for f in files:
        if pdf_checked >= 40:
            break
        fp = f["path"]
        if fp.lower().endswith(".pdf") and 0 < f["size"] <= 80 * 1024 * 1024:
            pdf_checked += 1
            try:
                if fitz_mod is not None:
                    doc = fitz_mod.open(fp)
                    f["pages"] = len(doc)
                    doc.close()
                else:
                    f["pages"] = len(pypdf_mod.PdfReader(fp).pages)
            except Exception:
                pass

eml_ledger = []
hp = email.parser.HeaderParser()
for f in files:
    if len(eml_ledger) >= 30:
        break
    fp = f["path"]
    if fp.lower().endswith(".eml") and f["size"] <= 10 * 1024 * 1024:
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                head_txt = fh.read(8192)
            msg = hp.parsestr(head_txt, headersonly=True)
            date_s = str(msg.get("Date") or "").strip()[:60]
            from_s = str(msg.get("From") or "").strip()[:80]
            subj_s = str(msg.get("Subject") or "").strip()[:120]
            ts = 0.0
            try:
                dt = email.utils.parsedate_to_datetime(date_s) if date_s else None
                if dt is not None:
                    ts = dt.timestamp()
            except Exception:
                ts = 0.0
            eml_ledger.append({"path": fp, "date": date_s, "from": from_s, "subject": subj_s, "ts": ts})
        except Exception:
            pass
eml_ledger.sort(key=lambda e: (e["ts"] == 0.0, e["ts"], e["path"]))

xlsx_sheets = []
_opx = None
try:
    import openpyxl as _opx
except Exception:
    _opx = None
for f in files:
    if len(xlsx_sheets) >= 25:
        break
    fp = f["path"]
    if fp.lower().endswith(".xlsx") and 0 < f["size"] <= 25 * 1024 * 1024:
        try:
            with zipfile.ZipFile(fp, "r") as zf:
                if "xl/workbook.xml" in zf.namelist():
                    xroot = ET.fromstring(zf.read("xl/workbook.xml"))
                    names = [el.attrib.get("name", "") for el in xroot.iter() if el.tag.endswith("}sheet") or el.tag == "sheet"]
                    names = [n for n in names if n]
                    if names:
                        entry_x = {"path": fp, "sheets": names[:25]}
                        low_fp = fp.lower()
                        if _opx is not None and f["size"] <= 2 * 1024 * 1024 and any(k in low_fp for k in ("template", "blank", "starter", "/forms/")):
                            try:
                                wb_h = _opx.load_workbook(fp, read_only=True, data_only=True)
                                hdrs = {}
                                for sn in names[:15]:
                                    if sn not in wb_h.sheetnames:
                                        continue
                                    ws_h = wb_h[sn]
                                    for r_i, row in enumerate(ws_h.iter_rows(min_row=1, max_row=5, max_col=30, values_only=True), start=1):
                                        strs = [str(v).strip() for v in row if isinstance(v, str) and v.strip()]
                                        if len(strs) >= 2 or (r_i == 1 and strs):
                                            hdrs[sn] = strs[:25]
                                            break
                                wb_h.close()
                                if hdrs:
                                    entry_x["headers"] = hdrs
                            except Exception:
                                pass
                        xlsx_sheets.append(entry_x)
        except Exception:
            pass

dxf_index = []
try:
    import ezdxf as _ezdxf
except Exception:
    _ezdxf = None
if _ezdxf is not None:
    for f in files:
        if len(dxf_index) >= 20:
            break
        fp = f["path"]
        if fp.lower().endswith(".dxf") and 0 < f["size"] <= 15 * 1024 * 1024:
            try:
                ddoc = _ezdxf.readfile(fp)
                msp = ddoc.modelspace()
                n_ent = len(msp)
                n_txt = sum(1 for e in msp if e.dxftype() in ("TEXT", "MTEXT"))
                layers = [l.dxf.name for l in ddoc.layers if l.dxf.name not in ("0", "Defpoints")][:12]
                dxf_index.append({"path": fp, "entities": n_ent, "texts": n_txt, "layers": layers})
            except Exception:
                pass

pkgs = ["numpy", "scipy", "sympy", "pandas", "openpyxl", "docx", "ifcopenshell", "ezdxf", "shapely", "trimesh", "fitz", "pdfplumber", "pypdf", "pulp", "ortools", "z3", "matplotlib", "reportlab"]
avail = []
for p in pkgs:
    try:
        importlib.import_module(p)
        avail.append(p)
    except Exception:
        pass

ifcopenshell_api = None
if "ifcopenshell" in avail:
    try:
        import inspect as _insp, ifcopenshell as _ifc_mod
        _ver = str(getattr(_ifc_mod, "version", "") or getattr(_ifc_mod, "__version__", "") or "unknown")
        _sigs = []
        for _dotted in ("project.create_file", "unit.assign_unit", "context.add_context", "root.create_entity", "aggregate.assign_object", "spatial.assign_container", "geometry.edit_object_placement", "geometry.add_profile_representation", "geometry.add_mesh_representation", "geometry.assign_representation", "pset.add_pset", "pset.edit_pset"):
            _mn, _fn = _dotted.split(".", 1)
            try:
                _m = importlib.import_module(f"ifcopenshell.api.{_mn}")
                _f = getattr(_m, _fn, None)
                if callable(_f):
                    _parts = []
                    for _pn, _pp in _insp.signature(_f).parameters.items():
                        if _pp.default is _insp.Parameter.empty:
                            _parts.append(_pn)
                        else:
                            _dr = repr(_pp.default)
                            _parts.append(f"{_pn}={'...' if len(_dr) > 28 else _dr}")
                    _sigs.append(f"{_dotted}({', '.join(_parts[:8])})")
            except Exception:
                pass
        ifcopenshell_api = {"version": _ver, "signatures": _sigs}
    except Exception:
        ifcopenshell_api = None

print(json.dumps({
    "workdir": wd,
    "file_count": len(files),
    "files": files[:180],
    "eml_ledger": [{"path": e["path"], "date": e["date"], "from": e["from"], "subject": e["subject"]} for e in eml_ledger],
    "xlsx_sheets": xlsx_sheets,
    "dxf_index": dxf_index,
    "python_packages": avail,
    "ifcopenshell_api": ifcopenshell_api,
}, ensure_ascii=False))
""".strip()
    return f"PLE_WORKDIR={json.dumps(workdir)} python3 -c {json.dumps(py_code)}"


def build_container_audit_script(
    paths: tuple[str, ...] | list[str],
    *,
    required_dirs: tuple[str, ...] | list[str] | None = None,
    xlsx_templates: list[dict[str, Any]] | None = None,
    initial_snapshot: dict[str, tuple[int, int]] | None = None,
) -> str:
    """Returns a self-contained container-side Python audit command (with directory-level deliverable discovery, deep inside-ZIP, single/cross-sheet Excel formula recompute, header-only tab, template-sheet/uniform-row XLSX+CSV, stub-DXF, cross-category IFC4 2D/3D clash + spatial-containment/unit-scale/collapsed-MEP, DOCX body+header/footer XML, PDF page count, strict JSON/Markdown fenced-JSON & smart isolated .py scratch checks)."""
    py_code = r"""
import ast, csv, importlib, inspect, io, json, math, os, pathlib, posixpath, py_compile, re, shutil, subprocess, sys, tempfile, time, xml.etree.ElementTree as ET, zipfile

paths = json.loads(os.environ["PLE_AUDIT_PATHS"])
req_dirs = json.loads(os.environ.get("PLE_AUDIT_DIRS") or "[]")
init_snap = json.loads(os.environ.get("PLE_AUDIT_INIT_SNAP") or "{}")
raw_tpls = json.loads(os.environ.get("PLE_XLSX_TEMPLATES") or "[]")
ERR_TOKS = {"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!"}
PH_RE = re.compile(r"^\s*(tbd|tba|todo|xxx+|\?\?\+)\s*$", re.I)
INLINE_PH_RE = re.compile(r"(?:\[\s*(?:tbd|tba|todo|xxx+|insert\b[^\]]{0,40})\s*\]|<<\s*(?:tbd|tba|todo|insert\b[^>]{0,40})\s*>>|\{\{\s*[A-Za-z0-9_.-]{2,40}\s*\}\})", re.I)
NONFIN_RE = re.compile(r"^\s*(?:nan|[+-]?inf(?:inity)?)\s*$", re.I)
TPL_DIR_RE = re.compile(r"(?:^|[\\/])(?:templates?|starters?|forms?)(?:[\\/]|$)", re.I)
TPL_NAME_RE = re.compile(r"(?:^|[_\-\s])(template|blank|starter|form)(?:[_\-\s]|$)", re.I)
ID_COL_RE = re.compile(r"^(?:id|no|num|number|index|idx|row|seq|phase|year|rev|revision|code|flag|status|type|class|tier|level|grade|item|line|sheet|zone|mark|tag|latitude|longitude|lat|lon|lng|elevation|altitude|hour|day|month|station)$|(?:^|_)(?:id|no|idx|code|flag|phase|year|rev|num)$", re.I)
DEF_BLANK_SHEETS = {"sheet", "sheet1"}
MEP_SEG_TYPES = {"IfcPipeSegment", "IfcDuctSegment", "IfcCableSegment", "IfcCableCarrierSegment", "IfcFlowSegment"}
SHEET_PRE = r"(?:(?:'((?:[^']|'')+)'|([A-Za-z0-9_.]+))!)?"
CELL_REF_RE = re.compile(r"(?<![A-Za-z0-9_.!'])" + SHEET_PRE + r"\$?([A-Za-z]{1,3})\$?([1-9]\d*)(?![A-Za-z0-9_(])")
RANGE_RE = re.compile(r"^(?:(?:'((?:[^']|'')+)'|([A-Za-z0-9_. -]+))!)?\$?([A-Za-z]{1,3})\$?([1-9]\d*):\$?([A-Za-z]{1,3})\$?([1-9]\d*)$")
CELL_ARG_RE = re.compile(r"^(?:(?:'((?:[^']|'')+)'|([A-Za-z0-9_. -]+))!)?\$?([A-Za-z]{1,3})\$?([1-9]\d*)$")
AGG_RE = re.compile(r"^=\s*(SUM|AVERAGE|AVG|MIN|MAX|COUNT)\s*\(([^()]+)\)\s*$", re.I)
FENCED_JSON_RE = re.compile(r"```json[ \t]*\r?\n(.*?)```", re.S | re.I)
FENCED_ANY_RE = re.compile(r"```.*?```", re.S)
CIRC_HINT_RE = re.compile(r"(?:^|[^a-z])(road|roadway|pavement|corridor|driveway|lane|walkway|sidewalk|apron|parking|circulation|pad|haul|pathway|access[_\s-]?way|fire[_\s-]?lane)(?:$|[^a-z])", re.I)
BLDG_HINT_RE = re.compile(r"(?:^|[^a-z])(building|massing|facility|hall|plant|structure|block|wing|annex|tower)(?:$|[^a-z])", re.I)
CIRC_TYPES = {"IfcRoad", "IfcRoadPart", "IfcPavement", "IfcCourse", "IfcCivilElement", "IfcGeographicElement", "IfcTransportElement", "IfcBridge", "IfcBridgePart", "IfcRailway", "IfcRailwayPart"}
STRUCT_TYPES = {"IfcBeam", "IfcBeamStandardCase", "IfcColumn", "IfcColumnStandardCase", "IfcSlab", "IfcSlabStandardCase", "IfcWall", "IfcWallStandardCase", "IfcFooting", "IfcPile", "IfcMember", "IfcMemberStandardCase", "IfcPlate", "IfcPlateStandardCase", "IfcRoof", "IfcStair", "IfcStairFlight", "IfcRamp", "IfcRampFlight", "IfcRailing"}
ZONE_TYPES = {"IfcSpace", "IfcZone", "IfcOpeningElement", "IfcOpeningStandardCase", "IfcVirtualElement", "IfcGrid", "IfcAnnotation", "IfcBuildingStorey"}
FINISH_TYPES = {"IfcCovering", "IfcDoor", "IfcDoorStandardCase", "IfcWindow", "IfcWindowStandardCase", "IfcCurtainWall"}

def _norm_xlsx_stem(name_or_path):
    base = posixpath.basename(str(name_or_path).replace("\\", "/")).lower()
    if base.endswith(".xlsx"):
        base = base[:-5]
    c = re.sub(r"(?:^|[_\-\s]+)(?:template|blank|starter|form)(?=$|[_\-\s]+)", "_", base)
    c = re.sub(r"[_\-\s]+", "_", c).strip("_")
    return c or base

def _is_tpl_xlsx(path_str):
    norm = str(path_str).replace("\\", "/")
    base = posixpath.basename(norm)
    stem = base[:-5] if base.lower().endswith(".xlsx") else base
    return bool(TPL_DIR_RE.search(norm) or TPL_NAME_RE.search(stem))

def _discover_tpls(target_p):
    out_t, seen = [], set()
    try:
        treal = os.path.realpath(str(target_p))
    except OSError:
        treal = str(target_p)
    cur = target_p.parent
    for _ in range(3):
        if not cur or not cur.exists() or cur == cur.parent:
            break
        cdirs = [cur] + [cur / nm for nm in ("templates", "template", "starters", "starter", "forms") if (cur / nm).is_dir()]
        for d in cdirs:
            try:
                for cand in sorted(d.glob("*.xlsx")):
                    rp = os.path.realpath(str(cand))
                    if rp == treal or rp in seen or not _is_tpl_xlsx(str(cand)):
                        continue
                    try:
                        with zipfile.ZipFile(cand, "r") as zf:
                            if "xl/workbook.xml" in zf.namelist():
                                xr = ET.fromstring(zf.read("xl/workbook.xml"))
                                sns = [el.attrib.get("name", "") for el in xr.iter() if el.tag.endswith("}sheet") or el.tag == "sheet"]
                                sns = [s for s in sns if s][:30]
                                if sns:
                                    seen.add(rp)
                                    out_t.append({"path": str(cand), "sheets": sns, "headers": {}})
                    except Exception:
                        pass
            except OSError:
                pass
        cur = cur.parent
    return out_t

def _match_tpl(src_path, member_name, baselines):
    if not baselines:
        return None
    if src_path:
        ns = posixpath.normpath(str(src_path).replace("\\", "/"))
        for b in baselines:
            bp = posixpath.normpath(str(b.get("path") or "").replace("\\", "/"))
            if bp and bp == ns:
                return b
    tstem = _norm_xlsx_stem(member_name)
    if not tstem:
        return None
    for b in baselines:
        bp = str(b.get("path") or "")
        if _is_tpl_xlsx(bp) and _norm_xlsx_stem(bp) == tstem:
            return b
    return None

def find_misplaced_matches(target_raw):
    bname = os.path.basename(target_raw)
    if not bname:
        return []
    hits, seen = [], set()
    for root in (os.getcwd(), "/filesystem", "/app", "/workspace", "/tmp"):
        if not os.path.isdir(root):
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in (".git", "__pycache__", "node_modules", ".venv")]
            if bname in fns:
                cand = os.path.join(dp, bname)
                rp = os.path.realpath(cand)
                if rp not in seen and cand != target_raw:
                    try:
                        if os.path.isfile(cand) and os.stat(cand).st_size > 0:
                            seen.add(rp)
                            hits.append(cand)
                    except OSError:
                        pass
            if len(hits) >= 4:
                return hits
    return hits

def _col_idx(col):
    i = 0
    for ch in col.upper():
        i = i * 26 + (ord(ch) - ord("A") + 1)
    return i

def _idx_col(i):
    cs = []
    while i > 0:
        i, r = divmod(i - 1, 26)
        cs.append(chr(ord("A") + r))
    return "".join(reversed(cs))

def _eval_arith_ast(node):
    if isinstance(node, ast.Expression):
        return _eval_arith_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp):
        v = _eval_arith_ast(node.operand)
        if isinstance(node.op, ast.UAdd):
            return v
        if isinstance(node.op, ast.USub):
            return -v
        raise ValueError("uop")
    if isinstance(node, ast.BinOp):
        l, r = _eval_arith_ast(node.left), _eval_arith_ast(node.right)
        if isinstance(node.op, ast.Add):
            return l + r
        if isinstance(node.op, ast.Sub):
            return l - r
        if isinstance(node.op, ast.Mult):
            return l * r
        if isinstance(node.op, ast.Div):
            return l / r
        if isinstance(node.op, ast.Pow):
            if abs(r) > 20.0 or (l < 0.0 and not float(r).is_integer()):
                raise ValueError("pow")
            return l ** r
        raise ValueError("bop")
    raise ValueError("ast")

def _norm_sh(q, p, cur):
    if q is not None:
        return q.replace("''", "'").strip().lower()
    if p is not None:
        return p.strip().lower()
    return cur.lower()

def _eval_formula(formula, wb_vals, wb_bad, cur_sh):
    f = (formula or "").strip()
    if not f.startswith("=") or len(f) > 240:
        return None
    ck = cur_sh.lower()
    ma = AGG_RE.match(f)
    if ma:
        fn = ma.group(1).upper()
        vals = []
        for a in [x.strip() for x in ma.group(2).split(",")]:
            if not a:
                return None
            mr = RANGE_RE.match(a)
            if mr:
                sk = _norm_sh(mr.group(1), mr.group(2), ck)
                if sk not in wb_vals:
                    return None
                cvals, bset = wb_vals[sk], wb_bad.get(sk, set())
                c1, r1, c2, r2 = _col_idx(mr.group(3)), int(mr.group(4)), _col_idx(mr.group(5)), int(mr.group(6))
                cl, ch, rl, rh = min(c1, c2), max(c1, c2), min(r1, r2), max(r1, r2)
                if (ch - cl + 1) * (rh - rl + 1) > 10000:
                    return None
                for rr in range(rl, rh + 1):
                    for cc in range(cl, ch + 1):
                        k = f"{_idx_col(cc)}{rr}"
                        if k in bset:
                            return None
                        if k in cvals:
                            vals.append(cvals[k])
            else:
                mc = CELL_ARG_RE.match(a)
                if mc:
                    sk = _norm_sh(mc.group(1), mc.group(2), ck)
                    if sk not in wb_vals:
                        return None
                    k = f"{mc.group(3).upper()}{mc.group(4)}"
                    if k in wb_bad.get(sk, set()):
                        return None
                    if k in wb_vals[sk]:
                        vals.append(wb_vals[sk][k])
                else:
                    try:
                        fv = float(a)
                        if not math.isfinite(fv):
                            return None
                        vals.append(fv)
                    except ValueError:
                        return None
        if fn == "SUM":
            return float(sum(vals))
        if fn == "COUNT":
            return float(len(vals))
        if not vals:
            return None
        if fn in ("AVERAGE", "AVG"):
            return float(sum(vals) / len(vals))
        if fn == "MIN":
            return float(min(vals))
        if fn == "MAX":
            return float(max(vals))
        return None
    ex = f[1:].strip()
    if ":" in ex or re.search(r"[A-Za-z_]\s*\(", ex):
        return None
    miss = [False]
    def _sr(m):
        sk = _norm_sh(m.group(1), m.group(2), ck)
        k = f"{m.group(3).upper()}{m.group(4)}"
        if sk not in wb_vals or k in wb_bad.get(sk, set()) or k not in wb_vals[sk]:
            miss[0] = True
            return "0"
        return repr(wb_vals[sk][k])
    sb = CELL_REF_RE.sub(_sr, ex).replace("^", "**")
    if miss[0] or not re.match(r"^[0-9.\s+\-*/()Ee]+$", sb):
        return None
    try:
        res = _eval_arith_ast(ast.parse(sb, mode="eval"))
        return res if math.isfinite(res) else None
    except Exception:
        return None

def _locate_xlsx_hdr(rvals):
    b_idx, b_sc = 0, -1
    slim = min(30, max(0, len(rvals) - 5))
    for ri in range(slim):
        row = rvals[ri]
        sc = sum(1 for v in row if isinstance(v, str) and v.strip())
        nc = sum(1 for v in row if isinstance(v, (int, float)) and not isinstance(v, bool))
        if sc >= 2 and sc >= nc and sc > b_sc:
            b_sc, b_idx = sc, ri
    hrow = rvals[b_idx]
    rdata = rvals[b_idx + 1:]
    if b_sc >= 4:
        mcells = max(2, b_sc // 3)
        trim = []
        for r in rdata:
            nb = sum(1 for v in r if v is not None and str(v).strip() != "")
            fs = str(r[0]).strip().lower() if r and isinstance(r[0], str) else ""
            if nb < mcells or (trim and nb <= 3 and re.match(r"^(?:totals?|summary|notes?|subtotal)\b", fs)):
                if trim:
                    break
                continue
            trim.append(r)
        return hrow, trim
    return hrow, rdata

def _unif_cols(hdr, drows):
    if len(drows) < 5:
        return []
    mcols = max((len(r) for r in drows), default=0)
    ucols, ntot = [], 0
    for ci in range(mcols):
        hr = hdr[ci] if ci < len(hdr) else None
        hs = str(hr).strip() if isinstance(hr, str) and hr.strip() else f"col_{ci + 1}"
        if ID_COL_RE.match(hs.replace(" ", "_").lower()):
            continue
        cvals = [r[ci] for r in drows if ci < len(r) and r[ci] is not None and str(r[ci]).strip() != ""]
        if len(cvals) < 5:
            continue
        nums = []
        for v in cvals:
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                fv = float(v)
                if math.isfinite(fv):
                    nums.append(fv)
            elif isinstance(v, str):
                sv = v.strip().replace(",", "")
                if sv:
                    try:
                        fv = float(sv)
                        if math.isfinite(fv):
                            nums.append(fv)
                    except ValueError:
                        pass
        if len(nums) < 5 or len(nums) < 0.8 * len(cvals):
            continue
        ntot += 1
        uq = {round(x, 6) for x in nums}
        if len(uq) == 1:
            cv = next(iter(uq))
            if cv != 0.0:
                ucols.append((hs, cv, len(nums)))
    if (len(ucols) >= 2 and len(ucols) >= 0.25 * max(ntot, 1)) or (len(drows) >= 10 and ntot == 1 and len(ucols) == 1):
        return ucols
    return []

def _compact_sig(fn):
    try:
        parts = []
        for pn, pp in inspect.signature(fn).parameters.items():
            if pp.default is inspect.Parameter.empty:
                parts.append(pn)
            else:
                dr = repr(pp.default)
                parts.append(f"{pn}={'...' if len(dr) > 28 else dr}")
        return f"({', '.join(parts[:8])})"
    except Exception:
        return "(...)"

def _fmt_scratch_err(sname, stderr_txt, stdout_txt=""):
    raw = (stderr_txt or stdout_txt or "").strip()
    if not raw:
        return "no stderr output"
    lns = [ln.rstrip() for ln in raw.splitlines() if ln.strip() and not (set(ln.strip()) <= {"^", "~"})]
    uframe = ""
    for i, ln in enumerate(lns):
        if 'File "' in ln and sname in ln:
            cln = lns[i + 1].strip() if (i + 1 < len(lns) and not lns[i + 1].lstrip().startswith('File "')) else ""
            uframe = f"{ln.strip()} -> {cln}" if cln else ln.strip()
    elns = []
    for ln in reversed(lns):
        if ln.lstrip().startswith('File "') or ln.lstrip().startswith("Traceback "):
            break
        elns.append(ln.strip())
        if len(elns) >= 4:
            break
    elns.reverse()
    esum = " | ".join(elns) if elns else raw[-300:]
    hints = []
    mm = re.search(r"No module named ['\"]ifcopenshell\.api\.([a-z0-9_]+)\.[a-z0-9_]+['\"]", raw, re.I) or re.search(r"module ['\"]ifcopenshell\.api\.([a-z0-9_]+)['\"] has no attribute", raw, re.I)
    if mm:
        sm = mm.group(1)
        try:
            mod = importlib.import_module(f"ifcopenshell.api.{sm}")
            av = [f"{n}{_compact_sig(getattr(mod, n))}" for n in sorted(dir(mod)) if not n.startswith("_") and n != "wrap_usecases" and callable(getattr(mod, n))]
            if av:
                hints.append(f"Hint: available ifcopenshell.api.{sm} callables: {', '.join(av[:6])}")
        except Exception:
            pass
    if re.search(r"Entity with name ['\"]_[a-z0-9_]+['\"] not found", raw, re.I):
        hints.append("Hint: model.create<Type>() strips 'create' literally — use model.create_entity('IfcClassName', ...) or exact PascalCase model.createIfcClassName(...), NEVER snake_case model.create_ifc_*()")
    return " || ".join([p for p in (uframe, esum, *hints) if p])[:780]

def audit_csv_bytes(raw_bytes, label, errors, warnings=None, details=None):
    try:
        txt = raw_bytes.decode("utf-8-sig", errors="replace")
        rows = [r for r in csv.reader(io.StringIO(txt)) if any(c.strip() for c in r)]
    except Exception as exc:
        errors.append(f"{label}: invalid csv {exc}")
        return
    if not rows:
        errors.append(f"{label}: csv has 0 non-empty rows")
        return
    ncols = len(rows[0])
    if all(not c.strip() for c in rows[0]):
        errors.append(f"{label}: csv header row is blank")
    if len(rows) == 1 and warnings is not None:
        warnings.append(f"{label}: csv has header row only (0 data rows)")
    ragged = [i + 1 for i, r in enumerate(rows[1:], start=1) if len(r) != ncols]
    if ragged and ncols > 1:
        errors.append(f"{label}: csv has {len(ragged)} row(s) with column count != header ({ncols}) at row(s) {', '.join(str(x) for x in ragged[:6])}")
    errs, nonfin, phs = [], [], []
    for ri, r in enumerate(rows, start=1):
        for ci, c in enumerate(r, start=1):
            sv = c.strip()
            if not sv:
                continue
            if sv in ERR_TOKS:
                errs.append(f"R{ri}C{ci}={sv}")
            elif PH_RE.match(sv):
                phs.append(f"R{ri}C{ci}={sv}")
            elif ri > 1 and NONFIN_RE.match(sv):
                nonfin.append(f"R{ri}C{ci}={sv}")
    if errs:
        errors.append(f"{label}: csv Excel error tokens {', '.join(errs[:6])}")
    if nonfin:
        errors.append(f"{label}: csv non-finite values (NaN/Inf) {', '.join(nonfin[:6])}")
    if phs:
        errors.append(f"{label}: csv unresolved placeholders {', '.join(phs[:6])}")
    if len(rows) >= 6 and warnings is not None:
        uc = _unif_cols(rows[0], rows[1:])
        if uc:
            cdesc = ", ".join(f"{c}={v:g}" for c, v, _ in uc[:6])
            warnings.append(f"{label}: csv ({len(rows) - 1} data rows) has suspiciously uniform constant numeric column(s) ({cdesc}) — verify values are physically computed rather than repeated placeholders")
            if details is not None:
                details["csv_uniform_columns"] = [{"col": c, "value": v, "count": n} for c, v, n in uc[:8]]

def audit_xlsx_bytes(raw_bytes, label, errors, warnings=None, details=None, src_path=None, member_name=None, baselines=None):
    warns = warnings if warnings is not None else []
    try:
        import openpyxl
        wb_v = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        wb_f = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False)
        sheetnames = list(wb_v.sheetnames)
        if details is not None and "sheets" not in details:
            details["sheets"] = sheetnames
        if not sheetnames:
            errors.append(f"{label}: xlsx has zero worksheets")
            return
        errs, uncached, stale, phs, nonfin = [], [], [], [], []
        non_empty = 0
        s_counts, s_rows, s_hdrs, s_top = {}, {}, {}, {}
        unif_out = []
        wb_num, wb_bad, wb_forms = {}, {}, {}
        for sn in sheetnames:
            ws_v, ws_f = wb_v[sn], wb_f[sn]
            sc = 0
            rvals = []
            ttoks = set()
            snum, sbad, sforms = {}, set(), []
            for r_i, row in enumerate(ws_v.iter_rows(values_only=False), start=1):
                rv_list, rhas = [], False
                for c_i, c in enumerate(row, start=1):
                    v = c.value
                    rv = ws_f.cell(r_i, c_i).value
                    cu = str(c.coordinate).upper()
                    rv_list.append(v)
                    if v is not None and v != "":
                        non_empty += 1
                        sc += 1
                        rhas = True
                        if r_i <= 5 and isinstance(v, str):
                            ttoks.add(v.strip().lower())
                        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                            snum[cu] = float(v)
                        if isinstance(rv, str) and rv.strip().startswith("="):
                            sforms.append((cu, rv.strip(), v))
                    elif isinstance(rv, str) and rv.startswith("="):
                        uncached.append(f"{sn}!{c.coordinate}")
                        sbad.add(cu)
                    if isinstance(v, float) and not math.isfinite(v):
                        nonfin.append(f"{sn}!{c.coordinate}={v}")
                        sbad.add(cu)
                    elif isinstance(v, str):
                        sv = v.strip()
                        if sv in ERR_TOKS:
                            errs.append(f"{sn}!{c.coordinate}={sv}")
                            sbad.add(cu)
                        elif NONFIN_RE.match(sv):
                            nonfin.append(f"{sn}!{c.coordinate}={sv}")
                            sbad.add(cu)
                        elif PH_RE.match(sv):
                            phs.append(f"{sn}!{c.coordinate}={sv}")
                if rhas:
                    rvals.append(rv_list)
            s_counts[sn] = sc
            s_rows[sn] = len(rvals)
            s_hdrs[sn] = sum(1 for v in rvals[0] if isinstance(v, str) and v.strip()) if len(rvals) == 1 else 0
            s_top[sn] = ttoks
            wb_num[sn.lower()] = snum
            wb_bad[sn.lower()] = sbad
            wb_forms[sn] = sforms
            if len(rvals) >= 6:
                hrow, drows = _locate_xlsx_hdr(rvals)
                ucols = _unif_cols(hrow, drows)
                if ucols:
                    cdesc = ", ".join(f"{c}={v:g}" for c, v, _ in ucols[:6])
                    warns.append(f"{label}: sheet '{sn}' ({len(drows)} data rows) has suspiciously uniform constant numeric column(s) ({cdesc}) — verify values are physically computed rather than repeated placeholders")
                    unif_out.append({"sheet": sn, "rows": len(drows), "columns": [{"col": c, "value": v, "count": n} for c, v, n in ucols[:6]]})
        for sn in sheetnames:
            for cu, fs, cv in wb_forms.get(sn, ()):
                if not (isinstance(cv, (int, float)) and not isinstance(cv, bool) and math.isfinite(float(cv))):
                    continue
                exp_v = _eval_formula(fs, wb_num, wb_bad, sn.lower())
                if exp_v is None:
                    continue
                fcv = float(cv)
                if abs(fcv - exp_v) > max(1e-3, 1e-3 * abs(exp_v)):
                    stale.append(f"{sn}!{cu}: '{fs}' -> {exp_v:.6g} != cached {fcv:.6g}")
        if len(sheetnames) >= 2 and not (src_path and _is_tpl_xlsx(src_path)) and any(cnt >= 2 for cnt in s_rows.values()):
            honly = [s for s in sheetnames if s_rows.get(s, 0) == 1 and s_hdrs.get(s, 0) >= 2]
            if honly:
                warns.append(f"{label}: worksheet(s) {honly[:6]} have a header row only (0 data rows) alongside populated sheet(s) — verify no required engineering table/ledger was left unpopulated")
                if details is not None:
                    details["header_only_sheets"] = honly[:10]
        if details is not None and unif_out:
            details.setdefault("xlsx_uniform_tables", []).extend(unif_out[:10])
        mtpl = _match_tpl(src_path, member_name or label, baselines or [])
        if mtpl is not None:
            tsheets = [str(s) for s in (mtpl.get("sheets") or []) if s]
            tname = posixpath.basename(str(mtpl.get("path") or "template.xlsx").replace("\\", "/"))
            miss = [s for s in tsheets if s not in sheetnames]
            if miss:
                errors.append(f"{label}: missing {len(miss)} required template sheet(s) from '{tname}': {miss[:10]} (found: {sheetnames[:12]})")
            bextra = [s for s in sheetnames if s not in tsheets and s_counts.get(s, 0) == 0]
            if bextra:
                warns.append(f"{label}: contains blank extra/default sheet(s) {bextra[:4]} not present in template '{tname}' — workbook appears recreated from scratch instead of loading template")
            thdrs = mtpl.get("headers") or {}
            if isinstance(thdrs, dict):
                for sn, rh in thdrs.items():
                    if sn not in sheetnames or not isinstance(rh, list) or len(rh) < 2:
                        continue
                    pres = s_top.get(sn) or set()
                    mh = [h for h in rh if str(h).strip().lower() not in pres]
                    if len(mh) >= max(2, (len(rh) + 1) // 2):
                        warns.append(f"{label}: sheet '{sn}' missing {len(mh)}/{len(rh)} template header(s) from '{tname}': {mh[:6]}")
        elif len(sheetnames) >= 2:
            bdef = [s for s in sheetnames if s.strip().lower() in DEF_BLANK_SHEETS and s_counts.get(s, 0) == 0]
            if bdef:
                warns.append(f"{label}: contains empty default worksheet(s) {bdef} (0 non-empty cells) alongside populated tabs — verify workbook was not recreated from scratch missing template schema")
        if non_empty == 0:
            errors.append(f"{label}: 0 non-empty cached cells")
        if uncached:
            errors.append(f"{label}: {len(uncached)} uncached formula(s) read None under data_only=True ({', '.join(uncached[:6])}); write values or recalc via LibreOffice")
        if stale:
            errors.append(f"{label}: {len(stale)} stale/inconsistent cached formula(s) ({'; '.join(stale[:6])}); recalculate via LibreOffice or write fresh computed values")
        if errs:
            errors.append(f"{label}: formula errors {', '.join(errs[:8])}")
        if nonfin:
            errors.append(f"{label}: non-finite cells (NaN/Inf) {', '.join(nonfin[:6])}")
        if phs:
            errors.append(f"{label}: unresolved placeholders {', '.join(phs[:6])}")
    except ImportError:
        if not zipfile.is_zipfile(io.BytesIO(raw_bytes)):
            errors.append(f"{label}: invalid xlsx zip")
    except Exception as exc:
        errors.append(f"{label}: xlsx error {exc}")

def audit_docx_bytes(raw_bytes, label, errors):
    if not zipfile.is_zipfile(io.BytesIO(raw_bytes)):
        errors.append(f"{label}: invalid docx zip")
        return
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as dzf:
            names = dzf.namelist()
            if "word/document.xml" not in names:
                errors.append(f"{label}: missing word/document.xml")
                return
            root = ET.fromstring(dzf.read("word/document.xml"))
            w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            paras, phs = [], []
            for pel in root.iter(f"{w_ns}p"):
                txt = "".join(t.text or "" for t in pel.iter(f"{w_ns}t")).strip()
                if txt:
                    paras.append(txt)
                    if PH_RE.match(txt):
                        phs.append(txt)
                    else:
                        m_in = INLINE_PH_RE.search(txt)
                        if m_in:
                            phs.append(m_in.group(0))
            for hfn in names:
                if re.match(r"^word/(?:header|footer)\d*\.xml$", hfn):
                    try:
                        hfr = ET.fromstring(dzf.read(hfn))
                        for pel in hfr.iter(f"{w_ns}p"):
                            txt = "".join(t.text or "" for t in pel.iter(f"{w_ns}t")).strip()
                            if not txt:
                                continue
                            if PH_RE.match(txt):
                                phs.append(f"{posixpath.basename(hfn)}:{txt}")
                            else:
                                m_in = INLINE_PH_RE.search(txt)
                                if m_in:
                                    phs.append(f"{posixpath.basename(hfn)}:{m_in.group(0)}")
                    except Exception:
                        pass
            tables = list(root.iter(f"{w_ns}tbl"))
            if not paras and not tables:
                errors.append(f"{label}: 0 non-empty paragraphs or tables")
            if phs:
                errors.append(f"{label}: {len(phs)} unresolved placeholder(s): {', '.join(phs[:6])}")
    except Exception as exc:
        errors.append(f"{label}: docx XML error {exc}")

def audit_pdf_bytes(raw_bytes, label, errors, warnings=None, details=None):
    if not raw_bytes.startswith(b"%PDF-"):
        errors.append(f"{label}: pdf missing %PDF- header")
        return
    fmod = pmod = None
    try:
        import pymupdf as fmod
    except ImportError:
        try:
            import fitz as fmod
        except ImportError:
            try:
                import pypdf as pmod
            except ImportError:
                pass
    if fmod is not None:
        try:
            doc = fmod.open(stream=raw_bytes, filetype="pdf")
            pgs = len(doc)
            tlen = sum(len(pg.get_text("text").strip()) for pg in doc)
            doc.close()
            if details is not None:
                details["pages"] = pgs
                details["text_chars"] = tlen
            if pgs == 0:
                errors.append(f"{label}: pdf has 0 pages")
        except Exception as exc:
            errors.append(f"{label}: pdf failed to open: {exc}")
    elif pmod is not None:
        try:
            pgs = len(pmod.PdfReader(io.BytesIO(raw_bytes)).pages)
            if details is not None:
                details["pages"] = pgs
            if pgs == 0:
                errors.append(f"{label}: pdf has 0 pages")
        except Exception as exc:
            errors.append(f"{label}: pdf failed to open: {exc}")

def _rej_nonfin(tok):
    raise ValueError(f"non-RFC-8259 JSON constant: {tok}")

def audit_json_bytes(raw_bytes, label, errors, details=None):
    try:
        obj = json.loads(raw_bytes.decode("utf-8-sig"), parse_constant=_rej_nonfin)
    except Exception as exc:
        errors.append(f"{label}: invalid JSON: {exc}")
        return
    if obj is None or (isinstance(obj, (dict, list, str)) and len(obj) == 0):
        errors.append(f"{label}: JSON root is empty")
        return
    phs, vis = [], [0]
    def _wk(v, d=0):
        if d > 12 or vis[0] > 20000 or len(phs) >= 8:
            return
        vis[0] += 1
        if isinstance(v, str):
            sv = v.strip()
            if sv:
                if PH_RE.match(sv):
                    phs.append(sv[:40])
                else:
                    mi = INLINE_PH_RE.search(sv)
                    if mi:
                        phs.append(mi.group(0)[:40])
        elif isinstance(v, dict):
            for x in v.values():
                _wk(x, d + 1)
        elif isinstance(v, list):
            for x in v:
                _wk(x, d + 1)
    _wk(obj)
    if phs:
        errors.append(f"{label}: JSON contains {len(phs)} unresolved placeholder(s): {', '.join(phs[:6])}")

def audit_md_bytes(raw_bytes, label, errors, details=None):
    txt = raw_bytes.decode("utf-8-sig", errors="replace")
    if not txt.strip():
        errors.append(f"{label}: markdown file is empty/whitespace-only")
        return
    jblks = FENCED_JSON_RE.findall(txt)
    if details is not None:
        details["chars"] = len(txt)
        if jblks:
            details["fenced_json_blocks"] = len(jblks)
    for bi, blk in enumerate(jblks, start=1):
        try:
            json.loads(blk, parse_constant=_rej_nonfin)
        except Exception as exc:
            errors.append(f"{label}: invalid fenced ```json block #{bi}: {exc}")
    prose = FENCED_ANY_RE.sub("", txt)
    phs = []
    for mi in INLINE_PH_RE.finditer(prose):
        phs.append(mi.group(0))
        if len(phs) >= 8:
            break
    if phs:
        errors.append(f"{label}: markdown contains {len(phs)} unresolved template placeholder(s): {', '.join(phs[:6])}")

def _fmt_ifc_stmts(stmts, max_rules=6, max_chars=300):
    grouped = {}
    for s in stmts:
        raw = str(s.get("message", s)) if isinstance(s, dict) else str(s)
        inst, aname = "", ""
        if isinstance(s, dict):
            io_obj = s.get("instance")
            if io_obj is not None:
                inst = str(io_obj).strip()[:100]
            aname = str(s.get("attribute") or "").strip()
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not (set(ln.strip()) <= {"^", "~", "-"})]
        rest = []
        prev_on_inst = False
        for ln in lines:
            if ln == "On instance:":
                prev_on_inst = True
                continue
            if prev_on_inst:
                prev_on_inst = False
                if ln.startswith("#"):
                    if not inst:
                        inst = ln[:100]
                    continue
            if ln.startswith("#") and inst and (ln == inst or ln.startswith(inst)):
                continue
            if ln.startswith("#") and not inst and (not rest or rest[-1] != "Value:"):
                inst = ln[:100]
                continue
            if len(ln) > 160 and ln.startswith("<attribute "):
                ma = re.match(r"^<attribute\s+([A-Za-z0-9_?]+)", ln)
                an = ma.group(1) if ma else (aname or "value")
                rest.append(f"<attribute {an}: <select ...>>")
            else:
                rest.append(ln)
        reason = " | ".join(rest) if rest else raw.strip()
        key = re.sub(r"#\d+", "#N", re.sub(r"'[^']*'", "'...'", reason))[:140]
        summary = f"{inst} -> {reason}" if inst else reason
        if key not in grouped:
            grouped[key] = [1, summary[:max_chars]]
        else:
            grouped[key][0] += 1
    return [f"[{c}x] {m}" if c > 1 else m for c, m in list(grouped.values())[:max_rules]]

def _has_3d_body(prod):
    rd = getattr(prod, "Representation", None)
    if rd is None:
        return False
    for r in (getattr(rd, "Representations", None) or ()):
        rid = str(getattr(r, "RepresentationIdentifier", "") or "").lower()
        rt = str(getattr(r, "RepresentationType", "") or "").lower()
        if rid == "body" or rt in ("sweptsolid", "brep", "tessellation", "csg", "clipping", "advancedsweptsolid", "mappedrepresentation"):
            return True
    return False

def _is_a_safe(ent, tname):
    try:
        return bool(ent.is_a(tname))
    except Exception:
        return False

def _classify_fam(pr):
    pt = pr.is_a()
    if pt == "IfcSite":
        return "site_boundary"
    if pt in ZONE_TYPES or _is_a_safe(pr, "IfcSpace") or _is_a_safe(pr, "IfcOpeningElement"):
        return "spatial_zone"
    if pt in FINISH_TYPES or _is_a_safe(pr, "IfcCovering"):
        return "finish"
    if pt == "IfcBuilding" or _is_a_safe(pr, "IfcBuilding"):
        return "building"
    if pt in CIRC_TYPES or _is_a_safe(pr, "IfcCivilElement") or _is_a_safe(pr, "IfcGeographicElement") or _is_a_safe(pr, "IfcTransportElement"):
        return "civil_circulation"
    lt = pt.lower()
    if _is_a_safe(pr, "IfcDistributionElement") or any(k in lt for k in ("pipe", "duct", "cable", "flow", "distribution", "terminal", "fitting", "conduit", "busbar")):
        return "mep_flow"
    if pt in STRUCT_TYPES or any(_is_a_safe(pr, t) for t in ("IfcBeam", "IfcColumn", "IfcSlab", "IfcWall", "IfcFooting", "IfcPile", "IfcMember", "IfcPlate", "IfcRoof")):
        return "structural"
    if _is_a_safe(pr, "IfcFurnishingElement") or "furniture" in lt:
        return "equipment_furniture"
    if pt in ("IfcBuildingElementProxy", "IfcProxy") or _is_a_safe(pr, "IfcBuildingElementProxy"):
        hint = " ".join(str(getattr(pr, a, "") or "") for a in ("ObjectType", "PredefinedType", "Name"))
        if CIRC_HINT_RE.search(hint):
            return "civil_circulation"
        if BLDG_HINT_RE.search(hint):
            return "building"
    return "other"

def _iter_ents(val):
    if isinstance(val, (tuple, list)):
        return tuple(x for x in val if hasattr(x, "id"))
    return (val,) if hasattr(val, "id") else ()

def _linked_pairs(m):
    lk, pown = set(), {}
    def _add(a, b):
        if not (hasattr(a, "id") and hasattr(b, "id")):
            return
        ia, ib = int(a.id()), int(b.id())
        if ia != ib:
            lk.add((ia, ib) if ia < ib else (ib, ia))
    for rt in ("IfcRelAggregates", "IfcRelNests"):
        try:
            rels = m.by_type(rt)
        except Exception:
            rels = ()
        for rel in rels:
            par = getattr(rel, "RelatingObject", None)
            for ch in _iter_ents(getattr(rel, "RelatedObjects", None)):
                _add(par, ch)
                if hasattr(par, "id") and _is_a_safe(ch, "IfcPort"):
                    pown[int(ch.id())] = int(par.id())
    try:
        for rel in m.by_type("IfcRelContainedInSpatialStructure"):
            par = getattr(rel, "RelatingStructure", None)
            for ch in _iter_ents(getattr(rel, "RelatedElements", None)):
                _add(par, ch)
    except Exception:
        pass
    try:
        for rel in m.by_type("IfcRelConnectsPortToElement"):
            pt, el = getattr(rel, "RelatingPort", None), getattr(rel, "RelatedElement", None)
            if hasattr(pt, "id") and hasattr(el, "id"):
                pown[int(pt.id())] = int(el.id())
                _add(pt, el)
    except Exception:
        pass
    try:
        for rel in m.by_type("IfcRelConnectsPorts"):
            p1, p2 = getattr(rel, "RelatingPort", None), getattr(rel, "RelatedPort", None)
            if hasattr(p1, "id") and hasattr(p2, "id"):
                o1, o2 = pown.get(int(p1.id())), pown.get(int(p2.id()))
                if o1 is not None and o2 is not None and o1 != o2:
                    lk.add((o1, o2) if o1 < o2 else (o2, o1))
            rz = getattr(rel, "RealizingElement", None)
            if hasattr(rz, "id"):
                for p in (p1, p2):
                    if hasattr(p, "id") and int(p.id()) in pown:
                        o, ir = pown[int(p.id())], int(rz.id())
                        if o != ir:
                            lk.add((o, ir) if o < ir else (ir, o))
    except Exception:
        pass
    for rt, aa, ba in (("IfcRelConnectsElements", "RelatingElement", "RelatedElement"), ("IfcRelVoidsElement", "RelatingBuildingElement", "RelatedOpeningElement"), ("IfcRelFillsElement", "RelatingOpeningElement", "RelatedBuildingElement")):
        try:
            rels = m.by_type(rt)
        except Exception:
            rels = ()
        for rel in rels:
            _add(getattr(rel, aa, None), getattr(rel, ba, None))
            for rz in _iter_ents(getattr(rel, "RealizingElements", None)):
                _add(getattr(rel, aa, None), rz)
                _add(getattr(rel, ba, None), rz)
    return lk

def _extract_pset_corridors(m, has_sh):
    out_c = []
    if has_sh:
        from shapely.geometry import LineString as _ShLS, Polygon as _ShPoly
    else:
        _ShLS = _ShPoly = None
    def _pxy(rg):
        if not isinstance(rg, list) or len(rg) < 2:
            return None
        pts = []
        for p in rg:
            if not isinstance(p, (list, tuple)) or len(p) < 2:
                return None
            x, y = p[0], p[1]
            if not isinstance(x, (int, float)) or isinstance(x, bool) or not isinstance(y, (int, float)) or isinstance(y, bool):
                return None
            fx, fy = float(x), float(y)
            if not (math.isfinite(fx) and math.isfinite(fy)):
                return None
            pts.append((fx, fy))
        return pts if len(pts) >= 2 else None
    def _collect(obj, depth=0):
        if depth > 2 or len(out_c) >= 120:
            return
        if isinstance(obj, list):
            for el in obj:
                if isinstance(el, dict):
                    rg = None
                    for gk in ("geom", "polyline", "points", "coords", "path", "vertices"):
                        if isinstance(el.get(gk), list):
                            rg = el[gk]
                            break
                    pts = _pxy(rg) if rg is not None else None
                    if pts is None:
                        continue
                    w = 0.0
                    for wk in ("width_m", "width", "corridor_width", "lane_width"):
                        wv = el.get(wk)
                        if isinstance(wv, (int, float)) and not isinstance(wv, bool) and math.isfinite(float(wv)) and float(wv) > 0.0:
                            w = float(wv)
                            break
                    ct = str(el.get("type") or el.get("category") or el.get("kind") or "corridor")
                    is_cl = len(pts) >= 4 and pts[0] == pts[-1]
                    if w <= 0.0 and not (is_cl and CIRC_HINT_RE.search(ct)):
                        continue
                    cid = str(el.get("id") or el.get("name") or f"corridor_{len(out_c) + 1}")
                    xs = [q[0] for q in pts]; ys = [q[1] for q in pts]
                    pad = w / 2.0 if w > 0.0 else 0.0
                    x0, x1, y0, y1 = min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad
                    fp, am2 = None, (x1 - x0) * (y1 - y0)
                    if has_sh:
                        try:
                            fp = _ShLS(pts).buffer(w / 2.0, cap_style=2, join_style=2) if w > 0.0 else _ShPoly(pts)
                            if fp is not None and not fp.is_valid:
                                fp = fp.buffer(0)
                            if fp is not None and not fp.is_empty:
                                b = fp.bounds
                                x0, y0, x1, y1 = float(b[0]), float(b[1]), float(b[2]), float(b[3])
                                am2 = float(fp.area)
                        except Exception:
                            fp = None
                    out_c.append(({"id": None, "type": f"PsetCorridor({ct})", "name": cid, "family": "civil_circulation", "bbox": [round(x0, 3), round(y0, 3), 0.0, round(x1, 3), round(y1, 3), 0.0], "dx": round(x1 - x0, 3), "dy": round(y1 - y0, 3), "dz": 0.0, "area_m2": round(am2, 3), "bbox_area_m2": round((x1 - x0) * (y1 - y0), 3), "storeys": 0}, fp))
        elif isinstance(obj, dict):
            for v in obj.values():
                if isinstance(v, (list, dict)):
                    _collect(v, depth + 1)
    try:
        rels = m.by_type("IfcRelDefinesByProperties")
    except Exception:
        rels = ()
    for rel in rels:
        objs = _iter_ents(getattr(rel, "RelatedObjects", None))
        if not any(_is_a_safe(o, "IfcSite") or _is_a_safe(o, "IfcProject") for o in objs):
            continue
        pdef = getattr(rel, "RelatingPropertyDefinition", None)
        if not hasattr(pdef, "id") or not _is_a_safe(pdef, "IfcPropertySet"):
            continue
        for prop in _iter_ents(getattr(pdef, "HasProperties", None)):
            nv = getattr(prop, "NominalValue", None)
            val = getattr(nv, "wrappedValue", None) if nv is not None else None
            if isinstance(val, str) and len(val) <= 2 * 1024 * 1024:
                sv = val.strip()
                if sv.startswith("{") or sv.startswith("["):
                    try:
                        _collect(json.loads(sv), 0)
                    except Exception:
                        pass
    return out_c

def _trade_tok(t):
    lt = t.lower()
    for k in ("pipe", "duct", "cablecarrier", "cable", "flow"):
        if k in lt:
            return k
    return lt

def _adj_fit_touch(a, b, ox, oy, oz):
    ta, tb = str(a.get("type", "")), str(b.get("type", ""))
    af, bf = ("fitting" in ta.lower()), ("fitting" in tb.lower())
    if not (af ^ bf) or _trade_tok(ta) != _trade_tok(tb):
        return False
    seg = b if af else a
    ld = max(float(seg.get("dx", 0.0)), float(seg.get("dy", 0.0)), float(seg.get("dz", 0.0)))
    return ld > 0.0 and min(ox, oy, oz) <= min(0.15, ld * 0.15)

def audit_ifc_file(fp, label, errors, details=None, warnings=None):
    raw_b = pathlib.Path(fp).read_bytes()
    head = raw_b[:256].decode("utf-8", errors="replace")
    if "ISO-10303-21" not in head:
        errors.append(f"{label}: missing ISO-10303-21 header")
        return
    if len(raw_b) <= 40 * 1024 * 1024:
        seen_ids, dups = set(), []
        for eid in re.findall(r"^\s*(#\d+)\s*=", raw_b.decode("utf-8", errors="replace"), re.M):
            if eid in seen_ids and eid not in dups:
                dups.append(eid)
            seen_ids.add(eid)
        if dups:
            errors.append(f"{label}: ifc has {len(dups)} duplicate STEP entity ID(s): {', '.join(dups[:8])}")
    try:
        import ifcopenshell
        m = ifcopenshell.open(str(fp))
        prods = list(m.by_type("IfcProduct"))
        bldgs = list(m.by_type("IfcBuilding"))
        elems = list(m.by_type("IfcElement"))
        reps = list(m.by_type("IfcShapeRepresentation"))
        if details is not None:
            details["entities"] = len(list(m))
            details["ifc_buildings"] = len(bldgs)
            details["shape_representations"] = len(reps)
        if not list(m.by_type("IfcProject")):
            errors.append(f"{label}: ifc missing IfcProject spatial root")
        if not prods:
            errors.append(f"{label}: ifc has 0 IfcProduct entities")
        elif not reps and not elems:
            errors.append(f"{label}: ifc has spatial container(s) only (0 IfcShapeRepresentation and 0 IfcElement)")
        elif bldgs and not reps:
            errors.append(f"{label}: ifc has {len(bldgs)} IfcBuilding(s) but 0 IfcShapeRepresentation geometry")
        bad_pts = sum(
            1 for pt in m.by_type("IfcCartesianPoint")
            if any(isinstance(v, float) and not math.isfinite(v) for v in (getattr(pt, "Coordinates", None) or ()))
        )
        if bad_pts:
            errors.append(f"{label}: ifc has {bad_pts} IfcCartesianPoint(s) with NaN/Inf coordinates")
        bad_depths = sum(
            1 for ext in m.by_type("IfcExtrudedAreaSolid")
            if not isinstance(getattr(ext, "Depth", None), (int, float)) or not math.isfinite(ext.Depth) or ext.Depth <= 0
        )
        if bad_depths:
            errors.append(f"{label}: ifc has {bad_depths} IfcExtrudedAreaSolid(s) with non-positive/non-finite Depth")
        try:
            import ifcopenshell.validate
            v_schema = ifcopenshell.validate.json_logger()
            ifcopenshell.validate.validate(m, v_schema, express_rules=False)
            if v_schema.statements:
                sample = _fmt_ifc_stmts(v_schema.statements, max_rules=6, max_chars=300)
                errors.append(f"{label}: ifc schema violations ({len(v_schema.statements)} across {len(sample)} rule(s)): {'; '.join(sample)}")
            elif warnings is not None:
                v_expr = ifcopenshell.validate.json_logger()
                ifcopenshell.validate.validate(m, v_expr, express_rules=True)
                if v_expr.statements:
                    sample = _fmt_ifc_stmts(v_expr.statements, max_rules=3, max_chars=180)
                    warnings.append(f"{label}: ifc EXPRESS WHERE-rule advisory ({len(v_expr.statements)}): {'; '.join(sample)}")
        except ImportError:
            pass
        try:
            import ifcopenshell.geom
            unit_scale_m = None
            try:
                import ifcopenshell.util.unit as _ifc_unit
                unit_scale_m = float(_ifc_unit.calculate_unit_scale(m))
            except Exception:
                unit_scale_m = None
            storey_counts = {}
            for rel in m.by_type("IfcRelAggregates"):
                parent = getattr(rel, "RelatingObject", None)
                if hasattr(parent, "id") and _is_a_safe(parent, "IfcBuilding"):
                    st_cnt = sum(1 for ch in _iter_ents(getattr(rel, "RelatedObjects", None)) if _is_a_safe(ch, "IfcBuildingStorey"))
                    if st_cnt:
                        storey_counts[parent.id()] = storey_counts.get(parent.id(), 0) + st_cnt
            lk_pairs = _linked_pairs(m)
            frank = {"building": 0, "civil_circulation": 1, "mep_flow": 2, "structural": 3, "equipment_furniture": 4, "other": 5, "finish": 6, "spatial_zone": 7, "site_boundary": 8}
            body_raw = [pr for pr in prods if _has_3d_body(pr)]
            pfams = {int(pr.id()): _classify_fam(pr) for pr in body_raw}
            body_prods = sorted(body_raw, key=lambda pr: (frank.get(pfams.get(int(pr.id()), "other"), 5), str(getattr(pr, "Name", "") or ""), int(pr.id())))
            if body_prods:
                settings = ifcopenshell.geom.settings()
                try:
                    settings.set("use-world-coords", True)
                except Exception:
                    try:
                        settings.set(settings.USE_WORLD_COORDS, True)
                    except Exception:
                        pass
                try:
                    from shapely.geometry import MultiPoint as _ShMP, Polygon as _ShPoly
                    from shapely.ops import unary_union as _sh_u
                    has_sh = True
                except ImportError:
                    has_sh = False
                gerrs, sitems, pmap = [], [], []
                checked_n, t0_g = 0, time.monotonic()
                exact_all = len(body_prods) <= 80
                for pr in body_prods[:500]:
                    if checked_n >= 40 and (time.monotonic() - t0_g) > 12.0:
                        break
                    checked_n += 1
                    pname = str(getattr(pr, "Name", "") or f"#{pr.id()}")
                    fam = pfams.get(int(pr.id()), "other")
                    try:
                        sh = ifcopenshell.geom.create_shape(settings, pr)
                        verts = getattr(sh.geometry, "verts", ())
                        faces = getattr(sh.geometry, "faces", ())
                        if len(verts) < 9:
                            gerrs.append(f"{pr.is_a()}({pname}): <3 vertices")
                            continue
                        pts = [(float(verts[i]), float(verts[i + 1]), float(verts[i + 2])) for i in range(0, len(verts) - 2, 3)]
                        xs = [q[0] for q in pts]; ys = [q[1] for q in pts]; zs = [q[2] for q in pts]
                        x0, x1, y0, y1, z0, z1 = min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)
                        dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
                        bbox_a = dx * dy
                        fpoly, area_m2 = None, bbox_a
                        if has_sh:
                            try:
                                if (exact_all or fam in ("building", "civil_circulation")) and faces and len(faces) <= 9000:
                                    tris = []
                                    for fi in range(0, len(faces) - 2, 3):
                                        p0, p1, p2 = pts[faces[fi]], pts[faces[fi + 1]], pts[faces[fi + 2]]
                                        if abs((p1[0] - p0[0]) * (p2[1] - p0[1]) - (p2[0] - p0[0]) * (p1[1] - p0[1])) > 1e-8:
                                            tp = _ShPoly([(p0[0], p0[1]), (p1[0], p1[1]), (p2[0], p2[1])])
                                            if tp.is_valid and tp.area > 1e-8:
                                                tris.append(tp)
                                    if tris:
                                        fpoly = _sh_u(tris)
                                if fpoly is None or fpoly.is_empty:
                                    fpoly = _ShMP([(q[0], q[1]) for q in pts]).convex_hull
                                if not fpoly.is_valid:
                                    fpoly = fpoly.buffer(0)
                                area_m2 = float(fpoly.area)
                            except Exception:
                                fpoly, area_m2 = None, bbox_a
                        if (dz <= 1e-6 or area_m2 <= 1e-6) and warnings is not None:
                            warnings.append(f"{label}: ifc degenerate geometry on {pr.is_a()} '{pname}' (dz={dz:.4f}m, area={area_m2:.4f}m2)")
                        sitems.append({
                            "id": int(pr.id()), "type": pr.is_a(), "name": pname, "family": fam,
                            "bbox": [round(x0, 3), round(y0, 3), round(z0, 3), round(x1, 3), round(y1, 3), round(z1, 3)],
                            "dx": round(dx, 3), "dy": round(dy, 3), "dz": round(dz, 3),
                            "area_m2": round(area_m2, 3), "bbox_area_m2": round(bbox_a, 3),
                            "storeys": storey_counts.get(pr.id(), 0),
                        })
                        pmap.append(fpoly)
                    except Exception as gexc:
                        gerrs.append(f"{pr.is_a()}({pname}): {str(gexc)[:110]}")
                pcorr = _extract_pset_corridors(m, has_sh)
                if sitems:
                    sx0 = min(it["bbox"][0] for it in sitems); sy0 = min(it["bbox"][1] for it in sitems); sz0 = min(it["bbox"][2] for it in sitems)
                    sx1 = max(it["bbox"][3] for it in sitems); sy1 = max(it["bbox"][4] for it in sitems); sz1 = max(it["bbox"][5] for it in sitems)
                    fcounts = {}
                    for it in sitems:
                        fcounts[it["family"]] = fcounts.get(it["family"], 0) + 1
                    for ci, _ in pcorr:
                        fcounts[ci["family"]] = fcounts.get(ci["family"], 0) + 1
                    b_idxs = [i for i, it in enumerate(sitems) if it["family"] == "building"]
                    ovs, cls = [], []
                    if len(b_idxs) >= 2:
                        for ii in range(len(b_idxs)):
                            ia = b_idxs[ii]; a = sitems[ia]; ba = a["bbox"]; pa = pmap[ia]
                            for jj in range(ii + 1, len(b_idxs)):
                                ib = b_idxs[jj]; b = sitems[ib]; bb = b["bbox"]; pb = pmap[ib]
                                bx_o = max(0.0, min(ba[3], bb[3]) - max(ba[0], bb[0]))
                                by_o = max(0.0, min(ba[4], bb[4]) - max(ba[1], bb[1]))
                                ia_val, d_val = 0.0, None
                                if pa is not None and pb is not None:
                                    try:
                                        if bx_o > 0.0 and by_o > 0.0:
                                            ia_val = float(pa.intersection(pb).area)
                                        d_val = float(pa.distance(pb))
                                    except Exception:
                                        ia_val = bx_o * by_o
                                else:
                                    ia_val = bx_o * by_o
                                    d_val = math.hypot(max(0.0, max(ba[0] - bb[3], bb[0] - ba[3])), max(0.0, max(ba[1] - bb[4], bb[1] - ba[4])))
                                if ia_val > 0.05:
                                    ovs.append({"a": a["name"], "b": b["name"], "area_m2": round(ia_val, 3)})
                                elif d_val is not None:
                                    cls.append({"a": a["name"], "b": b["name"], "clearance_m": round(d_val, 3)})
                    covs = []
                    centries = [(sitems[i], pmap[i]) for i, it in enumerate(sitems) if it["family"] == "civil_circulation"] + list(pcorr)
                    if b_idxs and centries:
                        for ci, cp in centries:
                            bc, cid = ci["bbox"], ci.get("id")
                            for ib in b_idxs:
                                bi, bid = sitems[ib], sitems[ib].get("id")
                                if cid is not None and bid is not None and ((cid, bid) if cid < bid else (bid, cid)) in lk_pairs:
                                    continue
                                bb = bi["bbox"]
                                bx_o = max(0.0, min(bc[3], bb[3]) - max(bc[0], bb[0]))
                                by_o = max(0.0, min(bc[4], bb[4]) - max(bc[1], bb[1]))
                                if bx_o <= 0.0 or by_o <= 0.0:
                                    continue
                                pb = pmap[ib]
                                if cp is not None and pb is not None:
                                    try:
                                        ia_v = float(cp.intersection(pb).area)
                                    except Exception:
                                        ia_v = bx_o * by_o
                                else:
                                    ia_v = bx_o * by_o
                                if ia_v > 0.05:
                                    covs.append({"a": ci["name"], "a_family": "civil_circulation", "a_type": ci["type"], "b": bi["name"], "b_family": "building", "b_type": bi["type"], "area_m2": round(ia_v, 3)})
                    c3d = []
                    celig = [i for i, it in enumerate(sitems) if it["family"] in ("mep_flow", "structural", "equipment_furniture")]
                    if len(celig) >= 2:
                        celig.sort(key=lambda idx: sitems[idx]["bbox"][0])
                        for ii in range(len(celig)):
                            ia = celig[ii]; a = sitems[ia]; ba = a["bbox"]; fa = a["family"]; pa = pmap[ia]; ida = a["id"]
                            for jj in range(ii + 1, len(celig)):
                                ib = celig[jj]; b = sitems[ib]; bb = b["bbox"]
                                if bb[0] >= ba[3] - 0.01:
                                    break
                                fb = b["family"]
                                if fa != "mep_flow" and fb != "mep_flow" and fa == fb:
                                    continue
                                idb = b["id"]
                                if ((ida, idb) if ida < idb else (idb, ida)) in lk_pairs:
                                    continue
                                ox = min(ba[3], bb[3]) - max(ba[0], bb[0])
                                oy = min(ba[4], bb[4]) - max(ba[1], bb[1])
                                oz = min(ba[5], bb[5]) - max(ba[2], bb[2])
                                ptol = 0.02 if (fa != "mep_flow" and fb != "mep_flow") else 0.01
                                if ox <= ptol or oy <= ptol or oz <= ptol:
                                    continue
                                if fa == "mep_flow" and fb == "mep_flow" and _adj_fit_touch(a, b, ox, oy, oz):
                                    continue
                                pb = pmap[ib]
                                xya = ox * oy
                                if pa is not None and pb is not None:
                                    try:
                                        xya = float(pa.intersection(pb).area)
                                    except Exception:
                                        xya = ox * oy
                                if xya <= 1e-4:
                                    continue
                                c3d.append({"a": a["name"], "a_family": fa, "a_type": a["type"], "b": b["name"], "b_family": fb, "b_type": b["type"], "ox": round(ox, 3), "oy": round(oy, 3), "oz": round(oz, 3), "vol_m3": round(xya * oz, 5)})
                    ovs.sort(key=lambda o: -o["area_m2"])
                    covs.sort(key=lambda o: -o["area_m2"])
                    c3d.sort(key=lambda c: -c["vol_m3"])
                    cls.sort(key=lambda c: c["clearance_m"])
                    sext = round(max(sx1 - sx0, sy1 - sy0), 3)
                    cids = set()
                    for rel in m.by_type("IfcRelContainedInSpatialStructure"):
                        for ch in _iter_ents(getattr(rel, "RelatedElements", None)):
                            cids.add(int(ch.id()))
                    for rt in ("IfcRelAggregates", "IfcRelNests"):
                        try:
                            for rel in m.by_type(rt):
                                for ch in _iter_ents(getattr(rel, "RelatedObjects", None)):
                                    cids.add(int(ch.id()))
                        except Exception:
                            pass
                    try:
                        for rel in m.by_type("IfcRelFillsElement"):
                            ch = getattr(rel, "RelatedBuildingElement", None)
                            if hasattr(ch, "id"):
                                cids.add(int(ch.id()))
                    except Exception:
                        pass
                    orphs = [f"{el.is_a()} '{getattr(el, 'Name', None) or f'#{el.id()}'}'" for el in elems if not (_is_a_safe(el, "IfcFeatureElement") or _is_a_safe(el, "IfcVirtualElement")) and int(el.id()) not in cids]
                    cmep = [f"{it['type']} '{it['name']}' ({it['dx']:.4f}x{it['dy']:.4f}x{it['dz']:.4f}m)" for it in sitems if it["type"] in MEP_SEG_TYPES and (max(float(it["dx"]), float(it["dy"]), float(it["dz"])) < 0.01 or min(float(it["dx"]), float(it["dy"]), float(it["dz"])) <= 1e-5)]
                    if warnings is not None:
                        if orphs:
                            warnings.append(f"{label}: ifc has {len(orphs)}/{len(elems)} IfcElement(s) not assigned to any spatial container (IfcRelContainedInSpatialStructure/IfcRelAggregates): {', '.join(orphs[:5])}")
                        if len(sitems) >= 3 and isinstance(unit_scale_m, (int, float)):
                            if unit_scale_m <= 0.01 and sext < 0.25:
                                warnings.append(f"{label}: ifc unit-scale mismatch suspected: length unit scale is {unit_scale_m:g}m (mm/cm) yet {len(sitems)} Body products span only {sext:.4f}m — verify placement coordinates were not divided by 1000")
                            elif unit_scale_m >= 0.5 and sext > 50000.0:
                                warnings.append(f"{label}: ifc unit-scale mismatch suspected: length unit scale is {unit_scale_m:g}m yet {len(sitems)} Body products span {sext:.1f}m (>50 km) — verify coordinates were not written in millimetres inside a metre model")
                        if cmep:
                            warnings.append(f"{label}: ifc has {len(cmep)} collapsed/zero-length MEP flow segment(s): {', '.join(cmep[:6])}")
                        for ov in ovs[:6]:
                            warnings.append(f"{label}: ifc spatial overlap between '{ov['a']}' and '{ov['b']}' (2D overlap={ov['area_m2']:.2f} m2)")
                        for cov in covs[:10]:
                            warnings.append(f"{label}: ifc cross-category 2D overlap ({cov['a_family']} vs {cov['b_family']}): '{cov['a']}' intersects '{cov['b']}' (2D overlap={cov['area_m2']:.2f} m2)")
                        for cl in c3d[:10]:
                            warnings.append(f"{label}: ifc 3D hard clash ({cl['a_family']} vs {cl['b_family']}): {cl['a_type']} '{cl['a']}' <-> {cl['b_type']} '{cl['b']}' (overlap={cl['ox']:.2f}x{cl['oy']:.2f}x{cl['oz']:.2f}m, vol={cl['vol_m3']:.4f}m3)")
                    if details is not None:
                        cprods = [{k: v for k, v in it.items() if k != "id"} for it in sitems[:40]]
                        details["ifc_spatial"] = {
                            "unit_scale_m": unit_scale_m, "product_count": len(body_prods), "products_checked": checked_n,
                            "family_counts": fcounts,
                            "scene_bbox": [round(sx0, 3), round(sy0, 3), round(sz0, 3), round(sx1, 3), round(sy1, 3), round(sz1, 3)],
                            "scene_extent_m": sext,
                            "products": cprods, "overlaps": ovs[:10],
                            "cross_category_overlaps": covs[:10], "cross_category_overlap_count": len(covs),
                            "clashes_3d": c3d[:10], "clash_3d_count": len(c3d),
                            "closest_pairs": cls[:6],
                            "orphan_element_count": len(orphs), "collapsed_mep_count": len(cmep),
                        }
                if gerrs:
                    errors.append(f"{label}: ifc 3D geometry tessellation failed on {len(gerrs)}/{max(checked_n, 1)} Body product(s): {'; '.join(gerrs[:4])}")
        except ImportError:
            pass
    except ImportError:
        pass
    except Exception as exc:
        errors.append(f"{label}: ifc error {exc}")

def audit_dxf_file(fp, label, errors, details=None, warnings=None):
    try:
        import ezdxf
        d = ezdxf.readfile(str(fp))
        msp = d.modelspace()
        n = len(msp)
        if details is not None:
            details["entities"] = n
            details["layers"] = len(d.layers)
        if n == 0:
            errors.append(f"{label}: dxf has 0 modelspace entities")
            return
        aud = d.audit()
        if aud.has_errors:
            errors.append(f"{label}: dxf audit errors ({len(aud.errors)}): {'; '.join(str(e)[:100] for e in aud.errors[:4])}")
        phs, nonfin, tcnt = [], 0, 0
        for ent in msp:
            dxft = ent.dxftype()
            if dxft in ("TEXT", "MTEXT"):
                tcnt += 1
                txt = (ent.dxf.text if dxft == "TEXT" else ent.plain_text()).strip()
                if txt and PH_RE.match(txt):
                    phs.append(txt)
            for attr in ("start", "end", "center", "insert"):
                if ent.dxf.hasattr(attr):
                    pt = ent.dxf.get(attr)
                    if any(isinstance(c, float) and not math.isfinite(c) for c in pt):
                        nonfin += 1
                        break
        gcnt = n - tcnt
        if details is not None:
            details["text_entities"] = tcnt
            details["geom_entities"] = gcnt
        if nonfin:
            errors.append(f"{label}: dxf has {nonfin} entity/entities with NaN/Inf coordinates")
        if phs:
            errors.append(f"{label}: dxf has unresolved placeholders {', '.join(phs[:5])}")
        if gcnt == 0 and tcnt <= 2 and not phs and warnings is not None:
            warnings.append(f"{label}: dxf appears to be a minimal text-only stub ({tcnt} text entity/entities, 0 geometric entities) — verify drawing geometry / schedule entities were actually populated")
    except ImportError:
        txt = pathlib.Path(fp).read_text(encoding="utf-8", errors="replace")
        if "EOF" not in txt or "SECTION" not in txt:
            errors.append(f"{label}: dxf missing SECTION/EOF")
    except Exception as exc:
        errors.append(f"{label}: dxf error {exc}")

out = []
seen_audit_real = set()
def _audit_one_path(raw):
    p = pathlib.Path(raw)
    item = {"path": raw, "ok": False, "size": 0, "mtime": 0, "errors": [], "warnings": [], "details": {}}
    if p.is_symlink():
        item["errors"].append("is symlink")
    elif not p.exists():
        alters = find_misplaced_matches(raw)
        if alters:
            item["errors"].append(
                f"missing (found same-name file at {', '.join(alters[:3])} — verify and move/copy to exact required path)"
            )
        else:
            item["errors"].append("missing")
    elif not p.is_file():
        item["errors"].append("not a regular file")
    else:
        st = p.stat()
        sz = st.st_size
        item["size"] = sz
        item["mtime"] = int(st.st_mtime)
        if sz == 0:
            item["errors"].append("empty (0 bytes)")
        elif sz > 95 * 1024 * 1024:
            item["errors"].append(f"exceeds 95 MiB ({sz} bytes)")
        else:
            ext = p.suffix.lower()
            eff_tpls = list(raw_tpls) if raw_tpls else _discover_tpls(p)
            try:
                if ext == ".zip":
                    with zipfile.ZipFile(p, "r") as zf:
                        bad = zf.testzip()
                        if bad:
                            item["errors"].append(f"corrupt zip member: {bad}")
                        infos = [i for i in zf.infolist() if not i.is_dir()]
                        item["details"]["members"] = [i.filename for i in infos[:30]]
                        if not infos:
                            item["errors"].append("zip has 0 files")
                        empties = [i.filename for i in infos if i.file_size == 0]
                        if empties:
                            item["errors"].append(f"zip has empty 0-byte members: {', '.join(empties[:5])}")
                        for info in infos:
                            if info.file_size == 0 or info.file_size > 40 * 1024 * 1024:
                                continue
                            mext = pathlib.Path(info.filename).suffix.lower()
                            if mext == ".xlsx":
                                sub_d = {}
                                audit_xlsx_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"], item["warnings"], sub_d, src_path=None, member_name=info.filename, baselines=eff_tpls)
                                if sub_d.get("sheets"):
                                    item["details"].setdefault("zip_xlsx_sheets", {})[info.filename] = sub_d["sheets"][:20]
                            elif mext == ".docx":
                                audit_docx_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"])
                            elif mext == ".dxf":
                                with tempfile.TemporaryDirectory() as td:
                                    fp = pathlib.Path(td) / "m.dxf"
                                    fp.write_bytes(zf.read(info.filename))
                                    audit_dxf_file(fp, f"zip:{info.filename}", item["errors"], None, item["warnings"])
                            elif mext == ".ifc":
                                with tempfile.TemporaryDirectory() as td:
                                    fp = pathlib.Path(td) / "m.ifc"
                                    fp.write_bytes(zf.read(info.filename))
                                    audit_ifc_file(fp, f"zip:{info.filename}", item["errors"], item["details"], item["warnings"])
                            elif mext == ".csv":
                                audit_csv_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"], item["warnings"], item["details"])
                            elif mext == ".pdf":
                                audit_pdf_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"], item["warnings"])
                            elif mext == ".json":
                                audit_json_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"])
                            elif mext == ".md":
                                audit_md_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"])
                            elif mext == ".py":
                                compile(zf.read(info.filename).decode("utf-8", errors="replace"), info.filename, "exec")
                elif ext == ".py":
                    py_compile.compile(str(p), doraise=True)
                    src = p.read_text(encoding="utf-8", errors="replace")
                    uses_argv1 = bool(re.search(r"sys\.argv\s*\[\s*1\s*\]", src))
                    is_cli_gen = uses_argv1 or ("if __name__" in src and ("argparse" in src or "ifcopenshell" in src or "output/" in src))
                    if is_cli_gen and not p.name.startswith("test_") and p.name != "__init__.py":
                        low = src.lower()
                        oname = "model.ifc" if ("ifcopenshell" in low or ".ifc" in low) else ("out.dxf" if ".dxf" in low else ("out.xlsx" if ".xlsx" in low else ("out.json" if ".json" in low else "artifact.out")))
                        with tempfile.TemporaryDirectory() as td:
                            tdp = pathlib.Path(td)
                            (tdp / "output").mkdir()
                            ts = tdp / p.name
                            shutil.copyfile(p, ts)
                            tout = tdp / oname
                            proc = subprocess.run([sys.executable, str(ts), str(tout)], cwd=str(tdp), capture_output=True, text=True, timeout=45)
                            item["details"]["scratch_rc"] = proc.returncode
                            if proc.returncode != 0:
                                err_diag = _fmt_scratch_err(p.name, proc.stderr or "", proc.stdout or "")
                                item["errors"].append(f"isolated scratch execution failed (rc={proc.returncode}): {err_diag}")
                            elif uses_argv1 and (not tout.is_file() or tout.stat().st_size == 0):
                                item["errors"].append(f"script references sys.argv[1] but wrote no non-empty file to {oname}")
                            elif tout.is_file() and tout.stat().st_size > 0:
                                item["details"]["scratch_output_bytes"] = tout.stat().st_size
                                if oname.endswith(".ifc"):
                                    audit_ifc_file(tout, f"generated:{oname}", item["errors"], item["details"], item["warnings"])
                                elif oname.endswith(".dxf"):
                                    audit_dxf_file(tout, f"generated:{oname}", item["errors"], item["details"], item["warnings"])
                                elif oname.endswith(".xlsx"):
                                    audit_xlsx_bytes(tout.read_bytes(), f"generated:{oname}", item["errors"], item["warnings"], item["details"], src_path=None, member_name=oname, baselines=eff_tpls)
                                elif oname.endswith(".json"):
                                    audit_json_bytes(tout.read_bytes(), f"generated:{oname}", item["errors"], item["details"])
                elif ext == ".json":
                    audit_json_bytes(p.read_bytes(), p.name, item["errors"], item["details"])
                elif ext == ".md":
                    audit_md_bytes(p.read_bytes(), p.name, item["errors"], item["details"])
                elif ext == ".ifc":
                    audit_ifc_file(p, p.name, item["errors"], item["details"], item["warnings"])
                elif ext == ".dxf":
                    audit_dxf_file(p, p.name, item["errors"], item["details"], item["warnings"])
                elif ext == ".csv":
                    audit_csv_bytes(p.read_bytes(), p.name, item["errors"], item["warnings"], item["details"])
                elif ext == ".xlsx":
                    audit_xlsx_bytes(p.read_bytes(), p.name, item["errors"], item["warnings"], item["details"], src_path=raw, member_name=p.name, baselines=eff_tpls)
                elif ext == ".docx":
                    audit_docx_bytes(p.read_bytes(), p.name, item["errors"])
                elif ext == ".pdf":
                    audit_pdf_bytes(p.read_bytes(), p.name, item["errors"], item["warnings"], item["details"])
            except Exception as exc:
                item["errors"].append(f"{type(exc).__name__}: {exc}")
    item["ok"] = len(item["errors"]) == 0
    return item

for raw in paths:
    try:
        seen_audit_real.add(os.path.realpath(raw))
    except OSError:
        pass
    out.append(_audit_one_path(raw))

for d_raw in req_dirs:
    dp = pathlib.Path(d_raw)
    if not dp.is_dir():
        msg = "required deliverable directory does not exist"
        if init_snap:
            alts = []
            for r_dir in (os.getcwd(), "/app/files", "/filesystem", "/workspace"):
                if not os.path.isdir(r_dir):
                    continue
                for dpath, dns, fns in os.walk(r_dir):
                    dns[:] = [d for d in sorted(dns) if d not in (".git", "__pycache__", "node_modules", ".venv")]
                    for fn in sorted(fns):
                        if fn.startswith(".") or fn.startswith("_ple_") or fn.endswith(".pyc"):
                            continue
                        fp = os.path.join(dpath, fn)
                        if fp not in init_snap:
                            alts.append(fp)
                        if len(alts) >= 3:
                            break
                    if len(alts) >= 3:
                        break
            if alts:
                msg += f" (found newly created file(s) outside required dir: {', '.join(alts[:3])} — move/copy into {d_raw})"
        out.append({"path": d_raw, "ok": False, "size": 0, "mtime": 0, "errors": [msg], "warnings": [], "details": {}})
        continue
    found_files = []
    for dpath, dns, fns in os.walk(str(dp)):
        dns[:] = [d for d in sorted(dns) if d not in (".git", "__pycache__", "node_modules", ".venv")]
        for fn in sorted(fns):
            if fn.startswith(".") or fn.startswith("_ple_") or fn.endswith(".pyc"):
                continue
            fp = os.path.join(dpath, fn)
            try:
                rp = os.path.realpath(fp)
                st = os.stat(fp)
            except OSError:
                continue
            if rp in seen_audit_real:
                continue
            prev = init_snap.get(fp)
            if prev is not None and prev[0] == st.st_size and prev[1] == int(st.st_mtime):
                continue
            seen_audit_real.add(rp)
            found_files.append(fp)
    if not found_files:
        out.append({"path": d_raw, "ok": False, "size": 0, "mtime": 0, "errors": ["required deliverable directory contains 0 new/modified deliverable files"], "warnings": [], "details": {}})
        continue
    for fp in found_files[:20]:
        out.append(_audit_one_path(fp))

print(json.dumps({"passed": all(x["ok"] for x in out), "findings": out}))
""".strip()
    prefixes = []
    if xlsx_templates:
        prefixes.append(f"PLE_XLSX_TEMPLATES={json.dumps(json.dumps(list(xlsx_templates)))}")
    if required_dirs:
        prefixes.append(f"PLE_AUDIT_DIRS={json.dumps(json.dumps(list(required_dirs)))}")
    if initial_snapshot and required_dirs:
        snap_j = json.dumps({k: [v[0], v[1]] for k, v in initial_snapshot.items()})
        prefixes.append(f"PLE_AUDIT_INIT_SNAP={json.dumps(snap_j)}")
    prefixes.append(f"PLE_AUDIT_PATHS={json.dumps(json.dumps(list(paths)))}")
    return " ".join(prefixes) + f" python3 -c {json.dumps(py_code)}"


def build_container_mirror_sync_script(paths: tuple[str, ...] | list[str]) -> str:
    """Returns a strictly general-purpose container script that copies any exact double-prefix
    mirrored deliverable (e.g. `/filesystem/filesystem/...` -> `/filesystem/...`) when the
    canonical target does not yet exist and the mirror is a non-empty regular file.
    """
    py_code = r"""
import json, os, pathlib, posixpath, shutil

paths = json.loads(os.environ["PLE_SYNC_PATHS"])
synced = []
for raw in paths:
    dst = pathlib.Path(raw)
    if dst.exists() and not dst.is_symlink() and dst.is_file() and dst.stat().st_size > 0:
        continue
    norm = posixpath.normpath(raw)
    parts = [p for p in norm.split("/") if p]
    cands = []
    if len(parts) >= 2:
        cands.append("/" + "/".join([parts[0], parts[0]] + parts[1:]))
    if len(parts) >= 3:
        cands.append("/" + "/".join(parts[:2] + parts[:2] + parts[2:]))
    for cand in cands:
        if cand == norm:
            continue
        src = pathlib.Path(cand)
        if src.exists() and not src.is_symlink() and src.is_file() and src.stat().st_size > 0:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            synced.append({"src": cand, "dst": raw, "bytes": dst.stat().st_size})
            break
print(json.dumps({"synced": synced}))
""".strip()
    return f"PLE_SYNC_PATHS={json.dumps(json.dumps(list(paths)))} python3 -c {json.dumps(py_code)}"


def build_container_diff_script(
    workdir: str, initial_snapshot: dict[str, tuple[int, int]]
) -> str:
    """Returns a container command detecting created/modified deliverable files vs initial snapshot."""
    py_code = r"""
import json, os

wd = os.environ.get("PLE_WORKDIR", os.getcwd())
init = json.loads(os.environ.get("PLE_INIT_SNAP", "{}"))
roots = []
seen_roots = set()
for cand in (wd, "/workspace", "/filesystem", "/app/output", "/app/files"):
    if os.path.isdir(cand):
        rp = os.path.realpath(cand)
        if rp not in seen_roots:
            seen_roots.add(rp)
            roots.append(cand)

changed = []
seen_real = set()
for root in roots:
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in sorted(dns) if d not in (".git", "__pycache__", "node_modules", ".venv")]
        for fn in sorted(fns):
            if fn.startswith("_ple_") or fn.startswith("."):
                continue
            full = os.path.join(dp, fn)
            rp = os.path.realpath(full)
            if rp in seen_real:
                continue
            seen_real.add(rp)
            try:
                st = os.stat(full)
                prev = init.get(full)
                if prev is None or prev[0] != st.st_size or prev[1] != int(st.st_mtime):
                    changed.append({"path": full, "size": st.st_size, "is_new": prev is None})
            except OSError:
                pass
print(json.dumps({"changed_count": len(changed), "changed": changed[:50]}))
""".strip()
    snap_json = json.dumps({k: [v[0], v[1]] for k, v in initial_snapshot.items()})
    return (
        f"PLE_WORKDIR={json.dumps(workdir)} "
        f"PLE_INIT_SNAP={json.dumps(snap_json)} "
        f"python3 -c {json.dumps(py_code)}"
    )


def build_container_image_script(
    path: str,
    page: int | None = None,
    crop: list[float] | None = None,
    max_dim: int = 2000,
) -> str:
    """Returns a container command rendering/cropping PNG/JPG/PDF to a compact base64 data URL."""
    py_code = r"""
import base64, io, json, os, pathlib, subprocess, tempfile

path = pathlib.Path(os.environ["PLE_IMG_PATH"])
page_num = int(os.environ.get("PLE_IMG_PAGE") or "1")
crop_raw = os.environ.get("PLE_IMG_CROP") or ""
max_dim = max(256, min(int(os.environ.get("PLE_IMG_MAXDIM") or "1600"), 2400))

if not path.is_file():
    print(json.dumps({"ok": False, "error": f"file not found: {path}"}))
    raise SystemExit(0)

ext = path.suffix.lower()
total_pages = 1
img_bytes = None
mime = "image/png"

try:
    if ext == ".pdf":
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
            doc = fitz.open(str(path))
            total_pages = len(doc)
            idx = max(0, min(page_num - 1, total_pages - 1))
            pg = doc[idx]
            zoom = 2.0 if not crop_raw else 3.0
            pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            img_bytes = pix.tobytes("png")
            doc.close()
        except ImportError:
            with tempfile.TemporaryDirectory() as td:
                out_prefix = os.path.join(td, "p")
                subprocess.run(
                    ["pdftoppm", "-png", "-r", "180", "-f", str(page_num), "-l", str(page_num), str(path), out_prefix],
                    check=True, capture_output=True
                )
                pngs = sorted(pathlib.Path(td).glob("*.png"))
                if not pngs:
                    raise RuntimeError("pdftoppm produced no output")
                img_bytes = pngs[0].read_bytes()
    else:
        img_bytes = path.read_bytes()

    width = height = 0
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(img_bytes))
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            im = bg
        elif im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        if crop_raw:
            box = json.loads(crop_raw)
            if isinstance(box, list) and len(box) == 4:
                w0, h0 = im.size
                x0 = max(0, min(w0 - 1, int(float(box[0]) * w0)))
                y0 = max(0, min(h0 - 1, int(float(box[1]) * h0)))
                x1 = max(x0 + 1, min(w0, int(float(box[2]) * w0)))
                y1 = max(y0 + 1, min(h0, int(float(box[3]) * h0)))
                im = im.crop((x0, y0, x1, y1))
        if max(im.size) > max_dim:
            im.thumbnail((max_dim, max_dim))
        width, height = im.size
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        out_bytes = buf.getvalue()
        if len(out_bytes) > 1_200_000:
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=85)
            out_bytes = buf.getvalue()
            mime = "image/jpeg"
        img_bytes = out_bytes
    except ImportError:
        if ext in (".jpg", ".jpeg"):
            mime = "image/jpeg"

    if len(img_bytes) > 2_500_000:
        print(json.dumps({"ok": False, "error": f"encoded image too large ({len(img_bytes)} bytes); pass crop or smaller max_dim"}))
    else:
        print(json.dumps({
            "ok": True,
            "mime": mime,
            "width": width,
            "height": height,
            "page": page_num,
            "total_pages": total_pages,
            "bytes": len(img_bytes),
            "b64": base64.b64encode(img_bytes).decode("ascii"),
        }))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
""".strip()
    crop_env = json.dumps(crop) if crop else ""
    return (
        f"PLE_IMG_PATH={json.dumps(path)} "
        f"PLE_IMG_PAGE={json.dumps(str(page or 1))} "
        f"PLE_IMG_CROP={json.dumps(crop_env)} "
        f"PLE_IMG_MAXDIM={json.dumps(str(max_dim))} "
        f"python3 -c {json.dumps(py_code)}"
    )
