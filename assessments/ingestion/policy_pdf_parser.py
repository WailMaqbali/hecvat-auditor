# assessments/ingestion/policy_pdf_parser.py
"""
Structure-aware PDF parser for Murdoch policy documents (Phase 3.1/3.2).

Splits a policy PDF into one ParsedUnit per numbered clause (e.g. "2.7",
"1.1.3") rather than by fixed character count, per the Phase 3 brief.

Validated against the three real Murdoch policy PDFs during development:
  - IT Conditions of Use Policy   -> 24 clauses
  - ICT Security Standard         -> 115 clauses
  - ICT Security Policy           -> 44 clauses (uses trailing-dot numbering,
                                     e.g. "2.1." — the other two don't)

Known limitations (acceptable for a first pass; revisit if they bite):
  - Text appearing before the first numbered clause in a section (short
    intro sentences) is not captured as its own unit.
  - Lettered sub-items ((a), (b), (c)) are folded into their parent clause's
    text rather than split into separate units, since these documents don't
    reference them independently (e.g. no "2.7(a)" cross-references).
  - Tables embedded mid-document (e.g. "Table 1 Software management
    systems") get pulled into whichever clause precedes them as plain text,
    since PyMuPDF's default text mode doesn't distinguish table structure.
"""
from __future__ import annotations

import re

import fitz  # PyMuPDF

from .base import ParsedDocument, ParsedUnit

# Section headers, e.g. "1. MALICIOUS SOFTWARE" or "2. IT Security Requirements".
# Requires a capital letter immediately after the number+dot+space so it
# doesn't accidentally swallow a clause like "1.1 Any person...".
_SECTION_RE = re.compile(r"^(\d{1,2})\.\s+([A-Z].*)$")

# Some PDFs render a clause or section number and its text as two separate
# lines — observed via PyMuPDF, not pypdf — likely because the number and
# the text sit in different font runs in the source PDF. This matches a
# line containing ONLY a number (optionally with a trailing dot), whether
# it's a single-level section marker ("1.") or a multi-level clause
# reference ("1.1", "1.1.1", "12.1.7"). The next non-empty line becomes
# that marker's content.
_BARE_NUM_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,4})\.?$")

# Numbered clauses, 2 to 5 levels deep: "1.1", "1.1.1", "10.5.7".
# Trailing dot is optional — the ICT Security Policy uses "2.1." style,
# the other two Murdoch policies use "2.1" with no trailing dot.
_CLAUSE_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){1,4})\.?\s+(.+)$")

# Repeated header/footer boilerplate to strip — extend this set if a new
# policy document introduces a different running header/footer.
_SKIP_RE = re.compile(
    r"^(Page\s+\d+(\s+of\s+\d+)?|Murdoch University( Standard| Policy)?)$",
    re.IGNORECASE,
)


def _extract_lines(path: str) -> list[str]:
    """Pull text from every page, one logical line per list entry."""
    lines: list[str] = []
    with fitz.open(path) as doc:
        for page in doc:
            text = page.get_text("text") or ""
            for raw_line in text.split("\n"):
                line = raw_line.strip()
                if line:
                    lines.append(line)
    return lines


def parse_policy_pdf(path: str, document_title: str) -> ParsedDocument:
    """Parse a Murdoch policy PDF into one ParsedUnit per numbered clause.

    `document_title` should match the policy's own title as it appears in
    running headers/footers (e.g. "IT Conditions of Use Policy"), so those
    repeated lines get filtered out rather than polluting clause text.
    """
    lines = _extract_lines(path)

    units: list[ParsedUnit] = []
    warnings: list[str] = []

    current_section = ""
    current_ref: str | None = None
    current_text: list[str] = []
    # None, or the kind of bare marker line we just saw ("section"/"clause"),
    # paired with its captured number — set when a line contains only a
    # number, cleared once the following line has been consumed as content.
    pending_kind: str | None = None
    pending_num: str | None = None

    def flush() -> None:
        if current_ref is not None:
            units.append(
                ParsedUnit(
                    reference=current_ref,
                    section=current_section,
                    text=" ".join(current_text).strip(),
                )
            )

    for line in lines:
        if not line or line == document_title or _SKIP_RE.match(line):
            continue

        # Previous line was a bare marker — this line is its content.
        if pending_kind == "section":
            flush()
            current_ref = None
            current_text = []
            current_section = f"{pending_num}. {line}"
            pending_kind = pending_num = None
            continue
        if pending_kind == "clause":
            flush()
            current_ref = pending_num
            current_text = [line]
            pending_kind = pending_num = None
            continue

        clause_match = _CLAUSE_RE.match(line)
        section_match = _SECTION_RE.match(line) if not clause_match else None

        if clause_match:
            flush()
            current_ref = clause_match.group(1)
            current_text = [clause_match.group(2)]
        elif section_match:
            flush()
            current_ref = None
            current_text = []
            current_section = f"{section_match.group(1)}. {section_match.group(2)}"
        else:
            bare_match = _BARE_NUM_RE.match(line)
            if bare_match:
                num = bare_match.group(1)
                pending_kind = "clause" if "." in num else "section"
                pending_num = num
                continue
            if current_ref is not None:
                current_text.append(line)
            # else: preamble before the first numbered clause in a section —
            # dropped for now (see module docstring).
    flush()

    if not units:
        warnings.append(
            "No numbered clauses detected — check the document's numbering "
            "style against _CLAUSE_RE/_SECTION_RE."
        )

    return ParsedDocument(
        source_path=path,
        document_title=document_title,
        units=units,
        warnings=warnings,
    )
