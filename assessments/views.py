from django.http import JsonResponse
from django.shortcuts import get_object_or_404

from assessments.models import Assessment, Verdict
from assessments.tasks import run_assessment_task


def trigger_assessment(request, assessment_id):
    """Queue a full assessment run as a background Celery job."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    result = run_assessment_task.delay(assessment.pk)
    return JsonResponse({
        "task_id": result.id,
        "assessment_id": assessment.pk,
        "status": "queued",
    })


def assessment_status(request, assessment_id):
    """Report how many questions have been processed for this assessment so far."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    verdict_count = Verdict.objects.filter(assessment=assessment).count()
    return JsonResponse({
        "assessment_id": assessment.pk,
        "verdicts_created": verdict_count,
    })
