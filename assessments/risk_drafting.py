# assessments/risk_drafting.py
"""
Step 5 of the risk-assessment pipeline — drafts an actual Risk row from a
gap Verdict. This is where everything built this session comes together:
the HECVAT compliance judgment, the Murdoch-policy alignment judgment, any
answered clarifying question, and Murdoch's own Risk Assessment Matrices
document (for scoring) grounding the Murdoch policy clause (for the "why
this matters" narrative).

Only meaningful for gap Verdicts — either:
  - definitive (non_compliant / misaligned) — ready immediately, see
    gaps.identify_ready_for_risk(), or
  - ambiguous (qualitative) with an ANSWERED ClarifyingQuestion —
    per the session's design decision, drafting should wait for the answer
    rather than proceed on evidence already flagged as insufficient.

Reference material below is condensed from Murdoch's real Risk Assessment
Matrices document — shortened to each cell's core distinguishing phrase
(not paraphrased loosely) to fit the model's 4096-token context window
alongside the rest of the prompt. The full document has much richer
per-cell paragraphs; this is a deliberate trade-off, not an oversight.
"""
from __future__ import annotations

import re
from typing import Literal

import ollama
from pydantic import BaseModel, Field, field_validator

from assessments.models import Risk, Verdict

MODEL_NAME = "llama3.1:8b"
MAX_ATTEMPTS = 2

_IMPACT_MATRIX_REFERENCE = """Murdoch University Impact Matrix (condensed — pick the dimension AND level that best matches):

EDUCATION — Extreme: loss of whole student cohort or 70-100% fail attainment/misconduct | Major: loss of >50% cohort or 50-70% fail | Moderate: loss of >25% cohort or 25-50% fail | Minor: loss of 10-25% cohort or 5-25% fail | Insignificant: loss of <5% cohort or <5% fail

RESEARCH — Extreme: third parties refuse to partner; ongoing loss of opportunities/partnerships | Major: serious loss of existing partnerships; inability to secure new funding | Moderate: some loss of existing opportunities; limited capacity for large opportunities | Minor: limited loss of existing opportunities | Insignificant: minimal loss, no loss in new opportunities

ENGAGEMENT — Extreme: severe/long-term reputational damage; industry/govt refuse to partner | Major: serious reputational damage; failure to engage stakeholders | Moderate: short-term reputational damage; diminished trust | Minor: localised short-term damage; limited negative feedback | Insignificant: minimal damage to reputation

PEOPLE — Extreme: severe well-being deterioration; multiple fatalities/permanent harm | Major: serious deterioration; fatality or serious injury; major increase in workers comp claims | Moderate: some deterioration; disengaged staff, significant injury (localised) | Minor: isolated health/safety incidents; minimal-impact medical treatment injury | Insignificant: isolated grievances; minor first-aid-only injury

SYSTEM & PROCESS — Extreme: unrecoverable loss of all University data/memory | Major: recoverable loss of all data but not for several weeks; serious process failures | Moderate: recoverable loss but not for several days; significant process failures | Minor: recoverable loss within 24 hours | Insignificant: recoverable within several hours; negligible failures

FINANCE — Extreme: revenue loss >40% | Major: revenue loss 25-40% | Moderate: revenue loss 15-25% | Minor: revenue loss 2.5-15% | Insignificant: revenue loss <2.5%"""

_LIKELIHOOD_REFERENCE = """Murdoch University Likelihood Scale:
Almost Certain (95-100%) — expected to happen with a high degree of certainty
Likely (65-95%) — more likely to occur than not
Possible (35-65%) — equally likely to occur or not occur
Unlikely (5-35%) — less likely to occur than not
Rare (<5%) — highly unlikely, close to impossible"""


class RiskDraftOutput(BaseModel):
    category: Literal["confidentiality", "integrity", "availability", "privacy", "compliance"]  # "vendor" removed: the model always picked it
    description: str = Field(description="What the risk is, in plain terms")
    cause: str = Field(description="What in the evidence/gap gives rise to this risk")
    consequence: str = Field(description="What could happen to Murdoch as a result, grounded in the cited policy clause where one exists")
    impact_dimension: Literal["education", "research", "engagement", "people", "system_process", "finance"]
    impact: Literal["extreme", "major", "moderate", "minor", "insignificant"]
    likelihood: Literal["almost_certain", "likely", "possible", "unlikely", "rare"]
    controls: str = Field(description="Recommended or existing controls that would address this risk")
    treatment: Literal["accept", "mitigate", "transfer", "avoid"]

    @field_validator("impact", "likelihood", mode="before")
    @classmethod
    def _normalize_case(cls, v):
        # Defensive: accept "Major"/"MAJOR"/"major" interchangeably rather
        # than failing validation on a case mismatch alone.
        return v.lower().replace(" ", "_") if isinstance(v, str) else v

    @field_validator("consequence")
    @classmethod
    def _reject_label_only_consequence(cls, v):
        # Real bug found via full-scale testing (332-question run): for
        # ~10% of "moderate" impact risks, the model wrote consequence as
        # a bare "{Level} - {DIMENSION}" label (e.g. "Moderate - SYSTEM &
        # PROCESS") instead of an actual explanatory sentence. First fix
        # used fullmatch and caught the bare-label case, but a backfill run
        # showed the model finding a sneakier variant — wrapping the same
        # raw label inside a sentence template (e.g. "Murdoch may
        # experience a Moderate - System & Process impact, as...") rather
        # than writing genuine content. Switched to `search` for the
        # specific level-dimension pattern anywhere in the text, not just
        # the whole string, to catch the embedded case too.
        dimensions = "education|research|engagement|people|system\\s*&\\s*process|finance"
        levels = "extreme|major|moderate|minor|insignificant"
        if re.search(rf"\b({levels})\s*-\s*({dimensions})\b", v, re.IGNORECASE):
            raise ValueError(
                "consequence must be a real explanatory sentence — it must not contain the "
                "raw impact-level/dimension label (e.g. 'Moderate - System & Process') anywhere in the text"
            )
        return v


_SYSTEM_PROMPT = f"""You are drafting a formal risk statement for Murdoch University, based on a confirmed gap in a vendor's security evidence.

{_IMPACT_MATRIX_REFERENCE}

{_LIKELIHOOD_REFERENCE}

Rules:
- Ground description/cause/consequence in the SPECIFIC evidence and policy clause provided below — do not write generic security-risk boilerplate.
- If policy alignment is "aligned" or "misaligned", the consequence should explain why this matters to Murdoch specifically, referencing what the cited clause requires.
- If policy alignment is "not_addressed" or no clause was cited, do NOT reference the cited clause as grounding for the consequence, even if one is shown below — it was already determined not to actually govern this requirement. Frame the consequence in terms of general vendor risk / industry best practice instead, and do not claim a Murdoch-specific policy basis that doesn't exist.
- Pick exactly ONE impact_dimension — the single area most directly affected, not all six.
- Pick the impact level using that dimension's row in the matrix above — the SAME word (e.g. "Major") means different things in different dimensions, so only compare against the row for the dimension you picked.
- Pick likelihood based on how probable this specific gap is to actually cause harm, using the evidence available — not a generic assumption.
- controls should be concrete and specific to this gap, not generic advice like "improve security."
- consequence MUST be a real, plain-English sentence explaining what could actually happen to Murdoch — NEVER the impact level and dimension restated as a label, whether alone (e.g. "Moderate - System & Process") or embedded inside a sentence template (e.g. "Murdoch may experience a Moderate - System & Process impact, as..."). Describe the actual concrete consequence, not the classification you already assigned it.
- If a follow-up question and vendor answer are shown below, treat the answer as new evidence: assess whether it fully or partially resolves the original gap before drafting cause/consequence/controls. Do not recommend the vendor "provide" something already given in that answer — reference and build on it instead. If the answer only partially resolves the gap, say specifically what remains unaddressed.
- Calibration: missing, vague or unclear evidence is MISSING INFORMATION, not proof the vendor fails. If the compliance verdict is "qualitative", impact must be "moderate" or lower. Use "major" or "extreme" ONLY if the question is marked critical AND the failure would directly expose sensitive data or a core University system; for non-critical questions impact must be "moderate" or lower. When unsure, choose the lower level.
- Likelihood: a questionnaire gap is never proof of an incident. Use "possible" at most; "likely" and "almost_certain" are not allowed.
- category: pick the single property most affected. confidentiality = data exposure or access control; integrity = unauthorised change or weak change control; availability = outages, backup, continuity; privacy = personal-data handling; compliance = missing certifications, audits or regulatory duties.
- Respond only with the structured fields requested."""


def _build_prompt(verdict: Verdict) -> str:
    parts = [f"HECVAT question: {verdict.question.question_text}"]
    parts.append(f"\nCompliance verdict: {verdict.compliance_status}\nReasoning: {verdict.justification}")
    parts.append(f"HECVAT criticality: {'critical' if verdict.question.is_critical else 'not critical'}")

    if verdict.cited_chunk:
        parts.append(f"\nVendor evidence:\n{verdict.cited_chunk.text}")

    if verdict.policy_alignment:
        parts.append(
            f"\nMurdoch policy alignment: {verdict.policy_alignment}\n"
            f"Reasoning: {verdict.policy_alignment_justification}"
        )
        if verdict.cited_requirement:
            r = verdict.cited_requirement
            if verdict.policy_alignment in ("not_addressed", "unclear"):
                parts.append(
                    f"Clause [{r.clause_reference}] {r.section} was considered but determined NOT "
                    f"to actually apply here — do not cite it as grounding: {r.requirement_text}"
                )
            else:
                parts.append(
                    f"Cited Murdoch policy clause [{r.clause_reference}] {r.section}:\n{r.requirement_text}"
                )

    answered_questions = verdict.clarifying_questions.filter(status="answered")
    for cq in answered_questions:
        parts.append(f"\nFollow-up question asked: {cq.question_text}\nVendor's answer: {cq.user_answer}")

    parts.append("\nDraft the risk statement.")
    return "\n".join(parts)


def _calibration_problem(verdict: Verdict, draft: RiskDraftOutput) -> str | None:
    """Structural guard against over-rating. Prompt rules alone didn't stop it, same lesson as the verdict distance gate.
    - a questionnaire gap is never proof of an incident -> likelihood <= possible
    - major impact only for critical questions with real evidence of failure
    - "extreme" is never justified by a questionnaire answer"""
    missing = verdict.compliance_status == "qualitative"
    non_critical = not verdict.question.is_critical
    issues = []
    if draft.likelihood in ("likely", "almost_certain"):
        issues.append('likelihood must be "possible" or lower, because a questionnaire gap is not proof of an incident')
    if draft.impact in ("major", "extreme") and (missing or non_critical):
        why = "no evidence shows a failure" if missing else "this HECVAT question is not marked critical"
        issues.append(f'impact must be "moderate" or lower, because {why}')
    elif draft.impact == "extreme":
        issues.append('impact must be "major" or lower, because "extreme" is reserved for unrecoverable loss of all University data')
    if not issues:
        return None
    return "That rating is over-calibrated: " + "; ".join(issues) + ". Redraft, keeping the consequence text consistent with the new levels."


def draft_risk(verdict: Verdict) -> Risk:
    """Draft and persist a Risk from one gap Verdict.

    Does not check whether the verdict is actually ready (definitive, or
    ambiguous-with-answer) — caller is responsible for only calling this
    on verdicts from gaps.identify_ready_for_risk(), or ambiguous ones
    whose ClarifyingQuestion has been answered. See module docstring.
    """
    prompt = _build_prompt(verdict)

    last_error = None
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = ollama.chat(
            model=MODEL_NAME,
            messages=messages,
            format=RiskDraftOutput.model_json_schema(),
            options={"temperature": 0, "num_predict": 1024},  # cap output so a looping generation can't hang the run
        )
        try:
            draft = RiskDraftOutput.model_validate_json(response.message.content)
            problem = _calibration_problem(verdict, draft)
            if problem and attempt < MAX_ATTEMPTS:  # ask the model to redraft once
                messages.append({"role": "assistant", "content": response.message.content})
                messages.append({"role": "user", "content": problem})
                continue
            if problem:  # still over-rated on the last attempt, so clamp
                missing = verdict.compliance_status == "qualitative"
                non_critical = not verdict.question.is_critical
                if draft.likelihood in ("likely", "almost_certain"):
                    draft.likelihood = "possible"
                if draft.impact == "extreme":
                    draft.impact = "major"
                if draft.impact == "major" and (missing or non_critical):
                    draft.impact = "moderate"
            risk = Risk.objects.create(
                assessment=verdict.assessment,
                category=draft.category,
                description=draft.description,
                cause=draft.cause,
                consequence=draft.consequence,
                impact_dimension=draft.impact_dimension,
                impact=draft.impact,
                likelihood=draft.likelihood,
                controls=draft.controls,
                treatment=draft.treatment,
            )
            risk.source_verdicts.add(verdict)
            if verdict.cited_requirement:
                risk.cited_requirements.add(verdict.cited_requirement)
            return risk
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