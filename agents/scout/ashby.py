"""
Ashby scraper.

Ashby exposes an auth-free public posting API (simpler and more stable
than scraping their GraphQL job board):

    https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true

It returns {"apiVersion": "...", "jobs": [...]}. Each job already carries
real (non-escaped) `descriptionHtml` and an ISO `publishedAt`, so no
unescaping or epoch conversion is needed. We keep only `isListed` jobs
(publicly visible postings).

Rate limiting: minimum 3 seconds between Ashby requests (CLAUDE.md rule 9).

Usage:
    from agents.scout.ashby import fetch_jobs
    jobs = fetch_jobs("cohere", company_name="Cohere")
"""

from __future__ import annotations

import time

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "ashby"
POSTING_API = (
    "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
)
SAME_SOURCE_MIN_GAP = 3.0  # seconds between Ashby requests

REQUEST_HEADERS = {
    "User-Agent": "JobSprout/1.0 (personal job search)",
    "Accept": "application/json",
}

_last_request_at: float | None = None


def _throttle() -> None:
    """Sleep just enough to keep >=3s between Ashby requests."""
    global _last_request_at
    if _last_request_at is not None:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < SAME_SOURCE_MIN_GAP:
            time.sleep(SAME_SOURCE_MIN_GAP - elapsed)
    _last_request_at = time.monotonic()


def _fetch_board(slug: str) -> dict | None:
    """
    GET the job board JSON. Returns the parsed dict, or None on any
    failure (logged, never silently swallowed).
    """
    url = POSTING_API.format(slug=slug)
    try:
        resp = httpx.get(url, headers=REQUEST_HEADERS, timeout=30.0, follow_redirects=True)
    except httpx.HTTPError as e:
        log.error("ashby_request_failed", slug=slug, error=f"{type(e).__name__}: {e}")
        return None

    if resp.status_code == 404:
        log.warning("ashby_board_not_found", slug=slug)
        return None
    if resp.status_code != 200:
        log.error("ashby_unexpected_status", slug=slug, status=resp.status_code)
        return None

    try:
        data = resp.json()
    except ValueError as e:
        log.error("ashby_bad_json", slug=slug, error=str(e))
        return None

    if not isinstance(data, dict):
        log.error("ashby_unexpected_shape", slug=slug, got=type(data).__name__)
        return None
    return data


def _parse_job(raw: dict, company: str) -> RawJob | None:
    """Map one Ashby job into a RawJob. None if unusable or unlisted."""
    # Skip postings that aren't publicly listed.
    if raw.get("isListed") is False:
        return None

    job_id = raw.get("id")
    title = raw.get("title")
    url = raw.get("jobUrl") or raw.get("applyUrl")
    if not job_id or not title or not url:
        log.warning("ashby_skip_incomplete_job", id=job_id, title=title)
        return None

    location = (raw.get("location") or "").strip()
    if not location and raw.get("isRemote"):
        location = "Remote"

    department = (raw.get("department") or "").strip()

    return RawJob(
        source=SOURCE,
        source_id=str(job_id),
        company=company,
        title=title.strip(),
        url=url,
        location=location,
        posted_at=raw.get("publishedAt"),  # already ISO 8601
        raw_jd_html=raw.get("descriptionHtml", "") or "",
        departments=[department] if department else [],
    )


def fetch_jobs(
    company_slug: str,
    company_name: str | None = None,
    *,
    throttle: bool = True,
) -> list[RawJob]:
    """
    Fetch all public postings for one Ashby company.

    Args:
        company_slug: the Ashby job-board slug (e.g. "cohere").
        company_name: human-readable name; falls back to the slug.
        throttle: enforce the 3s same-source gap (disable only in tests).

    Returns a list of RawJob (empty on any failure — logged, not raised).
    """
    if throttle:
        _throttle()

    company = company_name or company_slug
    data = _fetch_board(company_slug)
    if not data:
        return []

    raw_jobs = data.get("jobs", [])
    if not isinstance(raw_jobs, list):
        log.error("ashby_jobs_not_list", slug=company_slug)
        return []

    jobs: list[RawJob] = []
    for raw in raw_jobs:
        if not isinstance(raw, dict):
            continue
        parsed = _parse_job(raw, company)
        if parsed is not None:
            jobs.append(parsed)

    log.info("ashby_scraped", slug=company_slug, company=company, jobs=len(jobs))
    return jobs
