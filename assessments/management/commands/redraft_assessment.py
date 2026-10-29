# assessments/management/commands/redraft_assessment.py
"""Redo risks and clarifying questions for one assessment using the current gap rules (no re-run of verdicts)."""
from django.core.management.base import BaseCommand, CommandError

from assessments.clarifying_questions import generate_clarifying_question
from assessments.gaps import identify_needs_clarification, identify_ready_for_risk
from assessments.models import Assessment, ClarifyingQuestion, Risk
from assessments.risk_drafting import draft_risk


class Command(BaseCommand):
    help = "Delete and regenerate risks + clarifying questions for an assessment from its existing verdicts."

    def add_arguments(self, parser):
        parser.add_argument("assessment_id", type=int)

    def handle(self, *args, **opts):
        try:
            assessment = Assessment.objects.get(pk=opts["assessment_id"])
        except Assessment.DoesNotExist:
            raise CommandError("Assessment not found")

        ready = list(identify_ready_for_risk(assessment))
        needs_q = list(identify_needs_clarification(assessment))

        # wipe old output: risks from ready verdicts, and unanswered questions (answered ones are kept)
        Risk.objects.filter(source_verdicts__in=ready).distinct().delete()
        ClarifyingQuestion.objects.filter(assessment=assessment).exclude(status="answered").delete()  # field is assessment, not verdict

        failed, risks = [], 0
        for i, v in enumerate(ready, 1):
            try:
                draft_risk(v)
                risks += 1
            except Exception as e:  # keep going, report at the end
                failed.append(f"risk (question {v.question_id}): {e}")
            self.stdout.write(f"risks {i}/{len(ready)}")

        questions = 0
        for v in needs_q:
            if v.clarifying_questions.exists():
                continue
            try:
                generate_clarifying_question(v)
                questions += 1
            except Exception as e:
                failed.append(f"question (question {v.question_id}): {e}")

        self.stdout.write(f"Risks: {risks}, clarifying questions: {questions}, failed: {len(failed)}")
        for f in failed:
            self.stdout.write(f"FAILED {f}")