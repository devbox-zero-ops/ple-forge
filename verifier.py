# Copyright 2026 PLE-Forge Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Deterministic engineering deliverable verification and frozen-price cost accounting.

Fair-play note: This module contains strictly general-purpose engineering checks
(file existence, archive/CAD/BIM/spreadsheet/document integrity, Excel formula
error detection, Python syntax verification, and frozen model pricing). It never
fingerprints or hardcodes any benchmark task.
"""

from __future__ import annotations

import csv
import dataclasses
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

_CSV_NONFINITE_RE = re.compile(r"^\s*(?:nan|[+-]?inf(?:inity)?)\s*$", re.I)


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

    def to_prompt_block(self) -> str:
        """Formats the contract as a compact prompt checklist."""
        if not self.required_files and not self.optional_files:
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

    exts = tuple(
        sorted({posixpath.splitext(p)[1].lower() for p in candidates if "." in posixpath.basename(p)})
    )
    return DeliverableContract(
        workdir=workdir or "/app",
        required_files=tuple(candidates),
        expected_extensions=exts,
        optional_files=tuple(optionals),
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
    if not prods:
        return []
    u = spatial.get("unit_scale_m")
    u_str = f"unit_scale_m={u:g}" if isinstance(u, (int, float)) else "unit_scale_m=unknown"
    ext = spatial.get("scene_extent_m")
    ext_str = f", scene_extent={ext:.2f}m" if isinstance(ext, (int, float)) else ""
    total_n = int(spatial.get("product_count") or len(prods))
    lines = [f"IFC Spatial Geometry Summary ({u_str}, {total_n} Body product(s){ext_str}):"]
    for item in prods[:max_items]:
        bb = item.get("bbox") or [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        st = int(item.get("storeys") or 0)
        st_s = f", storeys={st}" if st else ""
        lines.append(
            f"  - {item.get('type', 'IfcProduct')} '{item.get('name', '?')}': "
            f"bbox=[{bb[0]:.2f},{bb[1]:.2f},{bb[2]:.2f}..{bb[3]:.2f},{bb[4]:.2f},{bb[5]:.2f}] "
            f"size={item.get('dx', 0.0):.2f}x{item.get('dy', 0.0):.2f}x{item.get('dz', 0.0):.2f}m "
            f"area={item.get('area_m2', 0.0):.2f}m2{st_s}"
        )
    if len(prods) > max_items:
        lines.append(f"  - ... ({len(prods) - max_items} additional Body product(s) omitted)")
    overlaps = spatial.get("overlaps") or []
    if overlaps:
        ov_s = ", ".join(f"{o['a']}<->{o['b']}({o['area_m2']:.2f}m2)" for o in overlaps[:6])
        lines.append(f"  - Spatial overlaps ({len(overlaps)}): {ov_s}")
    closest = spatial.get("closest_pairs") or []
    if closest:
        cl_s = ", ".join(f"{c['a']}<->{c['b']}={c['clearance_m']:.2f}m" for c in closest[:5])
        lines.append(f"  - Closest pairwise XY clearances: {cl_s}")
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


def _check_xlsx(path: pathlib.Path, finding: ArtifactFinding) -> None:
    try:
        import openpyxl  # type: ignore
    except ImportError:
        # Fallback: verify valid zip with xl/workbook.xml
        if not zipfile.is_zipfile(path):
            finding.errors.append("xlsx is not a valid ZIP/OOXML container")
            return
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                finding.errors.append("xlsx missing xl/workbook.xml")
            finding.details["zip_members"] = len(names)
        return

    wb = openpyxl.load_workbook(path, data_only=True)
    wb_f = openpyxl.load_workbook(path, data_only=False)
    finding.details["sheets"] = list(wb.sheetnames)
    if not wb.sheetnames:
        finding.errors.append("xlsx has zero worksheets")
        return
    formula_errs: list[str] = []
    uncached_formulas: list[str] = []
    placeholders: list[str] = []
    non_finite: list[str] = []
    non_empty = 0
    for sname in wb.sheetnames:
        ws = wb[sname]
        ws_f = wb_f[sname]
        for r_idx, row in enumerate(ws.iter_rows(values_only=False), start=1):
            for c_idx, cell in enumerate(row, start=1):
                val = cell.value
                raw_val = ws_f.cell(r_idx, c_idx).value
                if val is not None and val != "":
                    non_empty += 1
                elif isinstance(raw_val, str) and raw_val.startswith("="):
                    uncached_formulas.append(f"{sname}!{cell.coordinate}")
                if isinstance(val, float) and not math.isfinite(val):
                    non_finite.append(f"{sname}!{cell.coordinate}={val}")
                elif isinstance(val, str):
                    sv = val.strip()
                    if sv in EXCEL_ERROR_TOKENS:
                        formula_errs.append(f"{sname}!{cell.coordinate}={sv}")
                    elif _CSV_NONFINITE_RE.match(sv):
                        non_finite.append(f"{sname}!{cell.coordinate}={sv}")
                    elif PLACEHOLDER_CELL_RE.match(sv):
                        placeholders.append(f"{sname}!{cell.coordinate}={sv}")
    finding.details["non_empty_cells"] = non_empty
    if non_empty == 0:
        finding.errors.append("xlsx contains zero non-empty cells")
    if uncached_formulas:
        sample = ", ".join(uncached_formulas[:8])
        finding.errors.append(
            f"xlsx has {len(uncached_formulas)} uncached formula cell(s) reading None under data_only=True ({sample}); "
            "write computed values or recalculate via LibreOffice"
        )
    if formula_errs:
        sample = ", ".join(formula_errs[:10])
        finding.errors.append(
            f"xlsx contains {len(formula_errs)} Excel formula error(s): {sample}"
        )
    if non_finite:
        sample = ", ".join(non_finite[:8])
        finding.errors.append(
            f"xlsx contains {len(non_finite)} non-finite numeric cell(s) (NaN/Inf): {sample}"
        )
    if placeholders:
        sample = ", ".join(placeholders[:8])
        finding.errors.append(
            f"xlsx contains {len(placeholders)} unresolved placeholder(s): {sample}"
        )


def _audit_docx_bytes(raw_bytes: bytes, label: str, errors: list[str], details: dict[str, Any] | None = None) -> None:
    import io

    if not zipfile.is_zipfile(io.BytesIO(raw_bytes)):
        errors.append(f"{label}: not a valid ZIP/OOXML archive")
        return
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as dzf:
            if "word/document.xml" not in dzf.namelist():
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


def _check_pdf(path: pathlib.Path, finding: ArtifactFinding) -> None:
    raw = path.read_bytes()
    if not raw.startswith(b"%PDF-"):
        finding.errors.append("pdf missing %PDF- header")
        return
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(path))
        pages = len(doc)
        text_len = sum(len(page.get_text("text").strip()) for page in doc)
        doc.close()
        finding.details["pages"] = pages
        finding.details["text_chars"] = text_len
        if pages == 0:
            finding.errors.append("pdf has 0 pages")
    except ImportError:
        finding.warnings.append("pymupdf unavailable; checked %PDF- header only")
    except Exception as exc:
        finding.errors.append(f"pdf failed to open: {exc}")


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


def _check_csv(path: pathlib.Path, finding: ArtifactFinding) -> None:
    _audit_csv_bytes(path.read_bytes(), path.name, finding.errors, finding.warnings, finding.details)


def _format_ifc_validation_statements(
    statements: list[Any], max_rules: int = 6, max_chars: int = 300
) -> list[str]:
    """Formats & deduplicates `ifcopenshell.validate` messages, stripping ASCII carets and preserving the rule/reason."""
    grouped: dict[str, list[Any]] = {}
    for stmt in statements:
        raw = str(stmt.get("message", stmt)) if isinstance(stmt, dict) else str(stmt)
        lines = [
            ln.strip()
            for ln in raw.splitlines()
            if ln.strip() and not (set(ln.strip()) <= {"^", "~", "-"})
        ]
        inst = ""
        rest: list[str] = []
        for ln in lines:
            if ln == "On instance:":
                continue
            if ln.startswith("#") and not inst:
                inst = ln[:100]
            else:
                rest.append(ln)
        reason = " | ".join(rest) if rest else raw.strip()
        key = re.sub(r"#\d+", "#N", re.sub(r"'[^']*'", "'...'", reason))[:120]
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
                if parent is not None and parent.is_a("IfcBuilding"):
                    st_cnt = sum(
                        1
                        for ch in (getattr(rel, "RelatedObjects", None) or ())
                        if ch.is_a("IfcBuildingStorey")
                    )
                    if st_cnt:
                        storey_counts[parent.id()] = storey_counts.get(parent.id(), 0) + st_cnt

            def _prod_sort_key(pr: Any) -> tuple[int, str, int]:
                if pr.is_a("IfcBuilding"):
                    rk = 0
                elif pr.is_a("IfcBuildingStorey"):
                    rk = 1
                elif pr.is_a("IfcSpace"):
                    rk = 2
                else:
                    rk = 3
                return (rk, str(getattr(pr, "Name", "") or ""), int(pr.id()))

            body_prods = sorted(
                (pr for pr in products if _product_has_3d_body(pr)),
                key=_prod_sort_key,
            )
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
                for pr in body_prods[:40]:
                    pname = str(getattr(pr, "Name", "") or f"#{pr.id()}")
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
                                if faces and len(faces) <= 9000:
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
                                "type": pr.is_a(),
                                "name": pname,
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
                finding.details["body_products_checked"] = min(len(body_prods), 40)
                if spatial_items:
                    sx0 = min(it["bbox"][0] for it in spatial_items)
                    sy0 = min(it["bbox"][1] for it in spatial_items)
                    sz0 = min(it["bbox"][2] for it in spatial_items)
                    sx1 = max(it["bbox"][3] for it in spatial_items)
                    sy1 = max(it["bbox"][4] for it in spatial_items)
                    sz1 = max(it["bbox"][5] for it in spatial_items)
                    bldg_idxs = [i for i, it in enumerate(spatial_items) if it["type"] == "IfcBuilding"]
                    check_bldg_mode = len(bldg_idxs) >= 2
                    pair_idxs = bldg_idxs if check_bldg_mode else (list(range(len(spatial_items))) if len(spatial_items) <= 30 else [])
                    overlaps: list[dict[str, Any]] = []
                    clearances: list[dict[str, Any]] = []
                    for ii in range(len(pair_idxs)):
                        ia = pair_idxs[ii]
                        a = spatial_items[ia]
                        ba = a["bbox"]
                        pa = poly_map[ia]
                        for jj in range(ii + 1, len(pair_idxs)):
                            ib = pair_idxs[jj]
                            b = spatial_items[ib]
                            bb = b["bbox"]
                            pb = poly_map[ib]
                            z_ov = min(ba[5], bb[5]) - max(ba[2], bb[2])
                            if not check_bldg_mode and z_ov <= 0.005:
                                continue
                            bx_ov = max(0.0, min(ba[3], bb[3]) - max(ba[0], bb[0]))
                            by_ov = max(0.0, min(ba[4], bb[4]) - max(ba[1], bb[1]))
                            inter_a = 0.0
                            dist_m: float | None = None
                            if pa is not None and pb is not None:
                                try:
                                    if bx_ov > 0.0 and by_ov > 0.0:
                                        inter_a = float(pa.intersection(pb).area)
                                    if check_bldg_mode:
                                        dist_m = float(pa.distance(pb))
                                except Exception:
                                    inter_a = bx_ov * by_ov
                            else:
                                inter_a = bx_ov * by_ov
                                if check_bldg_mode:
                                    gx = max(0.0, max(ba[0] - bb[3], bb[0] - ba[3]))
                                    gy = max(0.0, max(ba[1] - bb[4], bb[1] - ba[4]))
                                    dist_m = math.hypot(gx, gy)
                            ov_thresh = 0.05 if check_bldg_mode else 1e-4
                            if inter_a > ov_thresh:
                                overlaps.append(
                                    {
                                        "a": a["name"],
                                        "b": b["name"],
                                        "area_m2": round(inter_a, 3),
                                    }
                                )
                            elif check_bldg_mode and dist_m is not None:
                                clearances.append(
                                    {
                                        "a": a["name"],
                                        "b": b["name"],
                                        "clearance_m": round(dist_m, 3),
                                    }
                                )
                    overlaps.sort(key=lambda o: -o["area_m2"])
                    clearances.sort(key=lambda c: c["clearance_m"])
                    for ov in overlaps[:6]:
                        finding.warnings.append(
                            f"ifc spatial overlap between '{ov['a']}' and '{ov['b']}' (2D overlap={ov['area_m2']:.2f} m2)"
                        )
                    finding.details["ifc_spatial"] = {
                        "unit_scale_m": unit_scale_m,
                        "product_count": len(body_prods),
                        "scene_bbox": [round(sx0, 3), round(sy0, 3), round(sz0, 3), round(sx1, 3), round(sy1, 3), round(sz1, 3)],
                        "scene_extent_m": round(max(sx1 - sx0, sy1 - sy0), 3),
                        "products": spatial_items,
                        "overlaps": overlaps[:10],
                        "closest_pairs": clearances[:6],
                    }
                if geom_errs:
                    finding.errors.append(
                        f"ifc 3D geometry tessellation failed on {len(geom_errs)}/{min(len(body_prods), 40)} Body product(s): {'; '.join(geom_errs[:4])}"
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
        if non_finite:
            finding.errors.append(f"dxf contains {non_finite} entity/entities with NaN/Inf coordinates")
        if placeholders:
            finding.errors.append(
                f"dxf contains {len(placeholders)} unresolved placeholder text entity/entities: {', '.join(placeholders[:6])}"
            )
    except ImportError:
        txt = path.read_text(encoding="utf-8", errors="replace")
        if "EOF" not in txt or "SECTION" not in txt:
            finding.errors.append("dxf missing SECTION/EOF markers")
    except Exception as exc:
        finding.errors.append(f"dxf failed to parse: {exc}")


def _check_zip(path: pathlib.Path, finding: ArtifactFinding) -> None:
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
            import io
            for info in infos:
                if info.file_size == 0 or info.file_size > 40 * 1024 * 1024:
                    continue
                mext = pathlib.Path(info.filename).suffix.lower()
                if mext == ".xlsx":
                    try:
                        import openpyxl  # type: ignore
                        raw = zf.read(info.filename)
                        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
                        wb_f = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
                        errs: list[str] = []
                        uncached: list[str] = []
                        phs: list[str] = []
                        non_empty = 0
                        for sn in wb.sheetnames:
                            ws_v, ws_f = wb[sn], wb_f[sn]
                            for r_i, row in enumerate(ws_v.iter_rows(values_only=False), start=1):
                                for c_i, cell in enumerate(row, start=1):
                                    val = cell.value
                                    raw_v = ws_f.cell(r_i, c_i).value
                                    if val is not None and val != "":
                                        non_empty += 1
                                    elif isinstance(raw_v, str) and raw_v.startswith("="):
                                        uncached.append(f"{info.filename}:{sn}!{cell.coordinate}")
                                    if isinstance(val, float) and not math.isfinite(val):
                                        errs.append(f"{info.filename}:{sn}!{cell.coordinate}={val}")
                                    elif isinstance(val, str):
                                        sv = val.strip()
                                        if sv in EXCEL_ERROR_TOKENS or _CSV_NONFINITE_RE.match(sv):
                                            errs.append(f"{info.filename}:{sn}!{cell.coordinate}={sv}")
                                        elif PLACEHOLDER_CELL_RE.match(sv):
                                            phs.append(f"{info.filename}:{sn}!{cell.coordinate}={sv}")
                        if non_empty == 0:
                            finding.errors.append(f"zip member {info.filename} has 0 non-empty cached cells")
                        if uncached:
                            finding.errors.append(
                                f"zip member {info.filename} has {len(uncached)} uncached formula(s) reading None under data_only=True ({', '.join(uncached[:6])})"
                            )
                        if errs:
                            finding.errors.append(
                                f"zip member {info.filename} has {len(errs)} Excel formula error(s): {', '.join(errs[:8])}"
                            )
                        if phs:
                            finding.errors.append(
                                f"zip member {info.filename} has {len(phs)} unresolved placeholder(s): {', '.join(phs[:6])}"
                            )
                    except ImportError:
                        pass
                    except Exception as exc:
                        finding.errors.append(f"zip member {info.filename} failed xlsx parse: {exc}")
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
                elif mext == ".pdf":
                    head = zf.read(info.filename)[:5]
                    if head != b"%PDF-":
                        finding.errors.append(f"zip member {info.filename} missing %PDF- header")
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
                    try:
                        json.loads(zf.read(info.filename).decode("utf-8"))
                    except Exception as exc:
                        finding.errors.append(f"zip member {info.filename} invalid JSON: {exc}")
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
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            finding.errors.append(
                f"isolated scratch execution failed (rc={proc.returncode}): {err_tail} — "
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


def audit_local_file(path: str | pathlib.Path) -> ArtifactFinding:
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

    ext = p.suffix.lower()
    if ext == ".zip":
        _check_zip(p, finding)
    elif ext == ".xlsx":
        _check_xlsx(p, finding)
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
        try:
            json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            finding.errors.append(f"invalid JSON: {exc}")

    finding.ok = len(finding.errors) == 0
    return finding


def audit_local_deliverables(
    paths: list[str] | tuple[str, ...],
) -> AuditReport:
    """Audits a list of local deliverable file paths."""
    findings = [audit_local_file(p) for p in paths]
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
                        xlsx_sheets.append({"path": fp, "sheets": names[:25]})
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

print(json.dumps({
    "workdir": wd,
    "file_count": len(files),
    "files": files[:180],
    "eml_ledger": [{"path": e["path"], "date": e["date"], "from": e["from"], "subject": e["subject"]} for e in eml_ledger],
    "xlsx_sheets": xlsx_sheets,
    "dxf_index": dxf_index,
    "python_packages": avail,
}, ensure_ascii=False))
""".strip()
    return f"PLE_WORKDIR={json.dumps(workdir)} python3 -c {json.dumps(py_code)}"


def build_container_audit_script(paths: tuple[str, ...] | list[str]) -> str:
    """Returns a self-contained container-side Python audit command (with deep inside-ZIP, uncached-formula, DOCX XML & isolated .py scratch checks)."""
    py_code = r"""
import csv, io, json, math, os, pathlib, py_compile, re, shutil, subprocess, sys, tempfile, xml.etree.ElementTree as ET, zipfile

paths = json.loads(os.environ["PLE_AUDIT_PATHS"])
ERR_TOKS = {"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!"}
PH_RE = re.compile(r"^\s*(tbd|tba|todo|xxx+|\?\?\+)\s*$", re.I)
INLINE_PH_RE = re.compile(r"(?:\[\s*(?:tbd|tba|todo|xxx+|insert\b[^\]]{0,40})\s*\]|<<\s*(?:tbd|tba|todo|insert\b[^>]{0,40})\s*>>|\{\{\s*[A-Za-z0-9_.-]{2,40}\s*\}\})", re.I)
NONFIN_RE = re.compile(r"^\s*(?:nan|[+-]?inf(?:inity)?)\s*$", re.I)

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

def audit_csv_bytes(raw_bytes, label, errors):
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

def audit_xlsx_bytes(raw_bytes, label, errors):
    try:
        import openpyxl
        wb_v = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        wb_f = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False)
        errs, uncached, phs, nonfin = [], [], [], []
        non_empty = 0
        for sn in wb_v.sheetnames:
            ws_v, ws_f = wb_v[sn], wb_f[sn]
            for r_i, row in enumerate(ws_v.iter_rows(values_only=False), start=1):
                for c_i, c in enumerate(row, start=1):
                    v = c.value
                    rv = ws_f.cell(r_i, c_i).value
                    if v is not None and v != "":
                        non_empty += 1
                    elif isinstance(rv, str) and rv.startswith("="):
                        uncached.append(f"{sn}!{c.coordinate}")
                    if isinstance(v, float) and not math.isfinite(v):
                        nonfin.append(f"{sn}!{c.coordinate}={v}")
                    elif isinstance(v, str):
                        sv = v.strip()
                        if sv in ERR_TOKS:
                            errs.append(f"{sn}!{c.coordinate}={sv}")
                        elif NONFIN_RE.match(sv):
                            nonfin.append(f"{sn}!{c.coordinate}={sv}")
                        elif PH_RE.match(sv):
                            phs.append(f"{sn}!{c.coordinate}={sv}")
        if non_empty == 0:
            errors.append(f"{label}: 0 non-empty cached cells")
        if uncached:
            errors.append(f"{label}: {len(uncached)} uncached formula(s) read None under data_only=True ({', '.join(uncached[:6])}); write values or recalc via LibreOffice")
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
            if "word/document.xml" not in dzf.namelist():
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
            tables = list(root.iter(f"{w_ns}tbl"))
            if not paras and not tables:
                errors.append(f"{label}: 0 non-empty paragraphs or tables")
            if phs:
                errors.append(f"{label}: {len(phs)} unresolved placeholder(s): {', '.join(phs[:6])}")
    except Exception as exc:
        errors.append(f"{label}: docx XML error {exc}")

def _fmt_ifc_stmts(stmts, max_rules=6, max_chars=300):
    grouped = {}
    for s in stmts:
        raw = str(s.get("message", s)) if isinstance(s, dict) else str(s)
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not (set(ln.strip()) <= {"^", "~", "-"})]
        inst, rest = "", []
        for ln in lines:
            if ln == "On instance:":
                continue
            if ln.startswith("#") and not inst:
                inst = ln[:100]
            else:
                rest.append(ln)
        reason = " | ".join(rest) if rest else raw.strip()
        key = re.sub(r"#\d+", "#N", re.sub(r"'[^']*'", "'...'", reason))[:120]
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
                if parent is not None and parent.is_a("IfcBuilding"):
                    st_cnt = sum(1 for ch in (getattr(rel, "RelatedObjects", None) or ()) if ch.is_a("IfcBuildingStorey"))
                    if st_cnt:
                        storey_counts[parent.id()] = storey_counts.get(parent.id(), 0) + st_cnt
            def _pk(pr):
                rk = 0 if pr.is_a("IfcBuilding") else (1 if pr.is_a("IfcBuildingStorey") else (2 if pr.is_a("IfcSpace") else 3))
                return (rk, str(getattr(pr, "Name", "") or ""), int(pr.id()))
            body_prods = sorted((pr for pr in prods if _has_3d_body(pr)), key=_pk)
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
                for pr in body_prods[:40]:
                    pname = str(getattr(pr, "Name", "") or f"#{pr.id()}")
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
                                if faces and len(faces) <= 9000:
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
                            "type": pr.is_a(), "name": pname,
                            "bbox": [round(x0, 3), round(y0, 3), round(z0, 3), round(x1, 3), round(y1, 3), round(z1, 3)],
                            "dx": round(dx, 3), "dy": round(dy, 3), "dz": round(dz, 3),
                            "area_m2": round(area_m2, 3), "bbox_area_m2": round(bbox_a, 3),
                            "storeys": storey_counts.get(pr.id(), 0),
                        })
                        pmap.append(fpoly)
                    except Exception as gexc:
                        gerrs.append(f"{pr.is_a()}({pname}): {str(gexc)[:110]}")
                if sitems:
                    sx0 = min(it["bbox"][0] for it in sitems); sy0 = min(it["bbox"][1] for it in sitems); sz0 = min(it["bbox"][2] for it in sitems)
                    sx1 = max(it["bbox"][3] for it in sitems); sy1 = max(it["bbox"][4] for it in sitems); sz1 = max(it["bbox"][5] for it in sitems)
                    b_idxs = [i for i, it in enumerate(sitems) if it["type"] == "IfcBuilding"]
                    b_mode = len(b_idxs) >= 2
                    p_idxs = b_idxs if b_mode else (list(range(len(sitems))) if len(sitems) <= 30 else [])
                    ovs, cls = [], []
                    for ii in range(len(p_idxs)):
                        ia = p_idxs[ii]; a = sitems[ia]; ba = a["bbox"]; pa = pmap[ia]
                        for jj in range(ii + 1, len(p_idxs)):
                            ib = p_idxs[jj]; b = sitems[ib]; bb = b["bbox"]; pb = pmap[ib]
                            if not b_mode and (min(ba[5], bb[5]) - max(ba[2], bb[2])) <= 0.005:
                                continue
                            bx_o = max(0.0, min(ba[3], bb[3]) - max(ba[0], bb[0]))
                            by_o = max(0.0, min(ba[4], bb[4]) - max(ba[1], bb[1]))
                            ia_val, d_val = 0.0, None
                            if pa is not None and pb is not None:
                                try:
                                    if bx_o > 0.0 and by_o > 0.0:
                                        ia_val = float(pa.intersection(pb).area)
                                    if b_mode:
                                        d_val = float(pa.distance(pb))
                                except Exception:
                                    ia_val = bx_o * by_o
                            else:
                                ia_val = bx_o * by_o
                                if b_mode:
                                    d_val = math.hypot(max(0.0, max(ba[0] - bb[3], bb[0] - ba[3])), max(0.0, max(ba[1] - bb[4], bb[1] - ba[4])))
                            if ia_val > (0.05 if b_mode else 1e-4):
                                ovs.append({"a": a["name"], "b": b["name"], "area_m2": round(ia_val, 3)})
                            elif b_mode and d_val is not None:
                                cls.append({"a": a["name"], "b": b["name"], "clearance_m": round(d_val, 3)})
                    ovs.sort(key=lambda o: -o["area_m2"])
                    cls.sort(key=lambda c: c["clearance_m"])
                    if warnings is not None:
                        for ov in ovs[:6]:
                            warnings.append(f"{label}: ifc spatial overlap between '{ov['a']}' and '{ov['b']}' (2D overlap={ov['area_m2']:.2f} m2)")
                    if details is not None:
                        details["ifc_spatial"] = {
                            "unit_scale_m": unit_scale_m, "product_count": len(body_prods),
                            "scene_bbox": [round(sx0, 3), round(sy0, 3), round(sz0, 3), round(sx1, 3), round(sy1, 3), round(sz1, 3)],
                            "scene_extent_m": round(max(sx1 - sx0, sy1 - sy0), 3),
                            "products": sitems, "overlaps": ovs[:10], "closest_pairs": cls[:6],
                        }
                if gerrs:
                    errors.append(f"{label}: ifc 3D geometry tessellation failed on {len(gerrs)}/{min(len(body_prods), 40)} Body product(s): {'; '.join(gerrs[:4])}")
        except ImportError:
            pass
    except ImportError:
        pass
    except Exception as exc:
        errors.append(f"{label}: ifc error {exc}")

def audit_dxf_file(fp, label, errors, details=None):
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
        phs, nonfin = [], 0
        for ent in msp:
            dxft = ent.dxftype()
            if dxft in ("TEXT", "MTEXT"):
                txt = (ent.dxf.text if dxft == "TEXT" else ent.plain_text()).strip()
                if txt and PH_RE.match(txt):
                    phs.append(txt)
            for attr in ("start", "end", "center", "insert"):
                if ent.dxf.hasattr(attr):
                    pt = ent.dxf.get(attr)
                    if any(isinstance(c, float) and not math.isfinite(c) for c in pt):
                        nonfin += 1
                        break
        if nonfin:
            errors.append(f"{label}: dxf has {nonfin} entity/entities with NaN/Inf coordinates")
        if phs:
            errors.append(f"{label}: dxf has unresolved placeholders {', '.join(phs[:5])}")
    except ImportError:
        txt = pathlib.Path(fp).read_text(encoding="utf-8", errors="replace")
        if "EOF" not in txt or "SECTION" not in txt:
            errors.append(f"{label}: dxf missing SECTION/EOF")
    except Exception as exc:
        errors.append(f"{label}: dxf error {exc}")

out = []
for raw in paths:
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
                                audit_xlsx_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"])
                            elif mext == ".docx":
                                audit_docx_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"])
                            elif mext == ".dxf":
                                with tempfile.TemporaryDirectory() as td:
                                    fp = pathlib.Path(td) / "m.dxf"
                                    fp.write_bytes(zf.read(info.filename))
                                    audit_dxf_file(fp, f"zip:{info.filename}", item["errors"])
                            elif mext == ".ifc":
                                with tempfile.TemporaryDirectory() as td:
                                    fp = pathlib.Path(td) / "m.ifc"
                                    fp.write_bytes(zf.read(info.filename))
                                    audit_ifc_file(fp, f"zip:{info.filename}", item["errors"], item["details"], item["warnings"])
                            elif mext == ".csv":
                                audit_csv_bytes(zf.read(info.filename), f"zip:{info.filename}", item["errors"])
                            elif mext == ".pdf":
                                if zf.read(info.filename)[:5] != b"%PDF-":
                                    item["errors"].append(f"zip member {info.filename} invalid pdf header")
                            elif mext == ".json":
                                json.loads(zf.read(info.filename).decode("utf-8"))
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
                                err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
                                item["errors"].append(f"isolated scratch execution failed (rc={proc.returncode}): {err_tail}")
                            elif uses_argv1 and (not tout.is_file() or tout.stat().st_size == 0):
                                item["errors"].append(f"script references sys.argv[1] but wrote no non-empty file to {oname}")
                            elif tout.is_file() and tout.stat().st_size > 0:
                                item["details"]["scratch_output_bytes"] = tout.stat().st_size
                                if oname.endswith(".ifc"):
                                    audit_ifc_file(tout, f"generated:{oname}", item["errors"], item["details"], item["warnings"])
                                elif oname.endswith(".dxf"):
                                    audit_dxf_file(tout, f"generated:{oname}", item["errors"], item["details"])
                                elif oname.endswith(".xlsx"):
                                    audit_xlsx_bytes(tout.read_bytes(), f"generated:{oname}", item["errors"])
                                elif oname.endswith(".json"):
                                    json.loads(tout.read_text(encoding="utf-8"))
                elif ext == ".json":
                    json.loads(p.read_text(encoding="utf-8"))
                elif ext == ".ifc":
                    audit_ifc_file(p, p.name, item["errors"], item["details"], item["warnings"])
                elif ext == ".dxf":
                    audit_dxf_file(p, p.name, item["errors"], item["details"])
                elif ext == ".csv":
                    audit_csv_bytes(p.read_bytes(), p.name, item["errors"])
                elif ext == ".xlsx":
                    audit_xlsx_bytes(p.read_bytes(), p.name, item["errors"])
                elif ext == ".docx":
                    audit_docx_bytes(p.read_bytes(), p.name, item["errors"])
                elif ext == ".pdf":
                    if not p.read_bytes()[:5] == b"%PDF-":
                        item["errors"].append("missing %PDF- header")
            except Exception as exc:
                item["errors"].append(f"{type(exc).__name__}: {exc}")
    item["ok"] = len(item["errors"]) == 0
    out.append(item)
print(json.dumps({"passed": all(x["ok"] for x in out), "findings": out}))
""".strip()
    return f"PLE_AUDIT_PATHS={json.dumps(json.dumps(list(paths)))} python3 -c {json.dumps(py_code)}"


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
