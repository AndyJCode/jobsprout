"""
USAJOBS scraper — federal government jobs (incl. agencies hiring in NYC).

USAJOBS exposes a clean REST search API:

    https://data.usajobs.gov/api/Search?Keyword=...&LocationName=New York

It needs a free API key (https://developer.usajobs.gov/apirequest/) sent in the
``Authorization-Key`` header, plus the registered account email in
``User-Agent``. Per CLAUDE.md hard rule 14 (no real credentials in code/git),
both are loaded from environment variables first, then the OS keychain
(``keyring``) — never hardcoded. If neither is set, the scraper logs a clear
one-time hint and returns ``[]`` so the rest of a scrape run still proceeds.

Keyword-driven (like the LinkedIn-guest scraper), not company-slug-driven, so it
plugs into ``run_all`` next to ``scrape_linkedin``. Federal roles that require a
security clearance are dropped downstream by the evidence scorer's hard filter.

Rate limiting: >=3s between requests (hard rule 9).

Usage:
    from agents.scout.usajobs import search_jobs
    jobs = search_jobs("Data Analyst", location="New York")
"""

from __future__ import annotations

import os
import time

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "usajobs"
SEARCH_API = "https://data.usajobs.gov/api/Search"
SAME_SOURCE_MIN_GAP = 3.0  # seconds between USAJOBS requests (rule 9)

# keyring identifiers (set once by Andy; see _credentials docstring).
KEYRING_SERVICE = "jobsprout-usajobs"

_last_request_at: float | None = None
_warned_no_creds = False


def _throttle() -> None:
    """Sleep just enough to keep >=3s between USAJOBS requests."""
    global _last_request_at
    if _last_request_at is not None:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < SAME_SOURCE_MIN_GAP:
            time.sleep(SAME_SOURCE_MIN_GAP - elapsed)
    _last_request_at = time.monotonic()


def _credentials() -> tuple[str | None, str | None]:
    """Return (email, api_key), from env then keyring. Never hardcoded.

    Set EITHER environment variables::
        USAJOBS_EMAIL=you@example.com
        USAJOBS_API_KEY=...
    OR the OS keychain::
        keyring.set_password("jobsprout-usajobs", "email", "you@example.com")
        keyring.set_password("jobsprout-usajobs", "api-key", "...")
    """
    email = (os.getenv("USAJOBS_EMAIL") or "").strip() or None
    api_key = (os.getenv("USAJOBS_API_KEY") or "").strip() or None
    if email and api_key:
        return email, api_key
    try:
        import keyring
        email = email or keyring.get_password(KEYRING_SERVICE, "email")
        api_key = api_key or keyring.get_password(KEYRING_SERVICE, "api-key")
    except Exception as e:  # keyring backend missing / locked — not fatal
        log.warning("usajobs_keyring_unavailable", error=f"{type(e).__name__}: {e}")
    return email, api_key


def has_credentials() -> bool:
    """True if both an email and API key are available (for the UI to gate)."""
    email, api_key = _credentials()
    return bool(email and api_key)


def _build_jd_text(d: dict) -> str:
    """Assemble a readable JD blob from a USAJOBS MatchedObjectDescriptor so the
    extractor + evidence scorer have real text to work with."""
    details = d.get("UserArea", {}).get("Details", {}) if isinstance(d, dict) else {}
    parts: list[str] = []

    summary = d.get("QualificationSummary") or details.get("JobSummary")
    if summary:
        parts.append(str(summary))

    duties = details.get("MajorDuties")
    if isinstance(duties, list) and duties:
        parts.append("Major Duties:\n" + "\n".join(f"- {x}" for x in duties))

    for label, key in (("Requirements", "Requirements"),
                        ("Education", "Education"),
                        ("Evaluations", "Evaluations")):
        val = details.get(key)
        if val:
            parts.append(f"{label}:\n{val}")

    key_reqs = details.get("KeyRequirements")
    if isinstance(key_reqs, list) and key_reqs:
        parts.append("Key Requirements:\n" + "\n".join(f"- {x}" for x in key_reqs))

    who = details.get("WhoMayApply")
    if isinstance(who, dict) and who.get("Name"):
        parts.append(f"Who May Apply: {who['Name']}")

    return "\n\n".join(p for p in parts if p).strip()


def _location(d: dict) -> str:
    loc = d.get("PositionLocationDisplay")
    if loc:
        return str(loc)
    locs = d.get("PositionLocation")
    if isinstance(locs, list) and locs and isinstance(locs[0], dict):
        return str(locs[0].get("LocationName", "") or "")
    return ""


def _salary(d: dict) -> str:
    """A '$min - $max / interval' line so the evidence scorer can read pay."""
    rem = d.get("PositionRemuneration")
    if isinstance(rem, list) and rem and isinstance(rem[0], dict):
        r = rem[0]
        lo, hi = r.get("MinimumRange"), r.get("MaximumRange")
        interval = (r.get("RateIntervalCode") or "").strip()
        if lo and hi:
            return f"Salary: ${lo} - ${hi} {interval}".strip()
    return ""


def _parse_item(item: dict) -> RawJob | None:
    """Map one SearchResultItem into a RawJob. None if unusable."""
    d = item.get("MatchedObjectDescriptor")
    source_id = item.get("MatchedObjectId")
    if not isinstance(d, dict) or not source_id:
        return None
    title = d.get("PositionTitle")
    url = d.get("PositionURI")
    if not title or not url:
        return None

    company = d.get("OrganizationName") or d.get("DepartmentName") or "U.S. Government"
    jd_text = _build_jd_text(d)
    salary_line = _salary(d)
    if salary_line:
        jd_text = f"{jd_text}\n\n{salary_line}".strip()

    departments = [x for x in (d.get("DepartmentName"), d.get("OrganizationName")) if x]

    return RawJob(
        source=SOURCE,
        source_id=str(source_id),
        company=str(company).strip(),
        title=str(title).strip(),
        url=str(url).strip(),
        location=_location(d).strip(),
        posted_at=d.get("PublicationStartDate"),
        raw_jd_html=jd_text,
        departments=departments,
    )


def search_jobs(
    keyword: str,
    location: str = "New York",
    *,
    results_per_page: int = 25,
    throttle: bool = True,
) -> list[RawJob]:
    """Search USAJOBS for one keyword in one location.

    Returns a list of RawJob (empty on any failure or missing credentials —
    logged, never raised, so one bad query never aborts a multi-term run).
    """
    global _warned_no_creds
    email, api_key = _credentials()
    if not (email and api_key):
        if not _warned_no_creds:
            log.warning(
                "usajobs_no_credentials",
                hint="set USAJOBS_EMAIL + USAJOBS_API_KEY (env or keyring "
                     "service 'jobsprout-usajobs'); free key at "
                     "https://developer.usajobs.gov/apirequest/",
            )
            _warned_no_creds = True
        return []

    if throttle:
        _throttle()

    headers = {
        "Host": "data.usajobs.gov",
        "User-Agent": email,
        "Authorization-Key": api_key,
        "Accept": "application/json",
    }
    params = {
        "Keyword": keyword,
        "LocationName": location,
        "ResultsPerPage": results_per_page,
    }
    try:
        resp = httpx.get(SEARCH_API, headers=headers, params=params, timeout=30.0)
    except httpx.HTTPError as e:
        log.error("usajobs_request_failed", keyword=keyword,
                  error=f"{type(e).__name__}: {e}")
        return []

    if resp.status_code == 401:
        log.error("usajobs_unauthorized", hint="check USAJOBS_API_KEY / email")
        return []
    if resp.status_code != 200:
        log.error("usajobs_unexpected_status", keyword=keyword,
                  status=resp.status_code)
        return []

    try:
        payload = resp.json()
    except ValueError as e:
        log.error("usajobs_bad_json", keyword=keyword, error=str(e))
        return []

    items = (payload.get("SearchResult", {}) or {}).get("SearchResultItems", []) or []
    jobs: list[RawJob] = []
    for item in items:
        if isinstance(item, dict):
            parsed = _parse_item(item)
            if parsed is not None:
                jobs.append(parsed)

    log.info("usajobs_scraped", keyword=keyword, location=location, jobs=len(jobs))
    return jobs


# Alias mirroring the other scrapers' verb, for callers that expect fetch_*.
fetch_jobs = search_jobs
