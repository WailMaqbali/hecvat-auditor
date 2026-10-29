from celery import shared_task
from django.utils import timezone

from assessments.models import Assessment
from assessments.orchestration import run_full_assessment


@shared_task
def run_assessment_task(assessment_id: int):
    assessment = Assessment.objects.get(pk=assessment_id)

    # Bug found via full-scale testing: this task never touched
    # Assessment.status at all — it stayed "pending" throughout a run,
    # even once hundreds of real Verdict/Risk/ClarifyingQuestion rows had
    # genuinely been created. Set it explicitly at start and end so the
    # dashboard (and anyone polling the DB directly) can actually tell
    # whether a run is in progress, finished, or never started.
    assessment.status = "running"
    assessment.save(update_fields=["status"])

    try:
        summary = run_full_assessment(assessment)
    except Exception:
        assessment.status = "failed"
        assessment.save(update_fields=["status"])
        raise

    assessment.status = "complete"
    assessment.completed_at = timezone.now()
    assessment.save(update_fields=["status", "completed_at"])

    return {
        "total_questions": summary.total_questions,
        "already_done": summary.already_done,
        "verdicts_created": summary.verdicts_created,
        "clarifying_questions_generated": summary.clarifying_questions_generated,
        "risks_drafted": summary.risks_drafted,
        "errors": [(qid, str(e)) for qid, e in summary.errors],
    }


@shared_task
def ingest_evidence_task(assessment_id: int, file_path: str, source_name: str):
    """Parse an uploaded completed-HECVAT workbook, store it as evidence and embed it."""
    from assessments.evidence_upload import ingest_hecvat_workbook  # local import keeps worker start-up light

    assessment = Assessment.objects.get(pk=assessment_id)
    chunks, warnings = ingest_hecvat_workbook(assessment, file_path, source_name)
    return {"chunks": chunks, "warnings": warnings}


@shared_task
def process_answer_task(cq_id: int):
    """Judge a vendor's clarifying answer, then resolve the gap or draft a risk."""
    from assessments.answer_review import process_answer  # local import keeps worker start-up light

    return process_answer(cq_id)