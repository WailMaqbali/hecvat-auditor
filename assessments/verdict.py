# assessments/verdict.py
"""
Phase 4.5 (verdict prompt) + 4.6 (Pydantic validation) — combined, since a
structured-output prompt and its validation schema are really one design
decision, not two separable steps.

Uses Ollama's native structured-output support (a JSON schema passed via
`format=`) rather than a third-party wrapper library (instructor,
langchain-ollama, etc.) — same reasoning as the Phase 4.3 pgvector-over-
LlamaIndex decision: Ollama's own Python client already does this natively,
so an extra abstraction layer buys nothing here.

UPDATE (post full-332-question run): the original single-question
validation (AIML-06 only) did not generalize. Real full-scale testing
found three distinct problems, fixed here:
  1. "Silence is not failure" still failed on cases where evidence was
     topically ADJACENT but not actually on-point (e.g. accessibility-audit
     evidence cited for a "trusted app source" question) — the original
     worked example used an obviously-unrelated-domain case (encryption vs.
     change management), which didn't teach the harder, more common pattern.
     Added a second, harder worked example for this specific case.
  2. cited_chunk was always evidence[0], regardless of which evidence the
     model's own justification actually referenced (e.g. justification said
     "Evidence 2" while evidence[0] got stored) — same bug already found and
     fixed in policy_alignment.py, never carried over here. Fixed by having
     the model report which evidence index it used, matching that pattern.
  3. Direct contradictions between a clearly-positive justification and a
     non_compliant status (e.g. "the evidence explicitly states the vendor
     has X, this directly addresses the requirement" -> non_compliant
     anyway). Mitigated with an explicit self-consistency instruction in
     the prompt — flagged as a partial fix, since unlike #1/#2 this has no
     clean automatable detection signature the way risk_drafting.py's bug
     did; worth watching in the next full re-run rather than assuming solved.
  4. Real testing also showed the LLM reasoning its way into false
     confidence from genuinely weak evidence (distance ~0.6+) rather than
     admitting it — including fabricating a plausible-sounding but unstated
     logical bridge to justify a verdict the evidence didn't support. Since
     two rounds of added worked examples didn't fix this reliably, added a
     structural distance-based gate instead: below a similarity threshold,
     skip the LLM call entirely and return "qualitative" directly.
  5. "No" is not always a failure (e.g. "Have you had a breach?" -> No is the
     GOOD answer), and the LLM kept treating every "No" as non-compliant.
     When the retrieved evidence includes the vendor's own answer to THIS
     exact question, compare it with HECVATQuestion.compliant_response in
     code instead of asking the LLM. The LLM is only the fallback.
"""
from __future__ import annotations

import re
from typing import Literal

import ollama
from pydantic import BaseModel, Field, field_validator

from assessments.models import Assessment, EvidenceChunk, HECVATQuestion
from assessments.retrieval import find_evidence_for_question

MODEL_NAME = "llama3.1:8b"
MAX_ATTEMPTS = 2  # per task 4.6: validate output, retry once on malformed response

# Distance-based gate, added after real full-scale testing showed the LLM
# reasoning its way into false confidence (fabricating a logical bridge
# from weak evidence) rather than admitting the evidence doesn't apply.
# Confirmed empirically: known-bad cases sat at 0.62-0.68 distance, while
# well-matched real cases throughout this project have sat at 0.12-0.27.
# Above this threshold, evidence is too weak to trust the LLM's judgment
# on — force "qualitative" structurally rather than keep hand-crafting
# prompt examples for each new failure pattern (diminishing returns after
# two rounds of few-shot fixes that didn't generalize).
WEAK_EVIDENCE_DISTANCE_THRESHOLD = 0.5


class VerdictOutput(BaseModel):
    """Matches Verdict.COMPLIANCE_CHOICES exactly — no translation needed
    between what the model returns and what gets stored."""

    compliance_status: Literal["compliant", "non_compliant", "not_applicable", "qualitative"]
    confidence: float = Field(
        ge=0.0, le=1.0, description="A decimal between 0.0 and 1.0, e.g. 0.85 — NOT a percentage."
    )
    justification: str = Field(description="One or two sentences citing the evidence directly")
    evidence_used: int = Field(
        ge=0,
        description="The number of whichever [Evidence N] block your justification actually discusses "
        "(e.g. 1 for 'Evidence 1'). Use 0 if no evidence was relevant or none was provided.",
    )

    @field_validator("confidence", mode="before")
    @classmethod
    def _normalize_percentage(cls, v):
        # Models sometimes return confidence as a 0-100 percentage despite
        # instructions. Defensive normalization for that specific, observed
        # failure mode — genuinely out-of-range values (e.g. negative, or
        # >100) still fail validation rather than being silently coerced.
        if isinstance(v, (int, float)) and 1 < v <= 100:
            return v / 100
        return v


_SYSTEM_PROMPT = """You are a security assessor reviewing vendor evidence against a HECVAT compliance question.

Rules:
- Base your verdict ONLY on the evidence provided below. Do not use outside knowledge about the vendor.
- Use "compliant" ONLY if the evidence explicitly and directly shows the vendor meets this specific requirement.
- Use "non_compliant" ONLY if the evidence explicitly states or clearly demonstrates the vendor does NOT meet this specific requirement (e.g. the vendor answered "No" to this exact question, or described a practice that fails it). Do not infer non-compliance just because the evidence is silent on the topic, or because it's about a RELATED but different topic — silence is not failure, and topical similarity is not the same as actually answering the question.
- Use "not_applicable" if the question does not apply to this vendor's product or business model.
- Use "qualitative" if the evidence provided does not address this specific question at all, is about a different (even if related) topic, or is too vague to judge either way. This is the correct answer when you genuinely don't know — do not guess "compliant" or "non_compliant" to avoid saying "qualitative".
- Your confidence must reflect how directly the evidence addresses the question. If the evidence is unrelated or silent on this specific requirement, your confidence in a "qualitative" verdict should be LOW (e.g. below 0.3) — you are confident it's unclear, not confident in a specific compliance outcome.
- Before finalizing, check that your compliance_status actually matches your own justification: if your justification says the evidence shows the vendor meets/satisfies/confirms the requirement, compliance_status MUST be "compliant" — never write a justification that sounds positive and then choose "non_compliant" anyway, or vice versa.
- evidence_used must be the actual evidence block your justification is about, not just the first one shown to you.
- Respond only with the structured fields requested."""


def _build_prompt(question: HECVATQuestion, evidence_chunks) -> str:
    if evidence_chunks:
        evidence_text = "\n\n".join(
            f"[Evidence {i+1}]\n{chunk.text}" for i, chunk in enumerate(evidence_chunks)
        )
    else:
        evidence_text = "(No evidence was retrieved for this question.)"

    return (
        f"Question: {question.question_text}\n\n"
        f"Evidence:\n{evidence_text}\n\n"
        f"Provide your verdict on whether this evidence satisfies the question."
    )


# Two worked examples now, not one. The first (obviously unrelated domain)
# was the original example and is insufficient on its own — real testing
# found the model still failed on the harder, more common case: evidence
# that's topically ADJACENT (same general area) but doesn't answer the
# SPECIFIC question asked. The second example targets that directly.
_FEW_SHOT_EXAMPLES = [
    {
        "role": "user",
        "content": (
            "Question: Do you encrypt data using quantum-resistant algorithms?\n\n"
            "Evidence:\n[Evidence 1]\n[DOCU-05] Documentation\n"
            "Do you have a documented change management process?\n"
            "Vendor Answer: Yes\nAdditional Information: All changes are reviewed by our CAB.\n\n"
            "Provide your verdict on whether this evidence satisfies the question."
        ),
    },
    {
        "role": "assistant",
        "content": VerdictOutput(
            compliance_status="qualitative",
            confidence=0.1,
            justification=(
                "The evidence describes change management processes, which is a different "
                "topic entirely. Nothing here addresses encryption or quantum-resistant "
                "algorithms, so there is no basis to judge compliance either way."
            ),
            evidence_used=1,
        ).model_dump_json(),
    },
    {
        "role": "user",
        "content": (
            "Question: If mobile, is the application available from a trusted source "
            "(e.g., App Store, Google Play)?\n\n"
            "Evidence:\n[Evidence 1]\n[ITAC-01] IT Accessibility\n"
            "Has a third party expert conducted an accessibility audit of the most recent "
            "version of your product?\nVendor Answer: No\n\n"
            "Provide your verdict on whether this evidence satisfies the question."
        ),
    },
    {
        "role": "assistant",
        "content": VerdictOutput(
            compliance_status="qualitative",
            confidence=0.1,
            justification=(
                "This evidence is about third-party accessibility audits, which is a related "
                "IT topic but does not address app store / trusted source distribution at all. "
                "A vendor answering 'No' to a different question is not evidence about this one — "
                "there is no basis to judge compliance either way."
            ),
            evidence_used=1,
        ).model_dump_json(),
    },
]


def _direct_answer_verdict(question: HECVATQuestion, evidence_chunks) -> tuple[VerdictOutput, EvidenceChunk] | None:
    """If the vendor's own answer to THIS exact question is in the evidence, judge it in code.

    Compares "Vendor Answer: X" with HECVATQuestion.compliant_response, so a "No" that is
    the expected answer (e.g. "Have you had a breach?") is compliant, not a failure.
    Returns None (fall back to the LLM) when there is no exact-ID chunk, no expected
    response, or the answer isn't a plain Yes/No.
    """
    expected = (question.compliant_response or "").strip().lower()
    if not expected:
        return None
    tag = f"[{question.question_id}]"
    for chunk in evidence_chunks:
        if not chunk.text.lstrip().startswith(tag):  # must be the vendor's answer to this exact question
            continue
        m = re.search(r"Vendor Answer:\s*(.+)", chunk.text)
        if not m:
            return None
        answer = m.group(1).strip().lower()
        if answer in ("n/a", "na", "not applicable"):
            return None  # let the LLM / reviewer decide applicability
        if answer not in ("yes", "no"):
            return None  # free text or blank, not a clean answer
        expected_set = set(re.split(r"\s*(?:/|,|\bor\b)\s*", expected))
        if answer in expected_set:
            status, why = "compliant", "matches"
        else:
            status, why = "non_compliant", "differs from"
        return (
            VerdictOutput(
                compliance_status=status,
                confidence=0.95,
                justification=(
                    f"The vendor answered '{m.group(1).strip()}' to this exact question, which {why} "
                    f"the HECVAT expected response ('{question.compliant_response}')."
                ),
                evidence_used=1,
            ),
            chunk,
        )
    return None


def generate_verdict(
    question: HECVATQuestion, assessment: Assessment, top_k: int = 3
) -> tuple[VerdictOutput, EvidenceChunk | None]:
    """Generate a compliance verdict for one HECVATQuestion within one Assessment.

    Returns (verdict, cited_chunk). cited_chunk is whichever retrieved
    EvidenceChunk the model actually reported using (evidence_used), with a
    fallback to the top-ranked chunk if the model's index doesn't match a
    real one shown to it — not blindly evidence[0] regardless of what the
    model's justification discusses (see module docstring, fix #2).

    Raises pydantic.ValidationError if the model still returns malformed
    output after MAX_ATTEMPTS retries.
    """
    evidence_chunks = list(find_evidence_for_question(question, assessment, top_k=top_k))
    prompt = _build_prompt(question, evidence_chunks)
    top_chunk = evidence_chunks[0] if evidence_chunks else None

    # Structural shortcut: the vendor's own answer to this exact question, judged against
    # the HECVAT expected response in code (see module docstring, fix #5).
    direct = _direct_answer_verdict(question, evidence_chunks)
    if direct is not None:
        return direct

    # Structural gate: if even the best-matched evidence is too weak, don't
    # give the LLM a chance to reason its way into false confidence from
    # thin material — force qualitative directly. See threshold comment above.
    if top_chunk is not None and getattr(top_chunk, "distance", 0) > WEAK_EVIDENCE_DISTANCE_THRESHOLD:
        return (
            VerdictOutput(
                compliance_status="qualitative",
                confidence=0.1,
                justification=(
                    f"No sufficiently relevant evidence was found for this question "
                    f"(best match distance {top_chunk.distance:.2f}, above the "
                    f"{WEAK_EVIDENCE_DISTANCE_THRESHOLD} reliability threshold). "
                    "Flagged for human review rather than guessed from weak evidence."
                ),
                evidence_used=0,
            ),
            None,
        )

    last_error = None
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        *_FEW_SHOT_EXAMPLES,
        {"role": "user", "content": prompt},
    ]
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = ollama.chat(
            model=MODEL_NAME,
            messages=messages,
            format=VerdictOutput.model_json_schema(),
            options={"temperature": 0, "num_predict": 1024},  # deterministic, per Ollama's own structured-output guidance
        )
        try:
            verdict = VerdictOutput.model_validate_json(response.message.content)
            # evidence_used is 1-indexed matching "[Evidence N]" labels;
            # fall back to top_chunk if it's out of range or 0 (none used).
            if evidence_chunks and 1 <= verdict.evidence_used <= len(evidence_chunks):
                cited = evidence_chunks[verdict.evidence_used - 1]
            else:
                cited = top_chunk
            return verdict, cited
        except Exception as e:  # malformed/non-conforming output
            last_error = e
            # Feed the bad response + the specific error back to the model
            # rather than blindly repeating the same prompt — with
            # temperature=0 an identical retry would just reproduce the
            # same mistake, so the correction has to actually change the
            # input for the next attempt to have a chance of differing.
            messages.append({"role": "assistant", "content": response.message.content})
            messages.append(
                {
                    "role": "user",
                    "content": f"That response was invalid: {e}. Correct it and respond again with only the structured fields.",
                }
            )
            continue

    raise last_error