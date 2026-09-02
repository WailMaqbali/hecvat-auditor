from pathlib import Path
from django.core.management.base import BaseCommand
from openpyxl import load_workbook
from assessments.models import HECVATQuestion

MODULE_COLUMNS = {
    "Org": "org",
    "Product": "product",
    "Infra": "infra",
    "Access": "access",
    "Case": "case",
    "AI": "ai",
    "Privacy": "privacy",
}

SOURCE_PATH = Path("assessments/fixtures/hecvat_source/Blank_HECVAT416.xlsx")


class Command(BaseCommand):
    help = "Seed the HECVATQuestion table from the HECVAT-Full v4.16 Questions sheet."

    def handle(self, *args, **options):
        wb = load_workbook(SOURCE_PATH, data_only=True)
        ws = wb["Questions"]

        header = [cell.value for cell in ws[2]]
        col_index = {name: i for i, name in enumerate(header)}

        created, updated, skipped = 0, 0, 0

        for row in ws.iter_rows(min_row=3, values_only=True):
            question_id = row[col_index["New ID"]]
            if not question_id:
                skipped += 1
                continue

            question_text = row[col_index["Question"]] or ""
            is_critical = question_text.strip().endswith("*")

            module = ""
            for col_name, module_value in MODULE_COLUMNS.items():
                if row[col_index.get(col_name, -1)] == 1:
                    module = module_value
                    break

            compliant_response = row[col_index.get("Compliant Response", -1)] or ""
            default_weight = row[col_index.get("Default Weight", -1)]
            default_importance = row[col_index.get("Default Importance", -1)] or ""
            reason = row[col_index.get("Reason for Question", -1)] or ""
            follow_up = row[col_index.get("Follow-Up Inquiries/Responses", -1)] or ""

            obj, was_created = HECVATQuestion.objects.update_or_create(
                question_id=question_id,
                defaults={
                    "question_text": question_text,
                    "module": module,
                    "is_critical": is_critical,
                    "compliant_response": str(compliant_response),
                    "default_weight": default_weight if isinstance(default_weight, int) else None,
                    "default_importance": str(default_importance),
                    "reason_for_question": str(reason),
                    "follow_up_guidance": str(follow_up),
                },
            )
            created += 1 if was_created else 0
            updated += 0 if was_created else 1

        self.stdout.write(self.style.SUCCESS(
            f"Done. Created: {created}, Updated: {updated}, Skipped (no ID): {skipped}"
        ))