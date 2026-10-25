# assessments/orchestration.py
"""
Full-assessment orchestration — loops the single-question pipeline
(pipeline.run_verdict_pipeline) across every in-scope HECVATQuestion for
one Assessment, branching into gap handling per question as it goes.

Idempotent: a question already verdicted for this assessment is skipped,
so a partial or repeated run doesn't duplicate Verdict/Risk rows or waste
LLM calls re-processing work already done.

Out-of-scope questions (informational "Not Scored" fields, US-only HIPAA)
are skipped entirely — see gaps.in_scope_questions — which also saves LLM
time on a full 332-question run.

Deliberately NOT wrapped in a Celery task here — tasks.run_assessment_task
wraps this same function; it does not change what this function does.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from assessments.models import Assessment, HECVATQuestion, Risk, Verdict
from assessments.pipeline import run_verdict_pipeline
from assessments.gaps import identify_needs_clarification, identify_ready_for_risk, in_scope_questions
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
    """Run the full pipeline for every not-yet-processed, in-scope question in this assessment."""
    summary = AssessmentRunSummary()

    already_done_ids = Verdict.objects.filter(assessment=assessment).values_list("question_id", flat=True)
    scope = in_scope_questions(HECVATQuestion.objects.all())
    questions = scope.exclude(pk__in=already_done_ids)

    summary.total_questions = scope.count()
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
                # guard against duplicates (e.g. after a manual backfill): one risk per verdict
                if not Risk.objects.filter(source_verdicts=verdict).exists():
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