# assessments/retrieval.py
"""
Phase 4.3 — similarity retrieval, implemented directly against pgvector
rather than through LlamaIndex.

Rationale (see project discussion): LlamaIndex's vector-store integration
expects to own its own tables, which would mean duplicating EvidenceChunk/
InstitutionRequirement data into a second, LlamaIndex-managed copy. Since
this project committed to pgvector from Phase 0 and isn't swapping vector
backends, that abstraction buys nothing — direct pgvector.django queries
against the existing models are simpler, have no duplicated/out-of-sync
data, and are easier for a future maintainer (e.g. once this moves to
Murdoch's servers) to read and debug without learning another library.

Uses the same all-MiniLM-L6-v2 model as generate_embeddings.py, so query
vectors and stored vectors are directly comparable (same embedding space).
The model is loaded once per process and reused (loading it is the slow
part; encoding a single short query against an already-loaded model is
fast), not reloaded on every call.

Device selection (CPU/MPS/CUDA) is controlled by the EMBEDDING_DEVICE
Django setting (default "auto" — sentence-transformers picks). Set
EMBEDDING_DEVICE=cpu in your environment if the default device runs
out of memory on your machine (seen on lower-RAM Apple Silicon Macs
with this model — see Sept 2026 session notes).
"""
from __future__ import annotations

from pgvector.django import CosineDistance
from sentence_transformers import SentenceTransformer

from assessments.models import Assessment, EvidenceChunk, HECVATQuestion, InstitutionRequirement

MODEL_NAME = "all-MiniLM-L6-v2"

_model = None


def _get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        from django.conf import settings

        device = settings.EMBEDDING_DEVICE
        if device == "auto":
            device = None  # let sentence-transformers pick, same as prior default behavior
        _model = SentenceTransformer(MODEL_NAME, device=device)
    return _model


def embed_text(text: str) -> list[float]:
    """Encode a single piece of text into the same 384-dim space as stored embeddings."""
    vector = _get_model().encode(text, convert_to_numpy=True)
    return vector.tolist()


def find_relevant_evidence(
    query_text: str, assessment: Assessment, top_k: int = 3
):
    """Find the EvidenceChunks (within one Assessment) most similar to query_text.

    query_text is typically a HECVATQuestion's question_text, but can be any
    free text (e.g. "encryption at rest") for exploratory search.

    Returns a queryset annotated with `distance` (lower = more similar,
    since this is cosine DISTANCE not similarity — 0 is identical).
    """
    vector = embed_text(query_text)
    return (
        EvidenceChunk.objects.filter(assessment=assessment, embedding__isnull=False)
        .annotate(distance=CosineDistance("embedding", vector))
        .order_by("distance")[:top_k]
    )


def find_relevant_requirements(query_text: str, top_k: int = 5):
    """Find the InstitutionRequirements (across all policies) most similar to query_text."""
    vector = embed_text(query_text)
    return (
        InstitutionRequirement.objects.filter(embedding__isnull=False, policy__is_active=True)
        .annotate(distance=CosineDistance("embedding", vector))
        .order_by("distance")[:top_k]
    )


def find_evidence_for_question(
    question: HECVATQuestion, assessment: Assessment, top_k: int = 3
):
    """Convenience wrapper: find evidence relevant to a specific HECVATQuestion."""
    return find_relevant_evidence(question.question_text, assessment, top_k=top_k)