"""
Shared scraper models.

Every ATS scraper (Greenhouse, Lever, Ashby, LinkedIn guest) returns a
list of RawJob. RawJob carries exactly the fields the `jobs` table needs
(see data/db.py) plus light scrape metadata. Structured JD parsing and
match scoring happen later (Phase 1.13+), not here.
"""

from __future__ import annotations

from datetime import datetime, UTC

from pydantic import BaseModel, Field


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class RawJob(BaseModel):
    """One scraped job posting, source-agnostic."""

    source: str  # "greenhouse" | "lever" | "ashby" | "linkedin"
    source_id: str  # the ATS's own job ID (unique within a source)
    company: str
    title: str
    url: str
    location: str = ""
    posted_at: str | None = None  # ISO timestamp/date, or None if unknown
    raw_jd_html: str = ""  # original (unescaped) job description HTML
    departments: list[str] = Field(default_factory=list)
    scraped_at: str = Field(default_factory=_utc_now_iso)
