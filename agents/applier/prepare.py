"""
Prepare an Application for a job (Phase 3).

Loads the job row, resolves the recommended resume variant + the generated
cover letter (preferring a PDF, converting the .docx on the fly so the
upload matches the PDF resume), and assembles the Application that the
form-fill engine and the preflight gates consume.

Shared by scripts/apply.py (CLI) and the Streamlit Apply page so both run
one code path. Pure logic + DB/file reads — no browser here.
"""

from __future__ import annotations

from pathlib import Path

from agents.applier.application import Application
from agents.writer.docx_render import NO_DRAFT_PLACEHOLDER, _sanitize, render_pdf
from data.db import get_connection

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RESUMES_DIR = PROJECT_ROOT / "data" / "resumes"
APPLICATIONS_DIR = PROJECT_ROOT / "data" / "applications"


def load_job(job_id: int) -> dict | None:
    """Fetch the columns the apply flow needs, or None if no such job."""
    with get_connection() as conn:
        row = conn.execute(
            """SELECT id, company, title, url, source, recommended_resume
               FROM jobs WHERE id = ?""", (job_id,)).fetchone()
    return dict(row) if row else None


def resolve_cover_letter(company: str, title: str) -> tuple[Path | None, str]:
    """Cover letter to UPLOAD + its text (for dedup).

    Prefers a PDF so the cover letter matches the (PDF) resume; if only the
    .docx exists, convert it to .pdf on the fly (pure-Python reportlab,
    graceful) and upload that. Falls back to the .docx if conversion fails.
    Dedup text is read from the .docx whenever present.
    """
    base = f"{_sanitize(company)}_{_sanitize(title)}_cover_letter"
    docx = APPLICATIONS_DIR / f"{base}.docx"
    pdf = APPLICATIONS_DIR / f"{base}.pdf"
    if not docx.exists() and not pdf.exists():
        return None, ""

    text = ""
    if docx.exists():
        try:
            from docx import Document
            text = "\n".join(p.text for p in Document(str(docx)).paragraphs)
        except Exception:
            text = ""

    # A failed/empty generation leaves a placeholder docx (just the
    # letterhead + "(no draft generated)"). Treat that as NO cover letter so
    # an empty letter is never attached — and don't bother converting it.
    if NO_DRAFT_PLACEHOLDER in text:
        return None, ""

    if not pdf.exists() and docx.exists():
        render_pdf(docx)  # graceful: leaves pdf absent if rendering fails

    upload = pdf if pdf.exists() else docx
    return upload, text


def resolve_resume(company: str, title: str, variant: str) -> Path | None:
    """Resume to UPLOAD. Prefers a TAILORED résumé saved in the application
    bundle (data/applications/<job>_resume.pdf/.docx) — produced by the
    resume-tailor flow — over the static variant in data/resumes/. Falls back
    to the static variant PDF. PDF preferred over docx (user submits PDF)."""
    base = f"{_sanitize(company)}_{_sanitize(title)}_resume"
    for ext in (".pdf", ".docx"):
        tailored = APPLICATIONS_DIR / f"{base}{ext}"
        if tailored.exists():
            return tailored
    static = RESUMES_DIR / variant
    return static if static.exists() else None


def build_application(job_id: int) -> Application | None:
    """Assemble the Application for a job_id (or None if no such job)."""
    job = load_job(job_id)
    if not job:
        return None
    resume = job["recommended_resume"] or "Resume_generic.pdf"
    resume_path = resolve_resume(job["company"], job["title"], resume)
    cl_path, cl_text = resolve_cover_letter(job["company"], job["title"])
    return Application(
        job_id=job["id"], company=job["company"], title=job["title"],
        url=job["url"], source=job["source"] or "",
        resume_path=str(resume_path) if resume_path else "",
        cover_letter_path=str(cl_path) if cl_path else "",
        cover_letter_text=cl_text,
    )
