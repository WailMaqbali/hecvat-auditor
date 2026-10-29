# assessments/gaps.py
"""
Step 3 of the risk-assessment pipeline — identifies which Verdicts
represent a genuine gap needing follow-up.

A gap is: Step 1 marked qualitative/non_compliant, OR Step 2 flagged the
vendor as policy-misaligned even where Step 1 was compliant.

Policy alignment "unclear" is deliberately NOT a gap and never triggers a
vendor question: it means OUR matching couldn't find a clear Murdoch clause,
which the vendor cannot answer. Only missing/vague vendor evidence
(compliance "qualitative") produces a ClarifyingQuestion.

Deliberately NOT a new model — a gap is a derived view over Verdict, not
a distinct piece of data. HECVATQuestion "not_applicable" and policy
"not_addressed" are excluded on purpose: both mean "this doesn't apply
here," which is an expected, normal outcome, not something to flag.

Scope: informational ("Not Scored") questions, US-only modules (HIPAA) and
case-specific modules (consultants, on-premise, card payments) are out of
scope by default — they never produce gaps or risks. Change the two
constants below to adjust; no other code needs touching.
"""
from __future__ import annotations

from django.db.models import Q, QuerySet

from assessments.models import Assessment, Verdict

_COMPLIANCE_GAP_STATUSES = ["qualitative", "non_compliant"]
_ALIGNMENT_GAP_STATUSES = ["misaligned"]  # "unclear" is our uncertainty, not a vendor gap

# Ambiguous = vendor evidence was missing/vague, so the vendor can be asked.
# Definitive negatives are already actionable and go straight to risk drafting.
_AMBIGUOUS_STATUSES = {"compliance": ["qualitative"]}
_DEFINITIVE_NEGATIVE_STATUSES = {"compliance": ["non_compliant"], "alignment": ["misaligned"]}

# Out-of-scope questions: informational fields (contact emails etc.), US-only
# modules and case-specific modules.
EXCLUDED_SCORE_MAPPINGS = ["Not Scored", "Does Not Apply/Do Not Score"]
# HIPA = US-only. CONS/OPEM/PCID/REQU are case-specific modules that only apply if the vendor
# uses consultants, installs on-premise, takes card payments, etc. Remove a prefix to turn that module back on.
EXCLUDED_ID_PREFIXES = ("HIPA", "CONS", "OPEM", "PCID", "REQU")


def in_scope_questions(qs: QuerySet) -> QuerySet:
    """Filter a HECVATQuestion queryset down to questions we actually assess."""
    qs = qs.exclude(score_mapping__in=EXCLUDED_SCORE_MAPPINGS)
    for prefix in EXCLUDED_ID_PREFIXES:
        qs = qs.exclude(question_id__startswith=prefix)
    return qs


def _in_scope_verdicts(qs: QuerySet) -> QuerySet:
    """Same filter, for a Verdict queryset (goes through the question FK)."""
    qs = qs.exclude(question__score_mapping__in=EXCLUDED_SCORE_MAPPINGS)
    for prefix in EXCLUDED_ID_PREFIXES:
        qs = qs.exclude(question__question_id__startswith=prefix)
    return qs


def identify_gaps(assessment: Assessment) -> QuerySet[Verdict]:
    """Return every in-scope Verdict for this assessment that represents a gap of any kind."""
    return _in_scope_verdicts(Verdict.objects.filter(assessment=assessment)).filter(
        Q(compliance_status__in=_COMPLIANCE_GAP_STATUSES)
        | Q(policy_alignment__in=_ALIGNMENT_GAP_STATUSES)
    )


def identify_needs_clarification(assessment: Assessment) -> QuerySet[Verdict]:
    """Gaps where the vendor's evidence was insufficient to judge either way.
    These need a ClarifyingQuestion before anything else."""
    return _in_scope_verdicts(Verdict.objects.filter(assessment=assessment)).filter(
        compliance_status__in=_AMBIGUOUS_STATUSES["compliance"]
    )


def identify_ready_for_risk(assessment: Assessment) -> QuerySet[Verdict]:
    """Gaps that are already definitive — nothing ambiguous left to ask about.
    These flow straight to risk drafting.

    Derived from identify_gaps() minus identify_needs_clarification(), rather
    than an independent query, so a verdict can never appear in both this and
    identify_needs_clarification().
    """
    ambiguous_ids = identify_needs_clarification(assessment).values_list("pk", flat=True)
    return identify_gaps(assessment).exclude(pk__in=ambiguous_ids)



def scope_stats(verdicts: QuerySet) -> dict:
    """Headline report numbers, limited to in-scope questions so they reconcile with the risks and questions shown."""
    scoped = _in_scope_verdicts(verdicts)
    return {
        "questions": scoped.count(),
        "compliant": scoped.filter(compliance_status="compliant").count(),
        "gaps": scoped.filter(
            Q(compliance_status__in=_COMPLIANCE_GAP_STATUSES) | Q(policy_alignment__in=_ALIGNMENT_GAP_STATUSES)
        ).count(),
    }