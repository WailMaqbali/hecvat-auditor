# assessments/orchestration.py
"""
Full-assessment orchestration — loops the single-question pipeline
(pipeline.run_verdict_pipeline) across every HECVATQuestion for one
Assessment, branching into gap handling per question as it goes.

This is the natural first task of Phase 5, per the prior handoff's
Recommended Starting Point (§9) — every pipeline run before this was
triggered by hand, one question at a time, in a Django shell.

Idempotent: a question already verdicted for this assessment is skipped,
so a partial or repeated run doesn't duplicate Verdict/Risk rows or waste
LLM calls re-processing work already done.

Deliberately NOT wrapped in a Celery task here — this is the plain,
synchronous function to get right and tested first. Phase 5 wraps this
same function in a background task; it does not change what this
function does.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from assessments.models import Assessment, HECVATQuestion, Verdict
from assessments.pipeline import run_verdict_pipeline
from assessments.gaps import identify_needs_clarification, identify_ready_for_risk
from assessments.clarifying_questions import generate_clarifying_question
from assessments.risk_drafting import draft_risk


@dataclass
class AssessmentRunSummary:
    total_questions: int = 0
    already_done: int = 0
    verdicts_created: int = 0
    clarifying_questions_generated: int = 0
    risks_drafted: int = 0
    errors: list = field(default_factory=list)  # list of (question_id, exception) tuples


def run_full_assessment(assessment: Assessment) -> AssessmentRunSummary:
    """Run the full pipeline for every not-yet-processed question in this assessment."""
    summary = AssessmentRunSummary()

    already_done_ids = Verdict.objects.filter(assessment=assessment).values_list("question_id", flat=True)
    questions = HECVATQuestion.objects.exclude(pk__in=already_done_ids)

    summary.total_questions = HECVATQuestion.objects.count()
    summary.already_done = summary.total_questions - questions.count()

    for question in questions:
        try:
            verdict = run_verdict_pipeline(question, assessment)
            summary.verdicts_created += 1
        except Exception as e:
            summary.errors.append((question.question_id, e))
            continue  # one bad question shouldn't kill the whole run

        try:
            if identify_ready_for_risk(assessment).filter(pk=verdict.pk).exists():
                draft_risk(verdict)
                summary.risks_drafted += 1
            elif identify_needs_clarification(assessment).filter(pk=verdict.pk).exists():
                generate_clarifying_question(verdict)
                summary.clarifying_questions_generated += 1
            # else: not a gap at all (compliant/aligned/not_applicable/not_addressed) — nothing to do
        except Exception as e:
            summary.errors.append((f"{question.question_id} (post-verdict)", e))
            continue

    return summary