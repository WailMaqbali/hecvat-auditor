from django.db import models
from pgvector.django import VectorField


class Vendor(models.Model):
    name = models.CharField(max_length=255)
    contact_email = models.EmailField(blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Assessment(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("complete", "Complete"),
        ("failed", "Failed"),
    ]

    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name="assessments")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.vendor.name} — {self.status}"


class HECVATQuestion(models.Model):
    section = models.CharField(max_length=255)
    question_text = models.TextField()
    is_core_60 = models.BooleanField(default=False)

    def __str__(self):
        return self.question_text[:80]


class EvidenceChunk(models.Model):
    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="evidence_chunks")
    source_document = models.CharField(max_length=255)
    text = models.TextField()
    embedding = VectorField(dimensions=384)  # adjust to match your embedding model's output size

    def __str__(self):
        return f"{self.source_document} chunk ({len(self.text)} chars)"


class Verdict(models.Model):
    VERDICT_CHOICES = [
        ("answered", "Answered"),
        ("partial", "Partially Answered"),
        ("gap", "Gap"),
    ]

    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="verdicts")
    question = models.ForeignKey(HECVATQuestion, on_delete=models.CASCADE)
    status = models.CharField(max_length=20, choices=VERDICT_CHOICES)
    confidence = models.FloatField(null=True, blank=True)
    justification = models.TextField(blank=True)
    cited_chunk = models.ForeignKey(EvidenceChunk, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return f"{self.question} — {self.status}"