# assessments/evidence_upload.py
"""
Ingest an uploaded completed-HECVAT workbook (.xlsx) as evidence for one
Assessment: parse -> persist EvidenceChunk rows -> embed them.

Chains the existing pieces (hecvat_response_parser, persist_evidence) with the
embedding model from retrieval.py, so an analyst can do all of it from the
dashboard instead of the Django shell. Safe to re-run for the same file:
earlier chunks from that source_document are replaced, not duplicated.
"""
from __future__ import annotations

from django.db import transaction

from assessments.ingestion.hecvat_response_parser import parse_hecvat_xlsx
from assessments.ingestion.persist_evidence import persist_evidence_chunks
from assessments.models import Assessment, EvidenceChunk
from assessments.retrieval import _get_model  # same embedding model (and device setting) used at query time


def ingest_hecvat_workbook(assessment: Assessment, path: str, source_name: str) -> tuple[int, list[str]]:
    """Returns (chunks_created, parser_warnings). Raises ValueError if nothing could be parsed."""
    doc = parse_hecvat_xlsx(path)
    if not doc.units:
        raise ValueError("; ".join(doc.warnings) or "No question rows found in this workbook.")

    with transaction.atomic():
        EvidenceChunk.objects.filter(assessment=assessment, source_document=source_name).delete()
        persist_evidence_chunks(doc, assessment, source_name)

    # Embed what we just created. NOTE: if generate_embeddings.py builds its text differently
    # (e.g. adds a prefix), mirror that here so stored and query vectors stay comparable.
    chunks = list(
        EvidenceChunk.objects.filter(assessment=assessment, source_document=source_name, embedding__isnull=True)
    )
    vectors = _get_model().encode([c.text for c in chunks], batch_size=32, show_progress_bar=False)
    for chunk, vec in zip(chunks, vectors):
        chunk.embedding = vec.tolist()
    EvidenceChunk.objects.bulk_update(chunks, ["embedding"], batch_size=100)
    return len(chunks), doc.warnings