"""
Greenhouse scraper.

Greenhouse exposes a clean, auth-free public job board API:

    https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true

With `content=true` the full job description HTML comes back inline in the
single list call, so we never need a per-job request. The HTML is
entity-escaped in the API response, so we html.unescape() it.

Rate limiting: a minimum 3 seconds between requests to the Greenhouse host
(CLAUDE.md hard rule 9 — 3s minimum between same-source ATS requests).

Usage:
    from agents.scout.greenhouse import fetch_jobs
    jobs = fetch_jobs("anthropic", company_name="Anthropic")
"""

from __future__ import annotations

import html
import time

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "greenhouse"
BOARD_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
SAME_SOURCE_MIN_GAP = 3.0  # seconds between Greenhouse requests

REQUEST_HEADERS = {
    "User-Agent": "JobSprout/1.0 (personal job search)",
    "Accept": "application/json",
}

# Tracks the last Greenhouse request so we can self-throttle.
_last_request_at: float | None = None


def _throttle() -> None:
    """Sleep just enough to keep >=3s between Greenhouse requests."""
    global _last_request_at
    if _last_request_at is not None:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < SAME_SOURCE_MIN_GAP:
            time.sleep(SAME_SOURCE_MIN_GAP - elapsed)
    _last_request_at = time.monotonic()


def _fetch_board(slug: str) -> dict | None:
    """
    GET the board's jobs JSON. Returns the parsed dict, or None on any
    failure (logged, never silently swallowed).
    """
    url = BOARD_API.format(slug=slug)
    try:
        resp = httpx.get(url, headers=REQUEST_HEADERS, timeout=30.0, follow_redirects=True)
    except httpx.HTTPError as e:
        log.error("greenhouse_request_failed", slug=slug, error=f"{type(e).__name__}: {e}")
        return None

    if resp.status_code == 404:
        log.warning("greenhouse_board_not_found", slug=slug)
        return None
    if resp.status_code != 200:
        log.error("greenhouse_unexpected_status", slug=slug, status=resp.status_code)
        return None

    try:
        return resp.json()
    except ValueError as e:
        log.error("greenhouse_bad_json", slug=slug, error=str(e))
        return None


def _parse_job(raw: dict, company: str) -> RawJob | None:
    """Map one Greenhouse job dict into a RawJob. None if it's unusable."""
    job_id = raw.get("id")
    title = raw.get("title")
    url = raw.get("absolute_url")
    if job_id is None or not title or not url:
        log.warning("greenhouse_skip_incomplete_job", id=job_id, title=title)
        return None

    location = ""
    loc = raw.get("location")
    if isinstance(loc, dict):
        location = loc.get("name", "") or ""

    departments = [
        d["name"]
        for d in raw.get("departments", [])
        if isinstance(d, dict) and d.get("name")
    ]

    # Prefer the original publish date; fall back to last-updated.
    posted_at = raw.get("first_published") or raw.get("updated_at")

    return RawJob(
        source=SOURCE,
        source_id=str(job_id),
        company=company,
        title=title.strip(),
        url=url,
        location=location.strip(),
        posted_at=posted_at,
        raw_jd_html=html.unescape(raw.get("content", "") or ""),
        departments=departments,
    )


def fetch_jobs(
    company_slug: str,
    company_name: str | None = None,
    *,
    throttle: bool = True,
) -> list[RawJob]:
    """
    Fetch all open postings for one Greenhouse company.

    Args:
        company_slug: the Greenhouse board token (e.g. "anthropic").
        company_name: human-readable name for the `company` field;
            falls back to the slug if not given.
        throttle: enforce the 3s same-source gap (disable only in tests).

    Returns a list of RawJob (empty on any failure — logged, not raised,
    so one bad board never aborts a multi-company scrape run).
    """
    if throttle:
        _throttle()

    data = _fetch_board(company_slug)
    if not data:
        return []

    raw_jobs = data.get("jobs", []) if isinstance(data, dict) else []

    # Resolve the company name: caller-supplied wins, then the API's own
    # company_name, then the slug as a last resort.
    company = company_name
    if not company and raw_jobs and isinstance(raw_jobs[0], dict):
        company = raw_jobs[0].get("company_name")
    if not company:
        company = company_slug
    jobs: list[RawJob] = []
    for raw in raw_jobs:
        parsed = _parse_job(raw, company)
        if parsed is not None:
            jobs.append(parsed)

    log.info("greenhouse_scraped", slug=company_slug, company=company, jobs=len(jobs))
    return jobs
