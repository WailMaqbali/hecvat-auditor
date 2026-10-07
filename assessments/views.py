import io

from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from docx import Document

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
    # prefetch avoids extra queries per risk row (source-question links + confidence score)
    risks = Risk.objects.filter(assessment=assessment).prefetch_related(
        "source_verdicts__question", "source_verdicts__clarifying_questions"
    )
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


def export_clarifying_questions(request, assessment_id):
    """Download all OPEN clarifying questions as a Word doc to send to the vendor."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    open_qs = ClarifyingQuestion.objects.filter(
        assessment=assessment, status="open"
    ).select_related("triggered_by_verdict__question")

    doc = Document()
    doc.add_heading(f"Clarifying Questions: {assessment.vendor.name}", level=1)
    doc.add_paragraph(
        "Our assessment could not be completed for the items below because the evidence "
        "provided was missing, unclear or insufficient. Please answer each question in the "
        "response box provided."
    )

    for i, cq in enumerate(open_qs, 1):
        v = cq.triggered_by_verdict  # can be None (SET_NULL on delete)
        ref = f" ({v.question.question_id})" if v else ""
        doc.add_heading(f"Question {i}{ref}", level=2)

        if v:  # show the original HECVAT question for context
            p = doc.add_paragraph()
            p.add_run("HECVAT question: ").bold = True
            p.add_run(v.question.question_text)

        p = doc.add_paragraph()
        p.add_run("Our question: ").bold = True
        p.add_run(cq.question_text)

        # empty bordered box for the vendor to type into
        table = doc.add_table(rows=1, cols=1)
        table.style = "Table Grid"
        table.rows[0].cells[0].text = "Vendor response:\n\n\n"

    buf = io.BytesIO()
    doc.save(buf)
    response = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="clarifying_questions_{assessment.pk}.docx"'
    return response