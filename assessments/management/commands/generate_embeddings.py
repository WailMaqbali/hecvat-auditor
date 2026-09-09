# assessments/management/commands/generate_embeddings.py
"""
Phase 4.2 — generate and store embeddings for InstitutionRequirement and
EvidenceChunk rows that don't have one yet.

Uses all-MiniLM-L6-v2 (Sentence Transformers), matching the 384-dimension
VectorField already defined on both models. Runs on GPU automatically if
available (confirmed working during Phase 4.1 setup), falls back to CPU
otherwise — SentenceTransformer handles that detection internally.

Idempotent by design: only rows where embedding IS NULL are processed, so
re-running this after adding new chunks only embeds the new ones, not
everything again.
"""
from django.core.management.base import BaseCommand
from sentence_transformers import SentenceTransformer

from assessments.models import EvidenceChunk, InstitutionRequirement

MODEL_NAME = "all-MiniLM-L6-v2"
BATCH_SIZE = 32


class Command(BaseCommand):
    help = "Generate and store embeddings for InstitutionRequirement and EvidenceChunk rows missing one."

    def handle(self, *args, **options):
        self.stdout.write(f"Loading {MODEL_NAME}...")
        model = SentenceTransformer(MODEL_NAME)
        self.stdout.write(f"Model device: {model.device}")

        total_embedded = 0
        for label, queryset, text_field in [
            ("InstitutionRequirement", InstitutionRequirement.objects.filter(embedding__isnull=True), "requirement_text"),
            ("EvidenceChunk", EvidenceChunk.objects.filter(embedding__isnull=True), "text"),
        ]:
            rows = list(queryset)
            if not rows:
                self.stdout.write(f"{label}: 0 rows need embedding.")
                continue

            self.stdout.write(f"{label}: embedding {len(rows)} rows...")
            texts = [getattr(row, text_field) for row in rows]
            vectors = model.encode(
                texts, batch_size=BATCH_SIZE, show_progress_bar=True, convert_to_numpy=True
            )

            for row, vector in zip(rows, vectors):
                row.embedding = vector.tolist()

            queryset.model.objects.bulk_update(rows, ["embedding"], batch_size=BATCH_SIZE)
            total_embedded += len(rows)
            self.stdout.write(self.style.SUCCESS(f"{label}: {len(rows)} rows embedded."))

        self.stdout.write(self.style.SUCCESS(f"Done. Total embedded: {total_embedded}"))
