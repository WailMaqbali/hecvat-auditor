import re
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import BaseCommand


from assessments.ingestion.persist import persist_parsed_document
from assessments.ingestion.policy_pdf_parser import parse_policy_pdf
from assessments.models import InstitutionPolicy

POLICY_DIR = Path("assessments/fixtures/policy_source")


class Command(BaseCommand):
    help = "First-run setup: seed HECVAT questions, import Murdoch policies, embed them. Safe to re-run."

    def handle(self, *args, **opts):
        call_command("seed_hecvat_questions")

        for pdf in sorted(POLICY_DIR.glob("*.pdf")):
            # "ICT Security Policy (1) (1).pdf" -> "ICT Security Policy" (drop download suffixes)
            title = re.sub(r"\s*\(\d+\)", "", pdf.stem).strip()
            doc = parse_policy_pdf(str(pdf), title)
            policy, _ = InstitutionPolicy.objects.get_or_create(title=title)
            created, updated = persist_parsed_document(doc, policy)  # update_or_create, so re-runs don't duplicate
            self.stdout.write(f"{title}: {created} new, {updated} updated clauses")
            for w in doc.warnings:
                self.stdout.write(self.style.WARNING(f"  {w}"))

        call_command("generate_embeddings")  # embeds the clauses just imported
        self.stdout.write(self.style.SUCCESS("Setup complete."))