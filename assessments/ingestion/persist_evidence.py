# assessments/ingestion/persist_evidence.py
"""
Phase 3.4 — persist parsed vendor HECVAT answers into EvidenceChunk rows.

Takes the output of parse_hecvat_xlsx() (a ParsedDocument) and writes one
EvidenceChunk per ParsedUnit, tied to a given Assessment. Embedding is left
null here — that's Phase 4's job, not this one's (EvidenceChunk.embedding
is nullable as of migration 0009).
"""
from __future__ import annotations

from assessments.models import Assessment, EvidenceChunk

from .base import ParsedDocument


def persist_evidence_chunks(
    doc: ParsedDocument, assessment: Assessment, source_document: str
) -> int:
    """Create EvidenceChunk rows from a ParsedDocument.

    Unlike InstitutionRequirement, EvidenceChunk has no natural uniqueness
    constraint to key an update_or_create on (multiple assessments can cite
    the same clause reference, and a single vendor document might legitimately
    contain repeated content). So this always creates fresh rows rather than
    updating existing ones — if you need to re-run this after a parser fix,
    delete the previous batch first (e.g. by source_document) rather than
    re-running blindly, or you'll get duplicates.

    `source_document` should identify the file this evidence came from
    (e.g. "HECVAT-Lite: Indiana University.xlsx") — stored on every row so
    it's traceable later, matching the EvidenceChunk.source_document field.

    Returns the number of rows created.
    """
    chunks = [
        EvidenceChunk(
            assessment=assessment,
            source_document=source_document,
            text=f"[{unit.reference}] {unit.section}\n{unit.text}".strip(),
        )
        for unit in doc.units
    ]
    EvidenceChunk.objects.bulk_create(chunks)
    return len(chunks)
