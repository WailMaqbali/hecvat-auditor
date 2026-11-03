# assessments/ingestion/hecvat_response_parser.py
"""
Parser for completed vendor HECVAT workbooks (Phase 3, vendor evidence side).

Adapts to both HECVAT-Lite and HECVAT-Full submission formats, producing
the same ParsedDocument/ParsedUnit shape regardless of which one it sees,
so downstream persistence code doesn't need to know or care which format
a given vendor used.

Format detection is by sheet name:
  - Lite: a single "HECVAT - Lite | Vendor Response" sheet holding every
    category stacked in one place.
  - Full (single-sheet): a single "HECVAT - Full | Vendor Response" sheet,
    same stacked layout as Lite. Seen in newer vendor submissions; read the
    same way as Lite (ID, question, answer, additional info in columns A-D).
  - Full (per-module): questions spread across separate per-module sheets
    (START HERE, Organization, Product, Infrastructure, IT Accessibility,
    Case-Specific, AI, Privacy), matching HECVATQuestion.MODULE_CHOICES plus
    the START HERE tab.

START HERE is read too: it holds the company questions (COMP-*) and the
"Required Questions" (REQU-*) whose answers decide which case-specific modules
apply (see assessments/gaps.py _CASE_TRIGGERS). Before it was added, COMP-*
answers were invisible to the pipeline and got asked of the vendor again.

Validated against:
  - HECVAT-Lite: a real completed submission (Indiana University / NSSE) ->
    94 units, 0 warnings, correct section attribution throughout.
  - HECVAT-Full: the BLANK template (Blank_HECVAT416.xlsx) -> 326 unique
    question rows across the module sheets, structurally correct (IDs,
    sections, dedup all check out against known question structure).
  - HECVAT-Full, real completed submissions: Coursedog (v4.16) and Accredible
    (v4.1.5) both parse and produce answers in columns C/D.
  - HECVAT-Full single-sheet layout ("HECVAT - Full | Vendor Response"):
    NOT yet validated against a real file — check the unit count and that
    answers appear after the first upload.

Known limitations:
  - Full-format GNRL-* (and other) questions repeat across multiple module
    sheets (e.g. START HERE, Organization and Product all ask for Solution
    Name). Only the first occurrence encountered is kept — later duplicates
    across sheets are silently dropped, on the assumption they're always
    identical boilerplate rather than sheet-specific answers. Revisit if that
    assumption turns out to be wrong for a real completed workbook.
  - Section labels in the source sheets sometimes have leading/trailing
    whitespace (" General Information") — stripped on read.
  - Noise rows at the end of Full module sheets (e.g. "Copyright © 2025
    EDUCAUSE", broken "#REF!" formula cells) are filtered by prefix match;
    extend NOISE_PREFIXES if a new workbook introduces a different one.
"""
from __future__ import annotations

import re

from openpyxl import load_workbook

from .base import ParsedDocument, ParsedUnit

_ID_RE = re.compile(r"^[A-Z]{2,6}-\d{1,3}$")
_MAX_SECTION_HEADER_LEN = 80

# Single-sheet layouts: Lite and the newer single-sheet Full.
_LITE_SHEET_PREFIXES = ("HECVAT - Lite", "HECVAT - Full")
# Matches both the newer "HECVAT - Lite | Vendor Response" (v3.x) and the
# older "HECVAT - Lite" (v1.x, seen in the BCSSE/HEISC template) — real
# HECVAT template versions have used both naming conventions for what is
# structurally the same single-sheet layout. Startswith match rather than
# an exact-string list, so a future minor naming variant using this same
# prefix doesn't silently fall through to "unrecognized format."
_FULL_MODULE_SHEETS = [
    "START HERE",  # company info + the "Required Questions" that decide which case-specific modules apply
    "Organization",
    "Product",
    "Infrastructure",
    "IT Accessibility",
    "Case-Specific",
    "AI",
    "Privacy",
]
_NOISE_PREFIXES = ("Copyright", "#REF!")


def _read_sheet_rows(ws) -> list[dict]:
    """Walk one sheet, return raw row dicts before text is combined."""
    rows: list[dict] = []
    current_section = ""

    for r in range(1, ws.max_row + 1):
        a = ws.cell(row=r, column=1).value
        b = ws.cell(row=r, column=2).value
        c = ws.cell(row=r, column=3).value  # Vendor Answer
        d = ws.cell(row=r, column=4).value  # Additional Information

        if a is None:
            continue
        a = str(a).strip()
        if not a or a.startswith(_NOISE_PREFIXES):
            continue

        is_id_row = bool(_ID_RE.match(a)) and b is not None
        if is_id_row:
            rows.append(
                {
                    "reference": a,
                    "section": current_section,
                    "question": str(b).strip(),
                    "answer": str(c).strip() if c is not None else "",
                    "additional": str(d).strip() if d is not None else "",
                }
            )
            continue

        if not _ID_RE.match(a) and b is None and len(a) <= _MAX_SECTION_HEADER_LEN:
            current_section = a

    return rows


def _rows_to_units(rows: list[dict]) -> list[ParsedUnit]:
    units = []
    for row in rows:
        parts = [row["question"]]
        if row["answer"]:
            parts.append(f"Vendor Answer: {row['answer']}")
        if row["additional"]:
            parts.append(f"Additional Information: {row['additional']}")
        units.append(
            ParsedUnit(
                reference=row["reference"],
                section=row["section"],
                text="\n".join(parts),
            )
        )
    return units


def parse_hecvat_xlsx(path: str) -> ParsedDocument:
    """Parse a completed HECVAT workbook (Lite or Full) into a ParsedDocument.

    Auto-detects format from sheet names present in the workbook. Raises no
    exception on an unrecognized format — returns an empty ParsedDocument
    with a warning instead, so a batch-processing caller can skip a bad file
    without crashing the whole run.
    """
    wb = load_workbook(path, data_only=True)
    sheet_names = set(wb.sheetnames)
    warnings: list[str] = []

    lite_sheet_name = next(
        (name for name in sheet_names if name.startswith(_LITE_SHEET_PREFIXES)), None
    )

    if lite_sheet_name:
        # Same single-sheet layout; only the label differs
        format_kind = "Lite" if lite_sheet_name.startswith("HECVAT - Lite") else "Full"
        raw_rows = _read_sheet_rows(wb[lite_sheet_name])

    elif any(name in sheet_names for name in _FULL_MODULE_SHEETS):
        format_kind = "Full"
        raw_rows = []
        seen_refs: set[str] = set()
        for sheet_name in _FULL_MODULE_SHEETS:
            if sheet_name not in sheet_names:
                continue
            for row in _read_sheet_rows(wb[sheet_name]):
                row["section"] = (
                    f"{sheet_name}: {row['section']}" if row["section"] else sheet_name
                )
                if row["reference"] in seen_refs:
                    continue  # duplicate across module sheets — keep first only
                seen_refs.add(row["reference"])
                raw_rows.append(row)

    else:
        return ParsedDocument(
            source_path=path,
            document_title="UNRECOGNIZED FORMAT",
            units=[],
            warnings=[
                f"No recognized HECVAT sheet found. Sheets present: {sorted(sheet_names)}"
            ],
        )

    vendor_name = ""
    for row in raw_rows:
        if row["question"].strip().lower() == "vendor name" and row["answer"]:
            vendor_name = row["answer"]
            break
    # Note: deliberately matched on question TEXT, not a hardcoded ID like
    # "GNRL-01" — that field number shifts between template versions (it's
    # GNRL-01 in the v3.x Lite template, GNRL-07 in the older v1.x/HEISC
    # one), but the question wording itself has stayed stable across both.

    units = _rows_to_units(raw_rows)
    if not units:
        warnings.append("No question rows detected.")

    document_title = (
        f"HECVAT-{format_kind}: {vendor_name}" if vendor_name else f"HECVAT-{format_kind}"
    )

    return ParsedDocument(
        source_path=path,
        document_title=document_title,
        units=units,
        warnings=warnings,
    )