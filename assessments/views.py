import io
import logging
import os
import re
import tempfile
from collections import Counter

from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from assessments.gaps import scope_stats
from assessments.policy_upload import ingest_policy_pdf
from assessments.models import Assessment, ClarifyingQuestion, EvidenceChunk, InstitutionPolicy, Risk, Vendor, Verdict
from assessments.pptx_export import build_assessment_pptx
from assessments.tasks import ingest_evidence_task, process_answer_task, run_assessment_task

logger = logging.getLogger(__name__)

# Report styling: severity order + cell fill colours (match the dashboard badges)
RATING_ORDER = {"Very High": 0, "High": 1, "Medium": 2, "Minor": 3, "Low": 4}
RATING_FILL = {"Very High": "C8102E", "High": "E57373", "Medium": "FFD54F", "Minor": "81D4FA", "Low": "A5D6A7"}


def trigger_assessment(request, assessment_id):
    """Queue a full assessment run as a background Celery job."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    assessment.run_by = request.user  # who started the run
    assessment.run_at = timezone.now()
    assessment.save(update_fields=["run_by", "run_at"])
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
    """Show one assessment's full results: verdicts, risks, clarifying questions and evidence status."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    verdicts = Verdict.objects.filter(assessment=assessment).select_related("question")
    # prefetch avoids extra queries per risk row (source-question links + confidence score)
    risks = Risk.objects.filter(assessment=assessment).prefetch_related(
        "source_verdicts__question", "source_verdicts__clarifying_questions"
    )
    clarifying_questions = ClarifyingQuestion.objects.filter(assessment=assessment).select_related(
        "answered_by", "triggered_by_verdict"
    )
    evidence = EvidenceChunk.objects.filter(assessment=assessment)
    stats = scope_stats(verdicts)  # in-scope numbers, so they match the risks shown
    return render(request, "assessments/detail.html", {
        "assessment": assessment,
        "verdicts": verdicts,
        "risks": risks,
        "clarifying_questions": clarifying_questions,
        "total_verdicts": stats["questions"],
        "compliant_count": stats["compliant"],
        "gap_count": stats["gaps"],
        # evidence panel
        "evidence_count": evidence.count(),
        "evidence_pending": evidence.filter(embedding__isnull=True).count(),
        "evidence_files": list(evidence.values_list("source_document", flat=True).distinct()),
        "upload_flag": request.GET.get("upload", ""),
    })


def answer_clarifying_question(request, cq_id):
    """Save a vendor's answer to an open clarifying question, then queue the follow-up job."""
    cq = get_object_or_404(ClarifyingQuestion, pk=cq_id)
    if request.method == "POST":
        cq.user_answer = request.POST.get("answer", "").strip()
        if cq.user_answer:
            cq.status = "answered"
            cq.answered_by = request.user  # who recorded the answer
            cq.answered_at = timezone.now()  # was never being set before
            cq.save()
            process_answer_task.delay(cq.pk)  # judge the answer, then resolve the gap or draft a risk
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


# ---- helpers for the risk assessment report ----

def _shade(cell, fill):
    """Fill a table cell with a hex colour."""
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _rating_cell(cell, rating):
    """Write a risk rating into a cell, colour-coded like the dashboard badges."""
    cell.text = rating or "—"
    _shade(cell, RATING_FILL.get(rating, "EEEEEE"))
    run = cell.paragraphs[0].runs[0]
    run.bold = True
    if rating == "Very High":
        run.font.color.rgb = RGBColor(255, 255, 255)


def _header_row(table, labels):
    """Dark-red header row with white bold text."""
    for cell, label in zip(table.rows[0].cells, labels):
        cell.text = label
        _shade(cell, "8E0B21")
        run = cell.paragraphs[0].runs[0]
        run.bold = True
        run.font.color.rgb = RGBColor(255, 255, 255)


def _add_page_number(paragraph):
    """Insert a PAGE field (Word fills in the number)."""
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    for el in (begin, instr, end):
        run._r.append(el)


def _trunc(text, n):
    """Shorten at a word boundary and add an ellipsis (never cut mid-word)."""
    text = (text or "").strip()
    if len(text) <= n:
        return text
    return text[:n].rsplit(" ", 1)[0].rstrip(",;:- ") + "…"


def _fit_table(table, widths_cm=None):
    """Make a table fill the page width and keep each row on one page."""
    table.autofit = False
    tblW = table._tbl.tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW")
        table._tbl.tblPr.append(tblW)
    tblW.set(qn("w:type"), "pct")
    tblW.set(qn("w:w"), "5000")  # 100% of text width
    for row in table.rows:
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        if widths_cm:
            for cell, wd in zip(row.cells, widths_cm):
                cell.width = Cm(wd)


def export_risk_assessment(request, assessment_id):
    """Download the full risk assessment as a formatted Word report."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    verdicts = Verdict.objects.filter(assessment=assessment)
    # sorted most severe first; prefetch keeps this to a handful of queries
    risks = sorted(
        Risk.objects.filter(assessment=assessment).prefetch_related(
            "source_verdicts__question",
            "source_verdicts__clarifying_questions",
            "cited_requirements__policy",
        ),
        key=lambda r: RATING_ORDER.get(r.rating, 9),
    )
    rating_counts = Counter(r.rating for r in risks)
    highest = risks[0].rating if risks else "None"
    open_cqs = ClarifyingQuestion.objects.filter(assessment=assessment, status="open").count()

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)

    # footer: brand + page number on every page
    footer = doc.sections[0].footer.paragraphs[0]
    footer.text = f"CipherSix | {assessment.vendor.name} risk assessment | Page "
    _add_page_number(footer)
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # ---- cover ----
    for _ in range(6):  # push the title down the page
        doc.add_paragraph()
    doc.add_heading("Vendor Security Risk Assessment", level=0)
    vendor_p = doc.add_paragraph()
    vendor_run = vendor_p.add_run(assessment.vendor.name)
    vendor_run.font.size = Pt(20)
    vendor_run.bold = True
    doc.add_paragraph(f"Prepared by CipherSix for Murdoch University | {timezone.localdate():%d %B %Y}")
    doc.add_paragraph("Based on HECVAT v4.16 and Murdoch University's ICT security policies.")
    note = doc.add_paragraph()
    note_run = note.add_run("DRAFT: AI-generated risk assessment. Requires analyst review before use.")
    note_run.italic = True
    note_run.font.color.rgb = RGBColor(0x8E, 0x0B, 0x21)
    doc.add_page_break()

    # ---- 1. executive summary ----
    doc.add_heading("1. Executive summary", level=1)
    s = scope_stats(verdicts)  # in-scope numbers, so they reconcile with the risks below
    summary_rows = [
        ("Questions assessed", s["questions"]),
        ("Compliant", s["compliant"]),
        ("Gaps found (non-compliant or needs review)", s["gaps"]),
        ("Risks drafted", len(risks)),
        ("Highest risk rating", highest),
        ("Clarifying questions still open", open_cqs),
    ]
    table = doc.add_table(rows=len(summary_rows), cols=2)
    table.style = "Table Grid"
    for row, (label, value) in zip(table.rows, summary_rows):
        row.cells[0].text = label
        row.cells[0].paragraphs[0].runs[0].bold = True
        if label == "Highest risk rating":
            _rating_cell(row.cells[1], str(value))
        else:
            row.cells[1].text = str(value)
    _fit_table(table, [8.2, 8.2])

    doc.add_heading("Risks by rating", level=2)
    dist = doc.add_table(rows=1, cols=2)
    dist.style = "Table Grid"
    _header_row(dist, ["Rating", "Count"])
    for rating in RATING_ORDER:
        cells = dist.add_row().cells
        _rating_cell(cells[0], rating)
        cells[1].text = str(rating_counts.get(rating, 0))
    _fit_table(dist, [8.2, 8.2])

    # ---- 2. risk register ----
    doc.add_heading("2. Risk register", level=1)
    if not risks:
        doc.add_paragraph("No risks have been drafted for this assessment yet.")
    else:
        reg = doc.add_table(rows=1, cols=6)
        reg.style = "Table Grid"
        _header_row(reg, ["Ref", "Source question", "Category", "Rating", "Confidence", "Treatment"])
        for i, r in enumerate(risks, 1):
            cells = reg.add_row().cells
            cells[0].text = f"R{i}"
            cells[1].text = ", ".join(v.question.question_id for v in r.source_verdicts.all()) or "—"
            cells[2].text = r.get_category_display()
            _rating_cell(cells[3], r.rating)
            cells[4].text = f"{r.confidence_level} ({r.confidence_score:.2f})"
            cells[5].text = r.get_treatment_display() or "—"
        _fit_table(reg, [1.2, 2.6, 3.0, 2.2, 3.0, 2.4])

    # ---- 3. detailed risks ----
    if risks:
        doc.add_page_break()
        doc.add_heading("3. Risk details", level=1)
        for i, r in enumerate(risks, 1):
            if i > 1:
                doc.add_page_break()  # each risk starts on its own page
            heading = doc.add_heading(f"R{i}: {_trunc(r.description, 110)}", level=2)
            heading.paragraph_format.keep_with_next = True

            sources = "; ".join(
                f"{v.question.question_id}: {_trunc(v.question.question_text, 140)}"
                for v in r.source_verdicts.all()
            ) or "—"
            clauses = "; ".join(
                f"{c.policy.title} {c.clause_reference}: {_trunc(c.requirement_text, 220)}"
                for c in r.cited_requirements.all()
            )
            answers = "; ".join(
                f"{cq.question_text} -> {cq.user_answer}"
                for v in r.source_verdicts.all()
                for cq in v.clarifying_questions.all()
                if cq.status == "answered"
            )
            fields = [
                ("Source question(s)", sources),
                ("Category", r.get_category_display()),
                ("Impact dimension", r.get_impact_dimension_display() or "—"),
                ("Likelihood", r.get_likelihood_display()),
                ("Impact", r.get_impact_display()),
                ("Rating", r.rating),
                ("Confidence", f"{r.confidence_level} ({r.confidence_score:.2f})"),
                ("Treatment", r.get_treatment_display() or "—"),
                ("Description", r.description),
                ("Cause", r.cause or "—"),
                ("Consequence", r.consequence or "—"),
                ("Recommended controls", r.controls or "—"),
            ]
            if clauses:
                fields.append(("Murdoch policy clause(s)", clauses))
            if answers:
                fields.append(("Vendor clarification", answers))

            t = doc.add_table(rows=len(fields), cols=2)
            t.style = "Table Grid"
            for row, (label, value) in zip(t.rows, fields):
                row.cells[0].text = label
                row.cells[0].paragraphs[0].runs[0].bold = True
                _shade(row.cells[0], "F2F2F2")
                if label == "Rating":
                    _rating_cell(row.cells[1], value)
                else:
                    row.cells[1].text = value
            _fit_table(t, [4.0, 12.4])

    # ---- appendix ----
    doc.add_page_break()
    doc.add_heading("Appendix: how to read this report", level=1)
    for label, text in [
        ("Rating", "Murdoch University's Impact x Likelihood matrix: Low, Minor, Medium, High, Very High."),
        ("Impact dimension", "The Murdoch impact area the risk was judged against (Education, Research, Engagement, People, System & Process, Finance)."),
        ("Treatment", "mitigate = reduce with controls; accept = tolerate; transfer = shift (e.g. contract, insurance); avoid = do not proceed."),
        ("Confidence", "A rule-based indicator (0-1) of how sure we are the gap is real. It uses the verdict's confidence, whether evidence was cited, whether a Murdoch clause was breached and whether an ambiguous question was answered. High >= 0.70, Medium >= 0.40. It is not a statistical probability."),
        ("Method", "Risks are drafted by a locally hosted AI model from the vendor's evidence and Murdoch's policies. They are drafts and require analyst review before being relied on."),
    ]:
        p = doc.add_paragraph()
        p.add_run(f"{label}: ").bold = True
        p.add_run(text)

    buf = io.BytesIO()
    doc.save(buf)
    response = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="risk_assessment_{assessment.pk}.docx"'
    return response


def create_assessment(request):
    """Form to start a new assessment (creates the Vendor + Assessment without the admin site)."""
    if request.method == "POST":
        name = request.POST.get("vendor_name", "").strip()
        if name:
            vendor = Vendor.objects.create(name=name, contact_email=request.POST.get("contact_email", "").strip())
            hosting = request.POST.get("hosting_type", "")
            if hosting not in dict(Assessment.HOSTING_TYPE_CHOICES):
                hosting = ""  # ignore anything that isn't a real choice
            assessment = Assessment.objects.create(vendor=vendor, hosting_type=hosting, created_by=request.user)
            return redirect("assessment_detail", assessment_id=assessment.pk)
    return render(request, "assessments/new.html", {"hosting_choices": Assessment.HOSTING_TYPE_CHOICES})


def upload_evidence(request, assessment_id):
    """Accept a completed HECVAT workbook (.xlsx) and queue its ingestion as a background task."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    f = request.FILES.get("evidence_file")
    if request.method == "POST" and f and f.name.lower().endswith(".xlsx"):
        name = Path(f.name).name  # strip any path parts from the client-supplied name
        folder = Path(settings.BASE_DIR) / "uploads" / f"assessment_{assessment.pk}"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / name
        with open(dest, "wb") as out:
            for chunk in f.chunks():
                out.write(chunk)
        assessment.evidence_uploaded_by = request.user  # who uploaded the file
        assessment.evidence_uploaded_at = timezone.now()
        assessment.save(update_fields=["evidence_uploaded_by", "evidence_uploaded_at"])
        ingest_evidence_task.delay(assessment.pk, str(dest), name)
        return redirect(f"/assessments/{assessment.pk}/?upload=queued")
    return redirect(f"/assessments/{assessment.pk}/?upload=invalid")


def export_assessment_pptx(request, assessment_id):
    """Download a PowerPoint summary of the assessment."""
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    verdicts = Verdict.objects.filter(assessment=assessment)
    risks = sorted(
        Risk.objects.filter(assessment=assessment).prefetch_related(
            "source_verdicts__question", "source_verdicts__clarifying_questions"
        ),
        key=lambda r: (RATING_ORDER.get(r.rating, 9), -r.confidence_score),  # severity, then confidence
    )
    risk_rows = [
        {
            "ref": f"R{i}",
            "question_ids": [v.question.question_id for v in r.source_verdicts.all()],
            "description": r.description,
            "rating": r.rating,
            "category": r.get_category_display(),
            "confidence_level": r.confidence_level,
            "confidence_score": r.confidence_score,
            "treatment": r.get_treatment_display() or "",
        }
        for i, r in enumerate(risks, 1)
    ]
    cqs = ClarifyingQuestion.objects.filter(assessment=assessment)
    deck = build_assessment_pptx(
        vendor_name=assessment.vendor.name,
        date_str=timezone.localdate().strftime("%d %B %Y"),
        stats=scope_stats(verdicts),  # in-scope numbers, so they reconcile with the risks
        risks=risk_rows,
        open_cqs=cqs.filter(status="open").count(),
        answered_cqs=cqs.filter(status="answered").count(),
    )
    response = HttpResponse(
        deck,
        content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    response["Content-Disposition"] = f'attachment; filename="risk_assessment_{assessment.pk}.pptx"'
    return response


# ---- policy documents (add to the END of assessments/views.py) ----

MAX_POLICY_BYTES = 20 * 1024 * 1024  # 20 MB is far more than any policy PDF


def policy_list(request):
    """List loaded policy documents, with an upload form."""
    policies = (
        InstitutionPolicy.objects.select_related("uploaded_by")
        .annotate(
            clause_count=Count("requirements"),
            embedded_count=Count("requirements", filter=Q(requirements__embedding__isnull=False)),
        )
        .order_by("-is_active", "title")
    )
    return render(request, "assessments/policies.html", {"policies": policies})


def upload_policy(request):
    """Accept a policy PDF, parse it, save its clauses and embed them."""
    if request.method != "POST":
        return redirect("policy_list")
    f = request.FILES.get("policy_file")
    if not f or not f.name.lower().endswith(".pdf"):
        messages.error(request, "Please choose a PDF file.")
        return redirect("policy_list")
    if f.size > MAX_POLICY_BYTES:
        messages.error(request, "That file is too large (limit 20 MB).")
        return redirect("policy_list")
    if f.read(5) != b"%PDF-":
        messages.error(request, "That file does not look like a real PDF.")
        return redirect("policy_list")
    f.seek(0)

    name = Path(f.name).name
    title = request.POST.get("title", "").strip() or re.sub(r"\s*\(\d+\)", "", Path(name).stem).strip()
    version = request.POST.get("version", "").strip()

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        for chunk in f.chunks():
            tmp.write(chunk)
    try:
        result = ingest_policy_pdf(tmp.name, title, version, request.user, source_filename=name)
    except ValueError as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Policy upload failed for %s", name)
        messages.error(request, "Sorry, that PDF could not be processed. Nothing was saved.")
    else:
        messages.success(
            request,
            f'Loaded "{result["policy"].title}": {result["clauses"]} clauses ({result["method"]}). '
            "It will be used by new assessments.",
        )
        for warning in result["warnings"]:
            messages.warning(request, warning)
    finally:
        os.unlink(tmp.name)
    return redirect("policy_list")


def toggle_policy(request, policy_id):
    """Switch a policy on or off. Never deletes anything."""
    if request.method == "POST":
        policy = get_object_or_404(InstitutionPolicy, pk=policy_id)
        policy.is_active = not policy.is_active
        policy.save(update_fields=["is_active"])
        state = "on" if policy.is_active else "off"
        messages.success(request, f'"{policy.title}" switched {state}.')
    return redirect("policy_list")
