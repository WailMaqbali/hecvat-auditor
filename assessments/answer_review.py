# assessments/answer_review.py
"""
What happens when a vendor answers a clarifying question: judge whether the answer closes
the gap, then either record it as resolved (no risk) or draft a risk that builds on the answer.
Drafting alone isn't enough: given a clear "we have no plugins" answer, the drafting model
still wrote a risk saying the vendor lacks plugin controls.
"""
from __future__ import annotations

from typing import Literal

import ollama
from pydantic import BaseModel, Field

from assessments.models import ClarifyingQuestion, Risk
from assessments.risk_drafting import draft_risk

MODEL_NAME = "llama3.1:8b"
MAX_ATTEMPTS = 2
_AUTO = "[auto] "  # prefix on notes written here, so a human analyst's own notes are never overwritten


class AnswerReview(BaseModel):
    outcome: Literal["resolved", "partial", "unresolved"]
    reason: str = Field(description="One sentence explaining the outcome, citing the vendor's answer")


_SYSTEM_PROMPT = """You are checking whether a vendor's answer to a follow-up question closes a gap in their security evidence.

Rules:
- "resolved": the answer directly and clearly shows the requirement is met, OR clearly explains why the requirement does not apply to this product (e.g. the feature does not exist).
- "partial": the answer addresses some of the requirement but leaves part of it unmet, vague or unproven.
- "unresolved": the answer is evasive, off-topic, admits the requirement is not met, or only promises future work.
- Judge ONLY from the vendor's answer. Do not assume anything it doesn't say. When unsure, choose the less favourable outcome.
- Respond only with the structured fields requested."""


def review_answer(cq: ClarifyingQuestion) -> AnswerReview:
    """Ask the model whether this vendor answer closes the gap."""
    verdict = cq.triggered_by_verdict
    prompt = (
        f"HECVAT question: {verdict.question.question_text}\n\n"
        f"Follow-up question asked: {cq.question_text}\n\n"
        f"Vendor's answer: {cq.user_answer}\n\n"
        "Does the answer close the gap?"
    )
    messages = [{"role": "system", "content": _SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
    last_error = None
    for _ in range(MAX_ATTEMPTS):
        response = ollama.chat(
            model=MODEL_NAME,
            messages=messages,
            format=AnswerReview.model_json_schema(),
            options={"temperature": 0, "num_predict": 512},
        )
        try:
            return AnswerReview.model_validate_json(response.message.content)
        except Exception as e:
            last_error = e
            messages.append({"role": "assistant", "content": response.message.content})
            messages.append({"role": "user", "content": f"That response was invalid: {e}. Respond again with only the structured fields."})
    raise last_error


def process_answer(cq_id: int) -> str:
    """Handle one answered clarifying question. Returns resolved / partial / unresolved / skipped."""
    cq = ClarifyingQuestion.objects.select_related("triggered_by_verdict__question", "answered_by").get(pk=cq_id)
    v = cq.triggered_by_verdict
    if v is None or cq.status != "answered":
        return "skipped"

    # undo any earlier outcome for this verdict so re-processing never duplicates
    for r in Risk.objects.filter(source_verdicts=v):
        if r.source_verdicts.count() == 1:
            r.delete()
    v.compliant_override = ""

    review = review_answer(cq)
    who = cq.answered_by.username if cq.answered_by else "unknown user"
    if review.outcome == "resolved":
        v.compliant_override = "mark_compliant"  # existing analyst-override field
        note = f"Resolved by vendor answer (recorded by {who}): {review.reason}. No risk raised."
    else:
        note = f"Vendor answer {'only partly resolves' if review.outcome == 'partial' else 'does not resolve'} the gap (recorded by {who}): {review.reason}"
    if not v.analyst_notes or v.analyst_notes.startswith(_AUTO):  # keep human notes untouched
        v.analyst_notes = _AUTO + note
    v.save(update_fields=["compliant_override", "analyst_notes"])

    if review.outcome != "resolved":
        draft_risk(v)  # drafting reads the answered question and builds on it
    return review.outcome