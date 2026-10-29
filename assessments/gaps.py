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

Scope: informational ("Not Scored") questions and US-only modules (HIPAA)
are always out of scope for Murdoch. Case-specific modules (consultants,
on-premise, card payments) are in scope only when the vendor's own START HERE
"Required Questions" answer says they apply (see _CASE_TRIGGERS); with no
answer found they stay out.

A gap closed by a vendor's clarifying answer (compliant_override="mark_compliant",
set by answer_review.py) no longer counts as a gap.
"""
from __future__ import annotations

import re

from django.db.models import Q, QuerySet

from assessments.models import Assessment, EvidenceChunk, Verdict

_COMPLIANCE_GAP_STATUSES = ["qualitative", "non_compliant"]
_ALIGNMENT_GAP_STATUSES = ["misaligned"]  # "unclear" is our uncertainty, not a vendor gap

# Ambiguous = vendor evidence was missing/vague, so the vendor can be asked.
# Definitive negatives are already actionable and go straight to risk drafting.
_AMBIGUOUS_STATUSES = {"compliance": ["qualitative"]}
_DEFINITIVE_NEGATIVE_STATUSES = {"compliance": ["non_compliant"], "alignment": ["misaligned"]}

# Out-of-scope questions: informational fields (contact emails etc.).
EXCLUDED_SCORE_MAPPINGS = ["Not Scored", "Does Not Apply/Do Not Score"]

# Always out: HIPA = US-only; REQU = the START HERE trigger questions themselves (they select modules, they aren't assessed).
_ALWAYS_EXCLUDED_PREFIXES = ("HIPA", "REQU")
# Case-specific module -> the START HERE question that switches it on (vendor must answer Yes).
_CASE_TRIGGERS = {
    "CONS": "REQU-03",  # providing consulting services
    "PCID": "REQU-06",  # processes credit card information
    "OPEM": "REQU-07",  # requires the institution to operate physical/on-premise equipment
}
# Default exclusions when no assessment is known (kept for callers that import this name).
EXCLUDED_ID_PREFIXES = _ALWAYS_EXCLUDED_PREFIXES + tuple(_CASE_TRIGGERS)


def _vendor_said_yes(assessment: Assessment, question_id: str) -> bool:
    """True if the vendor's own answer to this exact question (stored as evidence) is Yes."""
    chunk = EvidenceChunk.objects.filter(assessment=assessment, text__startswith=f"[{question_id}]").first()
    m = re.search(r"Vendor Answer:\s*(\S+)", chunk.text) if chunk else None
    return bool(m) and m.group(1).strip().lower().rstrip(".,;") == "yes"


def excluded_prefixes(assessment: Assessment | None = None) -> tuple[str, ...]:
    """Question-ID prefixes out of scope for this assessment.

    A case-specific module is dropped unless the vendor answered Yes to its trigger
    question. No assessment, or no answer found, means it stays out.
    """
    out = list(_ALWAYS_EXCLUDED_PREFIXES)
    for prefix, trigger in _CASE_TRIGGERS.items():
        if not (assessment and _vendor_said_yes(assessment, trigger)):
            out.append(prefix)
    return tuple(out)


def in_scope_questions(qs: QuerySet, assessment: Assessment | None = None) -> QuerySet:
    """Filter a HECVATQuestion queryset down to questions we actually assess."""
    qs = qs.exclude(score_mapping__in=EXCLUDED_SCORE_MAPPINGS)
    for prefix in excluded_prefixes(assessment):
        qs = qs.exclude(question_id__startswith=prefix)
    return qs


def _in_scope_verdicts(qs: QuerySet, assessment: Assessment | None = None) -> QuerySet:
    """Same filter, for a Verdict queryset (goes through the question FK)."""
    qs = qs.exclude(question__score_mapping__in=EXCLUDED_SCORE_MAPPINGS)
    for prefix in excluded_prefixes(assessment):
        qs = qs.exclude(question__question_id__startswith=prefix)
    return qs


def identify_gaps(assessment: Assessment) -> QuerySet[Verdict]:
    """Return every in-scope Verdict for this assessment that represents a gap of any kind."""
    return _in_scope_verdicts(Verdict.objects.filter(assessment=assessment), assessment).filter(
        Q(compliance_status__in=_COMPLIANCE_GAP_STATUSES)
        | Q(policy_alignment__in=_ALIGNMENT_GAP_STATUSES)
    ).exclude(compliant_override="mark_compliant")  # gap closed by a vendor answer


def identify_needs_clarification(assessment: Assessment) -> QuerySet[Verdict]:
    """Gaps where the vendor's evidence was insufficient to judge either way.
    These need a ClarifyingQuestion before anything else."""
    return _in_scope_verdicts(Verdict.objects.filter(assessment=assessment), assessment).filter(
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
    first = verdicts.first()  # all verdicts passed in belong to one assessment
    scoped = _in_scope_verdicts(verdicts, first.assessment if first else None)
    resolved = Q(compliant_override="mark_compliant")  # gap closed by a vendor answer
    return {
        "questions": scoped.count(),
        "compliant": scoped.filter(Q(compliance_status="compliant") | resolved).count(),
        "gaps": scoped.filter(
            Q(compliance_status__in=_COMPLIANCE_GAP_STATUSES) | Q(policy_alignment__in=_ALIGNMENT_GAP_STATUSES)
        ).exclude(resolved).count(),
    }