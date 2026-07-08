"""
NYC government jobs — official NYC Open Data "NYC Jobs" dataset (Socrata).

    https://data.cityofnewyork.us/resource/kpav-sd4t.json

Every City posting (DOHMH, DOT, DCAS, Parks, …) in clean JSON with no auth:
business_title, agency, career_level ("Entry-Level"), salary range,
job_description, minimum_qual_requirements, posting_type. This is the legit,
non-fragile way to get NYC government roles (the cityjobs.nyc.gov portal
itself is a JS app the scrapers can't read).

Only `posting_type = 'External'` rows are fetched — Internal postings require
already being a City employee. Salary + minimum qualifications are folded into
the JD text so the evidence scorer reads them. Many City salaries are quoted
per-day/hour; the source is government-official, so it is in legitimacy's
TRUSTED_SOURCES (per-period pay flags Caution there, never a scam-drop).

Rate limiting: it's ONE request per scrape run (the dataset returns up to
`limit` rows in a single call).

Usage:
    from agents.scout.nycjobs import fetch_jobs
    jobs = fetch_jobs()
"""

from __future__ import annotations

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "nycjobs"
DATASET_API = "https://data.cityofnewyork.us/resource/kpav-sd4t.json"
POSTING_URL = "https://cityjobs.nyc.gov/job/{job_id}"

REQUEST_HEADERS = {
    "User-Agent": "JobSprout/1.0 (personal job search)",
    "Accept": "application/json",
}


def _agency_name(raw: str) -> str:
    """'DEPT OF HEALTH/MENTAL HYGIENE' -> 'NYC Dept Of Health/Mental Hygiene'.
    The NYC prefix keeps the employer recognizable on the dashboard."""
    pretty = " ".join(w.capitalize() for w in (raw or "").split())
    return f"NYC {pretty}" if pretty else "City of New York"


def _build_jd_text(row: dict) -> str:
    """Assemble a JD blob the extractor + evidence scorer can read."""
    parts: list[str] = []
    if row.get("job_description"):
        parts.append(str(row["job_description"]))
    if row.get("minimum_qual_requirements"):
        parts.append("Minimum Qualifications:\n"
                     + str(row["minimum_qual_requirements"]))
    lo, hi = row.get("salary_range_from"), row.get("salary_range_to")
    if lo and hi:
        freq = (row.get("salary_frequency") or "Annual").strip()
        try:
            parts.append(f"Salary: ${float(lo):,.0f} - ${float(hi):,.0f} {freq}")
        except (TypeError, ValueError):
            pass
    if row.get("career_level"):
        parts.append(f"Career Level: {row['career_level']}")
    if row.get("residency_requirement"):
        parts.append(f"Residency Requirement: {row['residency_requirement']}")
    return "\n\n".join(parts).strip()


def _parse_row(row: dict) -> RawJob | None:
    job_id = row.get("job_id")
    title = row.get("business_title")
    if not job_id or not title:
        return None
    return RawJob(
        source=SOURCE,
        source_id=str(job_id),
        company=_agency_name(row.get("agency", "")),
        title=str(title).strip(),
        url=POSTING_URL.format(job_id=job_id),
        location=str(row.get("work_location") or "New York, NY").strip(),
        posted_at=row.get("posting_date"),
        raw_jd_html=_build_jd_text(row),
        departments=[d for d in (row.get("job_category"),) if d],
    )


def fetch_jobs(limit: int = 1500) -> list[RawJob]:
    """Fetch current external NYC government postings (one API call).

    Returns [] on any failure — logged, never raised, so the rest of a
    scrape run proceeds.
    """
    params = {
        "$where": "posting_type = 'External'",
        "$limit": limit,
        "$order": "posting_date DESC",
    }
    try:
        resp = httpx.get(DATASET_API, params=params, headers=REQUEST_HEADERS,
                         timeout=60.0)
    except httpx.HTTPError as e:
        log.error("nycjobs_request_failed", error=f"{type(e).__name__}: {e}")
        return []
    if resp.status_code != 200:
        log.error("nycjobs_unexpected_status", status=resp.status_code)
        return []
    try:
        rows = resp.json()
    except ValueError as e:
        log.error("nycjobs_bad_json", error=str(e))
        return []

    jobs: list[RawJob] = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            parsed = _parse_row(row)
            if parsed is not None:
                jobs.append(parsed)
    log.info("nycjobs_scraped", jobs=len(jobs))
    return jobs
