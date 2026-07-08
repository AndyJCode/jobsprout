"""
Application assembly + gating (Phase 3.1).

The safety/logic layer that sits in FRONT of the visible-browser
form-fill (3.2). Pure logic + DB reads — no browser here. Enforces the
hard caps before any form is touched, and records an application only
AFTER Andy submits it himself.

Gates (CLAUDE.md hard rules):
  - 5 applications/day, 30/week (can_apply)
  - no duplicate application to the same job (is_job_already_applied);
    multiple different roles at one company are allowed
  - identical content blocked — every cover letter is hashed; a letter
    whose hash was used before is refused (rule 8)

The quality checklist (read end-to-end, personalized a sentence, correct
resume, sounds like me) is human-confirmed in the UI; this module just
defines the items and exposes the gate result.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import structlog
from pydantic import BaseModel, Field

from data.db import (
    can_apply,
    count_company_applications,
    get_connection,
    increment_application_count,
    is_job_already_applied,
)

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROFILE_PATH = PROJECT_ROOT / "data" / "applicant_profile.json"

# Human-confirmed before the Submit button is enabled (rule: Quality Gates).
QUALITY_CHECKLIST = [
    "I read the cover letter end-to-end",
    "I personalized at least one sentence beyond what the AI wrote",
    "I'm not re-applying to the same job posting",
    "Correct resume variant selected",
    "The letter sounds like me (default mode), or I chose Premium intentionally",
]


class ApplicantProfile(BaseModel):
    full_name: str
    first_name: str
    last_name: str
    email: str
    phone: str
    location: str = ""
    city: str = ""
    state: str = ""
    country: str = "United States"
    linkedin: str = ""
    github: str = ""
    website: str = ""
    work_authorized_us: bool = True
    requires_sponsorship: bool = False
    willing_to_relocate: bool = False
    preferred_locations: list[str] = Field(default_factory=list)


def load_profile(path: Path | None = None) -> ApplicantProfile:
    p = path or PROFILE_PATH
    data = json.loads(p.read_text(encoding="utf-8"))
    data.pop("_note", None)
    return ApplicantProfile(**data)


class PreflightResult(BaseModel):
    ok: bool
    blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def content_hash(text: str) -> str:
    """Stable hash of normalized cover-letter text (rule 8 dedupe)."""
    norm = " ".join((text or "").split()).lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def is_duplicate_cover_letter(text: str) -> bool:
    """True if a cover letter with this exact content was already used."""
    h = content_hash(text)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM applications WHERE cover_letter_hash = ? LIMIT 1",
            (h,),
        ).fetchone()
    return row is not None


def preflight(
    company: str, cover_letter_text: str = "", job_id: int | None = None
) -> PreflightResult:
    """
    Run every hard gate BEFORE touching a form. Returns ok=False with the
    blocking reasons if anything fails.

    Company policy: applying to multiple DIFFERENT roles at one company is
    allowed; only a repeat application to the SAME job is blocked.
    """
    blockers: list[str] = []
    warnings: list[str] = []

    ok_cap, why_cap = can_apply()
    if not ok_cap:
        blockers.append(why_cap)

    if is_job_already_applied(job_id):
        blockers.append("Already applied to this exact job (no duplicate applications)")

    if cover_letter_text and is_duplicate_cover_letter(cover_letter_text):
        blockers.append("Identical cover letter already used (rule 8: no duplicates)")

    if not cover_letter_text.strip():
        warnings.append("No cover letter text provided to dedupe-check")

    prior = count_company_applications(company)
    if prior:
        warnings.append(
            f"You've applied to {company} before ({prior} role(s)) — "
            f"different roles are allowed"
        )

    return PreflightResult(ok=not blockers, blockers=blockers, warnings=warnings)


class Application(BaseModel):
    """Everything the form-fill (3.2) needs for one job."""

    job_id: int | None = None
    company: str
    title: str
    url: str
    source: str = ""
    resume_path: str = ""        # the chosen variant PDF (data/resumes/...)
    cover_letter_path: str = ""  # rendered .docx/.pdf
    cover_letter_text: str = ""


def record_submitted_application(app: Application) -> None:
    """
    Record an application AFTER Andy has reviewed + clicked Submit. Bumps
    the daily counter and stores the cover-letter hash (so identical
    content is blocked next time) and the job_id (so the same posting can't
    be applied to twice).

    Call this only post-submit — never before the human confirms.
    """
    h = content_hash(app.cover_letter_text)
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO applications
                 (job_id, applied_at, resume_used, cover_letter_path,
                  cover_letter_hash, status)
               VALUES (?, datetime('now'), ?, ?, ?, 'submitted')""",
            (app.job_id, app.resume_path, app.cover_letter_path, h),
        )
        if app.job_id is not None:
            conn.execute(
                "UPDATE jobs SET status = 'applied' WHERE id = ?", (app.job_id,)
            )
    increment_application_count()
    log.info("application_recorded", company=app.company, title=app.title,
             job_id=app.job_id)
