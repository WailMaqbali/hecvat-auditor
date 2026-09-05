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

# Canonical forms for the "Score Location" column. The source workbook is
# inconsistent about capitalization/hyphenation (e.g. "Not scored" vs
# "Not Scored", "Case-specific" vs "Case-Specific") — normalize by lowercased
# match so scoring logic downstream can rely on exact string equality.
SCORE_LOCATION_CANONICAL = {
    "not scored": "Not Scored",
    "does not apply/do not score": "Does Not Apply/Do Not Score",
    "start here": "Start Here",
    "organization": "Organization",
    "product": "Product",
    "infrastructure": "Infrastructure",
    "it accessibility": "IT Accessibility",
    "case-specific": "Case-Specific",
    "ai": "AI",
    "privacy": "Privacy",
}

SOURCE_PATH = Path("assessments/fixtures/hecvat_source/Blank_HECVAT416.xlsx")


def normalize_score_location(value):
    """Map a raw 'Score Location' cell value to its canonical form.

    Unknown values are stripped and title-cased rather than dropped, so a
    variant we haven't seen yet doesn't silently disappear — it just won't
    match the known canonical set until added above.
    """
    if not value:
        return ""
    cleaned = str(value).strip()
    return SCORE_LOCATION_CANONICAL.get(cleaned.lower(), cleaned)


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

            # Note: despite the field name `score_mapping`, the meaningful
            # values live in the workbook's "Score Location" column, not
            # "Score Mapping" (which is almost entirely blank). Confirmed by
            # sampling the sheet directly.
            raw_score_location = row[col_index.get("Score Location", -1)]
            score_mapping = normalize_score_location(raw_score_location)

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
                    "score_mapping": score_mapping,
                },
            )
            created += 1 if was_created else 0
            updated += 0 if was_created else 1

        self.stdout.write(self.style.SUCCESS(
            f"Done. Created: {created}, Updated: {updated}, Skipped (no ID): {skipped}"
        ))