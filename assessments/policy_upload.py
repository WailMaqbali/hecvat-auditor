# assessments/policy_upload.py
"""
Add a policy document from the dashboard: parse the PDF -> save
InstitutionRequirement rows -> embed them, so new assessments can check vendor
answers against it.

Murdoch-style PDFs (numbered clauses like "2.7") go through the existing
parse_policy_pdf(). If a document has no numbered clauses (a typical
guideline or procedure), it is split into paragraph-sized chunks instead, so
any readable policy PDF can be loaded.

Nothing is ever deleted here. A new version of a policy is uploaded under a new
title and the old one is switched off (InstitutionPolicy.is_active).
Embedding text is requirement_text only, same as generate_embeddings.py, so
these vectors are comparable with the existing ones.
"""
from __future__ import annotations

from collections import defaultdict

import fitz  # PyMuPDF
from django.db import transaction
from django.utils import timezone

from assessments.ingestion.base import ParsedDocument, ParsedUnit
from assessments.ingestion.persist import persist_parsed_document
from assessments.ingestion.policy_pdf_parser import _SKIP_RE, parse_policy_pdf
from assessments.models import InstitutionPolicy, InstitutionRequirement
from assessments.retrieval import _get_model  # same embedding model and device setting used at query time

MIN_NUMBERED_CLAUSES = 5   # fewer than this -> treat the document as unnumbered prose
MIN_CHARS = 120            # a paragraph chunk may end at a sentence end once it is this long
MAX_CHARS = 900            # ...and is cut here at the latest (MiniLM reads ~1000 characters)
SENTENCE_END = (".", "!", "?", ":", ";")


def _looks_like_heading(text: str, buf: list[str]) -> bool:
    """A short, capitalised line with no closing punctuation that follows a finished sentence.
    (The 'follows a finished sentence' test stops a wrapped line of a paragraph being mistaken for a heading.)"""
    return (
        len(text) <= 70
        and len(text.split()) <= 9
        and text[0].isupper()
        and not text.endswith((".", ",", ";"))
        and (not buf or buf[-1].endswith(SENTENCE_END))
    )


def _paragraph_units(path: str, title: str) -> list[ParsedUnit]:
    """Fallback for unnumbered policies: one chunk per paragraph, each led by its heading."""
    units: list[ParsedUnit] = []
    per_page: dict[int, int] = defaultdict(int)
    buf: list[str] = []
    size = 0

    def flush(page_no: int) -> None:
        nonlocal buf, size
        text = " ".join(buf).strip()
        buf, size = [], 0
        if len(text) >= 25:
            per_page[page_no] += 1
            units.append(ParsedUnit(reference=f"p{page_no}.{per_page[page_no]}", section="", text=text))

    page_no = 1
    with fitz.open(path) as doc:
        for page in doc:
            page_no = page.number + 1
            for block in page.get_text("blocks"):
                if block[6] != 0:  # 0 = text block, 1 = image
                    continue
                text = " ".join(block[4].split())
                if not text or text == title or _SKIP_RE.match(text) or text.isdigit():
                    continue  # blank, running header/footer or page number
                if _looks_like_heading(text, buf):
                    if buf:
                        flush(page_no)  # a new section starts: close the previous chunk
                    buf, size = [text], len(text) + 1
                    continue
                buf.append(text)
                size += len(text) + 1
                if size >= MAX_CHARS or (size >= MIN_CHARS and text.endswith(SENTENCE_END)):
                    flush(page_no)
        flush(page_no)
    return units


def ingest_policy_pdf(path: str, title: str, version: str, user, source_filename: str = "") -> dict:
    """Parse, save and embed one policy PDF. Raises ValueError with a user-readable message."""
    if InstitutionPolicy.objects.filter(title__iexact=title).exists():
        raise ValueError(
            f'A policy called "{title}" already exists. To load a new version, put the version in '
            f'the title (for example "{title} v2"), then switch the old one off.'
        )

    doc = parse_policy_pdf(path, title)
    method = "numbered clauses"
    warnings = list(doc.warnings)
    if len(doc.units) < MIN_NUMBERED_CLAUSES:
        units = _paragraph_units(path, title)
        if not units:
            raise ValueError("No readable text was found in this PDF. If it is a scanned image, it needs OCR first.")
        doc = ParsedDocument(source_path=path, document_title=title, units=units, warnings=[])
        warnings = ["No numbered clauses were found, so the document was split into paragraphs instead."]
        method = "paragraphs"

    with transaction.atomic():  # all or nothing: a failed embed leaves no half-loaded policy
        policy = InstitutionPolicy.objects.create(
            title=title,
            version_or_date=version,
            is_active=True,
            uploaded_by=user,
            uploaded_at=timezone.now(),
            source_filename=source_filename,
        )
        persist_parsed_document(doc, policy)
        reqs = list(InstitutionRequirement.objects.filter(policy=policy, embedding__isnull=True))
        vectors = _get_model().encode(
            [r.requirement_text for r in reqs], batch_size=32, show_progress_bar=False, convert_to_numpy=True
        )
        for r, vec in zip(reqs, vectors):
            r.embedding = vec.tolist()
        InstitutionRequirement.objects.bulk_update(reqs, ["embedding"], batch_size=100)

    return {"policy": policy, "clauses": len(reqs), "method": method, "warnings": warnings}