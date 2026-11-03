# assessments/models.py

from django.conf import settings
from django.db import models
from pgvector.django import VectorField


class Vendor(models.Model):
    name = models.CharField(max_length=255)
    contact_email = models.EmailField(blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


# --- Risk matrix (Murdoch University institutional matrix) ---
# Fixed lookup table, not vendor-specific data, so it lives in code rather than the DB.

IMPACT_LEVELS = [
    ("extreme", "Extreme"),
    ("major", "Major"),
    ("moderate", "Moderate"),
    ("minor", "Minor"),
    ("insignificant", "Insignificant"),
]

LIKELIHOOD_LEVELS = [
    ("almost_certain", "Almost Certain"),
    ("likely", "Likely"),
    ("possible", "Possible"),
    ("unlikely", "Unlikely"),
    ("rare", "Rare"),
]

# [impact][likelihood] -> rating, ordered Extreme->Insignificant rows, Rare->Almost Certain columns
_RISK_MATRIX = {
    "extreme":       {"rare": "medium", "unlikely": "high", "possible": "very_high", "likely": "very_high", "almost_certain": "very_high"},
    "major":         {"rare": "minor",  "unlikely": "medium", "possible": "high", "likely": "very_high", "almost_certain": "very_high"},
    "moderate":      {"rare": "low",    "unlikely": "minor", "possible": "medium", "likely": "high", "almost_certain": "very_high"},
    "minor":         {"rare": "low",    "unlikely": "low", "possible": "minor", "likely": "medium", "almost_certain": "high"},
    "insignificant": {"rare": "low",    "unlikely": "low", "possible": "low", "likely": "minor", "almost_certain": "medium"},
}

RISK_RATING_LABELS = {
    "low": "Low",
    "minor": "Minor",
    "medium": "Medium",
    "high": "High",
    "very_high": "Very High",
}


def compute_risk_rating(impact: str, likelihood: str) -> str:
    """Look up the risk rating from Murdoch's Impact x Likelihood matrix."""
    return _RISK_MATRIX.get(impact, {}).get(likelihood, "")


class Assessment(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("complete", "Complete"),
        ("failed", "Failed"),
    ]

    # Hosting/infrastructure type — drives which questions apply
    # (e.g. DCTR-01 becomes N/A depending on the answer).
    HOSTING_TYPE_CHOICES = [
        ("aws", "AWS"),
        ("azure", "Azure"),
        ("gcp", "GCP"),
        ("hybrid_other", "Hybrid/Other"),
        ("physical_colocation", "Physical Co-Location"),
        ("virtual_colocation", "Virtual Co-Location"),
        ("self_managed", "Self-Managed"),
    ]

    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name="assessments")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    # Traceability: which logged-in user did what (null for rows created before this existed).
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assessments_created")
    run_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assessments_run")
    run_at = models.DateTimeField(null=True, blank=True)
    evidence_uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assessments_uploaded")
    evidence_uploaded_at = models.DateTimeField(null=True, blank=True)

    hosting_type = models.CharField(max_length=25, choices=HOSTING_TYPE_CHOICES, blank=True)

    # Overall risk rating (assessor-set once the assessment is reviewed), per Murdoch's matrix.
    overall_impact = models.CharField(max_length=20, choices=IMPACT_LEVELS, blank=True)
    overall_likelihood = models.CharField(max_length=20, choices=LIKELIHOOD_LEVELS, blank=True)

    @property
    def overall_risk_rating(self):
        if self.overall_impact and self.overall_likelihood:
            key = compute_risk_rating(self.overall_impact, self.overall_likelihood)
            return RISK_RATING_LABELS.get(key, "")
        return ""

    def __str__(self):
        return f"{self.vendor.name} — {self.status}"


class HECVATQuestion(models.Model):
    """Mirrors the HECVAT-Full v4.16 'Questions' master sheet."""

    MODULE_CHOICES = [
        ("org", "Organization"),
        ("product", "Product"),
        ("infra", "Infrastructure"),
        ("access", "IT Accessibility"),
        ("case", "Case-Specific"),  # e.g. HIPAA, PCI DSS — only applies if triggered by Start Here answers
        ("ai", "AI"),
        ("privacy", "Privacy"),
    ]

    question_id = models.CharField(max_length=20, unique=True)  # e.g. "DOCU-01"
    question_text = models.TextField()
    module = models.CharField(max_length=20, choices=MODULE_CHOICES)
    is_critical = models.BooleanField(default=False)  # the "*" questions in the workbook
    compliant_response = models.CharField(max_length=100, blank=True)  # e.g. "Yes"
    default_weight = models.IntegerField(null=True, blank=True)
    default_importance = models.CharField(max_length=50, blank=True)  # e.g. "Standard Importance"
    reason_for_question = models.TextField(blank=True)
    follow_up_guidance = models.TextField(blank=True)

    # From the workbook's "Score Location"/"Score Mapping" columns — separate from `module`.
    # e.g. "Not Scored", "Does Not Apply/Do Not Score", "Start Here", or a module name.
    score_mapping = models.CharField(max_length=50, blank=True)

    def __str__(self):
        return f"{self.question_id} — {self.question_text[:60]}"


class EvidenceChunk(models.Model):
    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="evidence_chunks")
    source_document = models.CharField(max_length=255)
    text = models.TextField()
    embedding = VectorField(dimensions=384, null=True, blank=True)  # populated in Phase 4

    def __str__(self):
        return f"{self.source_document} chunk ({len(self.text)} chars)"


class Verdict(models.Model):
    COMPLIANCE_CHOICES = [
        ("compliant", "Compliant"),
        ("non_compliant", "Non-Compliant"),
        ("not_applicable", "N/A"),
        ("qualitative", "Qualitative (not scored)"),
    ]

    # The workbook's override dropdown uses instruction phrasing, not the plain
    # state labels in COMPLIANCE_CHOICES — kept as its own choice set.
    OVERRIDE_CHOICES = [
        ("mark_compliant", "Mark as Compliant"),
        ("mark_non_compliant", "Mark as Non-Compliant"),
    ]

    IMPORTANCE_CHOICES = [
        ("minor", "Minor Importance"),
        ("standard", "Standard Importance"),
        ("critical", "Critical Importance"),
    ]

    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="verdicts")
    question = models.ForeignKey(HECVATQuestion, on_delete=models.CASCADE)

    vendor_answer = models.CharField(max_length=255, blank=True)
    additional_information = models.TextField(blank=True)  # vendor's narrative elaboration

    compliance_status = models.CharField(max_length=20, choices=COMPLIANCE_CHOICES)
    compliant_override = models.CharField(max_length=20, choices=OVERRIDE_CHOICES, blank=True)

    importance_override = models.CharField(max_length=10, choices=IMPORTANCE_CHOICES, blank=True)
    non_negotiable = models.BooleanField(default=False)

    confidence = models.FloatField(null=True, blank=True)
    justification = models.TextField(blank=True)  # LLM's reasoning
    analyst_notes = models.TextField(blank=True)  # human analyst's own notes, separate from LLM output
    cited_chunk = models.ForeignKey(EvidenceChunk, on_delete=models.SET_NULL, null=True, blank=True)

    # Murdoch-policy alignment check — deliberately separate from
    # compliance_status. A verdict can be "compliant" against the generic
    # HECVAT question while still being "misaligned" with Murdoch's more
    # specific policy wording, or vice versa.
    POLICY_ALIGNMENT_CHOICES = [
        ("aligned", "Aligned"),
        ("misaligned", "Misaligned"),
        ("not_addressed", "No Applicable Murdoch Policy"),
        ("unclear", "Unclear"),
    ]
    policy_alignment = models.CharField(max_length=20, choices=POLICY_ALIGNMENT_CHOICES, blank=True)
    policy_alignment_confidence = models.FloatField(null=True, blank=True)
    policy_alignment_justification = models.TextField(blank=True)
    cited_requirement = models.ForeignKey(
        "InstitutionRequirement", on_delete=models.SET_NULL, null=True, blank=True
    )

    @property
    def effective_status(self):
        return self.compliant_override or self.compliance_status

    def __str__(self):
        return f"{self.question} — {self.effective_status}"


class InstitutionPolicy(models.Model):
    title = models.CharField(max_length=255)  # e.g. "ICT Security Policy"
    version_or_date = models.CharField(max_length=50, blank=True)
    # Added with the policy-upload feature. Policies are switched off, never deleted.
    is_active = models.BooleanField(default=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="policies_uploaded")
    uploaded_at = models.DateTimeField(null=True, blank=True)
    source_filename = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return self.title


class InstitutionRequirement(models.Model):
    """A specific, checkable clause extracted from an institution policy."""
    policy = models.ForeignKey(InstitutionPolicy, on_delete=models.CASCADE, related_name="requirements")
    clause_reference = models.CharField(max_length=50, blank=True)  # e.g. "2.7"
    section = models.CharField(max_length=255, blank=True)  # e.g. "2. IT Security Requirements"
    requirement_text = models.TextField()
    related_questions = models.ManyToManyField(HECVATQuestion, blank=True, related_name="institution_requirements")
    embedding = VectorField(dimensions=384, null=True, blank=True)

    def __str__(self):
        return f"{self.policy.title} {self.clause_reference}"


class Risk(models.Model):
    CATEGORY_CHOICES = [
        ("confidentiality", "Confidentiality"),
        ("integrity", "Integrity"),
        ("availability", "Availability"),
        ("privacy", "Privacy"),
        ("compliance", "Compliance"),
        ("vendor", "Vendor Risk"),  # no longer produced by drafting, kept so older rows still display
    ]

    TREATMENT_CHOICES = [
        ("accept", "Accept"),
        ("mitigate", "Mitigate"),
        ("transfer", "Transfer"),
        ("avoid", "Avoid"),
    ]

    # Murdoch's Risk Assessment Matrices score impact across six DIFFERENT
    # dimensions, each with its own distinct meaning per level — "Major" for
    # Finance ("revenue loss of 25-40%") is not the same thing as "Major" for
    # People ("serious deterioration in staff and student well-being...").
    # Without recording which dimension `impact` was judged against, the
    # value is unverifiable against the source document.
    IMPACT_DIMENSION_CHOICES = [
        ("education", "Education"),
        ("research", "Research"),
        ("engagement", "Engagement"),
        ("people", "People"),
        ("system_process", "System & Process"),
        ("finance", "Finance"),
    ]

    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="risks")
    source_verdicts = models.ManyToManyField(Verdict, blank=True, related_name="risks")
    # Murdoch policy clause(s) that justify why this gap matters to the
    # institution specifically — parallel to source_verdicts, which traces
    # back to the HECVAT evidence that revealed the gap in the first place.
    cited_requirements = models.ManyToManyField(InstitutionRequirement, blank=True, related_name="risks")

    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    description = models.TextField()
    cause = models.TextField(blank=True)
    consequence = models.TextField(blank=True)

    # Inherent risk (before controls) — reuses the same matrix as Assessment.
    likelihood = models.CharField(max_length=20, choices=LIKELIHOOD_LEVELS)
    impact = models.CharField(max_length=20, choices=IMPACT_LEVELS)
    impact_dimension = models.CharField(max_length=20, choices=IMPACT_DIMENSION_CHOICES, blank=True)

    controls = models.TextField(blank=True)  # existing/recommended controls
    treatment = models.CharField(max_length=20, choices=TREATMENT_CHOICES, blank=True)

    # Residual risk (after controls/treatment applied).
    residual_likelihood = models.CharField(max_length=20, choices=LIKELIHOOD_LEVELS, blank=True)
    residual_impact = models.CharField(max_length=20, choices=IMPACT_LEVELS, blank=True)

    @property
    def rating(self):
        return RISK_RATING_LABELS.get(compute_risk_rating(self.impact, self.likelihood), "")

    @property
    def residual_rating(self):
        if self.residual_impact and self.residual_likelihood:
            return RISK_RATING_LABELS.get(
                compute_risk_rating(self.residual_impact, self.residual_likelihood), ""
            )
        return ""

    @property
    def confidence_score(self):
        """0-1 heuristic: how sure are we this gap is real? Built from stored verdict data."""
        verdicts = list(self.source_verdicts.all())  # uses prefetch, no extra queries
        if not verdicts:
            return 0.0
        bases = []
        for v in verdicts:
            if v.compliance_status == "qualitative":
                # verdict.confidence here means "sure it's unclear", so don't reuse it
                answered = any(cq.status == "answered" for cq in v.clarifying_questions.all())
                bases.append(0.55 if answered else 0.30)  # vendor self-report vs nothing
            else:
                bases.append(v.confidence if v.confidence is not None else 0.5)
        score = sum(bases) / len(bases)
        if any(v.cited_chunk_id is None for v in verdicts):
            score -= 0.15  # no evidence cited
        if any(v.policy_alignment == "misaligned" for v in verdicts):
            score += 0.10  # confirmed against a specific Murdoch clause
        else:
            score -= 0.30  # HECVAT-only finding: no specific Murdoch clause backs it
        return max(0.0, min(1.0, score))

    @property
    def confidence_level(self):
        s = self.confidence_score
        return "High" if s >= 0.70 else "Medium" if s >= 0.40 else "Low"

    def __str__(self):
        return f"{self.assessment.vendor.name} — {self.get_category_display()}: {self.description[:50]}"


class ClarifyingQuestion(models.Model):
    STATUS_CHOICES = [
        ("open", "Open"),
        ("answered", "Answered"),
    ]

    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="clarifying_questions")
    triggered_by_verdict = models.ForeignKey(
        Verdict, on_delete=models.SET_NULL, null=True, blank=True, related_name="clarifying_questions"
    )

    question_text = models.TextField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="open")
    user_answer = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    answered_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="answers_given")  # who recorded the vendor's answer

    def __str__(self):
        return f"{self.assessment.vendor.name} — {self.question_text[:60]}"