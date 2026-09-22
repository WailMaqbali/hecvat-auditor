from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render, redirect

from assessments.models import Assessment, Verdict, Risk, ClarifyingQuestion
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


def assessment_list(request):
    """Show all assessments with a link into each one's results."""
    assessments = Assessment.objects.all()
    return render(request, "assessments/list.html", {"assessments": assessments})


def assessment_detail(request, assessment_id):
    """Show one assessment's full results: verdicts, risks, and clarifying questions."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    verdicts = Verdict.objects.filter(assessment=assessment).select_related("question")
    risks = Risk.objects.filter(assessment=assessment)
    clarifying_questions = ClarifyingQuestion.objects.filter(assessment=assessment)
    return render(request, "assessments/detail.html", {
        "assessment": assessment,
        "verdicts": verdicts,
        "risks": risks,
        "clarifying_questions": clarifying_questions,
        "total_verdicts": verdicts.count(),
        "compliant_count": verdicts.filter(compliance_status="compliant").count(),
        "gap_count": verdicts.filter(compliance_status__in=["non_compliant", "qualitative"]).count(),
    })


def answer_clarifying_question(request, cq_id):
    """Save a vendor's answer to an open clarifying question."""
    cq = get_object_or_404(ClarifyingQuestion, pk=cq_id)
    if request.method == "POST":
        cq.user_answer = request.POST.get("answer", "").strip()
        if cq.user_answer:
            cq.status = "answered"
            cq.save()
    return redirect("assessment_detail", assessment_id=cq.assessment.pk)