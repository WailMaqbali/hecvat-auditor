# assessments/ingestion/persist.py
"""
Phase 3.4 — persist parsed policy clauses into InstitutionRequirement rows.

Takes the output of parse_policy_pdf() (a ParsedDocument) and writes one
InstitutionRequirement per ParsedUnit, tied to a given InstitutionPolicy.
Embedding is left null here — that's Phase 4's job, not this one's.
"""
from __future__ import annotations

from assessments.models import InstitutionPolicy, InstitutionRequirement

from .base import ParsedDocument


def persist_parsed_document(
    doc: ParsedDocument, policy: InstitutionPolicy
) -> tuple[int, int]:
    """Create/update InstitutionRequirement rows from a ParsedDocument.

    Idempotency key is (policy, clause_reference) — re-running this against
    the same policy updates existing rows' text/section rather than
    duplicating them, so it's safe to re-run after a parser fix (as we did
    twice already) without needing to clear the table first.

    Returns (created_count, updated_count).
    """
    created = 0
    updated = 0

    for unit in doc.units:
        obj, was_created = InstitutionRequirement.objects.update_or_create(
            policy=policy,
            clause_reference=unit.reference,
            defaults={
                "section": unit.section,
                "requirement_text": unit.text,
            },
        )
        created += 1 if was_created else 0
        updated += 0 if was_created else 1

    return created, updated
