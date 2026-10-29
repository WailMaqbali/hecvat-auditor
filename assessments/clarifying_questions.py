# assessments/clarifying_questions.py
"""
Step 4 of the risk-assessment pipeline — generates a ClarifyingQuestion for
a Verdict flagged as ambiguous (compliance_status="qualitative"). Only called
for genuinely ambiguous results — a definitive non_compliant/misaligned result
has nothing to clarify and goes straight to risk drafting instead (see
gaps.identify_ready_for_risk).

The question is sent to the VENDOR, so it only ever talks about the vendor's
own evidence. Our internal checks (Murdoch policy matching, similarity
distances, thresholds) are deliberately kept out of the prompt and rejected
from the output: policy alignment "unclear" is our uncertainty, not something
the vendor can answer (see gaps.py).
"""
from __future__ import annotations

import re

import ollama
from pydantic import BaseModel, Field, field_validator

from assessments.models import ClarifyingQuestion, Verdict

MODEL_NAME = "llama3.1:8b"
MAX_ATTEMPTS = 2

# Words that mean our internal reasoning leaked into a vendor-facing question.
_INTERNAL_TERMS = re.compile(r"\b(murdoch|clauses?|alignment|distance|threshold|policy does not)\b", re.IGNORECASE)
# The weak-evidence gate in verdict.py writes technical wording into the justification; replace it before prompting.
_GATE_MARKER = "reliability threshold"
_GATE_NEUTRAL = "No relevant vendor evidence was found for this question."


class ClarifyingQuestionOutput(BaseModel):
    question_text: str = Field(
        description="One specific, answerable question that would resolve the ambiguity — "
        "phrased for the vendor to answer directly, not restating the original HECVAT question verbatim."
    )

    @field_validator("question_text")
    @classmethod
    def _no_internal_reasoning(cls, v):
        # Real bug: a vendor-facing question said "the policy does not appear to address..." —
        # our own policy-matching result, which the vendor can't answer and shouldn't see.
        if _INTERNAL_TERMS.search(v):
            raise ValueError(
                "the question is sent to the vendor, so it must only refer to the vendor's own evidence — "
                "do not mention Murdoch, policy clauses, alignment, distances or thresholds"
            )
        return v


_SYSTEM_PROMPT = """You are drafting a follow-up question to send to a vendor, because their existing evidence was insufficient to judge compliance.

Rules:
- Ask ONE specific, answerable question — not a restatement of the original HECVAT question with softer wording (e.g. "have you done X" rephrased as "can you confirm whether you have done X" is still a restatement, not a real follow-up).
- Reference what is SPECIFICALLY missing or unclear in the existing evidence, using the reasoning provided below — a real follow-up question is only possible because you know what's actually missing, not just because the original question wasn't answered.
- If the evidence found was about a different, unrelated topic, say so explicitly and ask the vendor to address the actual topic directly.
- If NO evidence was retrieved at all, do not simply restate the original question more politely — decompose the vague ask into 2-3 concrete, checkable sub-points a vendor can answer directly.
- If ambiguity exists on more than one point, ask a single question that covers the most important missing piece, or a compound question that addresses both concisely — do not generate multiple separate questions.
- Do not ask about anything the evidence already answered clearly.
- The vendor will read this question. Only talk about the vendor's own evidence and product. NEVER mention Murdoch University, its policies or clauses, policy alignment, similarity scores, thresholds or any internal check.
- Respond only with the structured field requested."""

# Worked examples, same reasoning as the fixes in verdict.py and
# policy_alignment.py — an abstract "don't restate the question" rule
# alone was not enough. Two DISTINCT scenarios needed separate examples,
# discovered via real testing (see bug report, Sept 2026 session):
#   1. Irrelevant evidence retrieved (evidence exists, wrong topic) —
#      fix: point out the mismatch explicitly.
#   2. Zero evidence retrieved (nothing to react to) — fix: decompose
#      the vague original ask into concrete, checkable sub-questions,
#      rather than restating it more politely.
_FEW_SHOT_EXAMPLES = [
    {
        "role": "user",
        "content": (
            "Original HECVAT question: Have you implemented adversarial training or other "
            "model defense mechanisms to protect your ML-related features?\n\n"
            "Vendor's existing evidence:\n[HLAP-03] Application/Service Security\n"
            "Do you have a documented and currently implemented strategy for securing "
            "employee workstations when they work remotely?\nVendor Answer: Yes\n\n"
            "Why this is unresolved (compliance check): The evidence provided does not "
            "address model defense mechanisms or adversarial training for ML-related "
            "features. It discusses workstation security, which is unrelated to the "
            "question. There is no basis to judge compliance either way.\n\n"
            "Draft the follow-up question."
        ),
    },
    {
        "role": "assistant",
        "content": ClarifyingQuestionOutput(
            question_text=(
                "The evidence on file for this section addresses remote workstation security, "
                "not machine learning specifically. Does your product use machine learning or "
                "AI features, and if so, what defenses (such as adversarial training) are in "
                "place to protect them?"
            )
        ).model_dump_json(),
    },
    {
        "role": "user",
        "content": (
            "Original HECVAT question: Solution Description\n\n"
            "Why this is unresolved (compliance check): The question asks for a description "
            "of the solution's environment to assist assessment, but no vendor evidence was "
            "retrieved at all for this question. There is no basis to judge compliance either "
            "way — this is not a case of irrelevant evidence, there is simply no evidence.\n\n"
            "Draft the follow-up question."
        ),
    },
    {
        "role": "assistant",
        "content": ClarifyingQuestionOutput(
            question_text=(
                "No description of your solution's environment is currently on file. Could you "
                "provide: (1) whether it is cloud-hosted, on-premise, or hybrid, (2) which third-party "
                "infrastructure providers (if any) are involved, and (3) who at your organization "
                "owns security and compliance for this environment?"
            )
        ).model_dump_json(),
    },
]


def _build_prompt(verdict: Verdict) -> str:
    parts = [f"Original HECVAT question: {verdict.question.question_text}"]

    if verdict.cited_chunk:
        parts.append(f"\nVendor's existing evidence:\n{verdict.cited_chunk.text}")

    if verdict.compliance_status == "qualitative":
        why = verdict.justification
        if _GATE_MARKER in why:  # weak-evidence gate wording is internal, don't show it to the model
            why = _GATE_NEUTRAL
        parts.append(f"\nWhy this is unresolved (compliance check): {why}")

    # Deliberately NO Murdoch-policy section here: policy alignment "unclear" is our own
    # uncertainty, and putting it in the prompt made it leak into vendor-facing questions.

    parts.append("\nDraft the follow-up question.")
    return "\n".join(parts)


def generate_clarifying_question(verdict: Verdict) -> ClarifyingQuestion:
    """Generate and persist a ClarifyingQuestion for one ambiguous Verdict.

    Only meaningful for verdicts where compliance_status == "qualitative"
    — see module docstring.
    """
    prompt = _build_prompt(verdict)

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
            format=ClarifyingQuestionOutput.model_json_schema(),
            options={"temperature": 0, "num_predict": 1024},
        )
        try:
            result = ClarifyingQuestionOutput.model_validate_json(response.message.content)
            return ClarifyingQuestion.objects.create(
                assessment=verdict.assessment,
                triggered_by_verdict=verdict,
                question_text=result.question_text,
                status="open",
            )
        except Exception as e:
            last_error = e
            messages.append({"role": "assistant", "content": response.message.content})
            messages.append(
                {
                    "role": "user",
                    "content": f"That response was invalid: {e}. Correct it and respond again with only the structured field.",
                }
            )
            continue

    raise last_error