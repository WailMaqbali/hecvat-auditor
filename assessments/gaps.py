# assessments/gaps.py
"""
Step 3 of the risk-assessment pipeline — identifies which Verdicts
represent a genuine gap needing follow-up, per the design in the
"Risk Assessment Pipeline" gap-analysis document:

  "A gap is anything from Step 1 marked qualitative/non_compliant, OR
   anything from Step 2 flagged as policy-misaligned even where Step 1
   was compliant."

Deliberately NOT a new model — a gap is a derived view over Verdict, not
a distinct piece of data. HECVATQuestion "not_applicable" and policy
"not_addressed" are excluded on purpose: both mean "this doesn't apply
here," which is an expected, normal outcome, not something to flag.
"""
from __future__ import annotations

from django.db.models import Q, QuerySet

from assessments.models import Assessment, Verdict

_COMPLIANCE_GAP_STATUSES = ["qualitative", "non_compliant"]
_ALIGNMENT_GAP_STATUSES = ["misaligned", "unclear"]

# The two are genuinely different kinds of gap, not degrees of the same
# thing — see the "design question" discussion this session. Ambiguous
# results need a ClarifyingQuestion first; definitive negative results
# are already actionable and go straight to risk drafting.
_AMBIGUOUS_STATUSES = {"compliance": ["qualitative"], "alignment": ["unclear"]}
_DEFINITIVE_NEGATIVE_STATUSES = {"compliance": ["non_compliant"], "alignment": ["misaligned"]}


def identify_gaps(assessment: Assessment) -> QuerySet[Verdict]:
    """Return every Verdict for this assessment that represents a gap of any kind."""
    return Verdict.objects.filter(assessment=assessment).filter(
        Q(compliance_status__in=_COMPLIANCE_GAP_STATUSES)
        | Q(policy_alignment__in=_ALIGNMENT_GAP_STATUSES)
    )


def identify_needs_clarification(assessment: Assessment) -> QuerySet[Verdict]:
    """Gaps that are genuinely ambiguous — evidence was insufficient to judge
    either way. These need a ClarifyingQuestion before anything else."""
    return Verdict.objects.filter(assessment=assessment).filter(
        Q(compliance_status__in=_AMBIGUOUS_STATUSES["compliance"])
        | Q(policy_alignment__in=_AMBIGUOUS_STATUSES["alignment"])
    )


def identify_ready_for_risk(assessment: Assessment) -> QuerySet[Verdict]:
    """Gaps that are already definitive on every dimension that applies —
    nothing ambiguous left to ask about. These flow straight to risk drafting.

    Derived from identify_gaps() minus identify_needs_clarification(), rather
    than an independent query, so a verdict can never appear in both this and
    identify_needs_clarification() — see the "ambiguous+definitive overlap"
    edge case in the prior handoff's Known Limitations.
    """
    ambiguous_ids = identify_needs_clarification(assessment).values_list("pk", flat=True)
    return identify_gaps(assessment).exclude(pk__in=ambiguous_ids)
