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

Deliberately narrow LLM responsibility: the model only judges compliance
from evidence it's given — it does not choose which evidence to retrieve
(that's retrieval.py, Phase 4.3) and it does not invent a citation. The
chunk actually cited is always the top-ranked retrieved chunk, not
something the model names itself, since letting the model "pick" its
source from free text is a hallucination risk with no upside here.
"""
from __future__ import annotations

from typing import Literal

import ollama
from pydantic import BaseModel, Field, field_validator

from assessments.models import Assessment, EvidenceChunk, HECVATQuestion
from assessments.retrieval import find_evidence_for_question

MODEL_NAME = "llama3.1:8b"
MAX_ATTEMPTS = 2  # per task 4.6: validate output, retry once on malformed response


class VerdictOutput(BaseModel):
    """Matches Verdict.COMPLIANCE_CHOICES exactly — no translation needed
    between what the model returns and what gets stored."""

    compliance_status: Literal["compliant", "non_compliant", "not_applicable", "qualitative"]
    confidence: float = Field(
        ge=0.0, le=1.0, description="A decimal between 0.0 and 1.0, e.g. 0.85 — NOT a percentage."
    )
    justification: str = Field(description="One or two sentences citing the evidence directly")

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
- Use "non_compliant" ONLY if the evidence explicitly states or clearly demonstrates the vendor does NOT meet this specific requirement (e.g. the vendor answered "No" to this exact question, or described a practice that fails it). Do not infer non-compliance just because the evidence is silent on the topic — silence is not failure.
- Use "not_applicable" if the question does not apply to this vendor's product or business model.
- Use "qualitative" if the evidence provided does not address this specific question at all, is about a different topic, or is too vague to judge either way. This is the correct answer when you genuinely don't know — do not guess "compliant" or "non_compliant" to avoid saying "qualitative".
- Your confidence must reflect how directly the evidence addresses the question. If the evidence is unrelated or silent on this specific requirement, your confidence in a "qualitative" verdict should be LOW (e.g. below 0.3) — you are confident it's unclear, not confident in a specific compliance outcome.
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


def generate_verdict(
    question: HECVATQuestion, assessment: Assessment, top_k: int = 3
) -> tuple[VerdictOutput, EvidenceChunk | None]:
    """Generate a compliance verdict for one HECVATQuestion within one Assessment.

    Returns (verdict, cited_chunk). cited_chunk is the single most relevant
    retrieved EvidenceChunk (or None if nothing was retrieved) — this is what
    Verdict.cited_chunk should be set to, not anything the model names itself.

    Raises pydantic.ValidationError if the model still returns malformed
    output after MAX_ATTEMPTS retries.
    """
    evidence_chunks = list(find_evidence_for_question(question, assessment, top_k=top_k))
    prompt = _build_prompt(question, evidence_chunks)
    top_chunk = evidence_chunks[0] if evidence_chunks else None

    # One worked example, shown as an actual prior exchange rather than
    # described abstractly in the system prompt. Small local models tend to
    # follow a demonstrated pattern far more reliably than an abstract rule
    # buried in a longer instruction list — this was added after testing
    # showed the plain-text rule alone ("silence is not failure") did not
    # change the model's behavior on a genuinely evidence-silent question.
    few_shot_example = {
        "role": "user",
        "content": (
            "Question: Do you encrypt data using quantum-resistant algorithms?\n\n"
            "Evidence:\n[Evidence 1]\n[DOCU-05] Documentation\n"
            "Do you have a documented change management process?\n"
            "Vendor Answer: Yes\nAdditional Information: All changes are reviewed by our CAB.\n\n"
            "Provide your verdict on whether this evidence satisfies the question."
        ),
    }
    few_shot_response = {
        "role": "assistant",
        "content": VerdictOutput(
            compliance_status="qualitative",
            confidence=0.1,
            justification=(
                "The evidence describes change management processes, which is a different "
                "topic entirely. Nothing here addresses encryption or quantum-resistant "
                "algorithms, so there is no basis to judge compliance either way."
            ),
        ).model_dump_json(),
    }

    last_error = None
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        few_shot_example,
        few_shot_response,
        {"role": "user", "content": prompt},
    ]
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = ollama.chat(
            model=MODEL_NAME,
            messages=messages,
            format=VerdictOutput.model_json_schema(),
            options={"temperature": 0},  # deterministic, per Ollama's own structured-output guidance
        )
        try:
            verdict = VerdictOutput.model_validate_json(response.message.content)
            return verdict, top_chunk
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
