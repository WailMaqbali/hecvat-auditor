from celery import shared_task
from assessments.models import Assessment
from assessments.orchestration import run_full_assessment


@shared_task
def run_assessment_task(assessment_id: int):
    assessment = Assessment.objects.get(pk=assessment_id)
    summary = run_full_assessment(assessment)
    return {
        "total_questions": summary.total_questions,
        "already_done": summary.already_done,
        "verdicts_created": summary.verdicts_created,
        "clarifying_questions_generated": summary.clarifying_questions_generated,
        "risks_drafted": summary.risks_drafted,
        "errors": [(qid, str(e)) for qid, e in summary.errors],
    }