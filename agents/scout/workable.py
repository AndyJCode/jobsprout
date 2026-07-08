"""
Workable global job search — keyword search across EVERY company that hosts
its hiring on Workable (a paid ATS, so the employer behind each posting is a
real, paying company — jobs.workable.com only lists Workable customers).

    https://jobs.workable.com/api/v1/jobs?query=...&location=...

Returns clean JSON, no auth (the public endpoint behind jobs.workable.com).
Keyword-driven like the LinkedIn-guest scraper, so it plugs into run_all the
same way and uses the same search_terms list.

Rate limiting: >=3s between requests (hard rule 9) — one request per term.

Usage:
    from agents.scout.workable import search_jobs
    jobs = search_jobs("Data Analyst", location="New York")
"""

from __future__ import annotations

import time

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "workable"
SEARCH_API = "https://jobs.workable.com/api/v1/jobs"
SAME_SOURCE_MIN_GAP = 3.0

REQUEST_HEADERS = {
    "User-Agent": "JobSprout/1.0 (personal job search)",
    "Accept": "application/json",
}

_last_request_at: float | None = None


def _throttle() -> None:
    global _last_request_at
    if _last_request_at is not None:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < SAME_SOURCE_MIN_GAP:
            time.sleep(SAME_SOURCE_MIN_GAP - elapsed)
    _last_request_at = time.monotonic()


def _parse_item(item: dict) -> RawJob | None:
    job_id = item.get("id")
    title = item.get("title")
    url = item.get("url")
    if not job_id or not title or not url:
        return None
    company = item.get("company")
    company_name = (company or {}).get("title") if isinstance(company, dict) else None
    locations = item.get("locations")
    location = ""
    if isinstance(locations, list) and locations:
        location = str(locations[0])

    jd = str(item.get("description") or "")
    req = str(item.get("requirementsSection") or "")
    if req:
        jd = f"{jd}\n\nRequirements:\n{req}".strip()

    return RawJob(
        source=SOURCE,
        source_id=str(job_id),
        company=str(company_name or "Unknown (Workable)").strip(),
        title=str(title).strip(),
        url=str(url).strip(),
        location=location.strip(),
        posted_at=item.get("created"),
        raw_jd_html=jd,
        departments=[],
    )


def search_jobs(keyword: str, location: str = "New York", *,
                throttle: bool = True) -> list[RawJob]:
    """Search Workable-hosted postings for one keyword in one location.
    Returns [] on any failure (logged, never raised)."""
    if throttle:
        _throttle()
    params = {"query": keyword, "location": location}
    try:
        resp = httpx.get(SEARCH_API, params=params, headers=REQUEST_HEADERS,
                         timeout=30.0)
    except httpx.HTTPError as e:
        log.error("workable_request_failed", keyword=keyword,
                  error=f"{type(e).__name__}: {e}")
        return []
    if resp.status_code != 200:
        log.error("workable_unexpected_status", keyword=keyword,
                  status=resp.status_code)
        return []
    try:
        payload = resp.json()
    except ValueError as e:
        log.error("workable_bad_json", keyword=keyword, error=str(e))
        return []

    jobs: list[RawJob] = []
    for item in payload.get("jobs", []) or []:
        if isinstance(item, dict):
            parsed = _parse_item(item)
            if parsed is not None:
                jobs.append(parsed)
    log.info("workable_scraped", keyword=keyword, location=location,
             jobs=len(jobs))
    return jobs
