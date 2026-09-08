# assessments/ingestion/base.py
"""
Common ingestion interface for Phase 3 (Parsing & Ingestion).

Every parser — PDF, DOCX, XLSX/HECVAT workbook — returns a ParsedDocument
built from these shared types, so downstream code (chunking review,
persistence into EvidenceChunk / InstitutionRequirement, and eventually
Phase 4 embedding) doesn't need to know which parser produced the data.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ParsedUnit(BaseModel):
    """One chunk-sized piece of a parsed document.

    For policy documents this is one numbered clause (e.g. "2.7").
    For a completed HECVAT workbook, a future XLSX parser would emit one
    ParsedUnit per question ID (e.g. "DOCU-01") instead — same shape,
    different `reference`.
    """

    reference: str = Field(
        ..., description='Clause number ("2.7") or question ID ("DOCU-01").'
    )
    section: str = Field(
        default="", description='Enclosing section/heading, e.g. "2. IT Security Requirements".'
    )
    text: str = Field(..., description="The unit's full text content.")

    # Where this unit came from, for traceability back to the source file.
    page_number: int | None = Field(
        default=None, description="1-indexed page this unit starts on, if known."
    )


class ParsedDocument(BaseModel):
    """The full output of parsing one source file."""

    source_path: str
    document_title: str
    units: list[ParsedUnit] = Field(default_factory=list)

    # Populated by the parser if it encounters something it couldn't confidently
    # split (e.g. a table embedded mid-clause) — surfaced for manual review
    # rather than silently dropped.
    warnings: list[str] = Field(default_factory=list)
