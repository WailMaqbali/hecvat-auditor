# assessments/policy_alignment.py
"""
Step 2 of the risk-assessment pipeline (see the "Risk Assessment Pipeline"
gap-analysis document) — checks a HECVAT verdict's underlying evidence
against Murdoch's own, often more specific, policy wording.

Deliberately kept separate from generate_verdict() / compliance_status:
a vendor can be "compliant" against the generic HECVAT question while
still being "misaligned" with what Murdoch specifically requires, and
collapsing the two into one status would hide that distinction. See
Verdict.policy_alignment and the surrounding fields.

Structurally this mirrors verdict.py closely on purpose — same pattern
(retrieval -> prompt -> Pydantic-validated structured output via Ollama),
since that pattern was already proven out and tested there.
"""
from __future__ import annotations

from typing import Literal

import ollama
from pydantic import BaseModel, Field, field_validator

from assessments.models import Assessment, HECVATQuestion, InstitutionRequirement, Verdict
from assessments.retrieval import find_relevant_requirements

MODEL_NAME = "llama3.1:8b"
MAX_ATTEMPTS = 2


class PolicyAlignmentOutput(BaseModel):
    """Matches Verdict.POLICY_ALIGNMENT_CHOICES exactly."""

    alignment: Literal["aligned", "misaligned", "not_addressed", "unclear"]
    confidence: float = Field(
        ge=0.0, le=1.0, description="A decimal between 0.0 and 1.0, e.g. 0.85 — NOT a percentage."
    )
    justification: str = Field(description="One or two sentences citing the specific policy clause and evidence")
    clause_reference: str = Field(
        description="The clause_reference (e.g. '2.7') of whichever candidate clause your justification "
        "actually discusses — even if you conclude it doesn't apply (not_addressed). Must be one of the "
        "candidates shown. Use an empty string only if your justification doesn't focus on any single "
        "candidate clause."
    )

    @field_validator("confidence", mode="before")
    @classmethod
    def _normalize_percentage(cls, v):
        # Same defensive fix as verdict.py — models sometimes return a
        # 0-100 percentage despite the schema's 0.0-1.0 range.
        if isinstance(v, (int, float)) and 1 < v <= 100:
            return v / 100
        return v


_SYSTEM_PROMPT = """You are comparing vendor evidence against Murdoch University's own specific policy wording — NOT the generic HECVAT question. The HECVAT question is shown only for context.

Rules:
- Base your judgment ONLY on the Murdoch policy clause(s) and evidence provided below.
- Multiple candidate clauses may be shown, ranked by similarity search — similarity search finds the CLOSEST available match, not necessarily a RELEVANT one. A clause being the closest of several options does not mean it actually covers this requirement.
- Use "aligned" ONLY if a clause explicitly and specifically covers this exact requirement, and the evidence shows the vendor's practice matches it.
- Use "misaligned" ONLY if a clause explicitly and specifically covers this exact requirement, and the evidence contradicts or falls short of it — even if the vendor would satisfy a more generic version of the question.
- Use "not_addressed" if none of the candidate clauses specifically cover this exact requirement — including when a clause is on a broadly similar topic (e.g. both are about "security" or "data") but doesn't address this specific point. Being topically adjacent is not the same as being applicable.
- Use "unclear" if a genuinely relevant clause exists but the evidence isn't sufficient to judge alignment either way. This is the correct answer when you don't know — do not guess.
- Your confidence should reflect how directly and specifically the evidence and the policy clause address each other. Do not treat "evidence doesn't mention this policy's specific requirement" as proof the vendor fails to meet it.
- Respond only with the structured fields requested."""

# Two worked examples: an obviously-unrelated case, and a harder,
# realistic one — a clause that's topically adjacent (both about
# "security"/"data") without actually covering the specific requirement.
# The harder example was added after testing showed the easy example
# alone did not stop the model from treating a topically-similar but
# non-specific clause as proof of alignment.
_FEW_SHOT_EXAMPLES = [
    {
        "role": "user",
        "content": (
            "HECVAT question (context only): Do you support single sign-on?\n\n"
            "Candidate Murdoch policy clauses:\n"
            "[5.1] Change Management\nAll changes to Murdoch University's IT based resources "
            "must follow appropriate change management processes and be approved by the "
            "Change Advisory Board.\n\n"
            "Evidence:\n[HLAA-01] Authentication\nDoes your solution support SSO?\n"
            "Vendor Answer: Yes\nAdditional Information: SAML2.0 supported.\n\n"
            "Provide your alignment judgment."
        ),
    },
    {
        "role": "assistant",
        "content": PolicyAlignmentOutput(
            alignment="not_addressed",
            confidence=0.05,
            justification=(
                "The retrieved policy clause is about change management, not authentication or SSO. "
                "It does not actually cover the topic this evidence addresses, so there is no basis "
                "to judge alignment or misalignment against it."
            ),
            clause_reference="5.1",
        ).model_dump_json(),
    },
    {
        "role": "user",
        "content": (
            "HECVAT question (context only): Do you have a documented information security policy?\n\n"
            "Candidate Murdoch policy clauses:\n"
            "[6.1] Data Access Request Process\nIn accordance with the ICT Security Policy, all user "
            "data access requests must be approved by the following authority: Confidential Request...\n\n"
            "Evidence:\n[PPPR-08] Policies, Procedures, and Processes\n"
            "Do you have a documented information security policy?\n"
            "Vendor Answer: Yes\nAdditional Information: https://example.com/security-policy\n\n"
            "Provide your alignment judgment."
        ),
    },
    {
        "role": "assistant",
        "content": PolicyAlignmentOutput(
            alignment="not_addressed",
            confidence=0.1,
            justification=(
                "Both the clause and the evidence involve 'security policy' in a general sense, but "
                "the clause specifically governs the process for approving data access requests — it "
                "does not state a requirement that vendors maintain their own documented information "
                "security policy. Topical overlap is not the same as the clause actually covering this "
                "requirement, so there is no applicable clause to judge alignment against."
            ),
            clause_reference="6.1",
        ).model_dump_json(),
    },
]


def _build_prompt(
    question: HECVATQuestion, verdict: Verdict, requirements: list[InstitutionRequirement]
) -> str:
    if requirements:
        policy_text = "\n\n".join(
            f"[{r.clause_reference}] {r.section}\n{r.requirement_text}" for r in requirements
        )
    else:
        policy_text = "(No Murdoch policy clauses were retrieved for this topic.)"

    evidence_text = verdict.cited_chunk.text if verdict.cited_chunk else "(No evidence was available.)"

    return (
        f"HECVAT question (context only): {question.question_text}\n\n"
        f"Candidate Murdoch policy clauses:\n{policy_text}\n\n"
        f"Evidence:\n{evidence_text}\n\n"
        f"Provide your alignment judgment."
    )


def check_policy_alignment(
    verdict: Verdict, assessment: Assessment, top_k: int = 3
) -> tuple[PolicyAlignmentOutput, InstitutionRequirement | None]:
    """Check one existing Verdict's evidence against Murdoch's own policy wording.

    Takes an already-generated Verdict (from generate_verdict()) rather than
    running retrieval from scratch — this check is about the SAME evidence
    already cited for the HECVAT compliance judgment, viewed through a
    different lens (Murdoch's specific requirement, not the generic question).

    top_k defaults to 3 (not 1) deliberately — the model needs multiple
    candidates to compare against to recognize when NONE of them actually
    apply, rather than being shown a single match with no basis for
    comparison. See the module docstring for the bug this fixed.

    Returns (alignment_result, cited_requirement) — cited_requirement is the
    single top-ranked candidate, for storage on Verdict.cited_requirement,
    regardless of whether the model judged it as actually applicable.

    Does not save to the Verdict itself — caller decides whether/how to persist.
    """
    requirements = list(find_relevant_requirements(verdict.question.question_text, top_k=top_k))
    top_requirement = requirements[0] if requirements else None
    by_ref = {r.clause_reference: r for r in requirements}

    prompt = _build_prompt(verdict.question, verdict, requirements)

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
            format=PolicyAlignmentOutput.model_json_schema(),
            options={"temperature": 0, "num_predict" : 1024},
        )
        try:
            result = PolicyAlignmentOutput.model_validate_json(response.message.content)
            # Use whichever clause the model actually reasoned about, not
            # blindly the top retrieval result — with multiple similarly-
            # ranked candidates the model sometimes focuses on a lower-
            # ranked one, and storing a mismatched citation would leave the
            # saved justification pointing at the wrong clause. Falls back
            # to the top-ranked candidate only if the model's stated
            # reference doesn't match any candidate actually shown to it.
            cited = by_ref.get(result.clause_reference, top_requirement)
            return result, cited
        except Exception as e:
            last_error = e
            messages.append({"role": "assistant", "content": response.message.content})
            messages.append(
                {
                    "role": "user",
                    "content": f"That response was invalid: {e}. Correct it and respond again with only the structured fields.",
                }
            )
            continue

    raise last_error