# assessments/pipeline.py
"""
Runs both checks (HECVAT compliance + Murdoch-policy alignment) for one
question and persists a single, fully-populated Verdict row.

Exists because generate_verdict() and check_policy_alignment() deliberately
don't save anything themselves — each needed to be testable in isolation
first. This is the first place that actually writes a complete Verdict to
the database, combining both.
"""
from __future__ import annotations

from assessments.models import Assessment, HECVATQuestion, Verdict
from assessments.policy_alignment import check_policy_alignment
from assessments.verdict import generate_verdict


def run_verdict_pipeline(question: HECVATQuestion, assessment: Assessment) -> Verdict:
    """Generate and persist one complete Verdict: compliance + policy alignment."""
    compliance, cited_chunk = generate_verdict(question, assessment)

    verdict = Verdict.objects.create(
        assessment=assessment,
        question=question,
        compliance_status=compliance.compliance_status,
        confidence=compliance.confidence,
        justification=compliance.justification,
        cited_chunk=cited_chunk,
    )

    alignment, cited_requirement = check_policy_alignment(verdict, assessment)
    verdict.policy_alignment = alignment.alignment
    verdict.policy_alignment_confidence = alignment.confidence
    verdict.policy_alignment_justification = alignment.justification
    verdict.cited_requirement = cited_requirement
    verdict.save()

    return verdict
